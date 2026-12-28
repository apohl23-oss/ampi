"""What the setup assistant checks on the computer AMPI runs on: system, network, disk space, helper programs, memory
and graphics card, and which AI fits them. Read-only: nothing here installs or changes anything (setup_jobs.py does).

Every check answers one item for the page: an id, a status (ok, missing, info, optional), a title and a detail in the
user's language, and what can be done about it: installed by AMPI ("install"), a command to copy ("command") or
nothing. Nothing here names the user, the network or a printer's serial number.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import logging
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import aiohttp

from . import __version__
from .i18n import tr
from .proc import no_window

log = logging.getLogger(__name__)

GB = 1024 ** 3
INTERNET_PROBE = ("github.com", 443)     # the host AMPI asks for updates anyway
LOW_DISK_GB = 2.0
MODEL_DISK_GB = {"small": 5.0, "slow": 5.0, "large": 12.0}   # free space a local model needs, with some room
MODEL_DOWNLOAD_GB = {"small": 3.3, "slow": 3.3, "large": 8.1}   # what Ollama downloads for it
# Local models offered for download through Ollama, per tier. Both read images (camera checks, label photos), speak
# German and call tools (the chat's printer search and setup cards; Gemma 3 cannot in Ollama). Measured in README,
# "A model for images". Qwen3-VL: https://ollama.com/library/qwen3-vl
LOCAL_MODELS = {"small": "qwen3-vl:4b-instruct", "slow": "qwen3-vl:4b-instruct", "large": "qwen3-vl:8b-instruct"}
# Bambu models whose camera needs ffmpeg (RTSPS); P1 and A1 send JPEG frames (printers/bambu.py JPEG_CAMERA_MODELS)
FFMPEG_FREE_MODELS = ("p1", "a1")
# Local AI servers AMPI can use without an API key, where they listen by default
LOCAL_SERVERS = (("ollama", "Ollama", "http://127.0.0.1:11434"),
                 ("lmstudio", "LM Studio", "http://127.0.0.1:1234"),
                 ("llamacpp", "llama.cpp", "http://127.0.0.1:8080"))


@dataclass
class Hardware:
    ram_gb: float = 0.0
    cores: int = 0
    gpu: str = ""            # name of the graphics card that would run a model, "" = none known
    vram_gb: float = 0.0     # its own memory; on Apple silicon the shared memory a model may use
    unified: bool = False    # Apple silicon: graphics and processor share the memory


def in_container() -> bool:
    return Path("/.dockerenv").exists() or os.environ.get("AMPI_CONTAINER") == "1"


def system_name() -> str:
    """The system as a person knows it: "Windows 11, 64 bit", "macOS 15.2", "Linux (Fedora Linux 41)"."""
    bits = tr("64 bit") if sys.maxsize > 2 ** 32 else tr("32 bit")
    system = platform.system()
    if system == "Windows":
        release = platform.release()
        with contextlib.suppress(ValueError, IndexError):     # Windows 11 still reports release "10"
            if int(platform.version().split(".")[2]) >= 22000:
                release = "11"
        return f"Windows {release}, {bits}"
    if system == "Darwin":
        return f"macOS {platform.mac_ver()[0] or ''}".strip()
    pretty = os_release().get("PRETTY_NAME", "")
    return f"Linux ({pretty})" if pretty else "Linux"


def os_release() -> dict[str, str]:
    """/etc/os-release as a dict (ID, ID_LIKE, PRETTY_NAME …); empty outside Linux."""
    out: dict[str, str] = {}
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                out[key.strip()] = value.strip().strip('"')
        break
    return out


def _run(cmd: list[str], timeout: float = 5.0) -> str:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **no_window())
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def ram_bytes() -> int:
    system = platform.system()
    if system == "Windows":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)
        with contextlib.suppress(Exception):
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):   # type: ignore[attr-defined]
                return int(status.ullTotalPhys)
        return 0
    if system == "Darwin":
        with contextlib.suppress(ValueError):
            return int(_run(["sysctl", "-n", "hw.memsize"]).strip() or 0)
        return 0
    with contextlib.suppress(OSError, ValueError, IndexError):
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    return 0


def parse_nvidia(text: str) -> tuple[str, float]:
    """The largest card from `nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits` (MiB)."""
    best = ("", 0.0)
    for line in text.splitlines():
        name, sep, mib = line.rpartition(",")
        if not sep:
            continue
        with contextlib.suppress(ValueError):
            gb = float(mib.strip()) / 1024
            if gb > best[1]:
                best = (name.strip(), round(gb, 1))
    return best


def _nvidia_smi() -> str | None:
    found = shutil.which("nvidia-smi")
    if found:
        return found
    if os.name == "nt":
        place = Path(os.environ.get("ProgramFiles") or "C:/Program Files") / "NVIDIA Corporation" / "NVSMI" / \
            "nvidia-smi.exe"
        if place.is_file():
            return str(place)
    return None


def _amd_linux() -> tuple[str, float]:
    best = ("", 0.0)
    for card in sorted(Path("/sys/class/drm").glob("card*/device/mem_info_vram_total")):
        with contextlib.suppress(OSError, ValueError):
            gb = int(card.read_text().strip()) / GB
            if gb > best[1]:
                best = ("AMD Radeon", round(gb, 1))
    return best


def hardware() -> Hardware:
    hw = Hardware(ram_gb=round(ram_bytes() / GB, 1), cores=os.cpu_count() or 0)
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        # Apple silicon: a model may use about two thirds of the shared memory
        hw.gpu, hw.unified, hw.vram_gb = "Apple silicon", True, round(hw.ram_gb * 2 / 3, 1)
        return hw
    smi = _nvidia_smi()
    if smi:
        hw.gpu, hw.vram_gb = parse_nvidia(_run([smi, "--query-gpu=name,memory.total", "--format=csv,noheader,"
                                                                                       "nounits"]))
    if not hw.gpu and platform.system() == "Linux":
        hw.gpu, hw.vram_gb = _amd_linux()
    return hw


def ai_tier(hw: Hardware) -> str:
    """How far a local model goes on this computer: "large" (a bigger model runs well), "small" (a small model runs
    well), "slow" (only on the processor: it works, but an answer takes long and a camera image much longer) or
    "none" (too little memory)."""
    if hw.vram_gb >= 16 or (hw.unified and hw.ram_gb >= 32):
        return "large"
    if hw.vram_gb >= 4 or (hw.unified and hw.ram_gb >= 16):      # qwen3-vl:4b-instruct takes about 3.3 GB
        return "small"
    if hw.ram_gb >= 16:
        return "slow"
    return "none"


def ffmpeg_needed(models: list[str]) -> bool:
    """Whether one of these Bambu model series has a camera that only ffmpeg can show."""
    return any(m and not m.startswith(FFMPEG_FREE_MODELS) for m in models)


def ollama_binary() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    places: list[Path] = []
    if os.name == "nt":
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        places += [local / "Programs" / "Ollama" / "ollama.exe"]
    elif platform.system() == "Darwin":
        places += [Path("/Applications/Ollama.app/Contents/Resources/ollama"), Path("/opt/homebrew/bin/ollama"),
                   Path("/usr/local/bin/ollama")]
    else:
        places += [Path("/usr/local/bin/ollama"), Path("/usr/bin/ollama")]
    return next((str(p) for p in places if p.is_file()), None)


def homebrew() -> str | None:
    found = shutil.which("brew")
    if found:
        return found
    return next((p for p in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew") if Path(p).is_file()), None)


def winget() -> str | None:
    found = shutil.which("winget")
    if found:
        return found
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    place = local / "Microsoft" / "WindowsApps" / "winget.exe"
    return str(place) if place.is_file() else None


def linux_command(package: str) -> str:
    """The command that installs a package on this Linux, for the user to copy (it needs the admin password)."""
    info = os_release()
    family = f"{info.get('ID', '')} {info.get('ID_LIKE', '')}".lower()
    if any(name in family for name in ("debian", "ubuntu", "raspbian")):
        return f"sudo apt install {package}"
    if any(name in family for name in ("fedora", "rhel", "centos")):
        return f"sudo dnf install {package}"
    if any(name in family for name in ("arch", "manjaro", "endeavouros")):
        return f"sudo pacman -S {package}"
    if "suse" in family:
        return f"sudo zypper install {package}"
    return tr("Install the package “{package}” with the package manager of your system.", package=package)


OLLAMA_LINUX = "curl -fsSL https://ollama.com/install.sh | sh"


def install_plan(what: str) -> dict:
    """How a helper program gets onto this computer: {"auto": AMPI can install it itself, "command": what to copy
    when it cannot, "via": winget | brew | ""}. what: "ffmpeg" or "ollama"."""
    if in_container():
        return {"auto": False, "command": "", "via": ""}
    system = platform.system()
    if system == "Windows":
        if winget():
            return {"auto": True, "command": "", "via": "winget"}
        package = {"ffmpeg": "Gyan.FFmpeg", "ollama": "Ollama.Ollama"}[what]
        return {"auto": False, "command": f"winget install --id {package} -e", "via": ""}
    if system == "Darwin":
        if homebrew():
            return {"auto": True, "command": "", "via": "brew"}
        return {"auto": False, "command": f"brew install {what}", "via": ""}
    return {"auto": False, "command": OLLAMA_LINUX if what == "ollama" else linux_command("ffmpeg"), "via": ""}


async def internet() -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(*INTERNET_PROBE), 4.0)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    return True


async def local_servers(extra: list[str] | None = None) -> list[dict]:
    """The local AI servers that answer, with their models: [{"id", "name", "base_url", "models"}]. extra: more base
    URLs to try (those of the AI providers already set up), given as http://host:port."""
    candidates = list(LOCAL_SERVERS)
    for url in extra or []:
        root = url.rstrip("/").removesuffix("/v1")
        if root and all(root != c[2] for c in candidates) and root.startswith(("http://127.", "http://localhost")):
            candidates.append(("other", root.split("//", 1)[-1], root))
    timeout = aiohttp.ClientTimeout(total=2.5)

    async def ask(entry: tuple[str, str, str], session: aiohttp.ClientSession) -> dict | None:
        ident, name, root = entry
        try:
            async with session.get(f"{root}/v1/models") as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
            return None
        models = [str(m.get("id")) for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")] \
            if isinstance(data, dict) else []
        return {"id": ident, "name": name, "base_url": f"{root}/v1", "models": models}

    async with aiohttp.ClientSession(timeout=timeout) as session:
        found = await asyncio.gather(*(ask(c, session) for c in candidates))
    return [f for f in found if f]


def _usb_items(found: dict, groups: list[str], drivers: list[str]) -> list[dict]:
    from . import usb

    items = []
    if found["serial"] or found["cameras"]:
        names = [p["chip"] or p["name"] or p["port"] for p in found["serial"]] + [c["name"] for c in found["cameras"]]
        items.append(_item("usb", "info", tr("USB devices"), ", ".join(dict.fromkeys(names))))
    if groups:
        items.append(_item("usb-access", "optional", tr("Access to USB devices"),
                           tr("AMPI may not open the printer board or camera. Add your user to the group {groups}, "
                              "then log out and back in (or restart the computer).", groups=", ".join(groups)),
                           command=usb.group_command(groups)))
    for chip in drivers:
        items.append(_item("usb-driver", "optional", tr("Driver for {chip}", chip=chip),
                           tr("A {chip} USB serial adapter is plugged in, but Windows has no working driver for it, "
                              "so it gets no COM port. Install the driver from the chip maker, then plug it in "
                              "again.", chip=chip)))
    return items


def usb_check(found: dict | None = None) -> list[dict]:
    """The lines of the check about USB devices: what is plugged in, and what keeps AMPI from opening it (a group
    on Linux, a driver on Windows). Nothing when no USB printer board or camera is connected. What is missing is
    optional: AMPI does not drive printers over USB yet, and a USB camera is no source of its own yet either.
    With `found` given (the demo), those are the devices to name and no real device query runs."""
    if found is not None:
        return _usb_items(found, [], [])
    from . import usb

    try:
        scanned = usb.scan()
        groups = usb.missing_groups(scanned)
        drivers = usb.missing_drivers()
    except Exception as e:                # a broken device query must not break the whole check
        log.warning("USB check failed: %s", e)
        return []
    return _usb_items(scanned, groups, drivers)


def _item(ident: str, status: str, title: str, detail: str, **extra) -> dict:
    return {"id": ident, "status": status, "title": title, "detail": detail, **extra}


async def check(data_folder: Path, models: list[str], provider_urls: list[str] | None = None,
                ai_accounts: int = 0, update: dict | None = None, usb_found: dict | None = None) -> dict:
    """The whole system check for the setup page. models: the Bambu model series set up or found in the network.
    usb_found: the USB devices to name instead of querying the real ones (the demo)."""
    attached_task = (asyncio.to_thread(_usb_items, usb_found, [], []) if usb_found is not None
                   else asyncio.to_thread(usb_check))
    hw, online, servers, attached = await asyncio.gather(asyncio.to_thread(hardware), internet(),
                                                         local_servers(provider_urls), attached_task)
    container = in_container()
    items = [_item("system", "ok", tr("Operating system"), system_name() + (tr(", in Docker") if container else ""))]
    newer = bool(update and update.get("available"))
    items.append(_item("ampi", "info" if newer else "ok", "AMPI",
                       tr("Version {version}, an update is available", version=__version__) if newer
                       else tr("Version {version}", version=__version__)))
    items.append(_item("network", "ok" if online else "missing", tr("Network"),
                       tr("Internet reachable") if online else
                       tr("No internet: printers in your home network still work, updates and cloud AI do not.")))
    free = 0.0
    with contextlib.suppress(OSError):
        free = shutil.disk_usage(data_folder).free / GB
    items.append(_item("disk", "ok" if free >= LOW_DISK_GB else "missing", tr("Disk space"),
                       tr("{gb} GB free", gb=f"{free:.0f}") if free >= LOW_DISK_GB else
                       tr("Only {gb} GB free: AMPI needs a little room for camera images and print history.",
                          gb=f"{free:.1f}")))
    from .printers.bambu import find_ffmpeg

    needed = ffmpeg_needed(models)
    if find_ffmpeg():
        items.append(_item("ffmpeg", "ok", "ffmpeg", tr("Installed: shows the camera of the Bambu X1, H2 and P2, USB cameras and network cameras (RTSP).")))
    else:
        plan = install_plan("ffmpeg")
        detail = (tr("Needed for the camera of your Bambu X1, H2 or P2.") if needed else
                  tr("Needed for the camera of the Bambu X1, H2 and P2, for USB cameras and network cameras (RTSP). You can "
                     "install it later."))
        items.append(_item("ffmpeg", "missing" if needed else "optional", "ffmpeg", detail, install="ffmpeg",
                           auto=plan["auto"], command=plan["command"]))
    tier = ai_tier(hw)
    parts = [tr("{gb} GB memory", gb=f"{hw.ram_gb:.0f}")]
    if hw.gpu:
        parts.append(tr("{name} with {gb} GB", name=hw.gpu, gb=f"{hw.vram_gb:.0f}") if not hw.unified
                     else tr("Apple silicon, shared memory"))
    else:
        parts.append(tr("no graphics card for AI"))
    items.append(_item("hardware", "info", tr("Memory and graphics card"), ", ".join(parts)))
    items += attached
    with_models = [s for s in servers if s["models"]]
    recommended = ("local" if with_models or tier == "large" else "chatgpt")
    if ai_accounts:
        recommended = "chatgpt"
    plan = install_plan("ollama")
    return {
        "items": items,
        "hardware": asdict(hw),
        "ai": {"tier": tier, "recommended": recommended, "servers": servers, "model": LOCAL_MODELS.get(tier, ""),
               "model_gb": MODEL_DOWNLOAD_GB.get(tier, 0.0), "disk_gb": MODEL_DISK_GB.get(tier, 0.0),
               "disk_free_gb": round(free, 1),
               "ollama": bool(ollama_binary()), "ollama_auto": plan["auto"], "ollama_command": plan["command"],
               "chatgpt_accounts": ai_accounts},
        "container": container,
        "system": platform.system().lower(),
    }

