"""Driver for Klipper printers via the Moonraker API (e.g. Snapmaker U1, Voron, Creality K1)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import re
import time
from collections import Counter
from email.utils import parsedate_to_datetime
from typing import NamedTuple
from urllib.parse import quote, urlsplit

import aiohttp

from .. import __version__
from ..gcode_check import COLOR_DIFFERENT, color_list, color_type, colors_of, material_key, model_info, set_distance
from ..i18n import N_, tr, tr_marked
from ..materials import DEFAULT_MATERIALS, find_profile
from ..model import (ACTIVE, SPEED_MODES, Alert, Calibration, Fan, Filament, Heater, PrinterState, PrintObject,
                     speed_level_for)
from ..speech import farbname
from .bambu import SLOT_COLORS
from .base import (CALIBRATION_READY, GCODE_ONLY, PrinterDriver, PrinterError, TerminalInfo, TerminalReply,
                   calibration_label, check_speed, check_target, url_frames)
from .moonraker_sensors import CHAMBER_WORDS, _is_chamber, _pretty, can_move, free_sensors, mcu_summaries
from .moonraker_terminal import MoonrakerTerminal

log = logging.getLogger(__name__)

FIXED_OBJECTS = ("print_stats", "display_status", "virtual_sdcard", "webhooks", "pause_resume",
                 "heater_bed", "toolhead", "fan", "idle_timeout", "print_task_config",
                 "exception_manager", "defect_detection", "gcode_move", "exclude_object",
                 "bed_mesh", "motion_report", "purifier", "filament_detect", "power_loss_check")
# Objects subscribed with only some fields: motion_report changes several times a second while the printer moves,
# AMPI needs only the extruder's speed of it; the bed mesh only its probed points and profile.
SUBSCRIBE_FIELDS = {"motion_report": ["live_extruder_velocity"], "bed_mesh": ["profile_name", "probed_matrix"],
                    "purifier": ["power_detected", "inner_fan_work_time"], "filament_detect": ["info"],
                    "power_loss_check": ["power_loss_flag"], "mcu": ["mcu_version", "last_stats"]}


def subscribe_fields(name: str) -> list[str] | None:
    """The fields to subscribe for an object, None for all of them. The Snapmaker U1's power_loss_check objects
    (one per board) also report tick counters that change all the time: only the flag matters."""
    if name.startswith("power_loss_check "):
        name = "power_loss_check"
    if name == "mcu" or name.startswith("mcu "):
        name = "mcu"
    if name.startswith(("temperature_sensor ", "temperature_fan ")):
        return ["temperature"]
    return SUBSCRIBE_FIELDS.get(name)
HOST_TEMP_STEP, HOST_MEM_STEP = 2, 5        # host stats are published again only after a change of this size

# Object skipping (Klipper's [exclude_object]). On the Snapmaker U1 a skip leaves a stale offset in the firmware that
# the pause park and the tool changes (manual moves) pick up: Resume fails with "Move out of range", or after a tool
# change the head travels across the part while extruding (Snapmaker/u1-klipper issue #22, seen on 1.6.0, 2.0.0 and
# 2.1.0; the fix in PR #24 is not merged). Skipping stays locked on the U1 until a firmware with the fix is known:
# enter its version here, e.g. (2, 2, 0).
U1_SKIP_FIXED_IN: tuple[int, ...] | None = None
U1_LOCKED = N_("Skipping objects is locked on the Snapmaker U1: after a skip, its firmware can move the head to a "
               "wrong position at the next pause or tool change and ruin the print (u1-klipper issue #22). AMPI "
               "unlocks it once a firmware with the fix is out.")
NO_EXCLUDE = N_("To skip objects, Klipper needs [exclude_object] in printer.cfg and a file with labelled objects "
                "(slicer option “Label objects”).")
_SLICER_NAME = re.compile(r"^(?P<base>.+?)(?:\.(?:STL|3MF|OBJ|STEP|STP|AMF))?_ID_\d+_COPY_\d+$", re.IGNORECASE)
MAX_DOWNLOAD = 400 * 1024 * 1024
UPLOAD_TIMEOUT_S = 900        # a 100 MB file over a slow WLAN
# Snapmaker U1: prints with a head assignment start through server.files.start_local_print (Snapmaker's Moonraker,
# components/snapmakercloud.py; WebSocket only, not offered over HTTP). It runs SDCARD_PRINT_FILE_WITH_PARAMETERS
# with the options and the file's metadata (filament per tool), and u1-klipper's print_task_config takes MAP_TABLE as
# [[tool, head], …] pairs (tool 0–31 = the T number in the file, head 0–3) and BED_LEVEL 0/1. A plain
# /printer/print/start runs SDCARD_PRINT_FILE: tool n on head n, T4 and above on head 1.
U1_HEADS = 4
U1_START_TIMEOUT_S = 120.0    # the printer may still be reading the metadata of a large upload
GCODE_TIMEOUT_S = 60
HOME_TIMEOUT_S = 300          # the U1 homes four heads; that can take well over a minute
# Snapmaker U1 flow calibration (u1-klipper flow_calibrator.py): FLOW_CALIBRATE measures the pressure advance of the
# active head, so the head is selected first with "T<n> A0" (extruder.py: A0 = the physical head). Moonraker answers
# /printer/gcode/script only when the command has finished, so the run is a background task with a long limit.
FLOW_TIMEOUT_S = 1200
U1_FLOW_STATE = 4                           # machine_state_manager main_state FLOW_CALIBRATION
U1_FLOW_ACTION = 320                        # action_code 320–323 = head 1–4 flow calibrating
U1_FLOW_STATES = {U1_FLOW_ACTION + i: i for i in range(4)}
FLOW_LINES = 200                            # G-code responses kept while a flow calibration runs
COMMANDS_RETRY_S = 60                       # gcode.commands not readable at connect: asked again after this
TOTALS_DELAY_S = 5                          # after a print ends: Moonraker has written the job to its history
# How FLOW_CALIBRATE ends (flow_calibrator.py): only these messages say what happened. The pressure advance alone does
# not: the firmware writes a candidate value at every measurement point and leaves it there when a run is cancelled.
_NUMBER = r"(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"
FLOW_GOT = re.compile(r"Got pressure advance:\s*" + _NUMBER)
FLOW_DEFAULT = re.compile(r"flow k is out of range, use default value:\s*" + _NUMBER)
FLOW_ABORT = re.compile(r"abort calibration:\s*(.*)")
FLOW_SKIPPED = re.compile(r"flow calibration is disabled|flow calibration of \S+ has been finished")   # while printing
FLOW_REASONS = {"cancel_by_user": N_("cancelled at the printer"), "generic": N_("no reason given")}
U1_FLOW_NOTE = N_("The head measures at the purge position, not on the plate. The printer keeps the result and uses "
                  "it at every print start.")
# Moonraker answers pause, resume and cancel only when the printer's PAUSE, RESUME or CANCEL_PRINT macro has run: the
# U1's RESUME heats the head up again and moves back, which took longer than the 15 s of other requests
PRINT_CONTROL_TIMEOUT_S = 300

# Snapmaker U1: its camera service only renews camera/monitor.jpg after camera.start_monitor
# (u1-moonraker components/repeater.py, WebSocket only). Once woken it runs for about ten minutes
# (measured), so AMPI repeats the call while someone is watching.
MONITOR_FILE = "/server/files/camera/monitor.jpg"
CAMERA_FRESH_S = 10           # an image at most this old counts as live
CAMERA_KEEPALIVE_S = 30       # repeat camera.start_monitor this often while someone is watching
CAMERA_RETRY_S = 15           # the camera did not wake up: try again at the earliest after this
CAMERA_WAIT_S = 4.0           # after waking, wait this long at most for a fresh image (measured: ~1.2 s)
CAMERA_IDLE_S = 300           # nobody asked for an image this long: put the camera AMPI woke back to sleep

# Snapmaker U1: module IDs of the exception_manager (klippy/exception_manager.py in Snapmaker's open Klipper).
# Texts are English source strings, translated where they are used.
MODULE_NAMES = {522: N_("Motion"), 523: N_("Print head"), 524: N_("Camera"), 525: N_("Filament feed"),
                526: N_("Heated bed"), 527: N_("Build chamber"), 528: N_("Homing"), 529: N_("G-code"),
                530: N_("Sensor or calibration"), 531: N_("Print file"), 532: N_("Defect detection"),
                533: N_("Air purifier"), 2052: N_("System")}
DEFECT_TEXT = {1: N_("Foreign object detected on the print bed"), 2: N_("Spaghetti detected – filament hanging loose"),
               3: N_("Residue detected on the print bed"), 4: N_("Dirty nozzle detected")}
DEFECT_LABELS = (("noodle", N_("Spaghetti")), ("clean_bed", N_("Bed clear")), ("residue", N_("Residue on the bed")),
                 ("nozzle", N_("Nozzle dirty")))


# Why the Snapmaker U1's filament feed failed (channel_error of filament_feed, FEED_ERR_* in u1-klipper's
# filament_feed.py); "ok" = no error. The move_* errors are only told apart in the firmware's own log.
FEED_ERRORS = {"general": N_("unknown error"), "parameter": N_("invalid parameter"), "timeout": N_("it took too long"),
               "no_filament": N_("no filament at the inlet"), "residual_filament": N_("filament is left in the path"),
               "motor_speed": N_("the feed motor does not run at the right speed"),
               "wheel_speed": N_("the filament does not turn the measuring wheel"),
               "move": N_("a movement failed"), "move_home": N_("a movement failed"),
               "move_switch": N_("a movement failed"), "move_extrude": N_("a movement failed"),
               "custom_gcode": N_("a custom G-code failed"), "distance": N_("the filament did not get far enough"),
               "state_mismatch": N_("unexpected state"), "heat": N_("the nozzle did not heat up")}
FEED_MODULE = 525


def feed_failures(status: dict) -> dict[int, str]:
    """The heads whose filament feed failed, with the reason: {head index: text}. A channel keeps its error until
    the next action, so only one that is still in a *_fail state counts."""
    out = {}
    for name, obj in status.items():
        if not name.startswith("filament_feed ") or not isinstance(obj, dict):
            continue
        for channel, info in obj.items():
            if not _EXTRUDER.match(str(channel)) or not isinstance(info, dict):
                continue
            error = str(info.get("channel_error") or "ok")
            if error in ("ok", "none") or not str(info.get("channel_state") or "").endswith("_fail"):
                continue
            reason = FEED_ERRORS.get(error)
            out[extruder_index(channel)] = tr_marked(reason) if reason else error.replace("_", " ")
    return out


def feed_alerts(status: dict, alerts: list[Alert]) -> list[Alert]:
    """Gives the U1's feed exceptions (module 525) their reason and adds a warning for a failed feed the printer
    raised no exception for. Changes the alerts in place, returns the new ones."""
    failures = feed_failures(status)
    added = []
    for index, reason in sorted(failures.items()):
        text = tr("Filament feed at head {n}: {reason}", n=index + 1, reason=reason)
        raised = [a for a in alerts if a.key.startswith(f"{FEED_MODULE}-{index}-")]
        for alert in raised:
            alert.text = text
        if not raised:
            added.append(Alert(key=f"feed-{index}", level="warn", text=text))
    return added


def power_loss_alert(status: dict) -> Alert | None:
    """The U1 measures its mains supply (power_loss_check): when it drops, the board raises the flag and Klipper shuts
    down with "mcu: Power loss triggered" (code 0003-0522-0000-0017)."""
    flagged = any(isinstance(obj, dict) and obj.get("power_loss_flag") for name, obj in status.items()
                  if name == "power_loss_check" or name.startswith("power_loss_check "))
    message = str((status.get("webhooks") or {}).get("state_message") or "").lower()
    if not flagged and "power loss" not in message:
        return None
    return Alert(key="power-loss", level="critical", code="0003-0522-0000-0017",
                 text=tr("Power loss: the printer lost its mains supply and stopped."))


def purifier_summary(obj) -> dict | None:
    """The U1's air purifier, if one is attached (power_detected): the running time of its filter fan in hours
    (inner_fan_work_time counts seconds and is kept until it is reset)."""
    if not isinstance(obj, dict) or not obj.get("power_detected"):
        return None
    seconds = obj.get("inner_fan_work_time")
    ok = isinstance(seconds, (int, float)) and math.isfinite(seconds) and seconds >= 0
    return {"hours": round(float(seconds) / 3600, 1) if ok else None}


def rfid_ranges(obj) -> dict[int, tuple[int, int]]:
    """The nozzle range on the RFID tag of each Snapmaker spool (filament_detect.info, one entry per head): only
    tags that were read (a head without one reports "NONE" and zeros)."""
    out = {}
    infos = obj.get("info") if isinstance(obj, dict) else None
    for i, info in enumerate(infos if isinstance(infos, list) else []):
        if not isinstance(info, dict) or str(info.get("MAIN_TYPE") or "NONE") == "NONE":
            continue
        low, high = info.get("HOTEND_MIN_TEMP"), info.get("HOTEND_MAX_TEMP")
        if isinstance(low, (int, float)) and isinstance(high, (int, float)) and 100 <= low <= high <= 500:
            out[i] = (int(low), int(high))
    return out


def exception_alert(exc: dict) -> Alert:
    """Turns an entry of exception_manager.exceptions into an alert."""
    try:
        module, index, code = int(exc.get("id", 0)), int(exc.get("index", 0)), int(exc.get("code", 0))
        level = int(exc.get("level", 3))
    except (TypeError, ValueError):
        module = index = code = 0
        level = 3
    message = str(exc.get("message") or "").strip()
    if module == 532 and code in DEFECT_TEXT:
        text = tr_marked(DEFECT_TEXT[code])
    elif module == 523 and code == 38:
        text = tr("Filament tangled at head {n}", n=index + 1)
    else:
        source = tr_marked(MODULE_NAMES[module]) if module in MODULE_NAMES else tr("Printer")
        detail = message or tr("Error {code}", code=code)
        text = f"{source}: {detail}"
    return Alert(key=f"{module}-{index}-{code}", level="critical" if level >= 2 else "warn", text=text,
                 code=f"{level:04d}-{module:04d}-{index:04d}-{code:04d}")


def detection_flags(status: dict) -> dict[str, bool]:
    dd = status.get("defect_detection") or {}
    flags: dict[str, bool] = {}
    if dd:
        main = bool(dd.get("main_enable"))
        for key, label in DEFECT_LABELS:
            if isinstance(dd.get(key), dict):
                flags[tr_marked(label)] = main and bool(dd[key].get("enable"))
    task = status.get("print_task_config") or {}
    if "filament_entangle_detect" in task:
        flags[tr("Tangling")] = bool(task.get("filament_entangle_detect"))
    return flags
PREFIX_OBJECTS = ("temperature_sensor ", "temperature_fan ", "heater_generic ", "fan_generic ",
                  "filament_switch_sensor ", "filament_motion_sensor ", "heater_fan ",
                  "filament_feed ", "power_loss_check ")
# Multi-material units: Happy Hare's "mmu" object, and the AFC add-on's "AFC" plus one object per lane (AFC_lane lane1,
# AFC_stepper lane1). Every gate or lane becomes a filament slot (read from the projects' status objects). Exact names
# for the first two: "mmu_machine" or "AFC_buffer Turtle_1" are other objects.
MMU_OBJECTS, MMU_PREFIXES = ("mmu", "AFC"), ("AFC_lane ", "AFC_stepper ")
# Lights: LED objects, and output pins whose name says light/lamp/led (never e.g. "e0_heat_sw")
LED_PREFIXES = ("led ", "neopixel ", "dotstar ", "pca9533 ", "pca9632 ")
_LIGHT_PIN = re.compile(r"(^|_)(light|lights|lamp|led|leds)(_|$)", re.IGNORECASE)
JOG_FEED = {"x": 6000, "y": 6000, "z": 600}     # mm/min
EXTRUDE_FEED = 300                               # 5 mm/s
_EXTRUDER = re.compile(r"^extruder(\d*)$")
_HEAD_FAN = re.compile(r"^e(\d+)_fan$")
_HEAD_SENSOR = re.compile(r"^e(\d+)_")
_HOTEND_FAN = re.compile(r"nozzle|hotend|hot_end|heatbreak|extruder", re.IGNORECASE)


def select_objects(available: list[str]) -> list[str]:
    chosen = [o for o in FIXED_OBJECTS if o in available]
    chosen += [o for o in available if _EXTRUDER.match(o)]
    chosen += [o for o in available if o.startswith(PREFIX_OBJECTS)]
    chosen += [o for o in available if o == "mcu" or o.startswith("mcu ")]
    chosen += [o for o in available if o in MMU_OBJECTS or o.startswith(MMU_PREFIXES)]
    chosen += [o for o in available if is_light(o)]
    if "machine_state_manager" in available:      # Snapmaker U1: FLOW_CALIBRATION progress
        chosen.append("machine_state_manager")
    return chosen


def is_light(name: str) -> bool:
    if name.startswith(LED_PREFIXES):
        return True
    return name.startswith("output_pin ") and bool(_LIGHT_PIN.search(name.split(" ", 1)[1]))


def light_object(status: dict) -> str:
    """The light to switch: one in the chamber if there are several."""
    lights = sorted(name for name in status if is_light(name))
    return next((n for n in lights if _is_chamber(n)), lights[0] if lights else "")


def light_on(obj: dict) -> bool:
    if "color_data" in obj:
        return any(float(c or 0) > 0 for chain in obj.get("color_data") or [] for c in chain)
    return float(obj.get("value") or 0) > 0


def detect_model(objects: list[str], configured: str = "") -> str:
    """Model series for the G-code check: the configured one, else recognised from the Klipper objects."""
    model = (configured or "").lower()
    extruders = [o for o in objects if _EXTRUDER.match(o)]
    if not model and "defect_detection" in objects and "print_task_config" in objects and len(extruders) == 4:
        model = "u1"
    return model


def bed_area(settings: dict, volume: tuple | None) -> list[float] | None:
    """The bed for the object map, in the coordinates the object outlines use: x_min, y_min, x_max, y_max.

    The travel limits can be larger than the bed (the U1 drives 335 mm in Y for its tool changes, its bed is
    270 mm), so a known build volume wins; the travel limits are the fallback."""
    sx, sy = settings.get("stepper_x") or {}, settings.get("stepper_y") or {}
    if sx.get("position_max") is None or sy.get("position_max") is None:
        return None
    x0, y0 = max(0.0, float(sx.get("position_min", 0))), max(0.0, float(sy.get("position_min", 0)))
    if volume:
        return [x0, y0, x0 + float(volume[0]), y0 + float(volume[1])]
    return [x0, y0, float(sx["position_max"]), float(sy["position_max"])]


def firmware_tuple(version: str) -> tuple[int, ...]:
    """'2.0.0.205_20260914173503' → (2, 0, 0); '2.0.0-paxx12-24' → (2, 0, 0)."""
    core = (version or "").split("_")[0].split("-")[0]
    return tuple(int(n) for n in re.findall(r"\d+", core)[:3])


def skip_lock(model: str, firmware: str) -> str:
    """Why skipping objects is locked on this printer, or "" if it is not."""
    if model == "u1" and (U1_SKIP_FIXED_IN is None or firmware_tuple(firmware) < U1_SKIP_FIXED_IN):
        return tr_marked(U1_LOCKED)
    return ""


def _point(value) -> list[float] | None:
    try:
        x, y = value[0], value[1]
        return [round(float(x), 2), round(float(y), 2)]
    except (TypeError, ValueError, IndexError, KeyError):
        return None


def _base_name(name: str) -> str:
    match = _SLICER_NAME.match(name)
    return match.group("base").replace("_", " ").strip() if match else name


def map_objects(exclude: dict) -> list[PrintObject]:
    """Klipper's exclude_object status → objects; same names from the slicer are numbered in file order."""
    raw = [o for o in exclude.get("objects") or [] if isinstance(o, dict) and o.get("name")]
    skipped = {str(n).upper() for n in exclude.get("excluded_objects") or []}
    current = str(exclude.get("current_object") or "").upper()
    bases = [_base_name(str(o["name"])) for o in raw]
    counts, seen = Counter(bases), Counter()
    objects = []
    for obj, base in zip(raw, bases):
        name = str(obj["name"])
        seen[base] += 1
        polygon = [p for p in map(_point, obj.get("polygon") or []) if p]
        objects.append(PrintObject(id=name, name=f"{base} {seen[base]}" if counts[base] > 1 else base,
                                   center=_point(obj.get("center")), polygon=polygon if len(polygon) >= 3 else None,
                                   skipped=name.upper() in skipped, current=name.upper() == current))
    return objects


