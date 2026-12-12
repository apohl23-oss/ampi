"""Driver for Klipper printers via the Moonraker API (e.g. Snapmaker U1, Voron, Creality K1)."""

from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import quote

import aiohttp

from .. import __version__
from ..gcode_check import model_info
from ..i18n import N_, tr, tr_marked
from ..model import ACTIVE, SPEED_MODES, Alert, Fan, Filament, Heater, PrinterState, speed_level_for
from .base import PrinterDriver, PrinterError, check_speed, check_target

log = logging.getLogger(__name__)

FIXED_OBJECTS = ("print_stats", "display_status", "virtual_sdcard", "webhooks", "pause_resume",
                 "heater_bed", "toolhead", "fan", "idle_timeout", "print_task_config",
                 "exception_manager", "defect_detection", "gcode_move")
MAX_DOWNLOAD = 400 * 1024 * 1024

# Snapmaker U1: module IDs of the exception_manager (klippy/exception_manager.py in Snapmaker's open Klipper).
# Texts are English source strings, translated where they are used.
MODULE_NAMES = {522: N_("Motion"), 523: N_("Print head"), 524: N_("Camera"), 525: N_("Filament feed"),
                526: N_("Heated bed"), 527: N_("Build chamber"), 528: N_("Homing"), 529: N_("G-code"),
                530: N_("Sensor or calibration"), 531: N_("Print file"), 532: N_("Defect detection"),
                533: N_("Air purifier"), 2052: N_("System")}
DEFECT_TEXT = {1: N_("Foreign object detected on the print bed"), 2: N_("Spaghetti detected – filament hanging loose"),
               3: N_("Residue detected on the print bed"), 4: N_("Dirty nozzle detected")}
DEFECT_LABELS = (("noodle", N_("Spaghetti")), ("clean_bed", N_("Bed clear")), ("residue", N_("Residue on the bed")),
                 ("nozzle", N_("Nozzle dirty")))


def exception_alert(exc: dict) -> Alert:
    """Turns an entry of exception_manager.exceptions into an alert."""
    try:
        module, index, code = int(exc.get("id", 0)), int(exc.get("index", 0)), int(exc.get("code", 0))
        level = int(exc.get("level", 3))
    except (TypeError, ValueError):
        module = index = code = 0
        level = 3
    message = str(exc.get("message") or "").strip()
    if module == 532 and code in DEFECT_TEXT:
        text = tr_marked(DEFECT_TEXT[code])
    elif module == 523 and code == 38:
        text = tr("Filament tangled at head {n}", n=index + 1)
    else:
        source = tr_marked(MODULE_NAMES[module]) if module in MODULE_NAMES else tr("Printer")
        detail = message or tr("Error {code}", code=code)
        text = f"{source}: {detail}"
    return Alert(key=f"{module}-{index}-{code}", level="critical" if level >= 2 else "warn", text=text,
                 code=f"{level:04d}-{module:04d}-{index:04d}-{code:04d}")


def detection_flags(status: dict) -> dict[str, bool]:
    dd = status.get("defect_detection") or {}
    flags: dict[str, bool] = {}
    if dd:
        main = bool(dd.get("main_enable"))
        for key, label in DEFECT_LABELS:
            if isinstance(dd.get(key), dict):
                flags[tr_marked(label)] = main and bool(dd[key].get("enable"))
    task = status.get("print_task_config") or {}
    if "filament_entangle_detect" in task:
        flags[tr("Tangling")] = bool(task.get("filament_entangle_detect"))
    return flags
PREFIX_OBJECTS = ("temperature_sensor ", "heater_generic ", "fan_generic ",
                  "filament_switch_sensor ", "filament_motion_sensor ")
