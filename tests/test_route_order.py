"""Safety net: route/middleware/signal order of the built app stays fixed.

Step 0 of the modularisation (D1/D3).  Splitting ``create_app()`` must not
reorder a single registration, so this test records, in order:

* for each entry of ``app.router.routes()``: HTTP method, the resource's
  canonical path (for a static resource, which has no canonical path under
  that name in all aiohttp versions, its name/prefix fallback), and the
  handler's ``__name__`` (never ``__module__`` -- that changes on a move);
* the names in ``app.middlewares``;
* the handler ``__name__``s of ``on_startup``, ``on_cleanup``,
  ``on_shutdown`` and ``on_response_prepare``, in order.

The app is built the way the tests build it (``tests/test_server.py``:
``create_app(Hub(tmp_path))``) but never started, so no network is touched
and no handler runs.

Regenerate the golden file after an intended change with::

    python -m tests.test_route_order --update

(from the repository root, with the project's environment).  On mismatch the
test prints a readable unified diff against ``tests/data/routes.json``.
"""

import difflib
import json
import sys
from pathlib import Path

from ampi.hub import Hub
from ampi.web import create_app

GOLDEN = Path(__file__).resolve().parent / "data" / "routes.json"


def _handler_name(handler):
    return getattr(handler, "__name__", type(handler).__name__)


def _resource_path(resource):
    canonical = getattr(resource, "canonical", None)
    if canonical:
        return canonical
    # Static resources: fall back to the resource name, then the prefix
    # aiohttp reports, both of which are move-stable.
    name = getattr(resource, "name", None)
    if name:
        return name
    info = resource.get_info() if hasattr(resource, "get_info") else {}
    return info.get("prefix") or info.get("path") or ""


def route_snapshot(tmp_path):
    app = create_app(Hub(tmp_path))
    routes = [
        {
            "method": route.method,
            "path": _resource_path(route.resource),
            "handler": _handler_name(route.handler),
        }
        for route in app.router.routes()
    ]
    return {
        "routes": routes,
        "middlewares": [_handler_name(mw) for mw in app.middlewares],
        "on_startup": [_handler_name(h) for h in app.on_startup],
        "on_cleanup": [_handler_name(h) for h in app.on_cleanup],
        "on_shutdown": [_handler_name(h) for h in app.on_shutdown],
        "on_response_prepare": [_handler_name(h) for h in app.on_response_prepare],
    }


def _render(snapshot):
    return json.dumps(snapshot, indent=2, sort_keys=True) + "\n"


def test_route_order_matches_golden(tmp_path):
    expected_text = GOLDEN.read_text(encoding="utf-8")
    actual_text = _render(route_snapshot(tmp_path))
    if actual_text != expected_text:
        diff = "\n".join(
            difflib.unified_diff(
                expected_text.splitlines(),
                actual_text.splitlines(),
                fromfile="tests/data/routes.json (golden)",
                tofile="actual routes",
                lineterm="",
            )
        )
        raise AssertionError(
            "route/middleware/signal order changed; if intended, regenerate with "
            "`python -m tests.test_route_order --update`:\n" + diff
        )


def _main(argv):
    if argv != ["--update"]:
        print("usage: python -m tests.test_route_order --update", file=sys.stderr)
        return 2
    import shutil
    import tempfile

    # Not a TemporaryDirectory context: the Hub keeps its sqlite file open,
    # which Windows refuses to delete while the connection lives.
    directory = Path(tempfile.mkdtemp(prefix="ampi-routes-"))
    snapshot = route_snapshot(directory)
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN.write_text(_render(snapshot), encoding="utf-8", newline="\n")
    shutil.rmtree(directory, ignore_errors=True)
    print(f"wrote {GOLDEN}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