def extruder_index(name: str) -> int:
    m = _EXTRUDER.match(name)
    return int(m.group(1) or 0) if m else 0


def fan_label(fan_id: str, extruders: int) -> str:
    if fan_id == "fan":
        return tr("Part fan head {n}", n=1) if extruders > 1 else tr("Part fan")
    short = fan_id.split(" ", 1)[-1]
    m = _HEAD_FAN.match(short)
    if m:
        return tr("Part fan head {n}", n=int(m.group(1)) + 1)
    if _is_chamber(short):
        return tr("Chamber fan")
    return _pretty(short)


def fan_binding(settings: dict) -> dict[str, str]:
    """The part fan each head binds, from the `fan` option of its extruder section: on the Snapmaker U1
    (u1-klipper's extruder.py) ACTIVATE_EXTRUDER makes the active head's fan the printer's [fan], so `fan` and M106
    always mean the active head's part fan. Empty where no head binds [fan] (plain Klipper has no such option)."""
    binding = {name: str(sec["fan"]) for name, sec in settings.items()
               if _EXTRUDER.match(name) and isinstance(sec, dict) and sec.get("fan")}
    return binding if "fan" in binding.values() else {}


def build_fans(status: dict, extruders: list[str], active: str, binding: dict[str, str] | None = None) -> list[Fan]:
    """The fans of a Moonraker status: those AMPI can set, then the [heater_fan] sections (see heater_fans)."""
    return _settable_fans(status, extruders, active, binding) + heater_fans(status, len(extruders))


def heater_fans(status: dict, extruders: int) -> list[Fan]:
    """Klipper switches a [heater_fan] itself with its heater, so it is shown, not set. With a tachometer it reports
    its rpm (null without one); a fan named for the hotend (e0_nozzle_fan on the U1, hotend_fan) is watched by the
    monitor, because the firmware itself does not notice when it stops (u1-klipper's fan.py and heater_fan.py)."""
    fans = []
    for name, obj in sorted(status.items()):
        if not name.startswith("heater_fan ") or not isinstance(obj, dict):
            continue
        short = name.split(" ", 1)[1]
        rpm = obj.get("rpm")
        rpm = float(rpm) if isinstance(rpm, (int, float)) and math.isfinite(rpm) and rpm >= 0 else None
        hotend = bool(_HOTEND_FAN.search(short))
        head = _HEAD_SENSOR.match(short)
        if hotend and head and extruders > 1:
            label = tr("Hotend fan head {n}", n=int(head.group(1)) + 1)
        else:
            label = tr("Hotend fan") if hotend else _pretty(short)
        fans.append(Fan(name, label, obj.get("speed"), settable=False, rpm=rpm, hotend=hotend))
    return fans


