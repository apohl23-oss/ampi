"""The file of a running Bambu Lab print and the objects in it, for object skipping.

Bambu Studio writes every object's id as identify_id into Metadata/slice_info.config; that id is what the printer
takes in a skip_objects command and reports back in s_obj. The plate's G-code marks the moves of each object with
"; start printing object, unique label id: N" … "; stop printing object, unique label id: N", so the outline of each
object comes from those moves (the bounding boxes in plate_N.json use other ids).

The file is read over FTPS (port 990, TLS from the first byte), only ever read: LAN prints sent from the slicer lie in
the root folder, cloud prints in /cache – or nowhere reachable."""

from __future__ import annotations

import ftplib
import html
import io
import logging
import re
import socket
import ssl
import tempfile
import time
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import IO, Iterable

from ..model import PrintObject
from ..object_use import ObjectUse

log = logging.getLogger(__name__)

FTPS_PORT = 990
MAX_FILE = 400 * 1024 * 1024          # never more than this from the printer
MAX_INFO = 2 * 1024 * 1024            # slice_info.config
MAX_GCODE = 1024 * 1024 * 1024        # larger plates are listed without outlines
FOLDERS = ("/", "/cache/")
PLATE = re.compile(r"plate_(\d{1,3})", re.IGNORECASE)
PLATE_GCODE = re.compile(r"Metadata/plate_(\d{1,3})\.gcode")
START = "; start printing object, unique label id: "
STOP = "; stop printing object, unique label id: "
LAYERS = "; total layer number: "
CHANGE_LAYER = "; CHANGE_LAYER"
MODEL_SUFFIX = re.compile(r"\.(stl|3mf|step|stp|obj|amf)$", re.IGNORECASE)
MOVES = ("G0 ", "G1 ", "G2 ", "G3 ")


class FileTooLarge(Exception):
    pass


@dataclass
class PlateObjects:
    objects: list[PrintObject] = field(default_factory=list)
    labelled: bool = True             # sliced with object labels, so the printer can leave objects out
    layers: int | None = None         # total layer count from the G-code header
    filaments: dict[int, float] = field(default_factory=dict)   # filament index (0-based) → grams used
    use: ObjectUse | None = None      # each object's filament per layer, for prints that leave objects out


# --- Finding the file ---------------------------------------------------------------------------------------------
def file_candidates(gcode_file: str, subtask_name: str) -> list[str]:
    """Where the file of the running print may lie on the printer, most likely first."""
    names: list[str] = []
    base = (gcode_file or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if base.lower().endswith(".3mf"):
        names.append(base)
    task = (subtask_name or "").strip()
    # The firmware copies the title verbatim, so "&" may arrive as "&amp;" while the file has the real character
    for name in dict.fromkeys((task, html.unescape(task))):
        if not name or "/" in name or "\\" in name:
            continue
        names += [name] if name.lower().endswith(".3mf") else [name + ".gcode.3mf", name + ".3mf"]
    names = [n for n in dict.fromkeys(names) if n and n not in (".", "..")]
    return [folder + name for name in names for folder in FOLDERS]


def plate_hint(gcode_file: str, plate_idx) -> int | None:
    """The plate being printed, if the printer says: from the file name (A1/P1) or plate_idx (X1, H2)."""
    match = PLATE.search(gcode_file or "")
    if match:
        return int(match.group(1))
    try:
        number = int(plate_idx)
    except (TypeError, ValueError):
        return None
    return number if number >= 1 else None


class _ImplicitFTPS(ftplib.FTP_TLS):
    """FTPS with TLS from the first byte. The printer drops a data connection that does not resume the TLS session
    of the control connection, so the data channel reuses it."""

    def connect(self, host="", port=FTPS_PORT, timeout=20.0, source_address=None):
        self.host, self.port, self.timeout = host, port, timeout
        raw = socket.create_connection((host, port), timeout)
        self.sock = self.context.wrap_socket(raw, server_hostname=host)
        self.af = self.sock.family
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size

    def storbinary(self, cmd, fp, blocksize=8192, callback=None, rest=None):
        """Like ftplib's, but without the TLS shutdown (unwrap) after the data: the printer never answers it, so an
        upload hung until the timeout although the file had been sent (ha-bambulab skips it for the same reason)."""
        self.voidcmd("TYPE I")
        with self.transfercmd(cmd, rest) as conn:
            while buf := fp.read(blocksize):
                conn.sendall(buf)
                if callback:
                    callback(buf)
        return self.voidresp()


def _context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False            # self-signed certificate without a matching host name
    ctx.verify_mode = ssl.CERT_NONE
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2    # session reuse; TLS 1.3 hangs some firmware
    return ctx


def _download(ftp: ftplib.FTP, path: str) -> IO[bytes]:
    buffer = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)
    size = 0

    def write(block: bytes) -> None:
        nonlocal size
        size += len(block)
        if size > MAX_FILE:
            raise FileTooLarge(path)
        buffer.write(block)

    try:
        ftp.retrbinary("RETR " + path, write)
    except BaseException:
        buffer.close()
        raise
    buffer.seek(0)
    return buffer


