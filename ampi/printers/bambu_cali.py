"""Automatic flow dynamics (pressure advance, "K") calibration of Bambu Lab printers over MQTT (ADR 0004).

X1 series and the A1 mini measure the K value of a filament on the plate and send the rows back on request; the
routines are offered by the BambuPrinter (bambu.py), which calls the helpers here to build the target list, the
extrusion_cali message and the result.
"""

from __future__ import annotations

import math
import time

from ..i18n import N_, get_language, tr, tr_marked
from ..model import ACTIVE, Calibration, PrinterState
from .base import (CALIBRATION_READY, PrinterError, build_plates, calibration_label, calibration_plate,
                   calibration_rows_value, plate_label)

CLEAR_PLATE_NOTE = N_("Prints a short test line for every chosen slot on the plate and measures it. Choose the plate "
                      "that lies on the printer: the bed temperature depends on it. Materials that need a hot bed "
                      "(ABS, ASA, PC, PA …) and materials that need a cool one (PLA, PETG, TPU …) are calibrated in "
                      "separate runs.")
CALIBRATING = N_("Calibrating the flow dynamics …")
STARTING = N_("Starting the calibration …")
READING = N_("Reading the result …")
NOT_STARTED = N_("AMPI did not see the calibration start on the printer.")
NO_RESULT_SENT = N_("The printer sent no result.")
STOPPED = N_("The printer stopped the calibration.")
NO_ROW = N_("no result for this slot")
NOT_MEASURED = N_("the printer could not measure it")
ASK_REFUSED = N_("The printer refused the calibration ({reason}).")
ASK_REFUSED_KEEP = N_("The printer refused to keep the calibration ({reason}).")
NO_REASON = N_("no reason given")
NOT_READY = N_("{name}: a calibration can only start while the printer is ready.")
KEEP_NOT_READY = N_("{name}: a calibration result can only be kept while the printer is ready.")
KEEPING = N_("{name}: the calibration result is being kept already.")
KEEP_NO_ANSWER = N_("{name} did not confirm keeping the calibration result. Check it on the printer or keep it again.")
NOT_ASSIGNED = N_("{name} kept the calibration result, but it is not assigned to {slots} yet. Choose it for the slot "
                  "in Bambu Studio or on the printer.")
CALI_RUNNING = N_("{name}: a calibration is running already.")
NO_SUCH = N_("{name} offers no such calibration. Offered: {offered}")
NOT_AVAILABLE = N_("This calibration is not available on this printer.")
CHOOSE_ONE = N_("{name}: this calibration target is not offered. Offered: {targets}")
BED_OFF = N_("{name}: the plate {plate} cannot be used with {filament}: no usable bed temperature for it.")
CLASS_MIX = N_("{high} and {low} cannot be calibrated in one run: one needs a hot bed, the other a cool one. "
               "Calibrate them separately.")
EXTERNAL_ALONE = N_("The external spool is calibrated on its own: the printer may report its result under the number "
                    "of an AMS slot. Calibrate it in a run of its own.")
NOT_ASSIGNED_ROW = N_("kept, but not assigned to this slot yet: choose it in Bambu Studio or on the printer")
NO_RESULT_KEEP = N_("There is no calibration result to keep.")
NOZZLE_02 = N_("a 0.2 mm nozzle has no automatic flow dynamics calibration")
NOZZLE_UNKNOWN = N_("the nozzle diameter is not known")
NOZZLE_OTHER = N_("the nozzle diameter {diameter} mm is not supported (0.4, 0.6, 0.8 mm only)")
NOZZLE_FLOW_UNKNOWN = N_("the flow type of the nozzle is not known (standard or high flow only)")
NO_CALI_BIT = N_("this firmware has no automatic flow dynamics calibration")
NO_CALI_NEW = N_("this firmware uses a newer calibration path that AMPI does not support yet")
NO_FILAMENT = N_("no slot has a filament with a known profile")