def _settable_fans(status: dict, extruders: list[str], active: str, binding: dict[str, str] | None) -> list[Fan]:
    """[fan] and the fan_generic sections. With a binding (see fan_binding) [fan] is shown as the active head's part
    fan and that head's own fan_generic is left out: it is the same fan twice, and a set speed would show on both."""
    binding = binding if len(extruders) > 1 else None
    if not binding:
        fans = [Fan("fan", fan_label("fan", len(extruders)), status["fan"].get("speed"))] if "fan" in status else []
        return fans + [Fan(name, fan_label(name, len(extruders)), obj.get("speed"))
                       for name, obj in sorted(status.items()) if name.startswith("fan_generic ")]
    heads = {fan: extruder_index(name) + 1 for name, fan in binding.items()}
    ordered: list[tuple[int, Fan]] = []
    if "fan" in status:
        label = (tr("Part fan head {n} (active)", n=extruder_index(active) + 1) if active in binding
                 else tr("Part fan of the active head"))
        ordered.append((extruder_index(active) + 1 if active in binding else 0,
                        Fan("fan", label, status["fan"].get("speed"))))
    for name, obj in sorted(status.items()):
        if not name.startswith("fan_generic ") or name == binding.get(active):
            continue
        if name in heads:
            ordered.append((heads[name], Fan(name, tr("Part fan head {n}", n=heads[name]), obj.get("speed"))))
        else:
            ordered.append((len(extruders) + 1, Fan(name, fan_label(name, len(extruders)), obj.get("speed"))))
    return [fan for _, fan in sorted(ordered, key=lambda item: item[0])]


def estimate_remaining(progress: float | None, elapsed: float | None, slicer_total: float | None) -> float | None:
    """Combines the slicer estimate with an extrapolation from the progress so far."""
    if progress is None or elapsed is None:
        return None
    if progress >= 1:
        return 0.0
    from_file = elapsed / progress - elapsed if progress > 0.02 else None
    from_slicer = slicer_total * (1 - progress) if slicer_total else None
    if from_file is not None and from_slicer is not None:
        weight = min(1.0, max(0.0, (progress - 0.05) / 0.5))
        return from_slicer * (1 - weight) + from_file * weight
    return from_file if from_file is not None else from_slicer


def _rgb(value) -> str:
    text = str(value or "").strip().lstrip("#")
    return f"#{text[:6].upper()}" if re.fullmatch(r"[0-9A-Fa-f]{6,8}", text) else ""


# --- Multi-material units (Happy Hare v4 "mmu", AFC add-on) -------------------
def _hex(value) -> str:
    """A gate's or lane's colour as "#RRGGBB"; "" for a W3C colour name or anything that is not 6 hex digits."""
    text = str(value or "").strip().lstrip("#")
    return f"#{text.upper()}" if re.fullmatch(r"[0-9A-Fa-f]{6}", text) else ""


def _entry(value, index: int) -> str:
    items = value if isinstance(value, list) else []
    return str(items[index]).strip() if index < len(items) and items[index] is not None else ""


def _tool_number(command) -> int | None:
    """The T number of a tool command such as "T3" (also "t3" or ""), None for anything else."""
    match = re.fullmatch(r"\s*T(\d+)\s*", str(command or ""), re.IGNORECASE)
    return int(match.group(1)) if match else None


def hh_slots(mmu: dict) -> list[Filament]:
    """Happy Hare: one slot per gate. Gates are counted from 0, as Happy Hare and its screens do."""
    try:
        count = int(mmu.get("num_gates") or 0)
    except (TypeError, ValueError):
        return []
    status = mmu.get("gate_status") or []
    loaded_gate = mmu.get("gate")               # the gate in the nozzle; -1 unknown, -2 bypass
    loaded = mmu.get("filament") == "Loaded"
    slots = []
    for i in range(max(0, count)):
        state = status[i] if i < len(status) else -1
        present = {0: False, 1: True, 2: True}.get(state) if isinstance(state, (int, float)) else None
        slots.append(Filament(
            slot=f"gate{i}", label=tr("Gate {n}", n=i), material=_entry(mmu.get("gate_material"), i),
            color=_hex(_entry(mmu.get("gate_color"), i)), vendor=_entry(mmu.get("gate_vendor"), i),
            present=present, loaded=loaded and loaded_gate == i))
    return slots


def afc_lanes(status: dict) -> dict[str, dict]:
    """The AFC lanes of the status: name → lane status. AFC_lane and AFC_stepper report the same lane; a lane that has
    not connected yet reports {}."""
    lanes: dict[str, dict] = {}
    for obj_name, obj in status.items():
        if obj_name.startswith(("AFC_lane ", "AFC_stepper ")) and isinstance(obj, dict) and obj.get("name"):
            lanes.setdefault(obj_name.split(" ", 1)[1], obj)       # an empty status ({}) is filled in below
    for lane in (status.get("AFC") or {}).get("lanes") or []:       # listed, maybe not reported yet
        lanes.setdefault(str(lane), {})
    for name, lane in lanes.items():
        if not lane:                    # the stepper object may still be empty while the lane object is not
            lane = next((obj for obj in (status.get(f"AFC_lane {name}"), status.get(f"AFC_stepper {name}"))
                         if isinstance(obj, dict) and obj), {})
            lanes[name] = lane
    return lanes


def lane_tools(lane: dict) -> list[int]:
    """The tools of a lane: its map ("T0"), else its current_map; one lane can hold several T commands."""
    commands = lane.get("map") if isinstance(lane.get("map"), list) else [lane.get("current_map")]
    return sorted({n for n in map(_tool_number, commands) if n is not None})


def lane_slots(lanes: dict[str, dict], current_load) -> list[Filament]:
    """AFC: one slot per lane."""
    slots = []
    for name, lane in lanes.items():
        if not lane:                                         # not connected: empty status
            continue
        tools = lane_tools(lane)
        colors = color_list(lane.get("multi_color_hexes") or [])
        mode = str(lane.get("color_mode") or "")
        kind = "gradient" if mode == "gradient" else "multi" if mode == "coaxial" else ""
        single = _hex(lane.get("color"))
        color = single or (colors[0] if colors else "")      # the lane's own colour, else the first of several
        slots.append(Filament(
            slot=f"lane:{name}", label=" · ".join([name] + [f"T{n}" for n in tools]),
            material=str(lane.get("material") or ""), color=color,
            colors=colors, color_type=color_type(kind, len(colors)) if len(colors) > 1 else "single",
            vendor=str(lane.get("spool_vendor") or ""),
            present=bool(lane.get("prep") or lane.get("load") or lane.get("tool_loaded")),
            loaded=bool(lane.get("tool_loaded")) or (current_load is not None and current_load == name)))
    return slots


def mmu_slots(status: dict) -> list[Filament]:
    """The slots of a Klipper multi-material unit (Happy Hare v4 or AFC), [] without one."""
    lanes = afc_lanes(status)
    if lanes:
        return lane_slots(lanes, (status.get("AFC") or {}).get("current_load"))
    mmu = status.get("mmu")
    return hh_slots(mmu) if isinstance(mmu, dict) else []


def mmu_tools(status: dict) -> dict[int, str]:
    """Which slot each slicer tool prints from, {tool: slot}; {} without a multi-material unit."""
    lanes = afc_lanes(status)
    if lanes:
        slots: dict[int, str] = {}
        for name, lane in lanes.items():
            for tool in lane_tools(lane):
                slots[tool] = f"lane:{name}"
        return slots
    mmu = status.get("mmu")
    if not isinstance(mmu, dict) or not (mmu.get("num_gates") or 0):
        return {}
    return {tool: f"gate{gate}" for tool, gate in enumerate(mmu.get("ttg_map") or [])
            if isinstance(gate, int) and gate >= 0}


# --- Entering the filament of a gate or lane ------------------------------------
# The values go into a G-code script, so only known words get there: a material of AMPI's list, a colour as six hex
# digits (without "#", which starts a comment for Klipper), a gate number or a lane name of a slot in the state.
# Happy Hare: MMU_GATE_MAP (extras/mmu/commands/mmu_gate_map.py); AFC: SET_MATERIAL, SET_COLOR (extras/AFC_spool.py).
MMU_MATERIALS = [m["name"] for m in DEFAULT_MATERIALS]
MMU_READ_BACK_S = 3.0                    # Happy Hare reports a changed gate within 250 ms
GATE_SLOT = re.compile(r"gate(\d+)")
_LANE_NAME = re.compile(r"[A-Za-z0-9_-]+")
_HEX6 = re.compile(r"#[0-9A-F]{6}")


def mmu_writable(status: dict) -> bool:
    """Whether AMPI may enter a gate's or lane's filament: AFC lanes always; Happy Hare not while it is disabled or in
    Spoolman "pull" mode, where it refuses with only a "!!" line and Klipper still answers ok."""
    if afc_lanes(status):
        return True
    mmu = status.get("mmu")
    if not isinstance(mmu, dict) or not (mmu.get("num_gates") or 0):
        return False
    return mmu.get("enabled") is not False and str(mmu.get("spoolman_support") or "").lower() != "pull"


def mmu_slot_options() -> dict:
    """Materials and colours for a gate or lane: AMPI's materials and any colour."""
    return {"materials": list(MMU_MATERIALS), "any_color": True,
            "colors": [{"name": tr_marked(name), "hex": code} for name, code in SLOT_COLORS],
            "note": tr("The unit stores material and colour itself. A gate or lane with a Spoolman spool gets that "
                       "spool's values back at the next sync.")}


def mmu_slot_suggestion(material: str, color: str) -> tuple[str, str]:
    """A spool's material and colour as a gate or lane takes them ("" where nothing fits for sure)."""
    profile = find_profile([{"name": name} for name in MMU_MATERIALS], material)
    color = str(color or "").upper()
    return (profile["name"] if profile else ""), (color if _HEX6.fullmatch(color) else "")


def check_mmu_slot(state: PrinterState, slot: str, material: str, color: str) -> tuple[str, str, str, str]:
    """(slot label, material, colour, colour name) a gate or lane takes, or PrinterError."""
    filament = next((f for f in state.filaments if f.slot == str(slot)), None)
    name = filament.slot if filament else ""
    if not (GATE_SLOT.fullmatch(name) or (name.startswith("lane:") and _LANE_NAME.fullmatch(name[5:]))):
        raise PrinterError(tr("{name} has no slot “{slot}”.", name=state.name, slot=slot))
    if material not in MMU_MATERIALS:
        raise PrinterError(tr("The printer only knows these materials: {materials}",
                              materials=", ".join(MMU_MATERIALS)))
    color = str(color or "").upper()
    if not _HEX6.fullmatch(color):
        raise PrinterError(tr("Choose a colour as #RRGGBB."))
    return filament.label, material, color, farbname(color) or color


def mmu_slot_script(status: dict, slot: str, material: str, color: str) -> str:
    """The G-code that enters a gate's or lane's filament (values checked by check_mmu_slot)."""
    word, digits = material.upper(), color[1:]
    if slot.startswith("lane:"):
        lane = slot[5:]
        return f'SET_MATERIAL LANE={lane} MATERIAL="{word}"\nSET_COLOR LANE={lane} COLOR={digits}'
    gate = int(GATE_SLOT.fullmatch(slot).group(1))
    temps = (status.get("mmu") or {}).get("gate_temperature")
    temp = temps[gate] if isinstance(temps, list) and gate < len(temps) else None
    # a real gate temperature only (not "Infinity" from the JSON, not a string)
    keep = (f" TEMP={int(temp)}" if isinstance(temp, (int, float)) and not isinstance(temp, bool)
            and 0 < temp < 1000 else "")
    return f'MMU_GATE_MAP GATE={gate} MATERIAL="{word}" COLOR={digits.lower()}{keep} QUIET=1'


