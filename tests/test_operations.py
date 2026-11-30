import base64
import json
from datetime import datetime, timedelta, timezone
from io import BytesIO
from time import monotonic, sleep

import httpx
import pytest
from PIL import Image
from fastapi.testclient import TestClient

from pinengine.__main__ import backup
from pinengine.art import fingerprint, render
from pinengine.config import Board, Provider, Settings
from pinengine.content import Copy, duplicate
from pinengine.engine import Engine
from pinengine.jobs import Jobs
from pinengine.pinterest import Pinterest
from pinengine.store import Conflict, Store
from pinengine.web import create_app


def assert_no_request(request):
    pytest.fail(f"Unexpected HTTP request to {request.url.host}")


@pytest.fixture
def setup(tmp_path):
    dates = [datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)]
    client = httpx.Client(transport=httpx.MockTransport(assert_no_request))
    return Engine(
        Store(tmp_path / "data"),
        clock=lambda: dates[0],
        pinterest=Pinterest("", client),
        provider_client=client,
    ), dates


def test_default_tick_fills_five_and_is_idempotent(setup):
    engine, _ = setup
    initial = engine.tick()
    assert initial["generated"] == 5
    assert engine.tick() == {}
    assert len(engine.store.pins(("pending",))) == 5
    assert engine.store.metrics("2026-11-30")["generated"] == 5
    assert len({p["title"] for p in engine.store.pins()}) == 5


def test_native_8k_resolution():
    image = render("poster", "jade", 32, (5120, 7680), "Choose One Step")
    assert image.size == (5120, 7680)
    assert int(fingerprint(image), 16)


def test_regeneration_is_atomic_and_cannot_duplicate(setup):
    engine, _ = setup
    original = engine.generate(limit=1)[0]
    replacement = engine.generate(replacement=original)[0]
    assert engine.store.pin(original)["state"] == "superseded"
    assert engine.store.pin(replacement)["replacement"] == original
    assert engine.store.metrics("2026-11-30")["generated"] == 1
    with pytest.raises(Conflict):
        engine.generate(replacement=original)


def test_spending_cap_and_paid_switch(setup):
    engine, _ = setup
    store = engine.store
    day = "2026-11-30"
    assert not store.reserve(day, 20_000)
    store.save_config(Settings(paid_enabled=True, daily_budget_microusd=50_000))
    assert store.reserve(day, 22_000)
    assert store.reserve(day, 28_000)
    assert not store.reserve(day, 1)
    assert store.metrics(day)["reserved"] == 50_000


def test_provider_attempt_does_not_bypass_cap(setup, monkeypatch):
    engine, _ = setup
    monkeypatch.setenv("ANTHROPIC_API_KEY", "mock-anthropic")
    cfg = Settings(
        paid_enabled=True,
        daily_budget_microusd=5,
        providers=[
            Provider(
                id="claude",
                name="Claude",
                kind="anthropic",
                models={"text": "mock"},
                cost_microusd={"text": 6},
            ),
            Provider(id="local", name="Local", kind="local", priority=999),
        ],
    )
    engine.store.save_config(cfg)
    assert engine.broker.run(
        cfg, "text", "local fallback", (100, 150), local=lambda: "local result"
    ) == ("local result", "local")


def test_perceptual_text_and_concept_similarity():
    candidate = Copy(
        "New name",
        "Distinct description",
        ["test"],
        "Alt",
        "orbital points under brass lighting",
    )
    identical_image = {
        "title": "Old",
        "description": "Unrelated",
        "concept": "Wide horizon",
        "image_hash": "0fca002156778910",
    }
    assert duplicate(candidate, "0fca002156778911", [identical_image])
    identical_text = {
        **identical_image,
        "title": "NEW NAME",
        "image_hash": "f0ca002156778910",
    }
    assert duplicate(candidate, "0f3500d156778911", [identical_text])
    identical_concept = {
        **identical_image,
        "concept": "Brass lighting under orbital points",
    }
    assert duplicate(candidate, "0f3500d156778911", [identical_concept])
    assert not duplicate(candidate, "0f3500d156778911", [identical_image])