# Flow calibration support: the X1 series reports the feature in `fun`, the A1 mini has none (`fun` absent).
NOZZLE_DIAMETERS = ("0.4", "0.6", "0.8")
FUN_FLOW_DYNAMICS, FUN_FLOW_DYNAMICS_NEW = 7, 40    # bit 7: automatic K calibration; bit 40: newer path (file)
# character 2 of the 4-character nozzle type: S/A/X standard, H/E high flow; U/T/B (TPU high flow, TPU 285, E3D)
# and anything else are unknown
NOZZLE_FLOW = {"S": "S", "A": "S", "X": "S", "H": "H", "E": "H"}
NOZZLE_MATERIALS = ("stainless_steel", "hardened_steel", "tungsten_carbide", "brass")   # old print.nozzle_type
CALI_POLL_S, CALI_POLL_MAX_S = 5.0, 120.0           # extrusion_cali_get_result: repeat every 5 s, for 120 s
CALI_START_S = 120.0                                 # a run AMPI sent must show up in the reports by then
# Answers, not reports: their nozzle_diameter, filaments, tray_id and cali_idx never go into the printer's state, also
# when another client (Bambu Studio) asked for them
CALI_REPLIES = ("extrusion_cali", "extrusion_cali_set", "extrusion_cali_get_result", "extrusion_cali_get",
                "extrusion_cali_sel", "extrusion_cali_del")
KEPT_K_TOLERANCE = 0.0005     # a list entry's k_value as the printer shortened it (0.041358… kept as "0.04135")
CALI_MARK = "auto_filament_cali"                     # part of gcode_file of the system print
CALI_ACTIVE = ("PREPARE", "SLICING", "RUNNING", "PAUSE")
CALI_END = ("FINISH", "FAILED")
EXTERNAL, EXTERNAL_ROW = 255, 254                   # external spool: 255 in outputs, 254 (or 255) in reports
ROW_SLOT = "ampi_slot"                               # a kept result row's slot (tray_key) in AMPI's terms, never sent
# The column of a plate's bed temperature in a FLOW_PROFILES row (one for each of base.BUILD_PLATES)
PLATE_BED_INDEX = {"cool": 2, "engineering": 3, "high_temp": 4, "textured_pei": 5, "supertack": 6}

# Bambu Studio's generic system filament profiles (resources/profiles/BBL/filament), resolved, Dec 2026.
# Per series and generic filament id: (setting_id, nozzle °C, cool, eng, hot, textured, supertack, max mm³/s).
# 0 = the plate cannot be used with that material.
FLOW_PROFILES = {
    "x1": {  # same for 0.4, 0.6 and 0.8 mm nozzles
        "GFL99": ("GFSL99", 220, 35, 55, 55, 55, 45, 12), "GFL96": ("GFSL99_01", 220, 35, 55, 55, 55, 35, 7.5),
        "GFL98": ("GFSL98", 220, 45, 55, 55, 55, 50, 12), "GFG99": ("GFSG99", 255, 0, 70, 70, 70, 70, 12),
        "GFG96": ("GFSG96_00", 220, 0, 70, 70, 70, 70, 16), "GFG98": ("GFSG50", 255, 0, 70, 70, 70, 70, 11.5),
        "GFB99": ("GFSB99", 270, 0, 90, 90, 90, 0, 15), "GFB98": ("GFSB98", 260, 0, 100, 100, 100, 0, 12),
        "GFC99": ("GFSC99", 280, 0, 110, 110, 110, 0, 16), "GFN99": ("GFSN98", 260, 0, 100, 100, 100, 0, 12),
        "GFN98": ("GFSN99", 290, 0, 100, 100, 100, 0, 8), "GFU99": ("GFSR99", 240, 30, 30, 35, 35, 0, 3.2),
        "GFS98": ("GFSS98_00", 240, 0, 90, 90, 90, 0, 8), "GFS99": ("GFSS99", 220, 45, 55, 55, 55, 35, 16),
        "GFP97": ("GFSP97_00", 235, 35, 55, 55, 55, 0, 12),
    },
    "a1mini": {  # no generic PETG-CF, ABS, ASA, PC, PA, PA-CF profile for it
        "GFL99": ("GFSL99_02", 220, 35, 55, 60, 65, 45, 12), "GFL96": ("GFSL96_00", 220, 35, 55, 60, 60, 35, 7.5),
        "GFL98": ("GFSL98_00", 220, 45, 55, 60, 65, 50, 12), "GFG99": ("GFSG99_00", 255, 0, 70, 70, 70, 70, 8),
        "GFG96": ("GFSG96_06", 220, 0, 70, 70, 70, 70, 16), "GFU99": ("GFSU99_00", 240, 30, 30, 30, 30, 0, 3.2),
        "GFS98": ("GFSS98_02", 240, 0, 70, 70, 70, 0, 8), "GFS99": ("GFSS99_01", 220, 45, 55, 65, 65, 35, 16),
        "GFP97": ("GFSP97_02", 235, 35, 55, 55, 55, 0, 12),
    },
}
# Tray types that are never targets: TPU 90A/85A (GFU03, GFU04) has no automatic calibration, TPU in an AMS tray
# is never calibrated (Bambu does the external spool only).
NO_TARGET_IDS = ("GFU03", "GFU04")
NO_AMS_MATERIALS = ("TPU", "TPU-AMS")
NO_AMS_PROFILES = ("GFU99",)                         # a tray whose profile is TPU, whatever its tray_type says
# Temperature classes (Bambu Studio's filament_info.json), by the tray's tray_type string
CLASS_HIGH = ("ABS", "ASA", "ASA-CF", "PC", "PA", "PA-CF", "PA-GF", "PA6-CF", "PET-CF", "PPS", "PPS-CF", "PPA-CF",
              "PPA-GF", "ABS-GF", "ASA-AERO")
