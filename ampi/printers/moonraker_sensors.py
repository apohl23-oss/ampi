"""Free temperature sensors, Klipper MCUs and the motion flag for Moonraker printers.

Single-purpose builders in the style of mesh_summary/host_summary in moonraker.py,
kept in their own module (ADR 0009). It must not import moonraker (no cycle): moonraker imports
CHAMBER_WORDS, _is_chamber and _pretty from here, so there is one definition of each.
"""

import math

from ..i18n import tr
from ..model import Heater

CHAMBER_WORDS = ("chamber", "cavity", "enclosure", "kammer")


def _is_chamber(name: str) -> bool:
    return any(w in name.lower() for w in CHAMBER_WORDS)


def _pretty(name: str) -> str:
    return name.replace("_", " ").strip().capitalize()


def _finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def free_sensors(status: dict, taken: set[str], has_chamber: bool = False) -> list[Heater]:
    """Read-only temperature_sensor/temperature_fan objects that are not heaters already
    (taken = ids of state.heaters; has_chamber = a chamber heater/sensor is already in
    state.heaters). Sorted by object name; only a finite numeric temperature counts."""
    # Eligible objects first, so the label-collision count below only sees sensors that will exist
    # (a taken/chamber/invalid temperature_sensor box must not make a valid temperature_fan box look doubled).
    eligible = []
    label_counts: dict[str, int] = {}
    for name in sorted(status):
        is_fan = name.startswith("temperature_fan ")
        if not is_fan and not name.startswith("temperature_sensor "):
            continue
        if name in taken or (has_chamber and _is_chamber(name)):
            continue
        obj = status[name]
        if not isinstance(obj, dict) or not _finite_number(obj.get("temperature")):
            continue
        label = _pretty(name.split(" ", 1)[1])
        label_counts[label] = label_counts.get(label, 0) + 1
        eligible.append((name, is_fan, label, float(obj["temperature"])))
    sensors: list[Heater] = []
    for name, is_fan, label, value in eligible:
        if is_fan and label_counts.get(label, 0) > 1:
            label = f"{label} · {tr('Fan')}"
        sensors.append(Heater(id=name, label=label, kind="sensor", actual=value,
                              target=None, settable=False))
    return sensors


def can_move(kinematics) -> bool:
    """False only for Klipper's kinematics: none (a controller/board without steppers,
    e.g. a sensor box). Unknown/missing kinematics keeps today's behaviour."""
    return str(kinematics or "").strip().lower() != "none"


def _non_negative(value, as_int: bool = False):
    if not _finite_number(value) or value < 0:
        return None
    return int(value) if as_int else float(value)


def mcu_summaries(status: dict) -> list[dict]:
    """Klipper MCUs (mcu, mcu <name>) in short: bare mcu first, then by name."""
    named = {}
    bare = None
    for name in sorted(status):
        if name == "mcu":
            bare = name
        elif name.startswith("mcu "):
            named[name.split(" ", 1)[1]] = name
    result = []
    for name in ([bare] if bare else []) + [named[k] for k in sorted(named)]:
        obj = status[name]
        if not isinstance(obj, dict):
            continue
        stats = obj.get("last_stats") if isinstance(obj.get("last_stats"), dict) else {}
        version = obj.get("mcu_version")
        result.append({
            "id": name,
            "name": "" if name == "mcu" else name.split(" ", 1)[1],
            "version": version if isinstance(version, str) and version else None,
            "awake_s": _non_negative(stats.get("mcu_awake")),
            "retransmits": _non_negative(stats.get("bytes_retransmit"), as_int=True),
            "invalid": _non_negative(stats.get("bytes_invalid"), as_int=True),
        })
    return result
