"""Request and recovery contracts using only HTTP mock transports."""

import base64
import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from pinengine.config import CAPABILITIES, KEYS, Provider, Settings
from pinengine.pinterest import Pinterest, PublishError
from pinengine.providers import ADAPTERS, Broker
from pinengine.store import Store

ART = b"immutable test artwork"
ENCODED = base64.b64encode(ART).decode()
SIZE = (2560, 3840)
PROMPT = "Create a vivid landscape."
SECRET = "mock-credential"


def payload(request):
    return json.loads(request.content)


def provider(kind="openai", models=None, **kwargs):
    models = models or {"image": "test-image-model"}
    return Provider(
        id=kind,
        name=kind,
        kind=kind,
        cost_microusd=dict.fromkeys(models, 100),
        models=models,
        **kwargs,
    )


def adapter_run(kind, cap, model, mock, *, image=None, options=None, endpoint=""):
    config = provider(kind, {cap: model}, image_options=options or {}, endpoint=endpoint)
    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        return ADAPTERS[kind](config, SECRET, client).run(cap, model, PROMPT, SIZE, image)


@pytest.mark.parametrize(
    ("kind", "model", "host", "path", "response"),
    [
        ("openai", "gpt-image-1", "api.openai.com", "/v1/images/generations", {"data": [{"b64_json": ENCODED}]}),
        ("together", "black-forest-labs/FLUX.2-dev", "api.together.ai", "/v1/images/generations", {"data": [{"b64_json": ENCODED}]}),
        ("openrouter", "google/gemini-3.1-flash-image", "openrouter.ai", "/api/v1/chat/completions", {
            "choices": [{"message": {"images": [{"image_url": {"url": f"data:image/png;base64,{ENCODED}"}}]}}],
        }),
        ("custom", "team-render", "example.test", "/render", {"image_base64": ENCODED}),
    ],
)
def test_image_requests_parse_images(kind, model, host, path, response):
    def mock(request):
        assert (request.method, request.url.host, request.url.path) == ("POST", host, path)
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        body = payload(request)
        assert body["model"] == model
        if kind == "openrouter":
            assert body["messages"][0]["content"] == PROMPT
            assert "image" in body["modalities"]
        else:
            assert body["prompt"] == PROMPT
        if kind == "together":
            assert body["response_format"] == "base64"
        if kind == "custom":
            assert (body["width"], body["height"]) == SIZE
            assert body["capability"] == "image"
        return httpx.Response(200, json=response)

    endpoint = "https://example.test/render" if kind == "custom" else ""
    assert adapter_run(kind, "image", model, mock, endpoint=endpoint) == ART


@pytest.mark.parametrize(
    ("model", "image_config"),
    [
        ("gemini-2.5-flash-image", {"aspectRatio": "2:3"}),
        ("gemini-3.1-flash-image", {"aspectRatio": "2:3", "imageSize": "4K"}),
    ],
)
def test_gemini_uses_model_specific_image_sizes_and_ignores_thought_images(model, image_config):
    def mock(request):
        assert request.url.path == f"/v1beta/models/{model}:generateContent"
        assert request.headers["x-goog-api-key"] == SECRET
        assert payload(request)["generationConfig"]["imageConfig"] == image_config
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"thought": True, "inlineData": {"data": "dGhvdWdodA=="}},
            {"inlineData": {"data": ENCODED}},
        ]}}]})

    assert adapter_run("gemini", "image", model, mock) == ART


def test_gemini_vision_sends_inline_image():
    def mock(request):
        parts = payload(request)["contents"][0]["parts"]
        assert parts[1]["inlineData"] == {"mimeType": "image/jpeg", "data": ENCODED}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Assessment"}]}}]})

    assert adapter_run("gemini", "vision", "gemini-test", mock, image=ART) == "Assessment"


@pytest.mark.parametrize(("cap", "image", "text"), [
    ("text", None, "A concept"),
    ("vision", ART, "A visual assessment"),
    ("svg", None, "<svg/>"),
])
def test_claude_handles_concepts_vision_and_svg(cap, image, text):
    def mock(request):
        assert request.url == "https://api.anthropic.com/v1/messages"
        assert request.headers["x-api-key"] == SECRET
        assert request.headers["anthropic-version"]
        parts = payload(request)["messages"][0]["content"]
        assert parts[-1] == {"type": "text", "text": PROMPT}
        if image:
            assert parts[0]["source"] == {"type": "base64", "media_type": "image/jpeg", "data": ENCODED}
        return httpx.Response(200, json={"content": [{"type": "text", "text": text}]})

    assert "image" not in CAPABILITIES["anthropic"]
    assert adapter_run("anthropic", cap, "claude-test", mock, image=image) == text