CLASS_LOW = ("PLA", "TPU", "TPU-AMS", "PLA-CF", "PLA-AERO", "PVA", "BVOH", "PCTG", "PETG", "PETG-CF")
MAX_K = 10.0


def flow_type(store: dict) -> str | None:
    """The nozzle's flow type from the report: "S" (standard, nozzle_id "HS00-…"), "H" (high flow, "HH00-…") or
    None when unknown. device.nozzle.info[0].type (e.g. "HX01") first, else print.nozzle_type in the same shape;
    the old material names mean standard flow."""
    device = store.get("device") if isinstance(store.get("device"), dict) else {}
    nozzle = device.get("nozzle") if isinstance(device.get("nozzle"), dict) else {}
    info = nozzle.get("info") if isinstance(nozzle.get("info"), list) else []
    device_type = str(info[0].get("type") or "").strip() if info and isinstance(info[0], dict) else ""
    for raw in (device_type, str(store.get("nozzle_type") or "").strip()):
        if raw in NOZZLE_MATERIALS:
            return "S"
        if len(raw) == 4 and raw[0].isalpha() and raw[2:].isdigit():
            return NOZZLE_FLOW.get(raw[1].upper())
    return None


def nozzle_id(flow: str, diameter: str) -> str:
    """nozzle_id sent with each filament, e.g. "HS00-0.6": material always "00", flow S or H, diameter."""
    return f"H{flow}00-{diameter}"


def series_of(model: str) -> str | None:
    model = (model or "").lower()
    for series in ("a1mini", "x1"):
        if model.startswith(series):
            return series
    return None


def flow_at_start(model: str, store: dict, nozzle_diameter: float | None) -> bool:
    """Whether a print start can ask this printer for its flow dynamics calibration (project_file's flow_cali and
    extrude_cali_flag, read by `M1002 judge_flag extrude_cali_flag` in the start G-code): the X1 series when its `fun`
    reports the feature (bit 7, as Bambu Studio's send dialog asks), the A1 mini always; never with a 0.2 mm nozzle,
    whose start G-code has no such calibration."""
    if nozzle_diameter is not None and abs(float(nozzle_diameter) - 0.2) < 0.01:
        return False
    series = series_of(model)
    if series == "a1mini":
        return True
    if series != "x1":
        return False
    fun = store.get("fun")
    try:
        bits = fun if isinstance(fun, int) and not isinstance(fun, bool) else int(str(fun), 16)
    except ValueError:
        return False
    return bool((bits >> FUN_FLOW_DYNAMICS) & 1)


def tray_key(unit: int, tray: int) -> int:
    """The tray id of extrusion_cali's filaments: AMS unit (0-based) × 4 + tray (0-based), external 255."""
    return EXTERNAL if unit == EXTERNAL else unit * 4 + tray


def _profile_row(series: str, tray: dict, pairs: list[tuple[str, str]]) -> tuple[str, tuple] | None:
    """The generic profile the tray gets: the row whose id equals tray_info_idx, else the row of the first SLOT_TYPES
    entry whose tray_type equals the tray's tray_type. None when unknown or not a target."""
    table = FLOW_PROFILES.get(series) or {}
    if str(tray.get("tray_info_idx") or "") in table:
        info_idx = str(tray["tray_info_idx"])
        return info_idx, table[info_idx]
    tray_type = str(tray.get("tray_type") or "")
    if not tray_type:
        return None
    for slot_type, generic in pairs:
        if slot_type == tray_type and generic in table:
            return generic, table[generic]
    return None


