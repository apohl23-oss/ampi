"""USB devices on this computer: serial ports (printer boards) and cameras, listed without connecting to them.

Listing never opens a serial port: opening one restarts many printer boards (the DTR line), and that ends a print
from their SD card. check_port() opens one only when the user presses "Check" for it (the page asks first), and asks
it for its firmware (M115). Cameras are only listed (ffmpeg and libcamera ask the system for them), never streamed
from. Everything a device reports about itself is untrusted text: names are cleaned and kept short.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from .discovery import clean
from .i18n import tr
from .proc import no_window

log = logging.getLogger(__name__)

# Chips printer boards use, by USB vendor and product ID (None: every product of the vendor). Only a hint: a CH340
# or a CP210x sits on ESP32 boards and Zigbee sticks too; what runs behind it only check_port() tells.
CHIPS: dict[tuple[str, str | None], tuple[str, str]] = {
    ("1a86", "7523"): ("CH340", "adapter"),
    ("1a86", "55d4"): ("CH9102", "adapter"),
    ("0403", "6001"): ("FTDI FT232R", "adapter"),
    ("0403", "6015"): ("FTDI FT-X", "adapter"),
    ("10c4", "ea60"): ("Silicon Labs CP210x", "adapter"),
    ("0483", "5740"): ("STM32", "board"),          # the virtual serial port of Marlin on STM32 boards
    ("2341", None): ("Arduino", "board"),
    ("2a03", None): ("Arduino", "board"),
    ("27b1", None): ("UltiMachine RAMBo", "board"),
    ("2c99", None): ("Prusa Research", "printer"),
    ("1d50", "614e"): ("Klipper", "klipper"),       # Klipper's own firmware: driven by the computer that runs Klipper
}
PI_CAMERAS = {"ov5647": "Camera Module 1", "imx219": "Camera Module 2", "imx708": "Camera Module 3",
              "imx477": "HQ Camera", "imx296": "Global Shutter Camera", "imx500": "AI Camera"}

BAUD_RATES = (115200, 250000)    # the usual speeds of Marlin; boards with their own USB port ignore it
BOOT_S = 2.5                     # boards that restart when the port opens talk first (and a bootloader is silent)
QUIET_S = 0.6                    # ... their greeting is over after this long without a new line
ANSWER_S = 3.0                   # how long a board gets to answer M115
MAX_LINES = 200
OPEN_TIMEOUT_S = 5.0             # opening a port: a board that stopped (Marlin after M112) holds it without limit
CLOSE_TIMEOUT_S = 3.0            # ... and closing it can hang the same way (see call_bounded)
_checking = threading.Lock()     # one check at a time: two would open the same board twice
_KEY_SALT = os.urandom(16)       # the page names a port by a key of this AMPI process (see key_of)

_LOG_PREFIX = re.compile(r"^\[[^\]]*@[^\]]*\]\s*")      # ffmpeg's "[dshow @ 0x1234] " in front of each line
_PNP_ID = re.compile(r"USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", re.IGNORECASE)
_FIELD = re.compile(r"(?:X-)?([A-Z][A-Z0-9_]{2,}):\s*")  # M115: "FIRMWARE_NAME:Marlin 2.1.2 MACHINE_TYPE:Ender-3"
# A login console behind a USB serial adapter (the debug port of a single-board computer) answers M115 like this
_CONSOLE = re.compile(r"(?i)\b(?:login|password|passwort|kennwort)\s*:|command not found")
# AVFoundation lists more than cameras plugged in: the user's iPhone (Continuity, named after its owner) and the
# virtual cameras of other programs
# ffmpeg 9 appends " [uid:0x31230000a10f183] [serial:…]" to each AVFoundation name: the serial number stays out of
# the name; a USB camera's uid ends in its vendor and product ID (the location in front)
_AVF_SUFFIX = re.compile(r"\s*\[(?:uid|serial):[^\]]*\]", re.IGNORECASE)
_AVF_USB_UID = re.compile(r"\[uid:0x([0-9a-f]{9,16})\]", re.IGNORECASE)
_NOT_PLUGGED_IN = re.compile(r"(?i)\b(?:iphone|ipad|desk view|continuity|virtual|obs|camo|snap camera|mmhmm|ndi)\b")


def chip_of(vid: str, pid: str) -> tuple[str, str]:
    """(chip, kind) for a USB vendor and product ID (lower-case hex), or ("", "") for one AMPI does not know."""
    return CHIPS.get((vid, pid)) or CHIPS.get((vid, None)) or ("", "")


def key_of(device: str) -> str:
    """The name the page gives a port: the stable Linux name holds the serial number of many devices, and the page
    needs none. It holds while AMPI runs; after a restart the page searches again."""
    return hashlib.sha256(_KEY_SALT + device.encode()).hexdigest()[:16]


def public_port(port: str) -> str:
    """The port as the AI may see it: macOS names many ports after the device's serial number
    (/dev/cu.usbserial-A50285BI, /dev/cu.usbmodemCZPX1234), and that part is cut off."""
    return re.sub(r"^(/dev/(?:cu|tty)\.(?:usbserial|usbmodem|wchusbserial|SLAB_USBtoUART)).+$", "\\1…", port)


def _natural(text: str) -> list:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", text)]        # COM3 before COM10


# -- serial ports -------------------------------------------------------------------------------------------------


def _serial_links(folder: str = "/dev/serial/by-id") -> dict[str, str]:
    """Linux: the stable names udev gives serial devices, by the device they point to (/dev/ttyUSB0 changes when
    something else is plugged in first; /dev/serial/by-id/usb-1a86_USB_Serial-if00-port0 does not)."""
    links: dict[str, str] = {}
    with contextlib.suppress(OSError):
        for link in sorted(Path(folder).iterdir()):
            with contextlib.suppress(OSError):
                links[os.path.realpath(link)] = str(link)
    return links


def _port_name(text: str) -> str:
    return re.sub(r"\s*\((COM\d+|tty[^)]*)\)\s*$", "", text or "")     # Windows: "USB-SERIAL CH340 (COM3)"


def serial_ports(comports=None, links: dict[str, str] | None = None) -> list[dict]:
    """The USB serial ports, sorted: {"device", "key", "port", "vid", "pid", "chip", "kind", "name",
    "manufacturer", "serial"}. device is the name to keep (on Linux the stable /dev/serial/by-id path), key the
    page's name for it (key_of), port the one the system uses now (COM3, /dev/ttyACM0, /dev/cu.usbserial-110).
    serial is the USB serial number if the device has one: it stays on this computer (never in a report, on the page
    or with the AI). Ports without a USB device behind them (built-in, Bluetooth) are left out."""
    if comports is None:
        try:
            from serial.tools.list_ports import comports
        except ImportError:                 # pyserial missing (an old installation): no ports, nothing breaks
            return []
    if links is None:
        links = _serial_links() if sys.platform.startswith("linux") else {}
    out = []
    try:
        found = list(comports())
    except Exception as e:                   # an unusual driver can make the system query fail: no ports then
        log.warning("Listing the serial ports failed: %s", e)
        return []
    for info in found:
        if info.vid is None:
            continue
        vid, pid = f"{info.vid:04x}", f"{info.pid or 0:04x}"
        chip, kind = chip_of(vid, pid)
        device = links.get(os.path.realpath(info.device), info.device) if links else info.device
        out.append({"device": device, "key": key_of(device), "port": info.device, "vid": vid, "pid": pid,
                    "chip": chip, "kind": kind,
                    "name": clean(info.product or _port_name(info.description or "")),
                    "manufacturer": clean(info.manufacturer or ""), "serial": clean(info.serial_number or "", 40)})
    return sorted(out, key=lambda p: _natural(p["port"]))


# -- cameras --------------------------------------------------------------------------------------------------------


def parse_dshow(text: str) -> list[dict]:
    """The video devices in ffmpeg's DirectShow list (-list_devices true -f dshow). Hardware cameras have an
    alternative name "@device_pnp_…" with their USB IDs; virtual ones (OBS, VR headsets) "@device_sw_…" are left
    out. Newer ffmpeg marks each device "(video)" or "(audio)", older ones list them under a heading."""
    devices: list[dict] = []
    section, last = "", None
    for line in text.splitlines():
        body = _LOG_PREFIX.sub("", line).strip()
        low = body.lower()
        if low.startswith("directshow video devices"):
            section = "video"
            continue
        if low.startswith("directshow audio devices"):
            section = "audio"
            continue
        alt = re.match(r'alternative name\s+"(.+)"$', body, re.IGNORECASE)
        if alt:
            if last is not None:
                last["alt"] = alt.group(1)
            continue
        named = re.match(r'"(.+)"(?:\s+\(([^)]*)\))?$', body)
        if named:
            kinds = named.group(2)
            video = "video" in kinds if kinds is not None else section == "video"
            last = {"name": named.group(1)} if video else None
            if last is not None:
                devices.append(last)
    kept, seen = [], set()
    for d in devices:
        alt = d.get("alt", "")
        if (alt and not alt.lower().startswith("@device_pnp_")) or (d["name"], alt) in seen:
            continue                     # virtual, or a second time (a device with video and audio is listed twice)
        seen.add((d["name"], alt))
        kept.append(d)
    cameras, names = [], [d["name"] for d in kept]
    for d in kept:
        alt = d.get("alt", "")
        ids = re.search(r"vid_([0-9a-f]{4})&pid_([0-9a-f]{4})", alt, re.IGNORECASE)
        cameras.append({"device": alt if names.count(d["name"]) > 1 and alt else d["name"], "name": clean(d["name"]),
                        "vid": ids.group(1).lower() if ids else "", "pid": ids.group(2).lower() if ids else "",
                        "backend": "dshow", "alt": alt})
    return cameras


def parse_avfoundation(text: str) -> list[dict]:
    """The cameras in ffmpeg's AVFoundation list (-f avfoundation -list_devices true): the video devices without
    the screens ("Capture screen 0"), the user's iPhone or iPad (Continuity: its name holds the owner's name) and
    virtual cameras. Names without ffmpeg 9's "[uid:…] [serial:…]"."""
    cameras, section = [], ""
    for line in text.splitlines():
        body = _LOG_PREFIX.sub("", line).strip()
        low = body.lower()
        if low.endswith("video devices:"):
            section = "video"
            continue
        if low.endswith("audio devices:"):
            section = "audio"
            continue
        entry = re.match(r"\[(\d+)\]\s+(.+)$", body)
        if not entry or section != "video":
            continue
        name = _AVF_SUFFIX.sub("", entry.group(2)).strip()
        if not name or name.lower().startswith("capture screen") or _NOT_PLUGGED_IN.search(name):
            continue
        uid = _AVF_USB_UID.search(entry.group(2))
        ids = uid.group(1)[-8:].lower() if uid else ""
        cameras.append({"device": name, "name": clean(name), "vid": ids[:4], "pid": ids[4:],
                        "backend": "avfoundation", "index": entry.group(1)})
    # ffmpeg takes a camera by its name; by its number only where the name cannot say which one it is (several with
    # one name, or one ffmpeg would read as a number or cut at its ":"), since a number taken a moment later can name
    # another device when a camera is unplugged in between
    names = [c["device"] for c in cameras]
    for c in cameras:
        name = c["device"]
        c["by_index"] = names.count(name) > 1 or name[:1].isdigit() or ":" in name or '"' in name
    return cameras


