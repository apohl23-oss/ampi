"""Slices an STL for one printer profile: Bambu printers with the Bambu Studio command line (a .gcode.3mf), the
Snapmaker U1 with Snapmaker Orca's U1 profiles sliced by OrcaSlicer (a plain .gcode, filament 1 = head 1; AMPI maps it
to the chosen head). All Flatpak.

Snapmaker Orca's own command line (2.4.0 Flatpak) crashed on the test machine while it loaded a process preset, so
OrcaSlicer 2.5.5 slices with Snapmaker Orca's flattened presets. Their start G-code asks one setting OrcaSlicer does not have,
chamber_cooling_mode (the U1's air purifier): the branch for strong cooling is put in, as the U1 files Snapmaker Orca
wrote for PLA have it.

System presets inherit from each other by name; the command line wants complete files, so the chain is resolved
here and the flattened presets are written next to the job. Bambu Studio 2.x keeps a printer's G-code (start, end,
filament change, layer change, timelapse) in files of their own, "<preset> template <key>.json", which no "inherits"
names: they are applied at each step of the chain, so a printer's own template wins over its parent's.

A sliced file that loads no filament (no T0..T254) is refused: a printer would run it through without extruding."""

from __future__ import annotations

import json
import os
import re
import subprocess
import zipfile
from pathlib import Path

import metadata

SYSTEM = Path.home() / ".var/app/com.bambulab.BambuStudio/config/BambuStudio/system/BBL"
APP = "com.bambulab.BambuStudio"
ORCA_APP = "io.github.Snapmaker.Snapmaker_Orca"       # source of the U1 presets
ORCA_SLICER = "com.orcaslicer.OrcaSlicer"             # slices with them


def _orca_system() -> Path:
    where = subprocess.run(["flatpak", "info", "--show-location", ORCA_APP], capture_output=True, text=True,
                           check=True).stdout.strip()
    return Path(where) / "files/share/Snapmaker_Orca/profiles/Snapmaker"


_SYSTEMS: dict[str, Path] = {}


def system_for(printer: str) -> Path:
    if PRINTERS[printer].get("slicer") != "orca":
        return SYSTEM
    if "orca" not in _SYSTEMS:
        _SYSTEMS["orca"] = _orca_system()
    return _SYSTEMS["orca"]

# Edit these two tables for your printers. Printer id in AMPI -> machine and process preset (the names of the
# slicer's system presets). Only printers listed here are sliced for. Optional for Bambu printers: "bed_type", the
# plate type the file is sliced for (default BED_TYPE), and "bed_temps", the bed temperature in °C per material
# where the plate wants another than the filament preset's (a third-party plate, say), "nozzle_temps", the same for
# the nozzle, and "nozzle_ranges", the spool's rated range (Bambu's start code purges at the top of the range, so a
# spool rated lower than the preset must say so). The X1 Carbon reads the plate's type from a small QR
# code on it and pauses at the start when the file names another one. The values below are those of the test bench:
# smooth PEI plates with PLA at 65 °C and PETG at 75 °C, a TPU spool rated 205-230 °C.
SMOOTH_PEI = {"bed_type": "High Temp Plate", "bed_temps": {"PLA": 65, "PETG": 75}}
PRINTERS = {
    "x1c": {"machine": "Bambu Lab X1 Carbon 0.6 nozzle", "process": "0.24mm Standard @BBL X1C 0.6 nozzle",
            **SMOOTH_PEI},
    "a1-mini-1": {"machine": "Bambu Lab A1 mini 0.4 nozzle", "process": "0.20mm Standard @BBL A1M", **SMOOTH_PEI},
    "a1-mini-2": {"machine": "Bambu Lab A1 mini 0.4 nozzle", "process": "0.20mm Standard @BBL A1M", **SMOOTH_PEI,
                  "nozzle_temps": {"TPU": 225}, "nozzle_ranges": {"TPU": (205, 230)}},
    "u1": {"machine": "Snapmaker U1 (0.4 nozzle)", "process": "0.20mm Standard @Snapmaker U1 (0.4 nozzle)",
           "slicer": "orca"},
}
# Filament preset per printer and spool type (vendor and material as AMPI reports them).
FILAMENTS = {
    "x1c": {"bambu pla matte": "Bambu PLA Matte @BBL X1C 0.6 nozzle", "pla": "Generic PLA",
            "petg": "Generic PETG", "tpu": "Generic TPU"},
    "a1-mini-1": {"pla": "Generic PLA @BBL A1M", "petg": "Generic PETG @BBL A1M", "tpu": "Generic TPU @BBL A1M"},
    "a1-mini-2": {"pla": "Generic PLA @BBL A1M", "petg": "Generic PETG @BBL A1M", "tpu": "Generic TPU @BBL A1M"},
    "u1": {"pla silk": "Generic PLA Silk @U1 base", "pla": "Snapmaker PLA Basic @U1", "petg": "Generic PETG @U1 base"},
}


