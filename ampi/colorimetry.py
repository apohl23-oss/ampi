"""Measuring a filament's colour in a photo with a grey card, and comparing it with a colour catalogue.

The method follows the research note: sRGB decode (IEC 61966-2-1) → white balance and exposure from a neutral grey
card in linear light → CIE L*a*b* (D65) → CIEDE2000 against a catalogue the user loads themselves. AMPI ships no
colour data: commercial colour systems (RAL and others) are not included, not even as approximate values.

Pillow is imported lazily, as in ampi/imaging.py: the server works without it and the module tells why.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from statistics import median

from .i18n import tr


class ColourError(ValueError):
    """A colour cannot be measured or a catalogue cannot be read; the message is shown to the user."""


# --- sRGB, XYZ and Lab (D65) -------------------------------------------------
# The same matrix and white point as gcode_check._lab: measured colours and hex colours land in one space.
_XN, _YN, _ZN = 0.95047, 1.0, 1.08883
_EPS = 216 / 24389
_KAPPA = 24389 / 27


def srgb_to_linear(v8) -> float:
    """One 8-bit sRGB channel (0..255) as linear light 0..1 (IEC 61966-2-1)."""
    c = min(255.0, max(0.0, float(v8))) / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def linear_to_srgb(v) -> float:
    """Linear light 0..1 back to an 8-bit sRGB value (0..255, not rounded)."""
    c = min(1.0, max(0.0, float(v)))
    return (c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055) * 255.0


def lab_of_linear(rgb) -> tuple[float, float, float]:
    """CIE L*a*b* (D65, 2°) of linear RGB 0..1."""
    r, g, b = (float(c) for c in rgb)
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / _XN
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / _ZN
    fx, fy, fz = (t ** (1 / 3) if t > _EPS else (_KAPPA * t + 16) / 116 for t in (x, y, z))
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def linear_of_lab(lab) -> tuple[float, float, float]:
    """Linear RGB 0..1 of a Lab colour (the way back of lab_of_linear; not clamped)."""
    lightness, a, b = (float(v) for v in lab)
    fy = (lightness + 16) / 116
    fx, fz = fy + a / 500, fy - b / 200
    x = fx ** 3 if fx ** 3 > _EPS else (116 * fx - 16) / _KAPPA
    y = fy ** 3 if lightness > _KAPPA * _EPS else lightness / _KAPPA
    z = fz ** 3 if fz ** 3 > _EPS else (116 * fz - 16) / _KAPPA
    x, y, z = x * _XN, y * _YN, z * _ZN
    r = 3.2406 * x - 1.5372 * y - 0.4986 * z
    g = -0.9689 * x + 1.8758 * y + 0.0415 * z
    bb = 0.0557 * x - 0.2040 * y + 1.0570 * z
    return r, g, bb


def hex_of_linear(rgb) -> str:
    """#RRGGBB of linear RGB 0..1 (clamped)."""
    return "#" + "".join(f"{round(linear_to_srgb(c)):02X}" for c in rgb)


def lab_of_hex(color: str) -> tuple[float, float, float]:
    """CIE L*a*b* (D65) of a #RRGGBB colour."""
    match = re.fullmatch(r"#?([0-9a-fA-F]{6})(?:[0-9a-fA-F]{2})?", (color or "").strip())
    if not match:
        raise ColourError(tr("“{color}” is not a colour in the form #RRGGBB.", color=color))
    text = match.group(1)
    return lab_of_linear([srgb_to_linear(int(text[i:i + 2], 16)) for i in (0, 2, 4)])


# --- CIEDE2000 ---------------------------------------------------------------
def _hue_deg(b: float, a: float) -> float:
    angle = math.degrees(math.atan2(b, a))
    return angle + 360 if angle < 0 else angle


