"""Builds a printable name tag (STL) from a short text: a rounded plate with a keyring hole and the text raised on
top. Pillow rasterises plate and text; runs of filled pixels are merged into boxes, and the boxes are written as one
binary STL (overlapping shells are unioned by the slicer per layer)."""

from __future__ import annotations

import struct
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PX = 0.2                      # mm per raster pixel
HEIGHT = 22.0                 # plate height in mm
BASE = 2.0                    # plate thickness in mm
RAISE = 1.2                   # text height above the plate in mm
HOLE = 5.0                    # keyring hole diameter in mm
RADIUS = 4.0                  # corner radius in mm
MARGIN = 3.0                  # text margin in mm
CAP = 11.0                    # target height of capital letters in mm
GAP = 6.0                     # space between copies on one plate in mm
FIELD = 150.0                 # copies are laid out within this square (fits a 180 mm bed with room to spare)
MAX_COPIES = 6
FONT_CANDIDATES = (
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/google-noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/liberation-sans/LiberationSans-Bold.ttf",
)
MAX_CHARS = 14


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    raise RuntimeError("no bold sans font found")


def clean_text(text: str) -> str:
    text = " ".join(str(text or "").split())[:MAX_CHARS]
    if not text:
        raise ValueError("empty text")
    return text


def _rasters(text: str) -> tuple[Image.Image, Image.Image]:
    size = 10
    font = _font(size)
    # Scale the font so a capital "H" is CAP mm high.
    while True:
        box = font.getbbox("H")
        if (box[3] - box[1]) * PX >= CAP:
            break
        size += 2
        font = _font(size)
    tb = font.getbbox(text)
    text_w = (tb[2] - tb[0]) * PX
    width = MARGIN + HOLE + MARGIN + text_w + MARGIN
    w, h = round(width / PX), round(HEIGHT / PX)
    plate = Image.new("1", (w, h), 0)
    draw = ImageDraw.Draw(plate)
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=round(RADIUS / PX), fill=1)
    cx, cy, r = round((MARGIN + HOLE / 2) / PX), h // 2, round(HOLE / 2 / PX)
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=0)
    letters = Image.new("1", (w, h), 0)
    cap = font.getbbox("H")
    x = round((MARGIN + HOLE + MARGIN) / PX) - tb[0]
    y = (h - (cap[3] - cap[1])) // 2 - cap[1]
    ImageDraw.Draw(letters).text((x, y), text, font=font, fill=1)
    return plate, letters


def _boxes(img: Image.Image) -> list[tuple[int, int, int, int]]:
    """Merges filled pixels into rectangles (x0, y0, x1, y1), pixel units, end exclusive."""
    w, h = img.size
    data = img.load()
    rows = []
    for y in range(h):
        runs, x = [], 0
        while x < w:
            if data[x, y]:
                start = x
                while x < w and data[x, y]:
                    x += 1
                runs.append((start, x))
            else:
                x += 1
        rows.append(runs)
    boxes, open_ = [], {}
    for y, runs in enumerate(rows + [[]]):
        current = set(runs)
        for run in list(open_):
            if run not in current:
                boxes.append((run[0], open_.pop(run), run[1], y))
        for run in runs:
            open_.setdefault(run, y)
    return boxes


def _box_triangles(x0, y0, x1, y1, z0, z1):
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return [(v[a], v[b], v[c]) for a, b, c in faces]


def measure(text: str) -> float:
    """Width of the tag for this text in mm."""
    return round(_rasters(clean_text(text))[0].size[0] * PX, 1)


def capacity(width: float) -> int:
    """How many tags of this width fit on one plate (at most MAX_COPIES); 0 when not even one fits."""
    if width > FIELD:
        return 0
    columns = int((FIELD + GAP) // (width + GAP))
    rows = int((FIELD + GAP) // (HEIGHT + GAP))
    return min(MAX_COPIES, columns * rows)


def per_plate(copies: int, width: float) -> int:
    """Tags per plate for an order of copies tags: the largest number that fits on one plate and divides the order,
    so every plate of the series is the same file and no tag is printed too many."""
    fit = capacity(width)
    if fit < 1:
        raise ValueError(f"a tag of {width:.0f} mm does not fit on one plate")
    return max(n for n in range(1, min(fit, copies) + 1) if copies % n == 0)


def layout(width: float, copies: int) -> tuple[int, int]:
    """Columns and rows for copies of a tag width mm wide, inside FIELD; ValueError when they do not fit."""
    if not 1 <= copies <= MAX_COPIES:
        raise ValueError(f"copies must be 1 to {MAX_COPIES}")
    columns = max(1, min(copies, int((FIELD + GAP) // (width + GAP))))
    rows = -(-copies // columns)
    if width > FIELD or rows * (HEIGHT + GAP) - GAP > FIELD:
        raise ValueError(f"{copies} tags of {width:.0f} mm do not fit on one plate")
    return columns, rows


def build(text: str, out: Path, copies: int = 1) -> dict:
    """Writes the tag as a binary STL; several copies lie side by side in a grid, as one object on one plate."""
    text = clean_text(text)
    plate, letters = _rasters(text)
    w, h = plate.size
    columns, rows = layout(w * PX, copies)
    tag = []
    for layer, (z0, z1) in ((plate, (0.0, BASE)), (letters, (BASE, BASE + RAISE))):
        for bx0, by0, bx1, by1 in _boxes(layer):
            # image rows grow downwards; flip so the text reads correctly from above
            tag.append((bx0 * PX, (h - by1) * PX, bx1 * PX, (h - by0) * PX, z0, z1))
    triangles = []
    for n in range(copies):
        dx, dy = (n % columns) * (w * PX + GAP), (rows - 1 - n // columns) * (HEIGHT + GAP)
        for x0, y0, x1, y1, z0, z1 in tag:
            triangles += _box_triangles(x0 + dx, y0 + dy, x1 + dx, y1 + dy, z0, z1)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("wb") as fh:
        fh.write(b"AMPI name tag".ljust(80, b" "))
        fh.write(struct.pack("<I", len(triangles)))
        for tri in triangles:
            fh.write(struct.pack("<3f", 0.0, 0.0, 0.0))
            for vertex in tri:
                fh.write(struct.pack("<3f", *vertex))
            fh.write(b"\0\0")
    return {"text": text, "copies": copies, "width_mm": round(w * PX, 1), "height_mm": HEIGHT,
            "thickness_mm": BASE + RAISE, "layout": [columns, rows], "triangles": len(triangles), "stl": str(out)}


if __name__ == "__main__":
    import json
    import sys
    print(json.dumps(build(sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 1)))
