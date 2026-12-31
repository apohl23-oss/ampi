"""Driver for Bambu Lab printers on the LAN (MQTT over TLS, port 8883).

Note: newer Bambu firmware only accepts control commands from the LAN with LAN mode and developer
mode enabled. Reading usually works without them.
"""

from __future__ import annotations

import asyncio
import ftplib
import hashlib
import itertools
import json
import logging
import math
import os
import re
import shutil
import ssl
import struct
import sys
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, replace
from functools import partial, reduce
from pathlib import Path

import aiohttp

from ..gcode_check import color_list, color_type, model_info, propose_slots
from ..i18n import N_, get_language, tr, tr_marked
from ..materials import DEFAULT_MATERIALS, find_profile
from ..model import ACTIVE, Alert, Fan, Filament, Heater, PrinterState, PrintObject, speed_level_for
from ..object_use import ObjectUse
from ..printer_files import stream_blocking
from ..proc import no_window, reap
from ..speech import farbname
from . import bambu_cali, bambu_files, bambu_hms, bambu_liveview
from .base import (CALIBRATION_READY, NotSupported, PrinterDriver, PrinterError, calibration_label, check_speed,
                   check_target, split_jpegs, url_frames)

log = logging.getLogger(__name__)

JPEG_CAMERA_MODELS = ("p1", "a1")          # camera image via TLS socket on port 6000 (also a1mini); others: RTSPS 322
_frame_clock = time.monotonic               # when a camera image arrived (tests replace it)
CHAMBER_MODELS = ("x1", "h2", "p2", "h3", "p3")    # models with a real chamber sensor
FAN_CODES = {"part": "P1", "aux": "P2", "chamber": "P3"}
# The A1 and A1 mini have neither an aux nor a chamber fan, yet their firmware reports big_fan1_speed and
# big_fan2_speed ("0") like the other models (a tester's A1 mini, firmware 01.09.00.00)
NO_AUX_FAN_MODELS = ("a1",)
# Maximum nozzle and bed temperature per model series (Bambu spec sheets, wiki and Bambu Studio's printer
# files; X1 at 220–240 V). Most specific first, because "a1mini" also starts with "a1".
HEATER_LIMITS = (("a1mini", 300.0, 80.0), ("a1", 300.0, 100.0), ("p1", 300.0, 100.0), ("p3c", 300.0, 110.0),
                 ("x1", 300.0, 110.0), ("h2", 350.0, 120.0), ("h3c", 350.0, 120.0))
NO_TRAY, EXTERNAL_TRAY = 255, 254         # ams.tray_now: nothing loaded / the external spool
# Dual-nozzle printers (H2D, H2C): device.extruder.info[].id 0 is the right (main) nozzle, 1 the left one
NOZZLES = {0: ("nozzle", N_("Right nozzle")), 1: ("nozzle_left", N_("Left nozzle"))}
# A printer with two nozzles (H2D, H2C) has an external spool per nozzle and reports them only in print.vir_slot, by
# Bambu Studio's ids: VIRTUAL_TRAY_MAIN_ID 255 feeds the right nozzle (MAIN_EXTRUDER_ID 0), VIRTUAL_TRAY_DEPUTY_ID
# 254 the left one (DEPUTY_EXTRUDER_ID 1). A tester's H2C fed its left nozzle from 254 (snow 0xFEFF on extruder 1).
NOZZLE_SPOOLS = {255: ("ext-r", N_("External spool (right)")), 254: ("ext-l", N_("External spool (left)"))}
# Jog as the slicer's device tab does it: soft endstops on, relative move, previous mode restored
JOG_GCODE = ("M211 S \nM211 X1 Y1 Z1\nM1002 push_ref_mode\nG91 \nG1 {axis}{distance:.1f} F{feed}\n"
             "M1002 pop_ref_mode\nM211 R\n")
JOG_FEED = {"x": 3000, "y": 3000, "z": 900}
# Sending a print (FTPS upload, then print.project_file as Bambu Studio and ha-bambulab send it in LAN mode)
SDCARD_URL_MODELS = ("x1", "p1", "a1")      # take file:///sdcard/…; newer models (P2S, H2 …) take ftp:///…
NO_SEND_MODELS = ("h3", "p3")               # tool changers: ams_mapping also needs the nozzle, not built yet
# SwapTek tool changers (H3C with 9 heads, P3C with 7), as a tester's H3C reported while printing (firmware
# 01.01.03.44) and a P3C after a print: device.nozzle.info lists every head by position (addr_id 0 = head 1) with
# id 16 + position while it is parked and id 0 while it sits on the extruder; head n has its own external spool as
# virtual slot 256 − n in vir_slot (head 9 printed from 247); the built-in AMS measures humidity per drying zone
# (zone_info). The top-level nozzle fields do not follow the mounted head (nozzle_temper 35, target 0 while it
# printed at 220 °C); device.extruder.info does.
SWAPTEK_MODELS = ("h3", "p3")
START_ACK_S = 15.0
# Storage AMPI may list and delete in: where sent files and Bambu Studio's prints land, and the timelapse videos.
# Never logger, recorder, model, image or ipcam (the printer's own), never subfolders.
STORAGE_FOLDERS = (("/", N_("Main folder")), ("/cache", N_("Cache")), ("/timelapse", N_("Timelapse videos")))
PRINT_FOLDERS = ("/", "/cache")            # where print files lie: sent in LAN mode, sent through the cloud
# Filament of a tray (print.ams_filament_setting, as Bambu Studio sends it): AMPI's material, the type the AMS stores
# (tray_type) and the id of Bambu Studio's generic profile for it (tray_info_idx, from its "Generic … @base" files).
SLOT_TYPES = {name: (tray_type, profile) for name, tray_type, profile in (
    ("PLA", "PLA", "GFL99"), ("PLA Silk", "PLA", "GFL96"), ("PLA-CF", "PLA-CF", "GFL98"),
    ("PETG", "PETG", "GFG99"), ("PETG HF", "PETG", "GFG96"), ("PETG-CF", "PETG-CF", "GFG98"),
    ("ABS", "ABS", "GFB99"), ("ASA", "ASA", "GFB98"), ("PC", "PC", "GFC99"), ("PA", "PA", "GFN99"),
    ("PA-CF", "PA-CF", "GFN98"), ("TPU", "TPU", "GFU99"), ("HIPS", "HIPS", "GFS98"), ("PVA", "PVA", "GFS99"),
    ("PP", "PP", "GFP97"),
)}
# Swatches for the dialog; the AMS stores any colour, so these are only quick picks
SLOT_COLORS = (
    (N_("White"), "#FFFFFF"), (N_("Light gray"), "#C0C0C0"), (N_("Gray"), "#808080"), (N_("Dark gray"), "#404040"),
    (N_("Black"), "#000000"), (N_("Red"), "#E02020"), (N_("Orange"), "#FF7F00"), (N_("Yellow"), "#FFE000"),
    (N_("Green"), "#00AE42"), (N_("Dark green"), "#006030"), (N_("Turquoise"), "#00B0B0"),
    (N_("Light blue"), "#80C0FF"), (N_("Blue"), "#0050D0"), (N_("Purple"), "#7030A0"), (N_("Pink"), "#FF80C0"),
    (N_("Brown"), "#7A4A20"),
)
HEX_COLOR = re.compile(r"#[0-9A-F]{6}")
SLOT_ACK_S = 8.0


def tray_number(slot: str) -> int | None:
    """A slot's number in ams_mapping: AMS id × 4 + tray, an AMS HT its own id (from 128); None for the external
    spool or an unknown slot. AMPI's slot ids count from 1 ("1-2" = AMS 1, tray 2)."""
    match = re.fullmatch(r"(\d+)-(\d+)", slot or "")
    if not match:
        return None
    unit, tray = int(match.group(1)) - 1, int(match.group(2)) - 1
    if unit >= 128:
        return unit
    return unit * 4 + tray if unit >= 0 and 0 <= tray < 4 else None
# HMS: module = top byte of attr, severity = upper 16 bits of code.
# Texts are English source strings, translated where they are used.
HMS_MODULES = {0x03: N_("Motion control"), 0x05: N_("Mainboard"), 0x07: N_("AMS"), 0x08: N_("Print head"),
               0x0C: N_("Camera AI detection"), 0x12: N_("AMS lite"), 0x18: N_("AMS HT")}
HMS_SEVERITY = {1: N_("fatal"), 2: N_("serious"), 3: N_("notice"), 4: N_("info")}
# HMS codes the printer sends for routine progress, not for a problem (ha-bambulab keeps the same list as
# HMS_STATUS_CODES): shown as what the printer is doing right now, never as an alert or an event. The X1C, for
# example, pauses after the first layer, lowers the nozzle to 140 °C and scans the layer.
HMS_STATUS = {"0C00_0300_0003_000B": N_("Inspecting the first layer – please wait a moment")}
# Print errors that only say the print was cancelled (Bambu's own texts: "The task was canceled", "The task was
# cancelled"). The X1C (01.12) and the A1 mini (01.08) end a print cancelled from AMPI, the screen or the app as
# FAILED with 0300_400C: a cancel, not a fault, so no alert and the print counts as cancelled.
CANCEL_ERRORS = (0x0300400C, 0x0500400E)
# What the printer is doing during a print (print.stg_cur), shown as its message while it prints or is paused.
# The numbers follow Bambu Studio (DeviceManager, get_stage_string); the wording is AMPI's. 0 is printing,
# 255 and -1 mean none. A pause shows its reason here, so the texts for pauses name only the reason.
STAGES = {
    1: N_("Measuring the bed"),
    2: N_("Preheating the bed"),
    3: N_("Calibrating vibration compensation"),
    4: N_("Changing filament"),
    5: N_("Pause in the print file (M400)"),
    6: N_("Filament ran out"),
    7: N_("Heating the nozzle"),
    8: N_("Calibrating the flow dynamics"),
    9: N_("Scanning the bed surface"),
    10: N_("Inspecting the first layer"),
    11: N_("Identifying the build plate"),
    12: N_("Calibrating the micro lidar"),
    13: N_("Homing the toolhead"),
    14: N_("Cleaning the nozzle tip"),
    15: N_("Checking the extruder temperature"),
    16: N_("Paused by the user"),
    17: N_("Front cover fell off"),
    18: N_("Calibrating the micro lidar"),
    19: N_("Calibrating the flow ratio"),
    20: N_("Nozzle temperature fault"),
    21: N_("Bed temperature fault"),
    22: N_("Unloading filament"),
    23: N_("Step loss"),
    24: N_("Loading filament"),
    25: N_("Calibrating motor noise cancellation"),
    26: N_("AMS offline"),
    27: N_("Heatbreak fan too slow"),
    28: N_("Chamber temperature control problem"),
    29: N_("Cooling the chamber"),
    30: N_("Pause the user added to the print file"),
    31: N_("Playing the motor noise test"),
    32: N_("Filament clumped on the nozzle"),
    33: N_("Filament cutter error"),
    34: N_("First layer error"),
    35: N_("Nozzle clogged"),
    36: N_("Measuring the motion precision"),
    37: N_("Improving the motion precision"),
    38: N_("Measuring the motion precision"),
    39: N_("Calibrating the nozzle offset"),
    40: N_("Measuring the bed at high temperature"),
    41: N_("Checking the quick-release lever"),
    42: N_("Checking the door and the top cover"),
    43: N_("Calibrating the laser"),
    44: N_("Checking the platform"),
    45: N_("Locating the BirdsEye camera"),
    46: N_("Calibrating the BirdsEye camera"),
    47: N_("Measuring the bed (phase 1)"),
    48: N_("Measuring the bed (phase 2)"),
    49: N_("Heating the chamber"),
    50: N_("Adjusting the bed temperature"),
    51: N_("Printing calibration lines"),
    52: N_("Checking the material"),
    53: N_("Calibrating the live view camera"),
    54: N_("Waiting for the bed to reach its temperature"),
    55: N_("Checking the material position"),
    56: N_("Calibrating the cutting module offset"),
    57: N_("Measuring the surface"),
    58: N_("Warming up for a better first layer"),
    59: N_("Homing the blade holder"),
    60: N_("Calibrating the camera offset"),
    61: N_("Calibrating the blade holder position"),
    62: N_("Testing the hotend change"),
    63: N_("Waiting for the chamber temperature to even out"),
    64: N_("Preparing the hotend"),
    65: N_("Calibrating the clump detection"),
    66: N_("Cleaning the chamber air"),
    67: N_("Measuring the rotary attachment"),
    68: N_("Moving the toolhead over the purge chute"),
    69: N_("Cooling the nozzle"),
    70: N_("Moving the toolhead to the middle of the bed"),
    72: N_("Detecting the hotend type"),
    73: N_("Checking the build plate alignment"),
    74: N_("Checking the bed for foreign objects"),
    75: N_("Checking under the bed for foreign objects"),
    76: N_("Pre-extruding before the print"),
    77: N_("Preparing the AMS"),
    82: N_("Letting the bed temperature settle"),
}
XCAM_FLAGS = (("spaghetti_detector", N_("Spaghetti")), ("first_layer_inspector", N_("First layer")),
              ("buildplate_marker_detector", N_("Detect build plate")), ("print_halt", N_("Halt on error")))
LIVEVIEW_NOTE = N_("LAN liveview is switched off on the printer, so it sends no camera image. Switch it on in the "
                   "printer's settings (LAN Only → LAN liveview).")
FFMPEG_NOTE = N_("The camera image of this printer needs ffmpeg. Install it (Windows: winget install Gyan.FFmpeg, "
                 "macOS: brew install ffmpeg, Linux: the ffmpeg package) and restart AMPI.")
CLOUD_NOTE = N_("Monitoring only: in cloud mode the printer does not accept control commands from AMPI. "
                "Control it with Bambu Handy/Studio or enable developer mode.")
