"""Event and job history and calibration results in SQLite (one file, ampi.db, in the data folder).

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
CREATE TABLE IF NOT EXISTS calibrations (
    id INTEGER PRIMARY KEY, printer_id TEXT NOT NULL, at REAL NOT NULL, kind TEXT, target TEXT, ok INTEGER,
    data TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS calibrations_result ON calibrations (printer_id, at, target);
"""
JOB_FIELDS = ("printer_id", "printer", "file", "started", "ended", "duration_s", "result", "filament_mm")
JOB_INSERT = f"INSERT INTO jobs ({', '.join(JOB_FIELDS)}) VALUES ({', '.join('?' * len(JOB_FIELDS))})"
# Added later: a job is written when it starts (result NULL while it runs) and carries its own id, the spools that
# were loaded and whether its filament has been taken off them. Older databases get the columns on start.
JOB_COLUMNS = {"uid": "TEXT", "spools": "TEXT", "charged": "INTEGER NOT NULL DEFAULT 0",
               "report": "TEXT"}       # report: the AI watcher's report after the print (JSON)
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
        have = {row[1] for row in self.conn.execute("PRAGMA table_info(jobs)")}
        for name, kind in JOB_COLUMNS.items():
            if name not in have:
                self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")
        self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS jobs_uid ON jobs (uid)")
        self._calibrations_per_target()

    def _calibrations_per_target(self) -> None:
        """Calibration results were unique per printer and time; since one run may measure several targets (ADR 0004)
        they are unique per printer, time and target. An older database gets that index once, and a row without a
        target column the target its record names ("" for none: NULL would never conflict)."""
        columns = [row[2] for row in self.conn.execute("PRAGMA index_info(calibrations_result)")]
        if columns == ["printer_id", "at", "target"]:
            return
        self.conn.execute("BEGIN")
        try:
            for row_id, data in self.conn.execute("SELECT id, data FROM calibrations WHERE target IS NULL").fetchall():
                try:
                    record = json.loads(data)
                except ValueError:
                    record = None
                target = str(record.get("target") or "") if isinstance(record, dict) else ""
                self.conn.execute("UPDATE calibrations SET target = ? WHERE id = ?", (target, row_id))
            self.conn.execute("DROP INDEX IF EXISTS calibrations_result")
            self.conn.execute("CREATE UNIQUE INDEX calibrations_result ON calibrations (printer_id, at, target)")
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise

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

    def start_job(self, job: dict) -> None:
        """A job as it starts: no end and no result yet."""
        with self._lock:
            self.conn.execute("INSERT INTO jobs (uid, printer_id, printer, file, started, spools) VALUES (?, ?, ?, ?, ?, ?)",
                              (job["uid"], job["printer_id"], job["printer"], job["file"], job["started"],
                               json.dumps(job.get("spools") or {})))

    def finish_job(self, uid: str, record: dict) -> bool:
        """Writes the end of a running job; False if it was already finished (nothing is written twice)."""
        with self._lock:
            cur = self.conn.execute("UPDATE jobs SET started = COALESCE(started, ?), ended = ?, duration_s = ?, "
                                    "result = ?, filament_mm = ? WHERE uid = ? AND result IS NULL",
                                    (record.get("started"), record.get("ended"), record.get("duration_s"),
                                     record.get("result"), record.get("filament_mm"), uid))
            return cur.rowcount == 1

    def update_job_spools(self, uid: str, spools: dict) -> None:
        with self._lock:
            self.conn.execute("UPDATE jobs SET spools = ? WHERE uid = ?", (json.dumps(spools), uid))

    def running_jobs(self) -> list[dict]:
        """Jobs that have started but not ended, oldest first (e.g. prints that ran when AMPI stopped)."""
        with self._lock:
            rows = self.conn.execute("SELECT uid, printer_id, printer, file, started, spools FROM jobs "
                                     "WHERE result IS NULL AND uid IS NOT NULL ORDER BY id").fetchall()
        return [{"uid": uid, "printer_id": pid, "printer": printer, "file": file, "started": started,
                 "spools": json.loads(spools or "{}")} for uid, pid, printer, file, started, spools in rows]

    def recent_jobs(self, limit: int = 50) -> list[dict]:
        """The newest finished jobs, newest first; has_report: the AI watcher wrote a report for it."""
        with self._lock:
            rows = self.conn.execute(f"SELECT {', '.join(JOB_FIELDS)}, uid, report IS NOT NULL FROM jobs "
                                     "WHERE result IS NOT NULL ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(zip((*JOB_FIELDS, "uid"), row[:-1])), "has_report": bool(row[-1])} for row in rows]

    def set_job_report(self, uid: str, report: dict) -> None:
        with self._lock:
            self.conn.execute("UPDATE jobs SET report = ? WHERE uid = ?", (json.dumps(report, ensure_ascii=False), uid))

    def job_report(self, uid: str) -> dict | None:
        with self._lock:
            row = self.conn.execute("SELECT report, printer, file, result, started, ended FROM jobs WHERE uid = ?",
                                    (uid,)).fetchone()
        if row is None or not row[0]:
            return None
        return {**json.loads(row[0]), "printer": row[1], "file": row[2], "result": row[3], "started": row[4],
                "ended": row[5]}

    def job_stats(self) -> dict[str, dict]:
        """Totals per printer over finished jobs; result codes as stored ("fertig", "abgebrochen", "Fehler",
        "unbekannt"). The success rate only counts jobs with a known result."""
        with self._lock:
            rows = self.conn.execute("""
                SELECT printer_id,
                       (SELECT printer FROM jobs j2 WHERE j2.printer_id = j.printer_id ORDER BY id DESC LIMIT 1),
                       COUNT(*), SUM(result = 'fertig'), SUM(result = 'abgebrochen'), SUM(result = 'Fehler'),
                       COALESCE(SUM(duration_s), 0), COALESCE(SUM(filament_mm), 0)
                FROM jobs j WHERE result IS NOT NULL GROUP BY printer_id""").fetchall()
        out = {}
        for printer_id, printer, jobs, done, cancelled, failed, seconds, filament in rows:
            known = (done or 0) + (cancelled or 0) + (failed or 0)
            out[printer_id or "?"] = {
                "printer": printer or "", "jobs": jobs, "fertig": done or 0, "abgebrochen": cancelled or 0,
                "Fehler": failed or 0, "hours": round(seconds / 3600, 1), "filament_m": round(filament / 1000, 1),
                "success_rate": round(100 * (done or 0) / known) if known else None}
        return out

    # --- Calibration results (ADR 0004) --------------------------------------
    def save_calibration(self, printer_id: str, record: dict) -> None:
        """Writes one result; one with the same printer, time and target replaces it (e.g. kept later)."""
        with self._lock:
            self.conn.execute(
                "INSERT INTO calibrations (printer_id, at, kind, target, ok, data) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (printer_id, at, target) DO UPDATE SET kind = excluded.kind, target = excluded.target, "
                "ok = excluded.ok, data = excluded.data",
                (printer_id, float(record["at"]), record.get("kind"), str(record.get("target") or ""),
                 int(bool(record.get("ok"))),
                 json.dumps(record, ensure_ascii=False)))

    def calibration(self, printer_id: str, at: float, target: str = "") -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT data FROM calibrations WHERE printer_id = ? AND at = ? AND target = ?",
                (printer_id, float(at), str(target or ""))).fetchone()
        return json.loads(row[0]) if row else None

    def calibrations(self, printer_id: str, limit: int = 50) -> list[dict]:
        """A printer's results, failed ones too, newest first."""
        with self._lock:
            rows = self.conn.execute("SELECT data FROM calibrations WHERE printer_id = ? ORDER BY at DESC, id DESC "
                                     "LIMIT ?", (printer_id, limit)).fetchall()
        return [json.loads(data) for (data,) in rows]

    def latest_calibrations(self, printer_id: str) -> list[dict]:
        """The newest successful result of each routine and target, newest first."""
        with self._lock:
            rows = self.conn.execute("""
                SELECT data FROM calibrations c WHERE printer_id = ? AND ok = 1 AND at = (
                    SELECT MAX(at) FROM calibrations c2 WHERE c2.printer_id = c.printer_id AND c2.ok = 1
                    AND c2.kind IS c.kind AND c2.target IS c.target)
                ORDER BY at DESC""", (printer_id,)).fetchall()
        return [json.loads(data) for (data,) in rows]

    # --- Import of the earlier JSONL files ----------------------------------
    def import_jsonl(self, events_path: Path, jobs_path: Path) -> None:
        if events_path.is_file() and self.count("events") == 0:
            self._many(EVENT_INSERT, [self._event_row(r) for r in read_jsonl(events_path)])
            events_path.replace(events_path.with_name(events_path.name + ".imported"))
        if jobs_path.is_file() and self.count("jobs") == 0:
            self._many(JOB_INSERT, [tuple(r.get(k) for k in JOB_FIELDS) for r in read_jsonl(jobs_path)])
            jobs_path.replace(jobs_path.with_name(jobs_path.name + ".imported"))
