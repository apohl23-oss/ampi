"""Driver for FlashForge printers with the local HTTP API (Creator 5 and Creator 5 Pro, port 8898).

The printer answers only in LAN-only mode and expects its serial number and check code in every request;
there is no session. Klipper runs inside, but the stock firmware keeps Moonraker switched off.

The protocol facts follow the community documentation of firmware 1.9.2 to 1.9.8
(github.com/Parallel-7/flashforge-api-docs). Confirmed on hardware so far: /detail of a Creator 5 Pro with firmware
2.0.0 at rest (tests/fixtures/printers/flashforge-creator5pro.json) and its file list, which names only the 10 most
recently used files (the Creator 5 has no other way to list them), and that temperatures can be set. Sending a file
(/uploadGcode) and printing it with a head per filament (/printGcode with materialMappings) are still unconfirmed.
Reports from owners (``ampi diagnose`` or the page's report button) turn into test fixtures.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from functools import reduce

import aiohttp

from ..gcode_check import model_info
from ..i18n import tr
from ..model import ACTIVE, Alert, Fan, Filament, Heater, PrinterState, speed_level_for
from .base import NotSupported, PrinterDriver, PrinterError, check_target, fetch_snapshot
from .base import first_jpeg  # noqa: F401  (re-exported for callers of the FlashForge module)

log = logging.getLogger(__name__)

API_PORT = 8898
CAMERA_PORT = 8080
TOOLS = 4
KEEP = -200          # "leave unchanged" in temperatureCtl_cmd
OFF = -100           # bed and chamber off (a head is switched off with 0)
PIDS = {0x28: "creator5", 0x29: "creator5pro"}
# Firmware status → common status; transient states count as printing while a job is running
STATUS = {"ready": "standby", "completed": "complete", "cancel": "cancelled", "error": "error",
          "printing": "printing", "pause": "paused", "pausing": "printing", "canceling": "printing"}
NO_SENSOR = -100.0   # the Creator 5 without "Pro" reports -108 °C for its missing chamber sensor
UPLOAD_TIMEOUT_S = 600   # a large file over the printer's Wi-Fi


def _num(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def model_from_pid(value) -> str:
    """Model key from the product ID in /detail (hex text such as "29", or the number itself)."""
    try:
        pid = int(value, 16) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        return ""
    return PIDS.get(pid, "")


def _fan_speed(value) -> float | None:
    raw = _num(value)
    if raw is None or raw < 0:
        return None
    return round(min(raw / (255.0 if raw > 100 else 100.0), 1.0), 2)


def _diameter(text) -> float | None:
    match = re.search(r"\d+(?:\.\d+)?", str(text or ""))
    value = float(match.group()) if match else None
    return value if value and 0.1 <= value <= 2.0 else None


def map_detail(state: PrinterState, detail: dict, model: str) -> None:
    """Maps the "detail" object of POST /detail onto the common model (labels in the current language)."""
    model = model_from_pid(detail.get("pid")) or model
    raw = str(detail.get("status") or "").lower()
    duration = _num(detail.get("printDuration"), 0.0) or 0.0
    in_job = duration > 0 and bool(detail.get("printFileName"))
    status = STATUS.get(raw)
    if status is None:          # busy, heating, calibrate_doing, loading, downloading, unzipping … or unknown
        status = "printing" if in_job else "busy"
    state.online = True
    state.status = status
    state.filename = str(detail.get("printFileName") or "")
    if status in ACTIVE:
        state.progress = min(max(_num(detail.get("printProgress"), 0.0) or 0.0, 0.0), 1.0)
        state.remaining_s = _num(detail.get("estimatedTime"))
        state.elapsed_s = duration or None
        layer, total = _num(detail.get("printLayer")), _num(detail.get("targetPrintLayer"))
        state.layer = int(layer) if layer is not None else None
        state.total_layers = int(total) if total else None
    else:
        complete = status == "complete"
        state.progress, state.remaining_s = (1.0, 0.0) if complete else (None, None)
        state.elapsed_s = (duration or None) if complete else None
        state.layer = state.total_layers = None

    heaters = []
    temps, targets = detail.get("nozzleTemps"), detail.get("nozzleTargetTemps")
    if isinstance(temps, list) and temps:
        targets = targets if isinstance(targets, list) else []
        for i, actual in enumerate(temps[:TOOLS]):
            heaters.append(Heater(f"T{i}", tr("Head {n}", n=i + 1), "nozzle", _num(actual),
                                  _num(targets[i]) if i < len(targets) else None))
    elif "rightTemp" in detail:
        heaters.append(Heater("T0", tr("Head {n}", n=1), "nozzle", _num(detail.get("rightTemp")),
                              _num(detail.get("rightTargetTemp"))))
    if "platTemp" in detail:
        heaters.append(Heater("bed", tr("Bed"), "bed", _num(detail.get("platTemp")),
                              _num(detail.get("platTargetTemp"))))
    chamber = _num(detail.get("chamberTemp"))
    if chamber is not None and chamber > NO_SENSOR:
        pro = model == "creator5pro"
        heaters.append(Heater("chamber", tr("Chamber"), "chamber", chamber,
                              _num(detail.get("chamberTargetTemp")) if pro else None, settable=pro))
    state.heaters = heaters

    fans = []
    for key, fan_id, label in (("coolingFanSpeed", "part", tr("Part fan")),
                               ("chamberFanSpeed", "chamber", tr("Chamber fan"))):
        speed = _fan_speed(detail.get(key))
        if speed is not None:
            fans.append(Fan(fan_id, label, speed, settable=False))
    state.fans = fans

    station = detail.get("matlStationInfo") if isinstance(detail.get("matlStationInfo"), dict) else {}
    filaments = []
    for slot in station.get("slotInfos") or []:
        if not isinstance(slot, dict):
            continue
        number = int(_num(slot.get("slotId"), 0) or 0)
        if not 1 <= number <= TOOLS:
            continue
        color = str(slot.get("materialColor") or "")
        filaments.append(Filament(slot=str(number - 1), label=tr("Head {n}", n=number),
                                  material=str(slot.get("materialName") or ""),
                                  color=color.upper() if re.fullmatch(r"#[0-9A-Fa-f]{6}", color) else "",
                                  present=bool(slot["hasFilament"]) if "hasFilament" in slot else None))
    state.filaments = filaments

    code = str(detail.get("errorCode") or "").strip()
    state.alerts = [Alert(key=f"ff-{code}", level="critical", text=tr("Error code {code}", code=code),
                          code=code)] if code else []
    state.error = tr("Error code {code}", code=code) if code else ""
    state.message = ""
    state.detection = {}
    state.motion = False
    adjust = _num(detail.get("printSpeedAdjust"))
    state.speed_factor = adjust / 100 if adjust else None
    state.speed_level = speed_level_for(state.speed_factor)
    light = str(detail.get("lightStatus") or "")
    state.light = light == "open" if light in ("open", "close") else None
    state.model = model
    volume, _open = model_info(model)
    state.build_volume = list(volume) if volume else None
    state.nozzle_diameter = _diameter(detail.get("nozzleModel"))
    state.can_list_files = True
    state.can_upload = True


def api_error(code, message: str = "") -> str:
    """User-facing text for a refusal from the printer (HTTP 200 with a code other than 0)."""
    if code in (-2, "-2"):
        return tr("LAN-only mode is off. Switch it on at the printer: Settings → Network → LAN Only.")
    if code in (1, "1"):
        return tr("The printer rejected the serial number or the check code.")
    if code in (2, "2"):
        return tr("The printer is busy.")
    return tr("The printer refused the command ({code}: {message}).", code=code, message=message or "?")


class FlashForgePrinter(PrinterDriver):
    kind = "flashforge"

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        self.model = (cfg.get("model") or "creator5").lower()
        volume, _open = model_info(self.model)
        self.state.model, self.state.build_volume = self.model, list(volume) if volume else None
        self.state.camera = True
        self.base = f"http://{cfg.get('host', '')}:{API_PORT}"
        self._detail: dict = {}
        self._session: aiohttp.ClientSession | None = None

    # --- HTTP -----------------------------------------------------------
    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        return self._session

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()

    async def post(self, path: str, **fields) -> dict:
        """POST with credentials; returns the JSON answer whatever its code (the content type is misspelled)."""
        body = {"serialNumber": self.cfg.get("serial", ""), "checkCode": self.cfg.get("access_code", ""), **fields}
        session = await self._ensure_session()
        async with session.post(self.base + path, json=body) as resp:
            return await self._answer(resp)

    @staticmethod
    async def _answer(resp: aiohttp.ClientResponse) -> dict:
        text = await resp.text()
        if resp.status != 200:
            raise PrinterError(tr("The printer answered with HTTP {status}.", status=resp.status))
        try:
            data = json.loads(text)
        except ValueError:
            raise PrinterError(tr("The printer sent an answer AMPI does not understand.")) from None
        return data if isinstance(data, dict) else {}

    async def call(self, path: str, **fields) -> dict:
        data = await self.post(path, **fields)
        if data.get("code") not in (0, "0"):
            raise PrinterError(api_error(data.get("code"), str(data.get("message") or "")))
        return data

    async def _control(self, cmd: str, **args) -> None:
        # The firmware also confirms commands it does not know, so only supported ones are sent.
        await self.call("/control", payload={"cmd": cmd, "args": args})

    # --- Connection ---------------------------------------------------
    async def run(self) -> None:
        if not (self.cfg.get("host") and self.cfg.get("serial") and self.cfg.get("access_code")):
            missing = [label for key, label in (("host", tr("IP address")), ("serial", tr("Serial number")),
                                                ("access_code", tr("Check code"))) if not self.cfg.get(key)]
            fields = reduce(lambda a, b: tr("{first} and {second}", first=a, second=b), missing)
            self.set_offline(tr("{fields} missing – enter under Settings → Printers", fields=fields))
            await asyncio.sleep(3600)
            return
        try:
            while True:
                try:
                    data = await self.call("/detail")
                except PrinterError as exc:   # reachable, but refused (LAN-only mode off, wrong check code)
                    self.set_offline(str(exc))
                    await asyncio.sleep(30)
                    continue
                detail = data.get("detail")
                self._detail = detail if isinstance(detail, dict) else {}
                self.refresh()
                await asyncio.sleep(2 if self.state.status in ACTIVE or self.state.status == "busy" else 5)
        finally:
            await self.close()

    def refresh(self) -> None:
        if not self._detail:
            return
        map_detail(self.state, self._detail, self.model)
        self.publish()

    # --- Commands -----------------------------------------------------
    async def pause(self) -> None:
        await self._control("jobCtl_cmd", jobID="", action="pause")

    async def resume(self) -> None:
        await self._control("jobCtl_cmd", jobID="", action="continue")

    async def cancel(self) -> None:
        await self._control("jobCtl_cmd", jobID="", action="cancel")

    async def _temperatures(self, nozzles: list[int], platform: int = KEEP, chamber: int = KEEP) -> None:
        await self._control("temperatureCtl_cmd", nozzles=nozzles, platform=platform, chamber=chamber,
                            rightNozzle=KEEP, leftNozzle=KEEP)

    async def set_temperature(self, heater_id: str, target: float) -> None:
        heater, target = check_target(self.state, heater_id, target)
        value = round(target)
        nozzles = [KEEP] * TOOLS
        if heater.kind == "nozzle":
            nozzles[int(heater.id[1:])] = value          # 0 switches a head off
            await self._temperatures(nozzles)
        elif heater.kind == "bed":
            await self._temperatures(nozzles, platform=value or OFF)
        else:
            await self._temperatures(nozzles, chamber=value or OFF)

    async def set_fan(self, fan_id: str, speed: float) -> None:
        raise NotSupported(tr("The fans of this printer cannot be set from AMPI."))

    async def heaters_off(self) -> None:
        await self._temperatures([0] * TOOLS, platform=OFF, chamber=OFF if self.model == "creator5pro" else KEEP)

    async def set_light(self, on: bool) -> None:
        await self._control("lightControl_cmd", status="open" if on else "close")

    async def list_files(self) -> list[dict]:
        names = (await self.call("/gcodeList")).get("gcodeList") or []
        return [{"name": name, "size": None, "modified": None} for name in names if isinstance(name, str)][:300]

    async def upload(self, filename: str, data: bytes) -> None:
        """Stores a file in the printer's file list (/uploadGcode, multipart field gcodeFile) without starting it.

        Never sends a tool mapping here: the printer keeps one from an upload until the next print ends, so it could
        reach an unrelated print. The mapping goes with /printGcode instead (start_print)."""
        if self.state.status in ACTIVE or self.state.status == "busy":
            raise PrinterError(tr("The printer is busy; nothing was sent."))
        form = aiohttp.FormData()
        form.add_field("gcodeFile", data, filename=filename, content_type="application/octet-stream")
        headers = {"serialNumber": self.cfg.get("serial", ""), "checkCode": self.cfg.get("access_code", ""),
                   "fileSize": str(len(data)), "printNow": "false", "levelingBeforePrint": "false",
                   "flowCalibration": "false", "timeLapseVideo": "false"}   # booleans as the strings the printer reads
        session = await self._ensure_session()
        async with session.post(self.base + "/uploadGcode", data=form, headers=headers,
                                timeout=aiohttp.ClientTimeout(total=UPLOAD_TIMEOUT_S)) as resp:
            answer = await self._answer(resp)
        if answer.get("code") not in (0, "0"):
            raise PrinterError(api_error(answer.get("code"), str(answer.get("message") or "")))

    async def start_print(self, filename: str, mappings: list[dict] | None = None, leveling: bool = False) -> None:
        """Starts a file from the printer's list. mappings: one element per filament of the file (toolId = filament
        number − 1, slotId 1–4); without them the printer prints filament 1 from slot 1, filament 2 from slot 2 …
        The printer applies them to .3mf files only."""
        if self.state.status in ACTIVE or self.state.status == "busy":
            raise PrinterError(tr("The printer is already printing."))
        extra = {"materialMappings": mappings} if mappings else {}
        data = await self.post("/printGcode", fileName=filename, levelingBeforePrint=bool(leveling),
                               flowCalibration=False, timeLapseVideo=False, **extra)
        if data.get("code") in (3, "3"):
            raise PrinterError(tr("File “{file}” does not exist on the printer.", file=filename))
        if data.get("code") not in (0, "0"):
            raise PrinterError(api_error(data.get("code"), str(data.get("message") or "")))

    async def snapshot(self) -> tuple[bytes, str] | None:
        url = (self.cfg.get("camera_url") or str(self._detail.get("cameraStreamUrl") or "")
               or f"http://{self.cfg.get('host', '')}:{CAMERA_PORT}/?action=stream")
        return await fetch_snapshot(await self._ensure_session(), url)