def _find(kind: str, name: str, system: Path = SYSTEM) -> Path:
    path = system / kind / f"{name}.json"
    if not path.exists():
        raise FileNotFoundError(f"{kind} preset not found: {name}")
    return path


def _templates(kind: str, name: str, system: Path) -> dict:
    """The G-code templates Bambu Studio 2.x keeps beside a preset: "<name> template <key>.json" holds <key>."""
    found = {}
    prefix = f"{name} template "
    for path in sorted((system / kind).glob("* template *.json")):
        if path.stem.startswith(prefix):
            key = path.stem[len(prefix):]
            value = json.loads(path.read_text(encoding="utf-8")).get(key)
            if value is not None:
                found[key] = value
    return found


def resolve(kind: str, name: str, system: Path = SYSTEM) -> dict:
    data = json.loads(_find(kind, name, system).read_text(encoding="utf-8"))
    parent = data.get("inherits")
    if parent:
        merged = resolve(kind, parent, system)
        merged.update(data)
        data = merged
    data.update(_templates(kind, name, system))
    data.pop("inherits", None)
    return data


def _check_loads_filament(gcode: str) -> None:
    """Refuses a file whose G-code never selects a filament (T255 only unloads)."""
    if not re.search(r"^\s*T(?:25[0-4]|2[0-4]\d|1?\d?\d)\b", gcode, re.M):
        raise RuntimeError("the sliced file loads no filament (no T0..T254): the start G-code is not the printer's own")


def filament_preset(printer: str, spool_name: str, material: str) -> str:
    table = FILAMENTS[printer]
    system = system_for(printer)
    name = " ".join((spool_name or "").lower().split())
    for key, preset in table.items():
        if key in name and _exists("filament", preset, system):
            return preset
    for candidate in (table.get(material.lower()), f"Generic {material.upper()}"):
        if candidate and _exists("filament", candidate, system):
            return candidate
    raise ValueError(f"no filament preset for {material} on {printer}")


def _exists(kind: str, name: str, system: Path = SYSTEM) -> bool:
    return (system / kind / f"{name}.json").exists()


BED_TYPE = "Textured PEI Plate"   # the plate in the printers (Bambu Studio: last used bed type 4)
# the filament setting that holds the bed temperature for each plate type (plus the same with "_initial_layer")
BED_KEYS = {"Cool Plate": "cool_plate_temp", "Engineering Plate": "eng_plate_temp", "High Temp Plate": "hot_plate_temp",
            "Textured PEI Plate": "textured_plate_temp", "Supertack Plate": "supertack_plate_temp",
            "Textured Cool Plate": "textured_cool_plate_temp"}