def test_429_recovers_on_next_due_tick_and_publishes_once(setup):
    engine, dates = setup
    engine.store.save_config(Settings(dry_run=False))
    pin_id = engine.generate(limit=1)[0]
    engine.review(pin_id, "approve", "12345")
    results = [(429, {}, {"Retry-After": "120"}), (201, {"id": "91234"}, {})]

    def respond(request):
        payload = json.loads(request.content)
        assert request.url.path == "/v5/pins"
        assert payload["board_id"] == "12345"
        status, body, headers = results.pop(0)
        return httpx.Response(status, json=body, headers=headers)

    engine.pinterest = Pinterest(
        "mock", httpx.Client(transport=httpx.MockTransport(respond))
    )
    assert engine.tick(only="publish")["publish"] == {"retry": 1}
    engine.tick(only="publish")
    assert len(results) == 1
    dates[0] += timedelta(minutes=2)
    assert engine.tick(only="publish")["publish"] == {"published": 1}
    assert engine.store.pin(pin_id)["external_id"] == "91234"
    assert engine.publish(force=True) == {}
    assert not results


def test_removed_board_returns_approval_to_pending(setup):
    engine, _ = setup
    board = Board(id="one", name="Board", pinterest_id="12345")
    cfg = Settings(boards=[board], dry_run=False)
    engine.store.save_config(cfg)
    pin = engine.generate(limit=1)[0]
    engine.review(pin, "approve", "12345")
    engine.store.save_config(
        cfg.model_copy(update={"boards": [board.model_copy(update={"enabled": False})]})
    )
    assert engine.store.pin(pin)["state"] == "pending"


def test_uncertain_requires_reconciliation_and_new_approval(setup):
    engine, _ = setup
    pin = engine.generate(limit=1)[0]
    engine.review(pin, "approve")
    with engine.store.connect(write=True) as conn:
        conn.execute("UPDATE pins SET state='sending' WHERE id=?", (pin,))
    assert engine.publish(force=True) == {}
    with pytest.raises(Conflict):
        engine.review(pin, "approve")
    engine.reconcile(pin, confirmed_missing=True)
    assert engine.store.pin(pin)["state"] == "pending"
    assert engine.publish(force=True) == {}


def test_backup_restores_catalogue_and_artwork(setup, tmp_path):
    engine, _ = setup
    pin = engine.generate(limit=1)[0]
    destination = tmp_path / "snapshot"
    backup(engine, destination)
    replica = Store(destination)
    assert replica.pin(pin)["title"] == engine.store.pin(pin)["title"]
    assert (
        replica.media(pin, "master").read_bytes()
        == engine.store.media(pin, "master").read_bytes()
    )


def test_persistent_job_deduplication(setup):
    engine, _ = setup
    jobs = Jobs(engine)
    job_id = jobs.submit("tick")
    assert jobs.submit("tick", job_id) == job_id
    with pytest.raises(Conflict):
        jobs.submit("publish", job_id)
    with engine.store.connect(write=True) as conn:
        conn.execute(
            "UPDATE config SET body=?", (Settings(paused=True).model_dump_json(),)
        )
    assert jobs.work_one()
    assert jobs.get(job_id)["result"] == {"paused": True}
    assert not Jobs(engine).work_one()


def test_dry_run_detects_missing_media(setup):
    engine, _ = setup
    pin = engine.generate(limit=1)[0]
    engine.review(pin, "approve")
    engine.store.media(pin, "preview").unlink()
    assert engine.publish(force=True) == {"invalid": 1}
    assert not engine.store.pin(pin)["simulated"]


def test_cloud_rejects_dashboard_without_credentials(setup, monkeypatch):
    engine, _ = setup
    monkeypatch.setenv("PIN_HOST_MODE", "cloud")
    with pytest.raises(RuntimeError):
        create_app(engine, job_key="", admin_password="")


