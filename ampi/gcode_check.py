"""G-code check before printing.

Reads slicer settings, header data and all moves of a .gcode or .3mf file and reports issues: wrong
printer profile, printing outside the build volume, temperatures outside the material range, extruding
with a cold nozzle, excessive volumetric flow, missing filament and so on.
The result is a plain dict so it can go to the web interface and the AI as JSON. Finding levels and the
verdict use the codes "fehler" (error), "warnung" (warning) and "hinweis" (note).
"""

from __future__ import annotations

import base64
import io
import math
import re
import time
import zipfile

from .i18n import tr
from .object_use import ObjectUse, object_key
from .speech import farbname

MAX_BYTES = 400 * 1024 * 1024

# General guide values (nozzle min/max, bed min/max in °C) if the slicer profile has no limits of its own.
# The order matters: longer abbreviations first, so PETG does not count as PET and PCTG not as PC.
MATERIALS = {
    "PCTG": (230, 270, 60, 90),
    "PETG": (215, 270, 50, 90),
    "PET": (220, 270, 50, 90),
    "PLA": (185, 235, 0, 70),
    "ABS": (230, 275, 80, 115),
    "ASA": (235, 280, 80, 115),
    "HIPS": (220, 250, 80, 110),
    "PC": (250, 310, 90, 120),
    "PA": (250, 310, 0, 110),
    "TPU": (200, 245, 0, 70),
    "PVA": (180, 225, 0, 70),
    "PP": (210, 260, 0, 110),
}
WARPING = ("ABS", "ASA", "PC", "PA", "HIPS")
MIN_EXTRUDE_TEMP = 170

# Printer models: key, pattern in the slicer profile, build volume (x, y, z), open frame
MODELS = [
    ("a1mini", re.compile(r"a1\s*mini"), (180, 180, 180), True),
    ("a1", re.compile(r"\ba1\b"), (256, 256, 256), True),
    ("p1", re.compile(r"\bp1[ps]?\b"), (256, 256, 256), None),
    ("p2", re.compile(r"\bp2s?\b"), (256, 256, 256), False),
    ("x1", re.compile(r"\bx1(c|e)?\b|x1 carbon"), (256, 256, 256), False),
    ("h2s", re.compile(r"\bh2s\b"), (340, 320, 340), False),
    ("h2c", re.compile(r"\bh2c\b"), (330, 320, 325), False),      # both nozzles together: 300 × 320 × 320
    ("h2", re.compile(r"\bh2d?\b"), (325, 320, 325), False),        # H2D and H2D Pro
    ("h3c", re.compile(r"\bh3c\b"), (330, 320, 325), False),
    ("p3c", re.compile(r"\bp3c\b"), (256, 256, 260), False),
    ("u1", re.compile(r"snapmaker u1|\bu1\b"), (270, 270, 270), False),
    ("creator5pro", re.compile(r"creator\s*5\s*pro"), (256, 256, 256), False),
    ("creator5", re.compile(r"creator\s*5\b"), (256, 256, 256), True),
]
MODEL_NAMES = {"a1mini": "Bambu Lab A1 mini", "a1": "Bambu Lab A1", "p1": "Bambu Lab P1", "p2": "Bambu Lab P2S",
               "x1": "Bambu Lab X1", "h2": "Bambu Lab H2D", "h2s": "Bambu Lab H2S", "h2c": "Bambu Lab H2C",
               "h3c": "Bambu Lab H3C", "p3c": "Bambu Lab P3C", "u1": "Snapmaker U1",
               "creator5": "FlashForge Creator 5", "creator5pro": "FlashForge Creator 5 Pro"}
# one head per filament, no purging between colors (H3C/P3C: SwapTek tool changer)
TOOL_CHANGERS = ("u1", "creator5", "creator5pro", "h3c", "p3c")
KLIPPER_KINDS = ("moonraker", "flashforge")            # FlashForge runs Klipper behind its own interface
# Slots AMPI shows but cannot start a print from: the external spools of a Bambu H2 (bambu.NOZZLE_SPOOLS)
DISPLAY_ONLY_SLOTS = ("ext-l", "ext-r")
HEAD_KINDS = ("moonraker", "flashforge", "reprap")      # one heater per print head, filament per head
RRF_FLAVORS = ("reprapfirmware", "reprap")
BAMBU_ONLY = ("M620", "M621", "M1002", "G29.2", "M622", "M623")
# Filament that never reaches a part: Bambu Studio marks each purge after a filament change with FLUSH_START/FLUSH_END
# and its prime tower with WIPE_TOWER_START/WIPE_TOWER_END; the Orca family and PrusaSlicer name the tower's feature
TOWER_FEATURES = ("prime tower", "wipe tower")
# Bambu Studio's object labels; Klipper's are the commands EXCLUDE_OBJECT_START and EXCLUDE_OBJECT_END
OBJECT_START = "start printing object, unique label id:"
OBJECT_STOP = "stop printing object, unique label id:"

# Settings that are of interest for an AI review
REVIEW_KEYS = (
    "layer_height", "initial_layer_print_height", "wall_loops", "top_shell_layers", "bottom_shell_layers",
    "sparse_infill_density", "sparse_infill_pattern", "enable_support", "support_type", "support_threshold_angle",
    "brim_type", "brim_width", "seam_position", "ironing_type", "outer_wall_speed", "inner_wall_speed",
    "sparse_infill_speed", "initial_layer_speed", "travel_speed", "default_acceleration", "nozzle_temperature",
    "nozzle_temperature_initial_layer", "hot_plate_temp", "textured_plate_temp", "cool_plate_temp",
    "eng_plate_temp", "curr_bed_type", "fan_min_speed", "fan_max_speed", "close_fan_the_first_x_layers",
    "retraction_length", "z_hop", "filament_flow_ratio", "pressure_advance", "enable_pressure_advance",
    "filament_max_volumetric_speed", "enable_prime_tower", "slow_down_layer_time", "chamber_temperature",
    "nozzle_diameter", "elefant_foot_compensation", "detect_overhang_wall", "overhang_speed_classic",
    "spiral_mode",
)


class GcodeError(ValueError):
    pass


def material_key(name: str) -> str:
    text = (name or "").strip().upper()
    if text.startswith("TPE"):
        return "TPU"
    for key in MATERIALS:
        if text.startswith(key):
            return key
    return ""


# Colours that differ this much (CIE76 ΔE in L*a*b*) look clearly different: black and dark grey stay below it,
# black and wine red or red and orange lie above. Below 40, a slicer's placeholder colour would cause noise.
COLOR_DIFFERENT = 40.0


