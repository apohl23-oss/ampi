"""Reading a filament label from a photo and finding it in the SpoolmanDB catalogue.

An AI model with image input copies what the label says (manufacturer, product line, material, colour, diameter,
net weight, temperatures) into JSON; AMPI then scores the catalogue entries of that manufacturer against it. The
photo goes only to the AI providers set up under Settings → AI and is not stored.

The model is told to leave out what is not printed: a guessed value would end up in the library looking like a
read one, and the catalogue knows the empty spool better than any guess.
"""

from __future__ import annotations

import difflib
import json
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .assistant import Assistant
    from .spoolman_db import Catalog

IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp")
MAX_IMAGE_BYTES = 10 * 1024 * 1024

# Model-facing, therefore English. The keys are described instead of shown with example values, because models
# tend to copy example numbers (1.75 mm, 1000 g) when the label does not show them.
PROMPT = (
    "You read the label of a 3D printing filament spool or its box in a photo and copy what is printed. "
    "Answer only with one JSON object and nothing else. Keys: "
    "readable (true or false; false if the photo shows no filament label), "
    "manufacturer (the brand, e.g. \"Polymaker\"), "
    "product (the product line without brand, material and colour, e.g. \"PolyTerra\", \"Basic\", \"Matte\", "
    "\"Silk\"), "
    "material (short name, e.g. \"PLA\", \"PLA+\", \"PETG\", \"ASA\", \"TPU-95A\", \"PLA-CF\"), "
    "color_name (the colour name as printed), "
    "color_name_en (the same colour name in English), "
    "color_hex (\"#RRGGBB\" of the filament colour, if the filament or a colour field is visible), "
    "color_hexes (a list of \"#RRGGBB\", only for a filament with several colours, e.g. rainbow or dual colour, "
    "in their order), "
    "color_type (\"gradient\" if the colour changes along the filament, e.g. rainbow; \"multi\" if several colours "
    "run side by side, e.g. dual or tri colour silk; null for one colour), "
    "diameter_mm (number), "
    "net_weight_g (number: the filament alone, net weight or N.W., not the gross weight; kg converted to g), "
    "spool_weight_g (number: the empty spool, only if the label states it), "
    "spool_type (\"cardboard\" or \"plastic\", if the spool itself is visible), "
    "nozzle_min, nozzle_max, bed_min, bed_max (numbers in °C). "
    "Use null for every value that is not printed or not legible. Do not guess."
)
QUESTION = "Read this filament label."
MAX_TOKENS = 800                 # the JSON needs about 250; the rest is room for models that think first

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_HEX = re.compile(r"#?([0-9a-fA-F]{6})\b")
_EMPTY = {"", "null", "none", "n/a", "na", "unknown", "-", "?"}
_STOP = {"filament", "mm", "g", "kg"}
BEST_MIN = 6.0                   # score a clear match needs: e.g. the material and the colour fit
BEST_MARGIN = 0.75               # ... and this much ahead of the next entry
EXTRA_WORD = 0.8                 # per word in the entry's name that is not on the label: "Black" beats "Aero Black"


# --- What the model read ---------------------------------------------------
def _text(value, limit: int = 80) -> str:
    if value is None or isinstance(value, (bool, dict, list)):
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    return "" if text.casefold() in _EMPTY else text[:limit]


def _number(value, low: float, high: float, grams: bool = False) -> float | None:
    """A number from the model, also given as text ("1.75 mm", "1 kg", "1.000 g"); None outside low..high."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).casefold()
        if grams and "kg" not in text:
            text = re.sub(r"(?<=\d)[.,](?=\d{3}\b)", "", text)      # thousands separator: "1.000 g", "1,000 g"
        match = _NUMBER.search(text)
        if not match:
            return None
        number = float(match.group(0).replace(",", "."))
        if grams and "kg" in text:
            number *= 1000
    bare = isinstance(value, (int, float)) or not re.search(r"[a-z]", str(value).casefold())
    if grams and bare and 0 < number <= 20:     # no spool holds 20 g or less: the model forgot to convert kg
        number *= 1000
    return round(number, 2) if low <= number <= high else None


def _several_colors(data: dict) -> dict:
    """color_hexes and color_type of a several-coloured filament as the model read them; one colour: empty list."""
    from .gcode_check import color_list, color_type
    raw = data.get("color_hexes")
    colors = color_list(raw if isinstance(raw, list) else [])
    kind = _text(data.get("color_type"), 20).casefold()
    if len(colors) < 2:
        return {"color_hexes": [], "color_type": "single"}
    return {"color_hexes": colors, "color_type": color_type(kind, len(colors))}


def _range(low, high, floor: float, ceiling: float) -> tuple[int | None, int | None]:
    a, b = _number(low, floor, ceiling), _number(high, floor, ceiling)
    a, b = a if a is not None else b, b if b is not None else a      # one value printed: min = max
    if a is not None and b is not None and a > b:
        a, b = b, a
    return (round(a) if a is not None else None), (round(b) if b is not None else None)


def parse_label(text: str) -> dict:
    """The label as AMPI uses it, from a model answer (JSON, possibly wrapped in text or code fences)."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        raise ValueError("no JSON in the answer")
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("the answer is not a JSON object")
    material = re.sub(r"\s*\bPLUS\b", "+", _text(data.get("material"), 40).upper())
    hex_match = _HEX.search(_text(data.get("color_hex"), 20))
    spool_type = _text(data.get("spool_type"), 20).casefold()
    nozzle = _range(data.get("nozzle_min"), data.get("nozzle_max"), 150, 500)
    bed = _range(data.get("bed_min"), data.get("bed_max"), 0, 150)
    label = {
        "manufacturer": _text(data.get("manufacturer")),
        "product": _text(data.get("product")),
        "material": material,
        "color_name": _text(data.get("color_name")),
        "color_name_en": _text(data.get("color_name_en")),
        "color_hex": f"#{hex_match.group(1).upper()}" if hex_match else "",
        **_several_colors(data),
        "diameter": _number(data.get("diameter_mm"), 1.0, 3.5),
        "net_weight": _number(data.get("net_weight_g"), 50, 50000, grams=True),
        "spool_weight": _number(data.get("spool_weight_g"), 10, 5000, grams=True),
        "spool_type": spool_type if spool_type in ("cardboard", "plastic") else "",
        "nozzle_min": nozzle[0], "nozzle_max": nozzle[1], "bed_min": bed[0], "bed_max": bed[1],
    }
    label["readable"] = data.get("readable") is not False and bool(label["manufacturer"] or label["material"])
    return label


