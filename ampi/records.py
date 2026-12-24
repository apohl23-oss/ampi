"""Print history and maintenance counters."""

from __future__ import annotations

import copy
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from .i18n import N_, tr_marked
from .model import PrinterState
from .monitor import Event
from .storage import read_json, slugify, write_json

if TYPE_CHECKING:
    from .db import Database

# Stored result codes of a job (also the keys of the statistics); kept for compatibility with existing data.
RESULTS = {"print_finished": "fertig", "print_cancelled": "abgebrochen", "print_error": "Fehler"}
UNKNOWN = "unbekannt"      # the print ended while AMPI could not see how (printer restarted, file cleared)


class JobLog:
    """Print jobs, each with its own id from its start on.

    A job is stored when it starts, with the spools that were loaded then, so its filament is taken off those spools
    even if someone swaps a spool during the print, and so a print that runs while AMPI restarts is not lost."""

    def __init__(self, db: "Database"):
        self.db = db
        self._running: dict[str, dict] = {}
        for job in db.running_jobs():                 # prints that were running when AMPI stopped
            older = self._running.get(job["printer_id"])
            if older is not None:                     # more than one per printer can only be a leftover
                self._finish(older, {"ended": job["started"], "result": UNKNOWN})
            self._running[job["printer_id"]] = job

    def current(self, printer_id: str) -> dict | None:
        """The job running on this printer, if AMPI knows one."""
        return self._running.get(printer_id)

    def on_event(self, event: Event, state: PrinterState, spools: dict | None = None) -> dict | None:
        """Starts or ends a job; spools = slot → spool id loaded now. Returns the job (with its result when ended)."""
        if event.kind == "print_started":
            if state.id in self._running:             # its end went unseen: close it before the new one
                self.finish_unknown(state.id, event.ts)
            job = {"uid": uuid.uuid4().hex[:12], "printer_id": state.id, "printer": state.name,
                   "file": state.filename, "started": event.ts, "spools": dict(spools or {})}
            self.db.start_job(job)
            self._running[state.id] = job
            return job
        if event.kind not in RESULTS:
            return None
        job = self._running.pop(state.id, None)
        if job is None and event.kind == "print_error" and not state.filename:
            return None             # no print and no file: an error outside a print (or a calibration) is no job
        if job is None:                               # started before AMPI saw it: only the end is known
            job = {"uid": uuid.uuid4().hex[:12], "printer_id": state.id, "printer": state.name,
                   "file": state.filename, "started": None, "spools": dict(spools or {})}
            self.db.start_job(job)
        duration = state.elapsed_s
        if not duration and job.get("started"):
            duration = event.ts - job["started"]
        record = {**job, "ended": event.ts, "duration_s": round(duration, 1) if duration else None,
                  "result": RESULTS[event.kind],
                  "filament_mm": round(state.filament_used_mm, 1) if state.filament_used_mm else None}
        if record["started"] is None and duration:
            record["started"] = event.ts - duration
        return record if self._finish(job, record) else None

    def finish_unknown(self, printer_id: str, ts: float) -> dict | None:
        """Ends the running job without knowing how it ended; nothing is taken off the spools."""
        job = self._running.pop(printer_id, None)
        if job is None:
            return None
        record = {**job, "ended": ts, "result": UNKNOWN}
        self._finish(job, record)
        return record

    def note_spools(self, printer_id: str, spools: dict) -> None:
        """A spool put into a slot during the print counts for that slot, unless the job already has one there:
        the spool that was loaded first keeps the consumption even if it is swapped later."""
        job = self._running.get(printer_id)
        if job is None:
            return
        missing = {slot: sid for slot, sid in spools.items() if slot not in job["spools"]}
        if missing:
            job["spools"].update(missing)
            self.db.update_job_spools(job["uid"], job["spools"])

    def _finish(self, job: dict, record: dict) -> bool:
        return self.db.finish_job(job["uid"], record)

    def recent(self, limit: int = 50) -> list[dict]:
        return self.db.recent_jobs(limit)

    def stats(self) -> dict[str, dict]:
        return self.db.job_stats()


