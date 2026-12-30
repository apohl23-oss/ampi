""".github/scripts/ci_retry.py and .github/workflows/ci-retry.yml: a red CI run is re-run only when its failed jobs
never got a hosted runner, at most a few times, never when a real failure or a newer run decides it."""

import importlib.util
import io
import re
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("ci_retry", ROOT / ".github" / "scripts" / "ci_retry.py")
ci_retry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci_retry)

NOTE = "The job was not acquired by Runner of type hosted even after multiple attempts"
STEPS = [{"name": "Set up job"}, {"name": "Run python -m pytest -q"}, {"name": "Complete job"}]


def job(job_id, conclusion="success", steps=STEPS):
    return {"id": job_id, "conclusion": conclusion, "steps": list(steps)}


def no_runner(job_id):
    return job(job_id, "cancelled", [])


class FakeGitHub:
    """One CI run (id 7) as the REST API shows it. outcomes: the jobs of each attempt (the last one repeats);
    notes: annotations per job id (default: GitHub's no-runner note); newer: a newer run of the branch exists;
    polls: how many polls a re-run attempt stays queued."""

    def __init__(self, outcomes, notes=None, newer=False, polls=1):
        self.outcomes, self.notes, self.newer, self.polls = outcomes, notes or {}, newer, polls
        self.attempt, self.pending, self.calls = 1, 0, []

    def __call__(self, method, path):
        self.calls.append((method, path))
        if method == "POST":
            assert path == "/actions/runs/7/rerun-failed-jobs"
            self.attempt, self.pending = self.attempt + 1, self.polls
            return {}
        if path == "/actions/runs/7":
            status = "queued" if self.pending else "completed"
            self.pending = max(0, self.pending - 1)
            return {"id": 7, "run_attempt": self.attempt, "status": status, "workflow_id": 3,
                    "head_branch": "main", "event": "push"}
        if path.startswith("/actions/runs/7/jobs?"):
            assert "filter=latest" in path
            return {"jobs": self.outcomes[min(self.attempt, len(self.outcomes)) - 1]}
        if path.startswith("/check-runs/"):
            return [{"message": text} for text in self.notes.get(int(path.split("/")[2]), [NOTE])]
        if path.startswith("/actions/workflows/3/runs?"):
            assert "branch=main" in path and "event=push" in path
            return {"workflow_runs": [{"id": 7}] + ([{"id": 9}] if self.newer else [])}
        raise AssertionError(f"unexpected call {method} {path}")

    @property
    def reruns(self):
        return sum(method == "POST" for method, _ in self.calls)


class Clock:
    def __init__(self):
        self.t, self.sleeps = 0.0, []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds

    def now(self):
        return self.t


def run(fake, said=None):
    clock = Clock()
    said = [] if said is None else said
    result = ci_retry.retry(fake, 7, sleep=clock.sleep, now=clock.now, say=said.append)
    return result, clock


@pytest.mark.parametrize("jobs, notes, expected", [
    ([job(1), job(2, "skipped")], {}, "green"),
    ([job(1), no_runner(2)], {}, "capacity"),
    ([no_runner(1), no_runner(2)], {}, "capacity"),
    ([job(1, "failure"), job(2)], {}, "real"),
    ([job(1, "cancelled")], {}, "real"),                    # cancelled after it ran steps (timeout, by hand)
    ([no_runner(1)], {1: []}, "real"),                      # cancelled by a person while it was still queued
    ([no_runner(1)], {1: ["Some other note"]}, "real"),
    ([no_runner(1), job(2, "failure")], {}, "real"),        # a real failure decides the run, retry or not
])
def test_verdict(jobs, notes, expected):
    assert ci_retry.verdict(jobs, lambda job_id: notes.get(job_id, [NOTE])) == expected


