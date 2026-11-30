import importlib.util
import io
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest


@pytest.fixture
def scheduler():
    path = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "run_studio_job.py"
    if not path.is_file():
        pytest.fail("The GitHub scheduling client is missing")
    spec = importlib.util.spec_from_file_location("scheduler_client", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Reply(io.BytesIO):
    def __init__(self, value):
        super().__init__(json.dumps(value).encode())


def test_submit_retry_reuses_the_same_id(scheduler):
    token = "example-long-secret-token"
    calls = []

    def opener(req, timeout):
        calls.append((req.full_url, req.get_method(), req.get_header("Authorization")))
        if len(calls) == 1:
            raise HTTPError(req.full_url, 503, "unavailable", {}, None)
        return Reply({"id": "a" * 32})

    client = scheduler.StudioClient("https://studio.example.org/", token, opener=opener, sleep=lambda _: None)
    assert client.submit("generate", "a" * 32) == "a" * 32
    assert calls == [
        ("https://studio.example.org/jobs/run?action=generate&job_id=" + "a" * 32, "POST", "Bearer " + token),
        ("https://studio.example.org/jobs/run?action=generate&job_id=" + "a" * 32, "POST", "Bearer " + token),
    ]


def test_refuses_to_forward_token_on_redirect(scheduler):
    redirect = scheduler.NoRedirect()
    assert redirect.redirect_request(None, None, 307, "", {}, "https://other.example") is None


@pytest.mark.parametrize("url",["http://studio.example.org","https://u:p@studio.example.org","https://studio.example.org/path"])
def test_requires_clean_https_origin(scheduler,url):
    with pytest.raises(scheduler.DispatchError,match="HTTPS"):
        scheduler.StudioClient(url,"example-long-secret-token")


def test_job_wait_reports_only_service_state(scheduler):
    job = "a" * 32
    tokens = iter([Reply({"id": job, "state": "queued"}),Reply({"id": job, "state": "failed", "result": {"message": "private diagnostic"}})])
    client = scheduler.StudioClient("https://studio.example.org","example-long-secret-token",
                                    opener=lambda *_args, **_kwargs: next(tokens),sleep=lambda _: None)
    assert client.wait(job,10) == "failed"