def load_plate(host: str, access_code: str, gcode_file: str, subtask_name: str, plate_idx=None,
               layers: int | None = None, timeout: float = 20.0) -> PlateObjects | None:
    """The objects of the running plate, read from the printer; None if its file is not there.

    Blocking (FTPS): run it in a thread. A file whose layer count differs from the printer's is an older file of the
    same name and is passed over."""
    candidates = file_candidates(gcode_file, subtask_name)
    if not candidates:
        return None
    hint = plate_hint(gcode_file, plate_idx)
    ftp = _ImplicitFTPS(context=_context(), timeout=timeout)
    ftp.connect(host, FTPS_PORT, timeout)
    try:
        ftp.login("bblp", access_code)
        ftp.prot_p()
        for path in candidates:
            try:
                archive = _download(ftp, path)
            except ftplib.error_perm:          # 550: not there
                continue
            except FileTooLarge:
                log.info("Bambu print file too large to read: %s", path)
                continue
            with archive:
                try:
                    plate = read_plate(archive, hint)
                except (zipfile.BadZipFile, ValueError, ET.ParseError) as exc:
                    log.info("Bambu print file %s not usable: %s", path, exc)
                    continue
            if layers and plate.layers and plate.layers != layers:
                log.info("Bambu print file %s has %s layers, the print %s – another file of that name",
                         path, plate.layers, layers)
                continue
            log.info("Bambu print file %s: %d objects, labelled %s, grams %s", path, len(plate.objects),
                     plate.labelled, sorted(plate.filaments.items()))
            return plate
        return None
    finally:
        try:
            ftp.quit()
        except Exception:
            ftp.close()


MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                                      "Dec"), start=1)}


def parse_list_line(line: str, now: float | None = None) -> dict | None:
    """One line of the printer's LIST answer, ls -l style: "-rw-rw-rw- 1 root root 1189250 Jun 12 2026 name" or, for
    files of the last months, "… Dec 13 20:58 name". None for folders and lines it cannot read."""
    parts = line.split(None, 8)
    if len(parts) < 9 or not parts[0].startswith("-") or not parts[4].isdigit():
        return None
    month, day, year_or_time = MONTHS.get(parts[5]), parts[6], parts[7]
    stamp = None
    if month and day.isdigit():
        now_tm = time.localtime(now)
        if ":" in year_or_time:
            hour, _, minute = year_or_time.partition(":")
            year = now_tm.tm_year
            stamp = time.mktime((year, month, int(day), int(hour or 0), int(minute or 0), 0, 0, 0, -1))
            if stamp > (now or time.time()) + 86400:          # "Dec 13 20:58" seen in January: last year
                stamp = time.mktime((year - 1, month, int(day), int(hour or 0), int(minute or 0), 0, 0, 0, -1))
        elif year_or_time.isdigit():
            stamp = time.mktime((int(year_or_time), month, int(day), 0, 0, 0, 0, 0, -1))
    return {"name": parts[8], "size": int(parts[4]), "modified": stamp}


def _session(host: str, access_code: str, timeout: float) -> _ImplicitFTPS:
    ftp = _ImplicitFTPS(context=_context(), timeout=timeout)
    ftp.connect(host, FTPS_PORT, timeout)
    try:
        ftp.login("bblp", access_code)
        ftp.prot_p()
    except BaseException:
        _close(ftp)                          # e.g. a wrong access code: do not leave the connection open
        raise
    return ftp


