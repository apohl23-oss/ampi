"""Print queue: one queue per printer, for series of the same part and for jobs handed in from outside (a web shop,
n8n, a script) over the REST API.

An entry is a checked file for one printer, printed `copies` times. After every print the printer waits until somebody
confirms that the plate is clear ("Platte frei"); that confirmation also starts the next print, which goes through the
same send-and-print path and G-code check as one started by hand. An entry that cannot start or whose print fails stops
that printer's queue (status "failed") until somebody retries or removes it – unattended printing never guesses.

Entries live in the table `queue` of ampi.db, their files in the data folder under queue/.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from .i18n import tr

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    printer_id TEXT NOT NULL, file TEXT NOT NULL, path TEXT NOT NULL,
    copies INTEGER NOT NULL DEFAULT 1, done INTEGER NOT NULL DEFAULT 0,
    position REAL NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
    mapping TEXT NOT NULL DEFAULT '{}', leveling INTEGER NOT NULL DEFAULT 0,
    reference TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', job TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL, updated REAL NOT NULL, flow_cali INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS queue_printer ON queue(printer_id, status, position);
"""
# Columns added after the first release, with their definition: a queue made before gets them on opening
ADDED_COLUMNS = {"flow_cali": "INTEGER NOT NULL DEFAULT 0"}
OPEN = ("waiting", "printing", "failed")          # still in the queue; "done" and "cancelled" are history
MAX_COPIES = 999
MAX_REFERENCE = 100
KEEP_FINISHED = 50                                # finished entries kept per printer for the list
NOT_PORTABLE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')   # not allowed in a Windows file name


class QueueError(ValueError):
    pass