def test_dashboard_reviews_and_dry_runs_through_forms(setup):
    engine, _ = setup
    engine.store.save_config(Settings(daily_count=1))
    headers = {"Authorization": "Bearer mock-scheduler-token"}
    with TestClient(create_app(engine, job_key="mock-scheduler-token")) as client:
        for page in (
            "",
            "review",
            "categories",
            "schedule",
            "providers",
            "history",
            "analytics",
            "logs",
            "settings",
            "configure/boards",
            "configure/styles",
            "configure/resolutions",
        ):
            assert client.get("/" + page).status_code == 200
        csrf = client.cookies["pin_csrf"]
        job = client.post("/jobs/run?action=generate", headers=headers)
        assert job.status_code == 202
        deadline = monotonic() + 15
        while monotonic() < deadline:
            status = client.get(
                "/jobs/status/" + job.json()["id"], headers=headers
            ).json()
            if status["state"] in ("complete", "failed"):
                break
            sleep(0.1)
        assert status["state"] == "complete" and status["result"]["generated"] == 1
        pin = engine.store.pins(("pending",))[0]
        page = client.get("/review")
        assert pin["title"] in page.text
        response = client.get(f"/media/{pin['id']}/preview")
        assert Image.open(BytesIO(response.content)).size == (1000, 1500)
        review = client.post(
            f"/reviews/{pin['id']}/approve", data={"csrf": csrf}, follow_redirects=False
        )
        assert review.status_code == 303
        assert engine.publish(force=True) == {"simulated": 1}
        assert engine.store.pin(pin["id"])["state"] == "approved"


def test_end_to_end_remote_image_keeps_original_bytes_and_disclosure(
    setup, monkeypatch
):
    engine, _ = setup
    endpoint = "https://images.example.test/render"
    monkeypatch.setenv("CUSTOM_API_KEY", "mock-provider-secret")
    monkeypatch.setenv("PIN_ALLOWED_PROVIDER_ENDPOINTS", endpoint)
    asset = BytesIO()
    Image.new("RGB", (600, 900), "#7c31e0").save(
        asset, format="JPEG", comment=b"provider marker"
    )
    original = asset.getvalue()
    calls = []

    def remote(request):
        calls.append(request.url.host)
        if request.url.host == "images.example.test":
            assert json.loads(request.content)["capability"] == "image"
            return httpx.Response(
                200, json={"image_base64": base64.b64encode(original).decode()}
            )
        payload = json.loads(request.content)
        assert payload["ai_disclosures"] == {"values": ["AI_MODIFIED"]}
        assert base64.b64decode(payload["media_source"]["data"]) == original
        return httpx.Response(201, json={"id": "817364"})

    client = httpx.Client(transport=httpx.MockTransport(remote))
    engine.broker.client = client
    engine.pinterest = Pinterest("mock-pin-secret", client)
    local = Provider(id="local", name="Local Python", kind="local", priority=999)
    custom = Provider(
        id="custom",
        name="Remote",
        kind="custom",
        endpoint=endpoint,
        models={"image": "synthetic"},
        cost_microusd={"image": 25},
        retries=0,
    )
    engine.store.save_config(
        Settings(
            dry_run=False,
            paid_enabled=True,
            daily_budget_microusd=25,
            providers=[custom, local],
        )
    )
    pin_id = engine.generate(limit=1)[0]
    pin = engine.store.pin(pin_id)
    assert (pin["native_width"], pin["native_height"]) == (600, 900)
    assert engine.store.media(pin_id, "original").read_bytes() == original
    with Image.open(engine.store.media(pin_id, "master")) as master:
        assert master.size == (2560, 3840)
    engine.review(pin_id, "approve", "12345")
    assert engine.publish(force=True) == {"published": 1}
    assert calls == ["images.example.test", "api.pinterest.com"]