def parse_rpicam(text: str) -> list[dict]:
    """The camera modules in "rpicam-hello --list-cameras" ("0 : imx708 [4608x2592 …] (/base/…/imx708@1a)").
    libcamera lists USB cameras there too; those come from the V4L2 list and are left out here."""
    cameras = []
    for line in text.splitlines():
        entry = re.match(r"\s*(\d+)\s*:\s*(\S+)\s*\[[^\]]*\]\s*\(([^)]*)\)", line)
        if not entry or "usb" in entry.group(3).lower():
            continue
        sensor = entry.group(2).lower()
        name = PI_CAMERAS.get(sensor) or PI_CAMERAS.get(sensor.split("_")[0])     # imx708_wide, imx708_noir
        cameras.append({"device": f"rpicam:{entry.group(1)}",
                        "name": clean(f"Raspberry Pi {name} ({sensor})" if name else sensor), "vid": "", "pid": "",
                        "backend": "rpicam"})
    return cameras


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return ""


def _v4l_name(name: str) -> str:
    """uvcvideo names a node "<product>: <interface>"; cheap cameras leave the interface empty ("USB Camera: ") or
    repeat the product ("C920: C920")."""
    left, sep, right = name.strip().partition(": ")
    if not sep:
        return name.strip().rstrip(":").strip()
    return left if not right.strip() or right.strip() == left else name.strip()


