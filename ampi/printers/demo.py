"""Simulated printers for trying AMPI without hardware and for screenshots: ``ampi serve --demo``.

The demo driver produces raw Moonraker or Bambu data and feeds it through the real mapping functions
(build_state / map_report), so labels, translations, alerts and detection chips behave like on real printers.
Commands only change the simulation.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import struct
import time
import zlib
from pathlib import Path

from ..gcode_check import model_info
from ..i18n import tr, tr_marked
from ..model import ACTIVE, SPEED_MODES, Calibration, Heater, PrintObject
from .bambu import CANCEL_ERRORS, SLOT_TYPES, STORAGE_FOLDERS, BambuPrinter, map_report, start_trays
from . import bambu_liveview
from .bambu_files import PlateObjects, read_plate
from .base import (GCODE_ONLY, EmergencyStopResult, NotSupported, PrinterDriver, PrinterError, build_plates,
                   calibration_label, calibration_rows_value, check_speed, check_target, plate_label)
from .demo_terminal import DemoTerminalMixin
from .moonraker import (GATE_SLOT, build_state, check_mmu_slot, mmu_slot_options, mmu_slot_script,
                        mmu_slot_suggestion, mmu_slots, mmu_tools, skip_lock)

SPEED = 6.0   # the demo runs six times faster than real time, so progress visibly moves
SENT_JOB_S = 60.0     # a file AMPI sent to a demo Bambu printer prints for a minute, then waits for "plate clear"
SWAP_EMPTY_S = 20.0   # spool_swap_s: how long the tray stays empty (AMPI counts a spool as taken out after 15 s)
# Why the demo A1 mini ("alert") is paused: its external spool ran out, as a real A1 mini reports it (print error
# 07FF_8011, stage 6). It has no spaghetti detection: Bambu's texts for it hold no such code, and its xcam only knows
# the build plate marker.
RUNOUT_ERROR = 0x07FF8011
XCAM = {"x1": {"spaghetti_detector": True, "first_layer_inspector": True, "print_halt": True},
        "a1mini": {"buildplate_marker_detector": True}}
# The part fan of each U1 head, as the U1's printer.cfg binds them: [fan] is always the active head's fan
U1_FANS = {"extruder": "fan", "extruder1": "fan_generic e1_fan", "extruder2": "fan_generic e2_fan",
           "extruder3": "fan_generic e3_fan"}

CALIBRATION_S = 24.0  # a demo calibration runs this long (the real ones take minutes)
# What a finished demo calibration measured: kind → the value shown
DEMO_RESULTS = {"flow_dynamics": "K 0.032"}
log = logging.getLogger(__name__)

DEMO_PRINTERS = [
    {"id": "demo-u1", "name": "Snapmaker U1", "type": "demo", "model": "u1", "scenario": "printing"},
    {"id": "demo-x1c", "name": "Bambu X1C", "type": "demo", "model": "x1", "scenario": "printing",
     "print_hours_before": 2500},
    {"id": "demo-a1mini", "name": "A1 mini", "type": "demo", "model": "a1mini", "scenario": "alert"},
    {"id": "demo-a1mini-2", "name": "A1 mini 2", "type": "demo", "model": "a1mini", "scenario": "idle",
     "camera": False},
    {"id": "demo-voron", "name": "Voron 2.4", "type": "demo", "model": "voron", "scenario": "printing"},
    {"id": "demo-mmu", "name": "Voron 2.4 (Happy Hare)", "type": "demo", "model": "hh", "scenario": "printing"},
    {"id": "demo-marlin", "name": "Marlin USB (Demo)", "type": "marlin", "port": "/dev/ttyUSB0", "baud": 115200,
     "demo": True},
]
KLIPPER_MODELS = ("u1", "voron", "hh")     # simulated through Moonraker's status objects, the others through Bambu's
KLIPPER_WITH_MMU = ("hh",)                 # a Klipper printer with a four-gate Happy Hare multi-material unit


CAM_W, CAM_H = 480, 270


def demo_png(rects: list[tuple[int, int, int, int, tuple[int, int, int]]]) -> bytes:
    """An RGB PNG of CAM_W × CAM_H filled with the given rectangles (x, y, width, height, colour), in order."""
    pixels = bytearray(CAM_W * CAM_H * 3)
    for x, y, w, h, colour in rects:
        x0, x1 = max(0, x), min(CAM_W, x + w)
        if x1 <= x0:
            continue
        line = bytes(colour) * (x1 - x0)
        for row in range(max(0, y), min(CAM_H, y + h)):
            start = (row * CAM_W + x0) * 3
            pixels[start:start + len(line)] = line
    stride = CAM_W * 3
    raw = b"".join(b"\x00" + bytes(pixels[r * stride:(r + 1) * stride]) for r in range(CAM_H))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", CAM_W, CAM_H, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def _rect(cx: float, cy: float, w: float, d: float) -> list[list[float]]:
    return [[cx - w / 2, cy - d / 2], [cx + w / 2, cy - d / 2], [cx + w / 2, cy + d / 2], [cx - w / 2, cy + d / 2]]


def _round(cx: float, cy: float, r: float, n: int = 10) -> list[list[float]]:
    return [[round(cx + r * math.cos(2 * math.pi * i / n), 2), round(cy + r * math.sin(2 * math.pi * i / n), 2)]
            for i in range(n)]


# Labelled objects as Klipper's exclude_object reports them (names upper case, as the slicer wrote them)
DEMO_OBJECTS = {
    "u1": [("GEARBOX_HOUSING.STL_ID_0_COPY_0", 95, 150, _rect(95, 150, 90, 70)),
           ("LID.STL_ID_1_COPY_0", 190, 165, _rect(190, 165, 70, 50)),
           *[(f"GEAR.STL_ID_2_COPY_{i}", 70 + 45 * i, 70, _round(70 + 45 * i, 70, 18)) for i in range(3)],
           ("SHAFT.STL_ID_3_COPY_0", 205, 80, _rect(205, 80, 12, 60))],
    "voron": [*[(f"BRACKET.STL_ID_0_COPY_{i}", 85 + 60 * (i % 4), 110 + 55 * (i // 4),
                 _rect(85 + 60 * (i % 4), 110 + 55 * (i // 4), 40, 30)) for i in range(8)],
              *[(f"CLIP.STL_ID_1_COPY_{i}", 85 + 60 * i, 250, _round(85 + 60 * i, 250, 12, 8)) for i in range(4)]],
}

# Objects as a Bambu file has them: the printer's ids (identify_id in slice_info.config), copies numbered by AMPI
DEMO_BAMBU_OBJECTS = {
    "x1": [*[(str(47 + 11 * i), f"Cable clip {i + 1}", 68 + 60 * i, 70, _rect(68 + 60 * i, 70, 40, 24))
             for i in range(3)],
           ("92", "Hook", 98, 170, _round(98, 170, 32, 12)), ("103", "Spacer", 190, 170, _rect(190, 170, 50, 50))],
}

DEMO_FILES = {
    # name: (printer model, filament index, nozzle temp, speed mm/s, part fan, layers)
    "gearbox_housing_PETG.gcode": ("Snapmaker U1", 1, 245, 110, True, 80),
    "lamp_shade_PLA.gcode": ("Snapmaker U1", 0, 215, 420, False, 60),
    "bracket_A1mini_profile.gcode": ("Bambu Lab A1 mini", 0, 220, 150, True, 40),
}


def seed(folder: Path) -> None:
    """Writes a demo configuration and a few past events into an empty data folder."""
    folder.mkdir(parents=True, exist_ok=True)
    config = folder / "config.json"
    if not config.exists():
        config.write_text(json.dumps({"printers": DEMO_PRINTERS}, indent=2), encoding="utf-8")
    events = folder / "events.jsonl"
    if not events.exists():
        now = time.time()
        past = [
            ("demo-u1", "Snapmaker U1", "print_started", "info",
             tr("{name}: Print started – {title}.", name="Snapmaker U1", title="gearbox housing PETG"), 5400),
            ("demo-x1c", "Bambu X1C", "print_started", "info",
             tr("{name}: Print started – {title}.", name="Bambu X1C", title="Benchy multicolor"), 1500),
            ("demo-u1", "Snapmaker U1", "milestone", "info",
             tr("{name}: {percent} % done, about {duration} to go.", name="Snapmaker U1", percent=50,
                duration="1 h 20 min"), 900),
            ("demo-a1mini", "A1 mini", "printer_alert", "critical",
             tr("{name}: {alert}.", name="A1 mini", alert=tr("Filament ran out")), 240),
            ("demo-a1mini", "A1 mini", "print_paused", "warn",
             tr("{name}: The print is paused. Reason: {reason}.", name="A1 mini", reason=tr("Filament ran out")), 235),
        ]
        with events.open("w", encoding="utf-8") as fh:
            for pid, name, kind, severity, text, ago in past:
                fh.write(json.dumps({"printer_id": pid, "printer_name": name, "kind": kind, "severity": severity,
                                     "text": text, "action": "none", "ts": now - ago, "image": ""},
                                    ensure_ascii=False) + "\n")


def demo_gcode(name: str) -> bytes:
    """A small sliced-looking file; each demo file triggers different findings in the G-code check."""
    model, tool, temp, speed, fan, layers = DEMO_FILES[name]
    bambu = model.startswith("Bambu")
    size = 180 if bambu else 270
    lines = ["; HEADER_BLOCK_START", "; generated by OrcaSlicer 2.3.1 on 2026-12-01 at 10:00:00",
             f"; total layer number: {layers}", "; HEADER_BLOCK_END", "", "; EXECUTABLE_BLOCK_START",
             "M140 S65", f"M104 T{tool} S{temp}", "M190 S65", f"M109 T{tool} S{temp}", "G90", "M83", f"T{tool}"]
    side, width = 60.0, 0.45
    for layer in range(1, layers + 1):
        z = 0.2 * layer
        lines += [";LAYER_CHANGE", f";Z:{z:.2f}", ";HEIGHT:0.2", f"G1 Z{z:.2f} F600", "G1 X100 Y100 F12000"]
        if fan and layer == 2:
            lines.append("M106 S255")
        e = round(side * 0.2 * width / 2.405, 4)
        for x, y in ((100 + side, 100), (100 + side, 100 + side), (100, 100 + side), (100, 100)):
            lines.append(f"G1 X{x} Y{y} E{e} F{speed * 60}")
    lines += ["M104 S0", "M140 S0", "PRINT_END" if not bambu else "M84", "; EXECUTABLE_BLOCK_END",
              "; CONFIG_BLOCK_START", f"; printer_model = {model}", "; filament_type = PLA;PETG;PLA;PLA",
              "; filament_colour = #FFFFFF;#161616;#FFFFFF;#D81B60", "; filament_diameter = 1.75,1.75,1.75,1.75",
              "; filament_max_volumetric_speed = 22,12,22,12", "; nozzle_diameter = 0.4,0.4,0.4,0.4",
              "; nozzle_temperature_range_low = 190,230,190,190", "; nozzle_temperature_range_high = 240,270,240,240",
              "; layer_height = 0.2", "; initial_layer_print_height = 0.2", "; wall_loops = 3",
              "; sparse_infill_density = 15%", "; enable_support = 0",
              f"; printable_area = 0x0,{size}x0,{size}x{size},0x{size}", f"; printable_height = {size}",
              f"; gcode_flavor = {'marlin' if bambu else 'klipper'}", "; CONFIG_BLOCK_END", ""]
    return "\n".join(lines).encode()


def demo_card(filename: str, now: float) -> dict[str, tuple[int, float | None]]:
    """The card of a demo Bambu printer as it looks after some weeks with Bambu Studio: path → (size, modified)."""
    day = 86400.0
    return {
        "/" + filename: (2_400_000, now - 3600),
        "/test_strip_PLA.gcode.3mf": (80_000, now - 2 * day),
        "/cache/phone_stand_plate_1.gcode": (20_860_000, now - 211 * day),
        "/cache/gear_set_plate_2.gcode": (25_150_000, now - 211 * day),
        "/cache/vase_spiral_plate_1.gcode": (18_650_000, now - 218 * day),
        "/cache/name_tag_plate_1.3mf": (1_189_250, now - 184 * day),
        "/cache/calibration_cube_plate_1.gcode": (310_000, now - 3 * day),
        "/cache/" + filename.rsplit(".", 1)[0] + "_plate_1.gcode": (2_100_000, now - 3600),
        "/timelapse/video_demo.mp4": (61_000_000, now - 12 * day),
    }


def demo_tags(printer_id: str) -> dict[int, dict]:
    """RFID tags of a demo AMS (made up): the first three spools are Bambu spools, the fourth has no tag. Each demo
    printer has spools of its own – two printers reporting one spool would make AMPI's spool tracking stop moving it."""
    own = zlib.crc32(printer_id.encode()) & 0xFFFFFFFF
    return {i: {"tray_uuid": f"DE0A{own:08X}{i + 1:020X}", "tray_id_name": code, "tray_weight": "1000",
                "tray_diameter": "1.75"}
            for i, code in enumerate(("A00-K0", "A00-W1", "G02-B0"))}