# Object skipping: the objects come from the print's file on the printer (see bambu_files)
OBJECTS_READING = N_("Reading the objects of this print from the printer …")
OBJECTS_MISSING = N_("AMPI could not find this print's file on the printer, so it cannot skip objects here. Prints "
                     "started from the cloud or Bambu Handy are often not reachable over the LAN.")
OBJECTS_UNREADABLE = N_("AMPI could not read this print's file from the printer, so it cannot skip objects here.")
OBJECTS_UNLABELLED = N_("This print was sliced without object labels, so the printer cannot leave objects out.")
OBJECT_TRIES, OBJECT_RETRY_S = 3, 20.0     # the printer may still be unpacking the file when the print starts
SKIP_ACK_S = 8.0
# Filament use after a print: which trays fed its filaments (print_trays) and the plate's grams (bambu_files)
USAGE_TRIES = 2                    # the printer may still hold the file right after the print, but not for long


def hms_code(item: dict) -> str | None:
    """The HMS code as Bambu writes it, e.g. 0C00_0300_0003_000B; None for an empty or broken entry."""
    try:
        attr, code = int(item.get("attr", 0)), int(item.get("code", 0))
    except (TypeError, ValueError, AttributeError):
        return None
    if not attr and not code:
        return None
    return f"{attr >> 16:04X}_{attr & 0xFFFF:04X}_{code >> 16:04X}_{code & 0xFFFF:04X}"


def hms_place(attr: int) -> str:
    """The AMS unit and slot an HMS code names, labelled as AMPI labels the slots ("AMS 2 · 1"); "" for other
    modules. attr is module, unit and part, one byte each: an AMS (0x07) or AMS lite (0x12) counts its units from
    0 (Bambu's A), a slot is part 0x20–0x23; an AMS HT (0x18) is unit 0–7 or 0x80–0x87."""
    module, unit, part = (attr >> 24) & 0xFF, (attr >> 16) & 0xFF, (attr >> 8) & 0xFF
    if module == 0x18 and (unit & 0x7F) < 8:
        return _tray_label(128 + (unit & 0x7F), 0)
    if module in (0x07, 0x12) and unit < 8:
        if part >> 4 == 2 and (part & 0xF) < 4:
            return _tray_label(unit, part & 0xF)
        return tr("AMS {unit}", unit=unit + 1)
    return ""


def hms_alert(item: dict, texts=None) -> Alert | None:
    """texts(kind, code): Bambu's own text for the code, or "" (see bambu_hms)."""
    full = hms_code(item)
    if full is None or full in HMS_STATUS:          # routine progress is no alert
        return None
    attr, code = int(item.get("attr", 0)), int(item.get("code", 0))
    severity = code >> 16
    level = "critical" if severity in (1, 2) else "warn"
    known = texts("hms", full) if texts else ""
    if known:
        return Alert(key=f"hms-{full}", level=level, text=known, code=full)
    module_id = (attr >> 24) & 0xFF
    module = hms_place(attr) or (tr_marked(HMS_MODULES[module_id]) if module_id in HMS_MODULES else tr("Printer"))
    if severity in HMS_SEVERITY:
        text = tr("{module} reports HMS {code} ({severity})", module=module, code=full,
                  severity=tr_marked(HMS_SEVERITY[severity]))
    else:
        text = tr("{module} reports HMS {code}", module=module, code=full)
    return Alert(key=f"hms-{full}", level=level, text=text, code=full)


def _tls_context() -> ssl.SSLContext:
    # Bambu printers use a self-signed certificate without a matching host name.
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def find_ffmpeg() -> str | None:
    """ffmpeg for the RTSPS cameras: on the PATH, or where the usual installers put it. An autostart may run with a
    shorter PATH than the user's shell: launchd on macOS lacks Homebrew's folder, and Windows hands a program the
    PATH of the login, so a fresh winget install is only on it after the next one."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    places = [Path(sys.executable).parent / exe]          # beside ampi.exe (installer) or the venv's python
    if os.name == "nt":
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        places += [local / "Microsoft" / "WinGet" / "Links" / exe,
                   *sorted(local.glob(f"Microsoft/WinGet/Packages/Gyan.FFmpeg*/*/bin/{exe}")),
                   Path(os.environ.get("ProgramFiles") or "C:/Program Files") / "ffmpeg" / "bin" / exe,
                   Path("C:/ffmpeg/bin") / exe,
                   Path(os.environ.get("ProgramData") or "C:/ProgramData") / "chocolatey" / "bin" / exe,
                   Path.home() / "scoop" / "shims" / exe]
    else:
        places += [Path("/opt/homebrew/bin/ffmpeg"), Path("/usr/local/bin/ffmpeg"), Path("/usr/bin/ffmpeg")]
    for place in places:
        try:
            if place.is_file():
                return str(place)
        except OSError:
            continue
    return None


def liveview(store: dict) -> bool | None:
    """Whether the printer serves its RTSPS stream: ipcam.rtsp_url is "disable" while LAN liveview is switched off
    and the stream's address while it is on. None when the printer does not say."""
    ipcam = store.get("ipcam")
    if not isinstance(ipcam, dict) or "rtsp_url" not in ipcam:
        return None
    url = str(ipcam.get("rtsp_url") or "").strip().lower()
    if url in ("disable", "disabled"):
        return False
    return True if url.startswith("rtsp") else None


async def _keep_tail(stream, tail: deque) -> None:
    """Reads ffmpeg's error output to its end, keeping the last lines (an unread pipe would block ffmpeg)."""
    while line := await stream.readline():
        if text := line.decode("utf-8", "replace").strip():
            tail.append(text)


def merge_report(store: dict, message: dict) -> None:
    """Merges a (partial) message from device/<serial>/report into the overall state."""
    part = message.get("print")
    if isinstance(part, dict):
        known = (store.get("ams") or {}).get("ams") if isinstance(store.get("ams"), dict) else None
        _merge(store, part)
        units = (part.get("ams") or {}).get("ams") if isinstance(part.get("ams"), dict) else None
        if isinstance(units, list) and units and isinstance(known, list):
            store["ams"]["ams"] = _merge_units(known, units)


def note_light(store: dict, reply: dict) -> None:
    """The printer's answer to ledctrl: a light it switched, taken into the report at once. Its next report says so
    only 1.7 to 4 s later (measured on an X1C and two A1 minis, which report every 1 to 3 s when idle), while the
    answer comes after 0.01 to 0.6 s. An answer without success changes nothing."""
    node, mode = str(reply.get("led_node") or ""), str(reply.get("led_mode") or "")
    if reply.get("result") != "success" or not node or mode not in ("on", "off", "flashing"):
        return
    lights = [dict(item) for item in store.get("lights_report") or [] if isinstance(item, dict)]
    for item in lights:
        if item.get("node") == node:
            item["mode"] = mode
            break
    else:
        lights.append({"node": node, "mode": mode})
    store["lights_report"] = lights


def _merge_units(known: list, units: list) -> list:
    """AMS units and their trays by id. The firmware also sends a unit or tray with only the fields that changed
    (a tray's new flow value after extrusion_cali_sel), which must not blank its material and colour. Units not in
    the message stay; an empty list (no AMS any more) replaces them all, see merge_report."""
    merged = {str(u.get("id")): u for u in known if isinstance(u, dict)}
    for unit in units:
        if not isinstance(unit, dict):
            continue
        old = merged.get(str(unit.get("id")), {})
        new = {**old, **unit}
        if isinstance(unit.get("tray"), list) and isinstance(old.get("tray"), list):
            new["tray"] = _merge_trays(old["tray"], unit["tray"])
        merged[str(unit.get("id"))] = new
    return sorted(merged.values(), key=lambda u: _num(u.get("id"), 0) or 0)


def _merge_trays(known: list, trays: list) -> list:
    """A tray with its filament (tray_type) replaces the old one, so nothing of the previous spool stays (its cols);
    a bare id, or a state without the spool bit, is an emptied tray (as the A1 mini reports one); anything else only
    updates the fields it carries."""
    merged = {str(t.get("id")): t for t in known if isinstance(t, dict)}
    for tray in trays:
        if not isinstance(tray, dict):
            continue
        tray_id = str(tray.get("id"))
        emptied = set(tray) <= {"id", "state"} and not int(_num(tray.get("state"), 0) or 0) & 1
        merged[tray_id] = tray if "tray_type" in tray or emptied else {**merged.get(tray_id, {}), **tray}
    return sorted(merged.values(), key=lambda t: _num(t.get("id"), 0) or 0)


def _merge(target: dict, values: dict) -> None:
    for key, value in values.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = value