def _links(folder: str, resolve) -> dict[str, str]:
    """{device node: its link in folder} (the first link of a node, sorted by name)."""
    found: dict[str, str] = {}
    with contextlib.suppress(OSError):
        for link in sorted(Path(folder).iterdir()):
            with contextlib.suppress(OSError):
                found.setdefault(resolve(link), str(link))
    return found


def linux_cameras(sysfs: str = "/sys/class/video4linux", dev: str = "/dev", links: str = "/dev/v4l/by-id",
                  resolve=os.path.realpath, port_links: str = "/dev/v4l/by-path") -> list[dict]:
    """USB cameras through V4L2, read from sysfs without opening them. A webcam has several /dev/video nodes (the
    picture and metadata): only the first (index 0) shows pictures. Nodes that are no USB device (the codec and
    ISP of a Raspberry Pi, capture cards) are left out; camera modules come from parse_rpicam(). "bypath" is the
    node's name by its USB port (no serial number in it): it tells two cameras with the same name apart."""
    stable, ports = _links(links, resolve), _links(port_links, resolve)
    cameras = []
    try:
        nodes = sorted(Path(sysfs).glob("video*"), key=lambda p: int(re.sub(r"\D", "", p.name) or 0))
    except OSError:
        return []
    for node in nodes:
        if _read(node / "index") not in ("", "0"):
            continue
        device = Path(resolve(node / "device"))
        if "/usb" not in device.as_posix():
            continue
        usb = next((p for p in (device, *device.parents) if (p / "idVendor").exists()), None)
        path = str(Path(dev) / node.name)
        if not os.path.exists(path):     # in Docker sysfs shows the host's cameras, /dev only those passed in
            continue
        cameras.append({"device": stable.get(resolve(path), path), "path": path,
                        "bypath": ports.get(resolve(path), ""),
                        "name": clean((_read(usb / "product") if usb else "") or _v4l_name(_read(node / "name"))
                                      or node.name),
                        "vid": _read(usb / "idVendor") if usb else "", "pid": _read(usb / "idProduct") if usb else "",
                        "backend": "v4l2"})
    return cameras