def delta_e00(lab1, lab2) -> float:
    """CIEDE2000 colour difference with kL = kC = kH = 1, after Sharma, Wu, Dalal (2005), eqs. 1–22."""
    l1, a1, b1 = (float(v) for v in lab1)
    l2, a2, b2 = (float(v) for v in lab2)
    c1, c2 = math.hypot(a1, b1), math.hypot(a2, b2)
    c_bar = (c1 + c2) / 2
    g = 0.5 * (1 - math.sqrt(c_bar ** 7 / (c_bar ** 7 + 25.0 ** 7)))
    a1p, a2p = (1 + g) * a1, (1 + g) * a2
    c1p, c2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = 0.0 if c1p == 0 else _hue_deg(b1, a1p)
    h2p = 0.0 if c2p == 0 else _hue_deg(b2, a2p)
    dlp = l2 - l1
    dcp = c2p - c1p
    if c1p * c2p == 0:
        dhp = 0.0
    elif abs(h2p - h1p) <= 180:
        dhp = h2p - h1p
    elif h2p - h1p > 180:
        dhp = h2p - h1p - 360
    else:
        dhp = h2p - h1p + 360
    dhp_h = 2 * math.sqrt(c1p * c2p) * math.sin(math.radians(dhp / 2))
    l_bar = (l1 + l2) / 2
    cp_bar = (c1p + c2p) / 2
    if c1p * c2p == 0:
        hp_bar = h1p + h2p
    elif abs(h1p - h2p) <= 180:
        hp_bar = (h1p + h2p) / 2
    elif h1p + h2p < 360:
        hp_bar = (h1p + h2p + 360) / 2
    else:
        hp_bar = (h1p + h2p - 360) / 2
    tt = (1 - 0.17 * math.cos(math.radians(hp_bar - 30)) + 0.24 * math.cos(math.radians(2 * hp_bar))
          + 0.32 * math.cos(math.radians(3 * hp_bar + 6)) - 0.20 * math.cos(math.radians(4 * hp_bar - 63)))
    d_theta = 30 * math.exp(-(((hp_bar - 275) / 25) ** 2))
    rc = 2 * math.sqrt(cp_bar ** 7 / (cp_bar ** 7 + 25.0 ** 7))
    sl = 1 + 0.015 * (l_bar - 50) ** 2 / math.sqrt(20 + (l_bar - 50) ** 2)
    sc = 1 + 0.045 * cp_bar
    sh = 1 + 0.015 * cp_bar * tt
    rt = -math.sin(math.radians(2 * d_theta)) * rc
    tl, tc, th = dlp / sl, dcp / sc, dhp_h / sh
    return math.sqrt(tl * tl + tc * tc + th * th + rt * tc * th)


# --- Sampling a photo --------------------------------------------------------
_DARK = 8.0            # the median's largest channel below this: the spot shows no colour
_HIGHLIGHT = 250       # a channel at or above this is clipped: white light, not filament
_MIN_KEPT = 0.3
_UNEVEN = 12.0


def _mad(values: list[float]) -> float:
    """Median absolute deviation from the median; for an even count the average of the two middle distances, so two
    halves of a spot show their gap (median_low would always name a value the pixels have)."""
    if not values:
        return 0.0
    centre = median(values)
    gaps = sorted(abs(v - centre) for v in values)
    middle = len(gaps) // 2
    return float(gaps[middle]) if len(gaps) % 2 else (gaps[middle - 1] + gaps[middle]) / 2


_NEUTRAL = 0.1         # RGB channels this close to each other are no colour (a white highlight, white light)


def sample_patch(img, x: float, y: float, radius_frac: float = 0.02, neutral: bool = False) -> dict:
    """The median colour of a small square around the tapped point (x, y as fractions of width and height).

    Clipped (highlight) pixels are left out. neutral: works on a grey card, so a highlight may stay (white light);
    without it, near-neutral pixels go as well (white light on a glossy filament). {rgb: (r, g, b) 8-bit floats,
    kept: share of the pixels not clipped, spread: median absolute deviation of the pixels' RGB distance
    from the median colour, in 8-bit units}."""
    width, height = img.size
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise ColourError(tr("The tap lies outside the photo."))
    radius = max(5, round(float(radius_frac) * min(width, height)))     # at least 11 × 11 px, never a lone pixel
    px, py = x * width, y * height
    x0, y0 = max(0, math.floor(px - radius)), max(0, math.floor(py - radius))
    x1, y1 = min(width, math.ceil(px + radius)), min(height, math.ceil(py + radius))
    if x1 <= x0 or y1 <= y0:
        raise ColourError(tr("The tap lies outside the photo."))
    region = img.crop((x0, y0, x1, y1))
    if region.mode != "RGB":
        raise ColourError(tr("AMPI cannot read this image."))
    data = region.tobytes()
    pixels = list(zip(*[iter(data)] * 3))
    kept = [p for p in pixels if max(p) < _HIGHLIGHT]
    coloured = [p for p in kept if max(p) - min(p) >= 3 * _NEUTRAL] if not neutral else kept
    share = len(kept) / len(pixels) if pixels else 0.0
    if share < _MIN_KEPT:
        raise ColourError(tr("The spot is overexposed: tap a part without a highlight, or use less light."))
    # The median of all pixels that were not clipped; the share (kept) names how much of the spot was used – white
    # light on glossy filament may stay up to a third without spoiling the median.
    rgb = [float(median(p[c] for p in kept)) for c in range(3)]
    if coloured is not kept and len(coloured) / len(pixels) >= _MIN_KEPT:
        rgb = [float(median(p[c] for p in coloured)) for c in range(3)]
    rgb = tuple(rgb)
    if max(rgb) < _DARK:
        raise ColourError(tr("The spot is too dark."))
    # How uneven: the distance of each pixel from the median colour in a plain RGB cube (0..255), median over the
    # pixels – so a colour band or a dark and a light half of a textured spot shows even when brightness is alike.
    spread = _mad([sum((p[i] - rgb[i]) ** 2 for i in range(3)) ** 0.5 for p in kept]) if max(rgb) >= _DARK + 1.0 \
        else 0.0                                                 # a black spot has no texture to show
    return {"rgb": rgb, "kept": round(share, 3), "spread": round(spread, 1)}