# The nozzle range a Bambu tray reports for its filament (taken from the filament's settings)
DEMO_NOZZLE = {"PLA": {"nozzle_temp_min": "190", "nozzle_temp_max": "230"},
               "PETG": {"nozzle_temp_min": "230", "nozzle_temp_max": "260"},
               "TPU": {"nozzle_temp_min": "200", "nozzle_temp_max": "240"},
               "ABS": {"nozzle_temp_min": "240", "nozzle_temp_max": "270"}}


class DemoPrinter(DemoTerminalMixin, PrinterDriver):
    kind = "demo"

    def _demo_terminal_family(self) -> str:
        return "klipper"      # only the Klipper models have a terminal (terminal_info below)

    def terminal_info(self):
        # ADR 0010: Bambu Lab printers get no terminal (no reply channel per command), so the demo's Bambu
        # models have none either; the Klipper models are simulated through Moonraker and keep theirs.
        if self.model not in KLIPPER_MODELS:
            return None
        return super().terminal_info()

    async def send_terminal(self, line, *, command_id, timeout=None, recheck=None):
        if self.model not in KLIPPER_MODELS:
            return await PrinterDriver.send_terminal(self, line, command_id=command_id, timeout=timeout,
                                                     recheck=recheck)
        return await super().send_terminal(line, command_id=command_id, timeout=timeout, recheck=recheck)

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        self.model = cfg.get("model") or "u1"
        self.detects_spools = self.model == "x1"         # its AMS reads RFID tags (the first three spools have one)
        self.scenario = cfg.get("scenario") or "idle"
        self.started = time.time()
        self.progress0 = {"u1": 0.62, "x1": 0.18, "a1mini": 0.41, "voron": 0.35, "hh": 0.45}.get(self.model, 0.0)
        self.total_s = {"u1": 3 * 3600 + 14 * 60, "x1": 2 * 3600 + 5 * 60, "a1mini": 3600 + 50 * 60,
                        "voron": 2 * 3600 + 30 * 60, "hh": 3600 + 40 * 60}.get(self.model, 3600)
        self.paused = self.scenario == "alert"
        self.active = self.scenario in ("printing", "alert")
        self.halted = False                   # emergency stop: Klipper shuts down until a firmware restart
        self.filename = {"u1": "gearbox_housing_PETG.gcode", "x1": "Benchy_multicolor.3mf",
                         "a1mini": "cable_clips_PLA.3mf", "voron": "bracket_set_ABS.gcode",
                         "hh": "tray_organizer_multicolor.gcode"}.get(self.model, "")
        self.targets: dict[str, float] = {}
        self.fans: dict[str, float] = {}
        volume, _open = model_info(self.model)
        if self.model in ("voron", "hh"):
            volume = (350, 350, 340)
        self.volume = list(volume or [256, 256, 256])
        self.state.model, self.state.build_volume, self.state.nozzle_diameter = self.model, list(volume or []), 0.4
        # Moonraker's history totals, as the Moonraker driver shows them (the demo Bambu printers report theirs below)
        self.state.totals = {"u1": {"filament_m": 842.5, "print_h": 126.4},
                             "voron": {"filament_m": 3120.0, "print_h": 610.2},
                             "hh": {"filament_m": 1984.3, "print_h": 402.7}}.get(self.model)
        self.pos = [5.1, 5.1, 199.9] if self.model == "u1" else [128.0, 128.0, 12.0]
        self.homed = "xyz"
        self.tool = "extruder1" if self.model == "u1" else "extruder"
        self.skipped: set[str] = set()
        self.level = 2
        self.light = self.model != "a1mini"
        self.card = None if self.model in KLIPPER_MODELS else demo_card(self.filename or "demo.3mf", time.time())
        self.model_s = self.total_s
        self.sent: dict[str, bytes] = {}      # files AMPI sent: they print in SENT_JOB_S, then finish, and download
        self.short = self.finished = False    # the running print is one AMPI sent / it has finished
        self.cancelled = False                # the last print was cancelled: shown until the next one starts
        # A sent print on a demo Bambu printer: the trays its start chose and the plate it prints – what a real one's
        # report and print file tell print_usage. The plate is read from the sent file once, when the hub asks.
        self.sent_trays: dict[int, str] = {}
        self.sent_plate: int | None = None
        self.sent_flow_cali = False             # whether the last start asked for the flow calibration (tests)
        self._plate: tuple[str, PlateObjects | None] | None = None
        # The demo AMS (X1C): material, colour, profile, remaining %; the first three spools carry a tag (demo_tags)
        self.trays = [["PLA", "161616FF", "PLA Basic", 80], ["PLA", "F2F2F2FF", "PLA Basic", 45],
                      ["PETG", "1E5BD8FF", "PETG HF", 100], ["PLA", "C9A13BFF", "PLA Silk", 15]]
        self.tags = demo_tags(self.state.id)
        self.external = ["PLA" if self.scenario == "alert" else "TPU", "2E8B57FF"]
        # With "cameras": 2 in its settings a Bambu demo printer has two cameras like an H3C (bambu_liveview): the id
        # of the one its live view shows
        self.camera_id = bambu_liveview.VIEW_IDS["main"]
        # The demo Happy Hare unit's gates: material and colour of slots 0–3, and their temperatures
        self.gates = {"gate_material": ["PLA", "PETG", "PLA", ""], "gate_color": ["dc291e", "1e5bd8", "f5f5f5", ""],
                      "gate_temperature": [210, 240, 210, 200]}
        self.calibrating: dict | None = None    # the simulated calibration: kind, target, label, since
        self.calibrated: dict | None = None     # and its last result
        swap = cfg.get("spool_swap_s")
        self.swap_at = self.started + float(swap) if swap and self.model == "x1" else None

    # --- Simulation ---------------------------------------------------
    def _progress(self) -> float:
        if not self.active:
            return 0.0
        if self.paused:
            return self.progress0
        progress = self.progress0 + (time.time() - self.started) * SPEED / self.total_s
        if self.short and progress >= 1.0:          # a file AMPI sent is done: the plate waits to be cleared
            self.active, self.finished = False, True
            return 0.0
        return min(0.995, progress)

    def _temp(self, target: float, ambient: float = 24.0, phase: float = 0.0) -> float:
        base = target if target else ambient
        return round(base + 0.6 * math.sin(time.time() / 3 + phase), 1)

    def _target(self, key: str, default: float) -> float:
        return self.targets.get(key, default if self.active else 0.0)

    def refresh(self) -> None:
        if self.model in KLIPPER_MODELS:
            self._moonraker()
        else:
            self._bambu()
        self.state.kind = "demo"
        self.state.camera = self.cfg.get("camera", True) is not False
        self.state.can_control = True
        self.state.can_list_files = True
        self.state.model, self.state.nozzle_diameter = self.model, 0.4
        self.state.can_manage_storage = self.card is not None
        # A demo Bambu printer takes files and a tray's filament like a real one in LAN mode (one nozzle each)
        self.state.can_upload = self.card is not None
        self.state.can_flow_cali = self.state.can_upload and self.model in ("x1", "a1mini")
        self.state.can_set_slots = ((self.card is not None or self.model in KLIPPER_WITH_MMU)
                                    and bool(self.state.filaments))
        self.state.can_emergency_stop = self.model in KLIPPER_MODELS
        # Object skipping as on the real printers: the demo U1 is locked like a U1 with firmware 2.0.0
        lock = skip_lock(self.model, "2.0.0.205_20260914173503") if self.model in KLIPPER_MODELS else ""
        self.state.skip_supported = (self.model in KLIPPER_MODELS and not lock) or self.model in DEMO_BAMBU_OBJECTS
        self.state.skip_note = lock
        self.state.bed = [0.0, 0.0, float(self.volume[0]), float(self.volume[1])]
        self._calibration_state()

    # --- Calibrations (ADR 0004): what the real U1 and Bambu printers offer, simulated -------------------------
    def _calibrations(self) -> list[Calibration]:
        if self.model == "u1":      # as the real drivers (ADR 0004): one target per head on the U1
            heads = [{"id": h.id, "label": h.label} for h in self.state.heaters if h.kind == "nozzle"]
            return [Calibration("flow_dynamics", calibration_label("flow_dynamics"), heads, minutes=3,
                                note=tr("The head measures at the purge position, not on the plate. The printer "
                                        "keeps the result and uses it at every print start."))]
        if self.model in ("x1", "a1mini"):      # Bambu: several slots in one run, the plate chosen
            targets = [{"id": f.slot, "label": f.label} for f in self.state.filaments if f.material]
            if not targets:         # no filament to measure: nothing to offer, as on the real printer
                return []
            return [Calibration("flow_dynamics", calibration_label("flow_dynamics"), targets, multi=True,
                                plates=build_plates(), plate_default="textured_pei", heats=True, moves=True,
                                clear_plate=True, minutes=None, needs_apply=True,
                                note=tr("Prints a short test pattern on the plate for every chosen slot. Choose the "
                                        "plate that lies on the printer: the bed temperature depends on it."))]
        return []

    def _calibration_state(self) -> None:
        if self.calibrating and time.time() - self.calibrating["since"] >= CALIBRATION_S:
            run, self.calibrating = self.calibrating, None
            needs = next((c.needs_apply for c in self._calibrations() if c.kind == run["kind"]), False)
            base = {**{k: run[k] for k in ("kind", "target", "target_label", "label")}, "at": time.time(),
                    "text": "", "applyable": needs, "applied": not needs}
            chosen = run.get("chosen") or []
            if chosen:
                rows = [{"target": str(t.get("id")), "target_label": str(t.get("label") or t.get("id")), "ok": True,
                         "value": f"K {0.020 + 0.003 * i:.3f}", "text": ""} for i, t in enumerate(chosen)]
                base.update({
                    "ok": any(r["ok"] for r in rows), "value": calibration_rows_value(rows), "rows": rows, "plate": run.get("plate", ""), "plate_label": run.get("plate_label", "")})
            else:
                base.update({"ok": True, "value": DEMO_RESULTS.get(run["kind"], "")})
                if run.get("plate"):
                    base.update({"plate": run["plate"], "plate_label": run.get("plate_label", "")})
            self.calibrated = base
        self.state.calibrations = [] if self.active or self.halted else self._calibrations()
        self.state.calibration = None
        if self.calibrating:
            self.state.status = "busy"
            shown = {k: v for k, v in self.calibrating.items() if k not in ("chosen", "plate", "plate_label")}
            self.state.calibration = {**shown, "text": tr("Calibrating …")}
            for heater in self.state.heaters:
                if heater.kind == "nozzle" and (heater.id == self.calibrating["target"] or self.model != "u1"):
                    heater.target, heater.actual = 220.0, self._temp(220.0)
                    break
        self.state.calibration_result = self.calibrated

    async def calibrate(self, kind: str, target: str, plate: str = "") -> None:
        calibration = next((c for c in self._calibrations() if c.kind == kind), None)
        if calibration is None:
            raise NotSupported(tr("AMPI cannot start a calibration on this printer."))
        if calibration.multi:
            wanted = {t.strip() for t in str(target or "").split(",") if t.strip()}
            chosen = [t for t in calibration.targets if str(t["id"]) in wanted]
            label = ", ".join(str(t.get("label") or t["id"]) for t in chosen) or str(target or "")
            joined = ",".join(str(t["id"]) for t in chosen) or str(target or "")
        else:
            chosen = []
            label = next((t["label"] for t in calibration.targets if t["id"] == target), target)
            joined = str(target or "")
        self.calibrating = {"kind": kind, "target": joined, "target_label": label, "label": calibration.label,
                            "since": time.time(), "chosen": chosen, "plate": str(plate or ""),
                            "plate_label": plate_label(plate) if plate else ""}
        self._changed()

    async def apply_calibration(self) -> None:
        if not self.calibrated or not self.calibrated.get("applyable") or self.calibrated.get("applied"):
            raise PrinterError(tr("There is no calibration result to keep."))
        self.calibrated = {**self.calibrated, "applied": True}
        self._changed()

    def _objects(self) -> dict:
        objects = DEMO_OBJECTS.get(self.model, [])
        left = [name for name, *_ in objects if name not in self.skipped]
        # Head moves from object to object every few seconds, like a real layer does
        current = left[int(time.time() / 6) % len(left)] if left and not self.paused else None
        return {"objects": [{"name": name, "center": [cx, cy], "polygon": poly} for name, cx, cy, poly in objects],
                "excluded_objects": sorted(self.skipped), "current_object": current, "in_excluded_region": False}

    def _moonraker(self) -> None:
        progress = self._progress()
        state = ("paused" if self.active and self.paused else "printing" if self.active
                 else "cancelled" if self.cancelled else "standby")    # Klipper keeps "cancelled" until the next print
        u1 = self.model == "u1"
        heads = {f"extruder{'' if i == 0 else i}": self._target(f"extruder{'' if i == 0 else i}",
                                                                 (245 if i == 1 else 0) if u1 else 250)
                 for i in range(4 if u1 else 1)}
        status = {
            "webhooks": {"state": "shutdown" if self.halted else "ready",
                         "state_message": "Emergency stop" if self.halted else ""},
            "print_stats": {"state": state, "filename": self.filename if self.active or self.cancelled else "",
                            "print_duration": progress * self.total_s, "filament_used": progress * 41000,
                            "message": "", "info": {"current_layer": int(progress * 240), "total_layer": 240}},
            "display_status": {"progress": progress}, "virtual_sdcard": {"progress": progress},
            "pause_resume": {"is_paused": self.paused},
            "heater_bed": {"temperature": self._temp(self._target("heater_bed", 70), phase=1),
                           "target": self._target("heater_bed", 70)},
            "temperature_sensor cavity": {"temperature": self._temp(36 if self.active else 0, 25, 2)},
            "fan": {"speed": self.fans.get("fan", 0.0)},
            "fan_generic e1_fan": {"speed": self.fans.get("fan_generic e1_fan", 1.0 if self.active else 0.0)},
            "fan_generic e2_fan": {"speed": self.fans.get("fan_generic e2_fan", 0.0)},
            "fan_generic e3_fan": {"speed": self.fans.get("fan_generic e3_fan", 0.0)},
            "fan_generic cavity_fan": {"speed": self.fans.get("fan_generic cavity_fan", 0.4 if self.active else 0.0)},
            "toolhead": {"extruder": self.tool, "position": [*self.pos, 0.0], "homed_axes": self.homed},
            "gcode_move": {"speed_factor": SPEED_MODES[self.level][1] / 100},
            "led cavity_led": {"color_data": [[0.0, 0.0, 0.0, 1.0 if self.light else 0.0]]},
            "print_task_config": {"filament_type": ["PLA", "PETG", "PLA", "PLA"],
                                  "filament_sub_type": ["Matte", "HF", "", "Silk"],
                                  "filament_vendor": ["Snapmaker", "Generic", "Generic", "Generic"],
                                  "filament_color_rgba": ["FFFFFFFF", "161616FF", "1E5BD8FF", "D81B60FF"],
                                  "filament_exist": [True] * 4, "filament_entangle_detect": True},
            "defect_detection": {"main_enable": True, "noodle": {"enable": True}, "clean_bed": {"enable": True},
                                 "residue": {"enable": True}, "nozzle": {"enable": False}},
            "exception_manager": {"exceptions": []},
            "exclude_object": self._objects() if self.active else {"objects": [], "excluded_objects": []},
            # A 5 × 5 mesh, 0.14 mm from its lowest to its highest point, and the extruder's speed while printing
            "bed_mesh": {"profile_name": "default", "probed_matrix": [[-0.06, -0.03, 0.0, 0.02, 0.05],
                                                                      [-0.04, -0.01, 0.01, 0.03, 0.06],
                                                                      [-0.05, -0.02, 0.0, 0.03, 0.07],
                                                                      [-0.07, -0.03, -0.01, 0.02, 0.05],
                                                                      [-0.07, -0.04, -0.02, 0.01, 0.04]]},
            "motion_report": {"live_extruder_velocity": (2.9 + math.sin(time.time() / 7) * 0.8)
                              if self.active and not self.paused else 0.0},
        }
        if u1:                # as on the U1, [fan] reports the active head's part fan
            status["fan"] = dict(status[U1_FANS.get(self.tool, "fan")])
        else:                 # a plain Klipper printer: one head, no Snapmaker objects
            for key in ("print_task_config", "defect_detection", "exception_manager", "fan_generic e1_fan",
                        "fan_generic e2_fan", "fan_generic e3_fan", "fan_generic cavity_fan",
                        "temperature_sensor cavity", "led cavity_led"):
                status.pop(key)
            status["temperature_sensor chamber"] = {"temperature": self._temp(48 if self.active else 0, 25, 2)}
        for i, (name, target) in enumerate(heads.items()):
            status[name] = {"temperature": self._temp(target, phase=i), "target": target}
            if u1:            # the U1's hotend fans have a tachometer; Klipper switches them on above 50 °C
                hot = status[name]["temperature"] > 50
                status[f"heater_fan e{i}_nozzle_fan"] = {"speed": 1.0 if hot else 0.0,
                                                         "rpm": 5400.0 + 40 * i if hot else 0.0}
        if u1:                # head 1 holds a Snapmaker spool whose RFID tag names its nozzle range
            blank = {"MAIN_TYPE": "NONE", "HOTEND_MIN_TEMP": 0, "HOTEND_MAX_TEMP": 0}
            status["filament_detect"] = {"info": [{"VENDOR": "Snapmaker", "MAIN_TYPE": "PLA", "SUB_TYPE": "Matte",
                                                   "HOTEND_MIN_TEMP": 190, "HOTEND_MAX_TEMP": 230, "OFFICIAL": True},
                                                  blank, blank, blank], "state": [0, 0, 0, 0]}
        if self.model in KLIPPER_WITH_MMU:        # Happy Hare: four gates, T0–T3 print from gates 0–3
            status["mmu"] = self._mmu()
            status["idle_timeout"] = {"state": "Printing" if self.active else "Ready"}
        self.raw = ("moonraker", status)          # for the compatibility report (and tool_slots)
        build_state(self.state, status, {"estimated_time": self.total_s}, U1_FANS if u1 else None)
        self.state.host = {"cpu_temp": 47 if u1 else 52, "mem_free_pct": 51 if u1 else 64}
        if self.model in KLIPPER_WITH_MMU:        # as MoonrakerPrinter._apply: the gates replace the head sensors
            self.state.filaments = mmu_slots(status)

    def _mmu(self) -> dict:
        """Happy Hare's "mmu" status object: T0–T3 print from gates 0–3, gate 1 is in the nozzle, gate 3 unknown."""
        return {"num_gates": 4, "gate": 1, "tool": 1, "filament": "Loaded" if self.active else "Unloaded",
                "ttg_map": [0, 1, 2, 3], "gate_status": [1, 1, 1, -1],
                "gate_material": list(self.gates["gate_material"]), "gate_color": list(self.gates["gate_color"]),
                "gate_temperature": list(self.gates["gate_temperature"]),
                "gate_filament_name": ["PLA Basic", "PETG HF", "PLA Matte", ""],
                "gate_vendor": ["Bambu", "Generic", "Prusament", ""], "gate_spool_id": [-1, -1, -1, -1]}

    def _bambu(self) -> None:
        progress = self._progress()
        gcode_state = ("PAUSE" if self.active and self.paused else "RUNNING" if self.active
                       else "FINISH" if self.finished else "FAILED" if self.cancelled else "IDLE")
        nozzle = self._target("nozzle", 220)
        bed = self._target("bed", 60)
        self._swap()
        runout = self.scenario == "alert" and self.active and self.paused       # until somebody resumes the print
        store = {
            # A cancel is FAILED with Bambu's cancel code, as the X1C and the A1 mini report it (bambu.CANCEL_ERRORS)
            "gcode_state": gcode_state,
            "print_error": RUNOUT_ERROR if runout else CANCEL_ERRORS[0] if self.cancelled else 0,
            "subtask_name": self.filename if self.active or self.finished or self.cancelled else "",
            "mc_percent": 100 if self.finished else round(progress * 100),
            "mc_remaining_time": 0 if self.finished else round((1 - progress) * self.total_s / 60),
            "gcode_start_time": str(int(time.time() - progress * self.total_s)),
            # A finished print stays at its last layer, as a real Bambu printer's FINISH report does
            "layer_num": 180 if self.finished else int(progress * 180), "total_layer_num": 180,
            "nozzle_temper": self._temp(nozzle), "nozzle_target_temper": nozzle,
            "bed_temper": self._temp(bed, phase=1), "bed_target_temper": bed, "chamber_temper": 31,
            "cooling_fan_speed": str(round(self.fans.get("part", 0.7 if self.active else 0) * 15)),
            "big_fan1_speed": str(round(self.fans.get("aux", 0.3 if self.active else 0) * 15)),
            "big_fan2_speed": str(round(self.fans.get("chamber", 0.2 if self.active else 0) * 15)),
            "nozzle_diameter": "0.4",
            "spd_lvl": self.level, "spd_mag": SPEED_MODES[self.level][1],
            "lights_report": [{"node": "chamber_light", "mode": "on" if self.light else "off"}],
            "xcam": dict(XCAM.get(self.model, {})), "hms": [],
        }
        if runout:
            store["stg_cur"] = 6                                                 # Bambu's stage "filament ran out"
        if self.model == "x1":            # a classic AMS: 31 % humidity; each tray names its filament's nozzle range
            store["ams"] = {"ams": [{"id": "0", "humidity": "3", "humidity_raw": "31", "temp": "24.6", "dry_time": 0,
                                     "tray": [{"id": str(i), "tray_type": t, "tray_color": c,
                                               "tray_sub_brands": s, "remain": r, **DEMO_NOZZLE.get(t, {}),
                                               **self.tags.get(i, {})}
                                              for i, (t, c, s, r) in enumerate(self.trays)]}]}
        else:
            store["vt_tray"] = {"tray_type": self.external[0], "tray_color": self.external[1]}
        objects = DEMO_BAMBU_OBJECTS.get(self.model, []) if self.active else []
        store["s_obj"] = sorted(int(i) for i in self.skipped)        # what the printer reports as left out
        if self.model == "a1mini":      # newer firmware reports its usage hours; the demo X1C stands for older firmware,
            store["printer"] = {"print_time": 412}        # its hours are entered (DEMO_PRINTERS)
        if self.cfg.get("cameras") == 2 and self.cfg.get("camera", True) is not False:
            store["ipcam"] = {"support_liveview_cams": list(bambu_liveview.CAMERA_IDS), "current_liveview": self.camera_id}
        self.raw = ("bambu", store)
        map_report(self.state, store, self.model, texts=self._texts)
        self.state.objects = [PrintObject(id=ident, name=name, center=[cx, cy], polygon=poly, skipped=ident in self.skipped)
                              for ident, name, cx, cy, poly in objects]

    @staticmethod
    def _texts(kind: str, code: str) -> str:
        """The demo's own text for its one print error: it stays offline and does not load Bambu's texts."""
        return tr("Filament ran out") if (kind, code) == ("error", f"{RUNOUT_ERROR:08X}") else ""

    def _swap(self) -> None:
        """Only with spool_swap_s in the demo X1C's settings: that many seconds after the start, the spool without a
        tag in AMS slot 4 is taken out, and another one goes in SWAP_EMPTY_S later – so AMPI asks which spool it is."""
        if self.swap_at is None or time.time() < self.swap_at:
            return
        if time.time() < self.swap_at + SWAP_EMPTY_S:
            self.trays[3][0] = ""
        else:
            self.trays[3] = ["PLA", "F57C00FF", "PLA Basic", 100]
            self.swap_at = None

    async def run(self) -> None:
        while True:
            self.refresh()
            self.publish()
            await asyncio.sleep(2)

    # --- Commands (simulation only) -----------------------------------
    async def pause(self) -> None:
        if not self.active:
            raise PrinterError(tr("Nothing is printing."))
        self.progress0, self.paused = self._progress(), True
        self.refresh()
        self.publish()

    async def resume(self) -> None:
        self.started, self.paused, self.scenario = time.time(), False, "printing"
        self.refresh()
        self.publish()

    async def cancel(self) -> None:
        self.active, self.paused, self.finished, self.cancelled = False, False, False, True
        self.skipped.clear()
        self.refresh()
        self.publish()

    async def emergency_stop(self) -> None:
        if self.model not in KLIPPER_MODELS:
            await super().emergency_stop()
        self.active, self.paused, self.halted = False, False, True
        self.targets = {heater.id: 0.0 for heater in self.state.heaters}
        self._changed()

    async def firmware_restart(self) -> None:
        if self.model not in KLIPPER_MODELS:
            await super().firmware_restart()
        self.halted = self.cancelled = False       # Klipper's restart starts print_stats afresh
        self._changed()

    async def snapshot(self) -> tuple[bytes, str] | None:
        """A drawn camera picture (PNG): the bed, the part growing with the progress, the print head moving to and fro
        while it prints, dark with the light off."""
        if self.cfg.get("camera", True) is False:
            return None
        progress = self._progress() if self.active else 0.0
        lit = self.light is not False
        rects = [(0, 0, CAM_W, CAM_H, (43, 47, 54) if lit else (11, 12, 14)),       # chamber
                 (60, 236, 360, 10, (90, 95, 104))]                                  # bed
        height = round(110 * progress)
        if height:
            rects.append((180, 236 - height, 120, height, (61, 139, 253)))          # the part
        head_x = 240 + round(70 * math.sin(time.time() / 2)) if self.active and not self.paused else 240
        head_y = (226 - height) if self.active else 120
        if self.state.camera_view == "birdseye":     # the second camera looks down on the bed: plate, part, head
            side = round(60 * progress)
            rects = rects[:1] + [(140, 35, 200, 200, (90, 95, 104))]
            if side:
                rects.append((240 - side // 2, 135 - side // 2, side, side, (61, 139, 253)))
            rects.append((head_x - 15, 120, 30, 30, (154, 160, 168)))
            return demo_png(rects), "image/png"
        rects += [(head_x - 18, head_y - 36, 36, 30, (154, 160, 168)), (head_x - 5, head_y - 6, 10, 6, (212, 173, 82))]
        return demo_png(rects), "image/png"

    async def skip_objects(self, ids: list[str]) -> None:
        self.skipped.update(ids)
        self._changed()

    async def set_temperature(self, heater_id: str, target: float) -> None:
        heater, target = check_target(self.state, heater_id, target)
        self.targets[heater.id] = target

    async def set_fan(self, fan_id: str, speed: float) -> None:
        fan, speed = check_speed(self.state, fan_id, speed)
        u1_part_fan = fan.id == "fan" and self.model == "u1"
        self.fans[U1_FANS.get(self.tool, "fan") if u1_part_fan else fan.id] = speed

    async def heaters_off(self) -> None:
        for heater in self.state.heaters:
            if heater.settable:
                self.targets[heater.id] = 0.0

    def _changed(self) -> None:
        self.refresh()
        self.publish()

    async def jog(self, axis: str, distance: float) -> None:
        if axis not in self.homed:
            raise PrinterError(tr("Home the printer first."))
        i = "xyz".index(axis)
        self.pos[i] = round(min(max(self.pos[i] + distance, 0.0), float(self.volume[i])), 2)
        self._changed()

    async def home(self) -> None:
        self.pos = [0.0, 0.0, float(self.volume[2])] if self.model == "u1" else [0.0, 0.0, 10.0]
        self.homed = "xyz"
        self._changed()

    async def extrude(self, heater_id: str, length: float) -> None:
        if self.model == "u1" and heater_id and heater_id != self.tool:
            raise PrinterError(tr("Only the active head can extrude. Switch heads on the printer first."))

    async def set_speed(self, level: int) -> None:
        self.level = level
        self._changed()

    async def set_light(self, on: bool) -> None:
        self.light = on
        self._changed()

    async def select_camera(self, view: str) -> None:
        self.camera_id = bambu_liveview.switch_request(self.state.camera_views, view, "0")["camera"]["camera_id"]
        self._changed()

    def status(self) -> dict:
        return self.raw[1] if self.raw is not None and self.raw[0] == "moonraker" else {}

    def tool_slots(self) -> dict[int, str]:
        status = self.status()
        return mmu_tools(status) if status else super().tool_slots()

    def check_kind(self) -> str:
        """Checked like the printer it plays: the demo U1 and Vorons like Klipper printers, the others like Bambu's."""
        return "moonraker" if self.model in KLIPPER_MODELS else "bambu"

    # --- Sending and the AMS of a demo Bambu printer (in memory, with BambuPrinter's checks) ----------
    def slot_proposal(self, tools: list[dict]) -> dict[str, str]:
        return BambuPrinter.slot_proposal(self, tools) if self.card is not None else super().slot_proposal(tools)

    def filament_mapping(self, tools: list[dict], chosen: dict | None) -> tuple[object, list[str]]:
        if self.card is None:
            return super().filament_mapping(tools, chosen)
        return BambuPrinter.filament_mapping(self, tools, chosen)

    def slot_options(self) -> dict | None:
        if self.card is not None:
            return BambuPrinter.slot_options(self)
        return mmu_slot_options() if self.model in KLIPPER_WITH_MMU else None

    def slot_suggestion(self, material: str, color: str) -> tuple[str, str]:
        if self.card is not None:
            return BambuPrinter.slot_suggestion(self, material, color)
        return mmu_slot_suggestion(material, color) if self.model in KLIPPER_WITH_MMU else ("", "")

    def check_slot(self, slot: str, material: str, color: str) -> tuple[str, str, str, str]:
        if self.card is not None:
            return BambuPrinter.check_slot(self, slot, material, color)
        if self.model in KLIPPER_WITH_MMU:
            return check_mmu_slot(self.state, slot, material, color)
        return super().check_slot(slot, material, color)

    async def set_slot(self, slot: str, material: str, color: str) -> None:
        if self.card is None and self.model not in KLIPPER_WITH_MMU:
            return await super().set_slot(slot, material, color)
        if self.card is None:                 # a demo Happy Hare unit: remembers the gate, sends nothing
            _label, material, color, _name = self.check_slot(slot, material, color)
            if self.state.status in ACTIVE:
                raise PrinterError(tr("The printer is busy."))
            script = mmu_slot_script(self.status(), slot, material, color)
            log.debug("%s: would send %s", self.state.name, script.replace("\n", " / "))
            gate = int(GATE_SLOT.fullmatch(slot).group(1))
            self.gates["gate_material"][gate] = material.upper()
            self.gates["gate_color"][gate] = color[1:].lower()
            return self._changed()
        _label, material, color, _name = self.check_slot(slot, material, color)
        if self.state.status in ACTIVE:
            raise PrinterError(tr("The printer is busy."))
        tray_type = SLOT_TYPES[material][0]
        if slot == "ext":
            self.external = [tray_type, color[1:] + "FF"]
        else:
            index = int(slot.split("-")[1]) - 1
            self.trays[index] = [tray_type, color[1:] + "FF", material, self.trays[index][3] if self.trays[index][0] else 100]
            self.tags.pop(index, None)                 # a spool entered by hand carries no tag
        self._changed()

    async def upload(self, filename: str, data: bytes) -> None:
        if self.card is None:
            return await super().upload(filename, data)
        if self.state.status in ACTIVE:
            raise PrinterError(tr("The printer is already printing."))
        self.card[self.upload_path(filename)] = (len(data), time.time())
        self.sent[filename] = data

    # --- Storage of a demo Bambu printer (in memory, like BambuPrinter over FTPS) ---------------
    def upload_path(self, filename: str) -> str:
        return "/" + filename if self.card is not None else ""

    def cache_folder(self) -> str:
        return "/cache" if self.card is not None else ""

    def storage_folders(self) -> list[tuple[str, str]]:
        return [(path, tr_marked(label)) for path, label in STORAGE_FOLDERS] if self.card is not None else []

    async def list_storage(self, folders: list[str] | None = None) -> list[dict]:
        if self.card is None:
            return await super().list_storage(folders)
        result = []
        for path, label in self.storage_folders():
            if folders and path not in folders:
                continue
            files = [{"name": p.rpartition("/")[2], "path": p, "size": size, "modified": modified}
                     for p, (size, modified) in self.card.items() if (p.rpartition("/")[0] or "/") == path]
            result.append({"path": path, "label": label, "files": files})
        return result

    async def delete_storage(self, paths: list[str]) -> list[str]:
        if self.card is None:
            return await super().delete_storage(paths)
        paths = [BambuPrinter._storage_path(p) for p in paths]
        return [p for p in paths if self.card.pop(p, None) is not None]

    async def read_storage(self, path: str):
        if self.card is None:
            raise NotSupported(tr("AMPI cannot manage the storage of this printer."))
        path = BambuPrinter._storage_path(path)
        if path not in self.card:
            raise PrinterError(tr("File “{file}” does not exist on the printer.", file=path))
        data = demo_gcode(next(iter(DEMO_FILES)))         # stands in for the file: the demo card has no content
        yield len(data)
        for start in range(0, len(data), 4096):
            yield data[start:start + 4096]

    async def list_files(self) -> list[dict]:
        now = time.time()
        return [{"name": name, "size": len(demo_gcode(name)), "modified": now - i * 86400}
                for i, name in enumerate(DEMO_FILES)]

    async def download(self, filename: str) -> bytes:
        if filename in self.sent:
            return self.sent[filename]
        if filename not in DEMO_FILES:
            raise PrinterError(tr("File “{file}” does not exist on the printer.", file=filename))
        return demo_gcode(filename)

    async def start_print(self, filename: str, mappings: dict | None = None, leveling: bool = False,
                          plate: int | None = None, flow_cali: bool = False) -> None:
        if self.state.status in ACTIVE:
            raise PrinterError(tr("The printer is already printing."))
        self.filename, self.active, self.paused, self.finished, self.cancelled = filename, True, False, False, False
        self.progress0, self.started, self.scenario = 0.0, time.time(), "printing"
        self.short = filename in self.sent
        self.total_s = SENT_JOB_S * SPEED if self.short else self.model_s
        self.sent_trays = start_trays(mappings) if self.short and self.card is not None and mappings else {}
        self.sent_plate, self._plate = plate, None
        self.sent_flow_cali = bool(flow_cali)
        self.skipped.clear()

    # --- What a sent print used (demo Bambu printers, like BambuPrinter.print_usage) -------------------------------
    async def print_usage(self, filename: str) -> list[dict] | None:
        """The grams of each filament from the plate of the file AMPI sent, the trays as its start chose them; None
        for the demo's own prints (no file behind them) and for printers the G-code check reads (Klipper)."""
        plate = await self._sent_plate_of(filename)
        if plate is None or not plate.filaments:
            return None
        return [{"index": index, "used_g": used, "slot": self.sent_trays.get(index)}
                for index, used in sorted(plate.filaments.items()) if used > 0]

    async def skipped_share(self, filename: str, skipped: dict[str, int | None],
                            end_layer: int | None = None) -> dict[int, float] | None:
        plate = await self._sent_plate_of(filename)
        return plate.use.left_out(skipped, end_layer) if plate is not None and plate.use is not None else None

    async def printed_share(self, filename: str, end_layer: int) -> dict[int, float] | None:
        plate = await self._sent_plate_of(filename)
        return plate.use.printed_share(end_layer) if plate is not None and plate.use is not None else None

    async def _sent_plate_of(self, filename: str) -> PlateObjects | None:
        """The plate of the sent print that runs or ended last, if filename names it (read once, in a thread)."""
        if self.card is None or not self.short or self.filename not in self.sent:
            return None
        if str(filename or "").rpartition("/")[2] != self.filename.rpartition("/")[2]:
            return None
        if self._plate is None or self._plate[0] != self.filename:
            try:
                plate = await asyncio.to_thread(read_plate, io.BytesIO(self.sent[self.filename]), self.sent_plate)
            except Exception as exc:          # not a sliced 3MF, several plates without a hint …
                log.info("%s: no filament use for %s: %s", self.state.name, self.filename, exc)
                plate = None
            self._plate = (self.filename, plate)
        return self._plate[1]


class DemoMarlinPrinter(DemoTerminalMixin, PrinterDriver):
    """The demo Marlin printer over USB (ADR 0007 stage 1): offline until Connect, then an SD list and a print
    that runs. No serial port is ever opened; Connect and Disconnect only change the simulated state."""

    kind = "marlin"
    SD_FILES = ("BENCHY~1.GCO", "GEARBO~1.GCO")

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        self.state.kind = "marlin"
        self.state.can_list_files = True
        self.state.can_emergency_stop = True
        # Read only, as on a real Marlin: set_temperature, set_fan and heaters_off below refuse (BEFUNDE B2)
        self.state.heaters = [Heater("hotend", tr("Nozzle"), "nozzle", settable=False),
                              Heater("bed", tr("Bed"), "bed", settable=False)]
        self.state.message = tr("Not connected. Use Connect in the Control tab to open the port.")
        self._printing = False
        self._paused = False
        self._started = 0.0

    def _demo_terminal_family(self) -> str:
        return "marlin"       # DemoMarlinPrinter imitates a Marlin board over USB (its kind)

    def start_check_mode(self, filename: str = "") -> str:
        return "unchecked"       # like a real Marlin SD card: AMPI cannot read the file back to check it

    # What M105 reports: nothing while the port is closed, room temperature when idle (no target); a print heats to
    # its targets and keeps them while paused (M25 leaves the heaters on), and cools down when it ends
    TEMPS = ((22.0, 210.0, 15.0), (21.0, 60.0, 5.0))     # room, print target, change per poll: hotend, bed

    def _set_temps(self) -> None:
        for heater, (room, hot, step) in zip(self.state.heaters, self.TEMPS):
            if not self.state.online:
                heater.actual = heater.target = None
                continue
            heater.target = hot if self._printing else None
            goal, now = heater.target or room, room if heater.actual is None else heater.actual
            heater.actual = min(goal, now + step) if goal >= now else max(goal, now - step / 3)

    async def start(self) -> None:
        self._stopping = False
        self.state.online, self.state.status = False, "offline"
        self.publish()

    async def run(self) -> None:
        while not self._stopping:
            if self._printing and not self._paused:
                self.state.progress = min(0.99, (time.time() - self._started) / 600.0)
                self.state.elapsed_s = time.time() - self._started
            self._set_temps()
            self.publish()
            await asyncio.sleep(2)

    async def reconnect(self) -> bool:
        self.state.online, self.state.status = True, "standby" if not self._printing else "printing"
        self.state.message, self.state.error = "", ""
        self._set_temps()
        self.publish()
        return True

    async def close(self) -> None:
        self.state.online, self.state.status, self.state.progress = False, "offline", None
        self.state.filename = ""
        self._printing = self._paused = False
        self.state.message = tr("Not connected. Use Connect in the Control tab to open the port.")
        self._set_temps()
        self.publish()

    async def list_files(self) -> list[dict]:
        if not self.state.online:
            raise PrinterError(tr("The printer is not connected."))
        now = time.time()
        return [{"name": name, "size": 100000 + i * 50000, "modified": now - i * 86400}
                for i, name in enumerate(self.SD_FILES)]

    async def start_print(self, filename: str, guard=None) -> None:
        if not self.state.online:
            raise PrinterError(tr("The printer is not connected."))
        if filename not in self.SD_FILES:
            raise PrinterError(tr("File “{file}” does not exist on the printer.", file=filename))
        if guard is not None:
            guard()
        self._printing, self._paused = True, False
        self._started = time.time()
        self.state.status, self.state.filename, self.state.progress = "printing", filename, 0.0
        self._set_temps()
        self.publish()

    async def pause(self) -> None:
        if self._printing:
            self._paused, self.state.status = True, "paused"
            self.publish()

    async def resume(self, guard=None) -> None:
        if guard is not None:
            guard()
        if self._printing:
            self._paused, self.state.status = False, "printing"
            self.publish()

    async def cancel(self) -> None:
        self._printing = self._paused = False
        # Like the real driver after its confirming M27: "cancelled" until the next print, the file name cleared
        self.state.status, self.state.filename, self.state.progress = "cancelled", "", None
        self._set_temps()
        self.publish()

    async def emergency_stop(self) -> EmergencyStopResult:
        # Like the real Marlin driver (ADR 0007): M112 is only written, the halt is unconfirmed, and the printer
        # goes offline; the user power-cycles it and Connects again. No confirmed stop or job state is published.
        if not self.state.online:
            return EmergencyStopResult("failed", tr("The port is not open: switch the printer off at the power switch."))
        self._printing = self._paused = False
        self.state.online, self.state.status, self.state.progress = False, "offline", None
        self.state.message = tr("Emergency stop (M112) was written; the halt is unconfirmed. Check the printer and "
                                "switch it off at the power switch if it is still moving or heating. Then switch the "
                                "printer off and on again and Connect.")
        self._set_temps()
        self.publish()
        return EmergencyStopResult("sent")

    async def heaters_off(self) -> None:
        raise NotSupported(tr("AMPI cannot switch off the heaters of a Marlin printer over USB in stage 1: "
                              "switch the heaters off at the printer's display or at the power switch."))

    async def set_temperature(self, heater_id: str, target: float) -> None:
        raise NotSupported(tr("AMPI cannot switch off the heaters of a Marlin printer over USB in stage 1: "
                              "switch the heaters off at the printer's display or at the power switch."))

    async def set_fan(self, fan_id: str, speed: float) -> None:
        raise NotSupported(tr("This printer has no fans AMPI can switch."))


class DemoOctoPrintPrinter(PrinterDriver):
    """The OctoPi of the demo search, once paired (ampi serve --demo): a simulated OctoPrint printer. Nothing is
    reached over the network, so the demo stays a demo (setup_api.demo); like the real driver it takes G-code
    files, starts, pauses and cancels them, and leaves the heaters to OctoPrint."""

    kind = "octoprint"
    PRINT_S = 900.0           # a demo print takes 15 minutes

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        self.state.kind = "octoprint"
        self.state.can_upload = True
        self.state.can_list_files = False
        self.state.can_control = True
        self.state.heaters = [Heater("tool0", tr("Nozzle"), "nozzle", 24.0, 0.0, settable=False),
                              Heater("bed", tr("Bed"), "bed", 23.0, 0.0, settable=False)]
        self._files: set[str] = set()
        self._printing = self._paused = False
        self._started = 0.0

    async def run(self) -> None:
        self.state.online, self.state.status, self.state.message = True, "standby", ""
        while not self._stopping:
            nozzle, bed = self.state.heaters
            if self._printing:
                nozzle.actual, nozzle.target, bed.actual, bed.target = 205.0, 205.0, 60.0, 60.0
                if not self._paused:
                    self.state.elapsed_s = time.time() - self._started
                    self.state.progress = min(0.99, self.state.elapsed_s / self.PRINT_S)
                    self.state.remaining_s = max(0.0, self.PRINT_S - self.state.elapsed_s)
            else:
                nozzle.actual, nozzle.target, bed.actual, bed.target = 24.0, 0.0, 23.0, 0.0
            self.publish()
            await asyncio.sleep(2)

    async def upload(self, filename: str, data: bytes) -> None:
        if not filename.lower().endswith(".gcode"):
            raise PrinterError(tr_marked(GCODE_ONLY))
        self._files.add(filename)

    async def start_print(self, filename: str, mappings=None, leveling: bool = False,
                          plate: int | None = None, flow_cali: bool = False) -> None:
        if self.state.status in ACTIVE:
            raise PrinterError(tr("The printer is already printing."))
        if filename not in self._files:
            raise PrinterError(tr("File “{file}” does not exist on the printer.", file=filename))
        self._printing, self._paused, self._started = True, False, time.time()
        self.state.status, self.state.filename, self.state.progress = "printing", filename, 0.0
        self.publish()

    async def pause(self) -> None:
        if self._printing:
            self._paused, self.state.status = True, "paused"
            self.publish()

    async def resume(self, guard=None) -> None:
        if guard is not None:
            guard()
        if self._printing:
            self._paused, self.state.status = False, "printing"
            self.publish()

    async def cancel(self) -> None:
        self._printing = self._paused = False
        self.state.status, self.state.filename, self.state.progress = "cancelled", "", None
        self.state.elapsed_s = self.state.remaining_s = None
        self.publish()

    async def set_temperature(self, heater_id: str, target: float) -> None:
        raise NotSupported(tr("This printer's heaters cannot be set from AMPI."))

    async def set_fan(self, fan_id: str, speed: float) -> None:
        raise NotSupported(tr("This printer's fan cannot be set from AMPI."))

    async def heaters_off(self) -> None:
        raise NotSupported(tr("This printer's heaters cannot be set from AMPI."))