def _run(cmd: list[str], timeout: float = 8.0) -> str:
    """stdout and stderr of a helper program (ffmpeg writes its device list to stderr), "" if it cannot run. Read as
    UTF-8: ffmpeg writes device names so, and of pnputil's text AMPI only needs the ASCII device IDs."""
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              stdin=subprocess.DEVNULL, **no_window())
    except (OSError, subprocess.SubprocessError):
        return ""
    return (done.stdout or "") + (done.stderr or "")


def cameras(run=_run, ffmpeg: str | None = None, platform: str = sys.platform) -> tuple[list[dict], bool]:
    """(cameras, listed): the cameras on this computer. On Windows and macOS ffmpeg lists them (listed is False
    when ffmpeg is missing); on Linux sysfs does, plus rpicam-hello for the camera module of a Raspberry Pi."""
    if platform.startswith("linux"):
        found = linux_cameras()
        tool = shutil.which("rpicam-hello") or shutil.which("libcamera-hello")
        if tool:
            found += parse_rpicam(run([tool, "--list-cameras"]))
        return found, True
    if ffmpeg is None:
        from .printers.bambu import find_ffmpeg     # here: the printer package is not needed for anything else

        ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return [], False
    if platform == "win32":
        return parse_dshow(run([ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"])), True
    if platform == "darwin":
        return parse_avfoundation(run([ffmpeg, "-hide_banner", "-f", "avfoundation", "-list_devices", "true",
                                       "-i", ""])), True
    return [], True


def scan() -> dict:
    """What is plugged in now, no port opened: {"serial": [...], "cameras": [...], "cameras_listed": bool}."""
    cams, listed = cameras()
    return {"serial": serial_ports(), "cameras": cams, "cameras_listed": listed}


# -- what the system check reports ----------------------------------------------------------------------------------


def missing_groups(found: dict) -> list[str]:
    """Linux: the groups the user of AMPI lacks to open the devices found (usually dialout and video)."""
    if not sys.platform.startswith("linux") or os.geteuid() == 0:
        return []
    import grp

    groups: set[str] = set()
    paths = [p["port"] for p in found.get("serial") or []]
    paths += [c["path"] for c in found.get("cameras") or [] if c.get("path")]
    for path in paths:
        try:
            if os.access(path, os.R_OK | os.W_OK):
                continue
            group = grp.getgrgid(os.stat(path).st_gid).gr_name
        except (OSError, KeyError):
            continue
        if group != "root":              # a device only root may open: a group does not help
            groups.add(group)
    return sorted(groups)


def group_command(groups: list[str]) -> str:
    """The command to copy: $USER and not the name itself, so the check names nobody (the shell fills it in)."""
    return f"sudo usermod -aG {','.join(groups)} $USER"


def missing_drivers(run=_run, platform: str = sys.platform) -> list[str]:
    """Windows: the known serial chips that are plugged in but have no working driver (a CH340 without its driver
    gets no COM port). pnputil's text is in the language of Windows, the device IDs are not."""
    if platform != "win32":
        return []
    chips: list[str] = []
    for vid, pid in _PNP_ID.findall(run(["pnputil", "/enum-devices", "/connected", "/problem"])):
        chip, _ = chip_of(vid.lower(), pid.lower())
        if chip and chip not in chips:
            chips.append(chip)
    return chips


# -- the check on request -------------------------------------------------------------------------------------------


def _parse_area(line: str) -> dict | None:
    """M115 geometry ``area:{full:{min:{x:..,y:..,z:..},max:{...}}}`` (or area:{min:..,max:..}): numeric x/y/z
    only, unknown keys dropped. None when no complete numeric min/max pair was read."""
    blocks: dict[str, dict[str, float]] = {}
    for axis in ("min", "max"):
        m = re.search(axis + r":\{([^}]*)\}", line)
        if not m:
            return None
        values = {k: float(v) for k, v in re.findall(r"\b([xyz]):(-?\d+(?:\.\d+)?)", m.group(1))}
        if set(values) != {"x", "y", "z"}:
            return None
        blocks[axis] = values
    return blocks


def parse_m115(lines: list[str]) -> dict | None:
    """The firmware's answer to M115: {"name", "version", "machine", "family", "capabilities", "caps", "area"}, or
    None without a FIRMWARE_NAME. ``caps`` keeps every valid Cap:<NAME>:0|1 as a bool (explicit :0 retained;
    a missing cap means off); ``capabilities`` stays for current callers (the :1 names). ``area`` holds numeric
    min/max only. The UUID some boards send is left out: it would identify the printer."""
    fields: dict[str, str] = {}
    caps_list: list[str] = []
    caps: dict[str, bool] = {}
    area: dict | None = None
    for line in lines:
        if line.startswith("Cap:"):
            name, _, value = line[4:].partition(":")
            if value.strip() in ("0", "1") and re.fullmatch(r"[A-Z0-9_]{2,40}", name):
                caps[name] = value.strip() == "1"
                if caps[name]:
                    caps_list.append(name)
            continue
        if line.startswith("area:"):
            area = _parse_area(line) or area
            continue
        if "FIRMWARE_NAME" not in line or fields:
            continue
        parts = _FIELD.split(line[line.index("FIRMWARE_NAME"):])
        fields = {parts[i]: parts[i + 1].strip().rstrip(",").strip() for i in range(1, len(parts) - 1, 2)}
    name = fields.get("FIRMWARE_NAME", "")
    if not name:
        return None
    low = name.lower()
    family = ("klipper" if "klipper" in low else "reprap" if "reprapfirmware" in low else
              "prusa" if "prusa" in low else "smoothie" if "smoothie" in low else
              "repetier" if "repetier" in low else "marlin" if "marlin" in low else "other")
    return {"name": clean(re.sub(r"\s*\([^)]*\)\s*$", "", name), 80), "version": clean(fields.get("FIRMWARE_VERSION")),
            "machine": clean(fields.get("MACHINE_TYPE") or fields.get("ELECTRONICS")),     # RRF: its electronics
            "family": family, "capabilities": sorted(set(caps_list))[:60], "caps": caps, "area": area}


def _lines(port, seconds: float, quiet: float | None = None, until=None) -> list[str]:
    """Reads lines for up to seconds; stops early after quiet seconds without data (once something came) or when
    until(lines) is true. An unfinished last line counts too: a login prompt waits without a line break."""
    lines: list[str] = []
    buffer = b""
    last = time.monotonic()
    end = last + seconds
    heard = False
    while time.monotonic() < end and len(lines) < MAX_LINES:
        data = port.read(port.in_waiting or 1)
        now = time.monotonic()
        if data:
            heard, last = True, now
            buffer += data
            *done, buffer = buffer.split(b"\n")
            lines += [d.decode("utf-8", "replace").strip() for d in done if d.strip()]
            if until and until(lines):
                break
        elif quiet is not None and heard and now - last >= quiet:
            break
    rest = buffer.decode("utf-8", "replace").strip()
    return lines + [rest] if rest else lines


def _answered(lines: list[str]) -> bool:
    """M115 is answered: the firmware line came, and the "ok" after it (the Cap: lines lie between them)."""
    return any("FIRMWARE_NAME" in s for s in lines) and lines[-1].startswith("ok")


def _is_console(lines: list[str]) -> bool:
    return any(_CONSOLE.search(s) for s in lines)


def _ask(port) -> list[str]:
    """Waits for the greeting of a board that restarted, then asks M115 (twice: a bootloader may eat the first).
    A login console gets nothing more once it shows itself."""
    greeting = _lines(port, BOOT_S, quiet=QUIET_S)
    if _is_console(greeting):
        return greeting
    answer: list[str] = []
    for _ in range(2):
        port.reset_input_buffer()
        port.write(b"\nM115\n")
        answer += _lines(port, ANSWER_S, until=_answered)
        if any("FIRMWARE_NAME" in s for s in answer) or _is_console(answer):
            break
    return greeting + answer


def _held_elsewhere(port: str, platform: str = sys.platform, proc: str = "/proc", readlink=os.readlink,
                    run=_run) -> str:
    """"free"/"held"/"unknown": does another program have the port open? (fail closed on "unknown"). pyserial's
    lock (flock) is only a request: a program that does not take it (Cura's USB printing, Printrun) would lose
    its answers to AMPI's M115, and the port its speed. Linux: "held" when a readable /proc/<pid>/fd link matches,
    "unknown" when /proc is unavailable or another process's fd directory could not be read. macOS: "held" when
    lsof lists the port or its /dev/cu./tty. twin, "unknown" when lsof is missing, fails or times out. Windows
    returns "free" and relies on the exclusive open."""
    if platform.startswith("linux"):
        if not Path(proc).is_dir():
            return "unknown"
        target = os.path.realpath(port)              # the stable name is a link to /dev/ttyUSB0
        unreadable = False
        for fd_dir in Path(proc).glob("[0-9]*/fd"):
            try:
                entries = list(os.scandir(fd_dir))
            except OSError:              # another process's fd directory could not be read: fail closed
                unreadable = True
                continue
            for entry in entries:
                with contextlib.suppress(OSError):
                    if readlink(entry.path) == target:
                        return "held"
        return "unknown" if unreadable else "free"
    if platform == "darwin":
        tool = shutil.which("lsof")
        if not tool:
            return "unknown"
        twins = {port, port.replace("/dev/cu.", "/dev/tty."), port.replace("/dev/tty.", "/dev/cu.")}
        try:
            out = run([tool, "-t", *sorted(twins)], timeout=5)
        except Exception:                # lsof failed or timed out: fail closed
            return "unknown"
        return "held" if any(w.isdigit() for w in out.split()) else "free"
    return "free"


def _open(port: str, baud: int):
    import serial

    extra = {} if os.name == "nt" else {"exclusive": True}     # Windows opens a port only once anyway
    return serial.Serial(port, baud, timeout=0.2, write_timeout=1.0, **extra)


def _busy_text(port: str) -> str:
    return tr("{port} is in use by another program (for example OctoPrint, Cura or a slicer). AMPI leaves it "
              "alone: close that program first.", port=port)


def _unverified_text(port: str) -> str:
    return tr("AMPI cannot tell whether another program has {port} open, so it leaves the port alone.", port=port)


def _gone_text(port: str) -> str:
    return tr("{port} is gone: the device was unplugged.", port=port)


def _device_group(port: str) -> str:
    """The group that may open the port: dialout on Debian, Ubuntu and Fedora, uucp on Arch."""
    try:
        import grp

        return grp.getgrgid(os.stat(port).st_gid).gr_name
    except (ImportError, OSError, KeyError):
        return "dialout"


def _open_error(error: Exception, port: str) -> str:
    text = str(error)
    number = getattr(error, "errno", None)
    if "exclusively lock" in text or number == 16 or (os.name == "nt" and ("PermissionError" in text or number == 13)):
        return _busy_text(port)
    if number == 13 or isinstance(error, PermissionError):
        return tr("AMPI may not open {port}. The user who runs AMPI needs to be in the group {group} (see the "
                  "system check).", port=port, group=_device_group(port))
    if number == 2 or "FileNotFoundError" in text:
        return _gone_text(port)
    return tr("{port} could not be opened: {error}", port=port, error=clean(text, 160))


def _read_error(error: Exception, port: str) -> str:
    """A failure after the port opened: mostly a device unplugged in the middle of the check."""
    text = str(error)
    if getattr(error, "errno", None) in (2, 5, 6, 19) or any(w in text for w in ("disconnected", "ClearCommError")):
        return _gone_text(port)
    return tr("The connection to {port} broke off during the check: {error}", port=port, error=clean(text, 160))


def _stuck_text(port: str) -> str:
    return tr("The board behind {port} does not answer when the port is opened. A board that stopped – for example "
              "after an emergency stop (M112) – answers again only after it restarts: unplug its USB cable, plug it in "
              "again and check once more.", port=port)


def _close_quietly(port) -> None:
    if port is not None:
        with contextlib.suppress(Exception):
            port.close()


def call_bounded(fn, timeout_s: float, name: str, late=None) -> tuple[bool, object]:
    """(True, what fn() returned) when it returns within timeout_s seconds, (False, None) when it does not; an
    exception of fn passes through. fn runs on a daemon thread of its own: Windows' serial driver waits without limit
    for a board whose firmware no longer serves USB – Marlin after an emergency stop (M112), until the board restarts
    – when its port is opened (the driver sets the line settings) or closed. Unbounded, that wait held whoever asked,
    the event loop included, and a stuck thread of asyncio's pool would keep AMPI from exiting.

    late(value) runs on that thread when fn returns after the caller stopped waiting (value None when it raised): it
    closes a port that opened too late and frees a port marked as held."""
    lock = threading.Lock()
    finished = threading.Event()
    outcome: dict = {}
    abandoned: list[bool] = []

    def work() -> None:
        try:
            outcome["value"] = fn()
        except BaseException as exc:         # handed to the caller, or dropped once it stopped waiting
            outcome["error"] = exc
        with lock:
            finished.set()
            given_up = bool(abandoned)
        if given_up and late is not None:
            with contextlib.suppress(Exception):
                late(outcome.get("value"))

    threading.Thread(target=work, name=name, daemon=True).start()
    finished.wait(timeout_s)
    with lock:
        if not finished.is_set():
            abandoned.append(True)
            return False, None
    if "error" in outcome:
        raise outcome["error"]
    return True, outcome["value"]


def check_port(device: str, ports: list[dict] | None = None, opener=_open) -> dict:
    """Asks the board behind a port found by serial_ports() what firmware it runs (M115). device is the port's key,
    its stable name or the port; only a port of that list: AMPI never opens a path it was merely given. Opening
    restarts many boards: the page asks first. A port another program has open stays alone, and a computer's login
    console behind a USB serial adapter gets nothing more once it shows itself.
    {"ok", "message", "family", "firmware", "version", "machine", "baud", "capabilities", "caps", "area"}."""
    ports = serial_ports() if ports is None else ports
    found = next((p for p in ports if device and device in (p.get("key"), p["device"], p["port"])), None)
    if found is None:
        return {"ok": False, "message": tr("This device is not connected (any more). Search once more.")}
    if found["kind"] == "klipper":
        return {"ok": False, "family": "klipper",
                "message": tr("This board runs Klipper firmware. AMPI talks to the computer that runs Klipper "
                              "(Moonraker): set that up from the network list or by its address.")}
    if not _checking.acquire(blocking=False):
        return {"ok": False, "message": tr("A check is running already. Wait a moment.")}
    try:
        held = _held_elsewhere(found["port"])
        if held == "held":
            return {"ok": False, "message": _busy_text(found["port"])}
        if held == "unknown":          # fail closed: a port AMPI cannot verify stays alone
            return {"ok": False, "message": _unverified_text(found["port"])}
        for i, baud in enumerate(BAUD_RATES):
            try:
                opened, port = call_bounded(lambda rate=baud: opener(found["port"], rate), OPEN_TIMEOUT_S,
                                            "usb-check-open", late=_close_quietly)
            except Exception as e:           # SerialException, OSError: busy, no permission, unplugged
                if i == 0:
                    return {"ok": False, "message": _open_error(e, found["port"])}
                break                        # a speed the driver refuses after the first opened: no answer either
            if not opened:                   # a stopped board: the open waits until it restarts
                return {"ok": False, "message": _stuck_text(found["port"])}
            try:
                lines = _ask(port)
            except Exception as e:           # unplugged in the middle, a driver error
                return {"ok": False, "message": _read_error(e, found["port"])}
            finally:
                with contextlib.suppress(Exception):
                    port.reset_output_buffer()   # nothing left to send: close() waits for no board that takes nothing
                with contextlib.suppress(Exception):
                    call_bounded(port.close, CLOSE_TIMEOUT_S, "usb-check-close")
            if _is_console(lines):
                return {"ok": False, "family": "console",
                        "message": tr("{port} leads to the text console of a computer (it asks for a login), not to a "
                                      "printer board. If that computer runs Klipper, set the printer up by its "
                                      "network address.", port=found["port"])}
            answer = parse_m115(lines)
            if answer:
                result = {"ok": True, "baud": baud, "family": answer["family"], "firmware": answer["name"],
                          "version": answer["version"], "machine": answer["machine"],
                          "capabilities": answer["capabilities"], "caps": answer.get("caps", {}),
                          "area": answer.get("area"), "message": answer_text(answer, found["port"])}
                from .printers import marlin_halt as mh
                start = next((i for i, s in enumerate(lines) if s.lower().startswith("error")), None)
                if start is not None:
                    reason = mh.classify(lines[start:])
                    if reason.kind in (*mh.SPECIFIC_KINDS, "killed", "stopped"):
                        result["halted"] = True
                        result["halt_reason"] = reason.kind
                        result["message"] += " " + mh.reason_sentence(reason) + " " + tr("Fix this before the first print.")
                return result
    finally:
        _checking.release()
    return {"ok": False, "message": tr("No printer answered on {port}. It may be another kind of device, or its "
                                       "firmware does not answer M115.", port=found["port"])}


def answer_text(answer: dict, port: str) -> str:
    what = " ".join(s for s in (answer["name"], answer["version"]) if s)
    if answer["machine"]:
        what = f"{what} ({answer['machine']})"
    if answer["family"] == "reprap":
        return tr("{what} answers on {port}. AMPI drives Duet boards over the network: set it up by its network "
                  "address.", what=what, port=port)
    if answer["family"] == "marlin":
        return tr("{what} answers on {port}. AMPI can add it as a Marlin printer over USB.", what=what, port=port)
    return tr("{what} answers on {port}. AMPI cannot control printers over USB yet.", what=what, port=port)