def _close(ftp: ftplib.FTP) -> None:
    try:
        ftp.quit()
    except Exception:
        ftp.close()


def list_dirs(host: str, access_code: str, folders: list[str], timeout: float = 20.0) -> dict[str, list[dict] | None]:
    """The files of some folders on the printer (name, size, modified), in one connection; subfolders are left out,
    None for a folder this model does not have. Blocking: run in a thread."""
    ftp = _session(host, access_code, timeout)
    found: dict[str, list[dict] | None] = {}
    try:
        for folder in folders:
            lines: list[str] = []
            try:
                ftp.retrlines("LIST " + folder, lines.append)
            except ftplib.error_perm:              # 550: no such folder
                found[folder] = None
                continue
            found[folder] = [f for f in map(parse_list_line, lines) if f]
        return found
    finally:
        _close(ftp)


def delete_files(host: str, access_code: str, paths: list[str], timeout: float = 20.0) -> list[str]:
    """Deletes files on the printer; returns the paths it deleted (a missing file is skipped). Blocking: run in a
    thread. The caller decides which paths are allowed."""
    ftp = _session(host, access_code, timeout)
    deleted = []
    try:
        for path in paths:
            try:
                ftp.delete(path)
                deleted.append(path)
            except ftplib.error_perm as exc:
                log.info("Bambu: %s not deleted: %s", path, exc)
        return deleted
    finally:
        _close(ftp)


def _missing(exc: ftplib.error_perm) -> bool:
    return str(exc).startswith("550")


def read_file(host: str, access_code: str, path: str, deliver, timeout: float = 30.0) -> None:
    """Reads one file of the printer for a download: deliver(size) first – None if the printer does not say –, then
    deliver(block) for every block; an exception from deliver ends the transfer. FileNotFoundError if the file is not
    there. Blocking (FTPS): run it in a thread. The caller decides which paths are allowed."""
    ftp = _session(host, access_code, timeout)
    try:
        ftp.voidcmd("TYPE I")
        try:
            size = ftp.size(path)
        except ftplib.error_perm as exc:
            if _missing(exc):
                raise FileNotFoundError(path) from None
            size = None                        # SIZE not offered: the download runs without a length
        except (ftplib.error_reply, ValueError):
            size = None
        deliver(size)
        try:
            ftp.retrbinary("RETR " + path, deliver, blocksize=64 * 1024)
        except ftplib.error_perm as exc:
            if _missing(exc):
                raise FileNotFoundError(path) from None
            raise
    finally:
        _close(ftp)


def fetch_file(host: str, access_code: str, path: str, timeout: float = 30.0) -> bytes:
    """One file of the printer, whole (at most MAX_FILE), for the G-code check before a print from the storage.
    FileNotFoundError if it is not there, FileTooLarge if it is larger. Blocking (FTPS): run it in a thread."""
    ftp = _session(host, access_code, timeout)
    try:
        try:
            archive = _download(ftp, path)
        except ftplib.error_perm as exc:
            if _missing(exc):
                raise FileNotFoundError(path) from None
            raise
        with archive:
            return archive.read()
    finally:
        _close(ftp)


def upload_file(host: str, access_code: str, name: str, data: bytes, timeout: float = 30.0) -> None:
    """Stores a file in the root of the printer's storage, where Bambu Studio puts the files it sends in LAN mode.

    The X1 series answers the upload with "426 Failure reading network stream.", because the data channel closes
    without the TLS shutdown the A1 mini never answers (see _ImplicitFTPS.storbinary). The file is complete all the
    same (seen on an X1C, firmware 01.12.01.00: 64886 of 64886 bytes), so a 426 counts as success when the printer
    then reports the file at its full size, as ha-bambulab does.

    Blocking (FTPS): run it in a thread. name is a plain file name without folders (checked by the caller)."""
    ftp = _session(host, access_code, timeout)
    try:
        try:
            ftp.storbinary("STOR " + name, io.BytesIO(data))
        except ftplib.error_temp as exc:
            if not str(exc).startswith("426") or _stored_size(ftp, name) != len(data):
                raise
            log.info("Bambu: the printer answered the upload of %s with %s, but the file arrived whole", name, exc)
    finally:
        _close(ftp)