def flow_targets(store: dict, model: str) -> list[dict]:
    """Targets offered for flow dynamics: each AMS tray (units 1–4) and the external spool with a known profile."""
    series = series_of(model)
    if not series:
        return []
    from .bambu import SLOT_TYPES, _tray_label
    pairs = [(tt, gen) for _name, (tt, gen) in SLOT_TYPES.items()]
    ams = store.get("ams") if isinstance(store.get("ams"), dict) else {}
    entries = []
    for unit in ams.get("ams") or []:
        if not isinstance(unit, dict):
            continue
        try:
            unit_id = int(unit.get("id"))
        except (TypeError, ValueError):
            continue
        if not 0 <= unit_id < 4:      # AMS 1–4 only; AMS HT (128+) and built-in units are no targets
            continue
        for tray in unit.get("tray") or []:
            if not isinstance(tray, dict):
                continue
            try:
                tray_id = int(tray.get("id"))
            except (TypeError, ValueError):
                continue
            if 0 <= tray_id < 4:
                entries.append((unit_id, tray_id, _tray_label(unit_id, tray_id), tray))
    external = store.get("vt_tray") if isinstance(store.get("vt_tray"), dict) else {}
    if external:
        entries.append((EXTERNAL, 0, tr("External spool"), external))
    targets = []
    for unit_id, tray_id, label, tray in entries:
        if str(tray.get("tray_info_idx") or "") in NO_TARGET_IDS:
            continue                  # never TPU 90A/85A, whatever tray_type it carries
        tray_type = str(tray.get("tray_type") or "")
        if not tray_type or unit_id != EXTERNAL and tray_type in NO_AMS_MATERIALS:
            continue                  # no tray_type: no filament in it (an RFID id may stay behind)
        row = _profile_row(series, tray, pairs)
        if row is None:
            continue
        profile_id, profile = row
        if unit_id != EXTERNAL and profile_id in NO_AMS_PROFILES:
            continue
        targets.append({"id": f"{unit_id + 1}-{tray_id + 1}" if unit_id != EXTERNAL else "ext",
                        "label": f"{label} · {tray_type}", "tray_type": tray_type, "unit": unit_id,
                        "tray": tray_id, "profile": profile_id, "row": profile,
                        "tray_info_idx": str(tray.get("tray_info_idx") or "")})
    return targets


def _class(tray_type: str) -> str | None:
    if tray_type in CLASS_HIGH:
        return "high"
    if tray_type in CLASS_LOW:
        return "low"
    return None


def flow_enabled(store: dict, model: str, diameter: float | None) -> tuple[bool, str, str | None]:
    """(offered, note, flow type)."""
    if not diameter or float(diameter) <= 0:
        return False, tr_marked(NOZZLE_UNKNOWN), None
    dia = f"{float(diameter):.1f}"
    if dia == "0.2":
        return False, tr_marked(NOZZLE_02), None
    if dia not in NOZZLE_DIAMETERS or abs(float(diameter) - float(dia)) > 0.01:     # 0.45 is no 0.4 nozzle
        shown = f"{float(diameter):g}"
        return False, tr_marked(NOZZLE_OTHER, diameter=shown.replace(".", ",") if get_language() == "de" else shown), None
    flow = flow_type(store)
    if flow is None:
        return False, tr_marked(NOZZLE_FLOW_UNKNOWN), None
    series = series_of(model)
    if not series:                    # flow_offer offers nothing on other models before asking here
        return False, "", None
    fun = store.get("fun")
    if series == "x1":
        if fun in (None, ""):
            return False, tr_marked(NO_CALI_BIT), None
        try:
            bits = fun if isinstance(fun, int) and not isinstance(fun, bool) else int(str(fun), 16)
        except ValueError:
            return False, tr_marked(NO_CALI_BIT), None
        if not (bits >> FUN_FLOW_DYNAMICS) & 1:
            return False, tr_marked(NO_CALI_BIT), None
        if (bits >> FUN_FLOW_DYNAMICS_NEW) & 1:
            return False, tr_marked(NO_CALI_NEW), None
        return True, "", flow
    if fun not in (None, ""):     # A1 mini has none: a fun with bit 40 means the new path, not built
        try:
            bits = fun if isinstance(fun, int) and not isinstance(fun, bool) else int(str(fun), 16)
        except ValueError:
            return False, tr_marked(NO_CALI_BIT), None
        if (bits >> FUN_FLOW_DYNAMICS_NEW) & 1:
            return False, tr_marked(NO_CALI_NEW), None
    return True, "", flow