def test_openai_vision_uses_completion_token_limit_and_image_url():
    def mock(request):
        assert request.url == "https://api.openai.com/v1/chat/completions"
        body = payload(request)
        assert body["max_completion_tokens"] == 1200
        assert body["messages"][0]["content"][1] == {
            "type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{ENCODED}"},
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": "Assessment"}}]})

    assert adapter_run("openai", "vision", "gpt-test", mock, image=ART) == "Assessment"


def test_stability_accepts_binary_multipart_image():
    def mock(request):
        assert request.url == "https://api.stability.ai/v2beta/stable-image/generate/sd3"
        assert request.headers["accept"] == "image/*"
        assert request.headers["content-type"].startswith("multipart/form-data;")
        assert b'name="model"\r\n\r\nsd3.5-large' in request.content
        assert b'name="output_format"\r\n\r\npng' in request.content
        return httpx.Response(200, content=ART, headers={"content-type": "image/png"})

    assert adapter_run("stability", "image", "sd3.5-large", mock) == ART


@pytest.mark.parametrize(
    ("endpoint", "url"),
    [
        ("", "https://router.huggingface.co/hf-inference/models/owner/model"),
        ("https://example.test/render", "https://example.test/render"),
    ],
)
def test_hugging_face_image_supports_routed_and_deployed_endpoints(endpoint, url):
    def mock(request):
        assert request.url == url
        assert payload(request)["inputs"] == PROMPT
        return httpx.Response(200, content=ART, headers={"content-type": "image/png"})

    assert adapter_run("huggingface", "image", "owner/model", mock, endpoint=endpoint) == ART


def test_hugging_face_text_uses_chat_facing_router():
    def mock(request):
        assert request.url == "https://router.huggingface.co/v1/chat/completions"
        assert payload(request)["model"] == "owner/model"
        return httpx.Response(200, json={"choices": [{"message": {"content": "A concept"}}]})

    assert adapter_run("huggingface", "text", "owner/model", mock) == "A concept"


@pytest.mark.parametrize(
    ("kind", "model", "post_url", "poll_url", "auth_header", "auth_value", "asset_url"),
    [
        ("flux", "flux-2-pro", "https://api.bfl.ai/v1/flux-2-pro", "https://eu.api.bfl.ai/v1/get_result?id=job",
         "x-key", SECRET, "https://delivery.bfl.ai/path?a=signed"),
        ("replicate", "owner/model", "https://api.replicate.com/v1/models/owner/model/predictions",
         "https://api.replicate.com/v1/predictions/job", "authorization", f"Bearer {SECRET}",
         "https://example.replicate.delivery/path"),
    ],
)
def test_async_providers_poll_once_per_interval_and_keep_download_unauthenticated(
    monkeypatch, kind, model, post_url, poll_url, auth_header, auth_value, asset_url,
):
    monkeypatch.setattr("pinengine.providers.time.sleep", lambda _duration: None)
    requests = []

    def mock(request):
        requests.append(request)
        if str(request.url) == post_url:
            body = payload(request)
            assert (body["prompt"] if kind == "flux" else body["input"]["prompt"]) == PROMPT
            assert request.headers[auth_header] == auth_value
            reply = (
                {"id": "job", "polling_url": poll_url} if kind == "flux"
                else {"id": "job", "status": "starting", "urls": {"get": poll_url}}
            )
        elif str(request.url) == poll_url:
            assert request.headers[auth_header] == auth_value
            if len(requests) == 2:
                reply = {"status": "Pending" if kind == "flux" else "processing"}
            else:
                reply = (
                    {"status": "Ready", "result": {"sample": asset_url}} if kind == "flux"
                    else {"status": "succeeded", "output": [asset_url]}
                )
        else:
            assert str(request.url) == asset_url
            assert auth_header not in request.headers
            return httpx.Response(200, content=ART)
        return httpx.Response(200, json=reply)

    assert adapter_run(kind, "image", model, mock) == ART
    assert [r.method for r in requests] == ["POST", "GET", "GET", "GET"]