# Labels are English source strings; they are stored translated when a printer's record is created.
DEFAULT_ITEMS = [
    {"id": "platte", "label": N_("Clean the build plate thoroughly"), "interval_h": 50},
    {"id": "duese", "label": N_("Check and clean the nozzles"), "interval_h": 200},
    {"id": "fuehrungen", "label": N_("Lubricate the guides and lead screws"), "interval_h": 300},
    {"id": "riemen", "label": N_("Check the belt tension"), "interval_h": 500},
    {"id": "filter", "label": N_("Replace the air filter"), "interval_days": 90},
]


class Maintenance:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict = read_json(path, {})

    def _save(self) -> None:
        write_json(self.path, self.data)

    def _printer(self, printer_id: str) -> dict:
        rec = self.data.get(printer_id)
        if rec is None:
            items = [{**copy.deepcopy(item), "label": tr_marked(item["label"])} for item in DEFAULT_ITEMS]
            rec = self.data[printer_id] = {"created": time.time(), "print_hours": 0.0,
                                           "items": items, "resets": {}, "notified": []}
            self._save()
        return rec

    def add_hours(self, printer_id: str, hours: float) -> None:
        if hours and hours > 0:
            rec = self._printer(printer_id)
            rec["print_hours"] = round(rec["print_hours"] + hours, 3)
            self._save()

    def print_hours(self, printer_id: str) -> float:
        """The print hours AMPI recorded for the printer; reads only (status() creates the record)."""
        return float((self.data.get(printer_id) or {}).get("print_hours") or 0.0)

    def status(self, printer_id: str, now: float | None = None) -> dict:
        now = now or time.time()
        rec = self._printer(printer_id)
        items = []
        for item in rec["items"]:
            reset = rec["resets"].get(item["id"]) or {"hours": 0.0, "ts": rec["created"]}
            hours_since = rec["print_hours"] - reset["hours"]
            days_since = (now - reset["ts"]) / 86400
            fractions = []
            if item.get("interval_h"):
                fractions.append(hours_since / item["interval_h"])
            if item.get("interval_days"):
                fractions.append(days_since / item["interval_days"])
            fraction = max(fractions) if fractions else 0.0
            items.append({**item, "hours_since": round(hours_since, 1), "days_since": round(days_since, 1),
                          "fraction": round(fraction, 3), "due": fraction >= 1.0, "last_reset": reset["ts"]})
        return {"print_hours": round(rec["print_hours"], 1), "items": items}

    def reset(self, printer_id: str, item_id: str, now: float | None = None) -> None:
        rec = self._printer(printer_id)
        if not any(i["id"] == item_id for i in rec["items"]):
            raise KeyError(item_id)
        rec["resets"][item_id] = {"hours": rec["print_hours"], "ts": now or time.time()}
        rec["notified"] = [n for n in rec["notified"] if n != item_id]
        self._save()

    def set_items(self, printer_id: str, items: list[dict]) -> None:
        clean, seen = [], set()
        for raw in items:
            label = str(raw.get("label") or "").strip()
            if not label:
                continue
            ident = slugify(str(raw.get("id") or label), "teil")
            while ident in seen:
                ident += "-2"
            seen.add(ident)
            item = {"id": ident, "label": label}
            for key in ("interval_h", "interval_days"):
                try:
                    value = float(raw.get(key) or 0)
                except (TypeError, ValueError):
                    value = 0
                if value > 0:
                    item[key] = value
            clean.append(item)
        rec = self._printer(printer_id)
        rec["items"] = clean
        self._save()

    def newly_due(self, printer_id: str, now: float | None = None) -> list[dict]:
        rec = self._printer(printer_id)
        due = [i for i in self.status(printer_id, now)["items"] if i["due"] and i["id"] not in rec["notified"]]
        if due:
            rec["notified"].extend(i["id"] for i in due)
            self._save()
        return due