def flow_offer(store: dict, state: PrinterState, model: str) -> list[Calibration]:
    """The calibration offer of a Bambu driver in its current state ([] when none at all)."""
    if not series_of(model):
        return []
    if not state.online or not state.can_control or state.status not in CALIBRATION_READY or state.calibration:
        return []
    allowed, note, _flow = flow_enabled(store, model, state.nozzle_diameter)
    if not allowed:
        return [Calibration("flow_dynamics", calibration_label("flow_dynamics"), [], available=False, note=note)]
    targets = flow_targets(store, model)
    if not targets:
        return [Calibration("flow_dynamics", calibration_label("flow_dynamics"), [], available=False,
                            note=tr_marked(NO_FILAMENT))]
    return [Calibration("flow_dynamics", calibration_label("flow_dynamics"),
                        [{"id": t["id"], "label": t["label"]} for t in targets], heats=True, moves=True,
                        clear_plate=True, minutes=None, needs_apply=True, multi=True, plates=build_plates(),
                        plate_default="textured_pei", note=tr_marked(CLEAR_PLATE_NOTE))]


def check_start(state: PrinterState, store: dict, model: str, kind: str, target: str, plate: str,
                offered: list[Calibration]) -> tuple[str, list[dict], str, str]:
    """Checks a start again against the offer: (plate, chosen targets, target label, flow type)."""
    if state.calibration:
        raise PrinterError(tr_marked(CALI_RUNNING, name=state.name))
    if not state.online or state.status in (*ACTIVE, "busy") or state.status not in CALIBRATION_READY:
        raise PrinterError(tr_marked(NOT_READY, name=state.name))
    available = next((c for c in offered if c.kind == kind and c.available), None)
    if available is None:
        raise PrinterError(tr_marked(NO_SUCH, name=state.name,
                                     offered=", ".join(c.label for c in offered if c.available) or "-"))
    targets = flow_targets(store, model)
    ids = [t["id"] for t in targets]
    wanted = [x.strip() for x in str(target or "").split(",") if x.strip()]
    if not wanted or any(w not in ids for w in wanted) or len(set(wanted)) != len(wanted):
        raise PrinterError(tr_marked(CHOOSE_ONE, name=state.name, targets=", ".join(t["label"] for t in targets)))
    plate_id = calibration_plate(available, plate)
    chosen = [t for t in targets if t["id"] in set(wanted)]
    if len(chosen) > 1 and any(t["unit"] == EXTERNAL for t in chosen):
        # An A1 mini answered for its external spool with tray_id 0 (2026-12-24), the number of AMS slot 1-1: in
        # one run with AMS slots its row could not be told apart (the user's choice: the external spool alone)
        raise PrinterError(tr_marked(EXTERNAL_ALONE))
    _allowed, _note, flow = flow_enabled(store, model, state.nozzle_diameter)
    if flow is None:
        raise PrinterError(tr_marked(NOT_AVAILABLE))
    high = [t for t in chosen if _class(t["tray_type"]) == "high"]
    low = [t for t in chosen if _class(t["tray_type"]) == "low"]
    if high and low:
        raise PrinterError(tr_marked(CLASS_MIX, high=high[0]["label"], low=low[0]["label"]))
    for t in chosen:                  # 0 in the plate's column: the plate cannot be used with that material
        if t["row"][PLATE_BED_INDEX[plate_id]] <= 0:
            raise PrinterError(tr_marked(BED_OFF, name=state.name, plate=plate_label(plate_id), filament=t["label"]))
    return plate_id, chosen, ", ".join(t["label"] for t in chosen), flow


def sent_filament_id(target: dict) -> str:
    """The filament_id extrusion_cali sends for a slot: its own tray_info_idx, else its generic profile."""
    return str(target.get("tray_info_idx") or target.get("profile") or "")


def slot_filament(target: dict) -> tuple[str, str]:
    """What a slot holds as far as a measured value goes: its filament id and its material (an RFID id may stay
    behind when another material goes in)."""
    return sent_filament_id(target), str(target.get("tray_type") or "")


def build_filaments(chosen: list[dict], plate_id: str, flow: str, diameter: str) -> list[dict]:
    """The filaments list of extrusion_cali: one object per chosen slot, in the order of the offer, exact types."""
    bed_idx = PLATE_BED_INDEX[plate_id]
    out = []
    for t in chosen:
        row = t["row"]
        out.append({
            "tray_id": int(tray_key(t["unit"], t["tray"])),
            "ams_id": int(t["unit"]),
            "slot_id": int(t["tray"]) if t["unit"] != EXTERNAL else 0,
            "extruder_id": 0,
            "bed_temp": int(row[bed_idx]),
            "nozzle_temp": int(row[1]),
            "filament_id": sent_filament_id(t),
            "setting_id": str(row[0]),
            "nozzle_id": nozzle_id(flow, diameter),
            "nozzle_diameter": str(diameter),
            "max_volumetric_speed": f"{float(row[7]):f}",
        })
    return out


