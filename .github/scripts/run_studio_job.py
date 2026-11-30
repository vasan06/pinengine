"""Send one authenticated, repeatable scheduling request from GitHub Actions."""

import json
import os
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import NAMESPACE_URL, uuid5

JOB_ID = re.compile(r"^[a-f0-9]{32}$")
ACTIONS = {"tick", "generate", "publish"}
RETRYABLE = {408, 429, 500, 502, 503, 504}


class DispatchError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class StudioClient:
    def __init__(self, url, token, *, opener=None, sleep=time.sleep, clock=time.monotonic):
        try:
            origin = urlsplit(url)
            valid = (
                origin.scheme == "https"
                and origin.hostname
                and origin.port in (None, 443)
                and origin.path in ("", "/")
                and origin.username is None
                and origin.password is None
                and not origin.query
                and not origin.fragment
                and not any(character.isspace() for character in url)
            )
        except ValueError:
            valid = False
        if not valid:
            raise DispatchError("Set PIN_STUDIO_URL to the service's HTTPS origin")
        if len(token) < 24 or not token.isascii() or any(character.isspace() for character in token):
            raise DispatchError("Set PIN_JOB_TOKEN to the same URL-safe token on the host and in GitHub Secrets")
        self.url = url.rstrip("/")
        self.token = token
        self.open = opener or build_opener(NoRedirect()).open
        self.sleep = sleep
        self.clock = clock

    def request(self, method, path):
        req = Request(
            self.url + path,
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"},
        )
        for attempt in range(3):
            try:
                with self.open(req, timeout=8) as response:
                    data = response.read(16_385)
                if len(data) > 16_384:
                    raise DispatchError("Unexpected response size from Pin Studio")
                item = json.loads(data)
                if not isinstance(item, dict):
                    raise DispatchError("Unexpected response from Pin Studio")
                return item
            except HTTPError as error:
                error.close()
                problem = f"Pin Studio returned HTTP {error.code}"
                retry = error.code in RETRYABLE
            except (TimeoutError, URLError, OSError):
                problem = "Connection to Pin Studio failed"
                retry = True
            except (ValueError, TypeError) as error:
                raise DispatchError("Invalid JSON response from Pin Studio") from error
            if attempt == 2 or not retry:
                raise DispatchError(problem)
            self.sleep(2**attempt)
        raise AssertionError("Unreachable request state")

    def submit(self, action, job_id):
        if action not in ACTIONS or not JOB_ID.fullmatch(job_id):
            raise DispatchError("Invalid job action or ID")
        query = urlencode({"action": action, "job_id": job_id})
        result = self.request("POST", "/jobs/run?" + query)
        if result.get("id") != job_id:
            raise DispatchError("Pin Studio returned a different job ID")
        return job_id

    def wait(self, job_id, seconds):
        deadline = self.clock() + seconds
        while self.clock() < deadline:
            result = self.request("GET", "/jobs/status/" + job_id)
            state = result.get("state")
            if result.get("id") != job_id or state not in ("queued", "running", "complete", "failed"):
                raise DispatchError("Pin Studio returned an invalid job state")
            if state in ("complete", "failed"):
                return state
            wait = min(8, deadline - self.clock())
            if wait > 0:
                self.sleep(wait)
        return "running"


def main():
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run = os.environ.get("GITHUB_RUN_ID", "")
    action = os.environ.get("PIN_JOB_ACTION", "tick")
    manual = os.environ.get("PIN_JOB_EVENT") == "workflow_dispatch"
    if not repo or not run:
        print("GitHub run metadata is required.", file=sys.stderr)
        return 1
    # A GitHub rerun keeps GITHUB_RUN_ID, so loss of acknowledgement cannot queue a second job.
    job_id = uuid5(NAMESPACE_URL, f"github:{repo}:{run}").hex
    try:
        client = StudioClient(os.environ.get("PIN_STUDIO_URL", ""), os.environ.get("PIN_JOB_TOKEN", ""))
        client.submit(action, job_id)
        print(f"Pin Studio accepted {action} job {job_id}.", flush=True)
        result = client.wait(job_id, 480 if manual else 80)
    except DispatchError as exc:
        print(f"{exc}. Job reference {job_id}.", file=sys.stderr)
        return 1
    if result == "failed":
        print("The service reported a failed job. See Recent jobs and Error logs.", file=sys.stderr)
        return 1
    if result == "running":
        print("The service will continue processing the saved job. Check Recent jobs for the result.")
        return 1 if manual else 0
    print("Pin Studio finished the job. Review delivery outcomes in the dashboard.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