def _lab(color: str) -> tuple[float, float, float] | None:
    """CIE L*a*b* (D65) of a #RRGGBB colour, or None. Lab distances follow what the eye sees, RGB ones do not."""
    match = re.fullmatch(r"#?([0-9a-fA-F]{6})(?:[0-9a-fA-F]{2})?", (color or "").strip())
    if not match:
        return None
    rgb = [int(match.group(1)[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb)
    xyz = ((0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047, 0.2126 * r + 0.7152 * g + 0.0722 * b,
           (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883)
    fx, fy, fz = (t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116 for t in xyz)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def color_distance(a: str, b: str) -> float | None:
    """How different two colours look (ΔE); None if one of them is not a #RRGGBB colour."""
    la, lb = _lab(a), _lab(b)
    return None if la is None or lb is None else math.dist(la, lb)


# Filaments with more than one colour: "gradient" changes colour along the filament (rainbow, SpoolmanDB
# "longitudinal", Bambu ctype 0), "multi" has its colours side by side (dual/tri colour, "coaxial", Bambu ctype 1).
COLOR_TYPES = ("single", "gradient", "multi")
MAX_COLORS = 8


def color_list(value) -> list[str]:
    """#RRGGBB colours, upper case, from a list or a text ("#FF0000 #00FF00", also 8-digit RGBA); at most MAX_COLORS."""
    items = value if isinstance(value, (list, tuple)) else re.split(r"[\s,;]+", str(value or ""))
    out = []
    for item in items:
        match = re.fullmatch(r"#?([0-9a-fA-F]{6})(?:[0-9a-fA-F]{2})?", str(item or "").strip())
        if match:
            out.append("#" + match.group(1).upper())
    return out[:MAX_COLORS]


def color_type(value, count: int) -> str:
    """One of COLOR_TYPES; "single" for fewer than two colours."""
    return "single" if count < 2 else value if value in ("gradient", "multi") else "multi"


def colors_of(item) -> list[str]:
    """Every colour a filament, spool or slicer filament shows: its colour list, else its one colour. Takes dicts and
    objects."""
    get = item.get if isinstance(item, dict) else (lambda key, default=None: getattr(item, key, default))
    many = color_list(get("colors") or [])
    return many if len(many) > 1 else color_list(get("color") or "")[:1]


def set_distance(a: list[str], b: list[str]) -> float | None:
    """How different two sets of colours look: ΔE of their closest pair; None without colours."""
    gaps = [d for x in a for y in b if (d := color_distance(x, y)) is not None]
    return min(gaps) if gaps else None


def propose_slots(filaments: list[dict], tools: list[dict]) -> dict[str, str]:
    """The slot for each filament where the start chooses it (Bambu AMS), as Bambu Studio proposes it: a loaded one of
    the same material whose colour is nearest – its own colours and those of the library spool in it –, a different
    slot for each filament where there is one. {filament index: slot id}; filaments without such a slot are left out.
    An H2's external spools ("ext-l", "ext-r"), which AMPI only shows, are never proposed: a start cannot address them
    (bambu.filament_mapping refuses them)."""
    trays = [f for f in filaments if f.get("present") and f.get("slot") not in DISPLAY_ONLY_SLOTS]
    taken: set[str] = set()
    proposal: dict[str, str] = {}
    for tool in tools:
        same = [f for f in trays if not tool.get("material") or material_key(f.get("material", "")) == tool["material"]]
        if not same:
            continue

        def rank(f: dict) -> tuple:
            gap = set_distance(colors_of(tool), colors_of(f) + (colors_of(f["spool"]) if f.get("spool") else []))
            return (f["slot"] in taken, f["slot"] == "ext", gap if gap is not None else 999.0)
        best = min(same, key=rank)
        proposal[str(tool["index"])] = best["slot"]
        taken.add(best["slot"])
    return proposal


def color_words(item) -> str:
    """The colours of a filament in words: "Green", "a gradient of Red, Yellow and Blue", "multicolour Red/Black"."""
    colors = colors_of(item)
    get = item.get if isinstance(item, dict) else (lambda key, default=None: getattr(item, key, default))
    names = list(dict.fromkeys(n for n in map(farbname, colors) if n))
    if len(colors) < 2 or len(names) < 2:
        return names[0] if names else ""
    if color_type(get("color_type"), len(colors)) == "gradient":
        return tr("a gradient of {colors}", colors=", ".join(names))
    return tr("multicolour {colors}", colors="/".join(names))


def model_key(text: str) -> str:
    low = (text or "").lower()
    for key, pattern, _volume, _open in MODELS:
        if pattern.search(low):
            return key
    return ""


def model_info(key: str) -> tuple[tuple[int, int, int] | None, bool | None]:
    for k, _pattern, volume, open_frame in MODELS:
        if k == key:
            return volume, open_frame
    return None, None


def parse_duration(text: str) -> float | None:
    """'1d 2h 3m 4s' or '3h 34m' in seconds."""
    total, found = 0.0, False
    for value, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([dhms])", text or ""):
        total += float(value) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
        found = True
    return total if found else None


def _floats(text: str) -> list[float]:
    out = []
    for part in re.split(r"[,;]", text or ""):
        try:
            out.append(float(part.strip().rstrip("%")))
        except ValueError:
            pass
    return out


def _list(text: str) -> list[str]:
    """Slicer lists: filaments separated by ';', numbers mostly by ','. Strips quotes."""
    sep = ";" if ";" in (text or "") else ","
    return [p.strip().strip('"') for p in (text or "").split(sep)]


def _area(text: str) -> tuple[float, float, float, float] | None:
    """'0x0,256x0,256x256,0x256' → (min_x, min_y, max_x, max_y)."""
    pts = re.findall(r"(-?\d+(?:\.\d+)?)x(-?\d+(?:\.\d+)?)", text or "")
    if len(pts) < 3:
        return None
    xs, ys = [float(p[0]) for p in pts], [float(p[1]) for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _pick(values: list, index: int, default=None):
    if not values:
        return default
    return values[index] if index < len(values) else values[-1]


# --------------------------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------------------------

def extract_gcode(data: bytes, filename: str) -> tuple[str, dict]:
    """Returns the G-code text and extra info (plate, thumbnail) – also from .3mf projects."""
    if len(data) > MAX_BYTES:
        raise GcodeError(tr("The file is too large (over 400 MB)."))
    extra: dict = {"plates": [], "plate": None, "thumbnail": None}
    if data[:2] == b"PK":
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise GcodeError(tr("The 3MF file is damaged.")) from exc
        names = archive.namelist()
        plates = sorted((n for n in names if re.fullmatch(r"Metadata/plate_\d+\.gcode", n)),
                        key=lambda n: int(re.search(r"(\d+)", n).group(1)))
        if not plates:
            raise GcodeError(tr("The 3MF file contains no G-code. It was probably not sliced "
                                "(project file instead of “Export plate sliced file”)."))
        extra["plates"] = [int(re.search(r"(\d+)", n).group(1)) for n in plates]
        chosen = plates[0]
        extra["plate"] = extra["plates"][0]
        png = f"Metadata/plate_{extra['plate']}.png"
        if png in names:
            extra["thumbnail"] = "data:image/png;base64," + base64.b64encode(archive.read(png)).decode()
        raw = archive.read(chosen)
    else:
        raw = data
    if b"\x00" in raw[:4096]:
        raise GcodeError(tr("This is not a text G-code file (binary G-code is not supported)."))
    return raw.decode("utf-8", "replace"), extra


PLATE_GCODE = re.compile(r"Metadata/plate_(\d+)\.gcode")


def plate_numbers(data: bytes) -> list[int]:
    """The sliced plates of a 3MF (Metadata/plate_<n>.gcode), sorted; [] for anything else."""
    if data[:2] != b"PK":
        return []
    try:
        names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    except (zipfile.BadZipFile, OSError):
        return []
    return sorted(int(m.group(1)) for m in map(PLATE_GCODE.fullmatch, names) if m)


def plate_gcode(data: bytes, plate: int | None = None) -> bytes | None:
    """The G-code of one plate of a sliced 3MF, byte for byte: the given plate, else the first – the one extract_gcode
    checks. None for anything else (plain G-code, a damaged archive, a 3MF without G-code)."""
    if data[:2] != b"PK":
        return None
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        plates = sorted(int(m.group(1)) for m in map(PLATE_GCODE.fullmatch, archive.namelist()) if m)
        if not plates:
            return None
        return archive.read(f"Metadata/plate_{plate if plate in plates else plates[0]}.gcode")
    except (zipfile.BadZipFile, KeyError, OSError):
        return None


class _Scan:
    """One pass over all lines; collects settings, temperatures and movement statistics."""

    def __init__(self, track_objects: bool = False):
        # Each labelled object's filament per layer (see object_use), only when asked: after a print that left
        # objects out. The object and the printer's layer are followed always; that costs next to nothing.
        self.use = ObjectUse() if track_objects else None
        self.current_object: str | None = None
        self.reported_layer: int | None = None      # M73 L<n> or SET_PRINT_STATS_INFO CURRENT_LAYER=<n>
        self.config: dict[str, str] = {}
        self.header: dict[str, str] = {}
        self.slicer = ""
        self.lines = 0
        self.layers = 0
        self.layer_heights: list[float] = []
        self.max_z_marker = 0.0
        self.features: set[str] = set()
        self.objects: list[str] = []
        self.thumbs: list[tuple[int, str, str]] = []   # (width, MIME, base64)
        self._thumb: list[str] | None = None
        self._thumb_meta: tuple[int, str] = (0, "image/png")
        self.exec_start = self.exec_end = False
        self.end_macro = False
        self.bambu_cmds: set[str] = set()
        self.m73_total: float | None = None
        self.filament_changes = 0
        self.feature = ""
        self.flushing = self.on_tower = False
        # The filaments each labelled object is printed with (purges and the tower left out): a file printed object
        # by object needs no prime tower when no object has two colours. Noted only when object or tool changes.
        self.object_tools: dict[str, set[int]] = {}
        self._ot_object: str | None = None
        self._ot_tool = -1
        # Movement
        self.abs_xyz, self.rel_e = True, False
        self.x = self.y = self.z = self.e = 0.0
        self.feed = 1500.0
        self.tool = 0
        self.nozzle: dict[int, float] = {}
        self.bed = None
        self.bed_first = None
        self.bed_max = 0.0
        self.fan_on_in_print = False
        self.bbox = [math.inf, math.inf, -math.inf, -math.inf]
        self.max_z = 0.0
        self.tools: dict[int, dict] = {}
        self.cold_mm = 0.0
        self.diameters: list[float] = []
        self.limits: list[float] = []

    # --- Tools --------------------------------------------------------
    def _tool(self, index: int) -> dict:
        t = self.tools.get(index)
        if t is None:
            d = _pick(self.diameters, index, 1.75) or 1.75
            t = self.tools[index] = {"e": 0.0, "waste": 0.0, "temps": set(), "flow_max": 0.0, "time": 0.0,
                                     "over": 0.0, "flow_limit": _pick(self.limits, index),
                                     "area": math.pi * (d / 2) ** 2}
        return t

    def _set_nozzle(self, words: list[str], default_tool: int | None = None) -> None:
        tool, target = default_tool if default_tool is not None else self.tool, None
        for w in words:
            k = w[:1].upper()
            try:
                if k == "S":
                    target = float(w[1:])
                elif k == "T":
                    tool = int(float(w[1:]))
            except ValueError:
                pass
        if target is not None:
            self.nozzle[tool] = target

    # --- Comments -----------------------------------------------------
    def comment(self, line: str) -> None:
        body = line[1:].strip()
        if self._thumb is not None:
            if body.startswith("thumbnail") and body.endswith("end"):
                width, mime = self._thumb_meta
                self.thumbs.append((width, mime, "".join(self._thumb)))
                self._thumb = None
            else:
                self._thumb.append(body)
            return
        if not body:
            return
        first = body[0]
        if first == "t" and body.startswith("thumbnail") and " begin " in body:
            m = re.match(r"thumbnail(?:_(\w+))? begin (\d+)x(\d+)", body)
            if m:
                fmt = (m.group(1) or "PNG").upper()
                mime = {"PNG": "image/png", "JPG": "image/jpeg"}.get(fmt)
                self._thumb_meta = (int(m.group(2)), mime or "")
                self._thumb = []
            return
        if body in ("LAYER_CHANGE", "CHANGE_LAYER") or body.startswith("LAYER:"):
            self.layers += 1
            self.feature = ""
            return
        if first == "s" and body.startswith((OBJECT_START, OBJECT_STOP)):     # Bambu Studio's object labels
            self.current_object = object_key(body[len(OBJECT_START):]) if body.startswith(OBJECT_START) else None
            return
        if body.startswith(("TYPE:", "FEATURE:")):
            self.feature = body.split(":", 1)[1].strip().lower()
            self.features.add(self.feature)
            return
        if first in "FW" and body in ("FLUSH_START", "FLUSH_END", "WIPE_TOWER_START", "WIPE_TOWER_END"):
            if body.startswith("FLUSH"):         # a whole line only: the settings quote these markers inside text
                self.flushing = body == "FLUSH_START"
            else:
                self.on_tower = body == "WIPE_TOWER_START"
            return
        if body.startswith(("HEIGHT:", "LAYER_HEIGHT:")):
            try:
                self.layer_heights.append(float(body.split(":", 1)[1]))
            except ValueError:
                pass
            return
        if body.startswith(("Z:", "Z_HEIGHT:")):
            try:
                self.max_z_marker = max(self.max_z_marker, float(body.split(":", 1)[1]))
            except ValueError:
                pass
            return
        if body == "EXECUTABLE_BLOCK_START":
            self.exec_start = True
            return
        if body == "EXECUTABLE_BLOCK_END":
            self.exec_end = True
            return
        if body.startswith("generated by "):
            self.slicer = re.sub(r"\s+on \d{4}-\d{2}-\d{2}.*$", "", body[len("generated by "):]).strip()
            return
        if not self.slicer and re.fullmatch(r"(BambuStudio|OrcaSlicer|PrusaSlicer|Snapmaker Orca) [\d.]+", body):
            self.slicer = body
            return
        if " = " in body:
            key, _, value = body.partition(" = ")
            if re.fullmatch(r"[a-z0-9_]+", key):
                self.config[key] = value.strip()
                return
        # Header lines, sometimes several in one line: "model printing time: 1h 2m; total estimated time: 1h 9m"
        for part in body.split("; "):
            for sep in (" = ", ": "):
                if sep in part:
                    key, _, value = part.partition(sep)
                    self.header[key.strip().lower()] = value.strip()
                    break

    # --- Commands -----------------------------------------------------
    def command(self, line: str) -> None:
        words = line.split()
        cmd = words[0].upper()
        if cmd in ("G1", "G0", "G2", "G3"):
            self.move(cmd, words[1:])
        elif cmd == "G90":
            self.abs_xyz = True
        elif cmd == "G91":
            self.abs_xyz = False
        elif cmd == "M82":
            self.rel_e = False
        elif cmd == "M83":
            self.rel_e = True
        elif cmd == "G92":
            for w in words[1:]:
                k = w[:1].upper()
                try:
                    v = float(w[1:])
                except ValueError:
                    continue
                if k == "E":
                    self.e = v
                elif k == "X":
                    self.x = v
                elif k == "Y":
                    self.y = v
                elif k == "Z":
                    self.z = v
        elif cmd in ("M104", "M109"):
            self._set_nozzle(words[1:])
        elif cmd in ("M140", "M190"):
            for w in words[1:]:
                if w[:1].upper() == "S":
                    try:
                        self.bed = float(w[1:])
                    except ValueError:
                        pass
        elif cmd == "SET_HEATER_TEMPERATURE":
            params = dict(w.split("=", 1) for w in words[1:] if "=" in w)
            heater, target = params.get("HEATER", ""), params.get("TARGET")
            try:
                value = float(target)
            except (TypeError, ValueError):
                return
            m = re.fullmatch(r"extruder(\d*)", heater)
            if m:
                self.nozzle[int(m.group(1) or 0)] = value
            elif heater == "heater_bed":
                self.bed = value
        elif cmd == "M106":
            speed, port = 0.0, None
            for w in words[1:]:
                k = w[:1].upper()
                try:
                    if k == "S":
                        speed = float(w[1:])
                    elif k == "P":
                        port = int(float(w[1:]))
                except ValueError:
                    pass
            if speed > 0 and port in (None, 0, 1) and self.layers >= 1:
                self.fan_on_in_print = True
        elif cmd[0] == "T" and cmd[1:].isdigit():
            index = int(cmd[1:])
            if index < 64:          # Bambu uses T255/T1000 as special commands
                if self.layers and index != self.tool:
                    self.filament_changes += 1
                self.tool = index
        elif cmd == "M73":
            for w in words[1:]:
                k = w[:1].upper()
                if k == "R" and self.m73_total is None:
                    try:
                        self.m73_total = float(w[1:]) * 60
                    except ValueError:
                        pass
                elif k == "L" and w[1:].isdigit():          # Bambu Studio: the layer the printer shows
                    self.reported_layer = int(w[1:])
        elif cmd == "EXCLUDE_OBJECT_DEFINE":
            m = re.search(r"NAME=(\S+)", line)
            if m and len(self.objects) < 200:
                self.objects.append(m.group(1))
        elif cmd == "EXCLUDE_OBJECT_START":
            m = re.search(r"NAME=(\S+)", line)
            self.current_object = object_key(m.group(1)) if m else None
        elif cmd == "EXCLUDE_OBJECT_END":
            self.current_object = None
        elif cmd == "SET_PRINT_STATS_INFO":
            m = re.search(r"CURRENT_LAYER=(\d+)", line, re.I)
            if m:
                self.reported_layer = int(m.group(1))
        elif cmd in ("PRINT_END", "END_PRINT", "M84") or cmd.startswith("PRINT_END"):
            self.end_macro = True
        elif cmd in BAMBU_ONLY:
            self.bambu_cmds.add(cmd)

    def move(self, cmd: str, words: list[str]) -> None:
        nx = ny = nz = ne = nf = None
        i = j = 0.0
        for w in words:
            k = w[:1].upper()
            try:
                v = float(w[1:])
            except ValueError:
                continue
            if k == "X":
                nx = v
            elif k == "Y":
                ny = v
            elif k == "Z":
                nz = v
            elif k == "E":
                ne = v
            elif k == "F":
                nf = v
            elif k == "I":
                i = v
            elif k == "J":
                j = v
        if nf:
            self.feed = nf
        x0, y0, z0 = self.x, self.y, self.z
        if self.abs_xyz:
            x1 = nx if nx is not None else x0
            y1 = ny if ny is not None else y0
            z1 = nz if nz is not None else z0
        else:
            x1, y1, z1 = x0 + (nx or 0.0), y0 + (ny or 0.0), z0 + (nz or 0.0)
        de = 0.0
        if ne is not None:
            if self.rel_e or not self.abs_xyz:
                de = ne
                self.e += ne
            else:
                de = ne - self.e
                self.e = ne
        self.x, self.y, self.z = x1, y1, z1
        if de == 0.0:
            return
        tool = self._tool(self.tool)
        tool["e"] += de
        if self.use is not None:
            self.use.add(self.current_object, self.tool,
                         self.reported_layer if self.reported_layer is not None else self.layers, de)
        if self.flushing or self.on_tower or self.feature in TOWER_FEATURES:
            tool["waste"] += de                 # retractions count too, so they cancel out as in "e"
        if de <= 0:
            return
        target = self.nozzle.get(self.tool)
        if target is not None and target < MIN_EXTRUDE_TEMP:
            self.cold_mm += de
        if self.layers == 0:
            return                  # do not count the start sequence (purge lines)
        if self.current_object is not None and (self.current_object is not self._ot_object or self.tool != self._ot_tool) \
                and not (self.flushing or self.on_tower or self.feature in TOWER_FEATURES):
            self._ot_object, self._ot_tool = self.current_object, self.tool
            self.object_tools.setdefault(self.current_object, set()).add(self.tool)
        if target is not None:
            tool["temps"].add(target)
        if self.bed is not None:
            self.bed_first = self.bed if self.bed_first is None else self.bed_first
            self.bed_max = max(self.bed_max, self.bed)
        if cmd in ("G2", "G3") and (i or j):
            cx, cy = x0 + i, y0 + j
            r = math.hypot(i, j)
            a0, a1 = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
            sweep = a1 - a0
            if cmd == "G2" and sweep >= 0:
                sweep -= 2 * math.pi
            elif cmd == "G3" and sweep <= 0:
                sweep += 2 * math.pi
            dist = math.hypot(abs(sweep) * r, z1 - z0)
            xs = (x0, x1, cx - r, cx + r) if abs(sweep) > math.pi else (x0, x1)
            ys = (y0, y1, cy - r, cy + r) if abs(sweep) > math.pi else (y0, y1)
        else:
            dist = math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2)
            xs, ys = (x0, x1), (y0, y1)
        if dist < 0.05:
            return
        b = self.bbox
        b[0], b[1] = min(b[0], *xs), min(b[1], *ys)
        b[2], b[3] = max(b[2], *xs), max(b[3], *ys)
        self.max_z = max(self.max_z, z1)
        seconds = dist / (self.feed / 60.0) if self.feed > 0 else 0.0
        if seconds <= 0:
            return
        flow = de * tool["area"] / seconds
        tool["time"] += seconds
        if dist >= 2.0:
            tool["flow_max"] = max(tool["flow_max"], flow)
        limit = tool["flow_limit"]
        if limit and flow > limit * 1.05:
            tool["over"] += seconds


def _lines(text: str, chunk: int = 1 << 20):
    """Lines in chunks of about 1 MB: splitlines() over the whole text of a 100 MB file builds a list of
    millions of lines (several hundred MB); this way only the list of one chunk exists at a time."""
    start, size = 0, len(text)
    while start < size:
        end = text.find("\n", min(start + chunk, size))
        if end == -1:
            end = size
        yield from text[start:end].splitlines()
        start = end + 1


def scan(text: str, track_objects: bool = False) -> _Scan:
    s = _Scan(track_objects)
    # Orca/Snapmaker put the settings at the end, Bambu at the start: collect them up front so that
    # diameters and volumetric flow limits are known while reading the moves.
    for m in re.finditer(r"^; (filament_diameter|filament_max_volumetric_speed) = (.*)$", text, re.M):
        s.config[m.group(1)] = m.group(2).strip()
    s.diameters = _floats(s.config.get("filament_diameter", ""))
    s.limits = _floats(s.config.get("filament_max_volumetric_speed", ""))
    for raw in _lines(text):
        s.lines += 1
        if not raw:
            continue
        if raw[0] == ";":
            s.comment(raw)
            continue
        line = raw.split(";", 1)[0].strip() if ";" in raw else raw.strip()
        if not line:
            continue
        # Fast path for the most common lines (G0–G3); everything else goes through command()
        if line[0] in "Gg" and len(line) > 1 and line[1] in "0123" and (len(line) == 2 or line[2] == " "):
            s.move(line[:2].upper(), line[3:].split())
        else:
            s.command(line)
    return s


def object_use(data: bytes, filename: str = "") -> ObjectUse:
    """Each labelled object's filament per layer and tool in a print file (see object_use), for a print that left
    objects out. A pass of its own: the check does not collect it, so its reports stay small."""
    text, _extra = extract_gcode(data, filename)
    return scan(text, track_objects=True).use


# --------------------------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------------------------

def analyze(data: bytes, filename: str = "", target: dict | None = None) -> dict:
    """Checks a print file. target describes the target printer (see hub.gcode_target)."""
    started = time.monotonic()
    text, extra = extract_gcode(data, filename)
    s = scan(text)
    cfg = s.config
    findings: list[dict] = []

    def add(level: str, code: str, message: str) -> None:
        findings.append({"level": level, "code": code, "text": message})

    if not s.tools and s.layers == 0:
        raise GcodeError(tr("No print moves were found in the file."))

    types = _list(cfg.get("filament_type", ""))
    colors = _list(cfg.get("filament_colour", ""))
    # Bambu Studio 2.x: every filament's colours, separated by spaces, and their kind (0 gradient, 1 side by side)
    multi_colors = _list(cfg.get("filament_multi_colour", ""))
    color_kinds = _list(cfg.get("filament_colour_type", ""))
    vendors = _list(cfg.get("filament_vendor", ""))
    profiles = _list(cfg.get("filament_settings_id", ""))
    nozzle_d = _floats(cfg.get("nozzle_diameter", ""))
    range_low = _floats(cfg.get("nozzle_temperature_range_low", ""))
    range_high = _floats(cfg.get("nozzle_temperature_range_high", ""))
    densities = _floats(cfg.get("filament_density", "") or s.header.get("filament_density", ""))
    # Which extruder prints each slicer filament (Flash Studio and the Orca family, 1-based). The T numbers in the
    # G-code stay the filament numbers – a Creator 5 file prints filament 5 as T4 although the printer has four
    # heads – so the head comes from here. All or nothing: a skipped entry would shift every later filament.
    head_map = [p.strip() for p in re.split(r"[,;]", cfg.get("filament_map", "")) if p.strip()]
    head_map = [int(p) - 1 for p in head_map] if all(p.isdigit() and int(p) >= 1 for p in head_map) else []
    used_g_header = _floats(s.header.get("filament used [g]", "") or s.header.get("total filament weight [g]", ""))
    flavor = cfg.get("gcode_flavor", "").lower()
    printer_model = cfg.get("printer_model", "") or cfg.get("printer_settings_id", "")
    file_model = model_key(printer_model)

    # --- Filaments / tools ----------------------------------------------
    used = sorted(i for i, t in s.tools.items() if t["e"] > 1.0)
    tools = []
    for i in used:
        t = s.tools[i]
        typ = _pick(types, i, "") or ""
        key = material_key(typ)
        area = t["area"] or math.pi * (1.75 / 2) ** 2
        length_m = t["e"] / 1000
        density = _pick(densities, i, 1.24) or 1.24
        grams = _pick(used_g_header, i) if len(used_g_header) > i else length_m * 1000 * area / 1000 * density
        # The slicer's grams include the purges and the prime tower; their share of this filament's extrusion
        waste = grams * min(1.0, max(0.0, t["waste"] / t["e"])) if grams is not None else None
        temps = sorted(t["temps"])
        several = color_list(_pick(multi_colors, i, "") or "")
        several = several if len(several) > 1 else []
        kind = {"0": "gradient", "1": "multi"}.get(str(_pick(color_kinds, i, "") or "").strip(), "multi")
        tools.append({
            "index": i, "label": tr("Filament {n}", n=i + 1), "type": typ, "material": key,
            "color": (_pick(colors, i, "") or "").upper()[:7], "vendor": _pick(vendors, i, "") or "",
            "colors": several, "color_type": color_type(kind, len(several)),
            "profile": _pick(profiles, i, "") or "", "used_m": round(length_m, 2),
            "used_g": round(grams, 1) if grams is not None else None,
            "waste_g": round(waste, 1) if waste is not None else None,
            "temp_min": temps[0] if temps else None, "temp_max": temps[-1] if temps else None,
            "flow_max": round(t["flow_max"], 1), "flow_limit": t["flow_limit"],
            "flow_over_share": round(t["over"] / t["time"], 3) if t["time"] else 0.0,
            "nozzle": _pick(nozzle_d, i),
            "head": head_map[i] if i < len(head_map) else None,     # 0-based, from the slicer's filament_map
        })
    grams_total = sum(t["used_g"] or 0.0 for t in tools)
    waste_total = sum(t["waste_g"] or 0.0 for t in tools)

    # --- Completeness ---------------------------------------------------
    if s.exec_start and not s.exec_end:
        add("fehler", "truncated", tr("The file is incomplete (the print section ends mid-text). "
                                      "Please export or transfer it again."))
    elif not s.exec_start and not s.end_macro:
        add("warnung", "no_end", tr("The end of the file has no closing sequence (motors off/print end). "
                                    "The file may be truncated."))

    # --- Target printer -------------------------------------------------
    target = target or {}

    # The heads chosen for this print start (Snapmaker U1: the map table sent with the start), tool index → head
    head_map = {int(k): int(v) for k, v in (target.get("head_map") or {}).items()
                if str(k).isdigit() and str(v).lstrip("-").isdigit()}

    def head_of(tool: dict) -> int:
        """The print head (0-based) of a tool: the head chosen for this start, else on a FlashForge the slicer's
        filament_map (its firmware reads the T number as the filament number), elsewhere head n for tool n."""
        if tool["index"] in head_map:
            return head_map[tool["index"]]
        if target.get("kind") == "flashforge" and tool.get("head") is not None:
            return tool["head"]
        return tool["index"]

    t_model = target.get("model") or ""
    t_name = target.get("name") or tr("the printer")
    t_volume = target.get("volume") or model_info(t_model)[0]
    t_open = target.get("open_frame")
    if t_open is None and t_model:
        t_open = model_info(t_model)[1]
    if target:
        if file_model and t_model and file_model != t_model:
            add("fehler", "wrong_printer",
                tr("The file was sliced for “{profile}”, but {printer} is a {model}.",
                   profile=printer_model, printer=t_name, model=MODEL_NAMES.get(t_model, t_model)))
        elif file_model and not t_model and target.get("kind") == "moonraker" and file_model != "u1" \
                and MODEL_NAMES.get(file_model, "").startswith("Bambu"):
            add("fehler", "wrong_printer", tr("The file was sliced for “{profile}”, not for {printer}.",
                                              profile=printer_model, printer=t_name))
        if target.get("kind") in KLIPPER_KINDS:
            if s.bambu_cmds:
                add("fehler", "bambu_gcode", tr("The file contains Bambu-specific commands ({commands}) that "
                                                "Klipper does not know.", commands=", ".join(sorted(s.bambu_cmds))))
            elif flavor and flavor != "klipper" and target.get("kind") == "moonraker":
                add("warnung", "flavor", tr("The file was sliced for the “{flavor}” firmware; the printer uses "
                                            "Klipper.", flavor=flavor))
        elif target.get("kind") == "reprap":
            if s.bambu_cmds:
                add("fehler", "bambu_gcode", tr("The file contains Bambu-specific commands ({commands}) that "
                                                "RepRapFirmware does not know.",
                                                commands=", ".join(sorted(s.bambu_cmds))))
            elif flavor and flavor not in RRF_FLAVORS:
                add("warnung", "flavor", tr("The file was sliced for the “{flavor}” firmware; the printer uses "
                                            "RepRapFirmware.", flavor=flavor))
        nozzles = target.get("nozzles") or 0
        # A Klipper MMU feeds several tools through one nozzle, so the head check does not apply there
        if target.get("kind") in HEAD_KINDS and nozzles and len(used) > nozzles and not target.get("tool_slots"):
            add("fehler", "too_many_tools",
                tr("The file uses {count} filaments, but {printer} only has {nozzles} print heads.",
                   count=len(used), printer=t_name, nozzles=nozzles))
        elif target.get("kind") == "flashforge" or head_map:
            sharing: dict[int, list[str]] = {}
            for tool in tools:
                sharing.setdefault(head_of(tool), []).append(tool["label"])
            for head, labels in sorted(sharing.items()):
                if len(labels) > 1 and head_map:
                    add("warnung", "shared_head",
                        tr("{filaments} are to print with head {head}, which holds only one filament: they all come "
                           "out in its filament.", filaments=", ".join(labels), head=head + 1))
                elif len(labels) > 1:
                    add("warnung", "shared_head",
                        tr("The slicer prints {filaments} with head {head}, which holds only one filament. Choose "
                           "different heads when sending, or slice again.", filaments=", ".join(labels),
                           head=head + 1))
        slots = target.get("slots")
        if target.get("kind") == "bambu" and slots is not None and len(used) > max(1, slots):
            if slots <= 1:
                text = tr("The file needs {count} filaments, but {printer} has no AMS.",
                          count=len(used), printer=t_name)
            else:
                text = tr("The file needs {count} filaments, but {printer} only has room for {slots}.",
                          count=len(used), printer=t_name, slots=slots)
            add("fehler", "too_many_tools", text)
        t_nozzle = target.get("nozzle_diameter")
        if t_nozzle:
            for tool in tools:
                if tool["nozzle"] and abs(tool["nozzle"] - t_nozzle) > 0.01:
                    add("fehler", "nozzle_size", tr("The file was sliced for a {sliced:g} mm nozzle, but the "
                                                    "printer reports a {installed:g} mm nozzle.",
                                                    sliced=tool["nozzle"], installed=t_nozzle))
                    break

    # --- Build volume ---------------------------------------------------
    area = _area(cfg.get("printable_area", "") or cfg.get("bed_shape", ""))
    height = _floats(cfg.get("printable_height", "") or cfg.get("max_print_height", ""))
    bbox = s.bbox if s.bbox[0] != math.inf else None
    max_z = max(s.max_z, s.max_z_marker)
    if bbox and area:
        over = max(area[0] - bbox[0], area[1] - bbox[1], bbox[2] - area[2], bbox[3] - area[3])
        if over > 1.0:
            add("warnung", "outside_area", tr("The print extends up to {over:.1f} mm outside the printable area "
                                              "of the profile.", over=over))
    if t_volume:
        if area:
            w, d = area[2] - area[0], area[3] - area[1]
            if w > t_volume[0] + 5 or d > t_volume[1] + 5:
                add("fehler", "bed_size", tr("The profile assumes a bed of {width:.0f} × {depth:.0f} mm, {printer} "
                                             "has {bed_width} × {bed_depth} mm.", width=w, depth=d, printer=t_name,
                                             bed_width=t_volume[0], bed_depth=t_volume[1]))
        elif bbox and (bbox[2] - bbox[0] > t_volume[0] or bbox[3] - bbox[1] > t_volume[1]):
            add("fehler", "bed_size", tr("The printed part is larger than the bed of the printer."))
        if max_z > t_volume[2] + 0.5:
            add("fehler", "too_high", tr("The part is {height:.1f} mm tall, {printer} can print {limit} mm.",
                                         height=max_z, printer=t_name, limit=t_volume[2]))
    elif height and max_z > height[0] + 0.5:
        add("fehler", "too_high", tr("The part is {height:.1f} mm tall, the profile allows {limit:.0f} mm.",
                                     height=max_z, limit=height[0]))

    # --- Temperatures ---------------------------------------------------
    # Klipper refuses to extrude below min_extrude_temp and aborts the print. Bambu's own start sequences push a
    # little filament with the nozzle at 140 °C (the A1 mini's nozzle load line), which its firmware allows.
    bambu = target.get("kind") == "bambu" if target else bool(s.bambu_cmds)
    if s.cold_mm > 1.0 and not bambu:
        add("fehler", "cold_extrusion", tr("The file extrudes {length:.0f} mm of filament with a cold nozzle "
                                           "(below {min_temp} °C). Klipper aborts such a print.",
                                           min_temp=MIN_EXTRUDE_TEMP, length=s.cold_mm))
    bed_needs = []
    temp_flagged = set()            # tools with a temperature warning already: the spool check does not add another
    for tool in tools:
        key = tool["material"]
        low = _pick(range_low, tool["index"]) if range_low else None
        high = _pick(range_high, tool["index"]) if range_high else None
        if key and (low is None or high is None):
            low, high = MATERIALS[key][0], MATERIALS[key][1]
        if tool["temp_max"] is None:
            add("warnung", "no_temp", tr("No nozzle temperature is set for {tool} ({type}).",
                                         tool=tool["label"], type=tool["type"] or tr("unknown")))
        elif low is not None and high is not None:
            if tool["temp_min"] < low - 1 or tool["temp_max"] > high + 1:
                temp_flagged.add(tool["index"])
            if tool["temp_min"] < low - 1:
                add("warnung", "temp_low", tr("{tool} ({type}) is printed at {temp:.0f} °C, {low:.0f}–{high:.0f} °C "
                                              "is recommended.", tool=tool["label"], type=tool["type"],
                                              temp=tool["temp_min"], low=low, high=high))
            if tool["temp_max"] > high + 1:
                add("warnung", "temp_high", tr("{tool} ({type}) is printed at {temp:.0f} °C, {low:.0f}–{high:.0f} °C "
                                               "is recommended.", tool=tool["label"], type=tool["type"],
                                               temp=tool["temp_max"], low=low, high=high))
        if key:
            bed_needs.append((tool, MATERIALS[key][2], MATERIALS[key][3]))
    if bed_needs and s.bed_first is not None:
        need_min = max(n[1] for n in bed_needs)
        cap = min(n[2] for n in bed_needs)
        if s.bed_first + 1 < need_min:
            which = ", ".join(sorted({n[0]['type'] for n in bed_needs if n[1] == need_min}))
            add("warnung", "bed_cold", tr("At {temp:.0f} °C the bed is too cold for {materials} (at least about "
                                          "{minimum} °C). The part may come loose.",
                                          temp=s.bed_first, materials=which, minimum=need_min))
        if s.bed_max > cap + 10:
            which = ", ".join(sorted({n[0]['type'] for n in bed_needs if n[2] == cap}))
            add("warnung", "bed_hot", tr("The bed is heated up to {temp:.0f} °C; for {materials} at most about "
                                         "{maximum} °C is usual (elephant foot, warping).",
                                         temp=s.bed_max, materials=which, maximum=cap))

    # --- Volumetric flow ------------------------------------------------
    for tool in tools:
        limit = tool["flow_limit"]
        if limit and tool["flow_over_share"] > 0.02:
            add("warnung", "flow", tr("{tool}: The volumetric flow is above the profile limit of {limit:g} mm³/s "
                                      "for {share:.0f} % of the print time (at most {peak:.1f} mm³/s). "
                                      "Under-extrusion is possible.", tool=tool["label"], limit=limit,
                                      share=tool["flow_over_share"] * 100, peak=tool["flow_max"]))
        elif limit and tool["flow_max"] > limit * 1.2:
            add("hinweis", "flow_peak", tr("{tool}: Briefly {peak:.1f} mm³/s with a limit of {limit:g} mm³/s.",
                                           tool=tool["label"], peak=tool["flow_max"], limit=limit))

    # --- Layers ---------------------------------------------------------
    layer_h = _floats(cfg.get("layer_height", ""))
    first_h = _floats(cfg.get("initial_layer_print_height", "") or cfg.get("first_layer_height", ""))
    nozzle0 = nozzle_d[0] if nozzle_d else None
    if layer_h and nozzle0 and layer_h[0] > nozzle0 * 0.8:
        add("warnung", "layer_height", tr("The layer height of {height:g} mm is too large for a {nozzle:g} mm "
                                          "nozzle (at most about {maximum:.2f} mm).",
                                          height=layer_h[0], nozzle=nozzle0, maximum=nozzle0 * 0.75))
    if first_h and nozzle0 and first_h[0] > nozzle0 * 0.85:
        add("warnung", "first_layer", tr("At {height:g} mm the first layer is very thick for a {nozzle:g} mm nozzle.",
                                         height=first_h[0], nozzle=nozzle0))
    if first_h and first_h[0] < 0.1:
        add("warnung", "first_layer_thin", tr("At {height:g} mm the first layer is very thin – adhesion is critical.",
                                              height=first_h[0]))
    top, bottom = _floats(cfg.get("top_shell_layers", "")), _floats(cfg.get("bottom_shell_layers", ""))
    if cfg.get("spiral_mode", "0") not in ("1", "true"):
        no_top, no_bottom = bool(top and top[0] == 0), bool(bottom and bottom[0] == 0)
        if no_top and no_bottom:
            add("hinweis", "no_shells", tr("No top layers and no bottom layers set: surfaces stay open. "
                                           "Only useful if that is intended."))
        elif no_top:
            add("hinweis", "no_shells", tr("No top layers set: surfaces stay open. Only useful if that is intended."))
        elif no_bottom:
            add("hinweis", "no_shells", tr("No bottom layers set: surfaces stay open. "
                                           "Only useful if that is intended."))

    # --- Material and printer -------------------------------------------
    keys = {t["material"] for t in tools if t["material"]}
    if t_open and keys & set(WARPING):
        add("warnung", "enclosure", tr("{materials} warps easily on an open printer like {printer}. Better print "
                                       "in an enclosed build chamber.",
                                       materials=", ".join(sorted(keys & set(WARPING))), printer=t_name))
    if "PLA" in keys and not s.fan_on_in_print and s.layers > 3:
        add("warnung", "no_fan", tr("PLA is printed without the part cooling fan. Overhangs and bridges will be "
                                    "messy."))
    if len(used) > 1:
        tower = cfg.get("enable_prime_tower", "")
        # Printed object by object (Orca/Bambu "by object", PrusaSlicer complete_objects), where the slicers allow no
        # prime tower: if every object has a single filament, the colours change between objects and never touch
        by_object = cfg.get("print_sequence", "").lower() == "by object" or cfg.get("complete_objects") in ("1", "true")
        one_colour_each = by_object and bool(s.object_tools) and all(len(t) == 1 for t in s.object_tools.values())
        if tower in ("0", "false") and not one_colour_each:
            single = (target.get("kind") == "bambu" and t_model not in TOOL_CHANGERS) or                 (not target and file_model and file_model not in TOOL_CHANGERS)
            if single:
                add("warnung", "no_tower", tr("Multicolor without a prime tower: with a single nozzle the colors "
                                              "smear."))
            else:
                add("hinweis", "no_tower", tr("Several heads without a prime tower: oozing material can end up on "
                                              "the part."))
        # Purges are per filament change, not per part: on a small multicolour part they can outweigh it
        if waste_total >= 1.0 and waste_total > grams_total - waste_total:
            add("hinweis", "purge_waste",
                tr("About {waste:.1f} g of the {total:.1f} g of filament go to purging and the prime tower, more than "
                   "into the parts ({parts:.1f} g). Several copies on one plate share the same filament changes; "
                   "fewer colour changes or purging into the infill also help.",
                   waste=waste_total, total=grams_total, parts=grams_total - waste_total))
    if "TPU" in keys and target.get("kind") == "bambu" and (target.get("slots") or 0) > 1:
        add("hinweis", "tpu_ams", tr("Do not feed TPU through the AMS; print it from the external spool."))

    # --- Loaded filament ------------------------------------------------
    loaded = target.get("filaments") or []
    # A Klipper MMU (Happy Hare, AFC) maps each tool to a gate or lane: tool n prints from the filament there
    tool_slots = (target or {}).get("tool_slots") or {}
    if loaded and tools:
        if tool_slots:
            for tool in tools:
                slot = next((f for f in loaded if str(f.get("slot")) == str(tool_slots.get(str(tool["index"])))),
                            None)
                if slot is None:
                    continue
                have = material_key(slot.get("material", ""))
                if slot.get("present") is False:
                    add("fehler", "no_filament", tr("{tool} needs {type}, but there is no filament at {slot}.",
                                                    tool=tool["label"], type=tool["type"], slot=slot.get("label")))
                elif have and tool["material"] and have != tool["material"]:
                    add("warnung", "wrong_filament", tr("{tool} was sliced for {type}, but {material} is loaded at "
                                                        "{slot}. Assign the heads accordingly when starting, or "
                                                        "slice again.", tool=tool["label"], type=tool["type"],
                                                        material=slot.get("material"), slot=slot.get("label")))
        elif target.get("kind") in HEAD_KINDS and target.get("nozzles", 0) > 1 and not target.get("tool_slots"):
            for tool in tools:
                slot = next((f for f in loaded if str(f.get("slot")) == str(head_of(tool))), None)
                if slot is None:
                    continue
                have = material_key(slot.get("material", ""))
                if slot.get("present") is False:
                    add("fehler", "no_filament", tr("{tool} needs {type}, but there is no filament at {slot}.",
                                                    tool=tool["label"], type=tool["type"], slot=slot.get("label")))
                elif have and tool["material"] and have != tool["material"]:
                    add("warnung", "wrong_filament", tr("{tool} was sliced for {type}, but {material} is loaded at "
                                                        "{slot}. Assign the heads accordingly when starting, or "
                                                        "slice again.", tool=tool["label"], type=tool["type"],
                                                        material=slot.get("material"), slot=slot.get("label")))
        else:
            available = {material_key(f.get("material", "")) for f in loaded if f.get("present") is not False}
            for tool in tools:
                if tool["material"] and available and tool["material"] not in available:
                    add("hinweis", "missing_filament", tr("{type} ({tool}) is not loaded on the printer right now.",
                                                          type=tool["type"], tool=tool["label"]))
        # The spool's own nozzle range (Bambu tray, Snapmaker RFID tag): the file's temperature should lie in it. With
        # one nozzle and several spools of the material (Bambu), it is enough that one of them takes it.
        for tool in tools:
            if tool["temp_max"] is None or tool["index"] in temp_flagged:
                continue
            if tool_slots:
                spools = [f for f in loaded if str(f.get("slot")) == str(tool_slots.get(str(tool["index"])))]
            elif target.get("kind") in HEAD_KINDS and target.get("nozzles", 0) > 1:
                spools = [f for f in loaded if str(f.get("slot")) == str(head_of(tool))]
            else:
                spools = [f for f in loaded if f.get("present") is not False and tool["material"]
                          and material_key(f.get("material", "")) == tool["material"]]
            ranged = [f for f in spools if f.get("nozzle_min") and f.get("nozzle_max")]
            if not ranged or any(f["nozzle_min"] - 1 <= tool["temp_min"] and tool["temp_max"] <= f["nozzle_max"] + 1
                                 for f in ranged):
                continue
            temp = tool["temp_max"] if tool["temp_max"] > ranged[0]["nozzle_max"] + 1 else tool["temp_min"]
            if len(ranged) == 1:
                spool = ranged[0]
                add("warnung", "spool_temp", tr("{tool} is printed at {temp:.0f} °C, but the spool at {slot} "
                                                "({material}) is meant for {low}–{high} °C.", tool=tool["label"],
                                                temp=temp, slot=spool.get("label"), material=spool.get("material"),
                                                low=spool["nozzle_min"], high=spool["nozzle_max"]))
            else:
                ranges = ", ".join(sorted({f"{f['nozzle_min']}–{f['nozzle_max']} °C" for f in ranged}))
                add("warnung", "spool_temp", tr("{tool} is printed at {temp:.0f} °C, but none of the loaded {type} "
                                                "spools is meant for it ({ranges}).", tool=tool["label"], temp=temp,
                                                type=tool["type"], ranges=ranges))

        # Colour: the part comes out in the colour that is loaded, not in the one the file was sliced with. Only a
        # hint, and only for clearly different colours (slicer colours are often just the profile's default).
        # A filament shows its own colours and those of the library spool in it: a printer that knows only one colour
        # per slot (a rainbow spool stands there as "brown") is not taken for the whole truth.
        multi = target.get("kind") in HEAD_KINDS and target.get("nozzles", 0) > 1

        def shows(f: dict) -> list[str]:
            return list(dict.fromkeys(colors_of(f) + (colors_of(f["spool"]) if f.get("spool") else [])))

        def described(f: dict) -> dict:               # what the hint names: a several-coloured spool, else the slot
            spool = f.get("spool") or {}
            return spool if len(colors_of(spool)) > 1 else f

        def hexes(item: dict) -> str:
            return " ".join(colors_of(item))

        coloured = [f for f in loaded if f.get("present") is not False and shows(f)]
        for tool in tools:
            if not colors_of(tool):
                continue
            if multi and not tool_slots:                 # each tool has its own head
                candidates = [f for f in coloured if str(f.get("slot")) == str(head_of(tool))]
            elif tool_slots:                             # a Klipper MMU: the gate or lane this tool is mapped to
                candidates = [f for f in coloured
                              if str(f.get("slot")) == str(tool_slots.get(str(tool["index"])))]
            else:                                        # one nozzle: the filament of this material that is in it,
                same = [f for f in coloured                # else any loaded one the printer could map to it
                        if not tool["material"] or material_key(f.get("material", "")) == tool["material"]]
                feeding = [f for f in same if f.get("loaded")]
                candidates = feeding if len(tools) == 1 and feeding else same
            gaps = [(set_distance(colors_of(tool), shows(f)), f) for f in candidates]
            if not gaps or min(gap for gap, _ in gaps) <= COLOR_DIFFERENT:
                continue
            if len(candidates) == 1:
                slot = candidates[0]
                wanted, have = color_words(tool), color_words(described(slot))
                several = len(colors_of(tool)) > 1 or len(shows(slot)) > 1
                if wanted and wanted == have and not several:   # e.g. olive and bright green: both just "green"
                    add("hinweis", "other_color", tr("{tool}: the file expects a different {color} ({wanted_hex}) "
                                                     "than the filament at {slot} ({have_hex}). The part will come "
                                                     "out in the loaded colour.", tool=tool["label"], color=wanted,
                                                     wanted_hex=hexes(tool), slot=slot.get("label"),
                                                     have_hex=hexes(described(slot))))
                    continue
                add("hinweis", "other_color", tr("{tool}: the file expects {wanted} ({wanted_hex}), the filament at "
                                                 "{slot} is {have} ({have_hex}). The part will come out in the "
                                                 "loaded colour.", tool=tool["label"],
                                                 wanted=wanted, wanted_hex=hexes(tool),
                                                 slot=slot.get("label"), have=have,
                                                 have_hex=hexes(described(slot))))
            else:
                add("hinweis", "no_close_color", tr("{tool}: none of the loaded {type} filaments is close to "
                                                    "{wanted} ({wanted_hex}).", tool=tool["label"],
                                                    type=tool["type"], wanted=color_words(tool),
                                                    wanted_hex=hexes(tool)))
        # Filament library: is enough left on the assigned spools, and how much remains afterwards? Where the start
        # chooses the slot (Bambu), that is the slot the send card proposes, not whichever spool the printer holds.
        with_spool = [f for f in loaded if f.get("spool")]
        proposed = propose_slots(loaded, tools) if target.get("kind") == "bambu" else None
        for tool in tools:
            if not tool.get("used_g"):
                continue
            if multi and not tool_slots:
                slot = next((f for f in with_spool if str(f.get("slot")) == str(head_of(tool))), None)
            elif tool_slots:                             # a Klipper MMU: the spool in the tool's gate or lane
                slot = next((f for f in with_spool
                             if str(f.get("slot")) == str(tool_slots.get(str(tool["index"])))), None)
            elif proposed is not None:
                slot = next((f for f in with_spool if f.get("slot") == proposed.get(str(tool["index"]))), None)
            elif len(tools) == 1:
                slot = next((f for f in with_spool if f.get("loaded")), None) or \
                    (with_spool[0] if len(with_spool) == 1 else None)
            else:
                slot = None
            if slot is None:
                continue
            spool, need = slot["spool"], tool["used_g"]
            if spool["remaining"] < need:
                add("warnung", "spool_short", tr("{tool} needs about {need:.0f} g, but the spool at {slot} has only "
                                                 "about {have:.0f} g left.", tool=tool["label"], need=need,
                                                 slot=slot.get("label"), have=spool["remaining"]))
            else:
                add("hinweis", "spool_left", tr("{tool} uses about {need:.0f} g; about {left:.0f} g remain on the "
                                                "spool at {slot}.", tool=tool["label"], need=need,
                                                left=spool["remaining"] - need, slot=slot.get("label")))

    # --- Summary --------------------------------------------------------
    time_s = parse_duration(s.header.get("estimated printing time (normal mode)", "")) \
        or parse_duration(s.header.get("total estimated time", "")) \
        or parse_duration(s.header.get("model printing time", "")) or s.m73_total
    header_layers = _floats(s.header.get("total layer number", "") or s.header.get("total layers count", ""))
    layers = int(header_layers[0]) if header_layers else s.layers
    # The slicer's own filament cost, in the currency of its filament profiles: "; total filament cost = 0.62", else
    # one value per filament ("; filament cost = 0.62,0.10"). 0 means the profiles carry no price.
    slicer_costs = _floats(s.header.get("total filament cost", ""))[:1] or _floats(s.header.get("filament cost", ""))
    slicer_cost = round(sum(slicer_costs), 2) or None
    thumb = extra.get("thumbnail")
    if not thumb and s.thumbs:
        best = max((t for t in s.thumbs if t[1]), key=lambda t: t[0], default=None)
        if best:
            thumb = f"data:{best[1]};base64,{best[2]}"
    support = cfg.get("enable_support")
    tower = cfg.get("enable_prime_tower", cfg.get("wipe_tower"))    # Bambu/Orca, Prusa
    order = {"fehler": 0, "warnung": 1, "hinweis": 2}
    findings.sort(key=lambda f: order.get(f["level"], 3))
    verdict = "fehler" if any(f["level"] == "fehler" for f in findings) else \
        "warnung" if any(f["level"] == "warnung" for f in findings) else "ok"
    return {
        "file": filename,
        "verdict": verdict,
        "findings": findings,
        "slicer": s.slicer,
        "printer_model": printer_model,
        "printer_profile": cfg.get("printer_settings_id", "").strip('"'),
        "print_profile": cfg.get("print_settings_id", "").strip('"'),
        "plate": extra.get("plate"),
        "plates": extra.get("plates") or [],
        "layers": layers,
        "layer_height": layer_h[0] if layer_h else (min(s.layer_heights) if s.layer_heights else None),
        "first_layer_height": first_h[0] if first_h else None,
        "max_z": round(max_z, 2) if max_z else None,
        "time_s": time_s,
        "tools": tools,
        "bed_temp": s.bed_first,
        "bed_type": cfg.get("curr_bed_type", ""),
        "support": None if support is None else support not in ("0", "false"),
        "support_type": cfg.get("support_type", ""),
        "support_style": cfg.get("support_style", ""),
        "prime_tower": None if tower is None else tower not in ("0", "false"),
        "infill": cfg.get("sparse_infill_density", ""),
        "walls": cfg.get("wall_loops", ""),
        "objects": s.objects,
        "filament_changes": s.filament_changes,
        "waste_g": round(waste_total, 1),
        "slicer_cost": slicer_cost,
        "bbox": {"x": [round(bbox[0], 1), round(bbox[2], 1)], "y": [round(bbox[1], 1), round(bbox[3], 1)]} if bbox else None,
        "settings": {k: cfg[k] for k in REVIEW_KEYS if k in cfg},
        "target": target.get("name") if target else None,
        "lines": s.lines,
        "thumbnail": thumb,
        "seconds": round(time.monotonic() - started, 2),
    }


def summary_for_ai(report: dict) -> dict:
    """Compact version without thumbnail for AI reviews and speech output."""
    keep = ("file", "verdict", "findings", "slicer", "printer_model", "print_profile", "layers", "layer_height",
            "first_layer_height", "max_z", "time_s", "tools", "bed_temp", "bed_type", "support", "support_type",
            "infill", "walls", "filament_changes", "waste_g", "settings", "target")
    out = {k: report.get(k) for k in keep
           if report.get(k) not in (None, "", [], {}) and not (k == "waste_g" and not report[k])}
    cost = cost_for_ai(report.get("cost"))
    if cost:
        out["cost"] = cost
    return out


def cost_for_ai(cost: dict | None) -> dict | None:
    """The print costs of a report (costs.estimate) in short, for the AI and the MCP server: the totals and the
    amount of each position, in the shown currency."""
    if not isinstance(cost, dict):
        return None
    out = {k: cost.get(k) for k in ("currency", "quantity", "cost", "markup", "net", "vat_pct", "vat", "gross",
                                    "per_piece")}
    out["positions"] = {p.get("key"): p.get("amount") for p in cost.get("positions") or [] if isinstance(p, dict)}
    return out