def refusal(reply: dict) -> str:
    """Why the printer said "fail": its reason or error code, else a text for people (never the bare "fail")."""
    reason = str(reply.get("reason") or reply.get("err_code") or "").strip()
    return reason if reason and reason.lower() != "fail" else tr_marked(NO_REASON)


def is_calibration_run(store: dict) -> bool:
    return CALI_MARK in str(store.get("gcode_file") or "")


def ended_as_calibration(store: dict) -> bool:
    """Whether the job that ended last was the calibration's system print, for showing its end only (its trays are
    another matter: see BambuPrinter._calibrating). An A1 mini empties gcode_file in the report that says FINISH and
    keeps only subtask_name (seen 2026-12-24); another file in gcode_file is another job, whatever subtask_name
    still says."""
    gcode_file = str(store.get("gcode_file") or "")
    if gcode_file:
        return CALI_MARK in gcode_file
    return CALI_MARK in str(store.get("subtask_name") or "")


def _num_or_none(value) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _int_or_none(value) -> int | None:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError, OverflowError):     # OverflowError: "inf", "1e400"
        return None


def clean_rows(rows_payload: dict | None) -> list[dict]:
    """Rows of an extrusion_cali_get_result reply with k_value within 0..10 (dropped otherwise)."""
    reply = rows_payload if isinstance(rows_payload, dict) else {}
    filaments = reply.get("filaments")
    diameter = reply.get("nozzle_diameter")
    out = []
    if isinstance(filaments, list):
        for row in filaments:
            if not isinstance(row, dict):
                continue
            k = _num_or_none(row.get("k_value"))
            if k is None or not math.isfinite(k) or k < 0 or k > MAX_K:
                continue
            if row.get("nozzle_diameter") in (None, "") and diameter not in (None, ""):
                row = {**row, "nozzle_diameter": diameter}
            out.append(row)
    return out


def build_result(run: dict | None, raw: list[dict], plate: str, now: float | None = None) -> tuple[dict, list[dict]]:
    """Result from the clean reply rows. Returns (result, the printer's raw ok rows)."""
    at = now if now is not None else time.time()
    chosen = run["chosen"] if run else []
    by_tray: dict[int, dict] = {}
    numbered = 0
    for row in raw:                          # several rows for one slot: the last one wins
        tid = _int_or_none(row.get("tray_id"))
        if tid is None:
            continue
        numbered += 1
        if tid == EXTERNAL_ROW:
            tid = EXTERNAL
        by_tray[tid] = row
    keys = [tray_key(t["unit"], t["tray"]) for t in chosen]
    if keys == [EXTERNAL] and numbered == 1 and EXTERNAL not in by_tray:
        # the external spool sent alone, a single row back under another number: an A1 mini answers for its
        # external spool with tray_id 0 (seen 2026-12-24). Only when the row names the filament that was sent.
        (only,) = by_tray.values()
        if str(only.get("filament_id") or "") == sent_filament_id(chosen[0]) != "":
            by_tray = {EXTERNAL: only}
    rows, raw_ok = [], []
    for t, key in zip(chosen, keys):
        row = by_tray.get(key)
        entry = {"target": t["id"], "target_label": t["label"], "ok": False, "value": "", "text": ""}
        if row is None:
            entry["text"] = tr_marked(NO_ROW)
        else:
            confidence = _int_or_none(row.get("confidence"))
            k = _num_or_none(row.get("k_value"))
            if confidence == 0 and k is not None:
                entry.update(ok=True, value=f"K {k:.3f}")
                raw_ok.append({**row, ROW_SLOT: key})
            else:
                entry["text"] = tr_marked(NOT_MEASURED)
        rows.append(entry)
    ok = any(r["ok"] for r in rows)
    result = {
        "kind": run["kind"] if run else "flow_dynamics",
        "label": run["label"] if run else calibration_label("flow_dynamics"),
        "at": at, "target": ",".join(str(r["target"]) for r in rows),
        "target_label": ", ".join(str(r["target_label"]) for r in rows),
        "plate": plate, "plate_label": plate_label(plate) if plate else "", "rows": rows,
        "ok": ok, "value": calibration_rows_value(rows), "text": "",
        "applyable": ok, "applied": False,
    }
    return result, raw_ok