def _temperatures(printer: str, fil: dict, bed_type: str) -> tuple[int | None, int | None]:
    """Puts the bed and nozzle temperatures PRINTERS[printer] names for this material into the filament preset."""
    material = str((fil.get("filament_type") or [""])[0]).upper()
    bed = PRINTERS[printer].get("bed_temps", {}).get(material)
    nozzle = PRINTERS[printer].get("nozzle_temps", {}).get(material)
    if bed is not None:
        key = BED_KEYS.get(bed_type)
        if key is None:
            raise ValueError(f"unknown bed type {bed_type!r}: one of {', '.join(BED_KEYS)}")
        fil[key] = fil[f"{key}_initial_layer"] = [str(bed)]
    if nozzle is not None:
        fil["nozzle_temperature"] = fil["nozzle_temperature_initial_layer"] = [str(nozzle)]
    rated = PRINTERS[printer].get("nozzle_ranges", {}).get(material)
    if rated is not None:
        fil["nozzle_temperature_range_low"], fil["nozzle_temperature_range_high"] = [str(rated[0])], [str(rated[1])]
    return bed, nozzle


def slice_stl(stl: Path, printer: str, filament: str, out_dir: Path, colour: str = "", timeout: int = 600) -> dict:
    if printer not in PRINTERS:
        raise ValueError(f"no slicer profile for printer {printer}")
    if PRINTERS[printer].get("slicer") == "orca":
        return slice_orca(stl, printer, filament, out_dir, colour=colour, timeout=timeout)
    stl, out_dir = stl.resolve(), out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    presets = PRINTERS[printer]
    machine = resolve("machine", presets["machine"])
    process = resolve("process", presets["process"])
    fil = resolve("filament", filament)
    bed_type = presets.get("bed_type", BED_TYPE)
    process["curr_bed_type"] = bed_type
    bed_temp, nozzle_temp = _temperatures(printer, fil, bed_type)
    if colour:
        fil["filament_colour"] = [colour]
    files = {}
    for key, data in (("machine", machine), ("process", process), ("filament", fil)):
        data["from"] = "system"
        path = out_dir / f"{key}.json"
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")
        files[key] = path
    target = out_dir / (stl.stem + ".gcode.3mf")
    cmd = ["flatpak", "run", "--command=bambu-studio", APP,
           "--slice", "0", "--allow-newer-file",
           "--load-settings", f"{files['machine']};{files['process']}",
           "--load-filaments", str(files["filament"]),
           "--outputdir", str(out_dir), "--export-3mf", target.name, str(stl)]
    env = dict(os.environ)
    run = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env, cwd=out_dir)
    (out_dir / "slicer.log").write_text(run.stdout + "\n--- stderr ---\n" + run.stderr, encoding="utf-8")
    if run.returncode != 0 or not target.exists():
        raise RuntimeError(f"slicer failed ({run.returncode}): {(run.stderr or run.stdout)[-600:]}")
    with zipfile.ZipFile(target) as zf:
        _check_loads_filament(zf.read("Metadata/plate_1.gcode").decode("utf-8", "replace"))
    fixed = metadata.complete(target, stl=stl, model=metadata.model_id(SYSTEM, machine),
                              load_time=float(machine.get("machine_load_filament_time") or 0),
                              colour=colour or (fil.get("filament_colour") or [""])[0])
    return {"file": str(target), "size": target.stat().st_size, "completed": fixed, "bed_type": bed_type,
            "bed_temp": bed_temp, "nozzle_temp": nozzle_temp, **stats(target)}