def test_consumed_generation_is_not_retried_after_download_failure(tmp_path, monkeypatch):
    monkeypatch.setenv(KEYS["openai"], SECRET)
    monkeypatch.setattr("pinengine.providers.time.sleep", lambda _duration: None)
    requests = []
    url = "https://files.openai.com/item?signature=private"

    def mock(request):
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"data": [{"url": url}]})
        assert "authorization" not in request.headers
        return httpx.Response(429, text="private response")

    current = provider(retries=2)
    local = Provider(id="local", name="Local", kind="local", priority=100)
    cfg = Settings(providers=[current, local], paid_enabled=True, daily_budget_microusd=1000)
    store = Store(tmp_path)
    store.save_config(cfg)
    now = lambda: datetime(2026, 11, 30, tzinfo=ZoneInfo("Asia/Kolkata"))
    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        broker = Broker(store, now, client=client)
        assert broker.run(cfg, "image", PROMPT, SIZE, local=lambda: ART) == (ART, "local")
    assert [r.method for r in requests] == ["POST", "GET"]
    assert store.metrics("2026-11-30")["reserved"] == 100
    assert "private" not in str(store.events())


@pytest.mark.parametrize(("enabled", "budget"), [(False, 1000), (True, 99)])
def test_budget_and_paid_gates_fall_back_to_local_without_http(tmp_path, monkeypatch, enabled, budget):
    monkeypatch.setenv(KEYS["openai"], SECRET)
    local = Provider(id="studio-local", name="Local", kind="local", priority=100)
    cfg = Settings(providers=[provider(), local], paid_enabled=enabled, daily_budget_microusd=budget)
    store = Store(tmp_path)
    store.save_config(cfg)
    now = lambda: datetime(2026, 11, 30, tzinfo=ZoneInfo("Asia/Kolkata"))

    def fail(_request):
        pytest.fail("Paid call escaped gate")

    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        broker = Broker(store, now, client=client)
        assert broker.run(cfg, "image", PROMPT, SIZE, local=lambda: ART) == (ART, "studio-local")
        assert broker.health(local) == "ready"
    assert store.metrics("2026-11-30")["reserved"] == 0


def test_health_probe_uses_a_read_only_endpoint_without_spending(tmp_path, monkeypatch):
    monkeypatch.setenv(KEYS["openai"], SECRET)
    store = Store(tmp_path)

    def mock(request):
        assert (request.method, str(request.url)) == ("GET", "https://api.openai.com/v1/models")
        return httpx.Response(200, json={"data": []})

    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        broker = Broker(store, lambda: datetime.now(), client=client)
        assert broker.health(provider(), probe=True) == "reachable"


def test_provider_retries_only_a_rejected_attempt_and_reserves_each_try(tmp_path, monkeypatch):
    monkeypatch.setenv(KEYS["openai"], SECRET)
    monkeypatch.setattr("pinengine.providers.time.sleep", lambda _duration: None)
    requests = []
    store = Store(tmp_path)
    cfg = Settings(providers=[provider(retries=1)], paid_enabled=True, daily_budget_microusd=200)
    store.save_config(cfg)
    now = lambda: datetime(2026, 11, 30, tzinfo=ZoneInfo("Asia/Kolkata"))

    def mock(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, text=SECRET)
        return httpx.Response(200, json={"data": [{"b64_json": ENCODED}]})

    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        assert Broker(store, now, client=client).run(cfg, "image", PROMPT, SIZE) == (ART, "openai")
    assert [request.method for request in requests] == ["POST", "POST"]
    assert store.metrics("2026-11-30")["reserved"] == 200
    assert SECRET not in str(store.events())


def test_provider_download_rejects_off_domain_url():
    def mock(request):
        assert request.method == "POST"
        return httpx.Response(200, json={"data": [{"url": "https://files.openai.com.example.test/file"}]})

    from pinengine.providers import ProviderError

    with pytest.raises(ProviderError, match="Untrusted provider output URL"):
        adapter_run("openai", "image", "gpt-image-1", mock)


