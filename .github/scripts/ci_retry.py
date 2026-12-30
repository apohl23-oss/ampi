"""Put CI jobs back into the queue that GitHub cancelled because no hosted runner took them (macOS above all).

GitHub offers no way to ask whether a hosted runner is free: a queued job waits, and when no runner takes it within
about 15 minutes GitHub cancels it with the annotation "The job was not acquired by Runner of type hosted even after
multiple attempts". Such a job ran no step, so it says nothing about the code. .github/workflows/ci-retry.yml runs
this script after every red CI run of this repository, and it re-runs exactly those jobs:

- only when every job that did not pass ran no step and carries that annotation; a real failure, a timeout or a run
  someone cancelled while it was queued leaves the run red and untouched;
- not when a newer CI run of the same branch and event exists (it covers this one and needs the runners more);
- after a pause, at most MAX_ATTEMPTS attempts of the run in all, each awaited before the next decision.

    python .github/scripts/ci_retry.py <run id>      (GITHUB_TOKEN and GITHUB_REPOSITORY from the environment)
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

MARK = "not acquired by Runner"     # GitHub's own note on a job no hosted runner took
MAX_ATTEMPTS = 4                    # the first run and three retries
PAUSE_S = 300                       # before a retry, so the queue can clear a little
POLL_S = 60
ATTEMPT_LIMIT_S = 45 * 60           # one attempt: up to 15 minutes in the queue plus the tests, with room
PASSED = ("success", "skipped", "neutral")

Api = Callable[[str, str], Any]


def verdict(jobs: list[dict], annotations: Callable[[int], list[str]]) -> str:
    """Of a finished attempt: "green" when every job passed, "capacity" when every job that did not pass never got
    a runner (no step, GitHub's note), else "real". annotations(job id) gives the messages of that job."""
    failed = [job for job in jobs if job.get("conclusion") not in PASSED]
    if not failed:
        return "green"
    for job in failed:
        if job.get("steps") or not any(MARK in text for text in annotations(job["id"])):
            return "real"
    return "capacity"


def superseded(api: Api, run: dict) -> bool:
    """A newer run of the same workflow, branch and event exists."""
    query = urllib.parse.urlencode({"branch": run.get("head_branch") or "", "event": run.get("event") or "",
                                    "per_page": 5})
    newer = api("GET", f"/actions/workflows/{run['workflow_id']}/runs?{query}").get("workflow_runs") or []
    return any(other["id"] > run["id"] for other in newer)


def _attempt_verdict(api: Api, run_id: int) -> str:
    jobs = api("GET", f"/actions/runs/{run_id}/jobs?filter=latest&per_page=100").get("jobs") or []
    return verdict(jobs, lambda job_id: [str(note.get("message") or "")
                                         for note in api("GET", f"/check-runs/{job_id}/annotations")])


def _await_attempt(api: Api, run_id: int, attempt: int, sleep: Callable[[float], None],
                   now: Callable[[], float]) -> bool:
    """Wait until the given attempt of the run has finished; False when it takes longer than ATTEMPT_LIMIT_S."""
    deadline = now() + ATTEMPT_LIMIT_S
    while now() < deadline:
        sleep(POLL_S)
        try:
            run = api("GET", f"/actions/runs/{run_id}")
        except (urllib.error.URLError, TimeoutError):
            continue                                # one failed poll is no reason to give up
        if run.get("run_attempt") == attempt and run.get("status") == "completed":
            return True
    return False


def retry(api: Api, run_id: int, *, sleep: Callable[[float], None] = time.sleep,
          now: Callable[[], float] = time.monotonic, say: Callable[[str], None] = print) -> str:
    """Re-run the jobs of a finished run that no runner took, until it is decided. Returns "green", "real",
    "superseded", "gave-up" or "timeout"."""
    while True:
        run = api("GET", f"/actions/runs/{run_id}")
        attempt = int(run.get("run_attempt") or 1)
        result = _attempt_verdict(api, run_id)
        if result != "capacity":
            say(f"attempt {attempt}: {'all jobs passed' if result == 'green' else 'a real failure'}; nothing to do")
            return result
        if attempt >= MAX_ATTEMPTS:
            say(f"::warning::no hosted runner took the failed jobs in {attempt} attempts; re-run them by hand")
            return "gave-up"
        say(f"attempt {attempt}: no hosted runner took the failed jobs; re-running them in {PAUSE_S // 60} min")
        sleep(PAUSE_S)
        if superseded(api, run):
            say("a newer run of this branch exists; it covers this one")
            return "superseded"
        api("POST", f"/actions/runs/{run_id}/rerun-failed-jobs")
        if not _await_attempt(api, run_id, attempt + 1, sleep, now):
            say(f"::warning::attempt {attempt + 1} did not finish within {ATTEMPT_LIMIT_S // 60} min")
            return "timeout"


def github(token: str, repo: str) -> Api:
    """A minimal client for the REST API of one repository."""
    def call(method: str, path: str) -> Any:
        data = b"{}" if method == "POST" else None
        request = urllib.request.Request(f"https://api.github.com/repos/{repo}{path}", method=method, data=data,
                                         headers={"Authorization": f"Bearer {token}",
                                                  "Accept": "application/vnd.github+json",
                                                  "Content-Type": "application/json",
                                                  "X-GitHub-Api-Version": "2022-11-28",
                                                  "User-Agent": "ampi-ci-retry"})
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read()
        return json.loads(body) if body.strip() else {}
    return call


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if len(args) != 1 or not args[0].isdigit() or not token or not repo:
        print(__doc__)
        return 2
    retry(github(token, repo), int(args[0]))
    return 0                    # the CI run itself shows the outcome; this job only reports it


if __name__ == "__main__":
    sys.exit(main())
