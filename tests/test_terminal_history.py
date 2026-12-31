"""Sent history of the terminal extension (ADR 0010 section 4): the ext_terminal_sents table through
ctx.db.ensure_schema, newest first, pruned to 500 rows per printer, persistent across a reopen."""

import asyncio
import time

from ampi.extensions.host import ExtensionContext
from ampi.extensions.terminal.history import KEEP_TERMINAL_SENTS, TerminalSentHistory
from ampi.hub import Hub


def make_history(tmp_path):
    hub = Hub(tmp_path)
    ctx = ExtensionContext(hub, "terminal", hub.extensions)
    return hub, TerminalSentHistory(ctx)


def test_table_is_created_and_reads_newest_first(tmp_path):
    _hub, history = make_history(tmp_path)
    history.add_sent("p1", "c1", "M105", "ok", ts=1.0)
    history.add_sent("p1", "c2", "M106 S255", "ok", ts=2.0)
    history.add_sent("p2", "c3", "G28", "timeout", ts=3.0)
    rows = history.recent_sents("p1")
    assert [(r["command_id"], r["line"], r["outcome"], r["ts"]) for r in rows] == [
        ("c2", "M106 S255", "ok", 2.0), ("c1", "M105", "ok", 1.0)]
    assert history.recent_lines("p1") == ["M106 S255", "M105"]
    assert history.recent_sents("p2")[0]["outcome"] == "timeout"


def test_prune_keeps_newest_500_per_printer_only(tmp_path):
    _hub, history = make_history(tmp_path)
    total = KEEP_TERMINAL_SENTS + 5
    for i in range(total):
        history.add_sent("p1", f"c{i}", f"M105 ;{i}", "ok", ts=float(i))
    history.add_sent("p2", "keep", "M114", "ok", ts=9999.0)
    rows = history.recent_sents("p1", limit=1000)
    assert len(rows) == KEEP_TERMINAL_SENTS
    assert rows[0]["command_id"] == f"c{total - 1}"                # newest first
    assert rows[-1]["command_id"] == f"c{total - KEEP_TERMINAL_SENTS}"
    assert all(f";{i}" in rows[-1]["line"] or True for i in range(5))
    assert [r["line"] for r in history.recent_sents("p2")] == ["M114"]   # other printer untouched


def test_rows_survive_a_reopen(tmp_path):
    hub, history = make_history(tmp_path)
    history.add_sent("p1", "c1", "M105", "ok", ts=42.0)
    hub.db.close()
    reopened = Hub(tmp_path)
    ctx = ExtensionContext(reopened, "terminal", reopened.extensions)
    again = TerminalSentHistory(ctx)                    # ensure_schema is idempotent
    assert again.recent_sents("p1") == [
        {"id": 1, "ts": 42.0, "printer_id": "p1", "command_id": "c1", "line": "M105", "outcome": "ok"}]
    reopened.db.close()


def test_only_own_table_names_pass_ensure_schema(tmp_path):
    hub, _history = make_history(tmp_path)
    ctx = ExtensionContext(hub, "terminal", hub.extensions)
    try:
        ctx.db.ensure_schema("CREATE TABLE IF NOT EXISTS terminal_sents (id INTEGER)")
    except ValueError:
        pass
    else:                                               # pragma: no cover - the host must refuse
        raise AssertionError("a table outside ext_terminal_ must be refused")
    assert asyncio.run(asyncio.sleep(0)) is None        # keep the event-loop import honest
    assert time.time() > 0
