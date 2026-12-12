"""Event and job history in SQLite (one file, ampi.db, in the data folder).

Replaces the earlier events.jsonl and jobs.jsonl: they are imported once on the first start and then renamed to
*.jsonl.imported. SQLite keeps statistics and the event list fast with many printers and years of history, and the
module from the standard library needs no extra dependency.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from .storage import read_jsonl

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, printer_id TEXT, kind TEXT, severity TEXT, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, printer_id TEXT, printer TEXT, file TEXT, started REAL, ended REAL,
    duration_s REAL, result TEXT, filament_mm REAL);
CREATE INDEX IF NOT EXISTS jobs_printer ON jobs (printer_id, ended);
"""
JOB_FIELDS = ("printer_id", "printer", "file", "started", "ended", "duration_s", "result", "filament_mm")
JOB_INSERT = f"INSERT INTO jobs ({', '.join(JOB_FIELDS)}) VALUES ({', '.join('?' * len(JOB_FIELDS))})"
EVENT_INSERT = "INSERT INTO events (ts, printer_id, kind, severity, data) VALUES (?, ?, ?, ?, ?)"
KEEP_EVENTS = 100_000        # oldest events beyond this are deleted; jobs are kept


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)   # autocommit
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def _many(self, sql: str, rows: list[tuple]) -> None:
        with self._lock:
            self.conn.execute("BEGIN")
            try:
                self.conn.executemany(sql, rows)
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def count(self, table: str) -> int:
        assert table in ("events", "jobs")
        with self._lock:
            return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # --- Events -----------------------------------------------------------
    @staticmethod
    def _event_row(record: dict) -> tuple:
        return (float(record.get("ts") or time.time()), record.get("printer_id"), record.get("kind"),
                record.get("severity"), json.dumps(record, ensure_ascii=False))

    def add_event(self, record: dict) -> None:
        with self._lock:
            self.conn.execute(EVENT_INSERT, self._event_row(record))

    def recent_events(self, limit: int = 200) -> list[dict]:
        """The newest events, oldest first."""
        with self._lock:
            rows = self.conn.execute("SELECT data FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [json.loads(data) for (data,) in reversed(rows)]

    def prune_events(self, keep: int = KEEP_EVENTS) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM events WHERE id < (SELECT id FROM events ORDER BY id DESC "
                              "LIMIT 1 OFFSET ?)", (keep - 1,))

    # --- Jobs -------------------------------------------------------------
    def add_job(self, record: dict) -> None:
        with self._lock:
            self.conn.execute(JOB_INSERT, tuple(record.get(k) for k in JOB_FIELDS))

    def recent_jobs(self, limit: int = 50) -> list[dict]:
        """The newest jobs, newest first."""
        with self._lock:
            rows = self.conn.execute(f"SELECT {', '.join(JOB_FIELDS)} FROM jobs ORDER BY id DESC LIMIT ?",
                                     (limit,)).fetchall()
        return [dict(zip(JOB_FIELDS, row)) for row in rows]

    def job_stats(self) -> dict[str, dict]:
        """Totals per printer; result codes as stored ("fertig", "abgebrochen", "Fehler")."""
        with self._lock:
            rows = self.conn.execute("""
                SELECT printer_id,
                       (SELECT printer FROM jobs j2 WHERE j2.printer_id = j.printer_id ORDER BY id DESC LIMIT 1),
                       COUNT(*), SUM(result = 'fertig'), SUM(result = 'abgebrochen'), SUM(result = 'Fehler'),
                       COALESCE(SUM(duration_s), 0), COALESCE(SUM(filament_mm), 0)
                FROM jobs j GROUP BY printer_id""").fetchall()
        out = {}
        for printer_id, printer, jobs, done, cancelled, failed, seconds, filament in rows:
            out[printer_id or "?"] = {
                "printer": printer or "", "jobs": jobs, "fertig": done or 0, "abgebrochen": cancelled or 0,
                "Fehler": failed or 0, "hours": round(seconds / 3600, 1), "filament_m": round(filament / 1000, 1),
                "success_rate": round(100 * (done or 0) / jobs) if jobs else None}
        return out

    # --- Import of the earlier JSONL files ----------------------------------
    def import_jsonl(self, events_path: Path, jobs_path: Path) -> None:
        if events_path.is_file() and self.count("events") == 0:
            self._many(EVENT_INSERT, [self._event_row(r) for r in read_jsonl(events_path)])
            events_path.replace(events_path.with_name(events_path.name + ".imported"))
        if jobs_path.is_file() and self.count("jobs") == 0:
            self._many(JOB_INSERT, [tuple(r.get(k) for k in JOB_FIELDS) for r in read_jsonl(jobs_path)])
            jobs_path.replace(jobs_path.with_name(jobs_path.name + ".imported"))