def test_malformed_image_response_uses_local_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv(KEYS["openai"], SECRET)
    store = Store(tmp_path)
    local = Provider(id="python", name="Local", kind="local", priority=100)
    cfg = Settings(providers=[provider(), local], paid_enabled=True, daily_budget_microusd=1000)
    store.save_config(cfg)
    now = lambda: datetime(2026, 11, 30, tzinfo=ZoneInfo("Asia/Kolkata"))

    def mock(request):
        return httpx.Response(200, json={"data": [123]})

    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        assert Broker(store, now, client=client).run(cfg, "image", PROMPT, SIZE, local=lambda: ART) == (ART, "python")


def test_unapproved_endpoint_override_never_sends_credential(tmp_path, monkeypatch):
    monkeypatch.setenv(KEYS["openai"], SECRET)
    monkeypatch.delenv("PIN_ALLOWED_PROVIDER_ENDPOINTS", raising=False)
    store = Store(tmp_path)
    remote = provider(endpoint="https://example.test/")
    cfg = Settings(providers=[remote], paid_enabled=True, daily_budget_microusd=1000)
    store.save_config(cfg)
    now = lambda: datetime(2026, 11, 30, tzinfo=ZoneInfo("Asia/Kolkata"))

    def fail(_request):
        pytest.fail("An unapproved endpoint received a request")

    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        broker = Broker(store, now, client=client)
        assert broker.run(cfg, "image", PROMPT, SIZE) == (None, None)
        assert broker.health(remote, probe=True) == "endpoint needs host approval"
    assert store.metrics("2026-11-30")["reserved"] == 0


def test_pinterest_payload_validates_missing_board_only_for_dry_run():
    pin = {"board": None, "title": "Title", "description": "Description", "alt": "An illustration"}
    with pytest.raises(PublishError, match="board"):
        Pinterest.payload(pin, ART, "image/png")
    assert "board_id" not in Pinterest.payload(pin, ART, "image/png", allow_missing_board=True)
    with pytest.raises(PublishError, match="title"):
        Pinterest.payload(dict(pin, board="123", title="x" * 101), ART, "image/png")


def test_pinterest_create_preserves_original_and_discloses_ai():
    def mock(request):
        assert (request.method, str(request.url)) == ("POST", "https://api.pinterest.com/v5/pins")
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        body = payload(request)
        assert body["board_id"] == "123"
        assert body["alt_text"] == "An illustration"
        assert body["ai_disclosures"] == {"values": ["AI_MODIFIED"]}
        assert body["media_source"] == {
            "source_type": "image_base64",
            "content_type": "image/png",
            "data": ENCODED,
        }
        return httpx.Response(201, json={"id": "82931"})

    pin = {"board": "123", "title": "Title", "description": "Description", "alt": "An illustration", "ai_generated": True}
    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        assert Pinterest(SECRET, client).create(pin, ART, "image/png") == "82931"


@pytest.mark.parametrize(("status", "outcome"), [(429, "retry"), (403, "failed"), (503, "uncertain"), (200, "uncertain")])
def test_pinterest_classifies_rate_limit_rejection_and_unknown_delivery(status, outcome):
    pin = {"board": "123", "title": "Title", "description": "Description", "alt": "Alt"}

    def mock(_request):
        return httpx.Response(status, json={"message": "Untrusted details"}, headers={"Retry-After": "90"})

    with httpx.Client(transport=httpx.MockTransport(mock)) as client, pytest.raises(PublishError) as caught:
        Pinterest(SECRET, client).create(pin, ART, "image/png")
    assert caught.value.outcome == outcome
    assert caught.value.delay == (90 if status == 429 else 0)
    assert "Untrusted" not in str(caught.value)


def test_pinterest_trends_and_analytics_use_official_queries():
    def mock(request):
        if request.url.path.startswith("/v5/trends"):
            assert request.url.path == "/v5/trends/keywords/US/top/growing"
            assert request.url.params["limit"] == "15"
            return httpx.Response(200, json={"trends": [{"keyword": "geometric poster", "time_series": {"d": 4}}]})
        assert request.url.path == "/v5/pins/82931/analytics"
        assert dict(request.url.params) == {
            "start_date": "2026-11-23", "end_date": "2026-11-29", "metric_types": "IMPRESSION,SAVE,OUTBOUND_CLICK",
        }
        return httpx.Response(200, json={"all": {"summary_metrics": {"SAVE": 4}}})

    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        pinterest = Pinterest(SECRET, client)
        assert pinterest.trends("US") == ["geometric poster"]
        assert pinterest.analytics("82931", date(2026, 11, 30)) == {"all": {"summary_metrics": {"SAVE": 4}}}