def slice_orca(stl: Path, printer: str, filament: str, out_dir: Path, colour: str = "", timeout: int = 600) -> dict:
    """Snapmaker Orca for the U1: the presets flattened next to the job, the STL arranged on the plate, one plain
    G-code named after the STL. The file prints with filament 1 (head 1); AMPI's map table moves it to the head the
    order needs."""
    stl, out_dir = stl.resolve(), out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    system = system_for(printer)
    presets = PRINTERS[printer]
    files = {}
    for key, kind, name in (("machine", "machine", presets["machine"]), ("process", "process", presets["process"]),
                            ("filament", "filament", filament)):
        data = resolve(kind, name, system)
        data["from"] = "User"
        data["instantiation"] = "true"
        if key == "filament" and colour:
            data["filament_colour"] = [colour]
        if key == "machine":
            data["machine_start_gcode"] = _purifier_branch(data["machine_start_gcode"])
        path = out_dir / f"{key}.json"
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")
        files[key] = path
    before = set(out_dir.glob("*.gcode"))
    cmd = ["flatpak", "run", ORCA_SLICER, "--slice", "0", "--arrange", "1",
           "--load-settings", f"{files['machine']};{files['process']}",
           "--load-filaments", str(files["filament"]),
           "--outputdir", str(out_dir), str(stl)]
    run = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=dict(os.environ), cwd=out_dir)
    (out_dir / "slicer.log").write_text(run.stdout + "\n--- stderr ---\n" + run.stderr, encoding="utf-8")
    made = sorted(set(out_dir.glob("*.gcode")) - before, key=lambda p: p.stat().st_mtime)
    if run.returncode != 0 or not made:
        raise RuntimeError(f"slicer failed ({run.returncode}): {(run.stderr or run.stdout)[-600:]}")
    target = out_dir / (stl.stem + ".gcode")
    made[-1].replace(target)
    _check_loads_filament(target.read_text(encoding="utf-8", errors="replace"))
    return {"file": str(target), "size": target.stat().st_size, "completed": {}, **gcode_stats(target)}


def _purifier_branch(gcode):
    """Puts the strong-cooling branch of the {if chamber_cooling_mode==...} block in its place."""
    text = gcode[0] if isinstance(gcode, list) else gcode
    block = re.search(r"\{if chamber_cooling_mode==0\}.*?\{elsif chamber_cooling_mode==2\}(.*?)\{else\}.*?\{endif\}",
                      text, re.S)
    if block:
        text = text[:block.start()] + block.group(1) + text[block.end():]
    if "chamber_cooling_mode" in text:
        raise RuntimeError("the U1 start G-code asks chamber_cooling_mode in a way this script does not know")
    return [text] if isinstance(gcode, list) else text


def gcode_stats(path: Path) -> dict:
    """Print time and filament from the slicer's comments at the end of a plain G-code file."""
    with path.open("rb") as fh:
        fh.seek(max(0, path.stat().st_size - 60000))
        tail = fh.read().decode("utf-8", "replace")
    with path.open("rb") as fh:
        head = fh.read(60000).decode("utf-8", "replace")
    text = head + tail
    result = {"print_minutes": None, "filament_g": None, "has_gcode": True}
    m = re.search(r"estimated printing time[^=:]*[=:]\s*((?:\d+d\s*)?(?:\d+h\s*)?(?:\d+m\s*)?(?:\d+s)?)", text)
    if m:
        parts = dict((unit, int(num)) for num, unit in re.findall(r"(\d+)([dhms])", m.group(1)))
        seconds = parts.get("d", 0) * 86400 + parts.get("h", 0) * 3600 + parts.get("m", 0) * 60 + parts.get("s", 0)
        result["print_minutes"] = round(seconds / 60)
    g = re.search(r"total filament (?:used|weight) \[g\]\s*[=:]\s*([\d.]+)", text) or \
        re.search(r"filament used \[g\]\s*[=:]\s*([\d.]+)", text)
    if g:
        result["filament_g"] = round(float(g.group(1)), 1)
    return result


def stats(path: Path) -> dict:
    """Print time and filament from the sliced 3MF (Metadata/slice_info.config)."""
    result = {"print_minutes": None, "filament_g": None}
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        if "Metadata/slice_info.config" in names:
            text = zf.read("Metadata/slice_info.config").decode("utf-8", "replace")
            m = re.search(r'key="prediction" value="([\d.]+)"', text)
            if m:
                result["print_minutes"] = round(float(m.group(1)) / 60)
            g = re.search(r'key="weight" value="([\d.]+)"', text)
            if g:
                result["filament_g"] = round(float(g.group(1)), 1)
        result["has_gcode"] = any(n.endswith(".gcode") for n in names)
    return result
