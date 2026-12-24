"""Calibration results kept per printer (ADR 0004): what a routine measured, when, on which target and with which
filament.

A driver holds only its last result, and only until AMPI restarts: the Snapmaker U1 keeps its pressure advance in the
firmware, but AMPI no longer knew it after an update. The log writes every result into the database once, updates it
when it is kept on the printer later (apply_calibration), and keeps the newest successful result of each routine and
target at hand for the device view and the AI watcher's report.
"""

from __future__ import annotations

from .db import Database
from .model import PrinterState

# Routines whose result belongs to the filament in the head: the log notes which one it was
FILAMENT_KINDS = ("flow_dynamics", "flow_ratio")
# What a later step may change in a result already written
CHANGING = ("ok", "value", "text", "applyable", "applied")
REPORT_LIMIT = 8                # saved values the AI gets with a print's report


def filament_of(state: PrinterState, result: dict) -> dict | None:
    """The filament a flow calibration measured with. Several heads: the filament fed into the calibrated head, else
    the slot with the head's number (the Snapmaker U1 numbers its heads' filaments 0–3). One nozzle: the filament of
    the slot the run measured (Bambu calibrates AMS slots), else the one loaded into it, or the only one – never
    another slot's filament for a slot that is empty. None for other routines and when it is not known."""
    if result.get("kind") not in FILAMENT_KINDS:
        return None
    nozzles = state.heaters_of("nozzle")
    found = None
    if len(nozzles) > 1:
        index = next((i for i, heater in enumerate(nozzles) if heater.id == str(result.get("target") or "")), None)
        if index is not None:
            label = nozzles[index].label
            found = (next((f for f in state.filaments if f.head and f.head == label), None)
                     or next((f for f in state.filaments if f.slot == str(index)), None))
    else:
        target = str(result.get("target") or "")
        found = next((f for f in state.filaments if target and f.slot == target), None)
        if found is None:
            loaded = [f for f in state.filaments if f.loaded]
            found = loaded[0] if len(loaded) == 1 else state.filaments[0] if len(state.filaments) == 1 else None
    if found is None or not (found.material or found.spool):
        return None
    return {"slot": found.slot, "label": found.label, "material": found.material, "color": found.color,
            "vendor": found.vendor, "spool": (found.spool or {}).get("name", "")}


class CalibrationLog:
    """Writes each calibration result once and keeps the newest successful one per routine and target at hand."""

    def __init__(self, db: Database):
        self.db = db
        self._written: dict[str, tuple] = {}         # printer id → the result last written, as a signature
        self._saved: dict[str, list[dict]] = {}      # printer id → its saved values, until a new result arrives

    def observe(self, state: PrinterState) -> list[dict]:
        """Writes the printer's result when it is new or changed; returns its saved values to show with the state."""
        result = state.calibration_result
        if isinstance(result, dict) and isinstance(result.get("at"), (int, float)):
            rows = result.get("rows") or []
            sign = (float(result["at"]), *(result.get(key) for key in CHANGING),
                    tuple((str(r.get("target") or ""), r.get("ok"), r.get("value"), r.get("text"))
                          for r in rows if isinstance(r, dict)))
            if self._written.get(state.id) != sign:
                self._write(state, result)
                self._written[state.id] = sign
        return self.saved(state.id)

    def _write(self, state: PrinterState, result: dict) -> None:
        rows = result.get("rows")
        if isinstance(rows, list) and rows:
            written = False
            for row in rows:
                if not isinstance(row, dict):
                    continue
                target = str(row.get("target") or "")
                old = self.db.calibration(state.id, result["at"], target)
                # Keeping a result keeps its ok rows only: a failed row is never applyable or applied
                ok = bool(row.get("ok"))
                changed = {"ok": row.get("ok"), "value": row.get("value"), "text": row.get("text"),
                           "applyable": bool(result.get("applyable")) and ok, "applied": bool(result.get("applied")) and ok}
                if old is not None:
                    record = {**old, **changed}
                else:
                    record = {"at": float(result["at"]), "kind": str(result.get("kind") or ""),
                              "label": str(result.get("label") or ""), "target": target,
                              "target_label": str(row.get("target_label") or ""),
                              "plate": str(result.get("plate") or ""), "plate_label": str(result.get("plate_label") or ""),
                              **changed,
                              "filament": filament_of(state, {"kind": result.get("kind"), "target": target})}
                if record == old:
                    continue
                self.db.save_calibration(state.id, record)
                written = True
            if written:
                self._saved.pop(state.id, None)
            return
        old = self.db.calibration(state.id, result["at"], str(result.get("target") or ""))
        changed = {key: result.get(key) for key in CHANGING}
        if old is not None:          # the same result again: keep what was noted when it arrived (e.g. the filament)
            record = {**old, **changed}
        else:
            record = {"at": float(result["at"]), "kind": str(result.get("kind") or ""),
                      "label": str(result.get("label") or ""), "target": str(result.get("target") or ""),
                      "target_label": str(result.get("target_label") or ""), **changed,
                      "filament": filament_of(state, result)}
            if result.get("plate"):       # a routine with a plate choice but one target: the plate is kept too
                record.update(plate=str(result["plate"]), plate_label=str(result.get("plate_label") or ""))
        if record == old:
            return
        self.db.save_calibration(state.id, record)
        self._saved.pop(state.id, None)

    def saved(self, printer_id: str) -> list[dict]:
        """The newest successful result of each routine and target, newest first."""
        if printer_id not in self._saved:
            self._saved[printer_id] = self.db.latest_calibrations(printer_id)
        return self._saved[printer_id]

    def history(self, printer_id: str, limit: int = 50) -> list[dict]:
        """Every result of a printer, failed ones too, newest first."""
        return self.db.calibrations(printer_id, limit)


def for_report(saved: list[dict], now: float) -> list[dict]:
    """The saved values as the AI gets them with a print's report: routine, target, value, age and filament."""
    out = []
    for entry in saved[:REPORT_LIMIT]:
        filament = entry.get("filament") or {}
        item = {
            "routine": entry.get("label") or entry.get("kind") or "",
            "target": entry.get("target_label") or "",
            "value": entry.get("value") or "",
            "days_ago": max(0, int((now - float(entry["at"])) // 86400)),
            "measured_with": filament.get("spool") or " ".join(
                part for part in (filament.get("vendor"), filament.get("material")) if part) or None,
            "kept_on_printer": bool(entry.get("applied")),
        }
        if entry.get("ok") and entry.get("text"):
            item["note"] = str(entry["text"])     # e.g. kept on the printer, but not assigned to the slot yet
        out.append(item)
    return out
