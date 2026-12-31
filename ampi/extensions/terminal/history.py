"""Sent history of the manual G-code terminal (ADR 0010 section 4).

One row per finished manual line in the extension's own table ``ext_terminal_sents``, created through
``ctx.db.ensure_schema`` so the name rule of ADR 0011 holds. Only lines that really reached the wire are
written (the service checks the manual ``sent`` entry first); replies, polls and refused lines never land
here. At most 500 rows per printer survive, newest first on read.
"""

from __future__ import annotations

import time
from typing import Any

KEEP_TERMINAL_SENTS = 500    # finished manual terminal lines kept per printer

SCHEMA = """
CREATE TABLE IF NOT EXISTS ext_terminal_sents (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, printer_id TEXT, command_id TEXT, line TEXT, outcome TEXT);
CREATE INDEX IF NOT EXISTS ext_terminal_sents_printer ON ext_terminal_sents (printer_id, id);
"""


class TerminalSentHistory:
    """The ``ext_terminal_sents`` table behind the extension context's database."""

    def __init__(self, ctx: Any) -> None:
        self._db = ctx.db
        self._db.ensure_schema(SCHEMA)

    def add_sent(self, printer_id: str, command_id: str, line: str, outcome: str,
                 ts: float | None = None) -> None:
        """One finished manual line (its reply is not stored); prune this printer to the newest 500 rows."""
        db = self._db
        lock = getattr(db, "_lock", None)
        conn = db.conn
        stamp = float(time.time() if ts is None else ts)

        def write() -> None:
            conn.execute("INSERT INTO ext_terminal_sents (ts, printer_id, command_id, line, outcome)"
                         " VALUES (?, ?, ?, ?, ?)", (stamp, printer_id, command_id, line, outcome))
            conn.execute("DELETE FROM ext_terminal_sents WHERE printer_id = ? AND id < "
                         "(SELECT id FROM ext_terminal_sents WHERE printer_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?)",
                              (printer_id, printer_id, KEEP_TERMINAL_SENTS - 1))

        if lock is None:
            write()
        else:
            with lock:
                write()

    # Short alias matching the old hub mixin's name.
    add = add_sent

    def recent_sents(self, printer_id: str, limit: int = 50) -> list[dict]:
        """A printer's finished terminal lines, newest first."""
        db = self._db
        lock = getattr(db, "_lock", None)
        conn = db.conn

        def read() -> list:
            return conn.execute(
                "SELECT id, ts, printer_id, command_id, line, outcome FROM ext_terminal_sents"
                " WHERE printer_id = ? ORDER BY id DESC LIMIT ?", (printer_id, limit)).fetchall()

        rows = read() if lock is None else _locked(lock, read)
        return [{"id": row[0], "ts": row[1], "printer_id": row[2], "command_id": row[3],
                 "line": row[4], "outcome": row[5]} for row in rows]

    recent = recent_sents

    def recent_lines(self, printer_id: str, limit: int = 50) -> list[str]:
        """Just the sent lines, newest first, for the input's history list."""
        return [row["line"] for row in self.recent_sents(printer_id, limit)]


def _locked(lock, fn):
    with lock:
        return fn()
