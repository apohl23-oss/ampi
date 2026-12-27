"""Driver for FlashForge printers with the local HTTP API (Creator 5 and Creator 5 Pro, port 8898).

The printer answers only in LAN-only mode and expects its serial number and check code in every request;
there is no session. Klipper runs inside, but the stock firmware keeps Moonraker switched off.

The protocol facts follow the community documentation of firmware 1.9.2 to 1.9.8
(github.com/Parallel-7/flashforge-api-docs). Confirmed on hardware so far: /detail of a Creator 5 Pro with firmware
2.0.0 at rest (tests/fixtures/printers/flashforge-creator5pro.json) and its file list, which names only the 10 most
recently used files (the Creator 5 has no other way to list them), that temperatures can be set, and with firmware
2.0.2 the same /detail while a print heats up. Found on that printer: it confirms printerCtl_cmd's coolingFan but
leaves the part fan off, so AMPI shows the fans only. Sending a file follows OrcaSlicer's request (see UPLOAD_LOCKED)
and is a supervised test for now. Still unconfirmed on a real printer: AMPI's own upload with a head per filament,
Z offset (printerCtl_cmd), switching off after a print (delayClose_cmd), material and colour of a head
(msConfig_cmd) and the preview images (/gcodeThumb, /getThum). The firmware confirms any command, so
every change is read back from /detail and reported when it did not happen. Reports from owners (``ampi diagnose`` or
the page's report button) turn into test fixtures.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
from functools import reduce

import aiohttp

from ..gcode_check import color_distance, model_info, plate_numbers
from ..i18n import N_, tr, tr_marked
from ..model import ACTIVE, SPEED_MODES, Alert, Fan, Filament, Heater, PrinterState, speed_level_for
from .base import NotSupported, PrinterDriver, PrinterError, check_target, fetch_snapshot, url_frames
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
# Sending files has been switched off since a Creator 5 Pro with firmware 2.0.0 offered a file sent through /uploadGcode
# as a firmware update on its display, reporting the status "downloading" (a tester's report, 16 Dec 2026). That request
# followed the community documentation of firmware 1.9.x (Parallel-7 flashforge-api-docs): headers serialNumber,
# checkCode, fileSize, printNow, levelingBeforePrint, then a separate /printGcode. On 26 Dec 2026 a tester sent a sliced
# 3MF from OrcaSlicer to a Creator 5 Pro on firmware 2.0.2, and it started printing. OrcaSlicer's own Creator 5 support
# (src/slic3r/Utils/Flashforge.cpp; its Creator 5 profiles set use_3mf) uses the same /uploadGcode, but sends the 3MF as
# it is, starts it with the upload (printNow) and always adds the headers firstLayerInspection, useMatlStation,
# gcodeToolCnt and materialMappings (the mapping as base64 JSON). AMPI now sends that request, field for field - for now
# only as a supervised test (upload_trial): on a printer with the setting "send_test" and firmware 2.0.2 or later, from
# the send card by a person; never the queue, an AI or an MCP client. UPLOAD_LOCKED False lifts the lock for every
# FlashForge printer (the tests do; and once testers confirm the way).
UPLOAD_LOCKED = True
TRIAL_FIRMWARE = (2, 0, 2)
UPLOAD_LOCK_NOTE = N_("AMPI sends no files to FlashForge printers for now: after a file was sent, a Creator 5 Pro with "
                      "firmware 2.0.0 offered it as a firmware update. With firmware 2.0.2 or later, sending can be "
                      "tested: switch on “Test sending files” in the printer's settings. Until then, send files with "
                      "Flash Studio, OrcaSlicer or on a USB stick; files that are on the printer can still be started "
                      "under Control.")
TRIAL_FIRMWARE_NOTE = N_("AMPI sends no files to this printer: its firmware {version} is older than 2.0.2, the first "
                         "version sending can be tested with. Send files with Flash Studio, OrcaSlicer or on a USB "
                         "stick.")
TRIAL_UNKNOWN_NOTE = N_("AMPI sends no files to this printer: it does not report its firmware version, and sending can "
                        "only be tested from firmware 2.0.2 on.")
TRIAL_NOTE = N_("Test of sending files: watch the printer's display while the file goes out. If it offers the file as "
                "a firmware update, cancel there, do not install it, and please report it.")
MAX_THUMB = 4_000_000
THUMB_CACHE = 30

# What msConfig_cmd stores for a slot (Parallel-7 wiki "Creator-5-Filament-Palette"): a material from this list, written
# exactly, and a colour of the printer's 24-colour palette. Any other colour silently becomes white. A real Creator 5
# Pro reported its slots as #21CC3D, #F82D29, #1B1B1B and #FFFFFF – palette values exactly.
SLOT_MATERIALS = ("PLA", "PETG", "PLA-CF", "PETG-CF", "ABS", "ASA", "SILK", "PET-CF", "PAHT-CF", "S-PAHT", "S-Multi",
                  "PA-CF", "HIPS", "PVA", "TPU-90A", "TPU-95A", "TPU-64D", "PC", "PA", "PC-ABS", "PPS-CF")
SLOT_COLORS = (
    (N_("White"), "#FFFFFF"), (N_("Yellow"), "#FFF245"), (N_("Light green"), "#DEF578"), (N_("Green"), "#21CC3D"),
    (N_("Dark green"), "#167A4B"), (N_("Teal"), "#156682"), (N_("Cyan"), "#24E4A0"), (N_("Light blue"), "#7BD9F0"),
    (N_("Blue"), "#4CAAF8"), (N_("Dark blue"), "#2E54DD"), (N_("Purple"), "#48358C"), (N_("Violet"), "#A341F7"),
    (N_("Magenta"), "#F435F6"), (N_("Pink"), "#D5B4DE"), (N_("Coral"), "#FA6173"), (N_("Red"), "#F82D29"),
    (N_("Brown"), "#805003"), (N_("Orange"), "#F9903B"), (N_("Cream"), "#FCEBD7"), (N_("Tan"), "#D5C5A1"),
    (N_("Dark brown"), "#B17C38"), (N_("Gray"), "#8C8C89"), (N_("Light gray"), "#BEBEBE"), (N_("Black"), "#1B1B1B"),
)
SLOT_COLOR_NAMES = {code: name for name, code in SLOT_COLORS}
READBACK_S = (0.5, 1.0, 2.0)   # changes are read back from /detail: the firmware confirms any command


def slot_material(material: str) -> str:
    """The printer's material for a spool's material ("PLA+" → "PLA"); "" when nothing fits for sure (plain TPU)."""
    text = re.sub(r"[\s_]+", "-", (material or "").strip().upper())
    known = {m.upper(): m for m in SLOT_MATERIALS}
    if text in known:
        return known[text]
    if "SILK" in text:
        return "SILK"
    for base in ("PETG", "PLA", "ABS", "ASA"):       # PLA+, PLA-MATTE, PETG-HF … (fibre blends matched above)
        if text.startswith(base) and "CF" not in text:
            return base
    return ""


def slot_color(color: str) -> str:
    """The palette colour that looks nearest to #RRGGBB; "" for no colour."""
    ranked = [(color_distance(color, code), code) for _name, code in SLOT_COLORS]
    ranked = [(d, code) for d, code in ranked if d is not None]
    return min(ranked)[1] if ranked else ""