async def read_label(assistant: "Assistant", data: bytes, mime: str) -> tuple[dict, str]:
    """What the label in the photo says, and the name of the AI provider that read it."""
    return await assistant.ask_image(PROMPT, QUESTION, (data, mime), parse_label, max_tokens=MAX_TOKENS)


# --- Finding it in the catalogue ---------------------------------------------
def _key(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", (text or "").casefold())


def _material_key(text: str) -> str:
    """"PLA+" stays apart from "PLA", "TPU 95A" equals "TPU-95A"."""
    return re.sub(r"[^0-9A-Z+]", "", (text or "").upper())


def _words(*texts: str) -> set[str]:
    return {w for text in texts for w in re.findall(r"\w+", (text or "").casefold()) if w not in _STOP}


def manufacturers(catalog: "Catalog", name: str) -> tuple[set[str], bool]:
    """The catalogue's spelling of a manufacturer ("BAMBU LAB", "Bambu" → "Bambu Lab", "esun" → "eSun"), and
    whether it is certain (False: only a similar name, e.g. a misread letter)."""
    key = _key(name)
    if not key:
        return set(), False
    keys: dict[str, set[str]] = {}
    for entry in catalog.entries:
        keys.setdefault(_key(entry["manufacturer"]), set()).add(entry["manufacturer"])
    found = set(keys.get(key, ()))
    if not found and len(key) >= 4:          # "Bambu" for "Bambu Lab", "Prusa" for "Prusament"
        found = {m for k, names in keys.items() if k.startswith(key) or (len(k) >= 4 and key.startswith(k))
                 for m in names}
    if found:
        return found, True
    close = difflib.get_close_matches(key, list(keys), n=1, cutoff=0.75)     # "eSUM", "Polymarker"
    return {m for k in close for m in keys[k]}, False


def _hex_distance(a: str, b: str) -> float:
    rgb = [tuple(int(h[i:i + 2], 16) for i in (1, 3, 5)) for h in (a, b)]
    return sum((x - y) ** 2 for x, y in zip(*rgb)) ** 0.5


def _score(entry: dict, label: dict, words: dict) -> float:
    score = 0.0
    lk, ek = _material_key(label["material"]), _material_key(entry["material"])
    if lk:
        score += 4 if lk == ek else 1 if ek.startswith(lk) or lk.startswith(ek) else -4
    names = _words(entry["name"])
    found = names | _words(entry.get("finish") or "")
    colours = [len(c & found) / len(c) for c in words["colours"] if c]
    score += 4 * max(colours, default=0)
    if words["product"]:
        score += 1.5 * len(words["product"] & found) / len(words["product"])
    extras = names - words["all"] - _words(entry["manufacturer"])     # "Aero", "Refill", "(NFC)" the label lacks
    score -= min(2.4, EXTRA_WORD * len(extras))
    if label["diameter"] and entry.get("diameter"):
        score += 1 if abs(label["diameter"] - entry["diameter"]) < 0.1 else -4
    if label["net_weight"] and entry.get("weight"):
        score += 1.5 if abs(label["net_weight"] - entry["weight"]) < 1 else -1
    if label["spool_type"] and entry.get("spool_type"):
        score += 0.7 if label["spool_type"] == entry["spool_type"] else -0.7
    if label["color_hex"] and entry.get("color_hex"):    # from a camera: only a hint between similar names
        score += max(0.0, 1 - _hex_distance(label["color_hex"], entry["color_hex"]) / 160)
    return score


def match(catalog: "Catalog", label: dict, limit: int = 6) -> dict:
    """The catalogue entries that fit the label best, and the id of a clear winner (or None)."""
    makers, certain = manufacturers(catalog, label.get("manufacturer", ""))
    if not makers:
        return {"manufacturer": "", "matches": [], "best": None}
    material = _words(label["material"])
    words = {"colours": [_words(c) - material for c in (label["color_name"], label["color_name_en"])],
             "product": _words(label["product"]) - material,
             "all": _words(label["product"], label["material"], label["color_name"], label["color_name_en"])}
    scored = sorted(((_score(e, label, words), e) for e in catalog.entries if e["manufacturer"] in makers),
                    key=lambda item: (-item[0], len(item[1]["name"]), item[1]["name"], item[1].get("weight") or 0))
    matches = [{**entry, "score": round(score, 2)} for score, entry in scored[:limit]]
    best = None                  # never taken over on a manufacturer that is only similar
    if certain and matches and matches[0]["score"] >= BEST_MIN and \
            (len(matches) == 1 or matches[0]["score"] - matches[1]["score"] >= BEST_MARGIN):
        best = matches[0]["id"]
    return {"manufacturer": ", ".join(sorted(makers)), "matches": matches, "best": best}
