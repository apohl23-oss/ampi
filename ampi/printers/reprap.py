"""Driver for printers with RepRapFirmware (Duet 2, Duet 3 and RRF on other boards).

AMPI connects the way Duet Web Control does:

- standalone (the board itself is on the network): rr_connect, rr_model, rr_gcode, rr_filelist, rr_download;
- SBC mode (Duet 3 with a Raspberry Pi running the Duet Software Framework): machine/connect, machine/model,
  machine/code, machine/directory, machine/file.

rr_connect is tried first; a 404 there means SBC mode. The G-codes are the ones Duet Web Control sends, the
object model follows the RepRapFirmware documentation (3.5 to 3.7). Not yet confirmed on hardware by this
project: reports from owners (``ampi diagnose``) turn into test fixtures.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time
import zlib
from urllib.parse import quote

import aiohttp
from yarl import URL

from ..gcode_check import MAX_BYTES
from ..i18n import tr, tr_marked
from ..model import ACTIVE, SPEED_MODES, Alert, Fan, Filament, Heater, PrinterState, speed_level_for
from .base import GCODE_ONLY, PrinterDriver, PrinterError, check_speed, check_target, fetch_snapshot, url_frames

log = logging.getLogger(__name__)

GCODES = "0:/gcodes"
UPLOAD_TIMEOUT_S = 900        # a large file over a slow WiFi module
KEYS = ("state", "job", "heat", "tools", "fans", "move", "sensors", "boards")
FULL = "d99vo"         # depth 99, verbose, with obsolete fields (bedHeaters next to bedHeaterMapping)
LIVE = "d99fo"         # only the frequently changing values, plus the seqs counters
OFF = "-273.15"        # switches a bed or chamber heater off
JOG_FEED = 6000        # mm/min, as Duet Web Control
EXTRUDE_FEED = 300     # mm/min (5 mm/s)
DONE = 0.995           # a job that ended after reading this share of its file finished normally
STATUS = {"idle": "standby", "off": "standby", "processing": "printing", "paused": "paused", "held": "paused",
          "halted": "error"}
# Count as printing while a job file is open, otherwise as busy
JOB_STATES = ("pausing", "resuming", "cancelling", "busy", "changingTool")
RUNNING = ("processing", "pausing", "paused", "resuming", "cancelling", "held", "changingTool")


class _Unauthorized(Exception):
    pass


class _NotFound(Exception):
    pass


def _num(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _short(path: str) -> str:
    return path.split("/gcodes/", 1)[1] if "/gcodes/" in path else path


def _timestamp(text) -> float | None:
    try:
        return dt.datetime.fromisoformat(str(text)).timestamp()
    except (TypeError, ValueError):
        return None


def _quoted(path: str) -> str:
    """A file name as a quoted RepRapFirmware string ('' and "" stand for ' and ")."""
    return path.replace("'", "''").replace('"', '""')


def merge_model(target, update):
    """Merges a (live) object-model update; arrays element by element, as live queries return all elements."""
    if isinstance(target, dict) and isinstance(update, dict):
        for key, value in update.items():
            target[key] = merge_model(target[key], value) if key in target else value
        return target
    if isinstance(target, list) and isinstance(update, list):
        return [merge_model(target[i], value) if i < len(target) else value for i, value in enumerate(update)]
    return update


def _first_heater(*lists) -> int | None:
    """First configured heater of bedHeaters / bedHeaterMapping (-1 marks an empty slot)."""
    for values in lists:
        for value in values or []:
            if isinstance(value, list):
                value = next((v for v in value if _num(v, -1) >= 0), -1)
            number = _num(value)
            if number is not None and number >= 0:
                return int(number)
    return None


def map_model(state: PrinterState, model: dict, memo: dict | None = None) -> None:
    """Maps the RepRapFirmware object model onto the common model (labels in the current language).

    memo keeps what the end of a job needs: RepRapFirmware simply returns to "idle", so whether a job finished or
    was cancelled follows from how much of the file was read (or job.lastFileCancelled in SBC mode).
    """
    memo = {} if memo is None else memo
    st = model.get("state") or {}
    job = model.get("job") or {}
    file = job.get("file") or {}
    raw = str(st.get("status") or "")
    name = str(file.get("fileName") or "")
    status = STATUS.get(raw) or ("printing" if name and raw in JOB_STATES else "busy")
    size, position = _num(file.get("size")), _num(job.get("filePosition"))
    progress = min(max(position / size, 0.0), 1.0) if size and position is not None else None

    if status in ACTIVE:
        memo.update(job=name, progress=progress or memo.get("progress") or 0.0,
                    elapsed=_num(job.get("duration")), finished=None)
    elif status == "standby" and memo.get("job"):
        stopped = job.get("lastFileCancelled") or job.get("lastFileAborted")
        memo["finished"] = "cancelled" if stopped or memo.get("progress", 0.0) < DONE else "complete"
        memo["finished_file"] = memo.pop("job")
    if status == "standby" and memo.get("finished"):
        status, name = memo["finished"], memo.get("finished_file", "")

    state.online = True
    state.status = status
    state.filename = _short(name)
    state.layer = state.total_layers = None
    if status in ACTIVE:
        state.progress = progress if progress is not None else 0.0
        left = job.get("timesLeft") or {}
        state.remaining_s = next((v for v in (_num(left.get(k)) for k in ("slicer", "file", "filament"))
                                  if v and v > 0), None)
        state.elapsed_s = _num(job.get("duration"))
        layer, total = _num(job.get("layer")), _num(file.get("numLayers"))
        state.layer = int(layer) if layer is not None else None
        state.total_layers = int(total) if total else None
    elif status == "complete":
        state.progress, state.remaining_s, state.elapsed_s = 1.0, 0.0, memo.get("elapsed")
    else:
        state.progress = state.remaining_s = state.elapsed_s = None

    heat = model.get("heat") or {}
    entries = heat.get("heaters") or []

    def entry(index) -> dict | None:
        i = int(_num(index, -1))
        return entries[i] if 0 <= i < len(entries) and isinstance(entries[i], dict) else None

    def target(h: dict) -> float | None:
        mode = h.get("state")
        if mode == "active":
            return _num(h.get("active"))
        if mode == "standby":
            return _num(h.get("standby"))
        return 0.0 if mode == "off" else None          # fault, tuning, offline: no target

    tools = [t for t in model.get("tools") or [] if isinstance(t, dict) and t.get("heaters")]
    several = len(tools) > 1
    heaters, labels, names = [], {}, {}
    for tool in tools:
        number = int(_num(tool.get("number"), -1))
        h = entry(tool["heaters"][0])
        if number < 0 or h is None:
            continue
        label = tr("Head {n}", n=number + 1) if several else tr("Nozzle")
        labels[number], names[int(_num(tool["heaters"][0]))] = label, label
        heaters.append(Heater(f"T{number}", label, "nozzle", _num(h.get("current")), target(h)))
    for kind, legacy, mapping, label in (("bed", "bedHeaters", "bedHeaterMapping", tr("Bed")),
                                         ("chamber", "chamberHeaters", "chamberHeaterMapping", tr("Chamber"))):
        index = _first_heater(heat.get(mapping), heat.get(legacy))
        h = entry(index) if index is not None else None
        if h is not None:
            names[index] = label
            heaters.append(Heater(kind, label, kind, _num(h.get("current")), target(h)))
    state.heaters = heaters

    fans = []
    for i, fan in enumerate(model.get("fans") or []):
        if not isinstance(fan, dict):
            continue                                   # unconfigured fan numbers are null
        value = _num(fan.get("actualValue"))
        if value is None or value < 0:
            value = _num(fan.get("requestedValue"))
        # Thermostatic fans follow a temperature: "sensors" since RRF 3.5, "heaters" before (3.4.6 seen)
        control = fan.get("thermostatic") or {}
        thermostatic = control.get("sensors") or control.get("heaters") or []
        fans.append(Fan(f"F{i}", str(fan.get("name") or "") or tr("Fan {n}", n=i),
                        round(value, 2) if value is not None else None, settable=not thermostatic))
    state.fans = fans

    move = model.get("move") or {}
    extruders = move.get("extruders") or []
    monitors = (model.get("sensors") or {}).get("filamentMonitors") or []
    filaments = []
    for tool in tools:
        number, drives = int(_num(tool.get("number"), -1)), tool.get("extruders") or []
        if number not in labels or not drives:
            continue
        e = int(_num(drives[0], -1))
        extruder = extruders[e] if 0 <= e < len(extruders) and isinstance(extruders[e], dict) else {}
        monitor = monitors[e] if 0 <= e < len(monitors) and isinstance(monitors[e], dict) else {}
        present = monitor.get("filamentPresent")
        if not isinstance(present, bool):
            present = False if monitor.get("status") == "noFilament" else None
        material = str(extruder.get("filament") or "")
        if material or present is not None:
            filaments.append(Filament(slot=str(number), label=labels[number], material=material, present=present))
    state.filaments = filaments
    state.active_tool = labels.get(int(_num(st.get("currentTool"), -1)), "")

    alerts = [Alert(key=f"heater-{i}-fault", level="critical",
                    text=tr("{heater} reports a heater fault", heater=names.get(i) or f"H{i}"))
              for i, h in enumerate(entries) if isinstance(h, dict) and h.get("state") == "fault"]
    box = st.get("messageBox")
    if isinstance(box, dict) and box.get("message"):
        alerts.append(Alert(key=f"message-{box.get('seq', 0)}", level="warn",
                            text=tr("The printer asks: {message}", message=str(box["message"]))))
    state.alerts = alerts
    state.error = tr("Emergency stop – reset the printer (M999) before printing again.") if raw == "halted" else ""
    state.message = str(st.get("displayMessage") or "")
    state.detection = {}

    axes = {str(a.get("letter") or "").lower(): a for a in move.get("axes") or [] if isinstance(a, dict)}
    position = []
    for letter in "xyz":
        axis = axes.get(letter) or {}
        position.append(_num(axis.get("userPosition", axis.get("machinePosition"))))
    state.motion = True
    state.position = [round(v, 2) for v in position] if all(v is not None for v in position) else None
    state.homed = "".join(letter for letter in "xyz" if (axes.get(letter) or {}).get("homed"))
    volume = []
    for letter in "xyz":
        axis = axes.get(letter) or {}
        low, high = _num(axis.get("min")), _num(axis.get("max"))
        volume.append(round(high - low) if low is not None and high is not None and high > low else None)
    state.build_volume = volume if all(volume) else None
    state.speed_factor = _num(move.get("speedFactor"))
    state.speed_level = speed_level_for(state.speed_factor)
    state.light = None
    state.model = ""
    state.nozzle_diameter = None
    state.can_list_files = True
    state.can_upload = True                   # send and print as sliced: RRF tools are fixed in config.g
    state.can_emergency_stop = True           # M112, reset with M999


class RepRapPrinter(PrinterDriver):
    kind = "reprap"

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        port = int(cfg.get("port") or 80)
        host = cfg.get("host", "")
        self.base = f"http://{host}" if port == 80 else f"http://{host}:{port}"
        self.mode = ""                     # "standalone" or "sbc" once connected
        self.object_model: dict = {}
        self._memo: dict = {}
        self._seqs: dict = {}
        self._key: str | None = None
        self._session: aiohttp.ClientSession | None = None
        self.state.camera = bool(cfg.get("camera_url"))

    # --- HTTP -----------------------------------------------------------
    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        return self._session

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()

    def _url(self, path: str, params: dict | None = None) -> URL:
        # Percent-encode like encodeURIComponent: aiohttp would turn spaces into "+", which RRF does not decode.
        query = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in (params or {}).items())
        return URL(self.base + path + (f"?{query}" if query else ""), encoded=True)

    def _headers(self) -> dict:
        return {"X-Session-Key": self._key} if self._key else {}

    async def _get(self, path: str, params: dict | None = None, raw: bool = False, timeout: float | None = None):
        session = await self._ensure_session()
        kwargs = {"timeout": aiohttp.ClientTimeout(total=timeout)} if timeout else {}
        async with session.get(self._url(path, params), headers=self._headers(), **kwargs) as resp:
            if resp.status in (401, 403):
                raise _Unauthorized()
            if resp.status == 404:
                raise _NotFound()
            if resp.status >= 400:
                raise PrinterError(tr("The printer answered with HTTP {status}.", status=resp.status))
            if raw:
                if (resp.content_length or 0) > MAX_BYTES:
                    raise PrinterError(tr("The file is too large for the check."))
                return await resp.read()
            text = await resp.text()
        return json.loads(text) if text.strip() else None

    # --- Connection ---------------------------------------------------
    async def connect(self) -> None:
        """Logs in like Duet Web Control: standalone first, SBC mode when rr_connect does not exist."""
        password = self.cfg.get("password") or "reprap"     # "reprap" is RepRapFirmware's "no password"
        self.mode, self._key = "", None
        try:
            data = await self._get("/rr_connect", {"password": password,
                                                   "time": dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                                                   "sessionKey": "yes"})
        except (_NotFound, ValueError):
            data = None
        except _Unauthorized:
            raise PrinterError(tr("The printer rejected the password.")) from None
        if isinstance(data, dict):
            err = data.get("err")
            if err == 1:
                raise PrinterError(tr("The printer rejected the password."))
            if err == 2:
                raise PrinterError(tr("No free session on the printer. Close other Duet Web Control tabs or wait "
                                      "a moment."))
            self.mode, self._key = "standalone", data.get("sessionKey")
            return
        try:
            data = await self._get("/machine/connect", {"password": password})
        except _Unauthorized:
            raise PrinterError(tr("The printer rejected the password.")) from None
        except (_NotFound, ValueError):
            raise PrinterError(tr("No RepRapFirmware found at this address.")) from None
        self.mode = "sbc"
        self._key = data.get("sessionKey") if isinstance(data, dict) else None

    async def _rr_model(self, key: str, flags: str):
        data = await self._get("/rr_model", {"key": key, "flags": flags} if key else {"flags": flags})
        return data.get("result") if isinstance(data, dict) else None

    async def load(self) -> None:
        """Reads the whole object model once (after connecting)."""
        if self.mode == "sbc":
            self.object_model = await self._get("/machine/model") or {}
            return
        model = {}
        for key in KEYS:
            result = await self._rr_model(key, FULL)
            if result is not None:
                model[key] = result
        self.object_model = model
        self._seqs = await self._rr_model("seqs", "d99") or {}

    async def poll(self) -> None:
        """Updates the object model: live values every time, other keys when their seqs counter changed."""
        if self.mode == "sbc":
            self.object_model = await self._get("/machine/model") or self.object_model
            return
        before = str((self.object_model.get("state") or {}).get("status") or "")
        live = await self._rr_model("", LIVE) or {}
        seqs = live.pop("seqs", None) or {}
        merge_model(self.object_model, live)
        changed = [k for k in KEYS if seqs and seqs.get(k) != self._seqs.get(k)]
        after = str((self.object_model.get("state") or {}).get("status") or "")
        if before in RUNNING and after not in RUNNING and "job" not in changed:
            changed.append("job")                    # the job ended: read lastFileName and friends
        for key in changed:
            result = await self._rr_model(key, FULL)
            if result is not None:
                self.object_model[key] = result
        self._seqs = seqs or self._seqs

    async def run(self) -> None:
        if not self.cfg.get("host"):
            self.set_offline(tr("{fields} missing – enter under Settings → Printers", fields=tr("IP address")))
            await asyncio.sleep(3600)
            return
        try:
            try:
                await self.connect()
                await self.load()
            except PrinterError as exc:              # reachable, but refused: show why and retry later
                self.set_offline(str(exc))
                await asyncio.sleep(30)
                return
            self.refresh()
            while True:
                await asyncio.sleep(2 if self.state.status in ACTIVE or self.state.status == "busy" else 4)
                try:
                    await self.poll()
                except _Unauthorized:                # session expired, e.g. after a firmware reset
                    await self.connect()
                    await self.load()
                self.refresh()
        finally:
            await self.close()

    def refresh(self) -> None:
        if not self.object_model:
            return
        map_model(self.state, self.object_model, self._memo)
        self.publish()

    # --- Commands -----------------------------------------------------
    async def gcode(self, code: str) -> str:
        if self.mode == "sbc":
            session = await self._ensure_session()
            async with session.post(self._url("/machine/code"), data=code.encode("utf-8"),
                                    headers=self._headers()) as resp:
                reply = (await resp.text()).strip()
                if resp.status >= 400:
                    raise PrinterError(tr("The printer answered with HTTP {status}.", status=resp.status))
            if reply.startswith("Error"):
                raise PrinterError(reply)
            return reply
        if self.mode != "standalone":
            raise PrinterError(tr("The printer is not connected."))
        data = await self._get("/rr_gcode", {"gcode": code})
        if isinstance(data, dict) and data.get("buff") == 0:
            raise PrinterError(tr("The printer's command buffer is full. Try again in a moment."))
        return ""

    async def pause(self) -> None:
        await self.gcode("M25")

    async def resume(self) -> None:
        await self.gcode("M24")

    async def cancel(self) -> None:
        # RepRapFirmware cancels only a paused job (M0, as Duet Web Control does): pause first if needed.
        if self.state.status != "paused":
            await self.gcode("M25")
            for _ in range(90):
                await asyncio.sleep(1)
                if self.state.status == "paused":
                    break
            else:
                raise PrinterError(tr("The printer did not pause. Cancel the print on the printer."))
        await self.gcode("M0")

    async def emergency_stop(self) -> None:
        await self.gcode("M112")

    async def firmware_restart(self) -> None:
        await self.gcode("M999")

    async def set_temperature(self, heater_id: str, target: float) -> None:
        heater, target = check_target(self.state, heater_id, target)
        value = f"{target:.0f}"
        if heater.kind == "nozzle":
            tool = heater.id[1:]
            code = f"M568 P{tool} S{value}\nM568 P{tool} A2" if target > 0 else f"M568 P{tool} A0"
        elif heater.kind == "bed":
            code = f"M140 P0 S{value if target > 0 else OFF}"
        else:
            code = f"M141 P0 S{value if target > 0 else OFF}"
        await self.gcode(code)

    async def set_fan(self, fan_id: str, speed: float) -> None:
        fan, speed = check_speed(self.state, fan_id, speed)
        await self.gcode(f"M106 P{fan.id[1:]} S{speed:.2f}")

    async def heaters_off(self) -> None:
        codes = [f"M568 P{h.id[1:]} A0" for h in self.state.heaters_of("nozzle")]
        if self.state.heaters_of("bed"):
            codes.append(f"M140 P0 S{OFF}")
        if self.state.heaters_of("chamber"):
            codes.append(f"M141 P0 S{OFF}")
        if codes:
            await self.gcode("\n".join(codes))

    async def jog(self, axis: str, distance: float) -> None:
        await self.gcode(f"M120\nG91\nG1 {axis.upper()}{distance:g} F{JOG_FEED}\nM121")

    async def home(self) -> None:
        await self.gcode("G28")

    async def extrude(self, heater_id: str, length: float) -> None:
        heater = self.state.find_heater(heater_id)
        if heater is None or heater.label != self.state.active_tool:
            # A tool change runs the printer's own macros (on a tool changer it moves the carriage)
            raise PrinterError(tr("Select {head} on the printer first – AMPI does not change tools.",
                                  head=heater.label if heater else heater_id))
        await self.gcode(f"M120\nM83\nG1 E{length:.1f} F{EXTRUDE_FEED}\nM121")

    async def set_speed(self, level: int) -> None:
        await self.gcode(f"M220 S{SPEED_MODES[level][1]}")

    async def _directory(self, path: str) -> list[dict]:
        if self.mode == "sbc":
            data = await self._get("/machine/directory/" + quote(path, safe=""))
            return [item for item in data or [] if isinstance(item, dict)]
        items, first = [], 0
        while True:
            data = await self._get("/rr_filelist", {"dir": path, "first": first}) or {}
            if data.get("err"):
                break                                # 1 = no SD card, 2 = no such folder
            items += [item for item in data.get("files") or [] if isinstance(item, dict)]
            first = int(_num(data.get("next"), 0) or 0)
            if not first:
                break
        return items

    async def _walk(self, folder: str, out: list[dict], depth: int = 0) -> None:
        for item in await self._directory(f"{GCODES}/{folder}" if folder else GCODES):
            name = str(item.get("name") or "")
            path = f"{folder}/{name}" if folder else name
            if not name or len(out) >= 300:
                continue
            if item.get("type") == "d":
                if depth < 3:
                    await self._walk(path, out, depth + 1)
            else:
                out.append({"name": path, "size": item.get("size"), "modified": _timestamp(item.get("date"))})

    async def list_files(self) -> list[dict]:
        files: list[dict] = []
        await self._walk("", files)
        files.sort(key=lambda f: f.get("modified") or 0, reverse=True)
        return files

    async def upload(self, filename: str, data: bytes) -> None:
        """Stores a file in 0:/gcodes without starting it, as Duet Web Control does (Duet3D/Connectors):
        standalone POST rr_upload (name, time, crc32; answer {"err": 0}), SBC PUT machine/file/<path>."""
        if not filename.lower().endswith(".gcode"):
            raise PrinterError(tr_marked(GCODE_ONLY))
        path = f"{GCODES}/{filename}"
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
        session = await self._ensure_session()
        timeout = aiohttp.ClientTimeout(total=UPLOAD_TIMEOUT_S)
        started = time.monotonic()
        try:
            if self.mode == "sbc":
                url = self._url("/machine/file/" + quote(path, safe=""), {"timeModified": stamp})
                async with session.put(url, data=data, headers=self._headers(), timeout=timeout) as resp:
                    if resp.status in (401, 403):
                        raise _Unauthorized()
                    if resp.status >= 400:
                        raise PrinterError(tr("The printer answered with HTTP {status}.", status=resp.status))
            elif self.mode == "standalone":
                url = self._url("/rr_upload", {"name": path, "time": stamp,
                                               "crc32": format(zlib.crc32(data) & 0xFFFFFFFF, "x")})
                async with session.post(url, data=data, headers=self._headers(), timeout=timeout) as resp:
                    if resp.status in (401, 403):
                        raise _Unauthorized()
                    if resp.status >= 400:
                        raise PrinterError(tr("The printer answered with HTTP {status}.", status=resp.status))
                    answer = json.loads(await resp.text() or "{}")
                if not isinstance(answer, dict) or answer.get("err") != 0:
                    raise PrinterError(tr("The printer did not store the file (err {err}).",
                                          err=(answer or {}).get("err", "?") if isinstance(answer, dict) else "?"))
            else:
                raise PrinterError(tr("The printer is not connected."))
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise PrinterError(tr("The file could not be sent: {error}", error=exc or type(exc).__name__)) from exc
        log.info("%s: %s sent in %.1f s", self.state.name, filename, time.monotonic() - started)

    async def start_print(self, filename: str, mappings=None, leveling: bool = False, plate: int | None = None) -> None:
        """Starts a file from 0:/gcodes with M32; tools print as the file says (mappings and leveling do not apply:
        bed compensation is part of the slicer's start G-code)."""
        if self.state.status in ACTIVE or self.state.status == "busy":
            raise PrinterError(tr("The printer is already printing."))
        await self.gcode(f'M32 "{_quoted(GCODES + "/" + filename.lstrip("/"))}"')

    async def download(self, filename: str) -> bytes:
        """Downloads a print file from the printer (for the G-code check)."""
        path = f"{GCODES}/{filename.lstrip('/')}"
        try:
            if self.mode == "sbc":
                return await self._get("/machine/file/" + quote(path, safe=""), raw=True, timeout=300)
            return await self._get("/rr_download", {"name": path}, raw=True, timeout=300)
        except _NotFound:
            raise PrinterError(tr("File “{file}” does not exist on the printer.", file=filename)) from None

    async def snapshot(self) -> tuple[bytes, str] | None:
        if not self.cfg.get("camera_url"):
            return None                              # the camera URL is a setting of the web UI, not of RRF
        return await fetch_snapshot(await self._ensure_session(), self.cfg["camera_url"],
                                    timeout=aiohttp.ClientTimeout(total=10))

    async def frames(self, fps: float):
        if not self.cfg.get("camera_url"):
            return
        async for frame in url_frames(await self._ensure_session(), self.cfg["camera_url"], fps):
            yield frame
