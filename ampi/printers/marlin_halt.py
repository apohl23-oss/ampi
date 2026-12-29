"""Plain-word classification of a Marlin halt block (stage C, B10).

Pure functions, no I/O: ``classify`` reads the lines that belong to one halt (the first fatal line
plus the lines after it) and ``message`` turns the result into two complete sentences. Wire facts
come from the bench captures and the Marlin 2.1 source check (DECISIONS-C.md).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..i18n import tr

# Specificity ranks: a refinement only replaces the stored reason when it is more specific.
SPECIFIC_KINDS = ("heating_failed", "thermal_runaway", "thermal_malfunction", "maxtemp", "mintemp",
                  "sensor_mismatch")
_RANK = {"": 0, "unknown": 1, "killed": 2, "stopped": 2}
for _kind in SPECIFIC_KINDS:
    _RANK[_kind] = 3


@dataclass(frozen=True)
class HaltReason:
    kind: str = "unknown"            # see SPECIFIC_KINDS plus stopped/killed/unknown
    heater: str = ""                 # "", "nozzle", "nozzle 2" ..., "bed", "chamber", "other"
    old_firmware_stop: bool = False  # the Marlin 1.0 "Printer stopped ... M999" form was seen
    raw: str = ""                    # the most specific line, cleaned and cut to 200 characters


def specificity(reason: HaltReason) -> tuple[int, bool, bool]:
    # (kind rank, old-firmware stop seen, heater known): a later line of the same kind that
    # adds the heater refines an unknown heater (review F4).
    return (_RANK.get(reason.kind, 1), bool(reason.old_firmware_stop), bool(reason.heater))


def _clean(text: object, limit: int = 200) -> str:
    return " ".join(str(text or "").replace("\r", " ").replace("\n", " ").split())[:limit]


_BARE_INDEX = re.compile(r"^error\s*:\s*(-?\d+)\s*$", re.IGNORECASE)
_HEATER_ID = re.compile(r"heater_id\s*:\s*(heated\s+bed|[A-Za-z0-9_-]+)", re.IGNORECASE)
_E_INDEX = re.compile(r"\be\s*(\d+)\b", re.IGNORECASE)


def _heater_from_token(token: str) -> str:
    token = " ".join(token.strip().lower().strip(".,!;:)").split())
    if token in ("bed", "-1", "heated bed"):
        return "bed"
    if token == "chamber":
        return "chamber"
    if token == "0":
        return "nozzle"
    match = re.fullmatch(r"e(\d+)", token) or re.fullmatch(r"(\d+)", token)
    if match:
        index = int(match.group(1))
        return "nozzle" if index == 0 else f"nozzle {index + 1}"
    if token == "extruder":
        return "nozzle"
    return "other" if token else ""


def _heater_of(line: str, bare_index: int | None) -> str:
    low = " ".join(line.lower().split())
    match = _HEATER_ID.search(low)
    if match:
        return _heater_from_token(match.group(1))
    if "redundant" in low:
        return ""
    if "heated bed" in low or re.search(r"\bbed\b", low):
        # "bed" inside a specific line names the bed heater; the bare-index line goes before this spot.
        if "extruder" not in low:
            return "bed"
    if "chamber" in low:
        return "chamber"
    if "extruder" in low:
        if bare_index is not None and bare_index >= 0:
            return "nozzle" if bare_index == 0 else f"nozzle {bare_index + 1}"
        if bare_index is not None and bare_index < 0:
            return "bed"
        return "nozzle"
    match = _E_INDEX.search(low)
    if match:
        index = int(match.group(1))
        return "nozzle" if index == 0 else f"nozzle {index + 1}"
    if bare_index is not None:
        if bare_index < 0:
            return "bed"
        return "nozzle" if bare_index == 0 else f"nozzle {bare_index + 1}"
    if any(w in low for w in ("cooler", "probe", "motherboard", "soc")):
        return "other"
    return ""


_PATTERNS = (
    (re.compile(r"heating failed", re.I), "heating_failed"),
    (re.compile(r"thermal runaway", re.I), "thermal_runaway"),
    (re.compile(r"thermal malfunction", re.I), "thermal_malfunction"),
    (re.compile(r"maxtemp", re.I), "maxtemp"),
    (re.compile(r"mintemp", re.I), "mintemp"),
    (re.compile(r"temperature difference between temp sensors", re.I), "sensor_mismatch"),
    (re.compile(r"printer halted\.\s*kill\(\) called", re.I), "killed"),
    (re.compile(r"printer stopped due to errors", re.I), "stopped"),
)


def classify(lines) -> HaltReason:
    block = [_clean(x) for x in (lines or []) if _clean(x)]
    if not block:
        return HaltReason()
    old_stop = any("printer stopped due to errors" in x.lower() for x in block)
    bare_index, bare_line = None, ""
    for x in block:
        m = _BARE_INDEX.match(x)
        if m:
            bare_index, bare_line = int(m.group(1)), x
    kind, raw = "", ""
    for pat, cand in _PATTERNS:
        hits = [x for x in block if pat.search(x)]
        if hits:
            kind = cand
            raw = next((x for x in hits if x.lower().startswith("error")), hits[0])
            break
    if not kind:
        errs = [x for x in block if x.lower().startswith("error")]
        kind = "unknown"
        raw = errs[0] if errs else (bare_line or block[0])
        if errs and _BARE_INDEX.match(errs[0]) and len(errs) > 1:
            raw = errs[1]
    heater = ""
    if kind in SPECIFIC_KINDS and kind != "sensor_mismatch":
        heater = _heater_of(raw, bare_index)
        if not heater:      # a later line of the same block may carry the heater (e.g. the echo line)
            for line in block:
                heater = _heater_of(line, bare_index)
                if heater:
                    break
    return HaltReason(kind=kind, heater=heater, old_firmware_stop=old_stop, raw=_clean(raw))


def heater_label(heater: str) -> str:
    if heater == "nozzle":
        return tr("Nozzle")
    if heater.startswith("nozzle "):
        try:
            return tr("Nozzle {number}", number=int(heater.split(None, 1)[1]))
        except Exception:
            return tr("Nozzle")
    if heater == "bed":
        return tr("Bed")
    if heater == "chamber":
        return tr("chamber")
    return tr("other heater")


def reason_sentence(reason: HaltReason) -> str:
    """The reason sentence alone (the USB check appends this one, B13)."""
    h = heater_label(reason.heater)
    if reason.kind == "heating_failed":
        return tr("The printer stopped because a heater did not heat up as expected (Heating failed, affected: {heater}). Check the heater cartridge, the temperature sensor and their cables.", heater=h)
    if reason.kind == "thermal_runaway":
        return tr("The printer stopped because a temperature left its target and did not come back (Thermal Runaway, affected: {heater}). Check the temperature sensor's seat and cable, the heater and the part cooling.", heater=h)
    if reason.kind == "thermal_malfunction":
        return tr("The printer stopped because a temperature did not react to heating (Thermal Malfunction, affected: {heater}). Check the temperature sensor and the heater.", heater=h)
    if reason.kind == "maxtemp":
        return tr("The printer stopped because a temperature sensor reads above its maximum (MAXTEMP, affected: {heater}). A shorted sensor or cable, or a heater that is stuck on, can cause this.", heater=h)
    if reason.kind == "mintemp":
        return tr("The printer stopped because a temperature sensor reads below its minimum (MINTEMP, affected: {heater}). The sensor is probably unplugged, broken or missing.", heater=h)
    if reason.kind == "sensor_mismatch":
        return tr("The printer stopped because its two temperature sensors disagree too much.")
    if reason.raw:
        return tr("The printer stopped with a fatal error. It reported: {line}", line=reason.raw)
    return tr("The printer stopped with a fatal error.")


def recovery_sentence(reason: HaltReason) -> str:
    """The recovery sentence alone (kill form, or the old-firmware stop form)."""
    if reason.old_firmware_stop:
        return tr("Fix the cause first, then restart the printer (switch it off and on) and connect again.")
    return tr("Switch it off at the power switch, then connect again.")


def message(reason: HaltReason) -> str:
    """Two complete sentences: the reason sentence for the kind, then the recovery sentence."""
    return f"{reason_sentence(reason)} {recovery_sentence(reason)}"