def failed_result(run: dict | None, plate: str, reason: str, now: float | None = None) -> dict:
    at = now if now is not None else time.time()
    chosen = run["chosen"] if run else []
    rows = [{"target": t["id"], "target_label": t["label"], "ok": False, "value": "", "text": reason}
            for t in chosen]
    return {
        "kind": run["kind"] if run else "flow_dynamics",
        "label": run["label"] if run else calibration_label("flow_dynamics"),
        "at": at, "target": ",".join(str(r["target"]) for r in rows),
        "target_label": ", ".join(str(r["target_label"]) for r in rows),
        "plate": plate or "", "plate_label": plate_label(plate) if plate else "", "rows": rows,
        "ok": False, "value": calibration_rows_value(rows), "text": reason,
        "applyable": False, "applied": False,
    }


def _text(value) -> str:
    """A reply field as string: "0.020" stays "0.020", 0.02 becomes "0.02", None becomes ""."""
    return "" if value is None else str(value)


def _first_int(*values) -> int | None:
    """The first value that reads as a whole number (the printer's own field before AMPI's fallback)."""
    for value in values:
        number = _int_or_none(value)
        if number is not None:
            return number
    return None


def build_set_filaments(raw_ok: list[dict], chosen: list[dict], diameter: str, nozzle: str = "") -> list[dict]:
    """extrusion_cali_set filaments: one per ok row, built from the printer's own row, with the types Bambu Studio
    sends: numbers for tray, AMS unit, slot and extruder; text for the ids, the name, the diameter, k and n. No
    cali_idx: AMPI always adds a new entry (Bambu Studio sends one only to overwrite an existing entry).
    Seen on an X1C (2026-12-24): with these types and the message's own nozzle_diameter (see apply_calibration) the
    printer answered at once, kept every entry and bound each to its tray; with every value as text and no
    nozzle_diameter it neither answered nor kept anything.
    The name is one per slot ("AMPI PLA 1-2", "AMPI TPU ext", the user's choice of 2026-12-24): an A1 mini
    overwrites an entry of the same name and filament, so a name without the slot would let a later run of the same
    profile in another slot overwrite this slot's value, and two such slots of one run share one entry. A row's own
    name stays the base and gets the slot too, for the same reason (rows named none in the hardware test).
    The external spool's AMS unit is always 255, as AMPI names it everywhere (its own reports may say 254)."""
    slots = {tray_key(t["unit"], t["tray"]): t for t in chosen}
    out = []
    for row in raw_ok:
        tid = _int_or_none(row.get("tray_id"))
        key = _int_or_none(row.get(ROW_SLOT))              # the slot build_result matched the row to
        if key is None:
            key = EXTERNAL if tid is None or tid == EXTERNAL_ROW else tid
        slot = slots.get(key) or {}
        external = key == EXTERNAL
        tag = "ext" if external else str(slot.get("id") or f"{key // 4 + 1}-{key % 4 + 1}")
        own = str(row.get("name") or "").strip() or f"AMPI {slot.get('tray_type') or 'filament'}"
        name = own if own.endswith(f" {tag}") else f"{own} {tag}"
        out.append({
            # the printer's own id back, as Bambu Studio does (the external spool may come as 254); 255 if it left it out
            "tray_id": tid if tid is not None else key,
            "extruder_id": _first_int(row.get("extruder_id"), 0),
            "nozzle_id": _text(row.get("nozzle_id") or nozzle),
            "nozzle_diameter": _text(row.get("nozzle_diameter") if row.get("nozzle_diameter") not in (None, "")
                                     else diameter),
            "ams_id": EXTERNAL if external else _first_int(row.get("ams_id"), slot.get("unit"), key // 4),
            "slot_id": _first_int(row.get("slot_id"), 0 if external else slot.get("tray"), 0 if external else key % 4),
            "filament_id": _text(row.get("filament_id") or slot.get("tray_info_idx") or slot.get("profile")),
            "setting_id": _text(row.get("setting_id") or slot.get("row", ("",))[0]),
            "name": name,
            "k_value": _text(row.get("k_value")),
            "n_coef": _text(row.get("n_coef") if row.get("n_coef") not in (None, "") else 0),
        })
    return out


def kept_entry(kept: dict, entries: list[dict]) -> dict | None:
    """The entry of the printer's list (extrusion_cali_get) that an extrusion_cali_set made for one kept filament:
    the same filament_id and name (and setting_id where the entry names one) with the nearest k_value, within what
    the printer shortens. An older entry with that name and value is as good: it holds the same value."""
    k = _num_or_none(kept.get("k_value"))
    best: tuple[tuple, dict] | None = None
    for entry in entries:
        index = _int_or_none(entry.get("cali_idx")) if isinstance(entry, dict) else None
        if index is None or index < 0:  # -1 is no entry: selecting it would set the slot's default value
            continue
        if str(entry.get("filament_id") or "") != kept["filament_id"] or str(entry.get("name") or "") != kept["name"]:
            continue
        if entry.get("setting_id") and kept.get("setting_id") and str(entry["setting_id"]) != kept["setting_id"]:
            continue
        entry_k = _num_or_none(entry.get("k_value"))
        if k is None or entry_k is None or abs(entry_k - k) > KEPT_K_TOLERANCE:
            continue
        # nearest k; on a tie the entry with the kept n_coef, then the newest (the highest index)
        rank = (abs(entry_k - k), not same_value(entry.get("n_coef"), kept.get("n_coef")), -index)
        if best is None or rank < best[0]:
            best = (rank, entry)
    return best[1] if best else None


def entry_index(entry: dict) -> int:
    """A list entry's cali_idx as a number ("860.0" too); kept_entry only returns entries that have one."""
    index = _int_or_none(entry.get("cali_idx"))
    if index is None:
        raise ValueError(f"no cali_idx in {entry!r}")
    return index


def external_tray(store: dict) -> int:
    """The number the printer gives its external spool in its reports (vt_tray id: 254 on an A1 mini, 255 on an X1C
    in the hardware test of 2026-12-24); 255 when it names none."""
    vt = store.get("vt_tray")
    number = _int_or_none(vt.get("id")) if isinstance(vt, dict) else None
    return number if number is not None else EXTERNAL


def build_select(kept: dict, cali_idx: int, diameter: str, external: int) -> dict:
    """extrusion_cali_sel fields for one kept filament, the keys of Bambu Studio's select: the tray, its AMS unit and
    slot, the entry, the filament and the nozzle diameter. The external spool is named by its number in the reports."""
    tray_id = external if kept["ams_id"] == EXTERNAL else kept["tray_id"]
    return {"tray_id": tray_id, "ams_id": kept["ams_id"], "slot_id": kept["slot_id"], "cali_idx": cali_idx,
            "filament_id": kept["filament_id"], "nozzle_diameter": diameter}


def refused(reply: dict) -> bool:
    """A reply that says no: any result but "success" (an empty one counts as taken, as for ams_filament_setting)."""
    result = str(reply.get("result") or "").strip().lower()
    return bool(result) and result != "success"


def same_value(a, b) -> bool:
    """Equal as numbers where both are numbers ("0.40" and 0.4), else as text."""
    x, y = _num_or_none(a), _num_or_none(b)
    return x == y if x is not None and y is not None else str(a) == str(b)


def echoes(sent: dict, keys: tuple[str, ...]):
    """A check for _ask: the reply repeats what was sent under these keys wherever it names them. Replies go to
    every client (2026-12-24), so another client's reply under the same sequence id and command is no answer."""
    def check(reply: dict) -> bool:
        return all(same_value(reply[k], sent[k]) for k in keys if k in sent and reply.get(k) not in (None, ""))
    return check


SEL_ECHO = ("tray_id", "ams_id", "slot_id", "cali_idx", "filament_id", "nozzle_diameter")


def keep_echo(filaments: list[dict], diameter: str):
    """The check for extrusion_cali_set's answer: an A1 mini repeated the message (2026-12-24); where a reply names
    filaments, they are the ones sent (by name)."""
    names = sorted(str(f["name"]) for f in filaments)
    same_diameter = echoes({"nozzle_diameter": diameter}, ("nozzle_diameter",))

    def check(reply: dict) -> bool:
        rows = reply.get("filaments")
        if isinstance(rows, list) and rows \
                and sorted(str(r.get("name") or "") for r in rows if isinstance(r, dict)) != names:
            return False
        return same_diameter(reply)
    return check


def kept_slot(kept: dict) -> str:
    """The slot id ("1-2", "ext") a kept filament of extrusion_cali_set was measured for."""
    return "ext" if kept["ams_id"] == EXTERNAL else f"{kept['ams_id'] + 1}-{kept['slot_id'] + 1}"


def kept_label(kept: dict, chosen: list[dict]) -> str:
    """The slot label a kept filament was measured for, as the dialog showed it."""
    key = EXTERNAL if kept["ams_id"] == EXTERNAL else tray_key(kept["ams_id"], kept["slot_id"])
    return next((str(t["label"]) for t in chosen if tray_key(t["unit"], t["tray"]) == key), str(key))
