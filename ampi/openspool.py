"""OpenSpool NFC tags: the JSON object on an NTAG215/216 tag, read into and written from the filament library.

OpenSpool (github.com/spuder/OpenSpool) stores one NDEF MIME record "application/json" with a flat object of strings:
protocol "openspool", a filament type, a colour, a brand and the nozzle temperatures. AMPI turns it into a spool of
the library; the printer itself does not read these tags.
"""

from __future__ import annotations

import math
import re

from .gcode_check import color_distance
from .i18n import tr
from .materials import find_profile
from .spools import SpoolError

PROTOCOL = "openspool"
VERSION = "1.0"
TEMP_RANGE = (100, 400)          # nozzle °C: outside this a tag value is no filament worth printing
CLOSE_COLOR = 12                 # ΔE: below this two colours look alike to the eye (matches what the library asks)
SAME_COLOR = 2                   # ΔE: below this two colours cannot be told apart, so the fuller spool goes first
_HEX = re.compile(r"^#?([0-9a-fA-F]{6})(?:[0-9a-fA-F]{2})?$")


def _color(value) -> str:
    """#RRGGBB from the tag's colour; an 8-digit RGBA value keeps the colour, an invalid one is an error."""
    match = _HEX.match(str(value or "").strip())
    if not match:
        raise SpoolError(tr("The NFC tag has no valid colour (6 hex digits, e.g. FFAABB)."))
    return "#" + match.group(1).upper()


def _temp(value) -> int | None:
    """A nozzle temperature in °C, or None when the tag leaves it out or gives nonsense."""
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if number != number or not TEMP_RANGE[0] <= number <= TEMP_RANGE[1]:
        return None
    return math.floor(number + 0.5)


def _text(value) -> str:
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def parse(data) -> dict:
    """The tag's JSON object as a spool wish, its temperatures and the format version; SpoolError if it is no tag."""
    if not isinstance(data, dict) or str(data.get("protocol") or "").strip().lower() != PROTOCOL:
        raise SpoolError(tr("This tag holds no OpenSpool data."))
    material = _text(data.get("type"))
    if not material:
        raise SpoolError(tr("The NFC tag names no filament type."))
    brand = _text(data.get("brand"))
    return {"spool": {"vendor": "" if brand.lower() in ("", "generic") else brand, "material": material,
                      "color": _color(data.get("color_hex"))},
            "temps": {"min": _temp(data.get("min_temp")), "max": _temp(data.get("max_temp"))},
            "version": _text(data.get("version"))}


def payload(spool: dict, profiles: list[dict]) -> dict:
    """The OpenSpool object for a library spool, as the tag holds it (all values strings)."""
    material = _text(spool.get("material"))
    if not material:
        raise SpoolError(tr("The spool has no material: pick one first."))
    if not str(spool.get("color") or "").strip():
        raise SpoolError(tr("The spool has no colour: pick one first."))
    out = {"protocol": PROTOCOL, "version": VERSION, "type": material,
           "color_hex": _color(spool.get("color"))[1:], "brand": _text(spool.get("vendor")) or "Generic"}
    profile = find_profile(profiles, material)
    if profile:                                     # without a profile the tag keeps no temperatures
        out["min_temp"] = str(int(profile.get("nozzle_min") or 0))
        out["max_temp"] = str(int(profile.get("nozzle_max") or 0))
    return out


def matches(spools: list[dict], parsed: dict, limit: int = 5) -> list[dict]:
    """Library spools the tag probably refers to: same material, a close colour and the tag's brand. Best first: the
    closest colour, and among colours that look the same the fullest spool."""
    want = parsed.get("spool") or {}
    material, color, vendor = want.get("material", "").casefold(), want.get("color", ""), want.get("vendor", "")
    found = []
    for spool in spools:
        if spool.get("archived"):
            continue
        if _text(spool.get("material")).casefold() != material:
            continue
        if vendor and _text(spool.get("vendor")).casefold() != vendor.casefold():
            continue
        distance = color_distance(spool.get("color") or "", color)
        if distance is None or distance > CLOSE_COLOR:       # exactly CLOSE_COLOR still looks like the same colour
            continue
        net = spool.get("net_weight") or 1000.0
        share = (spool.get("remaining") if spool.get("remaining") is not None else net) / net   # empty = full
        found.append((0.0 if distance < SAME_COLOR else distance, -min(1.0, share), spool))
    found.sort(key=lambda item: (item[0], item[1]))
    return [spool for _, _, spool in found[:max(0, int(limit))]]