def _stored_size(ftp: ftplib.FTP, name: str) -> int | None:
    """The size of a file on the printer, None if it is not there or the printer does not say."""
    try:
        return ftp.size(name)
    except (ftplib.Error, ValueError, OSError):
        return None


# --- Reading the file ---------------------------------------------------------------------------------------------
def read_plate(archive: IO[bytes], hint: int | None = None) -> PlateObjects:
    """Objects of one sliced plate of a .3mf: ids and names from slice_info.config, outlines from the G-code.

    The only plate with G-code is used; with several, the one the printer names. ValueError if that is unclear."""
    with zipfile.ZipFile(archive) as z:
        plates = {int(m.group(1)): name for name in z.namelist() if (m := PLATE_GCODE.fullmatch(name))}
        if not plates:
            raise ValueError("the file has no sliced plate")
        if len(plates) == 1:
            number = next(iter(plates))
        elif hint in plates:
            number = hint
        else:
            raise ValueError(f"the file has plates {sorted(plates)}, the printer names {hint}")
        info = _plate_info(z, number)
        if info is None:
            raise ValueError(f"slice_info.config has no plate {number}")
        entries, labelled, filaments = info
        gcode = z.getinfo(plates[number])
        outlines, layers, use = {}, None, None
        if gcode.file_size <= MAX_GCODE:
            use = ObjectUse()
            with z.open(gcode) as raw:
                outlines, layers = gcode_outlines(io.TextIOWrapper(raw, encoding="utf-8", errors="replace"), use)
        else:
            log.info("Plate G-code of %d MB: objects without outlines", gcode.file_size // 1_000_000)
    return PlateObjects(objects=_objects(entries, outlines), labelled=labelled, layers=layers, filaments=filaments,
                        use=use)


def _plate_info(z: zipfile.ZipFile, number: int) -> tuple[list[tuple[str, str, bool]], bool, dict[int, float]] | None:
    """Objects, whether they are labelled, and the grams each filament (0-based index) uses on this plate."""
    try:
        item = z.getinfo("Metadata/slice_info.config")
    except KeyError:
        raise ValueError("the file has no slice_info.config") from None
    if item.file_size > MAX_INFO:
        raise ValueError("slice_info.config is too large")
    root = ET.fromstring(z.read(item))
    for plate in root.iter("plate"):
        meta = {m.get("key"): m.get("value") for m in plate.findall("metadata")}
        if str(meta.get("index")) != str(number):
            continue
        entries = [(str(o.get("identify_id")), str(o.get("name") or ""), str(o.get("skipped")).lower() == "true")
                   for o in plate.findall("object") if str(o.get("identify_id") or "").isdigit()]
        return (entries, str(meta.get("label_object_enabled", "true")).lower() != "false",
                _filaments(plate))
    return None


def _filaments(plate) -> dict[int, float]:
    """What each filament of a plate uses: id is the slicer's 1-based filament number, index = id - 1. Several slicer
    filaments can feed from one tray, so the caller sums by tray."""
    used: dict[int, float] = {}
    for filament in plate.findall("filament"):
        try:
            index = int(filament.get("id")) - 1
            grams = float(filament.get("used_g"))
        except (TypeError, ValueError):
            continue
        if index >= 0 and grams > 0:
            used[index] = grams
    return used


def _objects(entries: list[tuple[str, str, bool]], outlines: dict[str, list[list[float]]]) -> list[PrintObject]:
    """Copies of one model share its name, so they are numbered in file order ("Bracket 1", "Bracket 2")."""
    bases = [MODEL_SUFFIX.sub("", name).replace("_", " ").strip() or f"#{ident}" for ident, name, _ in entries]
    counts = {b: bases.count(b) for b in bases}
    seen: dict[str, int] = {}
    objects = []
    for (ident, _name, skipped), base in zip(entries, bases):
        seen[base] = seen.get(base, 0) + 1
        polygon = outlines.get(ident)
        objects.append(PrintObject(id=ident, name=f"{base} {seen[base]}" if counts[base] > 1 else base,
                                   center=_centroid(polygon) if polygon else None, polygon=polygon,
                                   skipped=skipped))
    return objects


def gcode_outlines(lines: Iterable[str], use: ObjectUse | None = None) -> tuple[dict[str, list[list[float]]], int | None]:
    """The outline (convex hull of its extruding moves) of every labelled object, and the total layer count.

    Per object only the left- and rightmost x of every 1 mm row is kept: enough for the hull, small for long files.
    With use, the same pass also counts each object's filament per layer and tool (see object_use): the layer is the
    printer's layer_num, which "M73 L<n>" sets, and the tool the filament index of "T<n>"."""
    rows: dict[str, dict[int, list[float]]] = {}
    current: dict[int, list[float]] | None = None
    current_id: str | None = None
    layers: int | None = None
    reported: int | None = None          # the last "M73 L<n>": the printer's layer from then on
    changes = 0                          # layer-change comments, for files without M73 L
    tool = 0
    x = y = 0.0
    relative = absolute_e = False
    last_e = 0.0

    def mark(px: float, py: float) -> None:
        row = round(py)
        span = current.get(row)
        if span is None:
            current[row] = [px, px]
        elif px < span[0]:
            span[0] = px
        elif px > span[1]:
            span[1] = px

    for line in lines:
        if line.startswith(";"):
            if line.startswith(START):
                current_id = line[len(START):].strip()
                current = rows.setdefault(current_id, {})
            elif line.startswith(STOP):
                current, current_id = None, None
            elif line.startswith(CHANGE_LAYER):
                changes += 1          # the wipe of the layer's last object may follow: M73 L comes after it
            elif layers is None and line.startswith(LAYERS):
                try:
                    layers = int(line[len(LAYERS):].strip())
                except ValueError:
                    pass
            continue
        head = line[:3]
        if head in MOVES:
            nx = ny = e = None
            for word in line.split(";", 1)[0].split()[1:]:
                key = word[:1]
                if key in "XYE":
                    try:
                        value = float(word[1:])
                    except ValueError:
                        continue
                    if key == "X":
                        nx = value
                    elif key == "Y":
                        ny = value
                    else:
                        e = value
            tx = (x + nx if relative else nx) if nx is not None else x
            ty = (y + ny if relative else ny) if ny is not None else y
            de = 0.0
            if e is not None:
                de = e - last_e if absolute_e else e
                if absolute_e:
                    last_e = e
            if use is not None and de:
                use.add(current_id, tool, reported if reported is not None else changes, de)
            if current is not None and de > 0 and head != "G0 " and (nx is not None or ny is not None):
                mark(x, y)
                mark(tx, ty)
            x, y = tx, ty
        elif line.startswith("M73 "):
            for word in line.split(";", 1)[0].split()[1:]:
                if word[:1] == "L" and word[1:].isdigit():
                    reported = int(word[1:])
        elif line[:1] == "T":
            number = line.split(";", 1)[0].strip()[1:]
            if number.isdigit() and int(number) < 64:      # T255, T1000, T1100 are Bambu's own commands
                tool = int(number)
        elif line.startswith("G90"):
            relative = False
        elif line.startswith("G91"):
            relative = True
        elif line.startswith("M82"):
            absolute_e = True
        elif line.startswith("M83"):
            absolute_e = False
        elif line.startswith("G92"):
            for word in line.split(";", 1)[0].split()[1:]:
                if word[:1] == "E":
                    try:
                        last_e = float(word[1:])
                    except ValueError:
                        pass
    outlines = {}
    for ident, spans in rows.items():
        points = [(lo, float(r)) for r, (lo, _hi) in spans.items()] + [(hi, float(r)) for r, (_lo, hi) in spans.items()]
        hull = _hull(points)
        if len(hull) >= 3:
            outlines[ident] = [[round(px, 1), round(py, 1)] for px, py in hull]
    return outlines, layers


def _hull(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Convex hull, counter-clockwise (Andrew's monotone chain)."""
    pts = sorted(set(points))
    if len(pts) < 3:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _centroid(polygon: list[list[float]]) -> list[float]:
    area = cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(polygon, polygon[1:] + polygon[:1]):
        step = x0 * y1 - x1 * y0
        area += step
        cx += (x0 + x1) * step
        cy += (y0 + y1) * step
    if abs(area) < 1e-9:
        xs, ys = [p[0] for p in polygon], [p[1] for p in polygon]
        return [round((min(xs) + max(xs)) / 2, 1), round((min(ys) + max(ys)) / 2, 1)]
    return [round(cx / (3 * area), 1), round(cy / (3 * area), 1)]
