from datetime import datetime, timezone
from secrets import token_hex

import httpx
import pytest
from PIL import Image

from pinengine.art import render, fingerprint, vector
from pinengine.config import Settings
from pinengine.engine import Engine
from pinengine.store import Store
from pinengine.pinterest import Pinterest
from pinengine.web import create_app
from fastapi.testclient import TestClient


@pytest.fixture
def engine(tmp_path):
    return Engine(
        Store(tmp_path), clock=lambda: datetime(2026, 11, 30, 5, tzinfo=timezone.utc)
    )


def test_default_is_local_and_simulated():
    config = Settings()
    assert config.daily_count == 5
    assert config.dry_run and not config.paid_enabled
    assert all(not p.enabled for p in config.providers if p.kind != "local")


def test_native_master():
    image = render("orbit", "ultraviolet", 42, (2560, 3840), "Test")
    assert image.size == (2560, 3840)
    assert fingerprint(image) == fingerprint(image.copy())


def test_svg_blocks_external_resources():
    with pytest.raises(ValueError):
        vector(
            '<svg xmlns="http://www.w3.org/2000/svg"><image href="https://example.com/x"/></svg>',
            (90, 120),
        )


def test_approval_and_dry_run(engine):
    engine.generate(limit=1)
    pin = engine.store.pins()[0]
    assert Image.open(engine.store.media(pin["id"], "preview")).size == (1000, 1500)
    assert engine.publish(force=True) == {}
    engine.review(pin["id"], "approve")
    assert engine.publish(force=True) == {"simulated": 1}
    assert engine.store.pin(pin["id"])["state"] == "approved"
    assert engine.publish(force=True) == {}


def test_ambiguous_send_is_not_retried(engine):
    engine.store.save_config(Settings(dry_run=False))
    engine.generate(limit=1)
    pin = engine.store.pins()[0]
    engine.review(pin["id"], "approve", "123456")
    calls = []

    def respond(request):
        calls.append(request)
        raise httpx.ReadTimeout("network", request=request)

    engine.pinterest = Pinterest(
        "mock", httpx.Client(transport=httpx.MockTransport(respond))
    )
    assert engine.publish(force=True) == {"uncertain": 1}
    assert engine.publish(force=True) == {}
    assert len(calls) == 1


def test_dashboard_shows_dry_run(engine):
    with TestClient(create_app(engine, job_key=token_hex(24))) as client:
        assert "Dry run" in client.get("/").text
        assert client.post("/jobs/tick").status_code == 401
        assert client.post("/actions/generate").status_code == 403
