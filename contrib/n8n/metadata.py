"""Completes the metadata the Bambu Studio command line leaves out of a sliced 3MF, as the Studio window writes it.

The command line (2.09.02) writes an empty printer_model_id, a garbage first_layer_time, no filament load time and
no plate pictures. The printer's own screen and start checks read Metadata/slice_info.config and the pictures, so
they are filled in here: the model id from the system printer model, the load time from the machine preset, and
top-down pictures of the model drawn from its STL."""

from __future__ import annotations

import io
import re
import struct
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

PICTURES = ("plate_1.png", "plate_no_light_1.png", "top_1.png", "pick_1.png")
SMALL = "plate_1_small.png"


def model_id(system: Path, machine: dict) -> str:
    """The printer model's id (X1 Carbon: BL-P001, A1 mini: N1) from the system profile of its printer model."""
    import json
    path = system / "machine" / f"{machine.get('printer_model', '')}.json"
    if not path.exists():
        return ""
    return str(json.loads(path.read_text(encoding="utf-8")).get("model_id") or "")


def _triangles(stl: Path) -> list[tuple[tuple[float, float, float], ...]]:
    data = stl.read_bytes()
    count = struct.unpack_from("<I", data, 80)[0]
    tris = []
    for i in range(count):
        values = struct.unpack_from("<12f", data, 84 + i * 50)
        tris.append((values[0:3], values[3:6], values[6:9], values[9:12]))
    return tris


def pictures(stl: Path, colour: str, size: int = 512) -> dict[str, bytes]:
    """Top-down pictures of the model: its level faces, lighter the higher they are, on a clear background. The
    normal is worked out from the corners, as an STL may store none."""
    def level(t) -> bool:
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = t[1:]
        ux, uy, uz, vx, vy, vz = bx - ax, by - ay, bz - az, cx - ax, cy - ay, cz - az
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        length = (nx * nx + ny * ny + nz * nz) ** 0.5
        return length > 0 and abs(nz) > 0.7 * length

    tris = [t for t in _triangles(stl) if level(t)]
    xs = [p[0] for t in tris for p in t[1:]]
    ys = [p[1] for t in tris for p in t[1:]]
    zs = [p[2] for t in tris for p in t[1:]]
    if not xs:
        raise ValueError("no faces looking up in the model")
    x0, x1, y0, y1, z0, z1 = min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)
    scale = 0.86 * size / max(x1 - x0, y1 - y0)
    ox = (size - (x1 - x0) * scale) / 2
    oy = (size - (y1 - y0) * scale) / 2
    hexcode = (colour or "#A03CF7").lstrip("#")
    base = tuple(int(hexcode[i:i + 2], 16) for i in (0, 2, 4))
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for tri in sorted(tris, key=lambda t: max(p[2] for p in t[1:])):
        height = (max(p[2] for p in tri[1:]) - z0) / ((z1 - z0) or 1)
        light = 0.62 + 0.38 * height
        fill = tuple(min(255, int(c * light + 40 * height)) for c in base) + (255,)
        points = [(ox + (p[0] - x0) * scale, size - (oy + (p[1] - y0) * scale)) for p in tri[1:]]
        draw.polygon(points, fill=fill, outline=fill)
    out = {}
    for name in PICTURES:
        buf = io.BytesIO()
        img.save(buf, "PNG")
        out[name] = buf.getvalue()
    small = img.resize((128, 128), Image.LANCZOS)
    buf = io.BytesIO()
    small.save(buf, "PNG")
    out[SMALL] = buf.getvalue()
    return out


def _first_layer_seconds(slice_info: str) -> float:
    prediction = float((re.search(r'key="prediction" value="([\d.]+)"', slice_info) or [0, "0"])[1])
    ranges = re.search(r'layer_ranges="(\d+) (\d+)"', slice_info)
    layers = int(ranges.group(2)) + 1 if ranges else 10
    return max(10.0, 2.0 * prediction / max(layers, 1))


def complete(path: Path, *, stl: Path, model: str, load_time: float, colour: str) -> dict:
    """Rewrites the 3MF in place with the missing metadata and pictures; returns what was changed."""
    with zipfile.ZipFile(path) as zf:
        entries = [(info, zf.read(info.filename)) for info in zf.infolist()]
    changed = {}
    pics = pictures(stl, colour)
    result = []
    for info, data in entries:
        name = info.filename
        if name == "Metadata/slice_info.config":
            text = data.decode("utf-8")
            if model:
                text = text.replace('key="printer_model_id" value=""', f'key="printer_model_id" value="{model}"')
                changed["printer_model_id"] = model
            match = re.search(r'key="first_layer_time" value="([^"]*)"', text)
            try:
                bad = match is not None and not (0 < float(match.group(1)) < 86400)
            except ValueError:
                bad = True
            if bad:
                seconds = _first_layer_seconds(text)
                text = text.replace(match.group(0), f'key="first_layer_time" value="{seconds:.6f}"')
                changed["first_layer_time"] = round(seconds, 1)
            if load_time and 'total_load_time="0.00"' in text:
                text = text.replace('total_load_time="0.00"', f'total_load_time="{load_time:.2f}"', 1)
                changed["total_load_time"] = load_time
            data = text.encode("utf-8")
        elif name == "Metadata/model_settings.config" and b"thumbnail_file" not in data:
            text = data.decode("utf-8")
            extra = ('    <metadata key="thumbnail_file" value="Metadata/plate_1.png"/>\n'
                     '    <metadata key="thumbnail_no_light_file" value="Metadata/plate_no_light_1.png"/>\n'
                     '    <metadata key="top_file" value="Metadata/top_1.png"/>\n'
                     '    <metadata key="pick_file" value="Metadata/pick_1.png"/>\n'
                     '    <metadata key="pattern_bbox_file" value="Metadata/plate_1.json"/>\n')
            anchor = '<metadata key="gcode_file" value="Metadata/plate_1.gcode"/>\n'
            if anchor in text:
                text = text.replace(anchor, anchor + extra, 1)
                changed["thumbnail_refs"] = True
            data = text.encode("utf-8")
        result.append((info, data))
    present = {info.filename for info, _ in entries}
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w") as out:
        for info, data in result:
            out.writestr(info, data, compress_type=info.compress_type)
            if info.filename == "[Content_Types].xml":       # pictures right after it, as the Studio window does
                for pic, blob in pics.items():
                    if f"Metadata/{pic}" not in present:
                        out.writestr(zipfile.ZipInfo(f"Metadata/{pic}", date_time=info.date_time), blob,
                                     compress_type=zipfile.ZIP_STORED)
                        changed.setdefault("pictures", []).append(pic)
    tmp.replace(path)
    return changed


if __name__ == "__main__":  # a quick look: python metadata.py <3mf> <stl> <model id> <load time> <colour>
    import sys
    print(complete(Path(sys.argv[1]), stl=Path(sys.argv[2]), model=sys.argv[3], load_time=float(sys.argv[4]),
                   colour=sys.argv[5]))