def build_state(state: PrinterState, status: dict, meta: dict | None = None,
                binding: dict[str, str] | None = None, filament_diameter: float | None = None,
                kinematics=None) -> None:
    """Maps the Moonraker object status onto the common model (labels in the current language). binding:
    the part fan of each head, where the active head's fan is the printer's [fan] (see fan_binding())."""
    meta = meta or {}
    webhooks = status.get("webhooks") or {}
    stats = status.get("print_stats") or {}
    state.online = True

    if webhooks.get("state") and webhooks["state"] != "ready":
        state.status = "error" if webhooks["state"] in ("error", "shutdown") else "busy"
        state.message = webhooks.get("state_message", "") or ""
    else:
        mapped = {"standby": "standby", "printing": "printing", "paused": "paused", "complete": "complete",
                  "cancelled": "cancelled", "error": "error"}.get(stats.get("state", "standby"), "standby")
        if mapped == "printing" and (status.get("pause_resume") or {}).get("is_paused"):
            mapped = "paused"
        state.status = mapped
        state.message = stats.get("message", "") or ""
    state.error = state.message if state.status == "error" else ""

    state.filename = stats.get("filename") or ""
    elapsed = stats.get("print_duration")
    state.elapsed_s = float(elapsed) if elapsed is not None and state.filename else None
    progress = (status.get("display_status") or {}).get("progress") or \
        (status.get("virtual_sdcard") or {}).get("progress")
    if state.status in ACTIVE:
        state.progress = float(progress or 0.0)
        state.remaining_s = estimate_remaining(state.progress, state.elapsed_s, meta.get("estimated_time"))
    elif state.status == "complete":
        state.progress, state.remaining_s = 1.0, 0.0
    else:
        state.progress, state.remaining_s = None, None
    info = stats.get("info") or {}
    state.layer = info.get("current_layer")
    state.total_layers = info.get("total_layer") or meta.get("layer_count")
    used = stats.get("filament_used")
    state.filament_used_mm = float(used) if used is not None and state.filename else None

    extruders = sorted((k for k in status if _EXTRUDER.match(k)), key=extruder_index)
    heaters: list[Heater] = []
    for name in extruders:
        obj = status[name]
        label = tr("Head {n}", n=extruder_index(name) + 1) if len(extruders) > 1 else tr("Nozzle")
        heaters.append(Heater(name, label, "nozzle", obj.get("temperature"), obj.get("target")))
    if "heater_bed" in status:
        bed = status["heater_bed"]
        heaters.append(Heater("heater_bed", tr("Bed"), "bed", bed.get("temperature"), bed.get("target")))
    chamber_heater = False
    for name, obj in status.items():
        if name.startswith("heater_generic ") and _is_chamber(name):
            heaters.append(Heater(name, tr("Chamber"), "chamber", obj.get("temperature"), obj.get("target")))
            chamber_heater = True
    if not chamber_heater:
        for name, obj in status.items():
            if name.startswith("temperature_sensor ") and _is_chamber(name):
                heaters.append(Heater(name, tr("Chamber"), "chamber", obj.get("temperature"), None, settable=False))
                break
    state.heaters = heaters
    state.sensors = free_sensors(status, {h.id for h in heaters},
                                 any(h.kind == "chamber" for h in heaters))

    active = (status.get("toolhead") or {}).get("extruder") or ""
    state.fans = build_fans(status, extruders, active, binding)
    state.active_tool = next((h.label for h in heaters if h.id == active), "") if len(extruders) > 1 else ""

    sensors = {name.split(" ", 1)[1]: obj for name, obj in status.items()
               if name.startswith(("filament_switch_sensor ", "filament_motion_sensor "))}
    filaments: list[Filament] = []
    task = status.get("print_task_config") or {}
    types = task.get("filament_type") or []
    if types:
        colors = task.get("filament_color_rgba") or []
        vendors = task.get("filament_vendor") or []
        subs = task.get("filament_sub_type") or []
        exists = task.get("filament_exist") or []
        ranges = rfid_ranges(status.get("filament_detect"))
        for i, typ in enumerate(types):
            present = exists[i] if i < len(exists) else None
            sensor = next((o for n, o in sensors.items() if (m := _HEAD_SENSOR.match(n)) and int(m.group(1)) == i),
                          None)
            if sensor is not None and sensor.get("enabled", True):
                present = bool(sensor.get("filament_detected"))
            sub = subs[i] if i < len(subs) else ""
            low, high = ranges.get(i, (None, None))
            filaments.append(Filament(
                slot=str(i), label=tr("Head {n}", n=i + 1), material=f"{typ} {sub}".strip(),
                color=_rgb(colors[i] if i < len(colors) else ""),
                vendor=vendors[i] if i < len(vendors) else "", present=present, nozzle_min=low, nozzle_max=high))
    else:
        for name, obj in sensors.items():
            filaments.append(Filament(slot=name, label=_pretty(name), present=bool(obj.get("filament_detected"))))
    state.filaments = filaments     # a Klipper MMU (Happy Hare, AFC) shows its gates or lanes instead, see _apply

    toolhead = status.get("toolhead") or {}
    position = toolhead.get("position") or []
    state.motion = can_move(kinematics)
    state.position = [round(float(v), 2) for v in position[:3]] if len(position) >= 3 else None
    state.homed = str(toolhead.get("homed_axes") or "")
    factor = (status.get("gcode_move") or {}).get("speed_factor")
    state.speed_factor = float(factor) if factor is not None else None
    state.speed_level = speed_level_for(state.speed_factor)
    light = light_object(status)
    state.light = light_on(status[light]) if light else None

    exceptions = (status.get("exception_manager") or {}).get("exceptions") or []
    state.alerts = [exception_alert(e) for e in exceptions if isinstance(e, dict)]
    state.alerts += feed_alerts(status, state.alerts)
    power = power_loss_alert(status)
    if power:
        state.alerts.insert(0, power)
        if state.status == "error":              # instead of Klipper's "mcu: Power loss triggered"
            state.message = state.error = power.text
    state.purifier = purifier_summary(status.get("purifier"))
    state.detection = detection_flags(status)
    # Klipper keeps the objects of the last print after it ended; they only matter while one runs
    exclude = status.get("exclude_object")
    state.objects = map_objects(exclude) if isinstance(exclude, dict) and state.status in ACTIVE else []
    state.bed_mesh = mesh_summary(status.get("bed_mesh"))
    state.flow_mm3s = volumetric_flow(status, filament_diameter)
    state.mcus = mcu_summaries(status)


def mesh_summary(obj) -> dict | None:
    """The bed mesh Klipper has loaded, in short: the range between its highest and lowest probed point (how flat
    the bed is), its profile and the number of points. None without a loaded mesh (probed_matrix is [[]] then)."""
    if not isinstance(obj, dict):
        return None
    values = []
    for row in obj.get("probed_matrix") or []:
        for v in row if isinstance(row, list) else []:
            try:
                v = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(v):
                values.append(v)
    if len(values) < 4:
        return None
    return {"range_mm": round(max(values) - min(values), 3), "profile": str(obj.get("profile_name") or ""),
            "points": len(values)}


def volumetric_flow(status: dict, diameter: float | None = None) -> float | None:
    """The volume of filament the active head extrudes right now, in mm³/s: motion_report's live extruder speed
    (filament length per second) times the filament's cross section. Retractions count as 0. None if the printer
    does not report it."""
    report = status.get("motion_report")
    if not isinstance(report, dict) or "live_extruder_velocity" not in report:
        return None
    try:
        speed = float(report["live_extruder_velocity"])
    except (TypeError, ValueError):
        return None
    if not math.isfinite(speed):
        return None
    d = diameter if diameter and 1.0 <= diameter <= 3.5 else 1.75
    return round(max(0.0, speed) * math.pi * (d / 2) ** 2, 1)


def host_summary(stats) -> dict | None:
    """The printer's computer from Moonraker's notify_proc_stat_update: CPU temperature (°C) and free memory (%)."""
    if not isinstance(stats, dict):
        return None
    temp = stats.get("cpu_temp")
    temp = round(float(temp)) if isinstance(temp, (int, float)) and math.isfinite(temp) and 0 < temp < 150 else None
    memory = stats.get("system_memory") if isinstance(stats.get("system_memory"), dict) else {}
    total, free = memory.get("total"), memory.get("available")
    mem = (round(100 * float(free) / float(total)) if isinstance(total, (int, float)) and total > 0
           and isinstance(free, (int, float)) and 0 <= free <= total else None)
    return None if temp is None and mem is None else {"cpu_temp": temp, "mem_free_pct": mem}


def host_changed(old: dict | None, new: dict | None) -> bool:
    """True if the host stats differ enough to be sent again (a degree up and down every second is not news)."""
    if (old is None) != (new is None):
        return True
    if old is None:
        return False
    for key, step in (("cpu_temp", HOST_TEMP_STEP), ("mem_free_pct", HOST_MEM_STEP)):
        a, b = old.get(key), new.get(key)
        if (a is None) != (b is None) or (a is not None and abs(a - b) >= step):
            return True
    return False


def u1_flow_targets(status: dict) -> list[dict]:
    """The heads a Snapmaker U1 can flow-calibrate now: filament type set (not "NONE" or empty: FLOW_CALIBRATE
    refuses it without FORCE) and the head's runout sensor (filament_motion_sensor e<n>_filament) not reporting no
    filament. Labels as build_state names the heads."""
    task = status.get("print_task_config") or {}
    types = task.get("filament_type") or []
    targets: list[dict] = []
    for i in range(U1_HEADS):
        if i >= len(types) or str(types[i] or "").strip().upper() in ("", "NONE"):
            continue
        sensor = status.get(f"filament_motion_sensor e{i}_filament") or {}
        if sensor.get("enabled") is not False and sensor.get("filament_detected") is False:
            continue          # the firmware refuses a head whose enabled sensor reports no filament
        targets.append({"id": f"extruder{i}" if i else "extruder", "label": tr("Head {n}", n=i + 1)})
    return targets


def u1_flow_head(status: dict) -> int | None:
    """The head (0–3) a flow calibration runs on according to machine_state_manager, None if none or unknown."""
    state = status.get("machine_state_manager")
    if not isinstance(state, dict):
        return None
    return U1_FLOW_STATES.get(state.get("action_code")) if state.get("main_state") == U1_FLOW_STATE else None


def u1_machine_state(status: dict) -> int | None:
    """machine_state_manager's main_state (0 idle, 4 flow calibration …), None without the object."""
    state = status.get("machine_state_manager")
    return state.get("main_state") if isinstance(state, dict) else None


def u1_flow_outcome(lines: list[str]) -> tuple[bool | None, float | None, str]:
    """What the firmware said at the end of a FLOW_CALIBRATE run: (ok, k, reason). ok is None when none of its closing
    messages is among the lines; an out-of-range measurement is no success although the printer then keeps the
    material's default K."""
    for line in reversed(lines):
        if found := FLOW_GOT.search(line):
            return True, float(found.group(1)), ""
        if found := FLOW_DEFAULT.search(line):
            return False, float(found.group(1)), tr("The measured value was out of range; the printer now uses the "
                                                    "default of the material.")
        if found := FLOW_ABORT.search(line):
            reason = found.group(1).strip()
            return False, None, tr("The printer stopped the measurement ({reason}).",
                                   reason=tr_marked(FLOW_REASONS[reason]) if reason in FLOW_REASONS else reason or "?")
        if FLOW_SKIPPED.search(line):
            return False, None, tr("The printer did not measure because it is printing.")
    return None, None, ""


