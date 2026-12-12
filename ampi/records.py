"""Print history and maintenance counters."""

from __future__ import annotations

import copy
import time
from pathlib import Path

from .i18n import N_, tr_marked
from .model import PrinterState
from .monitor import Event
from .storage import append_jsonl, read_json, read_jsonl, slugify, write_json

# Stored result codes of a job (also the keys of the statistics); kept for compatibility with existing data.
RESULTS = {"print_finished": "fertig", "print_cancelled": "abgebrochen", "print_error": "Fehler"}


class JobLog:
    def __init__(self, path: Path):
        self.path = path
        self._running: dict[str, dict] = {}

    def on_event(self, event: Event, state: PrinterState) -> dict | None:
        if event.kind == "print_started":
            self._running[state.id] = {"printer_id": state.id, "printer": state.name,
                                       "file": state.filename, "started": event.ts}
            return None
        if event.kind not in RESULTS:
            return None
        job = self._running.pop(state.id, None) or {"printer_id": state.id, "printer": state.name,
                                                     "file": state.filename, "started": None}
        duration = state.elapsed_s
        if not duration and job.get("started"):
            duration = event.ts - job["started"]
        record = {**job, "ended": event.ts, "duration_s": round(duration, 1) if duration else None,
                  "result": RESULTS[event.kind],
                  "filament_mm": round(state.filament_used_mm, 1) if state.filament_used_mm else None}
        if record["started"] is None and duration:
            record["started"] = event.ts - duration
        append_jsonl(self.path, record)
        return record

    def recent(self, limit: int = 50) -> list[dict]:
        return list(reversed(read_jsonl(self.path, limit)))

    def stats(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for job in read_jsonl(self.path):
            s = out.setdefault(job.get("printer_id", "?"), {
                "printer": job.get("printer", ""), "jobs": 0, "fertig": 0, "abgebrochen": 0, "Fehler": 0,
                "hours": 0.0, "filament_m": 0.0})
            s["jobs"] += 1
            s[job.get("result", "fertig")] = s.get(job.get("result", "fertig"), 0) + 1
            s["hours"] += (job.get("duration_s") or 0) / 3600
            s["filament_m"] += (job.get("filament_mm") or 0) / 1000
        for s in out.values():
            s["hours"] = round(s["hours"], 1)
            s["filament_m"] = round(s["filament_m"], 1)
            s["success_rate"] = round(100 * s["fertig"] / s["jobs"]) if s["jobs"] else None
        return out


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