def clean_reference(value) -> str:
    """An outside reference such as an order number: one line of plain text."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return "".join(ch for ch in text if ch.isprintable())[:MAX_REFERENCE]


def stored_name(entry_id: int, filename: str) -> str:
    """The name the queue keeps a file under in its folder: the entry's id and the file name, with every character
    Windows does not allow in a name replaced. Linux and macOS allow them, so without this a queue (and a backup of
    it) could not move to Windows. The name shown and sent to the printer stays the original one ("file")."""
    return f"{entry_id}-{NOT_PORTABLE.sub('_', filename)}".rstrip(". ") or str(entry_id)


def check_copies(value) -> int:
    try:
        copies = int(value)
    except (TypeError, ValueError):
        copies = 0
    if not 1 <= copies <= MAX_COPIES:
        raise QueueError(tr("Print between 1 and {max} copies.", max=MAX_COPIES))
    return copies


class PrintQueue:
    def __init__(self, db, folder: Path):
        self.db = db
        self.folder = folder
        with self._conn() as con:
            con.executescript(SCHEMA)
            have = {row[1] for row in con.execute("PRAGMA table_info(queue)")}
            for name, definition in ADDED_COLUMNS.items():
                if name not in have:
                    con.execute(f"ALTER TABLE queue ADD COLUMN {name} {definition}")
            self._portable_paths(con)

    def _portable_paths(self, con) -> None:
        """A file an older AMPI queued under a name Windows does not allow is renamed once (see stored_name), so a
        backup of the queue restores on every system. A failed rename stays as it was and is tried at the next start."""
        for entry_id, path in con.execute("SELECT id, path FROM queue WHERE path != ''").fetchall():
            if not NOT_PORTABLE.search(path) and path == path.rstrip(". "):
                continue
            name = NOT_PORTABLE.sub("_", path).rstrip(". ") or str(entry_id)
            source, target = self.folder / path, self.folder / name
            try:
                if source.exists():
                    if target.exists():
                        continue
                    os.replace(source, target)
            except OSError as exc:
                log.warning("Could not rename the queued file %s: %s", source, exc)
                continue
            con.execute("UPDATE queue SET path = ? WHERE id = ?", (name, entry_id))

    @contextmanager
    def _conn(self):
        """The database's one connection (autocommit) under its lock; never nest these blocks."""
        with self.db._lock:
            yield self.db.conn

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._conn() as con:
            cur = con.execute(sql, args)
            names = [c[0] for c in cur.description]
            rows = [dict(zip(names, row)) for row in cur.fetchall()]
        for row in rows:
            row["mapping"] = json.loads(row["mapping"] or "{}")
            row["leveling"] = bool(row["leveling"])
            row["flow_cali"] = bool(row["flow_cali"])
        return rows

    def _set(self, entry_id: int, **fields) -> dict:
        fields["updated"] = time.time()
        if "mapping" in fields:
            fields["mapping"] = json.dumps(fields["mapping"] or {})
        names = ", ".join(f"{k} = ?" for k in fields)
        with self._conn() as con:
            con.execute(f"UPDATE queue SET {names} WHERE id = ?", (*fields.values(), int(entry_id)))
        return self.get(entry_id)

    # --- Reading --------------------------------------------------------
    def get(self, entry_id: int) -> dict:
        rows = self._rows("SELECT * FROM queue WHERE id = ?", (int(entry_id),))
        if not rows:
            raise QueueError(tr("This queue entry does not exist (any more)."))
        return rows[0]

    def entries(self, printer_id: str | None = None) -> list[dict]:
        """Open entries in printing order, then the most recent finished ones."""
        where, args = ("WHERE printer_id = ?", (printer_id,)) if printer_id else ("", ())
        rows = self._rows(f"SELECT * FROM queue {where} ORDER BY printer_id, position", args)
        open_rows = [r for r in rows if r["status"] in OPEN]
        finished = sorted((r for r in rows if r["status"] not in OPEN), key=lambda r: r["updated"], reverse=True)
        return open_rows + finished[:KEEP_FINISHED]

    def open_count(self, printer_id: str) -> int:
        with self._conn() as con:
            return con.execute("SELECT COUNT(*) FROM queue WHERE printer_id = ? AND status IN ('waiting', 'printing')",
                               (printer_id,)).fetchone()[0]

    def printing(self, printer_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM queue WHERE printer_id = ? AND status = 'printing'", (printer_id,))
        return rows[0] if rows else None

    def head(self, printer_id: str) -> dict | None:
        """The entry whose turn it is: the first open one. A failed one at the top holds the queue."""
        rows = self._rows("SELECT * FROM queue WHERE printer_id = ? AND status IN ('waiting', 'printing', 'failed') "
                          "ORDER BY position LIMIT 1", (printer_id,))
        return rows[0] if rows else None

    def data(self, entry: dict) -> bytes:
        try:
            return (self.folder / entry["path"]).read_bytes()
        except OSError:
            raise QueueError(tr("The file of “{file}” is missing from the queue folder.", file=entry["file"])) from None

    # --- Changing -------------------------------------------------------
    def add(self, printer_id: str, filename: str, data: bytes, *, copies: int = 1, mapping: dict | None = None,
            leveling: bool = False, reference: str = "", flow_cali: bool = False) -> dict:
        copies = check_copies(copies)
        now = time.time()
        with self._conn() as con:
            last = con.execute("SELECT MAX(position) FROM queue WHERE printer_id = ?", (printer_id,)).fetchone()[0]
            cur = con.execute(
                "INSERT INTO queue (printer_id, file, path, copies, position, mapping, leveling, flow_cali, reference, "
                "created, updated) VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)",
                (printer_id, filename, copies, (last or 0) + 1, json.dumps(mapping or {}), int(bool(leveling)),
                 int(bool(flow_cali)), clean_reference(reference), now, now))
            entry_id = cur.lastrowid
        path = stored_name(entry_id, filename)
        self.folder.mkdir(parents=True, exist_ok=True)
        try:
            (self.folder / path).write_bytes(data)
        except OSError:
            with self._conn() as con:
                con.execute("DELETE FROM queue WHERE id = ?", (entry_id,))
            raise
        return self._set(entry_id, path=path)

    def remove(self, entry_id: int) -> dict:
        entry = self.get(entry_id)
        if entry["status"] == "printing":
            raise QueueError(tr("This entry is printing right now. Cancel the print first."))
        with self._conn() as con:
            con.execute("DELETE FROM queue WHERE id = ?", (int(entry_id),))
        (self.folder / entry["path"]).unlink(missing_ok=True)
        return entry

    def move(self, entry_id: int, step: int) -> dict:
        """One place up (step -1) or down (+1) among the waiting entries of its printer."""
        entry = self.get(entry_id)
        if entry["status"] not in ("waiting", "failed"):
            raise QueueError(tr("Only waiting entries can be moved."))
        rows = [r for r in self.entries(entry["printer_id"]) if r["status"] in ("waiting", "failed")]
        index = next(i for i, r in enumerate(rows) if r["id"] == entry["id"])
        other = index + (1 if step > 0 else -1)
        if not 0 <= other < len(rows):
            return entry
        self._set(rows[other]["id"], position=entry["position"])
        return self._set(entry["id"], position=rows[other]["position"])

    def retry(self, entry_id: int) -> dict:
        entry = self.get(entry_id)
        if entry["status"] != "failed":
            raise QueueError(tr("Only an entry that stopped can be tried again."))
        return self._set(entry_id, status="waiting", note="")

    def start_run(self, entry_id: int) -> dict:
        return self._set(entry_id, status="printing", note="", job="")

    def note_job(self, entry_id: int, job: str) -> dict:
        return self._set(entry_id, job=job)

    def fail(self, entry_id: int, note: str) -> dict:
        return self._set(entry_id, status="failed", note=note)

    def finish_run(self, entry_id: int) -> dict:
        """A copy printed: the entry is done after its last copy, else it waits for the next plate."""
        entry = self.get(entry_id)
        done = entry["done"] + 1
        return self._set(entry_id, done=done, status="done" if done >= entry["copies"] else "waiting", job="")