def http_time(value: str | None) -> float | None:
    """Epoch seconds of an HTTP date header (Date, Last-Modified), None if missing or unreadable."""
    try:
        return parsedate_to_datetime(value).timestamp() if value else None
    except (TypeError, ValueError):
        return None


class Shot(NamedTuple):
    body: bytes
    content_type: str
    taken: float | None       # Last-Modified of the image, if the camera tells
    age: float | None         # seconds between taking and serving, both by the printer's clock

    @property
    def live(self) -> bool:
        return self.age is not None and self.age <= CAMERA_FRESH_S


class MoonrakerPrinter(PrinterDriver):
    kind = "moonraker"

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        host, port = cfg["host"], int(cfg.get("port") or 80)
        netloc = host if port == 80 else f"{host}:{port}"
        self.base = f"http://{netloc}"
        self.ws_url = f"ws://{netloc}/websocket"
        self._session: aiohttp.ClientSession | None = None
        self._status: dict = {}
        self._meta: dict = {}
        self._meta_file: str | None = None
        self._camera_url: str | None = None
        self._machine: dict = {}
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._calls: dict[int, asyncio.Future] = {}
        self._call_id = 100
        self._monitor_camera = False      # camera = U1 monitor.jpg that has to be woken
        self._stream_url: str | None = None       # MJPEG stream of the webcam whose snapshot is used
        self._target_fps: float | None = None     # that webcam's own frame rate
        self._camera_owned = False        # AMPI woke the camera, so AMPI puts it back to sleep
        self._woken_at = float("-inf")
        self._sleep_task: asyncio.Task | None = None
        self._idle_restore: float | None = None    # configured idle_timeout while a preheat extends it
        self._idle_seen_active = False
        self._flow_task: asyncio.Task | None = None   # U1 flow calibration AMPI started (ADR 0004)
        self._flow_run: dict | None = None            # its kind, target, labels, since, head, the printer's responses
        self._flow_result: dict | None = None         # the last outcome
        self._flow_seen: dict | None = None           # a flow calibration started at the printer: head, first seen
        self._flow_ended: int | None = None           # head of AMPI's run that ended while the printer still says 4
        self._commands_task: asyncio.Task | None = None
        self._commands_retry_at = 0.0
        self._totals: dict | None = None              # Moonraker's job history totals (/server/history/totals)
        self._totals_task: asyncio.Task | None = None
        self._job_state = ""                          # print_stats.state of the last report, to see a print end
        self._term = MoonrakerTerminal(self)        # manual terminal: shared ownership lock, attribution, store
        self._klippy_restarted = False              # _listen saw klippy disconnected/shutdown (R5)

    @property
    def _headers(self) -> dict:
        key = self.cfg.get("api_key")
        return {"X-Api-Key": key} if key else {}

    def _camera_headers(self, url: str) -> dict:
        """The API key only for a camera on the printer's own host: a camera elsewhere never needs it, and an
        address typed in (or proposed by the assistant) must not carry it to another device."""
        try:
            same = (urlsplit(url).hostname or "").lower() == (urlsplit(self.base).hostname or "").lower()
        except ValueError:
            same = False
        return self._headers if same else {}

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15),
                                                  headers={"User-Agent": f"AMPI/{__version__}"})
        return self._session

    async def stop(self) -> None:
        if self._sleep_task:
            self._sleep_task.cancel()
        if self._commands_task:
            self._commands_task.cancel()
        if self._totals_task:
            self._totals_task.cancel()
        task, self._flow_task = self._flow_task, None
        if task:              # only AMPI's wait ends: the printer finishes the calibration on its own
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self._flow_run is not None:
            self._flow_run = None
            self.state.calibration = None
        await self._release_camera(timeout=2.0)
        await super().stop()

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        session = await self._ensure_session()
        async with session.request(method, self.base + path, headers=self._headers, **kwargs) as resp:
            try:
                data = await resp.json(content_type=None)
            except Exception:
                data = {}
            if resp.status >= 400:
                err = (data or {}).get("error") or {}
                message = err.get("message") if isinstance(err, dict) else str(err)
                raise PrinterError(tr("Printer reported error {status}: {detail}", status=resp.status,
                                      detail=message or resp.reason))
            return data or {}

    # --- Connection ---------------------------------------------------
    async def run(self) -> None:
        await self._ensure_session()
        while True:
            await self._wait_klippy_ready()
            objects = (await self._request("GET", "/printer/objects/list"))["result"]["objects"]
            self._term.set_macros_from_objects(objects)   # gcode_macro names for the terminal (ADR 0010 S1)
            await self._read_machine(objects)
            await self._load_totals()
            await self._detect_camera()
            if not await self._subscribe(select_objects(objects)):
                return
            self._klippy_restarted = True   # _listen ended on klippy disconnected/shutdown: new generation (R5)

    async def _read_machine(self, objects: list[str]) -> None:
        """Model, build volume and nozzle size for the G-code check (once per connection)."""
        machine: dict = {"model": detect_model(objects, self.cfg.get("model", ""))}
        model = machine["model"]
        try:
            data = await self._request("GET", "/printer/objects/query?configfile=settings")
            settings = data["result"]["status"]["configfile"]["settings"]
            # first, so that a malformed value further down cannot lose a present "none"
            machine["kinematics"] = str((settings.get("printer") or {}).get("kinematics") or "")
            nozzle = (settings.get("extruder") or {}).get("nozzle_diameter")
            machine["nozzle_diameter"] = float(nozzle) if nozzle else None
            filament = (settings.get("extruder") or {}).get("filament_diameter")
            machine["filament_diameter"] = float(filament) if filament else None
            limits = []
            for axis in ("stepper_x", "stepper_y", "stepper_z"):
                sec = settings.get(axis) or {}
                limits.append(float(sec.get("position_max", 0)) - max(0.0, float(sec.get("position_min", 0))))
            machine["travel"] = limits if all(limits) else None
            machine["bed"] = bed_area(settings, model_info(model)[0])
            machine["heater_max"] = {name: float(sec["max_temp"]) for name, sec in settings.items()
                                     if isinstance(sec, dict) and sec.get("max_temp") is not None
                                     and (name == "heater_bed" or _EXTRUDER.match(name)
                                          or name.startswith("heater_generic "))}
            machine["idle_timeout"] = float((settings.get("idle_timeout") or {}).get("timeout") or 0) or None
            machine["fan_binding"] = fan_binding(settings)
        except Exception as exc:
            log.debug("Machine data not readable: %s", exc)
        try:            # firmware version, e.g. for the U1's object skipping lock
            info = (await self._request("GET", "/printer/info")).get("result") or {}
            machine["firmware"] = str(info.get("software_version") or "")
        except Exception as exc:
            log.debug("Printer info not readable: %s", exc)
        volume, _open = model_info(model)
        machine["volume"] = list(volume) if volume else machine.get("travel")
        try:            # G-code commands of the printer, e.g. FLOW_CALIBRATE on the U1 (read once per connection)
            data = await self._request("GET", "/printer/objects/query?gcode=commands")
            commands = data["result"]["status"]["gcode"]["commands"]
            machine["commands"] = list(commands) if isinstance(commands, dict) else []
        except Exception as exc:
            log.debug("G-code commands not readable: %s", exc)
            machine["commands"] = None            # asked again later (_flow_offered)
            self._commands_retry_at = time.time() + COMMANDS_RETRY_S
        self._machine = machine

    async def _load_totals(self, delay: float = 0.0) -> None:
        """Print time and filament of all jobs in Moonraker's history (component [history], on by default), shown
        as the printer's own counters like FlashForge's. They count from the first job in the history, which
        Moonraker keeps until it is cleared. Without the component, or with odd values, nothing is shown."""
        if delay:
            await asyncio.sleep(delay)
        try:
            data = (await self._request("GET", "/server/history/totals")).get("result") or {}
            job = data.get("job_totals") or {}
            seconds, millimetres = float(job["total_print_time"]), float(job["total_filament_used"])
        except Exception as exc:
            log.debug("History totals not readable: %s", exc)
            return
        if not (math.isfinite(seconds) and math.isfinite(millimetres)) or seconds < 0 or millimetres < 0:
            return
        self._totals = {"filament_m": round(millimetres / 1000, 1), "print_h": round(seconds / 3600, 1)}
        self.state.totals = self._totals
        self.publish()

    def _watch_job_end(self) -> None:
        """Reads the totals again once a print has ended (Moonraker adds the job a moment after the state change)."""
        job_state = str((self._status.get("print_stats") or {}).get("state") or "")
        ended = self._job_state in ("printing", "paused") and job_state not in ("printing", "paused")
        self._job_state = job_state
        if not ended or (self._totals_task is not None and not self._totals_task.done()):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:            # a state applied outside the event loop (tests): the next connect reads them
            return
        self._totals_task = loop.create_task(self._load_totals(TOTALS_DELAY_S))

    async def _wait_klippy_ready(self) -> None:
        saw_shutdown = False
        while True:
            info = (await self._request("GET", "/server/info")).get("result", {})
            if info.get("klippy_state") == "ready":
                # F4/R5 (ADR 0010 section 1 / D7, "new generation"): quarantine clears only
                # on evidence Klippy actually restarted -- a shutdown poll, or _listen's
                # klippy disconnected/shutdown notify (the flag run() sets afterwards).
                # A bare disconnected poll is link state (the process may be alive and
                # still executing) and a WebSocket flap to an already-ready Klippy proves
                # nothing; both keep the quarantine (fail-safe).
                if saw_shutdown or self._klippy_restarted:
                    self._term.clear_quarantine()
                self._klippy_restarted = False
                return
            if info.get("klippy_state") == "shutdown":
                saw_shutdown = True
            self.state.online = True
            self.state.status = "error" if info.get("klippy_state") in ("error", "shutdown") else "busy"
            self.state.message = f"Klipper: {info.get('klippy_state', tr('unknown'))}"
            self.publish()
            await asyncio.sleep(5)

    async def _subscribe(self, objects: list[str]) -> bool:
        """Subscribes to the object status. True = Klipper is restarting, False = connection closed."""
        session = await self._ensure_session()
        async with session.ws_connect(self.ws_url, headers=self._headers, heartbeat=30) as ws:
            self._ws = ws
            try:
                return await self._listen(ws, objects)
            finally:
                self._ws = None

    async def _listen(self, ws: aiohttp.ClientWebSocketResponse, objects: list[str]) -> bool:
        await ws.send_json({"jsonrpc": "2.0", "method": "printer.objects.subscribe",
                            "params": {"objects": {o: subscribe_fields(o) for o in objects}}, "id": 1})
        async for msg in ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
                continue
            data = msg.json()
            call = self._calls.get(data.get("id"))
            if call is not None:                     # answer to one of AMPI's own calls (_call)
                if not call.done():
                    error = data.get("error")
                    if error:
                        call.set_exception(PrinterError(str(error.get("message") if isinstance(error, dict) else error)))
                    else:
                        call.set_result(data.get("result"))
                continue
            if data.get("id") == 1:
                if "error" in data:
                    raise PrinterError(str(data["error"]))
                self._status = data["result"]["status"]
                self._apply()
                continue
            method = data.get("method")
            if method == "notify_status_update":
                for obj, values in (data.get("params") or [{}])[0].items():
                    values = values if isinstance(values, dict) else {}
                    _merge(self._status.setdefault(obj, {}), values)
                self._apply()
            elif method == "notify_gcode_response":
                self._term.on_gcode_response(data.get("params") or [])   # window owner or unattributed (D6)
            elif method == "notify_proc_stat_update":      # Moonraker sends it every second, unasked
                host = host_summary((data.get("params") or [None])[0])
                if host_changed(self.state.host, host):
                    self.state.host = host
                    self.publish()
            elif method in ("notify_klippy_disconnected", "notify_klippy_shutdown"):
                self.state.status = "busy"
                self.state.message = tr("Klipper is restarting")
                self.publish()
                return True
        return False

    async def _call(self, method: str, params: dict | None = None, timeout: float = 5.0):
        """A JSON-RPC call over the open WebSocket, for methods Moonraker does not offer over HTTP."""
        ws = self._ws
        if ws is None or ws.closed:
            raise ConnectionError("WebSocket not connected")
        self._call_id += 1
        call_id = self._call_id
        future = asyncio.get_running_loop().create_future()
        self._calls[call_id] = future
        try:
            await ws.send_json({"jsonrpc": "2.0", "method": method, "params": params or {}, "id": call_id})
            return await asyncio.wait_for(future, timeout)
        finally:
            self._calls.pop(call_id, None)

    def refresh(self) -> None:
        if self._status:
            self._apply()

    def tool_slots(self) -> dict[int, str]:
        """The slot each slicer tool prints from now: a Happy Hare gate (ttg_map) or an AFC lane (map)."""
        return mmu_tools(self._status)

    def _apply(self) -> None:
        filename = (self._status.get("print_stats") or {}).get("filename") or ""
        if filename != self._meta_file:
            self._meta_file = filename
            self._meta = {}
            if filename:
                asyncio.get_running_loop().create_task(self._load_metadata(filename))
        build_state(self.state, self._status, self._meta, self._machine.get("fan_binding"),
                    self._machine.get("filament_diameter"), kinematics=self._machine.get("kinematics"))
        # A Klipper multi-material unit (Happy Hare, AFC) has gates or lanes instead of head sensors; the U1's own
        # filament table stays as it is.
        slots = mmu_slots(self._status)
        if slots and "print_task_config" not in self._status:
            self.state.filaments = slots
        self.state.can_set_slots = (bool(slots) and "print_task_config" not in self._status
                                    and mmu_writable(self._status))
        limits = self._machine.get("heater_max") or {}
        for heater in self.state.heaters:
            heater.max_temp = limits.get(heater.id)
        self._check_idle_restore()
        self.state.camera = bool(self._camera_url)
        self.state.model = self._machine.get("model", "")
        self.state.build_volume = self._machine.get("volume")
        self.state.nozzle_diameter = self._machine.get("nozzle_diameter")
        self.state.bed = self._machine.get("bed")
        lock = skip_lock(self.state.model, self._machine.get("firmware", ""))
        configured = "exclude_object" in self._status
        self.state.skip_supported = configured and not lock
        self.state.skip_note = lock or ("" if configured else tr_marked(NO_EXCLUDE))
        self.state.can_upload = True                  # Moonraker's file upload; a head assignment only on the U1
        self.state.can_flow_cali = self.is_u1         # start_local_print's FLOW_CALIBRATE (see start_print)
        self.state.can_emergency_stop = True          # /printer/emergency_stop (M112), /printer/firmware_restart
        self.state.totals = self._totals
        self._watch_job_end()
        self._apply_calibration()
        self.publish()

    # --- Calibrations (ADR 0004): Snapmaker U1 flow calibration ------------------------------------------------
    def _flow_offered(self) -> bool:
        """The U1 offers flow calibration when FLOW_CALIBRATE is a known command (gcode.commands, read once per
        connection and asked again a minute later when that failed)."""
        if not self.is_u1:
            return False
        commands = self._machine.get("commands")
        if commands is None:
            if "commands" in self._machine:        # the query failed: not known yet
                self._retry_commands()
            return False
        return "FLOW_CALIBRATE" in commands

    def _retry_commands(self) -> None:
        now = time.time()
        if now < self._commands_retry_at or (self._commands_task is not None and not self._commands_task.done()):
            return
        self._commands_retry_at = now + COMMANDS_RETRY_S
        try:
            self._commands_task = asyncio.get_running_loop().create_task(self._load_commands())
        except RuntimeError:          # no event loop: a state built outside the driver's run
            pass

    async def _load_commands(self) -> None:
        try:
            data = await self._request("GET", "/printer/objects/query?gcode=commands")
            commands = data["result"]["status"]["gcode"]["commands"]
        except Exception as exc:
            log.debug("G-code commands not readable: %s", exc)
            return
        self._machine["commands"] = list(commands) if isinstance(commands, dict) else []
        self._apply()

    def _flow_head(self, target: str) -> int | None:
        """The head number (0–3) a target names: "extruder", "extruder1".."extruder3"."""
        name = str(target or "")
        if _EXTRUDER.match(name):
            index = extruder_index(name)
            return index if index < U1_HEADS else None
        return None

    def _flow_ready(self) -> bool:
        """Ready for a flow calibration: no print, and the printer runs no routine of its own (main_state idle)."""
        return (self.state.online and self.state.status in CALIBRATION_READY
                and u1_machine_state(self._status) in (None, 0))

    def _apply_calibration(self) -> None:
        """The U1's calibration offer, the run in progress and the last result (ADR 0004): build_state knows none."""
        self.state.calibration_result = self._flow_result
        main = u1_machine_state(self._status)
        printed = u1_flow_head(self._status)
        if main != U1_FLOW_STATE:
            self._flow_ended = self._flow_seen = None
        run = self._flow_run
        if run is not None:
            if main == U1_FLOW_STATE:
                run["seen"] = True
            if printed == run["head"]:
                text = tr("Measuring pressure advance of {head}", head=run["target_label"])
            elif main == U1_FLOW_STATE:
                text = tr("Calibrating the flow dynamics …")
            elif run.get("seen"):
                text = tr("Finishing the calibration …")
            else:
                text = tr("Switching to {head} …", head=run["target_label"])
            self.state.calibration = self._calibration_entry(run, text)
        elif printed is not None and printed != self._flow_ended:
            # started at the printer's display: shown from the moment AMPI first saw it
            if not self._flow_seen or self._flow_seen["head"] != printed:
                self._flow_seen = {"head": printed, "since": time.time()}
            label = tr("Head {n}", n=printed + 1)
            target = f"extruder{printed}" if printed else "extruder"
            self.state.calibration = {"kind": "flow_dynamics", "target": target, "target_label": label, "label": calibration_label("flow_dynamics"),
                                      "since": self._flow_seen["since"],
                                      "text": tr("Measuring pressure advance of {head}", head=label)}
        else:
            self.state.calibration = None
        self.state.calibrations = (self._flow_calibrations()
                                   if run is None and self.state.calibration is None and self._flow_ready() else [])

    def _calibration_entry(self, run: dict, text: str) -> dict:
        return {"kind": run["kind"], "target": run["target"], "target_label": run["target_label"],
                "label": run["label"], "since": run["since"], "text": text}

    def _flow_calibrations(self) -> list[Calibration]:
        if not self._flow_offered():
            return []
        targets = u1_flow_targets(self._status)
        if not targets:
            return []
        return [Calibration("flow_dynamics", calibration_label("flow_dynamics"), targets, heats=True, moves=True,
                            clear_plate=False, minutes=4, needs_apply=False, note=tr_marked(U1_FLOW_NOTE))]

    async def calibrate(self, kind: str, target: str, plate: str = "") -> None:
        """Starts FLOW_CALIBRATE on one head of the Snapmaker U1 (ADR 0004). It calibrates the active head, so the
        script selects the physical head first ("T<n> A0"). Moonraker answers only when the run has ended, so this
        returns once AMPI has started it; the outcome arrives as calibration_result."""
        if not self._flow_offered():
            return await super().calibrate(kind, target, plate)
        name = self.state.name
        if self._term.manual_running:
            raise PrinterError(tr("{name}: a calibration is running already.", name=name))   # existing catalogued text (no new tr in this step)
        if self._term.quarantined:      # F3: a lost terminal reply may still be running server-side
            raise PrinterError(tr("The printer is busy; nothing was sent."))   # existing catalogued text
        if kind != "flow_dynamics":
            raise PrinterError(tr("{name} offers no such calibration. Offered: {offered}", name=name,
                                  offered=calibration_label("flow_dynamics")))
        if self._flow_run is not None or self.state.calibration:
            raise PrinterError(tr("{name}: a calibration is running already.", name=name))
        if not self._flow_ready():
            raise PrinterError(tr("{name}: a calibration can only start while the printer is ready.", name=name))
        offered = u1_flow_targets(self._status)
        chosen = next((t for t in offered if str(t["id"]) == str(target)), None)
        if chosen is None:
            if offered:
                raise PrinterError(tr("{name}: this calibration target is not offered. Offered: {targets}", name=name,
                                      targets=", ".join(t["label"] for t in offered)))
            raise PrinterError(tr("This calibration is not available on this printer."))
        head = self._flow_head(chosen["id"])
        run = {"kind": kind, "target": chosen["id"], "target_label": chosen["label"],
               "label": calibration_label("flow_dynamics"), "since": time.time(), "head": head, "lines": [],
               "seen": False}
        self._flow_run, self._flow_result = run, None
        script = f"T{head} A0\nFLOW_CALIBRATE"
        self._flow_task = asyncio.get_running_loop().create_task(self._flow_calibrate(run, script))
        self._apply_calibration()
        self.publish()

    async def _flow_calibrate(self, run: dict, script: str) -> None:
        """Runs the script and records what the printer said at its end (ok, the new K, or why not)."""
        name = self.state.name
        error = ""
        try:
            if not self._flow_ready():        # checked again: a print or a routine may have started meanwhile
                raise PrinterError(tr("{name}: a calibration can only start while the printer is ready.", name=name))
            log.info("%s: flow calibration of %s: %s", name, run["target"], script.replace("\n", " / "))
            await self.gcode(script, timeout=FLOW_TIMEOUT_S, kind="flow")   # F2: the caller names its window kind
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        ok, k, reason = (False, None, error) if error else u1_flow_outcome(run["lines"])
        if ok is None:                         # the WebSocket missed the end: Moonraker keeps recent responses
            ok, k, reason = u1_flow_outcome(await self._flow_responses())
        if ok is None:
            ok, reason = False, tr("AMPI could not read the result; check the pressure advance on the printer.")
        self._flow_ended = run["head"] if u1_machine_state(self._status) == U1_FLOW_STATE else None
        self._flow_run = self._flow_task = None
        self._flow_result = {"kind": run["kind"], "target": run["target"], "target_label": run["target_label"],
                             "label": run["label"], "at": time.time(), "ok": ok,
                             "value": tr("K {k}", k=f"{k:.4f}") if k is not None else "", "text": reason,
                             "applyable": False, "applied": ok}     # the printer keeps the value itself
        self._apply_calibration()
        self.publish()

    async def _flow_responses(self) -> list[str]:
        """The printer's responses after the last FLOW_CALIBRATE in Moonraker's G-code store, [] if not readable."""
        try:
            data = await self._request("GET", "/server/gcode_store?count=200")
            entries = data["result"]["gcode_store"]
        except Exception as exc:
            log.debug("G-code store not readable: %s", exc)
            return []
        starts = [i for i, entry in enumerate(entries)
                  if entry.get("type") == "command" and "FLOW_CALIBRATE" in str(entry.get("message", ""))]
        return [str(entry.get("message", "")) for entry in entries[starts[-1] + 1:]] if starts else []

    async def _load_metadata(self, filename: str) -> None:
        try:
            data = await self._request("GET", f"/server/files/metadata?filename={quote(filename)}")
        except Exception as exc:
            log.debug("Metadata for %s not readable: %s", filename, exc)
            return
        result = data.get("result") or {}
        if filename == self._meta_file:
            self._meta = {"estimated_time": result.get("estimated_time"), "layer_count": result.get("layer_count")}
            self._apply()

    async def _detect_camera(self) -> None:
        self._stream_url = None
        self._target_fps = None
        if self.cfg.get("camera_url"):                 # the user chose an address: use it as it is
            self._camera_url = self.cfg["camera_url"]
        else:
            self._camera_url = await self._find_camera()
        self._monitor_camera = bool(self._camera_url) and self._camera_url.endswith(MONITOR_FILE)

    def _absolute(self, url: str) -> str:
        return url if url.startswith("http") else self.base + "/" + url.lstrip("/")

    def _remember_webcam(self, cam: dict) -> None:
        """The MJPEG stream and frame rate of a webcam, if it offers a stream."""
        fps = cam.get("target_fps")
        if isinstance(fps, (int, float)) and not isinstance(fps, bool) and fps > 0:
            self._target_fps = float(fps)
        stream = cam.get("stream_url") or ""
        if cam.get("service") == "mjpegstreamer" and stream:
            self._stream_url = self._absolute(stream)

    async def _find_camera(self) -> str | None:
        try:
            cams = (await self._request("GET", "/server/webcams/list")).get("result", {}).get("webcams") or []
            for cam in cams:
                url = cam.get("snapshot_url") or ""
                if url:
                    self._remember_webcam(cam)
                    return self._absolute(url)
            # The U1 writes monitor.jpg only once its camera has been woken, so it may still be missing.
            if self._machine.get("model") == "u1":
                return self.base + MONITOR_FILE
            files = (await self._request("GET", "/server/files/list?root=camera")).get("result") or []
            if any(f.get("path") == "monitor.jpg" for f in files):
                return self.base + MONITOR_FILE
        except Exception as exc:
            log.debug("Camera detection failed: %s", exc)
        return None

    async def snapshot(self) -> tuple[bytes, str] | None:
        if not self._camera_url:
            return None
        shot = await self._fetch_image()
        if self._monitor_camera:
            try:
                shot = await self._keep_camera_awake(shot)
            finally:
                self._schedule_camera_sleep()      # the idle time counts from the last delivered image
        if shot is None:
            return None
        # The camera serves an old image (e.g. it is asleep): the web view says from when it is.
        self.stale_image_time = shot.taken if shot.age is not None and not shot.live else None
        return shot.body, shot.content_type

    async def frames(self, fps: float):
        capped = min(fps, self._target_fps) if self._target_fps else fps
        if self._stream_url:
            session = await self._ensure_session()
            async for frame in url_frames(session, self._stream_url, capped,
                                          headers=self._camera_headers(self._stream_url)):
                yield frame
            return
        # Snapshot polling (the U1 monitor.jpg included): its wake and keep-awake logic still applies.
        async for frame in super().frames(capped):
            yield frame

    async def _fetch_image(self) -> Shot | None:
        session = await self._ensure_session()
        async with session.get(self._camera_url, headers=self._camera_headers(self._camera_url),
                               timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status != 200:
                return None
            body = await resp.read()
            taken = http_time(resp.headers.get("Last-Modified"))
            served = http_time(resp.headers.get("Date")) or time.time()
            age = None if taken is None else max(0.0, served - taken)
            return Shot(body, resp.headers.get("Content-Type", "image/jpeg"), taken, age)

    async def _keep_camera_awake(self, shot: Shot | None) -> Shot | None:
        """U1: wakes the camera when its image is old and keeps it awake while someone is watching."""
        if self._sleep_task:
            self._sleep_task.cancel()              # someone is watching again
        now = time.monotonic()
        live = shot is not None and shot.live
        if now - self._woken_at < (CAMERA_KEEPALIVE_S if live else CAMERA_RETRY_S):
            return shot
        if not live:
            self._camera_owned = True      # it was asleep: AMPI wakes it, so AMPI puts it back to sleep
        self._woken_at = now
        try:
            await self._call("camera.start_monitor", {"domain": "lan", "interval": 0})
        except Exception as exc:
            log.info("%s: camera could not be woken (%s)", self.cfg["name"], exc)
            return shot
        deadline = now + CAMERA_WAIT_S
        while not live and time.monotonic() < deadline:
            await asyncio.sleep(0.4)
            fresh = await self._fetch_image()
            if fresh is not None:
                shot, live = fresh, fresh.live
        return shot

    def _schedule_camera_sleep(self) -> None:
        if self._sleep_task:
            self._sleep_task.cancel()
        self._sleep_task = asyncio.get_running_loop().create_task(self._sleep_camera_later())

    async def _sleep_camera_later(self) -> None:
        await asyncio.sleep(CAMERA_IDLE_S)
        await self._release_camera()

    async def _release_camera(self, timeout: float = 5.0) -> None:
        """Stops the camera, but only if AMPI woke it: an open Snapmaker app keeps its picture."""
        if not self._camera_owned:
            return
        self._camera_owned = False
        self._woken_at = float("-inf")
        try:
            await self._call("camera.stop_monitor", {"domain": "lan"}, timeout=timeout)
        except Exception as exc:
            log.debug("Camera could not be put to sleep: %s", exc)

    # --- Commands -----------------------------------------------------
    async def gcode(self, script: str, timeout: float = GCODE_TIMEOUT_S, kind: str = "internal") -> None:
        # Moonraker answers only when the G-code has finished, so the limit has to cover its run time.
        # Every internal caller takes the shared ownership lock (D6), so its responses are attributed
        # to it and never mix with a manual terminal command's. The window kind comes from the caller
        # (F2): only the flow calibration passes "flow"; a pending _flow_run alone claims nothing.
        # F3: the terminal quarantine binds internal callers too (print-control and the
        # emergency stop do not funnel through gcode() and stay exempt). Checked again
        # inside the lock: a waiter must not slip in behind a command that just timed out.
        if self._term.quarantined:
            raise PrinterError(tr("The printer is busy; nothing was sent."))   # existing catalogued text
        async with self._term.owned(kind):
            if self._term.quarantined:
                raise PrinterError(tr("The printer is busy; nothing was sent."))   # existing catalogued text
            for script_line in str(script).splitlines():
                if script_line.strip():
                    self._terminal_emit("sent", script_line.strip(), "ampi-poll")
            try:
                await self._request("POST", "/printer/gcode/script", params={"script": script},
                                    timeout=aiohttp.ClientTimeout(total=timeout))
            except asyncio.CancelledError:
                self._term.quarantine()      # cancelled in flight: may still run server-side (F7)
                raise
            except (TimeoutError, asyncio.TimeoutError):
                self._term.quarantine()      # F3 reverse: an internal timeout quarantines too
                raise
            except (aiohttp.ClientError, ConnectionError, OSError):
                # R3: a dropped connection may leave the script running server-side,
                # like a timeout. An HTTP PrinterError stays exempt (rejected).
                self._term.quarantine()
                raise

    # --- Manual G-code terminal (ADR 0010 section 3; logic in moonraker_terminal.py) -------------------
    def terminal_info(self) -> TerminalInfo | None:
        return self._term.info()

    async def send_terminal(self, line: str, *, command_id: str, timeout: float | None = None,
                            recheck=None) -> TerminalReply:
        return await self._term.send(line, command_id=command_id, timeout=timeout, recheck=recheck)

    @property
    def terminal_quarantined(self) -> bool:
        return self._term.quarantined

    def terminal_commands(self) -> frozenset[str] | None:
        return self._term.commands()

    async def terminal_macros(self, max_age_s: float = 60.0) -> frozenset[str] | None:
        return await self._term.macros(max_age_s)

    async def pause(self) -> None:
        await self._print_control("pause")

    async def resume(self) -> None:
        await self._print_control("resume")

    async def cancel(self) -> None:
        await self._print_control("cancel")

    async def _print_control(self, what: str) -> None:
        await self._request("POST", f"/printer/print/{what}",
                            timeout=aiohttp.ClientTimeout(total=PRINT_CONTROL_TIMEOUT_S))

    async def emergency_stop(self) -> None:
        await self._request("POST", "/printer/emergency_stop")

    async def firmware_restart(self) -> None:
        await self._request("POST", "/printer/firmware_restart")

    async def set_temperature(self, heater_id: str, target: float) -> None:
        heater, target = check_target(self.state, heater_id, target)
        name = heater.id.split(" ", 1)[1] if heater.id.startswith("heater_generic ") else heater.id
        await self.gcode(f"SET_HEATER_TEMPERATURE HEATER={name} TARGET={target:.0f}")

    async def set_fan(self, fan_id: str, speed: float) -> None:
        fan, speed = check_speed(self.state, fan_id, speed)
        if fan.id == "fan":
            await self.gcode(f"M106 S{round(speed * 255)}")
        else:
            await self.gcode(f"SET_FAN_SPEED FAN={fan.id.split(' ', 1)[1]} SPEED={speed:.2f}")

    async def heaters_off(self) -> None:
        await self.gcode("TURN_OFF_HEATERS")

    # Moves are relative and wrapped in SAVE/RESTORE_GCODE_STATE, so the printer's G90/G91 and M82/M83
    # modes stay as they were. Klipper itself refuses moves on unhomed axes and cold extrusion.
    async def jog(self, axis: str, distance: float) -> None:
        await self.gcode("\n".join(["SAVE_GCODE_STATE NAME=ampi_jog", "G91",
                                    f"G1 {axis.upper()}{distance:g} F{JOG_FEED[axis]}",
                                    "RESTORE_GCODE_STATE NAME=ampi_jog"]))

    async def home(self) -> None:
        await self.gcode("G28", timeout=HOME_TIMEOUT_S)

    # Klipper's idle_timeout switches heaters off after a few idle minutes (300 s on the U1). A preheat
    # extends it with SET_IDLE_TIMEOUT (until Klipper restarts at the latest) and sets it back afterwards.
    async def keep_heaters_on(self, seconds: float) -> None:
        configured = self._machine.get("idle_timeout")
        if not configured or seconds <= configured:
            return
        await self.gcode(f"SET_IDLE_TIMEOUT TIMEOUT={int(seconds)}")
        if self._idle_restore is None:
            self._idle_restore = configured
        self._idle_seen_active = False

    async def end_heat_hold(self) -> None:
        if self._idle_restore is None:
            return
        value, self._idle_restore = self._idle_restore, None
        await self.gcode(f"SET_IDLE_TIMEOUT TIMEOUT={value:g}")

    def _check_idle_restore(self) -> None:
        """Backup for end_heat_hold: set the idle timeout back once a print runs or the printer went idle."""
        if self._idle_restore is None:
            return
        idle = (self._status.get("idle_timeout") or {}).get("state")
        if idle in ("Ready", "Printing"):
            self._idle_seen_active = True       # "Idle" from before the preheat does not count
        printing = (self._status.get("print_stats") or {}).get("state") == "printing"
        if printing or (idle == "Idle" and self._idle_seen_active):
            asyncio.get_running_loop().create_task(self._restore_idle_timeout())

    async def _restore_idle_timeout(self) -> None:
        try:
            await self.end_heat_hold()
        except Exception as exc:
            log.info("%s: idle timeout not set back: %s", self.cfg["name"], exc)

    async def extrude(self, heater_id: str, length: float) -> None:
        active = (self._status.get("toolhead") or {}).get("extruder") or "extruder"
        if heater_id and heater_id != active:
            raise PrinterError(tr("Only the active head can extrude. Switch heads on the printer first."))
        await self.gcode("\n".join(["SAVE_GCODE_STATE NAME=ampi_extrude", "M83",
                                    f"G1 E{length:g} F{EXTRUDE_FEED}",
                                    "RESTORE_GCODE_STATE NAME=ampi_extrude"]))

    async def set_speed(self, level: int) -> None:
        await self.gcode(f"M220 S{SPEED_MODES[level][1]}")

    async def set_light(self, on: bool) -> None:
        name = light_object(self._status)
        if not name:
            return await super().set_light(on)
        kind, short = name.split(" ", 1)
        value = 1 if on else 0
        if kind == "output_pin":
            await self.gcode(f"SET_PIN PIN={short} VALUE={value}")
        else:
            await self.gcode(f"SET_LED LED={short} RED={value} GREEN={value} BLUE={value} WHITE={value}")

    async def skip_objects(self, ids: list[str]) -> None:
        """Leaves objects out for the rest of the print; the hub has checked them against the running print."""
        for ident in ids:
            await self.gcode(f"EXCLUDE_OBJECT NAME={ident}")

    async def list_files(self) -> list[dict]:
        files = (await self._request("GET", "/server/files/list?root=gcodes")).get("result") or []
        files.sort(key=lambda f: f.get("modified") or 0, reverse=True)
        return [{"name": f.get("path", ""), "size": f.get("size"), "modified": f.get("modified")}
                for f in files[:300]]

    # --- Sending and printing a file (Snapmaker U1) -------------------------------
    @property
    def is_u1(self) -> bool:
        return self._machine.get("model") == "u1"

    @property
    def remaps_gcode(self) -> bool:
        return self.is_u1

    def _heads(self) -> dict[int, Filament]:
        return {int(f.slot): f for f in self.state.filaments if str(f.slot).isdigit()}

    @staticmethod
    def _own_head(tool: dict) -> int | None:
        """The head the slicer gave a tool (filament_map), else the one the printer uses without a map table."""
        head = tool.get("head")
        if isinstance(head, int) and 0 <= head < U1_HEADS:
            return head
        index = int(tool["index"])
        return index if index < U1_HEADS else None

    # --- Filament of a gate or lane (Happy Hare, AFC) ---------------------------
    def slot_options(self) -> dict | None:
        return mmu_slot_options() if self.state.can_set_slots else None

    def slot_suggestion(self, material: str, color: str) -> tuple[str, str]:
        return mmu_slot_suggestion(material, color)

    def check_slot(self, slot: str, material: str, color: str) -> tuple[str, str, str, str]:
        if not self.state.can_set_slots:
            return super().check_slot(slot, material, color)          # refuses: no unit, the U1, or not writable
        return check_mmu_slot(self.state, slot, material, color)

    async def set_slot(self, slot: str, material: str, color: str) -> None:
        """Enters material and colour of a gate (Happy Hare) or lane (AFC) and reads them back from the status:
        Happy Hare refuses some changes with only a console line while Klipper answers ok."""
        label, material, color, _name = self.check_slot(slot, material, color)
        if self.state.status in ACTIVE or self.state.status == "busy":
            raise PrinterError(tr("The printer is busy."))
        await self.gcode(mmu_slot_script(self._status, slot, material, color))
        word = material.upper()
        now = lambda: next((f for f in self.state.filaments if f.slot == slot), None)    # noqa: E731
        deadline = time.monotonic() + MMU_READ_BACK_S
        while True:
            shown = now()
            if shown is not None and shown.material.casefold() == word.casefold() and shown.color == color:
                return
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.1)
        raise PrinterError(tr("The unit accepted the command, but {slot} still shows {material} {color}. Is Spoolman "
                              "in charge of it, or is the unit disabled?", slot=label,
                              material=getattr(shown, "material", "") or "?", color=getattr(shown, "color", "") or ""))

    def slot_proposal(self, tools: list[dict]) -> dict[str, str]:
        """The head for each filament, as numbers 1–4: the slicer's head if it holds that material in a fitting colour,
        else the head with that material whose colours come nearest, a different head for each filament where there
        is one. Filaments without such a head keep the slicer's head."""
        if not self.is_u1:
            return {}
        heads = self._heads()
        taken: set[int] = set()
        proposal: dict[str, str] = {}
        for tool in tools:
            own = self._own_head(tool)
            same = [i for i, f in heads.items() if f.present is not False
                    and (not tool.get("material") or material_key(f.material) == tool["material"])]
            if not same:
                if own is not None:
                    proposal[str(tool["index"])] = str(own + 1)
                continue

            def rank(i: int) -> tuple:
                f = heads[i]
                gap = set_distance(colors_of(tool), colors_of(f) + (colors_of(f.spool) if f.spool else []))
                gap = 999.0 if gap is None else gap
                return (i in taken, gap > COLOR_DIFFERENT, i != own, gap)
            best = min(same, key=rank)
            proposal[str(tool["index"])] = str(best + 1)
            taken.add(best)
        return proposal

    def proposal_slot(self, value: str) -> str:
        """slot_proposal names the U1's heads 1–4; their slots are "0"–"3"."""
        return str(int(value) - 1) if self.is_u1 and str(value).isdigit() else value

    def slot_value(self, slot: str) -> str:
        """The U1's slots "0"–"3" are heads 1–4 in slot_proposal and filament_mapping."""
        return str(int(slot) + 1) if self.is_u1 and str(slot).isdigit() else slot

    def filament_mapping(self, tools: list[dict], chosen: dict | None) -> tuple[list[list[int]], list[str]]:
        """MAP_TABLE pairs [tool, head] for start_print, one per filament of the file, and the same in words.
        chosen: {filament index (0-based): head number (1–4)}; filaments left out follow slot_proposal."""
        if not self.is_u1:
            return super().filament_mapping(tools, chosen)
        chosen = {str(k): v for k, v in (chosen or {}).items()}
        used = {str(int(t["index"])) for t in tools}
        extra = sorted(set(chosen) - used, key=lambda k: int(k) if k.isdigit() else 99)
        if extra:
            raise PrinterError(tr("The file does not use filament {n}.", n=int(extra[0]) + 1 if extra[0].isdigit()
                                  else extra[0]))
        proposal = self.slot_proposal(tools)
        heads = self._heads()
        pairs: list[list[int]] = []
        words: list[str] = []
        for tool in tools:
            index = int(tool["index"])
            raw = chosen.get(str(index), proposal.get(str(index)))
            try:
                head = int(raw) - 1
            except (TypeError, ValueError):
                raise PrinterError(tr("Choose a head for filament {n}.", n=index + 1)) from None
            filament = heads.get(head)
            if filament is None or not 0 <= head < U1_HEADS:
                raise PrinterError(tr("{name} has no head {slot} for filament {n}.", name=self.state.name,
                                      slot=head + 1, n=index + 1))
            if filament.present is False:
                raise PrinterError(tr("Head {slot} of {name} has no filament.", slot=head + 1, name=self.state.name))
            pairs.append([index, head])
            words.append(tr("filament {n} → {slot}", n=index + 1, slot=filament.label))
        return pairs, words

    def mapped_heads(self, mappings) -> dict[int, int] | None:
        return {int(tool): int(head) for tool, head in mappings} if self.is_u1 and mappings else None

    async def upload(self, filename: str, data: bytes) -> None:
        """Stores a file in the printer's gcodes folder without starting it (Moonraker file upload)."""
        if not filename.lower().endswith(".gcode"):
            raise PrinterError(tr_marked(GCODE_ONLY))
        # Moonraker keeps the part's file name as written: aiohttp would percent-encode it by default
        # ("AMPI - Begrüßt" stored as "AMPI%20-%20Begr%C3%BC%C3%9Ft"), and the start with the real name then fails
        form = aiohttp.FormData(quote_fields=False)
        form.add_field("root", "gcodes")
        form.add_field("file", data, filename=filename, content_type="application/octet-stream")
        session = await self._ensure_session()
        started = time.monotonic()
        log.info("%s: sending %s (%d KB)", self.state.name, filename, len(data) // 1024)
        try:
            async with session.post(self.base + "/server/files/upload", data=form, headers=self._headers,
                                    timeout=aiohttp.ClientTimeout(total=UPLOAD_TIMEOUT_S)) as resp:
                try:
                    answer = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    answer = {}
                if resp.status >= 400:
                    err = (answer or {}).get("error") or {}
                    message = err.get("message") if isinstance(err, dict) else str(err)
                    raise PrinterError(tr("Printer reported error {status}: {detail}", status=resp.status,
                                          detail=message or resp.reason))
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise PrinterError(tr("The file could not be sent: {error}", error=exc or type(exc).__name__)) from exc
        log.info("%s: %s sent in %.1f s", self.state.name, filename, time.monotonic() - started)

    async def start_print(self, filename: str, mappings: list[list[int]] | None = None, leveling: bool = False,
                          plate: int | None = None, flow_cali: bool = False) -> None:
        """Starts a file from the printer's list. On the U1 with mappings (from filament_mapping) through
        start_local_print with the map table, bed levelling and flow calibration; otherwise as Moonraker's plain print
        start, which prints every tool as the file says (bed levelling is up to the slicer's start G-code there).

        The options become SDCARD_PRINT_FILE_WITH_PARAMETERS' parameters (u1-klipper print_task_config): with
        FLOW_CALIBRATE=1 the firmware calibrates each head the first time it prints (flow_calibrator.py), so only the
        heads the print uses; the setting ends with the print."""
        # F9: a print start executes file G-code on the same untagged response stream, so it
        # takes the shared window too: refused while a manual command runs, a flow run is
        # pending, or a lost reply is quarantined -- the start-ack window is internal-owned
        # and the file's own lines after it are unattributed, never a manual command's.
        if self._term.manual_running or self._term.quarantined or self._flow_run is not None:
            raise PrinterError(tr("{name}: {file} was not started – the printer is busy.",
                                  name=self.state.name, file=filename))   # existing catalogued text
        if self.state.status in ACTIVE:
            raise PrinterError(tr("The printer is already printing."))
        async with self._term.owned("internal"):
            if self._term.manual_running or self._term.quarantined or self._flow_run is not None:
                # R2: rechecked on acquire -- queued behind a caller that timed out
                # (quarantine) or a flow/manual start, the gate must hold here too.
                raise PrinterError(tr("{name}: {file} was not started – the printer is busy.",
                                      name=self.state.name, file=filename))   # existing catalogued text
            if not (self.is_u1 and mappings is not None):
                await self._request("POST", "/printer/print/start", params={"filename": filename})
                return
            options = {"map_table": json.dumps(mappings, separators=(",", ":")),  # no spaces inside the parameter
                       "bed_level": 1 if leveling else 0, "flow_calibrate": 1 if flow_cali else 0}
            log.info("%s: start %s with %s", self.state.name, filename, options)
            try:
                answer = await self._call("server.files.start_local_print", {"path": filename, "options": options},
                                          timeout=U1_START_TIMEOUT_S)
            except (ConnectionError, asyncio.TimeoutError) as exc:
                raise PrinterError(tr("The printer did not confirm the print start: {error}",
                                      error=exc or type(exc).__name__)) from exc
            if not isinstance(answer, dict) or answer.get("state") != "success":
                reason = (answer or {}).get("message") if isinstance(answer, dict) else answer
                raise PrinterError(tr("The printer did not start the print: {reason}", reason=reason or "?"))

    async def download(self, filename: str) -> bytes:
        """Downloads a print file from the printer (for the G-code check)."""
        session = await self._ensure_session()
        url = f"{self.base}/server/files/gcodes/{quote(filename)}"
        async with session.get(url, headers=self._headers, timeout=aiohttp.ClientTimeout(total=300)) as resp:
            if resp.status == 404:
                raise PrinterError(tr("File “{file}” does not exist on the printer.", file=filename))
            if resp.status >= 400:
                raise PrinterError(tr("Download failed ({status}).", status=resp.status))
            if (resp.content_length or 0) > MAX_DOWNLOAD:
                raise PrinterError(tr("The file is too large for the check."))
            return await resp.read()


def _merge(target: dict, values: dict) -> None:
    for key, value in values.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = value