HEX_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")


def material_mappings(state: PrinterState, tools: list[dict], chosen: dict | None) -> list[dict]:
    """Filament → slot mapping for a print on a material station, one element per filament the file uses.

    chosen: {filament index (0-based): slot number (1-based)}. A filament left out prints from the head the slicer
    assigned it (filament_map, e.g. Flash Studio puts filament 5 on head 1 of a Creator 5), else from slot index + 1,
    as the printer does without a mapping. toolId is the slicer's filament number − 1 – the T number in the file, even
    beyond the number of heads – and slotId the station slot."""
    chosen = {str(k): v for k, v in (chosen or {}).items()}
    used = {str(int(t["index"])) for t in tools}
    extra = sorted(set(chosen) - used, key=lambda k: int(k) if k.isdigit() else 99)
    if extra:
        raise PrinterError(tr("The file does not use filament {n}.", n=int(extra[0]) + 1 if extra[0].isdigit()
                              else extra[0]))
    slots = {int(f.slot) + 1: f for f in state.filaments if str(f.slot).isdigit()}
    out = []
    for tool in tools:
        index = int(tool["index"])
        own = tool.get("head")
        try:
            slot = int(chosen.get(str(index), (own if isinstance(own, int) and own >= 0 else index) + 1))
        except (TypeError, ValueError):
            raise PrinterError(tr("Choose a head for filament {n}.", n=index + 1)) from None
        filament = slots.get(slot)
        if filament is None:
            raise PrinterError(tr("{name} has no head {slot} for filament {n}.", name=state.name, slot=slot,
                                  n=index + 1))
        if filament.present is False:
            raise PrinterError(tr("Head {slot} of {name} has no filament.", slot=slot, name=state.name))
        slot_color = filament.color if HEX_COLOR.fullmatch(filament.color or "") else "#FFFFFF"
        tool_color = str(tool.get("color") or "")
        out.append({"toolId": index, "slotId": slot, "materialName": tool.get("type") or filament.material or "",
                    "toolMaterialColor": tool_color if HEX_COLOR.fullmatch(tool_color) else slot_color,
                    "slotMaterialColor": slot_color})
    return out