# Lights: LED objects, and output pins whose name says light/lamp/led (never e.g. "e0_heat_sw")
LED_PREFIXES = ("led ", "neopixel ", "dotstar ", "pca9533 ", "pca9632 ")
_LIGHT_PIN = re.compile(r"(^|_)(light|lights|lamp|led|leds)(_|$)", re.IGNORECASE)
JOG_FEED = {"x": 6000, "y": 6000, "z": 600}     # mm/min
EXTRUDE_FEED = 300                               # 5 mm/s
CHAMBER_WORDS = ("chamber", "cavity", "enclosure", "kammer")
_EXTRUDER = re.compile(r"^extruder(\d*)$")
_HEAD_FAN = re.compile(r"^e(\d+)_fan$")
_HEAD_SENSOR = re.compile(r"^e(\d+)_")


def select_objects(available: list[str]) -> list[str]:
    chosen = [o for o in FIXED_OBJECTS if o in available]
    chosen += [o for o in available if _EXTRUDER.match(o)]
    chosen += [o for o in available if o.startswith(PREFIX_OBJECTS)]
    chosen += [o for o in available if is_light(o)]
    return chosen


def is_light(name: str) -> bool:
    if name.startswith(LED_PREFIXES):
        return True
    return name.startswith("output_pin ") and bool(_LIGHT_PIN.search(name.split(" ", 1)[1]))


def light_object(status: dict) -> str:
    """The light to switch: one in the chamber if there are several."""
    lights = sorted(name for name in status if is_light(name))
    return next((n for n in lights if _is_chamber(n)), lights[0] if lights else "")


def light_on(obj: dict) -> bool:
    if "color_data" in obj:
        return any(float(c or 0) > 0 for chain in obj.get("color_data") or [] for c in chain)
    return float(obj.get("value") or 0) > 0


def detect_model(objects: list[str], configured: str = "") -> str:
    """Model series for the G-code check: the configured one, else recognised from the Klipper objects."""
    model = (configured or "").lower()
    extruders = [o for o in objects if _EXTRUDER.match(o)]
    if not model and "defect_detection" in objects and "print_task_config" in objects and len(extruders) == 4:
        model = "u1"
    return model


def extruder_index(name: str) -> int:
    m = _EXTRUDER.match(name)
    return int(m.group(1) or 0) if m else 0


def _is_chamber(name: str) -> bool:
    return any(w in name.lower() for w in CHAMBER_WORDS)


def _pretty(name: str) -> str:
    return name.replace("_", " ").strip().capitalize()


def fan_label(fan_id: str, extruders: int) -> str:
    if fan_id == "fan":
        return tr("Part fan head {n}", n=1) if extruders > 1 else tr("Part fan")
    short = fan_id.split(" ", 1)[-1]
    m = _HEAD_FAN.match(short)
    if m:
        return tr("Part fan head {n}", n=int(m.group(1)) + 1)
    if _is_chamber(short):
        return tr("Chamber fan")
    return _pretty(short)


def estimate_remaining(progress: float | None, elapsed: float | None, slicer_total: float | None) -> float | None:
    """Combines the slicer estimate with an extrapolation from the progress so far."""
    if progress is None or elapsed is None:
        return None
    if progress >= 1:
        return 0.0
    from_file = elapsed / progress - elapsed if progress > 0.02 else None
    from_slicer = slicer_total * (1 - progress) if slicer_total else None
    if from_file is not None and from_slicer is not None:
        weight = min(1.0, max(0.0, (progress - 0.05) / 0.5))
        return from_slicer * (1 - weight) + from_file * weight
    return from_file if from_file is not None else from_slicer


def _rgb(value) -> str:
    text = str(value or "").strip().lstrip("#")
    return f"#{text[:6].upper()}" if re.fullmatch(r"[0-9A-Fa-f]{6,8}", text) else ""