def open_photo(data: bytes):
    """The photo as an RGB Pillow image, at most 1600 px on the longer side, upright as it was shown."""
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError:
        raise ColourError(tr("Measuring colours needs Pillow: install it with "
                             "“pip install pillow”.")) from None
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            img = ImageOps.exif_transpose(img)
            img = img.convert("RGB")
        img.thumbnail((1600, 1600))
        return img
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ColourError(tr("AMPI cannot read this image.")) from None


def _point(value) -> tuple[float, float]:
    try:
        x, y = (float(v) for v in value)
    except (TypeError, ValueError):
        raise ColourError(tr("The tap on the photo is missing.")) from None
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise ColourError(tr("The tap lies outside the photo."))
    return x, y


def measure(data: bytes, card, spot, reflectance: float = 0.18) -> dict:
    """The filament colour from a photo: {color, lab, notes, card, spot}. card and spot as (x, y) fractions."""
    try:
        reflectance = float(reflectance)
    except (TypeError, ValueError):
        reflectance = -1.0
    if not 0.05 <= reflectance <= 0.95:
        raise ColourError(tr("The reflectance of the card must lie between 0.05 and 0.95."))
    card_at, spot_at = _point(card), _point(spot)
    img = open_photo(data)
    card_patch = sample_patch(img, *card_at, neutral=True)
    card_linear = [srgb_to_linear(c) for c in card_patch["rgb"]]
    if any(c <= 0 for c in card_linear):
        raise ColourError(tr("The grey card is too dark."))
    lightness, a, b = lab_of_linear(card_linear)
    if math.hypot(a, b) > 25:
        raise ColourError(tr("That does not look like a grey card: tap the grey card first, then the filament."))
    spot_patch = sample_patch(img, *spot_at)
    gain = [reflectance / c for c in card_linear]
    corrected = [(srgb_to_linear(c) * g) for c, g in zip(spot_patch["rgb"], gain)]
    if any(c > 1.02 for c in corrected):
        corrected = [min(1.0, c) for c in corrected]
        notes = [tr("The filament is brighter than the grey card allows: the colour may be too pale.")]
    else:
        notes = []
    if spot_patch["spread"] > _UNEVEN:
        notes.append(tr("The spot is uneven (texture or a reflection): measure a flat, matte part."))
    if abs(reflectance - 0.18) > 0.02:
        notes.append(tr("A white card is a less precise reference than a grey card: the result may be off a little."))
    lab = lab_of_linear(corrected)
    return {"color": hex_of_linear(corrected), "lab": [round(v, 2) for v in lab], "notes": notes,
            "card": {"kept": card_patch["kept"], "spread": card_patch["spread"]},
            "spot": {"kept": spot_patch["kept"], "spread": spot_patch["spread"]}}


# --- The user's colour catalogue ---------------------------------------------
MAX_ENTRIES = 5000


def _entry(name, lab) -> dict:
    return {"name": str(name)[:80], "lab": [round(float(v), 2) for v in lab], "hex": hex_of_linear(linear_of_lab(lab))}


def _from_hex(name, value):
    match = re.fullmatch(r"#?\s*([0-9a-fA-F]{6})", str(value or "").strip())
    if not match:
        return None
    return {"name": str(name)[:80], "lab": [round(v, 2) for v in lab_of_hex(match.group(1))],
            "hex": "#" + match.group(1).upper()}


def _from_lab(name, values):
    try:
        lab = [float(str(v).strip().replace(",", ".")) for v in values]
    except (TypeError, ValueError):
        return None
    if len(lab) != 3 or not all(math.isfinite(v) for v in lab) or not 0 <= lab[0] <= 100:
        return None
    if abs(lab[1]) > 200 or abs(lab[2]) > 200:
        return None
    return _entry(name, lab)