def image_type(data: bytes) -> str:
    """MIME type of a preview image from its first bytes (the printer's own headers are not to be trusted)."""
    for magic, mime in ((b"\x89PNG", "image/png"), (b"\xff\xd8", "image/jpeg"), (b"BM", "image/bmp")):
        if data.startswith(magic):
            return mime
    return ""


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


def firmware_version(text) -> tuple[int, ...] | None:
    """(2, 0, 2) from "2.0.2" (also "V2.0.2" or "2.0.0.205"); None when the printer names none."""
    match = re.search(r"\d+(?:\.\d+)+", str(text or ""))
    return tuple(int(part) for part in match.group().split(".")) if match else None


def upload_rule(state: PrinterState, cfg: dict, detail: dict) -> None:
    """Whether AMPI may send files to this printer (see UPLOAD_LOCKED), and the note that says why not – or, during the
    supervised test, what to watch for."""
    state.upload_trial = False
    if not UPLOAD_LOCKED:
        state.can_upload, state.can_flow_cali, state.upload_note = True, True, ""
        return
    state.can_upload = False
    version = firmware_version(detail.get("firmwareVersion"))
    if not cfg.get("send_test"):
        state.upload_note = tr_marked(UPLOAD_LOCK_NOTE)
    elif version is None:
        state.upload_note = tr_marked(TRIAL_UNKNOWN_NOTE)
    elif version < TRIAL_FIRMWARE:
        state.upload_note = tr_marked(TRIAL_FIRMWARE_NOTE, version=str(detail.get("firmwareVersion")).strip())
    else:
        state.can_upload, state.upload_trial, state.upload_note = True, True, tr_marked(TRIAL_NOTE)
    # The upload's flowCalibration header, which OrcaSlicer offers as a check box too
    state.can_flow_cali = state.can_upload


