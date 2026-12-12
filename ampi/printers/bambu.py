"""Driver for Bambu Lab printers on the LAN (MQTT over TLS, port 8883).

Note: newer Bambu firmware only accepts control commands from the LAN with LAN mode and developer
mode enabled. Reading usually works without them.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import shutil
import ssl
import struct
import time
import uuid
from functools import reduce

import aiohttp

from ..gcode_check import model_info
from ..i18n import N_, tr, tr_marked
from ..model import ACTIVE, Alert, Fan, Filament, Heater, PrinterState, speed_level_for
from .base import NotSupported, PrinterDriver, PrinterError, check_speed, check_target

log = logging.getLogger(__name__)

JPEG_CAMERA_MODELS = ("p1", "a1")          # camera image via TLS socket on port 6000 (also a1mini)
CHAMBER_MODELS = ("x1", "h2", "p2")        # models with a real chamber sensor
FAN_CODES = {"part": "P1", "aux": "P2", "chamber": "P3"}
# Jog as the slicer's device tab does it: soft endstops on, relative move, previous mode restored
JOG_GCODE = ("M211 S \nM211 X1 Y1 Z1\nM1002 push_ref_mode\nG91 \nG1 {axis}{distance:.1f} F{feed}\n"
             "M1002 pop_ref_mode\nM211 R\n")
JOG_FEED = {"x": 3000, "y": 3000, "z": 900}
# HMS: module = top byte of attr, severity = upper 16 bits of code.
# Texts are English source strings, translated where they are used.
HMS_MODULES = {0x03: N_("Motion control"), 0x05: N_("Mainboard"), 0x07: N_("AMS"), 0x08: N_("Print head"),
               0x0C: N_("Camera AI detection"), 0x12: N_("AMS lite")}
HMS_SEVERITY = {1: N_("fatal"), 2: N_("serious"), 3: N_("notice"), 4: N_("info")}
XCAM_FLAGS = (("spaghetti_detector", N_("Spaghetti")), ("first_layer_inspector", N_("First layer")),
              ("buildplate_marker_detector", N_("Detect build plate")), ("print_halt", N_("Halt on error")))
CLOUD_NOTE = N_("Monitoring only: in cloud mode the printer does not accept control commands from AMPI. "
                "Control it with Bambu Handy/Studio or enable developer mode.")


def hms_alert(item: dict) -> Alert | None:
    try:
        attr, code = int(item.get("attr", 0)), int(item.get("code", 0))
    except (TypeError, ValueError, AttributeError):
        return None
    if not attr and not code:
        return None
    full = f"{attr >> 16:04X}_{attr & 0xFFFF:04X}_{code >> 16:04X}_{code & 0xFFFF:04X}"
    module_id = (attr >> 24) & 0xFF
    module = tr_marked(HMS_MODULES[module_id]) if module_id in HMS_MODULES else tr("Printer")
    severity = code >> 16
    if severity in HMS_SEVERITY:
        text = tr("{module} reports HMS {code} ({severity})", module=module, code=full,
                  severity=tr_marked(HMS_SEVERITY[severity]))
    else:
        text = tr("{module} reports HMS {code}", module=module, code=full)
    return Alert(key=f"hms-{full}", level="critical" if severity in (1, 2) else "warn", text=text, code=full)


def _tls_context() -> ssl.SSLContext:
    # Bambu printers use a self-signed certificate without a matching host name.
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def merge_report(store: dict, message: dict) -> None:
    """Merges a (partial) message from device/<serial>/report into the overall state."""
    part = message.get("print")
    if isinstance(part, dict):
        _merge(store, part)


def _merge(target: dict, values: dict) -> None:
    for key, value in values.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = value


def _num(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _color(value) -> str:
    text = str(value or "")
    return f"#{text[:6].upper()}" if len(text) >= 6 else ""


def map_report(state: PrinterState, store: dict, model: str, now: float | None = None) -> None:
    """Maps the merged report onto the common model (labels in the current language)."""
    now = now or time.time()
    error_code = int(_num(store.get("print_error"), 0) or 0)
    gcode_state = str(store.get("gcode_state") or "").upper()
    state.online = True
    state.status = {
        "IDLE": "standby", "INIT": "standby", "": "standby", "PREPARE": "printing", "SLICING": "busy",
        "RUNNING": "printing", "PAUSE": "paused", "FINISH": "complete",
        "FAILED": "error" if error_code else "cancelled",
    }.get(gcode_state, "standby")

    state.filename = str(store.get("subtask_name") or store.get("gcode_file") or "")
    percent = _num(store.get("mc_percent"))
    if state.status in ACTIVE:
        state.progress = (percent or 0.0) / 100.0
        minutes = _num(store.get("mc_remaining_time"))
        state.remaining_s = minutes * 60 if minutes is not None else None
        start = _num(store.get("gcode_start_time"), 0) or 0
        state.elapsed_s = max(0.0, now - start) if start > 1_000_000_000 else None
    elif state.status == "complete":
        state.progress, state.remaining_s = 1.0, 0.0
    else:
        state.progress, state.remaining_s, state.elapsed_s = None, None, None
    layer, total = store.get("layer_num"), store.get("total_layer_num")
    state.layer = int(layer) if layer not in (None, "") else None
    state.total_layers = int(total) if total else None

    heaters = []
    if "nozzle_temper" in store:
        heaters.append(Heater("nozzle", tr("Nozzle"), "nozzle", _num(store.get("nozzle_temper")),
                              _num(store.get("nozzle_target_temper"))))
    if "bed_temper" in store:
        heaters.append(Heater("bed", tr("Bed"), "bed", _num(store.get("bed_temper")),
                              _num(store.get("bed_target_temper"))))
    # Firmware 01.12 and later report the chamber in device.ctc ("chamber temperature control") instead
    chamber = store.get("chamber_temper")
    if chamber is None:
        chamber = (((store.get("device") or {}).get("ctc") or {}).get("info") or {}).get("temp")
    if chamber is not None and model.startswith(CHAMBER_MODELS):
        heaters.append(Heater("chamber", tr("Chamber"), "chamber", _num(chamber), None, settable=False))
    state.heaters = heaters

    fans = []
    for key, fan_id, label in (("cooling_fan_speed", "part", tr("Part fan")),
                               ("big_fan1_speed", "aux", tr("Aux fan")),
                               ("big_fan2_speed", "chamber", tr("Chamber fan"))):
        if key in store:
            raw = _num(store.get(key), 0.0) or 0.0
            fans.append(Fan(fan_id, label, round(raw / 15.0, 2)))
    state.fans = fans

    filaments = []
    for unit in (store.get("ams") or {}).get("ams") or []:
        unit_no = int(_num(unit.get("id"), 0) or 0) + 1
        for tray in unit.get("tray") or []:
            slot_no = int(_num(tray.get("id"), 0) or 0) + 1
            material = str(tray.get("tray_type") or "")
            remain = _num(tray.get("remain"))
            filaments.append(Filament(
                slot=f"{unit_no}-{slot_no}", label=tr("AMS {unit} · {slot}", unit=unit_no, slot=slot_no),
                material=material,
                color=_color(tray.get("tray_color")), vendor=str(tray.get("tray_sub_brands") or ""),
                present=bool(material), remaining=int(remain) if remain is not None and remain >= 0 else None))
    external = store.get("vt_tray") or {}
    if external.get("tray_type"):
        filaments.append(Filament(slot="ext", label=tr("External spool"), material=str(external["tray_type"]),
                                  color=_color(external.get("tray_color")), present=True))
    state.filaments = filaments

    alerts = [a for a in (hms_alert(item) for item in store.get("hms") or [] if isinstance(item, dict)) if a]
    code = f"{error_code >> 16:04X}_{error_code & 0xFFFF:04X}"
    if error_code:
        alerts.insert(0, Alert(key=f"err-{code}", level="critical", text=tr("Print error {code}", code=code),
                               code=code))
    state.alerts = alerts
    state.error = tr("Error code {code}", code=code) if error_code else ""
    state.message = ""
    xcam = store.get("xcam") if isinstance(store.get("xcam"), dict) else {}
    state.detection = {tr_marked(label): bool(xcam[key]) for key, label in XCAM_FLAGS if key in xcam}
    state.motion = True
    level = _num(store.get("spd_lvl"))
    state.speed_level = int(level) if level else None
    magnitude = _num(store.get("spd_mag"))
    state.speed_factor = magnitude / 100 if magnitude else None
    if state.speed_level is None:
        state.speed_level = speed_level_for(state.speed_factor)
    lights = {str(item.get("node")): str(item.get("mode")) for item in store.get("lights_report") or []
              if isinstance(item, dict)}
    state.light = lights["chamber_light"] in ("on", "flashing") if "chamber_light" in lights else None
    state.model = model
    volume, _open = model_info(model)
    state.build_volume = list(volume) if volume else None
    state.nozzle_diameter = _num(store.get("nozzle_diameter"))
    state.can_list_files = False


class BambuPrinter(PrinterDriver):
    kind = "bambu"

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        self.model = (cfg.get("model") or "p1").lower()
        self.serial = cfg.get("serial", "")
        volume, _open = model_info(self.model)
        self.state.model, self.state.build_volume = self.model, list(volume) if volume else None
        self.state.can_control = bool(cfg.get("control"))
        self.state.control_note = "" if self.state.can_control else tr_marked(CLOUD_NOTE)
        self._store: dict = {}
        self._client = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._connected = False
        self._last_message = 0.0
        self._last_pushall = 0.0
        self._seq = itertools.count(1)
        if cfg.get("camera_url"):
            self._camera_mode = "url"
        elif self.model.startswith(JPEG_CAMERA_MODELS):
            self._camera_mode = "jpeg"
        else:
            self._camera_mode = "rtsp" if shutil.which("ffmpeg") else ""

    # --- Connection ---------------------------------------------------
    async def run(self) -> None:
        import paho.mqtt.client as mqtt

        if not (self.cfg.get("host") and self.serial and self.cfg.get("access_code")):
            missing = [label for key, label in (("host", tr("IP address")), ("serial", tr("Serial number")),
                                                ("access_code", tr("Access code"))) if not self.cfg.get(key)]
            fields = reduce(lambda a, b: tr("{first} and {second}", first=a, second=b), missing)
            self.set_offline(tr("{fields} missing – enter under Settings → Printers", fields=fields))
            await asyncio.sleep(3600)
            return
        self._loop = asyncio.get_running_loop()
        client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                             client_id=f"ampi-{uuid.uuid4().hex[:8]}", protocol=mqtt.MQTTv311)
        client.username_pw_set("bblp", self.cfg["access_code"])
        client.tls_set_context(_tls_context())
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        client.reconnect_delay_set(2, 30)
        self._client = client
        self.versions: dict[str, str] = {}
        client.connect_async(self.cfg["host"], 8883, keepalive=30)
        client.loop_start()
        try:
            while True:  # watchdog: detect stale data
                await asyncio.sleep(15)
                if not self._connected:
                    continue
                silent = time.time() - self._last_message
                if silent > 180:
                    self.set_offline(tr("No data from the printer"))
                elif silent > 90 and time.time() - self._last_pushall > 90:
                    self._request_pushall()
        finally:
            await self.close()

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                client.disconnect()
                client.loop_stop()
            except Exception:
                pass

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if getattr(reason_code, "is_failure", False):
            self._call(self.set_offline, tr("Login rejected ({reason})", reason=reason_code))
            return
        self._connected = True
        client.subscribe(f"device/{self.serial}/report")
        self._request_pushall()
        # Firmware versions for the compatibility report (read-only, as the slicer asks for them)
        client.publish(f"device/{self.serial}/request",
                       json.dumps({"info": {"sequence_id": str(next(self._seq)), "command": "get_version"}}))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self._connected = False
        self._call(self.set_offline, tr("Connection closed"))

    def _on_message(self, client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8", "replace"))
        except ValueError:
            return
        self._last_message = time.time()
        self._call(self._apply, payload)

    def _call(self, fn, *args) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(fn, *args)

    def refresh(self) -> None:
        self._apply({})

    def _apply(self, payload: dict) -> None:
        for module in (payload.get("info") or {}).get("module") or []:
            if isinstance(module, dict) and module.get("name"):
                self.versions[str(module["name"])] = str(module.get("sw_ver") or "")
        merge_report(self._store, payload)
        self.state.control_note = "" if self.state.can_control else tr_marked(CLOUD_NOTE)
        if "gcode_state" not in self._store and "nozzle_temper" not in self._store:
            return  # no complete picture yet
        map_report(self.state, self._store, self.model)
        self.state.camera = bool(self._camera_mode)
        self.publish()

    def _request_pushall(self) -> None:
        self._last_pushall = time.time()
        self._publish({"pushing": {"sequence_id": str(next(self._seq)), "command": "pushall",
                                   "version": 1, "push_target": 1}})

    def _publish(self, message: dict) -> None:
        if self._client is None or not self._connected:
            raise PrinterError(tr("The printer is not connected."))
        info = self._client.publish(f"device/{self.serial}/request", json.dumps(message))
        if info.rc != 0:
            raise PrinterError(tr("Command could not be sent (code {code}).", code=info.rc))

    def _command(self, command: str, **extra) -> None:
        if not self.state.can_control:
            raise NotSupported(f"{self.state.name}: {tr_marked(CLOUD_NOTE)}")
        self._publish({"print": {"sequence_id": str(next(self._seq)), "command": command, **extra}})

    def _gcode(self, lines: str) -> None:
        self._command("gcode_line", param=lines.rstrip("\n") + " \n")

    # --- Commands -----------------------------------------------------
    async def pause(self) -> None:
        self._command("pause")

    async def resume(self) -> None:
        self._command("resume")

    async def cancel(self) -> None:
        self._command("stop")

    async def set_temperature(self, heater_id: str, target: float) -> None:
        heater, target = check_target(self.state, heater_id, target)
        code = {"nozzle": "M104", "bed": "M140"}.get(heater.id)
        if code is None:
            raise PrinterError(tr("This heater cannot be set on Bambu printers."))
        self._gcode(f"{code} S{target:.0f}")

    async def set_fan(self, fan_id: str, speed: float) -> None:
        fan, speed = check_speed(self.state, fan_id, speed)
        self._gcode(f"M106 {FAN_CODES[fan.id]} S{round(speed * 255)}")

    async def heaters_off(self) -> None:
        self._gcode("M104 S0\nM140 S0")

    async def jog(self, axis: str, distance: float) -> None:
        self._command("gcode_line", param=JOG_GCODE.format(axis=axis.upper(), distance=distance, feed=JOG_FEED[axis]))

    async def home(self) -> None:
        self._command("gcode_line", param="G28 \n")

    async def extrude(self, heater_id: str, length: float) -> None:
        self._command("gcode_line", param=f"M83 \nG0 E{length:.1f} F900\n")

    async def set_speed(self, level: int) -> None:
        self._command("print_speed", param=str(level))

    async def set_light(self, on: bool) -> None:
        if not self.state.can_control:
            raise NotSupported(f"{self.state.name}: {tr_marked(CLOUD_NOTE)}")
        self._publish({"system": {"sequence_id": str(next(self._seq)), "command": "ledctrl",
                                  "led_node": "chamber_light", "led_mode": "on" if on else "off",
                                  "led_on_time": 500, "led_off_time": 500, "loop_times": 0, "interval_time": 0}})

    async def snapshot(self) -> tuple[bytes, str] | None:
        if self._camera_mode == "url":
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                async with session.get(self.cfg["camera_url"]) as resp:
                    if resp.status != 200:
                        return None
                    return await resp.read(), resp.headers.get("Content-Type", "image/jpeg")
        if self._camera_mode == "jpeg":
            return await asyncio.wait_for(self._jpeg_frame(), timeout=12), "image/jpeg"
        if self._camera_mode == "rtsp":
            return await self._rtsp_frame()
        return None

    async def _jpeg_frame(self) -> bytes:
        reader, writer = await asyncio.open_connection(self.cfg["host"], 6000, ssl=_tls_context())
        try:
            auth = struct.pack("<IIII", 0x40, 0x3000, 0, 0)
            auth += b"bblp".ljust(32, b"\0") + self.cfg["access_code"].encode().ljust(32, b"\0")
            writer.write(auth)
            await writer.drain()
            header = await reader.readexactly(16)
            size = int.from_bytes(header[0:4], "little")
            if not 0 < size < 10_000_000:
                raise PrinterError(tr("Invalid camera image received."))
            frame = await reader.readexactly(size)
            if not frame.startswith(b"\xff\xd8"):
                raise PrinterError(tr("The camera did not deliver a JPEG."))
            return frame
        finally:
            writer.close()

    async def _rtsp_frame(self) -> tuple[bytes, str] | None:
        url = f"rtsps://bblp:{self.cfg['access_code']}@{self.cfg['host']}:322/streaming/live/1"
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", url,
            "-frames:v", "1", "-f", "image2", "-c:v", "mjpeg", "-",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
        except asyncio.TimeoutError:
            proc.kill()
            return None
        return (out, "image/jpeg") if out.startswith(b"\xff\xd8") else None