def _rows(text: str) -> tuple[list[dict], int]:
    lines = [line for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return [], 0
    delimiter = ";" if lines[0].count(";") > lines[0].count(",") else ","
    reader = csv.reader(lines, delimiter=delimiter)
    try:
        header = [cell.strip().casefold() for cell in next(reader)]
    except (csv.Error, StopIteration):
        return [], 0
    if "name" not in header:
        return [], len(lines) - 1
    index = {key: header.index(key) for key in ("name", "hex", "l", "a", "b") if key in header}
    has_hex, has_lab = "hex" in index, all(k in index for k in ("l", "a", "b"))
    entries, skipped = [], 0
    for row in reader:
        cell = lambda key: row[index[key]].strip() if key in index and index[key] < len(row) else ""  # noqa: E731
        entry = (_from_hex(cell("name"), cell("hex")) if has_hex else None) or \
            (_from_lab(cell("name"), [cell("l"), cell("a"), cell("b")]) if has_lab else None)
        if entry is None or not entry["name"]:
            skipped += 1
        else:
            entries.append(entry)
    return entries, skipped


def _json(text: str) -> tuple[list[dict], int]:
    try:
        data = json.loads(text)
    except ValueError:
        return [], 0
    items = data.get("entries") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return [], 0
    entries, skipped = [], 0
    for item in items:
        entry = None
        if isinstance(item, dict) and item.get("name"):
            if item.get("hex") is not None:
                entry = _from_hex(item["name"], item["hex"])
            elif isinstance(item.get("lab"), (list, tuple)):
                entry = _from_lab(item["name"], item["lab"])
        if entry is None or not str(entry["name"]).strip():
            skipped += 1
        else:
            entry["name"] = str(entry["name"]).strip()
            entries.append(entry)
    return entries, skipped


def parse_catalogue(text: str) -> tuple[list[dict], int]:
    """Colours from a CSV (header name,hex or name,L,a,b; ',' or ';') or a JSON list; (entries, rows skipped)."""
    text = (text or "").lstrip("\ufeff")
    if text.lstrip()[:1] in ("[", "{"):
        entries, skipped = _json(text)
    else:
        entries, skipped = _rows(text)
    if len(entries) > MAX_ENTRIES:
        raise ColourError(tr("The colour catalogue has more than {count} colours.", count=MAX_ENTRIES))
    if not entries:
        raise ColourError(tr("The file holds no colours: use name,hex or name,L,a,b."))
    return entries, skipped


def nearest(entries: list[dict], lab, n: int = 3) -> dict:
    """The n closest catalogue colours: {matches: [{name, hex, de00}], verdict: good|ambiguous|none}."""
    scored = []
    for entry in entries or []:
        target = entry.get("lab")
        if not isinstance(target, (list, tuple)) or len(target) != 3:
            continue
        try:
            scored.append((delta_e00(lab, target), entry))
        except (TypeError, ValueError):
            continue
    scored.sort(key=lambda item: item[0])
    matches = [{"name": e["name"], "hex": e.get("hex", ""), "de00": round(d, 1)} for d, e in scored[:max(1, n)]]
    if not scored or scored[0][0] > 5:
        verdict = "none"
    elif len(scored) > 1 and scored[1][0] - scored[0][0] < 1.5:
        verdict = "ambiguous"
    else:
        verdict = "good"
    return {"matches": matches, "verdict": verdict}


# --- Storage of the user's catalogue -----------------------------------------
class ColourCatalogue:
    """The user's colour catalogue in colour-catalogue.json in AMPI's data folder, kept in memory once loaded. AMPI
    ships no colours: only the user puts any there."""

    FILE = "colour-catalogue.json"

    def __init__(self, data_dir) -> None:
        from pathlib import Path
        self.path = Path(data_dir) / self.FILE
        self._loaded = False
        self.name = ""
        self.entries: list[dict] = []

    def load(self) -> "ColourCatalogue":
        if not self._loaded:
            self._loaded = True
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                entries = data.get("entries") if isinstance(data, dict) else None
                if isinstance(entries, list) and all(isinstance(e, dict) and isinstance(e.get("lab"), list)
                                                     for e in entries) and entries:
                    self.entries = entries[:MAX_ENTRIES]
                    self.name = str(data.get("name") or self.FILE)[:200]
            except (OSError, ValueError):
                self.entries, self.name = [], ""
        return self

    @property
    def loaded(self) -> bool:
        return bool(self.entries)

    def count(self) -> int:
        return len(self.entries)

    def save(self, name: str, entries: list[dict]) -> None:
        text = json.dumps({"name": name, "entries": entries}, ensure_ascii=False)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(self.path)
        self._loaded, self.name, self.entries = True, name, entries

    def remove(self) -> None:
        self.path.unlink(missing_ok=True)
        self._loaded, self.name, self.entries = True, "", []
