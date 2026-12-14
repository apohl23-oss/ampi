"""Storage on the printers: the files AMPI sent itself, so that after their print it deletes only those, and the
per-printer settings for tidying up (config section "storage", by printer id).

A full card can stop a print: Bambu Studio leaves every print it sends in the printer's cache folder, and AMPI's own
uploads would pile up the same way. AMPI never guesses which other files are still wanted: it deletes a file of its
own after that file's print finished, files in the cache older than a set number of days if switched on, and whatever
a person picks in the storage view.
"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import contextmanager
from typing import AsyncIterator, Callable

from . import i18n

SCHEMA = """
CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    printer_id TEXT NOT NULL, path TEXT NOT NULL, job TEXT NOT NULL DEFAULT '', uploaded REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS uploads_printer ON uploads(printer_id, job);
"""
LINK_WINDOW_S = 900.0          # a print starting this long after AMPI sent a file is that file's print
KEEP_RECORDS_S = 30 * 86400    # records of uploads whose print never finished are dropped after this
MAX_CACHE_DAYS = 365
DEFAULT_SETTINGS = {"own_uploads": True, "cache_days": 0}
SANE_TIME = 946684800.0        # 2000-01-01: older dates mean the printer's clock was not set, so the age is unknown
CHECK_EVERY_S = 6 * 3600       # how often AMPI looks for old cache files
FIRST_CHECK_S = 120            # the first look, after AMPI started


def file_key(name: str) -> str:
    """A file name without folders and print extensions, lower case: "/cache/Clip_plate_1.gcode.3mf" → "clip_plate_1"."""
    base = str(name or "").replace("\\", "/").rpartition("/")[2].lower()
    for ext in (".gcode.3mf", ".3mf", ".gcode", ".bgcode"):
        if base.endswith(ext):
            return base[:-len(ext)]
    return base


def size_text(size: int) -> str:
    """Bytes as people read them: "180.4 MB" (with a decimal comma in German)."""
    value, unit = (size / 1e9, "GB") if size >= 1e9 else (size / 1e6, "MB")
    text = f"{value:.1f} {unit}"
    return text.replace(".", ",") if i18n.get_language() == "de" else text


def file_list(paths: list[str], shown: int = 4) -> str:
    """A few file names of a list of paths: "a.3mf, b.gcode … (+10)"."""
    names = [p.rpartition("/")[2] for p in paths]
    text = ", ".join(names[:shown])
    return text + (f" … (+{len(names) - shown})" if len(names) > shown else "")


def same_print(file_name: str, print_name: str) -> bool:
    """Whether a file can be the one a print uses. Generous on purpose: printers report the project ("clip") for a
    file "clip_plate_1.gcode", so one name starting with the other counts."""
    a, b = file_key(file_name), file_key(print_name)
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


class _Stopped(Exception):
    """The download ended early (the browser went away): the reading thread stops at its next block."""


async def stream_blocking(read: Callable[[Callable], None], ahead: int = 8) -> AsyncIterator:
    """Runs a blocking reader in a thread and yields what it hands over, in order: read(deliver) calls deliver(item)
    for each item (a download: its size first, then the blocks). At most `ahead` items wait in memory, so a slow
    browser slows the printer's transfer down instead of filling the memory; when the consumer stops early, the next
    deliver() raises and the reader ends its transfer."""
    loop = asyncio.get_running_loop()
    items: asyncio.Queue = asyncio.Queue()
    room = threading.Semaphore(ahead)
    stop = threading.Event()
    done = object()

    def deliver(item) -> None:
        while not room.acquire(timeout=0.5):
            if stop.is_set():
                raise _Stopped
        if stop.is_set():
            raise _Stopped
        loop.call_soon_threadsafe(items.put_nowait, item)

    def run() -> None:
        try:
            read(deliver)
            result = done
        except BaseException as exc:            # handed to the consumer, raised there
            result = exc
        if not stop.is_set():
            try:
                loop.call_soon_threadsafe(items.put_nowait, result)
            except RuntimeError:                # the event loop has ended meanwhile
                pass

    loop.run_in_executor(None, run)             # run() never raises: nothing to wait for when the consumer leaves
    try:
        while True:
            item = await items.get()
            room.release()
            if item is done:
                return
            if isinstance(item, BaseException):
                raise item
            yield item
    finally:
        stop.set()


def normalize_settings(value) -> dict:
    """One printer's storage settings: delete AMPI's own uploads after their print; delete cache files older than
    cache_days (0 = never)."""
    value = value if isinstance(value, dict) else {}
    try:
        days = int(float(value.get("cache_days") or 0))
    except (TypeError, ValueError):
        days = 0
    return {"own_uploads": bool(value.get("own_uploads", DEFAULT_SETTINGS["own_uploads"])),
            "cache_days": max(0, min(MAX_CACHE_DAYS, days))}


class UploadLog:
    def __init__(self, db):
        self.db = db
        with self._conn() as con:
            con.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        """The database's one connection (autocommit) under its lock; never nest these blocks."""
        with self.db._lock:
            yield self.db.conn

    def add(self, printer_id: str, path: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._conn() as con:
            con.execute("DELETE FROM uploads WHERE uploaded < ?", (now - KEEP_RECORDS_S,))
            con.execute("INSERT INTO uploads (printer_id, path, uploaded) VALUES (?, ?, ?)", (printer_id, path, now))

    def link(self, printer_id: str, job: str, filename: str, now: float | None = None) -> bool:
        """A print started: it belongs to the newest upload of that printer not yet linked whose name fits, if that
        came just before. Without a fitting name nothing is linked, so nothing gets deleted after the print."""
        now = time.time() if now is None else now
        if not job or not filename:
            return False
        with self._conn() as con:
            rows = con.execute("SELECT id, path FROM uploads WHERE printer_id = ? AND job = '' AND uploaded >= ? "
                               "ORDER BY uploaded DESC", (printer_id, now - LINK_WINDOW_S)).fetchall()
            row = next((r for r in rows if same_print(r[1], filename)), None)
            if row:
                con.execute("UPDATE uploads SET job = ? WHERE id = ?", (job, row[0]))
        return row is not None

    def paths(self, printer_id: str) -> set[str]:
        """Files on that printer AMPI sent itself and still knows of."""
        with self._conn() as con:
            rows = con.execute("SELECT path FROM uploads WHERE printer_id = ?", (printer_id,)).fetchall()
        return {r[0] for r in rows}

    def take(self, printer_id: str, job: str) -> list[str]:
        """The uploads of a finished print, forgotten here as they are handed out for deleting."""
        if not job:
            return []
        with self._conn() as con:
            rows = con.execute("SELECT path FROM uploads WHERE printer_id = ? AND job = ?", (printer_id, job)).fetchall()
            con.execute("DELETE FROM uploads WHERE printer_id = ? AND job = ?", (printer_id, job))
        return [r[0] for r in rows]
