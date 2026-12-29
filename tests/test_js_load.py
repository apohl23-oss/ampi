"""Load smoke test for the browser scripts (step 0 of the app.js split, D1).

Runs every script of ampi/web/index.html in load order in one node:vm context with a
recording stub DOM (tests/js/load_smoke.mjs) and fails when

* any script throws while loading (SyntaxError for a top-level name declared in two
  scripts, ReferenceError for a load-time call into a later script, ...), or
* the trace of load-time effects (listeners, DOM insertions incl. replaceChildren with
  every argument, timers, fetch/WebSocket/EventSource URLs) differs from the golden
  trace in tests/data/js_load_trace.json. The golden file holds the effects only --
  the synchronous "trace" and the "deferred" part (zero-delay setTimeout,
  queueMicrotask and requestAnimationFrame callbacks run once after the synchronous
  load, plus promise-continuation work) -- not the script list (D7; script tags are
  pinned by tests/test_script_tags.py). A rejected load-time promise or a throwing
  deferred callback is reported as a load error and fails here too.

This is the baseline every later move of app.js code into its own file must reproduce:
moving a block with load-time statements ahead of the rest changes the listener/DOM order
and shows up here (see TESTS.md of the step-0 job for the proofs).

Regenerate the golden trace with ``node tests/js/load_smoke.mjs --update`` or with
``pytest tests/test_js_load.py --update-js-trace`` (the golden is only rewritten when
the load had no errors). Skipped when node is not installed; fails when node is older
than v18 (the smoke script uses APIs/post-2022 semantics the golden relies on).
"""

import difflib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
SMOKE = ROOT / "tests" / "js" / "load_smoke.mjs"
GOLDEN = ROOT / "tests" / "data" / "js_load_trace.json"


def _node_major():
    out = subprocess.run([NODE, "--version"], capture_output=True, encoding="utf-8", timeout=30)
    m = re.match(r"v(\d+)", out.stdout.strip())
    return int(m.group(1)) if m else -1


def _run_smoke(update=False):
    cmd = [NODE, str(SMOKE)]
    if update:
        cmd.append(f"--update={GOLDEN}")
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, encoding="utf-8", timeout=120)
    try:
        got = json.loads(result.stdout)
    except json.JSONDecodeError:
        got = None
    assert got is not None, f"load smoke produced no JSON (rc={result.returncode}):\n{result.stderr}\n{result.stdout[-2000:]}"
    # A load error (throwing script, throwing deferred callback, rejected load-time
    # promise) is a failure with the structured report, not a bare nonzero exit.
    assert got["errors"] == [], f"a browser script failed while loading: {got['errors']}"
    assert result.returncode == 0, f"load smoke failed:\n{result.stderr}"
    return got


def _pretty(data):
    return json.dumps(data, indent=2, ensure_ascii=False).splitlines()


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_the_browser_scripts_load_without_error_and_match_the_golden_trace(request):
    major = _node_major()
    assert major >= 18, f"node >= 18 is required for the load smoke test, got major version {major}"
    # pytest_addoption is only honoured in conftest.py, so read the flag from the invocation args
    update = "--update-js-trace" in request.config.invocation_params.args
    got = _run_smoke(update=update)
    if update:
        return  # the golden file was just rewritten from this run
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    got_effects = {"trace": got["trace"], "deferred": got["deferred"]}
    if got_effects != want:
        diff = "\n".join(difflib.unified_diff(
            _pretty(want), _pretty(got_effects), fromfile="tests/data/js_load_trace.json (golden)",
            tofile="current load (actual)", lineterm=""))
        pytest.fail("the load trace changed; if the change is intended, regenerate the golden file "
                    "with `node tests/js/load_smoke.mjs --update`\n" + diff)