def build_state(state: PrinterState, status: dict, meta: dict | None = None) -> None:
    """Maps the Moonraker object status onto the common model (labels in the current language)."""
    meta = meta or {}
    webhooks = status.get("webhooks") or {}
    stats = status.get("print_stats") or {}
    state.online = True

    if webhooks.get("state") and webhooks["state"] != "ready":
        state.status = "error" if webhooks["state"] in ("error", "shutdown") else "busy"
        state.message = webhooks.get("state_message", "") or ""
    else:
        mapped = {"standby": "standby", "printing": "printing", "paused": "paused", "complete": "complete",
                  "cancelled": "cancelled", "error": "error"}.get(stats.get("state", "standby"), "standby")
        if mapped == "printing" and (status.get("pause_resume") or {}).get("is_paused"):
            mapped = "paused"
        state.status = mapped
        state.message = stats.get("message", "") or ""
    state.error = state.message if state.status == "error" else ""

    state.filename = stats.get("filename") or ""
    elapsed = stats.get("print_duration")
    state.elapsed_s = float(elapsed) if elapsed is not None and state.filename else None
    progress = (status.get("display_status") or {}).get("progress") or \
        (status.get("virtual_sdcard") or {}).get("progress")
    if state.status in ACTIVE:
        state.progress = float(progress or 0.0)
        state.remaining_s = estimate_remaining(state.progress, state.elapsed_s, meta.get("estimated_time"))
    elif state.status == "complete":
        state.progress, state.remaining_s = 1.0, 0.0
    else:
        state.progress, state.remaining_s = None, None
    info = stats.get("info") or {}
    state.layer = info.get("current_layer")
    state.total_layers = info.get("total_layer") or meta.get("layer_count")
    used = stats.get("filament_used")
    state.filament_used_mm = float(used) if used is not None and state.filename else None

    extruders = sorted((k for k in status if _EXTRUDER.match(k)), key=extruder_index)
    heaters: list[Heater] = []
    for name in extruders:
        obj = status[name]
        label = tr("Head {n}", n=extruder_index(name) + 1) if len(extruders) > 1 else tr("Nozzle")
        heaters.append(Heater(name, label, "nozzle", obj.get("temperature"), obj.get("target")))
    if "heater_bed" in status:
        bed = status["heater_bed"]
        heaters.append(Heater("heater_bed", tr("Bed"), "bed", bed.get("temperature"), bed.get("target")))
    chamber_heater = False
    for name, obj in status.items():
        if name.startswith("heater_generic ") and _is_chamber(name):
            heaters.append(Heater(name, tr("Chamber"), "chamber", obj.get("temperature"), obj.get("target")))
            chamber_heater = True
    if not chamber_heater:
        for name, obj in status.items():
            if name.startswith("temperature_sensor ") and _is_chamber(name):
                heaters.append(Heater(name, tr("Chamber"), "chamber", obj.get("temperature"), None, settable=False))
                break
    state.heaters = heaters

    fans: list[Fan] = []
    if "fan" in status:
        fans.append(Fan("fan", fan_label("fan", len(extruders)), status["fan"].get("speed")))
    for name, obj in sorted(status.items()):
        if name.startswith("fan_generic "):
            fans.append(Fan(name, fan_label(name, len(extruders)), obj.get("speed")))
    state.fans = fans

    active = (status.get("toolhead") or {}).get("extruder") or ""
    state.active_tool = next((h.label for h in heaters if h.id == active), "") if len(extruders) > 1 else ""

    sensors = {name.split(" ", 1)[1]: obj for name, obj in status.items()
               if name.startswith(("filament_switch_sensor ", "filament_motion_sensor "))}
    filaments: list[Filament] = []
    task = status.get("print_task_config") or {}
    types = task.get("filament_type") or []
    if types:
        colors = task.get("filament_color_rgba") or []
        vendors = task.get("filament_vendor") or []
        subs = task.get("filament_sub_type") or []
        exists = task.get("filament_exist") or []
        for i, typ in enumerate(types):
            present = exists[i] if i < len(exists) else None
            sensor = next((o for n, o in sensors.items() if (m := _HEAD_SENSOR.match(n)) and int(m.group(1)) == i),
                          None)
            if sensor is not None and sensor.get("enabled", True):
                present = bool(sensor.get("filament_detected"))
            sub = subs[i] if i < len(subs) else ""
            filaments.append(Filament(
                slot=str(i), label=tr("Head {n}", n=i + 1), material=f"{typ} {sub}".strip(),
                color=_rgb(colors[i] if i < len(colors) else ""),
                vendor=vendors[i] if i < len(vendors) else "", present=present))
    else:
        for name, obj in sensors.items():
            filaments.append(Filament(slot=name, label=_pretty(name), present=bool(obj.get("filament_detected"))))
    state.filaments = filaments

    toolhead = status.get("toolhead") or {}
    position = toolhead.get("position") or []
    state.motion = True
    state.position = [round(float(v), 2) for v in position[:3]] if len(position) >= 3 else None
    state.homed = str(toolhead.get("homed_axes") or "")
    factor = (status.get("gcode_move") or {}).get("speed_factor")
    state.speed_factor = float(factor) if factor is not None else None
    state.speed_level = speed_level_for(state.speed_factor)
    light = light_object(status)
    state.light = light_on(status[light]) if light else None

    exceptions = (status.get("exception_manager") or {}).get("exceptions") or []
    state.alerts = [exception_alert(e) for e in exceptions if isinstance(e, dict)]
    state.detection = detection_flags(status)


