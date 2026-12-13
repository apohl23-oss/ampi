"""Material profiles: generic preheat temperatures and ranges per filament type, editable in the settings.

Kept free of driver imports, because the configuration uses it while loading.
"""

from __future__ import annotations

import re

# Generic values, compared across the data sheets of Bambu Lab, Polymaker, Prusament, eSun, Sunlu, Elegoo, Extrudr,
# Fiberlogy, Das Filament and Overture (December 2026). The ranges cover what most of them give; the preheat values
# lie inside. Heat soak: bed only, for enclosed printers without chamber heating (Bambu: 15 min at full bed for
# X1C/P1S in a cold room; 30 min gets the chamber of an X1C to about 45–50 °C).
# name, preheat nozzle, nozzle range, preheat bed, bed range, heat soak in minutes, enclosure recommended
_M = ("name", "nozzle", "nozzle_min", "nozzle_max", "bed", "bed_min", "bed_max", "soak_min", "enclosure")
DEFAULT_MATERIALS: list[dict] = [dict(zip(_M, row)) for row in (
    ("PLA", 220, 190, 230, 65, 35, 65, 0, False),
    ("PLA Silk", 220, 200, 235, 65, 35, 65, 0, False),
    ("PLA-CF", 220, 200, 240, 65, 35, 65, 0, False),          # hardened nozzle
    ("PETG", 240, 230, 260, 75, 60, 90, 0, False),
    ("PETG HF", 250, 230, 265, 70, 60, 80, 0, False),
    ("PETG-CF", 250, 240, 270, 75, 60, 90, 0, False),
    ("ABS", 255, 240, 270, 100, 80, 110, 30, True),
    ("ASA", 260, 240, 270, 100, 80, 110, 30, True),
    ("PC", 270, 250, 290, 110, 90, 115, 30, True),
    ("PA", 265, 250, 290, 90, 70, 110, 30, True),
    ("PA-CF", 280, 260, 300, 100, 80, 110, 30, True),         # hardened nozzle; dry before printing
    ("TPU", 225, 210, 240, 40, 30, 60, 0, False),
    ("HIPS", 240, 230, 250, 100, 90, 110, 0, True),
    ("PVA", 215, 190, 230, 55, 35, 60, 0, False),
    ("PP", 230, 210, 260, 60, 40, 100, 0, False),
)]
NOZZLE_LIMIT, BED_LIMIT = 350, 130   # the same limits as printers.base.TEMP_MAX
NUMBER_LIMITS = {"nozzle": NOZZLE_LIMIT, "nozzle_min": NOZZLE_LIMIT, "nozzle_max": NOZZLE_LIMIT,
                 "bed": BED_LIMIT, "bed_min": BED_LIMIT, "bed_max": BED_LIMIT, "soak_min": 120}
DEFAULT_HOLD_MIN = 15          # after "ready": keep warm this long, then heaters off if no print started


def normalize_material(entry: dict) -> dict | None:
    """A material profile from the settings with sane numbers; None without a name."""
    name = re.sub(r"\s+", " ", str(entry.get("name") or "")).strip()[:40]
    if not name:
        return None
    out: dict = {"name": name}
    for number, limit in NUMBER_LIMITS.items():
        try:
            value = float(entry.get(number) or 0)
        except (TypeError, ValueError):
            value = 0.0
        out[number] = round(min(limit, max(0.0, value)))
    for low, value, high in (("nozzle_min", "nozzle", "nozzle_max"), ("bed_min", "bed", "bed_max")):
        if out[value]:                                    # the range always contains the preheat value
            out[low] = min(out[low] or out[value], out[value])
            out[high] = max(out[high], out[value])
    out["enclosure"] = bool(entry.get("enclosure"))
    out["notes"] = str(entry.get("notes") or "").strip()[:200]
    return out


def normalize_materials(section: dict) -> dict:
    out = {"hold_min": DEFAULT_HOLD_MIN, "profiles": []}
    try:
        out["hold_min"] = min(240, max(1, int(section.get("hold_min") or DEFAULT_HOLD_MIN)))
    except (TypeError, ValueError):
        pass
    names: set[str] = set()
    for entry in section.get("profiles") or []:
        profile = normalize_material(entry) if isinstance(entry, dict) else None
        if profile and key(profile["name"]) not in names:
            names.add(key(profile["name"]))
            out["profiles"].append(profile)
    return out


def key(text: str) -> str:
    """Comparable form of a material name: upper case, spaces, dashes and underscores alike."""
    return re.sub(r"[\s_\-]+", " ", str(text or "")).strip().upper()


def find_profile(profiles: list[dict], material: str) -> dict | None:
    """The profile for a filament name: exact name first, else the longest profile name it starts with.

    "PLA Matte", "PLA+" and "PLA-S" → PLA; "PETG HF" → PETG HF if there is one, else PETG. Type numbers count
    as the plain type, so "PA6-CF" and "PA12-CF" find PA-CF. A following letter does not count, so "PCTG" never
    becomes PC and "PETG" never PET."""
    want = key(material)
    if not want:
        return None
    wants = [want, re.sub(r"(?<=[A-Z])\d+", "", want)]           # "PA6 CF" → also "PA CF"
    names = [(key(profile["name"]), profile) for profile in profiles]
    for candidate in wants:
        for name, profile in names:
            if candidate == name:
                return profile
    best, best_len = None, 0
    for candidate in wants:
        for name, profile in names:
            if candidate.startswith(name) and not candidate[len(name)].isalpha() and len(name) > best_len:
                best, best_len = profile, len(name)
    return best