def _num(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def slot_id(unit: int, tray: int) -> str:
    """AMPI's slot id of an AMS unit and tray (0-based ids), named as map_report names the trays: "1-4" for unit 0
    tray 3, "129-1" for the first AMS HT (unit 128, one tray); "ext" for the external spool (unit 254/255)."""
    if unit in (EXTERNAL_TRAY, NO_TRAY):
        return "ext"
    return f"{unit + 1}-{tray + 1}"


def _tray_slot(unit: int, tray: int) -> str | None:
    """slot_id for a unit and tray a mapping names, None when no such tray exists (an AMS has trays 0–3, an AMS HT
    one, the external spool is unit 254/255)."""
    if unit in (EXTERNAL_TRAY, NO_TRAY):
        return "ext"
    if 0 <= unit < 128 and 0 <= tray < 4 or 128 <= unit < EXTERNAL_TRAY and tray == 0:
        return slot_id(unit, tray)
    return None


def print_trays(report: dict) -> dict[int, str] | None:
    """Which tray feeds each filament of the print a report belongs to, {filament index (0-based): slot id}.

    Three task-level fields carry it, array index = slicer filament − 1: mapping (unit << 8 | tray, 65535 unused),
    ams_mapping (unit × 4 + tray, AMS HT its own id, 254/255 external, -1 unused) and ams_mapping2 ([{ams_id,
    slot_id}]). mapping first, then ams_mapping2, then ams_mapping. Unused entries are left out; None when the report
    has none of the three fields."""
    if not isinstance(report, dict):
        return None
    used: dict[int, str] | None = None
    raw = report.get("mapping")
    if isinstance(raw, list):
        used = {}
        for index, value in enumerate(raw):
            value = _num(value)
            slot = _tray_slot(int(value) >> 8, int(value) & 0xFF) if value is not None and 0 <= value < 0xFFFF \
                else None
            if slot:
                used[index] = slot
    raw = report.get("ams_mapping2")
    if used is None and isinstance(raw, list):
        used = {}
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            unit, tray = _num(item.get("ams_id")), _num(item.get("slot_id"))
            if unit is None or tray is None or not 0 <= unit < 0xFFFF or not 0 <= tray < NO_TRAY:
                continue                      # -1 not mapped, slot_id 255 not used
            slot = "ext" if int(unit) in (EXTERNAL_TRAY, NO_TRAY) else _tray_slot(int(unit), int(tray))
            if slot:
                used[index] = slot
    raw = report.get("ams_mapping")
    if used is None and isinstance(raw, list):
        used = {}
        for index, value in enumerate(raw):
            value = _num(value)
            if value is None or not 0 <= value < 256:
                continue
            # An AMS HT is its own id with one tray, which slot_id names as "129-1"
            used[index] = slot_id(int(value), 0) if int(value) >= 128 else slot_id(int(value) // 4, int(value) % 4)
    return used


def start_trays(mappings: dict) -> dict[int, str]:
    """The trays a start AMPI sends chose, {filament index: slot id}, from its use_ams and ams_mapping (see
    filament_mapping). The external spool has no tray number in ams_mapping, so it is left out there: "ext" only when
    the print uses that one filament."""
    trays = dict(print_trays({"ams_mapping": mappings.get("ams_mapping")}) or {})
    if mappings.get("use_ams") is False and len(trays) <= 1 and trays:
        trays = {0: "ext"}
    return trays


def _color(value) -> str:
    text = str(value or "")
    return f"#{text[:6].upper()}" if len(text) >= 6 else ""


def _tray_colors(tray: dict) -> dict:
    """colors and color_type of a tray whose filament has several colours: "cols" lists them, "ctype" says how they
    run (Bambu Studio: 0 gradient along the filament, 1 side by side). Empty for one colour."""
    colors = color_list(tray.get("cols") or [])
    if len(colors) < 2:
        return {}
    kind = {0: "gradient", 1: "multi"}.get(int(_num(tray.get("ctype"), 1) or 0), "multi")
    return {"colors": colors, "color_type": color_type(kind, len(colors))}


def _tray_rfid(tray: dict) -> dict | None:
    """What the AMS read from a Bambu spool's RFID tag, or None for a spool without one (it reports zeros and no
    product code). tray_uuid names the spool and is the same on both of its tags, unlike tag_uid (the chip); it leaves
    AMPI only as a hash, the way the diagnostic report hides it."""
    uuid_text = str(tray.get("tray_uuid") or "").strip()
    product = str(tray.get("tray_id_name") or "").strip()
    name = str(tray.get("tray_sub_brands") or "").strip()
    if not uuid_text.strip("0") or not (product or name):
        return None
    weight, diameter = _num(tray.get("tray_weight")), _num(tray.get("tray_diameter"))
    color = str(tray.get("tray_color") or "")
    return {"tag": "bambu:" + hashlib.sha256(uuid_text.encode()).hexdigest()[:16], "vendor": "Bambu Lab",
            "name": name, "product": product, "weight": weight if weight and weight > 0 else None,
            "diameter": diameter if diameter and diameter > 0 else None,
            "clear": len(color) == 8 and color.endswith("00")}       # alpha 0: a clear filament, not a black one


def _packed(value) -> tuple[float | None, float | None]:
    """H2-generation firmware packs a temperature with its target: current in the low 16 bits, target above."""
    raw = _num(value)
    if raw is None:
        return None, None
    raw = int(raw)
    return float(raw & 0xFFFF), float(raw >> 16)


def nozzle_range(tray: dict) -> tuple[int | None, int | None]:
    """The nozzle range of a tray's filament (nozzle_temp_min/max, from the spool's tag or the filament set in the
    slicer); an empty tray reports 0 and 0."""
    low, high = _num(tray.get("nozzle_temp_min")), _num(tray.get("nozzle_temp_max"))
    if low is None or high is None or not 100 <= low <= high <= 500:
        return None, None
    return int(low), int(high)


def ams_climate(units: list) -> list[dict]:
    """The humidity in each AMS that measures it. humidity_raw is the relative humidity in percent (the classic AMS,
    AMS 2 Pro and AMS HT send it); the AMS lite has no sensor and reports 0 % at 0.0 °C. The 1–5 level in "humidity"
    is left out: sources disagree on which end is dry. dry_time is the drying time left, in minutes. The built-in AMS
    of the SwapTek tool changers (H3C, P3C) has no unit value but one per drying zone (zone_info, with its slots):
    one entry per zone then, labelled with the zone's slots when there are several."""
    out = []
    for unit in units:
        if not isinstance(unit, dict):
            continue
        unit_id = int(_num(unit.get("id"), 0) or 0)
        label = (tr("AMS HT {unit}", unit=unit_id - 127) if unit_id >= 128
                 else tr("Built-in AMS") if unit_id >= 32 else tr("AMS {unit}", unit=unit_id + 1))
        zones = [z for z in unit.get("zone_info") or [] if isinstance(z, dict)]
        if _num(unit.get("humidity_raw")) is not None or not zones:
            entry = _climate(unit, str(unit_id), label)
            out += [entry] if entry else []
            continue
        for zone in zones:
            slots = ", ".join(str(int(s) + 1) for s in zone.get("zone_slots") or [] if _num(s) is not None)
            zone_id = int(_num(zone.get("zone_id"), 0) or 0)
            entry = (_climate(zone, str(unit_id), label) if len(zones) == 1 else
                     _climate(zone, f"{unit_id}-{zone_id}", tr("{ams} · slots {slots}", ams=label, slots=slots)))
            out += [entry] if entry else []
    return out


def _climate(source: dict, ident: str, label: str) -> dict | None:
    """One ams_climate entry from an AMS unit or a drying zone; None without a humidity reading."""
    pct, temp = _num(source.get("humidity_raw")), _num(source.get("temp"))
    pct = int(pct) if pct is not None and 0 < pct <= 100 else None
    temp = round(temp, 1) if temp is not None and 0 < temp < 120 else None
    if pct is None:
        return None
    dry = _num(source.get("dry_time"))
    return {"id": ident, "label": label, "humidity_pct": pct, "temp_c": temp,
            "dry_min": int(dry) if dry and dry > 0 else 0}


def _tray_label(unit_id: int, tray_id: int) -> str:
    if unit_id >= 128:                      # AMS HT: one tray per unit, ids from 128
        return tr("AMS HT {unit}", unit=unit_id - 127)
    if unit_id >= 32:                       # the AMS built into H3C (id 32) and P3C (id 33 in a tester's report)
        return tr("Built-in AMS · {slot}", slot=tray_id + 1)
    return tr("AMS {unit} · {slot}", unit=unit_id + 1, slot=tray_id + 1)


def _loaded_trays(store: dict, extruders: list[dict], heaters: list[Heater]) -> dict:
    """Which tray feeds which nozzle: {(ams id, tray id) or "ext": nozzle label ("" with one nozzle)}.

    Newer firmware: device.extruder.info[].snow = AMS id << 8 | tray, 0xFFFF none, AMS id 254/255 the external
    spool, which is also kept as ("ext", 254) or ("ext", 255): an H2 has one per nozzle (see NOZZLE_SPOOLS). Older
    firmware: ams.tray_now = AMS id × 4 + tray, AMS HT with its own id, 254 external, 255 none."""
    feeds: dict = {}
    if extruders:
        labels = {h.id: h.label for h in heaters}
        for e in extruders:
            snow = _num(e.get("snow"))
            if snow is None or int(snow) == 0xFFFF:
                continue
            ams_id, tray_id = int(snow) >> 8, int(snow) & 0xFF
            ident = NOZZLES.get(int(_num(e.get("id"), 0) or 0)) if len(extruders) > 1 else None
            head = labels.get(ident[0], "") if ident else ""
            feeds["ext" if ams_id in (254, 255) else (ams_id, tray_id)] = head
            if ams_id in (254, 255):
                feeds[("ext", ams_id)] = head
        return feeds
    now = int(_num((store.get("ams") or {}).get("tray_now"), NO_TRAY) or 0)
    if now == EXTERNAL_TRAY:
        feeds["ext"] = ""
    elif now >= 128 and now != NO_TRAY:
        feeds[(now, 0)] = ""
    elif now < 16:
        feeds[(now >> 2, now & 3)] = ""
    return feeds


def _mounted_head(device: dict) -> str:
    """The head on a SwapTek tool changer's extruder (see SWAPTEK_MODELS); "" while every head is parked."""
    for item in (device.get("nozzle") or {}).get("info") or []:
        position = _num(item.get("addr_id")) if isinstance(item, dict) else None
        if position is not None and _num(item.get("id")) == 0:
            return tr("Head {n}", n=int(position) + 1)
    return ""


def _head_spools(slots: list, feeds: dict, active: str) -> list[Filament]:
    """The external spools of a SwapTek tool changer's heads (vir_slot, see SWAPTEK_MODELS) that name a material.
    Their slot ids ("ext-247") are none tray_number knows, so AMPI shows them but never sends them to the printer:
    how ams_filament_setting addresses a virtual slot is not measured yet."""
    out = []
    for spool in slots:
        if not isinstance(spool, dict) or not spool.get("tray_type"):
            continue
        ident = int(_num(spool.get("id"), 0) or 0)
        if not 0 < 256 - ident <= 16:
            continue
        # the mounted head's feed: AMS id << 8 | tray, so 247 → (247, tray); 254/255 count as "ext" there
        head = feeds.get("ext") if ident in (EXTERNAL_TRAY, NO_TRAY) else next(
            (label for key, label in feeds.items() if isinstance(key, tuple) and key[0] == ident), None)
        remain = _num(spool.get("remain"))
        low, high = nozzle_range(spool)
        out.append(Filament(
            slot=f"ext-{ident}", label=tr("Head {n} · external spool", n=256 - ident),
            material=str(spool["tray_type"]), color=_color(spool.get("tray_color")),
            vendor=str(spool.get("tray_sub_brands") or ""), present=True,
            remaining=int(remain) if remain is not None and remain >= 0 else None,
            loaded=head is not None, head=active if head == "" else head or "", rfid=_tray_rfid(spool),
            nozzle_min=low, nozzle_max=high, **_tray_colors(spool)))
    return out


def _external_spool(spool: dict, slot: str, label: str, head: str | None) -> Filament:
    """An external spool that names a material (vt_tray, or an H2's vir_slot entry): no AMS tray, so neither a
    remaining amount nor a tag. head: the nozzle it feeds ("" with one nozzle), None when it feeds none."""
    low, high = nozzle_range(spool)
    return Filament(slot=slot, label=label, material=str(spool["tray_type"]), color=_color(spool.get("tray_color")),
                    present=True, loaded=head is not None, head=head or "", nozzle_min=low, nozzle_max=high,
                    **_tray_colors(spool))


def _nozzle_spools(slots: list, feeds: dict) -> list[Filament]:
    """The external spools of a printer with two nozzles (see NOZZLE_SPOOLS) that name a material. Their slot ids
    ("ext-l", "ext-r") are none tray_number knows, so AMPI shows them but never sends them to the printer, like a
    SwapTek head's (see _head_spools): how a start or ams_filament_setting addresses them is not measured yet."""
    out = []
    for spool in slots:
        if not isinstance(spool, dict) or not spool.get("tray_type"):
            continue
        ident = int(_num(spool.get("id"), 0) or 0)
        if ident in NOZZLE_SPOOLS:
            slot, label = NOZZLE_SPOOLS[ident]
            out.append(_external_spool(spool, slot, tr_marked(label), feeds.get(("ext", ident))))
    return sorted(out, key=lambda f: f.slot)            # left before right, whatever order the printer lists


def map_report(state: PrinterState, store: dict, model: str, now: float | None = None, texts=None) -> None:
    """Maps the merged report onto the common model (labels in the current language). texts(kind, code): Bambu's own
    text for an HMS code or a print error, or "" (see bambu_hms); without it the alerts name the code."""
    now = now or time.time()
    error_code = int(_num(store.get("print_error"), 0) or 0)
    if error_code in CANCEL_ERRORS:
        error_code = 0
    gcode_state = str(store.get("gcode_state") or "").upper()
    state.online = True
    state.status = {
        "IDLE": "standby", "INIT": "standby", "": "standby", "PREPARE": "printing", "SLICING": "busy",
        "RUNNING": "printing", "PAUSE": "paused", "FINISH": "complete",
        "FAILED": "error" if error_code else "cancelled",
    }.get(gcode_state, "standby")
    layer, total = store.get("layer_num"), store.get("total_layer_num")
    if state.status == "complete":
        # A real end has layer_num == total_layer_num (tests/fixtures/printers/bambu-*finished.json). The X1C (01.12)
        # also ends a print it never began as FINISH at layer 0: one stuck while it prepared the AMS and then stopped,
        # with the AMS fault in print_error. Only a print that got its layers counts as done; a report that names no
        # layer says nothing about them, so it ends as before.
        printed = None if layer in (None, "") else int(_num(layer, 0) or 0)
        planned = int(_num(total, 0) or 0)
        if printed == 0 and (error_code or planned > 0):
            state.status = "error" if error_code else "cancelled"
        elif error_code and printed is not None and printed < planned:
            state.status = "error"

    state.filename = str(store.get("subtask_name") or store.get("gcode_file") or "")
    percent = _num(store.get("mc_percent"))
    if state.status in ACTIVE:
        state.progress = (percent or 0.0) / 100.0
        minutes = _num(store.get("mc_remaining_time"))
        state.remaining_s = minutes * 60 if minutes is not None else None
        start = _num(store.get("gcode_start_time"), 0) or 0
        state.elapsed_s = max(0.0, now - start) if start > 1_000_000_000 else None
    elif state.status == "complete":
        state.progress, state.remaining_s = 1.0, 0.0
    else:
        state.progress, state.remaining_s, state.elapsed_s = None, None, None
    state.layer =int(layer) if layer not in (None, "") else None
    state.total_layers = int(total) if total else None

    device = store.get("device") or {}
    extruders = sorted((e for e in (device.get("extruder") or {}).get("info") or [] if isinstance(e, dict)),
                       key=lambda e: int(_num(e.get("id"), 0) or 0))
    heaters = []
    swaptek = model.startswith(SWAPTEK_MODELS)
    if swaptek:
        state.active_tool = _mounted_head(device)
    if len(extruders) > 1:
        # Two nozzles (H2D, H2C): the top-level nozzle fields only show the active one
        for e in extruders:
            actual, target = _packed(e.get("temp"))
            ident = NOZZLES.get(int(_num(e.get("id"), 0) or 0))
            if ident:
                heaters.append(Heater(ident[0], tr_marked(ident[1]), "nozzle", actual, target))
        active = (int(_num((device.get("extruder") or {}).get("state"), 0) or 0) >> 4) & 0xF
        state.active_tool = tr_marked(NOZZLES[active][1]) if active in NOZZLES else ""
    elif swaptek and extruders and _num(extruders[0].get("temp")) is not None:
        actual, target = _packed(extruders[0].get("temp"))   # the mounted head, see SWAPTEK_MODELS
        heaters.append(Heater("nozzle", tr("Nozzle"), "nozzle", actual, target))
    elif "nozzle_temper" in store:
        heaters.append(Heater("nozzle", tr("Nozzle"), "nozzle", _num(store.get("nozzle_temper")),
                              _num(store.get("nozzle_target_temper"))))
    if "bed_temper" in store:
        heaters.append(Heater("bed", tr("Bed"), "bed", _num(store.get("bed_temper")),
                              _num(store.get("bed_target_temper"))))
    # Newer firmware (X1 01.12+, H2, H3C, P3C) reports the chamber only in device.ctc, packed with its target
    chamber, chamber_target = _num(store.get("chamber_temper")), None
    if chamber is None:
        chamber, chamber_target = _packed(((device.get("ctc") or {}).get("info") or {}).get("temp"))
    if chamber is not None and model.startswith(CHAMBER_MODELS):
        heaters.append(Heater("chamber", tr("Chamber"), "chamber", chamber, chamber_target or None, settable=False))
    limits = next(((n, b) for prefix, n, b in HEATER_LIMITS if model.startswith(prefix)), None)
    if limits:
        for heater in heaters:
            heater.max_temp = {"nozzle": limits[0], "bed": limits[1]}.get(heater.kind)
    state.heaters = heaters

    fans = []
    only_part_fan = model.startswith(NO_AUX_FAN_MODELS)
    for key, fan_id, label in (("cooling_fan_speed", "part", tr("Part fan")),
                               ("big_fan1_speed", "aux", tr("Aux fan")),
                               ("big_fan2_speed", "chamber", tr("Chamber fan"))):
        if key in store and not (only_part_fan and fan_id != "part"):
            raw = _num(store.get(key), 0.0) or 0.0
            fans.append(Fan(fan_id, label, round(raw / 15.0, 2)))
    state.fans = fans

    filaments = []
    feeds = _loaded_trays(store, extruders, heaters)
    for unit in (store.get("ams") or {}).get("ams") or []:
        unit_id = int(_num(unit.get("id"), 0) or 0)
        for tray in unit.get("tray") or []:
            tray_id = int(_num(tray.get("id"), 0) or 0)
            material = str(tray.get("tray_type") or "")
            remain = _num(tray.get("remain"))
            head = feeds.get((unit_id, tray_id))
            if swaptek and head == "":
                head = state.active_tool
            low, high = nozzle_range(tray) if material else (None, None)
            filaments.append(Filament(
                slot=f"{unit_id + 1}-{tray_id + 1}", label=_tray_label(unit_id, tray_id), material=material,
                color=_color(tray.get("tray_color")), vendor=str(tray.get("tray_sub_brands") or ""),
                present=bool(material), remaining=int(remain) if remain is not None and remain >= 0 else None,
                loaded=head is not None, head=head or "", rfid=_tray_rfid(tray) if material else None,
                nozzle_min=low, nozzle_max=high, **_tray_colors(tray)))
    external = store.get("vt_tray") or {}
    if external.get("tray_type"):
        filaments.append(_external_spool(external, "ext", tr("External spool"), feeds.get("ext")))
    elif swaptek:
        filaments += _head_spools(store.get("vir_slot") or [], feeds, state.active_tool)
    elif len(extruders) > 1:
        filaments += _nozzle_spools(store.get("vir_slot") or [], feeds)
    state.filaments = filaments
    state.ams = ams_climate((store.get("ams") or {}).get("ams") or [])

    hms = [item for item in store.get("hms") or [] if isinstance(item, dict)]
    alerts = [a for a in (hms_alert(item, texts) for item in hms) if a]
    steps = [HMS_STATUS[c] for c in map(hms_code, hms) if c in HMS_STATUS]
    code = f"{error_code >> 16:04X}_{error_code & 0xFFFF:04X}"
    known = texts("error", f"{error_code:08X}") if error_code and texts else ""
    if error_code:
        alerts.insert(0, Alert(key=f"err-{code}", level="critical", text=known or tr("Print error {code}", code=code),
                               code=code))
    state.alerts = alerts
    state.error = (known or tr("Error code {code}", code=code)) if error_code else ""
    stage = STAGES.get(int(_num(store.get("stg_cur"), -1) or 0)) if state.status in ACTIVE else None
    state.message = tr_marked(steps[0]) if steps else tr_marked(stage) if stage else ""
    xcam = store.get("xcam") if isinstance(store.get("xcam"), dict) else {}
    state.detection = {tr_marked(label): bool(xcam[key]) for key, label in XCAM_FLAGS if key in xcam}
    state.motion = True
    level = _num(store.get("spd_lvl"))
    state.speed_level = int(level) if level else None
    magnitude = _num(store.get("spd_mag"))
    state.speed_factor = magnitude / 100 if magnitude else None
    if state.speed_level is None:
        state.speed_level = speed_level_for(state.speed_factor)
    lights = {str(item.get("node")): str(item.get("mode")) for item in store.get("lights_report") or []
              if isinstance(item, dict)}
    state.light = lights["chamber_light"] in ("on", "flashing") if "chamber_light" in lights else None
    state.camera_views, state.camera_view = bambu_liveview.views(store)
    state.model = model
    volume, _open = model_info(model)
    state.build_volume = list(volume) if volume else None
    state.bed = [0.0, 0.0, float(volume[0]), float(volume[1])] if volume else None   # origin front left
    state.nozzle_diameter = _num(store.get("nozzle_diameter"))
    state.can_list_files = False
    # The printer's usage time in hours, as its screen shows it under Device and serial number. Newer firmware sends it
    # in print.printer.print_time (X1C 01.12.01.00: 1525 on screen and in the report; A1 mini 01.09.00.00), older
    # firmware does not (A1 mini 01.08.01.00): then the hours entered in the settings are shown instead.
    printer = store.get("printer") if isinstance(store.get("printer"), dict) else {}
    hours = _num(printer.get("print_time"))
    state.totals = {"print_h": round(hours, 1)} if hours is not None and math.isfinite(hours) and hours >= 0 else None


class BambuPrinter(PrinterDriver):
    kind = "bambu"
    start_needs_mapping = True
    detects_spools = True

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        self.model = (cfg.get("model") or "p1").lower()
        self.serial = cfg.get("serial", "")
        volume, _open = model_info(self.model)
        self.state.model, self.state.build_volume = self.model, list(volume) if volume else None
        self.state.can_control = bool(cfg.get("control"))
        self.state.control_note = "" if self.state.can_control else tr_marked(CLOUD_NOTE)
        self._store: dict = {}
        self._client = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._connected = False
        self._refused = ""          # why the last login failed; the disconnect right after it must not hide it
        self._heard = False         # a report arrived since the last login
        self._last_message = 0.0
        self._last_pushall = 0.0
        self._seq = itertools.count(1)
        # Object skipping: the objects of the running print, which print they belong to, and why there are none
        self._objects: list[PrintObject] = []
        self._objects_for: tuple | None = None
        self._objects_note = ""
        self._objects_task: asyncio.Task | None = None
        # Filament use: the trays of the print running (or of the one that last ended), and its plate's grams
        self._trays: dict[int, str] = {}                    # trays seen while the current print runs
        self._pending_trays: dict[int, str] = {}            # last trays outside a print (the echo may come early)
        self._last: tuple[tuple, dict[int, str]] | None = None  # (key, trays) of the print that ended last
        self._started_key: tuple | None = None              # the print whose trays _trays holds
        self._usage_plate: dict[int, float] = {}            # grams per filament of the print's plate
        self._usage_use: ObjectUse | None = None            # and each object's filament per layer (skipped objects)
        self._plate_for: tuple | None = None                # the print whose plate _usage_plate holds
        self._plate_hints: tuple | None = None              # what load_plate needs to read that plate again
        self._acks: dict[str, tuple[str, asyncio.Future]] = {}   # sequence id → (command, the printer's reply)
        self._ack_checks: dict[str, Callable[[dict], bool]] = {}  # sequence id → what its reply must repeat
        # Automatic flow dynamics calibration (ADR 0004): the run AMPI started (phase sent → running → fetching),
        # since when a run started elsewhere (screen, Bambu Studio) is seen, the last result, and the run and the
        # printer's own rows it came from (what extrusion_cali_set sends back)
        self._cali_run: dict | None = None
        self._cali_seen: float | None = None
        self._last_job_cali: bool | None = None         # whether the job the printer ran last was a calibration
        self._keep_job: tuple[str, str] = ("", "")       # gcode_file and subtask_name when the keep began
        self._cali_result: dict | None = None
        self._cali_done: dict | None = None
        self._cali_rows: list[dict] = []
        self._cali_keeping = False                      # extrusion_cali_set sent, the printer's answer pending
        self._cali_trays: dict | None = None            # the last calibration's tray mapping (ADR 0004)
        # Elapsed time: when AMPI saw the running print start, and whether it saw the printer outside a print first
        self._started_at: float | None = None
        self._seen_idle = False
        self._ffmpeg: str | None = None
        self.camera_error = ""                              # why the RTSPS camera gave no image last (no secrets)
        if cfg.get("camera_url"):
            self._camera_mode = "url"
        elif self.model.startswith(JPEG_CAMERA_MODELS):
            self._camera_mode = "jpeg"
        else:
            self._ffmpeg = find_ffmpeg()
            self._camera_mode = "rtsp" if self._ffmpeg else ""

    # --- Connection ---------------------------------------------------
    async def run(self) -> None:
        import paho.mqtt.client as mqtt

        if not (self.cfg.get("host") and self.serial and self.cfg.get("access_code")):
            missing = [label for key, label in (("host", tr("IP address")), ("serial", tr("Serial number")),
                                                ("access_code", tr("Access code"))) if not self.cfg.get(key)]
            fields = reduce(lambda a, b: tr("{first} and {second}", first=a, second=b), missing)
            self.set_offline(tr("{fields} missing – enter under Settings → Printers", fields=fields))
            await asyncio.sleep(3600)
            return
        self._loop = asyncio.get_running_loop()
        client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                             client_id=f"ampi-{uuid.uuid4().hex[:8]}", protocol=mqtt.MQTTv311)
        client.username_pw_set("bblp", self.cfg["access_code"])
        client.tls_set_context(_tls_context())
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        client.reconnect_delay_set(2, 30)
        self._client = client
        self.versions: dict[str, str] = {}
        client.connect_async(self.cfg["host"], 8883, keepalive=30)
        client.loop_start()
        try:
            while True:  # watchdog: detect stale data
                await asyncio.sleep(15)
                self._cali_tick()
                if not self._connected:
                    continue
                silent = time.time() - self._last_message
                if silent > 180:
                    self.set_offline(tr("No data from the printer"))
                elif silent > 90 and time.time() - self._last_pushall > 90:
                    self._request_pushall()
        finally:
            await self.close()

    async def close(self) -> None:
        if self._objects_task is not None:
            self._objects_task.cancel()
        client, self._client = self._client, None
        if client is not None:
            try:
                client.disconnect()
                client.loop_stop()
            except Exception:
                pass

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if getattr(reason_code, "is_failure", False):
            # 134/135: bad user name or password / not authorized – for Bambu that is the access code
            self._refused = (tr("The printer rejected the access code.")
                             if getattr(reason_code, "value", None) in (134, 135) else
                             tr("Login rejected ({reason})", reason=reason_code))
            self._call(self.set_offline, self._refused)
            return
        self._connected, self._refused, self._heard = True, "", False
        self._last_job_cali = None      # what ran while AMPI was away is unknown: an end without a file goes by name
        client.subscribe(f"device/{self.serial}/report")
        self._request_pushall()
        # Firmware versions for the compatibility report (read-only, as the slicer asks for them)
        client.publish(f"device/{self.serial}/request",
                       json.dumps({"info": {"sequence_id": str(next(self._seq)), "command": "get_version"}}))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        # Seen on an A1 mini: a wrong access code gives "Not authorized" and then this disconnect; a wrong serial
        # number signs in and is dropped at once, before any report (the topic belongs to another printer).
        signed_in_only = self._connected and not self._heard
        self._connected = False
        self._call(self.set_offline, self._refused or (
            tr("The printer closed the connection right after signing in. Is the serial number right?")
            if signed_in_only else tr("Connection closed")))

    def _on_message(self, client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8", "replace"))
        except ValueError:
            return
        self._last_message = time.time()
        self._heard = True
        self._call(self._apply, payload)

    def _call(self, fn, *args) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(fn, *args)

    def refresh(self) -> None:
        self._apply({})

    def _apply(self, payload: dict) -> None:
        for module in (payload.get("info") or {}).get("module") or []:
            if isinstance(module, dict) and module.get("name"):
                self.versions[str(module["name"])] = str(module.get("sw_ver") or "")
        reply = payload.get("print")
        if isinstance(reply, dict) and reply.get("sequence_id") is not None:
            # push_status counts its own sequence ids, so the reply must also name the command that was sent
            seq = str(reply["sequence_id"])
            command, waiting = self._acks.get(seq, ("", None))
            check = self._ack_checks.get(seq)
            if waiting is not None and not waiting.done() and reply.get("command") == command \
                    and (check is None or check(reply)):
                waiting.set_result(reply)
        if isinstance(reply, dict) and reply.get("command") in bambu_cali.CALI_REPLIES:
            # An answer to a calibration command is no report: its filaments and nozzle_diameter never go into it
            if reply.get("command") == "extrusion_cali_get_result":
                self._cali_answer(reply)        # matched by the command alone: its sequence_id need not match
            payload = {key: value for key, value in payload.items() if key != "print"}
        system = payload.get("system")
        if isinstance(system, dict) and system.get("command") == "ledctrl":
            note_light(self._store, system)
        merge_report(self._store, payload)
        self.state.control_note = "" if self.state.can_control else tr_marked(CLOUD_NOTE)
        if "gcode_state" not in self._store and "nozzle_temper" not in self._store:
            return  # no complete picture yet
        prefix, lang = bambu_hms.model_prefix(self.serial, self.model), bambu_hms.language(get_language())
        texts = partial(bambu_hms.TEXTS.text, prefix, lang)
        map_report(self.state, self._store, self.model, texts=texts)
        self._map_calibration()                 # before anything that follows prints: a calibration is none
        self._track_start()
        # After map_report: the trays belong to the print state of this very report, and the hub, which asks for
        # them as soon as it hears that a print ended (publish below), finds them frozen already
        # A calibration's trays and mapping are no print's: only the end of a print before it is noted, and the
        # firmware repeating that mapping after it is no candidate for the next print either
        report = payload.get("print") if isinstance(payload.get("print"), dict) else {}
        if self._calibrating():
            trays = print_trays(report)
            if trays is not None:
                self._cali_trays = trays
            self._note_trays({})
        else:
            self._note_trays(report, ignore=self._cali_trays)
        if self.state.alerts and self._loop is not None and bambu_hms.TEXTS.wanted(prefix, lang):
            self._loop.create_task(self._load_texts(prefix, lang))
        # Sending and entering a tray's filament need LAN control, and one nozzle: two nozzles and tool changers also
        # map trays to a nozzle and address their external spools differently
        one_nozzle = len(self.state.heaters_of("nozzle")) == 1 and not self.model.startswith(NO_SEND_MODELS)
        self.state.can_upload = self.state.can_control and one_nozzle
        self.state.can_flow_cali = self.state.can_upload and bambu_cali.flow_at_start(
            self.model, self._store, self.state.nozzle_diameter)
        self.state.can_set_slots = self.state.can_control and one_nozzle and bool(self.state.filaments)
        self.state.can_manage_storage = self.state.can_control       # FTPS with the LAN access code
        self.state.can_list_files = self.state.can_manage_storage
        self._map_objects()
        self._map_camera()
        self.publish()

    def _map_camera(self) -> None:
        """Whether a camera image can be shown, and if not, what the user can do about it."""
        note = ""
        if self._camera_mode == "rtsp" and liveview(self._store) is False:
            note = tr_marked(LIVEVIEW_NOTE)
        elif not self._camera_mode:                         # an RTSPS model without ffmpeg
            note = tr_marked(FFMPEG_NOTE)
        self.state.camera = bool(self._camera_mode) and not note
        self.state.camera_note = note

    def camera_info(self) -> dict:
        """For the report: how AMPI reaches this printer's camera and why it last failed."""
        return {"mode": self._camera_mode or "none", "liveview": liveview(self._store), "error": self.camera_error}

    def _note_trays(self, report, ignore: dict | None = None) -> None:
        """Keeps which trays feed which filament of the running print, and freezes them for the print that ends here.

        The firmware never clears mapping/ams_mapping/ams_mapping2 after a print, and the ams_mapping echo arrives
        just before gcode_state turns PREPARE. So trays seen outside a print are only a candidate for the next one;
        the hub cross-checks them against the slots it saw loaded. A new print starts with them – or none – and the
        trays seen while it runs replace them; when it ends, its key and trays are kept for print_usage."""
        key = self._print_key()
        if key is not None and self._started_key is None:
            self._started_key, self._trays = key, dict(self._pending_trays)
        elif key is None and self._started_key is not None:
            self._last, self._started_key = (self._started_key, dict(self._trays)), None
            self._trays, self._pending_trays = {}, {}
        trays = print_trays(report)
        if trays is None:
            return
        if key is not None:
            self._trays = trays                 # the print runs (or is about to): this is its mapping
        elif (self._last is None or trays != self._last[1]) and trays != ignore:
            self._pending_trays = trays         # the same trays as the print that just ended: the firmware repeating
                                                # its old mapping, no echo of a new print

    async def _load_texts(self, prefix: str, lang: str) -> None:
        """Bambu's texts for the HMS codes and print errors of this model, then the alerts again with them."""
        if await bambu_hms.TEXTS.download(prefix, lang):
            self.refresh()

    def _track_start(self) -> None:
        """Elapsed time when the printer sends no gcode_start_time: none of the X1C, A1 mini and P1S reports seen so
        far has one, so AMPI counts from the moment it saw the print start. A print that was already running when
        AMPI connected gets no elapsed time rather than a wrong one. A finished print keeps its last value, which the
        "Print finished" message reports as its duration."""
        state = self.state
        if state.status not in ACTIVE:
            self._started_at, self._seen_idle = None, True
            return
        if state.elapsed_s is not None:              # the printer said when the print started
            return
        now = time.time()
        if self._started_at is None and self._seen_idle:
            self._started_at = now
        if self._started_at is not None:
            state.elapsed_s = max(0.0, now - self._started_at)

    # --- Object skipping ----------------------------------------------
    def _print_key(self) -> tuple | None:
        """Which print runs: its objects are read once per print and dropped when it ends."""
        if self.state.status not in ACTIVE:
            return None
        s = self._store
        return tuple(str(s.get(k) or "") for k in ("task_id", "subtask_name", "gcode_file", "gcode_start_time"))

    def _map_objects(self) -> None:
        state, key = self.state, self._print_key()
        if key != self._objects_for:
            if self._objects_task is not None:
                self._objects_task.cancel()
                self._objects_task = None
            self._objects_for, self._objects = key, []
            self._objects_note = OBJECTS_READING if key else ""
            self._look_for_objects(key)
        elif (key is not None and not self._objects and self._objects_note == OBJECTS_MISSING
              and self._objects_task is not None and self._objects_task.done() and self._plate_hints is not None
              and self._current_hints()[3] != self._plate_hints[3]):
            # At the start the printer may report the layer count of the print before for a while, and the file was
            # passed over as another one of that name: once it reports a different count, look again
            self._objects_note = OBJECTS_READING
            self._look_for_objects(key)
        if key is None:
            state.objects, state.skip_supported, state.skip_note = [], False, ""
            return
        skipped = {str(i) for i in self._store.get("s_obj") or [] if isinstance(i, (int, str))}
        state.objects = [replace(o, skipped=o.skipped or o.id in skipped) for o in self._objects]
        if not state.can_control:
            state.skip_supported, state.skip_note = False, tr_marked(CLOUD_NOTE)
        else:
            state.skip_supported = bool(self._objects)
            state.skip_note = "" if self._objects else tr_marked(self._objects_note or OBJECTS_MISSING)

    def _look_for_objects(self, key: tuple | None) -> None:
        if key and self.cfg.get("host") and self.cfg.get("access_code") and self._loop is not None:
            self._objects_task = self._loop.create_task(self._load_objects(key))

    def _current_hints(self) -> tuple:
        """What load_plate needs to find the running plate, from the report as it is now."""
        s = self._store
        return (str(s.get("gcode_file") or ""), str(s.get("subtask_name") or ""), s.get("plate_idx"),
                int(_num(s.get("total_layer_num"), 0) or 0) or None)

    async def _load_objects(self, key: tuple) -> None:
        """Reads the running plate's objects from the print's file on the printer (FTPS, in a thread)."""
        # The grams of the plate belong to this print. They stay after its end (print_usage asks then), but only
        # for one print: a print whose plate could not be read must not show the previous one's grams.
        self._usage_plate, self._usage_use, self._plate_for = {}, None, key
        note = OBJECTS_MISSING
        for attempt in range(OBJECT_TRIES):
            if attempt:
                await asyncio.sleep(OBJECT_RETRY_S)
            # Read anew for every try: the layer count may still be the previous print's (see _map_objects)
            hints = self._plate_hints = self._current_hints()
            log.info("%s: looking for the print file (gcode_file=%r, subtask_name=%r, plate_idx=%r, layers=%r)",
                     self.state.name, *hints)
            try:
                plate = await asyncio.to_thread(bambu_files.load_plate, self.cfg["host"], self.cfg["access_code"],
                                                *hints)
            except asyncio.CancelledError:
                raise
            except Exception as exc:          # network, TLS, a file the printer cut off …
                log.info("%s: reading the print file failed: %s", self.state.name, exc)
                plate, note = None, OBJECTS_UNREADABLE
            if key != self._objects_for:
                return
            if plate is not None:
                if key == self._plate_for:
                    self._usage_plate, self._usage_use = dict(plate.filaments), plate.use
                self._objects = plate.objects if plate.labelled else []
                self._objects_note = "" if plate.labelled and plate.objects else OBJECTS_UNLABELLED
                log.info("%s: %d objects in this print, filament use %s g", self.state.name, len(self._objects),
                         sorted(self._usage_plate.items()))
                self.refresh()
                return
        log.info("%s: no objects for this print (%s)", self.state.name,
                 "file not found" if note == OBJECTS_MISSING else "file not readable")
        self._objects_note = note
        self.refresh()

    async def print_usage(self, filename: str) -> list[dict] | None:
        """Grams of each filament of the print that just ended (or still runs) and the tray that fed it.

        The G-code check cannot read a Bambu print, so the grams come from the plate in the print's file and the
        trays from the report (see print_trays); None when this was not the last print, or when its grams are
        unknown."""
        found = self._print_named(filename)
        if found is None:
            return None
        key, trays = found
        grams = dict(self._usage_plate) if key == self._plate_for else {}
        if not grams and self._plate_hints and self.cfg.get("host") and self.cfg.get("access_code"):
            grams = await self._read_usage()
        if not grams:
            return None
        return [{"index": index, "used_g": used, "slot": trays.get(index)}
                for index, used in sorted(grams.items()) if used > 0]

    async def skipped_share(self, filename: str, skipped: dict[str, int | None],
                            end_layer: int | None = None) -> dict[int, float] | None:
        """The share of each filament that the objects left out did not use, from the plate read for print_usage:
        the same G-code pass that drew their outlines counted their filament per layer (M73 L = layer_num)."""
        found = self._print_named(filename)
        if found is None or found[0] != self._plate_for or self._usage_use is None:
            return None
        return self._usage_use.left_out(skipped, end_layer)

    async def printed_share(self, filename: str, end_layer: int) -> dict[int, float] | None:
        """The share of each filament that a cancelled print used up to its last layer, from the same plate pass."""
        found = self._print_named(filename)
        if found is None or found[0] != self._plate_for or self._usage_use is None:
            return None
        return self._usage_use.printed_share(end_layer)

    def _print_named(self, filename: str) -> tuple[tuple, dict[int, str]] | None:
        """The running print or the one that ended last, if the job's file names it: (its key, its trays)."""
        name = str(filename or "").strip()
        key = self._print_key()
        if key is not None and self._matches_key(key, name):
            return key, dict(self._trays)
        if self._last is not None and self._matches_key(self._last[0], name):
            return self._last
        return None

    @staticmethod
    def _matches_key(key: tuple, name: str) -> bool:
        """The job names the print by its subtask name or its file (possibly as "cache/a.gcode.3mf")."""
        base = name.replace("\\", "/").rsplit("/", 1)[-1]
        for value in (key[1], key[2].replace("\\", "/").rsplit("/", 1)[-1]):
            if value and base in (value, f"{value}.gcode.3mf", f"{value}.3mf"):
                return True
        return False

    async def _read_usage(self) -> dict[int, float]:
        """Reads the plate of the print that ended once more, as _load_objects does; {} if it cannot be read."""
        for attempt in range(USAGE_TRIES):
            if attempt:
                await asyncio.sleep(OBJECT_RETRY_S)
            try:
                plate = await asyncio.to_thread(bambu_files.load_plate, self.cfg["host"], self.cfg["access_code"],
                                                *self._plate_hints)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.info("%s: reading the plate after the print failed: %s", self.state.name, exc)
                continue
            if plate is not None:
                self._usage_use = plate.use
                return dict(plate.filaments)
        return {}

    async def skip_objects(self, ids: list[str]) -> None:
        """Leaves objects out: the ids are the identify_id values of the file, checked by the hub."""
        obj_list = [int(i) for i in ids]
        if not obj_list:              # what the printer does with an empty list is unknown, so never send one
            raise PrinterError(tr("Choose the objects to skip."))
        seq = str(next(self._seq))
        waiting = asyncio.get_running_loop().create_future()
        self._acks[seq] = ("skip_objects", waiting)
        try:
            self._command("skip_objects", seq=seq, obj_list=obj_list)
            try:
                reply = await asyncio.wait_for(waiting, SKIP_ACK_S)
            except asyncio.TimeoutError:
                reported = {str(i) for i in self._store.get("s_obj") or []}
                if all(str(i) in reported for i in obj_list):
                    return
                raise PrinterError(tr("The printer has not confirmed the skip yet. Skipped objects turn grey "
                                      "as soon as it reports them.")) from None
        finally:
            self._acks.pop(seq, None)
        log.info("%s: skip_objects %s answered: %s", self.state.name, obj_list,
                 {k: reply.get(k) for k in ("result", "reason", "err_code") if k in reply})
        result = str(reply.get("result") or "").lower()
        if result and result != "success":
            reason = str(reply.get("reason") or reply.get("result") or "")
            raise PrinterError(tr("The printer refused to skip the objects ({reason}).", reason=reason))

    # --- Filament of a tray (ams_filament_setting) ---------------------------
    def slot_options(self) -> dict:
        return {"materials": list(SLOT_TYPES), "any_color": True,
                "colors": [{"name": tr_marked(name), "hex": code} for name, code in SLOT_COLORS]}

    def slot_suggestion(self, material: str, color: str) -> tuple[str, str]:
        profile = find_profile([{"name": name} for name in SLOT_TYPES], material)   # "PLA Matte" → PLA
        color = str(color or "").upper()
        return (profile["name"] if profile else ""), (color if HEX_COLOR.fullmatch(color) else "")

    def check_slot(self, slot: str, material: str, color: str) -> tuple[str, str, str, str]:
        filament = next((f for f in self.state.filaments if f.slot == str(slot)), None)
        if filament is None or (filament.slot != "ext" and tray_number(filament.slot) is None):
            raise PrinterError(tr("{name} has no slot “{slot}”.", name=self.state.name, slot=slot))
        if material not in SLOT_TYPES:
            raise PrinterError(tr("The printer only knows these materials: {materials}",
                                  materials=", ".join(SLOT_TYPES)))
        color = str(color or "").upper()
        if not HEX_COLOR.fullmatch(color):
            raise PrinterError(tr("Choose a colour as #RRGGBB."))
        return filament.label, material, color, farbname(color) or color

    async def set_slot(self, slot: str, material: str, color: str) -> None:
        """Enters material and colour of a tray as Bambu Studio does: ams_filament_setting with the generic profile
        of the material, then extrusion_cali_sel with cali_idx -1, so the tray takes that profile's flow (K) value
        instead of keeping the previous filament's."""
        label, material, color, _name = self.check_slot(slot, material, color)
        if self.state.status in ACTIVE or self.state.status == "busy":
            raise PrinterError(tr("The printer is busy."))
        tray_type, profile = SLOT_TYPES[material]
        temps = find_profile(DEFAULT_MATERIALS, material) or {}
        if slot == "ext":       # the external spool is AMS 255, tray 254 here, and tray 255 in extrusion_cali_sel
            ams_id, tray_id, slot_id, cali_tray = 255, 254, 0, 255
        else:                   # "1-2" = AMS 1, tray 2; an AMS HT ("129-1") is its own id with one tray
            ams_id, slot_id = (int(n) - 1 for n in slot.split("-"))
            tray_id, cali_tray = slot_id, tray_number(slot)
        reply = await self._ask("ams_filament_setting", SLOT_ACK_S, ams_id=ams_id, slot_id=slot_id, tray_id=tray_id,
                                tray_info_idx=profile, tray_color=color[1:] + "FF", tray_type=tray_type,
                                nozzle_temp_min=int(temps.get("nozzle_min", 190)),
                                nozzle_temp_max=int(temps.get("nozzle_max", 240)))
        if reply is None:
            shown = next((f for f in self.state.filaments if f.slot == slot), None)
            if shown is None or shown.material != tray_type or shown.color != color:
                raise PrinterError(tr("The printer has not confirmed the filament for {slot} yet. It shows the "
                                      "change as soon as it reports it.", slot=label))
        else:
            log.info("%s: ams_filament_setting %s answered: %s", self.state.name, slot,
                     {k: reply.get(k) for k in ("result", "reason", "err_code") if k in reply})
            result = str(reply.get("result") or "").lower()
            if result and result != "success":
                reason = str(reply.get("reason") or reply.get("err_code") or reply.get("result") or "")
                raise PrinterError(tr("The printer refused the filament for {slot} ({reason}).", slot=label,
                                      reason=reason))
        self._command("extrusion_cali_sel", ams_id=ams_id, slot_id=slot_id, tray_id=cali_tray, filament_id=profile,
                      cali_idx=-1, nozzle_diameter=f"{self.state.nozzle_diameter or 0.4:.1f}")

    async def _ask(self, command: str, seconds: float, check: Callable[[dict], bool] | None = None,
                   **fields) -> dict | None:
        """Sends a command and waits for the printer's answer to it; None when none came in time. check: what a reply
        under its sequence id must hold to be the answer (another client's reply may carry the same id)."""
        seq = str(next(self._seq))
        waiting = asyncio.get_running_loop().create_future()
        self._acks[seq] = (command, waiting)
        if check is not None:
            self._ack_checks[seq] = check
        try:
            self._command(command, seq=seq, **fields)
            return await asyncio.wait_for(waiting, seconds)
        except asyncio.TimeoutError:
            return None
        finally:
            self._acks.pop(seq, None)
            self._ack_checks.pop(seq, None)

    # --- Sending and printing a file ----------------------------------------
    def slot_proposal(self, tools: list[dict]) -> dict[str, str]:
        """The tray for each filament as Bambu Studio proposes it (gcode_check.propose_slots, which the check's spool
        hint uses too)."""
        return propose_slots([asdict(f) for f in self.state.filaments], tools)

    def filament_mapping(self, tools: list[dict], chosen: dict | None) -> tuple[dict, list[str]]:
        """use_ams and ams_mapping for print.project_file: position = filament number − 1 of the file, value = the
        tray (tray_number), -1 = not used. chosen: {filament index: slot id such as "1-2" or "ext"}; filaments left
        out follow slot_proposal. The external spool only for a print with one filament: its number in ams_mapping
        differs between models (254 or 255), so AMPI then prints without the AMS, as ha-bambulab does."""
        if not tools:
            raise PrinterError(tr("The file uses no filament."))
        chosen = {str(k): str(v) for k, v in (chosen or {}).items()}
        used = {str(int(t["index"])) for t in tools}
        extra = sorted(set(chosen) - used, key=lambda k: int(k) if k.isdigit() else 99)
        if extra:
            raise PrinterError(tr("The file does not use filament {n}.", n=int(extra[0]) + 1 if extra[0].isdigit()
                                  else extra[0]))
        proposal = self.slot_proposal(tools)
        slots = {f.slot: f for f in self.state.filaments}
        picks: dict[int, Filament] = {}
        for tool in tools:
            index = int(tool["index"])
            slot = chosen.get(str(index)) or proposal.get(str(index))
            if not slot:
                raise PrinterError(tr("Choose a slot for filament {n}: no loaded slot holds {type}.", n=index + 1,
                                      type=tool.get("type") or "?"))
            filament = slots.get(slot)
            if filament is None or (slot != "ext" and tray_number(slot) is None):
                raise PrinterError(tr("{name} has no slot “{slot}”.", name=self.state.name, slot=slot))
            if not filament.present:
                raise PrinterError(tr("{slot} of {name} holds no filament.", slot=filament.label, name=self.state.name))
            picks[index] = filament
        words = [tr("filament {n} → {slot}", n=i + 1, slot=f.label) for i, f in sorted(picks.items())]
        if any(f.slot == "ext" for f in picks.values()):
            if len(picks) > 1:
                raise PrinterError(tr("AMPI prints from the external spool only when the file uses one filament. "
                                      "Load the filaments into the AMS, or start this print on the printer."))
            return {"use_ams": False, "ams_mapping": [0]}, words
        mapping = [-1] * (max(picks) + 1)
        for index, filament in picks.items():
            mapping[index] = tray_number(filament.slot)
        return {"use_ams": True, "ams_mapping": mapping}, words

    def _check_send(self) -> None:
        if not self.state.can_upload:
            raise NotSupported(tr("{name}: AMPI cannot send files to this printer yet.", name=self.state.name))
        if self.state.status in ACTIVE or self.state.status == "busy":
            raise PrinterError(tr("The printer is busy; nothing was sent."))

    async def upload(self, filename: str, data: bytes) -> None:
        """Stores a sliced 3MF in the root of the printer's storage (FTPS), where Bambu Studio puts what it sends."""
        if not filename.lower().endswith(".3mf"):
            raise PrinterError(tr("Bambu printers print sliced 3MF files: in Bambu Studio or OrcaSlicer, export the "
                                  "plate as a sliced file (.gcode.3mf)."))
        self._check_send()
        started = time.monotonic()
        log.info("%s: sending %s (%d bytes)", self.state.name, filename, len(data))
        try:
            await asyncio.to_thread(bambu_files.upload_file, self.cfg["host"], self.cfg["access_code"], filename, data)
        except (OSError, EOFError, ftplib.Error, ssl.SSLError) as exc:
            log.warning("%s: sending %s failed after %.1f s: %r", self.state.name, filename,
                        time.monotonic() - started, exc)
            raise PrinterError(tr("The file could not be sent to the printer: {error}", error=exc)) from exc
        log.info("%s: %s sent in %.1f s", self.state.name, filename, time.monotonic() - started)

    async def start_print(self, filename: str, mappings: dict | None = None, leveling: bool = False,
                          plate: int | None = None, flow_cali: bool = False) -> None:
        """Prints a 3MF on the card (print.project_file): one upload stored, or one of list_files ("cache/…" in the
        cache). Only with the trays chosen in the G-code check: without the plate and the trays AMPI would start a
        file blind. flow_cali: the flow dynamics calibration of the start G-code (bambu_cali.flow_at_start)."""
        if mappings is None:
            raise NotSupported(tr("Start prints on Bambu printers from the G-code check: there you choose the AMS "
                                  "slots, and AMPI knows the plate."))
        self._check_send()
        base = filename.rpartition("/")[2]       # "cache/a.gcode.3mf": a file in the cache, printed from there
        stem = base[:-len(".gcode.3mf")] if base.lower().endswith(".gcode.3mf") else base.rsplit(".", 1)[0]
        url = f"file:///sdcard/{filename}" if self.model.startswith(SDCARD_URL_MODELS) else f"ftp:///{filename}"
        seq = str(next(self._seq))
        waiting = asyncio.get_running_loop().create_future()
        self._acks[seq] = ("project_file", waiting)
        self._pending_trays = start_trays(mappings)     # in case the printer's ams_mapping echo is missed
        log.info("%s: starting %s (url %s, plate %s, use_ams %s, ams_mapping %s, leveling %s, flow_cali %s)",
                 self.state.name, filename, url, int(plate or 1), bool(mappings.get("use_ams")),
                 mappings.get("ams_mapping"), bool(leveling), bool(flow_cali))
        try:
            # The booleans and their 0/1 forms: newer models (P2S) read only the numbers and calibrate without them
            self._command("project_file", seq=seq, param=f"Metadata/plate_{int(plate or 1)}.gcode", url=url,
                          subtask_name=stem, project_id="0", profile_id="0", task_id="0", subtask_id="0",
                          bed_type="auto", timelapse=False, bed_leveling=bool(leveling),
                          auto_bed_leveling=1 if leveling else 0, flow_cali=bool(flow_cali),
                          extrude_cali_flag=1 if flow_cali else 0,
                          vibration_cali=False, layer_inspect=False, use_ams=bool(mappings.get("use_ams")),
                          ams_mapping=list(mappings.get("ams_mapping") or [0]))
            try:
                reply = await asyncio.wait_for(waiting, START_ACK_S)
            except asyncio.TimeoutError:
                # Not the file name: a reprint of the same file still shows it from the last print
                started = str(self._store.get("gcode_state") or "").upper() in ("PREPARE", "SLICING", "RUNNING")
                log.info("%s: no answer to project_file within %.0f s; gcode_state %s", self.state.name, START_ACK_S,
                         self._store.get("gcode_state"))
                if started or self.state.status in ACTIVE:
                    return
                raise PrinterError(tr("The printer has not confirmed the start yet. Watch the printer: it may still "
                                      "be preparing.")) from None
        finally:
            self._acks.pop(seq, None)
        log.info("%s: project_file %s answered: %s", self.state.name, filename,
                 {k: reply.get(k) for k in ("result", "reason", "err_code") if k in reply})
        result = str(reply.get("result") or "").lower()
        if result and result != "success":
            reason = str(reply.get("reason") or reply.get("err_code") or reply.get("result") or "")
            raise PrinterError(tr("The printer refused to start the print ({reason}).", reason=reason))

    # --- Storage (FTPS) ----------------------------------------------------
    def storage_folders(self) -> list[tuple[str, str]]:
        return [(path, tr_marked(label)) for path, label in STORAGE_FOLDERS]

    def upload_path(self, filename: str) -> str:
        return "/" + filename                # upload() stores in the root, as Bambu Studio does in LAN mode

    def _print_path(self, filename: str) -> str:
        """A print file as list_files names it ("a.gcode.3mf", "cache/a.gcode.3mf") → its path on the card."""
        path = self._storage_path("/" + str(filename or ""))
        if (path.rpartition("/")[0] or "/") not in PRINT_FOLDERS:
            raise PrinterError(tr("AMPI does not touch “{path}” on the printer.", path=filename))
        if not path.lower().endswith(".3mf"):
            raise PrinterError(tr("Bambu printers print sliced 3MF files: in Bambu Studio or OrcaSlicer, export the "
                                  "plate as a sliced file (.gcode.3mf)."))
        if not self.state.can_manage_storage:
            raise NotSupported(f"{self.state.name}: {tr_marked(CLOUD_NOTE)}")
        return path

    async def list_files(self) -> list[dict]:
        """The sliced 3MF files in the main folder and the cache, newest first. The name is the path on the card
        without the leading slash ("cache/a.gcode.3mf"), as download and start_print take it."""
        files = []
        for folder in await self.list_storage(list(PRINT_FOLDERS)):
            prefix = folder["path"].strip("/")
            files += [{"name": f"{prefix}/{f['name']}" if prefix else f["name"], "size": f["size"],
                       "modified": f["modified"], "path": f["path"], "folder": folder["label"]}
                      for f in folder["files"] if f["name"].lower().endswith(".3mf")]
        files.sort(key=lambda f: f["modified"] or 0, reverse=True)
        return files

    async def download(self, filename: str) -> bytes:
        """A print file from the card, whole: for the G-code check and the check before a print from the storage."""
        path = self._print_path(filename)
        try:
            return await asyncio.to_thread(bambu_files.fetch_file, self.cfg["host"], self.cfg["access_code"], path)
        except FileNotFoundError:
            raise PrinterError(tr("File “{file}” does not exist on the printer.", file=filename)) from None
        except bambu_files.FileTooLarge:
            raise PrinterError(tr("The file is too large for the check.")) from None
        except (OSError, EOFError, ftplib.Error, ssl.SSLError) as exc:
            raise PrinterError(tr("The printer's storage could not be read: {error}", error=exc)) from exc

    def cache_folder(self) -> str:
        return "/cache"                      # where Bambu Studio's prints pile up

    @staticmethod
    def _storage_path(path: str) -> str:
        """A path in one of STORAGE_FOLDERS, directly (no subfolder, no ".."), or PrinterError."""
        folder, _, name = str(path or "").rpartition("/")
        if (folder or "/") not in {f for f, _ in STORAGE_FOLDERS} or not name or name in (".", "..") \
                or "\\" in name or not path.startswith("/"):
            raise PrinterError(tr("AMPI does not touch “{path}” on the printer.", path=path))
        return path

    async def list_storage(self, folders: list[str] | None = None) -> list[dict]:
        if not self.state.can_manage_storage:
            raise NotSupported(f"{self.state.name}: {tr_marked(CLOUD_NOTE)}")
        known = dict(self.storage_folders())
        wanted = [f for f in (folders or known) if f in known]
        if folders and len(wanted) != len(folders):
            raise PrinterError(tr("AMPI does not touch “{path}” on the printer.",
                                  path=next(f for f in folders if f not in known)))
        try:
            found = await asyncio.to_thread(bambu_files.list_dirs, self.cfg["host"], self.cfg["access_code"], wanted)
        except (OSError, EOFError, ftplib.Error, ssl.SSLError) as exc:
            raise PrinterError(tr("The printer's storage could not be read: {error}", error=exc)) from exc
        result = []
        for folder in wanted:
            if found.get(folder) is None:
                continue
            base = folder.rstrip("/")
            files = [{**f, "path": f"{base}/{f['name']}"} for f in found[folder]]
            result.append({"path": folder, "label": known[folder], "files": files})
        return result

    async def delete_storage(self, paths: list[str]) -> list[str]:
        if not self.state.can_manage_storage:
            raise NotSupported(f"{self.state.name}: {tr_marked(CLOUD_NOTE)}")
        paths = [self._storage_path(p) for p in paths]
        try:
            deleted = await asyncio.to_thread(bambu_files.delete_files, self.cfg["host"], self.cfg["access_code"],
                                              paths)
        except (OSError, EOFError, ftplib.Error, ssl.SSLError) as exc:
            raise PrinterError(tr("Files on the printer could not be deleted: {error}", error=exc)) from exc
        log.info("%s: deleted %d of %d files on the printer", self.state.name, len(deleted), len(paths))
        return deleted

    async def read_storage(self, path: str):
        if not self.state.can_manage_storage:
            raise NotSupported(f"{self.state.name}: {tr_marked(CLOUD_NOTE)}")
        path = self._storage_path(path)
        read = partial(bambu_files.read_file, self.cfg["host"], self.cfg["access_code"], path)
        try:
            async for item in stream_blocking(read):
                yield item
        except FileNotFoundError:
            raise PrinterError(tr("File “{file}” does not exist on the printer.", file=path)) from None
        except (OSError, EOFError, ftplib.Error, ssl.SSLError) as exc:
            raise PrinterError(tr("The printer's storage could not be read: {error}", error=exc)) from exc

    def _request_pushall(self) -> None:
        self._last_pushall = time.time()
        self._publish({"pushing": {"sequence_id": str(next(self._seq)), "command": "pushall",
                                   "version": 1, "push_target": 1}})

    def _publish(self, message: dict) -> None:
        if self._client is None or not self._connected:
            raise PrinterError(tr("The printer is not connected."))
        info = self._client.publish(f"device/{self.serial}/request", json.dumps(message))
        if info.rc != 0:
            raise PrinterError(tr("Command could not be sent (code {code}).", code=info.rc))

    def _command(self, command: str, seq: str | None = None, **extra) -> None:
        if not self.state.can_control:
            raise NotSupported(f"{self.state.name}: {tr_marked(CLOUD_NOTE)}")
        self._publish({"print": {"sequence_id": seq or str(next(self._seq)), "command": command, **extra}})

    def _gcode(self, lines: str) -> None:
        self._command("gcode_line", param=lines.rstrip("\n") + " \n")

    # --- Calibrations (ADR 0004): Bambu's automatic flow dynamics calibration --------------------------------
    def _map_calibration(self) -> None:
        """After map_report. The calibration runs as a system print (gcode_file …auto_filament_cali…): AMPI shows it
        as a calibration, never as a print, follows the run it started to its result, and lists the offer while
        the printer is ready.

        A run AMPI started is "sent" until a report shows it running (an old calibration's FINISH still in the
        report is not its end), then "running" until any other state, then "fetching" until the printer answers
        extrusion_cali_get_result (asked again every CALI_POLL_S, given up after CALI_POLL_MAX_S). A report names
        only what changed, so the reports of the run AMPI sent may still carry the file from before it
        (_own_report); a report with another file is a print started elsewhere, never the run."""
        state, store, run, now = self.state, self._store, self._cali_run, time.time()
        gcode_state = str(store.get("gcode_state") or "").upper()
        active = gcode_state in bambu_cali.CALI_ACTIVE
        system = bambu_cali.is_calibration_run(store) or (active and self._own_report())
        if active:
            self._last_job_cali = system
        # The A1 mini's FINISH without the file: the calibration's end, unless AMPI saw another job run since (a
        # print whose reports never named its file would else end as the calibration under the old subtask_name)
        ended = system or (not active and self._last_job_cali is not False and bambu_cali.ended_as_calibration(store))
        if ended:                       # a print to nobody: no file, no progress, no job
            state.filename = ""
            state.progress = state.elapsed_s = state.remaining_s = None
            state.layer = state.total_layers = None
        if system and active:
            state.status = "busy"
            if run is not None and run["phase"] in ("sent", "running"):
                run["phase"], self._cali_seen = "running", None
                shown = run
            else:                       # started at the printer's screen or in Bambu Studio: shown, never fetched
                self._cali_seen = self._cali_seen or now
                shown = {"kind": "flow_dynamics", "target": "", "target_label": "",
                         "label": calibration_label("flow_dynamics"), "since": self._cali_seen}
            state.calibration = {**{key: shown[key] for key in ("kind", "target", "target_label", "label", "since")},
                                 "text": state.message or tr_marked(bambu_cali.CALIBRATING)}
            state.calibrations, state.calibration_result = [], self._cali_result
            return
        self._cali_seen = None
        if ended and state.status in ("complete", "cancelled"):
            state.status = "standby"    # its end is no "print finished" or "print cancelled"; an error stays one
        if run is not None:
            if run["phase"] == "sent" and now - run["since"] > bambu_cali.CALI_START_S:
                self._cali_end(bambu_cali.failed_result(run, run["plate"], tr_marked(bambu_cali.NOT_STARTED), now))
            elif run["phase"] == "running":
                # Not running any more: FINISH or FAILED, or IDLE or another file after AMPI missed its end
                if ended and gcode_state == "FAILED":
                    self._cali_end(bambu_cali.failed_result(run, run["plate"], tr_marked(bambu_cali.STOPPED), now))
                else:
                    run.update(phase="fetching", ended=now, deadline=now + bambu_cali.CALI_POLL_MAX_S, asked=None)
            if run["phase"] == "fetching" and self._cali_run is run:
                if now >= run["deadline"]:
                    self._cali_end(bambu_cali.failed_result(run, run["plate"],
                                                            tr_marked(bambu_cali.NO_RESULT_SENT), run["ended"]))
                elif (run["asked"] is None or now - run["asked"] >= bambu_cali.CALI_POLL_S) \
                        and self._ask_cali_result(run):
                    run["asked"] = now
        run = self._cali_run
        if run is None:
            state.calibration = None    # no offer while a keep waits for the printer: it would be refused
            if self._cali_keeping and state.status in CALIBRATION_READY:
                state.status = "busy"   # saving and assigning: no print starts meanwhile (policy refuses busy)
            state.calibrations = [] if self._cali_keeping else bambu_cali.flow_offer(store, state, self.model)
        else:                           # starting or being read: no second start, no other routine
            if run["phase"] == "sent" and state.status in CALIBRATION_READY:
                state.status = "busy"   # about to run: no print and no other routine on the printer meanwhile
            if run["phase"] == "sent" or state.status in CALIBRATION_READY:
                text = bambu_cali.STARTING if run["phase"] == "sent" else bambu_cali.READING
                state.calibration = {**{key: run[key] for key in ("kind", "target", "target_label", "label",
                                                                  "since")}, "text": tr_marked(text)}
            else:                       # the printer runs something else while the result is read: shown as that
                state.calibration = None
            state.calibrations = []
        state.calibration_result = self._cali_result

    def _cali_tick(self) -> None:
        """From the watchdog: a run AMPI starts or reads ends at its deadline without reports too, and is asked
        for again. While the printer is online that is the report mapped again; offline only the deadlines."""
        run, now = self._cali_run, time.time()
        if run is None or run["phase"] == "running":
            return                      # a running calibration ends with the printer's reports, offline or not
        if self.state.online and self._connected:
            self.refresh()
            return
        if run["phase"] == "sent" and now - run["since"] > bambu_cali.CALI_START_S:
            self._cali_end(bambu_cali.failed_result(run, run["plate"], tr_marked(bambu_cali.NOT_STARTED), now))
        elif run["phase"] == "fetching" and now >= run["deadline"]:
            self._cali_end(bambu_cali.failed_result(run, run["plate"], tr_marked(bambu_cali.NO_RESULT_SENT),
                                                    run["ended"]))
        else:
            return
        self.state.calibration, self.state.calibration_result = None, self._cali_result
        self.publish()

    def _remap(self) -> None:
        """After a calibration step: the report mapped again (map_report recomputes what _map_calibration
        overrode, e.g. busy while sent), then published. Offline only the calibration fields: map_report would show
        a printer online that went away while AMPI waited for its answer."""
        if self.state.online:
            self.refresh()
        else:
            self._map_calibration()
            self.publish()

    def _own_report(self) -> bool:
        """Whether the report may belong to the run AMPI sent although it does not show the system file: the run
        is sent or running and the report still carries the file from before the send."""
        run = self._cali_run
        return run is not None and run["phase"] in ("sent", "running") \
            and str(self._store.get("gcode_file") or "") == run["file_before"]

    def _calibrating(self) -> bool:
        """Whether the report belongs to a calibration (its trays and mapping are no print's)."""
        return bambu_cali.is_calibration_run(self._store) or self._own_report()

    def _ask_cali_result(self, run: dict) -> bool:
        try:
            self._command("extrusion_cali_get_result", nozzle_diameter=run["dia"])
            return True
        except PrinterError as exc:     # not connected right now: asked again with the next report
            log.warning("%s: extrusion_cali_get_result not sent: %s", self.state.name, exc)
            return False

    def _cali_answer(self, reply: dict) -> None:
        """The printer's answer to extrusion_cali_get_result: the run's result, one row per chosen slot, dated
        when the run ended."""
        run = self._cali_run
        if run is None or run["phase"] != "fetching":
            return                      # nobody waits for it (Bambu Studio may ask too)
        if reply.get("nozzle_diameter") not in (None, "") \
                and not bambu_cali.same_value(reply["nozzle_diameter"], run["dia"]):
            return                      # another client's question for another nozzle diameter: not this run's
        log.info("%s: extrusion_cali_get_result answered: %s", self.state.name, json.dumps(reply, ensure_ascii=False))
        if bambu_cali.refused(reply):
            reason = bambu_cali.refusal(reply)
            self._cali_end(bambu_cali.failed_result(run, run["plate"], reason, run["ended"]))
            return
        result, rows = bambu_cali.build_result(run, bambu_cali.clean_rows(reply), run["plate"], run["ended"])
        self._cali_end(result, rows)

    def _cali_end(self, result: dict, rows: list[dict] | None = None) -> None:
        log.info("%s: flow dynamics calibration ended: %s", self.state.name, result.get("value") or result.get("text"))
        self._cali_done, self._cali_run = self._cali_run, None
        self._cali_result, self._cali_rows = result, list(rows or [])

    async def calibrate(self, kind: str, target: str, plate: str = "") -> None:
        """Starts Bambu's automatic flow dynamics calibration on the chosen slots (extrusion_cali, ADR 0004) and
        returns once the printer took it, or did not answer in time: the run and its result follow in the reports.
        target holds the chosen slot ids joined with ","."""
        state = self.state
        if self._cali_keeping:
            raise PrinterError(tr_marked(bambu_cali.KEEPING, name=state.name))
        if self._cali_run is not None or state.calibration:
            raise PrinterError(tr_marked(bambu_cali.CALI_RUNNING, name=state.name))
        offered = bambu_cali.flow_offer(self._store, state, self.model)
        plate_id, chosen, target_label, flow = bambu_cali.check_start(state, self._store, self.model, kind, target,
                                                                      plate, offered)
        dia = f"{float(state.nozzle_diameter):.1f}"
        message = {"nozzle_diameter": dia, "mode": 0,
                   "filaments": bambu_cali.build_filaments(chosen, plate_id, flow, dia)}
        run = {"kind": kind, "target": ",".join(t["id"] for t in chosen), "target_label": target_label,
               "label": calibration_label(kind), "since": time.time(), "plate": plate_id, "chosen": chosen,
               "dia": dia, "nozzle_id": bambu_cali.nozzle_id(flow, dia), "phase": "sent",
               "file_before": str(self._store.get("gcode_file") or "")}
        # Kept and shown before it is sent: the printer's answer takes up to START_ACK_S, the reports showing the run
        # may come first. The previous result goes, and comes back when the printer refuses.
        before = self._cali_result, self._cali_rows, self._cali_done
        self._cali_run, self._cali_result, self._cali_rows = run, None, []
        self._remap()
        log.info("%s: extrusion_cali %s", state.name, json.dumps(message, ensure_ascii=False))
        try:
            reply = await self._ask("extrusion_cali", START_ACK_S, **message)
            if reply is not None and bambu_cali.refused(reply):
                reason = bambu_cali.refusal(reply)
                raise PrinterError(tr_marked(bambu_cali.ASK_REFUSED, reason=reason))
        except Exception:
            if self._cali_run is run:   # not started: the printer is ready again, with its previous result
                self._cali_run = None
                self._cali_result, self._cali_rows, self._cali_done = before
                self._remap()
            raise
        self._remap()

    async def apply_calibration(self) -> None:
        """Keeps the measured values of the last run on the printer and assigns each to its slot, so the next print
        from the slot uses it (the user's choice, 2026-12-24): one extrusion_cali_set with the printer's own rows and
        the nozzle diameter of the run on the message itself, as Bambu Studio's save step does (types in
        bambu_cali.build_set_filaments), then the printer's list (extrusion_cali_get) and one extrusion_cali_sel per
        slot. In the hardware test of 2026-12-24 an X1C assigned each new entry by itself and answered the second
        assignment without changing anything; an A1 mini kept the entry without assigning it.
        Kept but not assigned: the result counts as kept (keeping it again would only add another entry); each slot
        that is not assigned says so in its row, kept with the result, and the user is told which slots to choose
        it for. While it waits the printer shows busy, so no print starts meanwhile."""
        result, state = self._cali_result, self.state
        if self._cali_keeping:
            raise PrinterError(tr_marked(bambu_cali.KEEPING, name=state.name))
        if not result or not result.get("applyable") or result.get("applied") or not self._cali_rows:
            raise PrinterError(tr_marked(bambu_cali.NO_RESULT_KEEP))
        if self._cali_run is not None or state.calibration or not state.online \
                or state.status not in CALIBRATION_READY:
            raise PrinterError(tr_marked(bambu_cali.KEEP_NOT_READY, name=state.name))
        done = self._cali_done or {}
        chosen = done.get("chosen") or []
        diameter = done.get("dia") or f"{state.nozzle_diameter or 0.4:.1f}"
        filaments = bambu_cali.build_set_filaments(self._cali_rows, chosen, diameter, done.get("nozzle_id") or "")
        log.info("%s: extrusion_cali_set %s", state.name, json.dumps(filaments, ensure_ascii=False))
        self._cali_keeping = True       # one keep at a time, and no new run while it waits for the printer
        self._keep_job = self._job_names()
        self._remap()                   # the offer goes while it waits
        unassigned: list[dict] = []
        try:
            reply = await self._ask("extrusion_cali_set", SLOT_ACK_S, bambu_cali.keep_echo(filaments, diameter),
                                    nozzle_diameter=diameter, filaments=filaments)
            kept = reply is not None and not bambu_cali.refused(reply)
            if kept:
                if self._cali_result is result:  # still the result that was kept
                    self._cali_result = {**result, "applied": True}
                    state.calibration_result = self._cali_result
                    self.publish()
                unassigned = await self._assign_kept(filaments, diameter, chosen)
                if unassigned and self._cali_result is not None and self._cali_result.get("at") == result.get("at"):
                    slots = {bambu_cali.kept_slot(f) for f in unassigned}
                    rows = [{**r, "text": tr_marked(bambu_cali.NOT_ASSIGNED_ROW)}
                            if r.get("ok") and r.get("target") in slots else r for r in self._cali_result["rows"]]
                    self._cali_result = {**self._cali_result, "rows": rows}
        finally:
            self._cali_keeping = False
            self._remap()
        if reply is None:               # no answer: it may or may not be kept, so it is not shown as kept
            raise PrinterError(tr_marked(bambu_cali.KEEP_NO_ANSWER, name=state.name))
        if not kept:
            reason = bambu_cali.refusal(reply)
            raise PrinterError(tr_marked(bambu_cali.ASK_REFUSED_KEEP, reason=reason))
        if unassigned:
            slots = ", ".join(bambu_cali.kept_label(f, chosen) for f in unassigned)
            raise PrinterError(tr_marked(bambu_cali.NOT_ASSIGNED, name=state.name, slots=slots))

    def _job_names(self) -> tuple[str, str]:
        return str(self._store.get("gcode_file") or ""), str(self._store.get("subtask_name") or "")

    def _keep_interrupted(self) -> bool:
        """Whether a keep must stop before its next message: the printer went away, runs a job by now, or names
        another job than when the keep began (a print starting elsewhere names its file before PREPARE)."""
        gcode_state = str(self._store.get("gcode_state") or "").upper()
        return not self.state.online or gcode_state in bambu_cali.CALI_ACTIVE or self._job_names() != self._keep_job

    async def _ask_again(self, command: str, check: Callable[[dict], bool], **fields) -> dict | None:
        """_ask, once more when no answer came: a list read and an assignment change nothing when repeated (a keep
        is never repeated: an X1C would add another entry)."""
        reply = await self._ask(command, SLOT_ACK_S, check, **fields)
        if reply is None and not self._keep_interrupted():
            reply = await self._ask(command, SLOT_ACK_S, check, **fields)
        return reply

    async def _assign_kept(self, kept: list[dict], diameter: str, chosen: list[dict]) -> list[dict]:
        """Assigns each kept filament's new list entry to its slot; returns the kept filaments it could not assign:
        no list, no entry for it, an assignment refused or not answered, the printer gone or running a job
        meanwhile, or another filament in the slot by now (the value was measured for the one before)."""
        if self._keep_interrupted():
            return list(kept)
        try:
            asked = {"filament_id": "", "nozzle_diameter": diameter}
            reply = await self._ask_again("extrusion_cali_get", bambu_cali.echoes(asked, tuple(asked)), **asked)
        except PrinterError as exc:     # not connected any more
            log.warning("%s: extrusion_cali_get not sent: %s", self.state.name, exc)
            return list(kept)
        entries = reply.get("filaments") if isinstance(reply, dict) else None
        if not isinstance(entries, list) or bambu_cali.refused(reply):
            return list(kept)
        external = bambu_cali.external_tray(self._store)
        measured = {t["id"]: bambu_cali.slot_filament(t) for t in chosen}
        missing, taken = [], set()
        for n, filament in enumerate(kept):
            slot = bambu_cali.kept_slot(filament)
            now_in = {t["id"]: t for t in bambu_cali.flow_targets(self._store, self.model)}.get(slot)
            if now_in is None or bambu_cali.slot_filament(now_in) != measured.get(slot):
                missing.append(filament)    # the slot holds no filament or another one than it was measured with
                continue
            entry = bambu_cali.kept_entry(filament, [e for e in entries if id(e) not in taken])
            if entry is None or self._keep_interrupted():
                missing.append(filament)
                continue
            taken.add(id(entry))
            fields = bambu_cali.build_select(filament, bambu_cali.entry_index(entry), diameter, external)
            log.info("%s: extrusion_cali_sel %s", self.state.name, json.dumps(fields, ensure_ascii=False))
            try:
                answer = await self._ask_again("extrusion_cali_sel", bambu_cali.echoes(fields, bambu_cali.SEL_ECHO),
                                               **fields)
            except PrinterError as exc:
                log.warning("%s: extrusion_cali_sel not sent: %s", self.state.name, exc)
                missing.extend(kept[n:])
                break
            if answer is None or bambu_cali.refused(answer):
                missing.append(filament)
        return missing

    # --- Commands -----------------------------------------------------
    async def pause(self) -> None:
        self._command("pause")

    async def resume(self) -> None:
        self._command("resume")

    async def cancel(self) -> None:
        self._command("stop")

    async def set_temperature(self, heater_id: str, target: float) -> None:
        heater, target = check_target(self.state, heater_id, target)
        if heater.kind == "nozzle" and len(self.state.heaters_of("nozzle")) > 1:
            # Two nozzles: M104 would only reach the active one, so name the nozzle as Bambu Studio does
            index = next(i for i, (ident, _label) in NOZZLES.items() if ident == heater.id)
            self._command("set_nozzle_temp", extruder_index=index, target_temp=round(target))
            return
        code = {"nozzle": "M104", "bed": "M140"}.get(heater.id)
        if code is None:
            raise PrinterError(tr("This heater cannot be set on Bambu printers."))
        self._gcode(f"{code} S{target:.0f}")

    async def set_fan(self, fan_id: str, speed: float) -> None:
        fan, speed = check_speed(self.state, fan_id, speed)
        self._gcode(f"M106 {FAN_CODES[fan.id]} S{round(speed * 255)}")

    async def heaters_off(self) -> None:
        if len(self.state.heaters_of("nozzle")) > 1:
            for index in NOZZLES:
                self._command("set_nozzle_temp", extruder_index=index, target_temp=0)
            self._gcode("M140 S0")
            return
        self._gcode("M104 S0\nM140 S0")

    async def jog(self, axis: str, distance: float) -> None:
        self._command("gcode_line", param=JOG_GCODE.format(axis=axis.upper(), distance=distance, feed=JOG_FEED[axis]))

    async def home(self) -> None:
        self._command("gcode_line", param="G28 \n")

    async def extrude(self, heater_id: str, length: float) -> None:
        self._command("gcode_line", param=f"M83 \nG0 E{length:.1f} F900\n")

    async def set_speed(self, level: int) -> None:
        self._command("print_speed", param=str(level))

    async def set_light(self, on: bool) -> None:
        if not self.state.can_control:
            raise NotSupported(f"{self.state.name}: {tr_marked(CLOUD_NOTE)}")
        self._publish({"system": {"sequence_id": str(next(self._seq)), "command": "ledctrl",
                                  "led_node": "chamber_light", "led_mode": "on" if on else "off",
                                  "led_on_time": 500, "led_off_time": 500, "loop_times": 0, "interval_time": 0}})

    async def select_camera(self, view: str) -> None:
        """Shows another of the printer's cameras in its live view (H3C: main and bird's-eye camera), as Bambu
        Studio's camera button does. No control of the printer, so control may be off: the camera is only looked at.
        The printer's next report says which camera it shows (Bambu Studio reads no answer to the request either)."""
        self._publish(bambu_liveview.switch_request(self.state.camera_views, view, str(next(self._seq))))

    async def second_stream(self) -> bool | None:
        """For the report of a printer with two cameras: whether /streaming/live/2 delivers an image, so that AMPI
        could show both cameras at once. None when there is nothing to check (one camera, no RTSPS camera)."""
        if len(self.state.camera_views) < 2 or self._camera_mode != "rtsp":
            return None
        return await bambu_liveview.stream_delivers(self._ffmpeg or "ffmpeg", self._rtsp_url(2))

    async def snapshot(self) -> tuple[bytes, str] | None:
        if self._camera_mode == "url":
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                async with session.get(self.cfg["camera_url"]) as resp:
                    if resp.status != 200:
                        return None
                    return await resp.read(), resp.headers.get("Content-Type", "image/jpeg")
        if self._camera_mode == "jpeg":
            return await asyncio.wait_for(self._jpeg_frame(), timeout=12), "image/jpeg"
        if self._camera_mode == "rtsp":
            return await self._rtsp_frame()
        return None

    async def _jpeg_frame(self) -> bytes:
        reader, writer = await self._open_camera()
        try:
            return await self._read_jpeg(reader)
        finally:
            writer.close()

    async def _open_camera(self):
        """TLS connection to the port-6000 camera, with the login block sent (bblp / access code)."""
        reader, writer = await asyncio.open_connection(self.cfg["host"], 6000, ssl=_tls_context())
        try:
            auth = struct.pack("<IIII", 0x40, 0x3000, 0, 0)
            auth += b"bblp".ljust(32, b"\0") + self.cfg["access_code"].encode().ljust(32, b"\0")
            writer.write(auth)
            await writer.drain()
        except BaseException:
            writer.close()
            raise
        return reader, writer

    @staticmethod
    async def _read_jpeg(reader: asyncio.StreamReader) -> bytes:
        """One 16-byte header (little-endian size first) and the JPEG that follows it."""
        header = await reader.readexactly(16)
        size = int.from_bytes(header[0:4], "little")
        if not 0 < size < 10_000_000:
            raise PrinterError(tr("Invalid camera image received."))
        frame = await reader.readexactly(size)
        if not frame.startswith(b"\xff\xd8"):
            raise PrinterError(tr("The camera did not deliver a JPEG."))
        return frame

    def _rtsp_url(self, stream: int = 1) -> str:
        """The RTSP address; it holds the access code, so it must never be logged."""
        return f"rtsps://bblp:{self.cfg['access_code']}@{self.cfg['host']}:322/streaming/live/{stream}"

    def _camera_failed(self, lines) -> None:
        """Keeps and logs (once per new reason) why ffmpeg gave no image, without the access code or address."""
        text = next((line for line in reversed(list(lines)) if line), "") or "no image"
        for secret, mark in ((self._rtsp_url(), "rtsps://<printer>"), (self.cfg.get("access_code") or "", "<code>"),
                             (self.cfg.get("host") or "", "<printer>")):
            if secret:
                text = text.replace(secret, mark)
        text = text[:300]
        if text != self.camera_error:
            log.warning("%s: the camera (RTSPS) gave no image: %s", self.state.name, text)
        self.camera_error = text

    async def _rtsp_frame(self) -> tuple[bytes, str] | None:
        url = self._rtsp_url()
        proc = await asyncio.create_subprocess_exec(
            self._ffmpeg or "ffmpeg", "-nostdin", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", url,
            "-frames:v", "1", "-f", "image2", "-c:v", "mjpeg", "-",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **no_window())
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=20)
        except asyncio.TimeoutError:
            self._camera_failed(["no image within 20 s"])
            return None
        finally:
            await reap(proc)
        if out and out.startswith(b"\xff\xd8"):
            self.camera_error = ""
            return out, "image/jpeg"
        self._camera_failed((err or b"").decode("utf-8", "replace").splitlines())
        return None

    async def frames(self, fps: float):
        if self._camera_mode == "url":
            async with aiohttp.ClientSession() as session:
                async for frame in url_frames(session, self.cfg["camera_url"], fps):
                    yield frame
        elif self._camera_mode == "jpeg":
            async for frame in self._jpeg_frames(fps):
                yield frame
        elif self._camera_mode == "rtsp":
            async for frame in self._rtsp_frames(fps):
                yield frame

    async def _jpeg_frames(self, fps: float):
        """One connection to the port-6000 camera, frame after frame; images beyond fps are dropped."""
        reader, writer = await asyncio.wait_for(self._open_camera(), timeout=12)
        try:
            interval = 1 / max(0.2, fps)
            last: float | None = None
            while True:
                try:
                    frame = await asyncio.wait_for(self._read_jpeg(reader), timeout=15)
                except (asyncio.IncompleteReadError, ConnectionError):
                    return                     # the camera closed the connection
                except asyncio.TimeoutError:
                    raise PrinterError(tr("The camera did not deliver an image in time.")) from None
                now = _frame_clock()
                if last is not None and now - last < interval - 0.002:   # margin for the read and loop time
                    continue
                last = now
                yield frame, "image/jpeg"
        finally:
            writer.close()

    async def _rtsp_frames(self, fps: float):
        """One long-running ffmpeg that decodes the RTSP stream into an MJPEG byte stream."""
        rate = f"{float(fps):g}"
        proc = await asyncio.create_subprocess_exec(
            self._ffmpeg or "ffmpeg", "-nostdin", "-loglevel", "error", "-rtsp_transport", "tcp",
            "-i", self._rtsp_url(), "-an", "-r", rate, "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "5", "-",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **no_window())
        tail: deque[str] = deque(maxlen=5)
        errors = getattr(proc, "stderr", None)
        reader = asyncio.create_task(_keep_tail(errors, tail)) if errors is not None else None
        delivered = False
        try:
            buffer = b""
            while True:
                try:
                    chunk = await asyncio.wait_for(proc.stdout.read(65536), timeout=20)
                except asyncio.TimeoutError:
                    self._camera_failed([*tail, "no image within 20 s"])
                    raise PrinterError(tr("The camera did not deliver an image in time.")) from None
                if not chunk:                      # ffmpeg ended
                    if reader is not None:
                        await asyncio.wait({reader}, timeout=1)
                    if tail or not delivered:          # not when the printer just closed a running stream
                        self._camera_failed(tail)
                    return
                frames, buffer = split_jpegs(buffer + chunk)
                if frames:
                    delivered, self.camera_error = True, ""
                for frame in frames:
                    yield frame, "image/jpeg"
        finally:
            if reader is not None:
                reader.cancel()
            await reap(proc)                    # kills before its first await: a cancel cannot skip that