def test_jobs_no_runner_took_are_re_run_until_the_run_is_green():
    fake = FakeGitHub([[job(1), no_runner(2), no_runner(3)], [job(1), job(2), job(3)]])
    result, clock = run(fake)
    assert result == "green"
    assert fake.reruns == 1
    assert clock.sleeps[0] == ci_retry.PAUSE_S              # the pause comes before the re-run


def test_a_real_failure_is_left_alone():
    fake = FakeGitHub([[job(1, "failure"), no_runner(2)]])
    result, clock = run(fake)
    assert result == "real"
    assert fake.reruns == 0 and clock.sleeps == []


def test_a_green_run_needs_nothing():
    fake = FakeGitHub([[job(1), job(2)]])
    assert run(fake)[0] == "green"
    assert fake.reruns == 0


def test_it_gives_up_after_the_last_attempt():
    fake = FakeGitHub([[job(1), no_runner(2)]])             # no runner ever takes job 2
    said = []
    result, _ = run(fake, said)
    assert result == "gave-up"
    assert fake.reruns == ci_retry.MAX_ATTEMPTS - 1
    assert fake.attempt == ci_retry.MAX_ATTEMPTS
    assert said[-1].startswith("::warning::")


def test_a_newer_run_of_the_branch_covers_this_one():
    fake = FakeGitHub([[job(1), no_runner(2)]], newer=True)
    assert run(fake)[0] == "superseded"
    assert fake.reruns == 0


def test_an_attempt_that_never_finishes_ends_the_wait():
    fake = FakeGitHub([[no_runner(1)]], polls=10**9)
    result, clock = run(fake)
    assert result == "timeout"
    assert fake.reruns == 1
    assert clock.t <= ci_retry.PAUSE_S + ci_retry.ATTEMPT_LIMIT_S + ci_retry.POLL_S


def test_a_failed_poll_does_not_end_the_wait():
    fake = FakeGitHub([[no_runner(1)], [job(1)]])
    failures = [urllib.error.URLError("network down")]

    def flaky(method, path):
        if fake.pending and failures and path == "/actions/runs/7":
            raise failures.pop()
        return fake(method, path)

    clock = Clock()
    assert ci_retry.retry(flaky, 7, sleep=clock.sleep, now=clock.now, say=lambda text: None) == "green"
    assert failures == []


def test_the_client_posts_an_empty_object_and_reads_an_empty_answer(monkeypatch):
    seen = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout):
        seen.append(request)
        return Response(b"")

    monkeypatch.setattr(ci_retry.urllib.request, "urlopen", urlopen)
    api = ci_retry.github("t0ken", "owner/repo")
    assert api("POST", "/actions/runs/7/rerun-failed-jobs") == {}
    request = seen[0]
    assert request.full_url == "https://api.github.com/repos/owner/repo/actions/runs/7/rerun-failed-jobs"
    assert request.get_method() == "POST" and request.data == b"{}"
    assert request.get_header("Authorization") == "Bearer t0ken"


def test_main_needs_a_run_id_and_a_token(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    assert ci_retry.main(["7"]) == 2
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    assert ci_retry.main(["seven"]) == 2
    assert "ci_retry.py <run id>" in capsys.readouterr().out


def test_the_workflow_follows_ci_and_passes_the_run_id_safely():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    retry = (ROOT / ".github" / "workflows" / "ci-retry.yml").read_text(encoding="utf-8")
    ci_name = re.search(r"^name:\s*(.+)$", ci, re.M).group(1).strip()
    assert re.search(rf"workflows:\s*\[{re.escape(ci_name)}\]", retry)        # follows the CI workflow by name
    assert "types: [completed]" in retry
    assert "actions: write" in retry and "checks: read" in retry
    assert "head_repository.full_name == github.repository" in retry           # never a fork's run
    run_lines = [line for line in retry.splitlines() if line.strip().startswith("- run:")]
    # the run id reaches the shell through the environment, never as ${{ }} inside the command line
    assert run_lines == ['      - run: python3 .github/scripts/ci_retry.py "$RUN_ID"']
    assert "RUN_ID: ${{ github.event.workflow_run.id }}" in retry