class MoonrakerPrinter(PrinterDriver):
    kind = "moonraker"

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        host, port = cfg["host"], int(cfg.get("port") or 80)
        netloc = host if port == 80 else f"{host}:{port}"
        self.base = f"http://{netloc}"
        self.ws_url = f"ws://{netloc}/websocket"
        self._session: aiohttp.ClientSession | None = None
        self._status: dict = {}
        self._meta: dict = {}
        self._meta_file: str | None = None
        self._camera_url: str | None = None
        self._machine: dict = {}

    @property
    def _headers(self) -> dict:
        key = self.cfg.get("api_key")
        return {"X-Api-Key": key} if key else {}

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15),
                                                  headers={"User-Agent": f"AMPI/{__version__}"})
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        session = await self._ensure_session()
        async with session.request(method, self.base + path, headers=self._headers, **kwargs) as resp:
            try:
                data = await resp.json(content_type=None)
            except Exception:
                data = {}
            if resp.status >= 400:
                err = (data or {}).get("error") or {}
                message = err.get("message") if isinstance(err, dict) else str(err)
                raise PrinterError(tr("Printer reported error {status}: {detail}", status=resp.status,
                                      detail=message or resp.reason))
            return data or {}

    # --- Connection ---------------------------------------------------
    async def run(self) -> None:
        await self._ensure_session()
        while True:
            await self._wait_klippy_ready()
            objects = (await self._request("GET", "/printer/objects/list"))["result"]["objects"]
            await self._detect_camera()
            await self._read_machine(objects)
            if not await self._subscribe(select_objects(objects)):
                return

    async def _read_machine(self, objects: list[str]) -> None:
        """Model, build volume and nozzle size for the G-code check (once per connection)."""
        machine: dict = {"model": detect_model(objects, self.cfg.get("model", ""))}
        model = machine["model"]
        try:
            data = await self._request("GET", "/printer/objects/query?configfile=settings")
            settings = data["result"]["status"]["configfile"]["settings"]
            nozzle = (settings.get("extruder") or {}).get("nozzle_diameter")
            machine["nozzle_diameter"] = float(nozzle) if nozzle else None
            limits = []
            for axis in ("stepper_x", "stepper_y", "stepper_z"):
                sec = settings.get(axis) or {}
                limits.append(float(sec.get("position_max", 0)) - max(0.0, float(sec.get("position_min", 0))))
            machine["travel"] = limits if all(limits) else None
        except Exception as exc:
            log.debug("Machine data not readable: %s", exc)
        volume, _open = model_info(model)
        machine["volume"] = list(volume) if volume else machine.get("travel")
        self._machine = machine

    async def _wait_klippy_ready(self) -> None:
        while True:
            info = (await self._request("GET", "/server/info")).get("result", {})
            if info.get("klippy_state") == "ready":
                return
            self.state.online = True
            self.state.status = "error" if info.get("klippy_state") in ("error", "shutdown") else "busy"
            self.state.message = f"Klipper: {info.get('klippy_state', tr('unknown'))}"
            self.publish()
            await asyncio.sleep(5)

    async def _subscribe(self, objects: list[str]) -> bool:
        """Subscribes to the object status. True = Klipper is restarting, False = connection closed."""
        session = await self._ensure_session()
        async with session.ws_connect(self.ws_url, headers=self._headers, heartbeat=30) as ws:
            await ws.send_json({"jsonrpc": "2.0", "method": "printer.objects.subscribe",
                                "params": {"objects": {o: None for o in objects}}, "id": 1})
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        break
                    continue
                data = msg.json()
                if data.get("id") == 1:
                    if "error" in data:
                        raise PrinterError(str(data["error"]))
                    self._status = data["result"]["status"]
                    self._apply()
                    continue
                method = data.get("method")
                if method == "notify_status_update":
                    for obj, values in (data.get("params") or [{}])[0].items():
                        _merge(self._status.setdefault(obj, {}), values)
                    self._apply()
                elif method in ("notify_klippy_disconnected", "notify_klippy_shutdown"):
                    self.state.status = "busy"
                    self.state.message = tr("Klipper is restarting")
                    self.publish()
                    return True
        return False

    def refresh(self) -> None:
        if self._status:
            self._apply()

    def _apply(self) -> None:
        filename = (self._status.get("print_stats") or {}).get("filename") or ""
        if filename != self._meta_file:
            self._meta_file = filename
            self._meta = {}
            if filename:
                asyncio.get_running_loop().create_task(self._load_metadata(filename))
        build_state(self.state, self._status, self._meta)
        self.state.camera = bool(self._camera_url)
        self.state.model = self._machine.get("model", "")
        self.state.build_volume = self._machine.get("volume")
        self.state.nozzle_diameter = self._machine.get("nozzle_diameter")
        self.publish()

    async def _load_metadata(self, filename: str) -> None:
        try:
            data = await self._request("GET", f"/server/files/metadata?filename={quote(filename)}")
        except Exception as exc:
            log.debug("Metadata for %s not readable: %s", filename, exc)
            return
        result = data.get("result") or {}
        if filename == self._meta_file:
            self._meta = {"estimated_time": result.get("estimated_time"), "layer_count": result.get("layer_count")}
            self._apply()

    async def _detect_camera(self) -> None:
        if self.cfg.get("camera_url"):
            self._camera_url = self.cfg["camera_url"]
            return
        self._camera_url = None
        try:
            cams = (await self._request("GET", "/server/webcams/list")).get("result", {}).get("webcams") or []
            for cam in cams:
                url = cam.get("snapshot_url") or ""
                if url:
                    self._camera_url = url if url.startswith("http") else self.base + "/" + url.lstrip("/")
                    return
            files = (await self._request("GET", "/server/files/list?root=camera")).get("result") or []
            if any(f.get("path") == "monitor.jpg" for f in files):
                self._camera_url = self.base + "/server/files/camera/monitor.jpg"
        except Exception as exc:
            log.debug("Camera detection failed: %s", exc)

    async def snapshot(self) -> tuple[bytes, str] | None:
        if not self._camera_url:
            return None
        session = await self._ensure_session()
        async with session.get(self._camera_url, headers=self._headers,
                               timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status != 200:
                return None
            return await resp.read(), resp.headers.get("Content-Type", "image/jpeg")

    # --- Commands -----------------------------------------------------
    async def gcode(self, script: str) -> None:
        await self._request("POST", "/printer/gcode/script", params={"script": script},
                            timeout=aiohttp.ClientTimeout(total=60))

    async def pause(self) -> None:
        await self._request("POST", "/printer/print/pause")

    async def resume(self) -> None:
        await self._request("POST", "/printer/print/resume")

    async def cancel(self) -> None:
        await self._request("POST", "/printer/print/cancel")

    async def set_temperature(self, heater_id: str, target: float) -> None:
        heater, target = check_target(self.state, heater_id, target)
        name = heater.id.split(" ", 1)[1] if heater.id.startswith("heater_generic ") else heater.id
        await self.gcode(f"SET_HEATER_TEMPERATURE HEATER={name} TARGET={target:.0f}")

    async def set_fan(self, fan_id: str, speed: float) -> None:
        fan, speed = check_speed(self.state, fan_id, speed)
        if fan.id == "fan":
            await self.gcode(f"M106 S{round(speed * 255)}")
        else:
            await self.gcode(f"SET_FAN_SPEED FAN={fan.id.split(' ', 1)[1]} SPEED={speed:.2f}")

    async def heaters_off(self) -> None:
        await self.gcode("TURN_OFF_HEATERS")

    # Moves are relative and wrapped in SAVE/RESTORE_GCODE_STATE, so the printer's G90/G91 and M82/M83
    # modes stay as they were. Klipper itself refuses moves on unhomed axes and cold extrusion.
    async def jog(self, axis: str, distance: float) -> None:
        await self.gcode("\n".join(["SAVE_GCODE_STATE NAME=ampi_jog", "G91",
                                    f"G1 {axis.upper()}{distance:g} F{JOG_FEED[axis]}",
                                    "RESTORE_GCODE_STATE NAME=ampi_jog"]))

    async def home(self) -> None:
        await self.gcode("G28")

    async def extrude(self, heater_id: str, length: float) -> None:
        active = (self._status.get("toolhead") or {}).get("extruder") or "extruder"
        if heater_id and heater_id != active:
            raise PrinterError(tr("Only the active head can extrude. Switch heads on the printer first."))
        await self.gcode("\n".join(["SAVE_GCODE_STATE NAME=ampi_extrude", "M83",
                                    f"G1 E{length:g} F{EXTRUDE_FEED}",
                                    "RESTORE_GCODE_STATE NAME=ampi_extrude"]))

    async def set_speed(self, level: int) -> None:
        await self.gcode(f"M220 S{SPEED_MODES[level][1]}")

    async def set_light(self, on: bool) -> None:
        name = light_object(self._status)
        if not name:
            return await super().set_light(on)
        kind, short = name.split(" ", 1)
        value = 1 if on else 0
        if kind == "output_pin":
            await self.gcode(f"SET_PIN PIN={short} VALUE={value}")
        else:
            await self.gcode(f"SET_LED LED={short} RED={value} GREEN={value} BLUE={value} WHITE={value}")

    async def list_files(self) -> list[dict]:
        files = (await self._request("GET", "/server/files/list?root=gcodes")).get("result") or []
        files.sort(key=lambda f: f.get("modified") or 0, reverse=True)
        return [{"name": f.get("path", ""), "size": f.get("size"), "modified": f.get("modified")}
                for f in files[:300]]

    async def start_print(self, filename: str) -> None:
        if self.state.status in ACTIVE:
            raise PrinterError(tr("The printer is already printing."))
        await self._request("POST", "/printer/print/start", params={"filename": filename})

    async def download(self, filename: str) -> bytes:
        """Downloads a print file from the printer (for the G-code check)."""
        session = await self._ensure_session()
        url = f"{self.base}/server/files/gcodes/{quote(filename)}"
        async with session.get(url, headers=self._headers, timeout=aiohttp.ClientTimeout(total=300)) as resp:
            if resp.status == 404:
                raise PrinterError(tr("File “{file}” does not exist on the printer.", file=filename))
            if resp.status >= 400:
                raise PrinterError(tr("Download failed ({status}).", status=resp.status))
            if (resp.content_length or 0) > MAX_DOWNLOAD:
                raise PrinterError(tr("The file is too large for the check."))
            return await resp.read()


def _merge(target: dict, values: dict) -> None:
    for key, value in values.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = value