def map_detail(state: PrinterState, detail: dict, model: str, cfg: dict | None = None) -> None:
    """Maps the "detail" object of POST /detail onto the common model (labels in the current language). cfg: the
    printer's settings (whether sending is being tested); without them sending stays off."""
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
    # Shown only: the printer runs its fans itself (see FlashForgePrinter.set_fan)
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
    # The head printing now: 1-based, 0 = none (also while a head only warms up before the first layer)
    current = int(_num(station.get("currentSlot"), 0) or 0)
    active = tr("Head {n}", n=current) if 1 <= current <= TOOLS else ""
    state.active_tool = active if any(h.label == active for h in heaters) else ""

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
    state.can_speed = True
    z_offset = _num(detail.get("zAxisCompensation"))
    state.z_offset = round(z_offset, 3) if z_offset is not None and abs(z_offset) < 50 else None
    light = str(detail.get("lightStatus") or "")
    state.light = light == "open" if light in ("open", "close") else None
    door = str(detail.get("doorStatus") or "")      # the Creator 5 without "Pro" has no door sensors
    state.door_open = door == "open" if model == "creator5pro" and door in ("open", "close") else None
    auto_off, minutes = str(detail.get("autoShutdown") or ""), _num(detail.get("autoShutdownTime"), 0.0) or 0.0
    state.auto_off = {"on": auto_off == "open", "minutes": int(minutes)} if auto_off in ("open", "close") else None
    # Counters without units in the documentation. Two reports of a Creator 5 Pro settle them: across a print of 865 s
    # the time went from 4784 to 4798 (minutes) and the filament from 602.28 to 603.04 (metres)
    filament, minutes_total = _num(detail.get("cumulativeFilament")), _num(detail.get("cumulativePrintTime"))
    state.totals = {"filament_m": round(filament, 1), "print_h": round(minutes_total / 60, 1)} \
        if filament is not None and minutes_total is not None and filament >= 0 and minutes_total >= 0 else None
    free = _num(detail.get("remainingDiskSpace"))     # GB; there is no delete command over the LAN interface
    state.disk_free_gb = round(free, 2) if free is not None and free >= 0 else None
    state.model = model
    volume, _open = model_info(model)
    state.build_volume = list(volume) if volume else None
    state.nozzle_diameter = _diameter(detail.get("nozzleModel"))
    state.can_list_files = True
    upload_rule(state, cfg or {}, detail)
    state.can_thumbnail = True
    state.can_set_slots = True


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
        self._thumbs: dict[str, tuple[bytes, str]] = {}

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
        map_detail(self.state, self._detail, self.model, self.cfg)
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

    async def _refresh_detail(self) -> None:
        detail = (await self.call("/detail")).get("detail")
        self._detail = detail if isinstance(detail, dict) else {}
        self.refresh()

    async def _read_back(self, applied, refused) -> None:
        """The firmware confirms every command, even one it does not carry out, so only what /detail shows afterwards
        counts. applied() tells whether the state shows the change; refused() is the message if it never does."""
        for pause in READBACK_S:
            await asyncio.sleep(pause)
            await self._refresh_detail()
            if applied():
                return
        raise PrinterError(refused())

    async def _printer_ctl(self, *, speed: int = KEEP, z_offset: float = float(KEEP)) -> None:
        # Every field goes out every time: the firmware reads a missing or 0 field as a new value (-200 = unchanged)
        await self._control("printerCtl_cmd", zAxisCompensation=z_offset, speed=speed, chamberFan=KEEP, coolingFan=KEEP)

    async def set_fan(self, fan_id: str, speed: float) -> None:
        # A Creator 5 Pro (firmware 2.0.0) confirms printerCtl_cmd's coolingFan but leaves the fan off, and a print file
        # sets it itself all along (Flash Studio: M106 S255 on every layer) – so AMPI only shows the fans.
        raise NotSupported(tr("The Creator 5 runs its fans itself: it confirms a fan command over the network but "
                              "does not carry it out."))

    async def set_speed(self, level: int) -> None:
        percent = SPEED_MODES[level][1]
        before = self.state.speed_factor
        await self._printer_ctl(speed=percent)
        now = lambda: self.state.speed_factor                                    # noqa: E731
        await self._read_back(  # a printer that caps the speed still counts: it changed
            lambda: now() is not None and (round(now() * 100) == percent or now() != before),
            lambda: tr("The printer accepted the command, but still reports a speed of {value}. This firmware may "
                       "not support it.", value=f"{round(now() * 100)} %" if now() else "–"))

    async def set_z_offset(self, offset: float) -> None:
        # The value replaces the last one; 0 itself is sent as -100, which the firmware reads as "back to 0.0"
        await self._printer_ctl(z_offset=round(offset, 3) if offset else float(OFF))
        await self._read_back(
            lambda: self.state.z_offset is not None and abs(self.state.z_offset - offset) < 0.005,
            lambda: tr("The printer accepted the command, but still reports a Z offset of {value} mm. This firmware "
                       "may not support it.", value="?" if self.state.z_offset is None else f"{self.state.z_offset:+.2f}"))

    async def set_auto_off(self, on: bool, minutes: int) -> None:
        await self._control("delayClose_cmd", automaticShutdown="open" if on else "close",
                            shutdownAfterTime=int(minutes) if on else 0)
        await self._read_back(
            lambda: bool(self.state.auto_off) and self.state.auto_off["on"] == on
            and (not on or self.state.auto_off["minutes"] == minutes),
            lambda: tr("The printer accepted the command, but its switch-off setting did not change. This firmware may "
                       "not support it."))

    async def heaters_off(self) -> None:
        await self._temperatures([0] * TOOLS, platform=OFF, chamber=OFF if self.model == "creator5pro" else KEEP)

    async def set_light(self, on: bool) -> None:
        await self._control("lightControl_cmd", status="open" if on else "close")

    async def clear_plate(self) -> None:
        # After a finished print the firmware asks on its display whether the plate is clear and takes no new job
        # until somebody answers; stateCtrl_cmd setClearPlatform answers it (Parallel-7 docs). A Creator 5 Pro
        # tester had to confirm on the display while AMPI only noted it, so only the status afterwards counts.
        if self.state.status != "complete":
            return
        await self._control("stateCtrl_cmd", action="setClearPlatform")
        await self._read_back(
            lambda: self.state.status != "complete",
            lambda: tr("The printer did not take the confirmation. Confirm the clear plate on its display, then "
                       "here again."))

    # --- Filament of a head (msConfig_cmd) --------------------------------
    def slot_options(self) -> dict:
        return {"materials": list(SLOT_MATERIALS),
                "colors": [{"name": tr_marked(name), "hex": code} for name, code in SLOT_COLORS]}

    def slot_suggestion(self, material: str, color: str) -> tuple[str, str]:
        return slot_material(material), slot_color(color)

    def check_slot(self, slot: str, material: str, color: str) -> tuple[str, str, str, str]:
        filament = next((f for f in self.state.filaments if f.slot == str(slot)), None)
        if filament is None:
            raise PrinterError(tr("{name} has no slot “{slot}”.", name=self.state.name, slot=slot))
        if material not in SLOT_MATERIALS:
            raise PrinterError(tr("The printer only knows these materials: {materials}",
                                  materials=", ".join(SLOT_MATERIALS)))
        color = str(color or "").upper()
        if color not in SLOT_COLOR_NAMES:
            raise PrinterError(tr("Choose one of the printer's {n} colours; it would store any other as white.",
                                  n=len(SLOT_COLORS)))
        return filament.label, material, color, tr_marked(SLOT_COLOR_NAMES[color])

    async def set_slot(self, slot: str, material: str, color: str) -> None:
        label, material, color, _name = self.check_slot(slot, material, color)
        if self.state.status in ACTIVE or self.state.status == "busy":
            raise PrinterError(tr("The printer is busy."))
        await self._control("msConfig_cmd", slot=int(slot) + 1, mt=material, rgb=color)
        now = lambda: next((f for f in self.state.filaments if f.slot == str(slot)), None)    # noqa: E731
        await self._read_back(
            lambda: now() is not None and now().material == material and now().color == color,
            lambda: tr("The printer accepted the command, but {slot} still shows {material} {color}. This firmware may "
                       "not support it.", slot=label, material=getattr(now(), "material", "") or "?",
                       color=getattr(now(), "color", "") or ""))

    # --- Preview images -----------------------------------------------------
    async def thumbnail(self, filename: str = "") -> tuple[bytes, str] | None:
        """Preview from /gcodeThumb (a file of the list) or /getThum (the running print), kept per file name."""
        if not filename and (self.state.status not in ACTIVE or not self.state.filename):
            return None
        key = filename or "\0" + self.state.filename
        if key in self._thumbs:
            return self._thumbs[key]
        if filename:
            data = await self.post("/gcodeThumb", fileName=filename)
            text = str(data.get("imageData") or "") if data.get("code") in (0, "0") else ""
            try:
                raw = base64.b64decode(text.split(",", 1)[1] if text.startswith("data:") else text)
            except (binascii.Error, ValueError):
                raw = b""
        else:
            session = await self._ensure_session()
            async with session.get(self.base + "/getThum") as resp:
                raw = await resp.content.read(MAX_THUMB + 1) if resp.status == 200 else b""
        mime = image_type(raw)
        if not mime or len(raw) > MAX_THUMB:
            return None
        while len(self._thumbs) >= THUMB_CACHE:
            self._thumbs.pop(next(iter(self._thumbs)))
        self._thumbs[key] = (raw, mime)
        return raw, mime

    async def list_files(self) -> list[dict]:
        names = (await self.call("/gcodeList")).get("gcodeList") or []
        return [{"name": name, "size": None, "modified": None} for name in names if isinstance(name, str)][:300]

    # The upload request itself starts the print (printNow with the mapping), as OrcaSlicer does
    starts_with_upload = True

    async def upload(self, filename: str, data: bytes) -> None:
        """Stores a file in the printer's file list without starting it."""
        await self._send(filename, data, start=False)

    async def upload_and_start(self, filename: str, data: bytes, mappings: list[dict] | None = None,
                               leveling: bool = False, plate: int | None = None, flow_cali: bool = False) -> None:
        """Sends a file and starts it with the filament → slot mapping in the same request."""
        await self._send(filename, data, start=True, mappings=mappings, leveling=leveling, flow_cali=flow_cali)

    async def _send(self, filename: str, data: bytes, *, start: bool, mappings: list[dict] | None = None,
                    leveling: bool = False, flow_cali: bool = False) -> None:
        """POST /uploadGcode as OrcaSlicer's Creator 5 support sends it, which a Creator 5 Pro with firmware 2.0.2
        printed (see UPLOAD_LOCKED): multipart field gcodeFile, every option as a header (booleans as "true"/"false"),
        the mapping as base64 of its JSON. A mapping goes only with a start: the printer keeps one from an upload until
        the next print ends, so it could reach an unrelated print."""
        if not self.state.can_upload:            # whoever calls: nothing goes out while sending is switched off
            raise NotSupported(self.state.upload_note or tr("AMPI cannot send files to this printer yet."))
        if self.state.status in ACTIVE or self.state.status == "busy":
            raise PrinterError(tr("The printer is busy; nothing was sent."))
        mapped = list(mappings or []) if start else []
        table = json.dumps(mapped, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        form = aiohttp.FormData()
        form.add_field("gcodeFile", data, filename=filename, content_type="application/octet-stream")
        headers = {"serialNumber": self.cfg.get("serial", ""), "checkCode": self.cfg.get("access_code", ""),
                   "fileSize": str(len(data)), "printNow": "true" if start else "false",
                   "levelingBeforePrint": "true" if start and leveling else "false",
                   "flowCalibration": "true" if start and flow_cali else "false",
                   "firstLayerInspection": "false", "timeLapseVideo": "false",
                   "useMatlStation": "true" if mapped else "false", "gcodeToolCnt": str(len(mapped)),
                   "materialMappings": base64.b64encode(table.encode()).decode()}
        session = await self._ensure_session()
        async with session.post(self.base + "/uploadGcode", data=form, headers=headers,
                                timeout=aiohttp.ClientTimeout(total=UPLOAD_TIMEOUT_S)) as resp:
            answer = await self._answer(resp)
        if answer.get("code") not in (0, "0"):
            raise PrinterError(api_error(answer.get("code"), str(answer.get("message") or "")))
        self._thumbs.pop(filename, None)          # a file of the same name was replaced

    def stored_file(self, filename: str, data: bytes, plate: int | None = None) -> tuple[str, bytes]:
        """The file goes out as it is, a sliced 3MF too: OrcaSlicer sends a Creator 5 its .gcode.3mf unchanged, and a
        Creator 5 Pro with firmware 2.0.2 printed it. The request cannot name a plate, so a 3MF with several sliced
        plates is refused rather than leaving the choice to the printer."""
        if len(plate_numbers(data)) > 1:
            raise PrinterError(tr("This 3MF holds several sliced plates, and the printer cannot be told which one to "
                                  "print. Export the plate on its own (in OrcaSlicer: “Export plate sliced file”)."))
        return filename, data

    def filament_mapping(self, tools: list[dict], chosen: dict | None) -> tuple[list[dict], list[str]]:
        mappings = material_mappings(self.state, tools, chosen)
        labels = {int(f.slot) + 1: f.label for f in self.state.filaments if str(f.slot).isdigit()}
        return mappings, [tr("filament {n} → {slot}", n=m["toolId"] + 1, slot=labels.get(m["slotId"], m["slotId"]))
                          for m in mappings]

    async def start_print(self, filename: str, mappings: list[dict] | None = None, leveling: bool = False,
                          plate: int | None = None, flow_cali: bool = False) -> None:
        """Starts a file from the printer's list (a file AMPI sends starts with its upload, upload_and_start).
        mappings: one element per filament of the file (toolId = filament number − 1, slotId 1–4); without them the
        printer prints filament 1 from slot 1, filament 2 from slot 2 … The community documentation of firmware 1.9.x
        names them for .3mf files; not yet seen on a printer whether firmware 2.0.x applies them here."""
        if self.state.status in ACTIVE or self.state.status == "busy":
            raise PrinterError(tr("The printer is already printing."))
        extra = {"materialMappings": mappings} if mappings else {}
        data = await self.post("/printGcode", fileName=filename, levelingBeforePrint=bool(leveling),
                               flowCalibration=bool(flow_cali), timeLapseVideo=False, **extra)
        if data.get("code") in (3, "3"):
            raise PrinterError(tr("File “{file}” does not exist on the printer.", file=filename))
        if data.get("code") not in (0, "0"):
            raise PrinterError(api_error(data.get("code"), str(data.get("message") or "")))

    def _camera_address(self) -> str:
        return (self.cfg.get("camera_url") or str(self._detail.get("cameraStreamUrl") or "")
                or f"http://{self.cfg.get('host', '')}:{CAMERA_PORT}/?action=stream")

    async def snapshot(self) -> tuple[bytes, str] | None:
        return await fetch_snapshot(await self._ensure_session(), self._camera_address())

    async def frames(self, fps: float):
        # The 8080 server serves one client at a time: the live view holds that one connection.
        async for frame in url_frames(await self._ensure_session(), self._camera_address(), fps):
            yield frame
