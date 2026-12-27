"""FlashForge Creator 5 / 5 Pro: mapping of /detail and the requests AMPI sends to a simulated printer.

The sample follows the community documentation of firmware 1.9.2–1.9.8 (Parallel-7/flashforge-api-docs). It is
not a recorded report: once an owner sends ``ampi diagnose``, a real fixture joins tests/fixtures/printers.
"""

import asyncio
import base64
import json
import re

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ampi.config import normalize_printer
from ampi.diagnose import capture_flashforge, dumps, replay, report_from_flashforge, summarize
from ampi.gcode_check import analyze, model_info, model_key
from ampi.model import PrinterState
from ampi.printers import create_driver, flashforge
from ampi.printers.base import NotSupported, PrinterError
from ampi.printers.flashforge import FlashForgePrinter, first_jpeg, map_detail, model_from_pid

SERIAL, CODE = "SNTEST0001", "0a1b2c3d"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
BMP = b"BM" + b"\x00" * 60
# The headers of /uploadGcode as OrcaSlicer's Creator 5 support sends them (src/slic3r/Utils/Flashforge.cpp)
UPLOAD_HEADERS = ("serialNumber", "checkCode", "fileSize", "printNow", "levelingBeforePrint", "flowCalibration",
                  "firstLayerInspection", "timeLapseVideo", "useMatlStation", "gcodeToolCnt", "materialMappings")
NO_MAPPING = base64.b64encode(b"[]").decode()          # "W10=": what goes out without a start or a material station


def mapping_of(upload: dict) -> list[dict]:
    """The filament → slot mapping an upload carried (base64 of its JSON)."""
    return json.loads(base64.b64decode(upload["headers"]["materialMappings"]))


def c5_detail(**overrides):
    """/detail of an idle Creator 5 Pro as documented (four heads, chamber, material station)."""
    detail = {
        "pid": "29", "name": "Creator 5 Pro", "model": "Creator 5 Pro", "firmwareVersion": "1.9.8",
        "ipAddr": "192.168.1.50", "macAddr": "00:11:22:33:44:55", "location": "Group A",
        "status": "ready", "printFileName": "", "printProgress": 0.0, "printDuration": 0, "estimatedTime": 0.0,
        "printLayer": 0, "targetPrintLayer": 0, "nozzleCnt": 4,
        "nozzleTemps": [25.0, 24.5, 26.0, 25.5], "nozzleTargetTemps": [0, 0, 0, 0], "rightTemp": 0, "leftTemp": 0,
        "platTemp": 23.0, "platTargetTemp": 0, "chamberTemp": 24.0, "chamberTargetTemp": 0,
        "coolingFanSpeed": 0, "chamberFanSpeed": 100, "printSpeedAdjust": 100, "lightStatus": "open",
        "zAxisCompensation": 0.0, "doorStatus": "close", "autoShutdown": "close", "autoShutdownTime": 0,
        "cumulativeFilament": 602.281982421875, "cumulativePrintTime": 4784,
        "errorCode": "", "nozzleModel": "0.4mm", "cameraStreamUrl": "http://192.168.1.50:8080/?action=stream",
        "printFileThumbUrl": "", "flashRegisterCode": "ABCDEFGH", "polarRegisterCode": "IJKLMNOP",
        "matlStationInfo": {
            "slotCnt": 4, "currentSlot": 0, "currentLoadSlot": 0, "stateAction": 0, "stateStep": 0,
            "slotInfos": [
                {"slotId": 1, "hasFilament": True, "materialName": "PLA", "materialColor": "#4caaf8"},
                {"slotId": 2, "hasFilament": True, "materialName": "PETG", "materialColor": "#FFFFFF"},
                {"slotId": 3, "hasFilament": False, "materialName": "", "materialColor": ""},
                {"slotId": 4, "hasFilament": True, "materialName": "PLA", "materialColor": "#000000"},
            ]},
    }
    detail.update(overrides)
    return detail


def mapped(detail, model="creator5pro"):
    state = PrinterState("c5", "C5", "flashforge")
    map_detail(state, detail, model)
    return state


# --- Mapping ------------------------------------------------------------
def test_idle_creator5_pro():
    s = mapped(c5_detail())
    assert s.status == "standby" and s.model == "creator5pro" and s.build_volume == [256, 256, 256]
    assert [(h.id, h.label, h.kind, h.settable) for h in s.heaters] == [
        ("T0", "Kopf 1", "nozzle", True), ("T1", "Kopf 2", "nozzle", True), ("T2", "Kopf 3", "nozzle", True),
        ("T3", "Kopf 4", "nozzle", True), ("bed", "Bett", "bed", True), ("chamber", "Kammer", "chamber", True)]
    assert [(f.slot, f.label, f.material, f.color, f.present) for f in s.filaments] == [
        ("0", "Kopf 1", "PLA", "#4CAAF8", True), ("1", "Kopf 2", "PETG", "#FFFFFF", True),
        ("2", "Kopf 3", "", "", False), ("3", "Kopf 4", "PLA", "#000000", True)]
    # the printer runs its fans itself: shown, not settable
    assert [(f.id, f.speed, f.settable) for f in s.fans] == [("part", 0.0, False), ("chamber", 1.0, False)]
    assert s.light is True and s.motion is False and s.nozzle_diameter == 0.4 and s.speed_level == 2
    assert s.progress is None and s.alerts == []
    assert s.can_speed and s.can_thumbnail and s.can_set_slots and s.z_offset == 0.0
    assert s.door_open is False and s.auto_off == {"on": False, "minutes": 0}
    assert s.totals == {"filament_m": 602.3, "print_h": 79.7}         # metres and minutes, see map_detail


def test_door_offset_and_switch_off():
    s = mapped(c5_detail(doorStatus="open", zAxisCompensation=-0.05, autoShutdown="open", autoShutdownTime=30))
    assert s.door_open is True and s.z_offset == -0.05 and s.auto_off == {"on": True, "minutes": 30}
    base = mapped(c5_detail(pid="28", doorStatus="open", chamberTemp=-108))
    assert base.door_open is None                                     # no door sensors: the value means nothing
    bare = mapped({k: v for k, v in c5_detail().items()
                   if k not in ("zAxisCompensation", "autoShutdown", "cumulativeFilament", "doorStatus")})
    assert bare.z_offset is None and bare.auto_off is None and bare.totals is None and bare.door_open is None


def test_creator5_without_chamber_sensor():
    s = mapped(c5_detail(pid="28", chamberTemp=-108, chamberTargetTemp=0), model="creator5pro")
    assert s.model == "creator5"            # the product ID wins over the configured model
    assert "chamber" not in [h.id for h in s.heaters]


def test_product_ids():
    assert model_from_pid("29") == "creator5pro" and model_from_pid(41) == "creator5pro"
    assert model_from_pid("28") == "creator5" and model_from_pid("x") == "" and model_from_pid(None) == ""


def test_print_job_states():
    job = {"printFileName": "anchor.3mf", "printDuration": 600, "printProgress": 0.45, "estimatedTime": 1800,
           "printLayer": 50, "targetPrintLayer": 100}
    s = mapped(c5_detail(status="printing", **job))
    assert (s.status, s.progress, s.remaining_s, s.elapsed_s, s.layer, s.total_layers) == \
        ("printing", 0.45, 1800, 600, 50, 100)
    assert s.filename == "anchor.3mf"
    # Heating for a tool change during a job must not look like a new print start
    assert mapped(c5_detail(status="heating", **job)).status == "printing"
    assert mapped(c5_detail(status="heating")).status == "busy"
    assert mapped(c5_detail(status="sending")).status == "busy"          # unknown or transient → busy
    assert mapped(c5_detail(status="pause", **job)).status == "paused"
    done = mapped(c5_detail(status="completed", **job))
    assert (done.status, done.progress, done.remaining_s, done.elapsed_s) == ("complete", 1.0, 0.0, 600)
    assert mapped(c5_detail(status="cancel", **job)).status == "cancelled"


def test_the_printing_head_is_the_active_tool():
    def station(current):
        return {**c5_detail()["matlStationInfo"], "currentSlot": current}
    # Seen on a Creator 5 Pro: only head 3 heated to print temperature, the station named slot 3
    s = mapped(c5_detail(status="printing", nozzleTargetTemps=[0, 0, 240, 0], matlStationInfo=station(3)))
    assert s.active_tool == "Kopf 3" and summarize(s)["active_head"] == "T2"
    # Before the first layer (head 4 only warming to 140 °C) and when idle the station names none
    assert mapped(c5_detail(status="printing", matlStationInfo=station(0))).active_tool == ""
    assert mapped(c5_detail(matlStationInfo=station(7))).active_tool == ""        # no such head
    assert mapped({k: v for k, v in c5_detail().items() if k != "matlStationInfo"}).active_tool == ""


def test_error_code_becomes_alert():
    s = mapped(c5_detail(status="error", errorCode="E0162"))
    assert s.status == "error"
    assert [(a.key, a.level, a.code) for a in s.alerts] == [("ff-E0162", "critical", "E0162")]
    assert s.error == "Fehlercode E0162"


def test_first_jpeg_from_mjpeg_stream():
    frame = b"\xff\xd8JFIF-data\xff\xd9"
    stream = b"--boundarydonotcross\r\nContent-Type: image/jpeg\r\nContent-Length: 15\r\n\r\n" + frame + b"\r\n--b"
    assert first_jpeg(stream) == frame
    assert first_jpeg(stream[:60]) is None and first_jpeg(b"no image") is None


# --- Configuration and G-code check -----------------------------------
def test_config_and_driver():
    cfg = normalize_printer({"type": "flashforge", "name": "C5", "host": " 192.168.1.50 ", "serial": " SN1 ",
                             "access_code": CODE, "model": "Creator5Pro"}, set())
    assert {k: cfg[k] for k in ("type", "host", "serial", "access_code", "model")} == \
        {"type": "flashforge", "host": "192.168.1.50", "serial": "SN1", "access_code": CODE, "model": "creator5pro"}
    assert normalize_printer({"type": "flashforge", "model": "adventurer5m"}, set())["model"] == "creator5"
    assert isinstance(create_driver(cfg, lambda s: None), FlashForgePrinter)
    assert cfg["send_test"] is False                                  # testing the sending is switched on by hand
    assert normalize_printer({"type": "flashforge", "send_test": 1}, set())["send_test"] is True


def test_gcode_check_knows_the_creator5():
    assert model_key("Flashforge Creator 5 Pro 0.4 Nozzle") == "creator5pro"
    assert model_key("Flashforge Creator 5 0.4 nozzle") == "creator5"
    assert model_info("creator5") == ((256, 256, 256), True) and model_info("creator5pro")[1] is False
    body = ("; printer_model = Bambu Lab A1 mini\n; filament_type = PLA\nG90\nM83\n;LAYER_CHANGE\nG1 Z0.2\n"
            "M620 S0A\nG1 X10 Y10 E5 F3000\n")
    target = {"name": "C5", "kind": "flashforge", "model": "creator5pro", "volume": [256, 256, 256], "nozzles": 4}
    codes = {f["code"] for f in analyze(body.encode(), "a1.gcode", target)["findings"]}
    assert {"wrong_printer", "bambu_gcode"} <= codes


# --- Requests against a simulated printer ------------------------------
class FakeCreator5:
    """Answers like the stock firmware: HTTP 200 with a code, misspelled content type, no session."""

    def __init__(self, lan=True):
        self.lan = lan
        self.detail = c5_detail()
        self.files = ["anchor knauf 3.3mf", "cube.gcode"]
        self.files_reply: dict | None = None      # a different answer to /gcodeList (e.g. a refusal)
        self.requests: list[tuple[str, dict]] = []
        self.uploads: list[dict] = []
        self.ignored: set[str] = set()            # commands this firmware confirms but does nothing with
        self.on_upload = None                     # called while an upload arrives (e.g. an emergency stop meanwhile)
        self.thumbs = {"cube.gcode": base64.b64encode(PNG).decode()}
        self.app = web.Application(client_max_size=64 * 1024 * 1024)
        for path in ("/detail", "/control", "/gcodeList", "/printGcode", "/gcodeThumb"):
            self.app.router.add_post(path, self.handle)
        self.app.router.add_post("/uploadGcode", self.upload)
        self.app.router.add_get("/getThum", self.print_thumb)

    async def print_thumb(self, request: web.Request) -> web.Response:
        """BMP of the running print; no credentials needed, a JSON refusal while idle."""
        self.requests.append((request.path, {}))
        if self.detail["status"] != "printing":
            return self.reply({"code": 1, "message": "no print"})
        return web.Response(body=BMP, headers={"Content-Type": "image/bmp"})

    def apply(self, payload: dict) -> None:
        """What the firmware does with a command; an ignored one is confirmed all the same."""
        cmd, args = payload.get("cmd"), payload.get("args") or {}
        if cmd in self.ignored:
            return
        if cmd == "msConfig_cmd":
            slot = self.detail["matlStationInfo"]["slotInfos"][args["slot"] - 1]
            slot.update(materialName=args["mt"], materialColor=args["rgb"].lower(), hasFilament=True)
        elif cmd == "printerCtl_cmd":
            for field, key in (("coolingFan", "coolingFanSpeed"), ("speed", "printSpeedAdjust")):
                if args[field] != -200:
                    self.detail[key] = args[field]
            if args["zAxisCompensation"] != -200:
                self.detail["zAxisCompensation"] = 0.0 if args["zAxisCompensation"] == -100 else args["zAxisCompensation"]
        elif cmd == "delayClose_cmd":
            self.detail.update(autoShutdown=args["automaticShutdown"], autoShutdownTime=args["shutdownAfterTime"])
        elif cmd == "stateCtrl_cmd" and args.get("action") == "setClearPlatform" and self.detail["status"] == "completed":
            self.detail["status"] = "ready"            # the display stops asking whether the plate is clear

    async def upload(self, request: web.Request) -> web.Response:
        """multipart field gcodeFile, credentials and options as headers (booleans as "true"/"false")."""
        headers = {k: request.headers.get(k) for k in UPLOAD_HEADERS}
        part = await (await request.multipart()).next()
        data = await part.read()
        if self.on_upload is not None:
            self.on_upload()
        self.uploads.append({"field": part.name, "filename": part.filename, "size": len(data), "headers": headers,
                             "data": data})
        if headers["serialNumber"] != SERIAL or headers["checkCode"] != CODE:
            return self.reply({"code": 1, "message": "SN is different"})
        if self.detail["status"] != "ready":
            return self.reply({"code": 2, "message": "Printer is Busy."})
        self.files.append(part.filename)
        return self.reply({"code": 0, "message": "Success"})

    @staticmethod
    def reply(data: dict) -> web.Response:
        return web.Response(body=json.dumps(data).encode(), headers={"Content-Type": "appliation/json"})

    async def handle(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.requests.append((request.path, body))
        if not self.lan:
            return self.reply({"code": -2, "message": "Lan mode error"})
        if body.get("serialNumber") != SERIAL:
            return self.reply({"code": 1, "message": "SN is different"})
        if body.get("checkCode") != CODE:
            return self.reply({"code": 1, "message": "Access code is different"})
        if request.path == "/detail":
            return self.reply({"code": 0, "message": "Success", "detail": self.detail})
        if request.path == "/gcodeList":
            return self.reply(self.files_reply or {"code": 0, "message": "Success", "gcodeList": self.files})
        if request.path == "/printGcode" and body.get("fileName") not in self.files:
            return self.reply({"code": 3, "message": "File does not exist."})
        if request.path == "/gcodeThumb":
            image = self.thumbs.get(body.get("fileName"))
            return self.reply({"code": 0, "message": "Success", "imageData": image} if image
                              else {"code": 3, "message": "File does not exist."})
        if request.path == "/control":
            self.apply(body.get("payload") or {})
        return self.reply({"code": 0, "message": "Success"})

    def control(self) -> list[dict]:
        return [body["payload"] for path, body in self.requests if path == "/control"]


def with_printer(fake: FakeCreator5, scenario, **cfg):
    async def main():
        server = TestServer(fake.app)
        await server.start_server()
        printer = FlashForgePrinter({"id": "c5", "name": "C5", "type": "flashforge", "host": "127.0.0.1",
                                     "serial": SERIAL, "access_code": CODE, "model": "creator5pro", **cfg},
                                    lambda s: None)
        printer.base = str(server.make_url("")).rstrip("/")
        try:
            printer._detail = (await printer.call("/detail"))["detail"]
            printer.refresh()
            return await scenario(printer)
        finally:
            await printer.close()
            await server.close()
    return asyncio.run(main())


def test_commands_send_documented_payloads():
    fake = FakeCreator5()

    async def scenario(p):
        await p.pause()
        await p.resume()
        await p.cancel()
        await p.set_temperature("T2", 220)
        await p.set_temperature("Bett", 0)
        await p.set_temperature("chamber", 45)
        await p.set_light(False)
        await p.heaters_off()
    with_printer(fake, scenario)
    keep = [-200] * 4
    assert fake.control() == [
        {"cmd": "jobCtl_cmd", "args": {"jobID": "", "action": "pause"}},
        {"cmd": "jobCtl_cmd", "args": {"jobID": "", "action": "continue"}},
        {"cmd": "jobCtl_cmd", "args": {"jobID": "", "action": "cancel"}},
        {"cmd": "temperatureCtl_cmd", "args": {"nozzles": [-200, -200, 220, -200], "platform": -200, "chamber": -200,
                                                "rightNozzle": -200, "leftNozzle": -200}},
        {"cmd": "temperatureCtl_cmd", "args": {"nozzles": keep, "platform": -100, "chamber": -200,
                                                "rightNozzle": -200, "leftNozzle": -200}},
        {"cmd": "temperatureCtl_cmd", "args": {"nozzles": keep, "platform": -200, "chamber": 45,
                                                "rightNozzle": -200, "leftNozzle": -200}},
        {"cmd": "lightControl_cmd", "args": {"status": "close"}},
        {"cmd": "temperatureCtl_cmd", "args": {"nozzles": [0, 0, 0, 0], "platform": -100, "chamber": -100,
                                                "rightNozzle": -200, "leftNozzle": -200}},
    ]
    assert all(body["serialNumber"] == SERIAL and body["checkCode"] == CODE for _, body in fake.requests)


def test_files_and_print_start():
    fake = FakeCreator5()

    async def scenario(p):
        files = await p.list_files()
        await p.start_print("cube.gcode")
        try:
            await p.start_print("missing.3mf")
        except PrinterError as exc:
            return files, str(exc)
    files, error = with_printer(fake, scenario)
    assert [f["name"] for f in files] == ["anchor knauf 3.3mf", "cube.gcode"]
    started = [body for path, body in fake.requests if path == "/printGcode"][0]
    assert {k: v for k, v in started.items() if k not in ("serialNumber", "checkCode")} == {
        "fileName": "cube.gcode", "levelingBeforePrint": False, "flowCalibration": False, "timeLapseVideo": False}
    assert error == "Datei „missing.3mf“ gibt es auf dem Drucker nicht."


def test_refusals_are_explained():
    fake = FakeCreator5()

    async def refused(p):
        p.cfg["access_code"] = "ffffffff"         # e.g. renewed on the printer, old code still in AMPI
        try:
            await p.call("/detail")
        except PrinterError as exc:
            p.cfg["access_code"] = CODE
            fake.lan = False                        # switched back to cloud mode
            try:
                await p.call("/detail")
            except PrinterError as exc2:
                return str(exc), str(exc2)
    wrong_code, lan_off = with_printer(fake, refused)
    assert wrong_code == "Der Drucker hat die Seriennummer oder den Prüfcode abgelehnt."
    assert lan_off == "Der Nur-LAN-Modus ist aus. Am Drucker einschalten: Einstellungen → Netzwerk → Nur LAN."


def test_no_print_start_while_busy_and_fans_only_shown():
    # A real Creator 5 Pro (firmware 2.0.0) confirmed printerCtl_cmd's coolingFan at 50 % and left the fan off
    fake = FakeCreator5()
    fake.detail = c5_detail(status="printing", printFileName="anchor.3mf", printDuration=60)

    async def scenario(p):
        errors = []
        for call in (lambda: p.start_print("cube.gcode"), lambda: p.set_fan("part", 0.5)):
            try:
                await call()
            except PrinterError as exc:
                errors.append((type(exc), str(exc)))
        return errors
    assert with_printer(fake, scenario) == [
        (PrinterError, "Der Drucker druckt bereits."),
        (NotSupported, "Der Creator 5 regelt seine Lüfter selbst: Er bestätigt einen Lüfterbefehl über das Netz, "
                       "führt ihn aber nicht aus.")]
    assert not [path for path, _ in fake.requests if path in ("/printGcode", "/control")]
    assert [(f.id, f.settable) for f in mapped(fake.detail).fans] == [("part", False), ("chamber", False)]


def test_changes_the_printer_only_confirms_are_reported(monkeypatch):
    monkeypatch.setattr("ampi.printers.flashforge.READBACK_S", (0, 0))
    fake = FakeCreator5()
    fake.ignored |= {"printerCtl_cmd", "delayClose_cmd"}      # confirmed with code 0, carried out never

    async def scenario(p):
        errors = []
        for call in (lambda: p.set_speed(3), lambda: p.set_z_offset(0.05), lambda: p.set_auto_off(True, 30)):
            with pytest.raises(PrinterError) as info:
                await call()
            errors.append(str(info.value))
        return errors
    assert with_printer(fake, scenario) == [
        "Der Drucker hat den Befehl angenommen, meldet aber weiter eine Geschwindigkeit von 100 %. Diese Firmware "
        "unterstützt ihn vermutlich nicht.",
        "Der Drucker hat den Befehl angenommen, meldet aber weiter einen Z-Offset von +0.00 mm. Diese Firmware "
        "unterstützt ihn vermutlich nicht.",
        "Der Drucker hat den Befehl angenommen, seine Abschalt-Einstellung hat sich aber nicht geändert. Diese "
        "Firmware unterstützt ihn vermutlich nicht."]


def test_speed_offset_and_switch_off_send_every_field(monkeypatch):
    monkeypatch.setattr("ampi.printers.flashforge.READBACK_S", (0,))
    fake = FakeCreator5()

    async def scenario(p):
        await p.set_speed(3)
        await p.set_z_offset(0.05)
        await p.set_z_offset(0)
        await p.set_auto_off(True, 30)
        await p.set_auto_off(False, 30)
    with_printer(fake, scenario)
    keep = {"zAxisCompensation": -200.0, "speed": -200, "chamberFan": -200, "coolingFan": -200}
    assert fake.control() == [
        {"cmd": "printerCtl_cmd", "args": {**keep, "speed": 124}},
        {"cmd": "printerCtl_cmd", "args": {**keep, "zAxisCompensation": 0.05}},
        {"cmd": "printerCtl_cmd", "args": {**keep, "zAxisCompensation": -100.0}},   # 0 itself means "unchanged"
        {"cmd": "delayClose_cmd", "args": {"automaticShutdown": "open", "shutdownAfterTime": 30}},
        {"cmd": "delayClose_cmd", "args": {"automaticShutdown": "close", "shutdownAfterTime": 0}},
    ]


def test_a_plate_confirmed_in_ampi_answers_the_printers_question(monkeypatch):
    monkeypatch.setattr("ampi.printers.flashforge.READBACK_S", (0, 0))
    fake = FakeCreator5()

    async def finished(p):
        fake.detail.update(status="completed", printFileName="cube.gcode")
        await p._refresh_detail()

    async def scenario(p):
        await p.clear_plate()                                   # idle: the printer asks nothing
        idle = list(fake.control())
        await finished(p)
        await p.clear_plate()
        after = p.state.status
        await finished(p)
        fake.ignored.add("stateCtrl_cmd")                       # confirmed, but the display goes on asking
        with pytest.raises(PrinterError) as info:
            await p.clear_plate()
        return idle, after, str(info.value)
    idle, after, refused = with_printer(fake, scenario)
    assert idle == [] and after == "standby"
    assert fake.control() == [{"cmd": "stateCtrl_cmd", "args": {"action": "setClearPlatform"}}] * 2
    assert refused == ("Der Drucker hat die Bestätigung nicht übernommen. Bestätige die freie Platte an seinem "
                       "Display und danach noch einmal hier.")


def test_checks_of_offset_and_switch_off():
    from ampi.printers.base import check_auto_off, check_z_offset
    s = mapped(c5_detail(zAxisCompensation=0.1))
    assert check_z_offset(s, 0.25) == 0.25 and check_z_offset(s, "-0.1") == -0.1
    for bad, text in ((float("nan"), "keine Zahl"), ("inf", "keine Zahl"), (1.2, "zwischen −1 und +1 mm"),
                      (0.35, "höchstens um 0.2 mm"), (None, "keine Zahl")):
        with pytest.raises(PrinterError, match=re.escape(text)):
            check_z_offset(s, bad)
    s.online = False
    with pytest.raises(PrinterError, match="meldet gerade keinen Z-Offset"):
        check_z_offset(s, 0.1)
    assert check_auto_off(True, 30) == (True, 30) and check_auto_off("false", "x") == (False, 0)
    for minutes in (0, 241, 2.5, "nan"):
        with pytest.raises(PrinterError):
            check_auto_off(True, minutes)


# --- Filament of a head (msConfig_cmd) -------------------------------------
def test_spools_become_what_the_printer_can_store():
    from ampi.printers.flashforge import SLOT_COLORS, SLOT_MATERIALS, slot_color, slot_material
    assert len(SLOT_MATERIALS) == 21 and len(SLOT_COLORS) == 24
    assert [slot_material(m) for m in ("pla", "PLA+", "PLA Matte", "PETG HF", "Silk PLA", "pla cf", "TPU 95A",
                                       "tpu", "PEEK", "")] == \
        ["PLA", "PLA", "PLA", "PETG", "SILK", "PLA-CF", "TPU-95A", "", "", ""]
    assert slot_color("#4CAAF8") == "#4CAAF8" and slot_color("#ff0000") == "#F82D29"
    assert slot_color("#000000") == "#1B1B1B" and slot_color("#FFFFFE") == "#FFFFFF" and slot_color("") == ""


def test_set_slot_writes_and_reads_back(monkeypatch):
    monkeypatch.setattr("ampi.printers.flashforge.READBACK_S", (0, 0))
    fake = FakeCreator5()

    async def scenario(p):
        await p.set_slot("2", "PETG", "#f82d29")
        slot = [f for f in p.state.filaments if f.slot == "2"][0]
        errors = []
        for args in (("2", "PEEK", "#F82D29"), ("2", "PLA", "#FF0000"), ("9", "PLA", "#F82D29")):
            with pytest.raises(PrinterError) as info:
                await p.set_slot(*args)
            errors.append(str(info.value))
        fake.ignored.add("msConfig_cmd")              # a firmware that confirms the command and ignores it
        with pytest.raises(PrinterError) as ignored:
            await p.set_slot("0", "ABS", "#1B1B1B")
        return (slot.material, slot.color, slot.present), errors, str(ignored.value)
    slot, errors, ignored = with_printer(fake, scenario)
    assert slot == ("PETG", "#F82D29", True)
    assert [c for c in fake.control()][0] == {"cmd": "msConfig_cmd", "args": {"slot": 3, "mt": "PETG", "rgb": "#F82D29"}}
    assert errors[0].startswith("Der Drucker kennt nur diese Materialien: PLA, PETG")
    assert errors[1] == "Bitte eine der 24 Farben des Druckers wählen; jede andere speichert er als Weiß."
    assert errors[2] == "C5 hat keinen Platz „9“."
    assert len(fake.control()) == 2                    # the refused values never reached the printer
    assert ignored == ("Der Drucker hat den Befehl angenommen, zeigt an Kopf 1 aber weiter PLA #4CAAF8. "
                       "Diese Firmware unterstützt ihn vermutlich nicht.")


def test_slot_choices_propose_the_assigned_spool(tmp_path, monkeypatch):
    monkeypatch.setattr("ampi.printers.flashforge.READBACK_S", (0,))
    fake = FakeCreator5()

    async def scenario(hub, printer):
        spool = hub.spools.create({"name": "Rot", "vendor": "X", "material": "PETG HF", "color": "#E01010"})
        hub.spools.assign(spool["id"], "c5", "1")
        choices = await hub.slot_choices("c5")
        text = await hub.describe("c5", "set_slot", {"slot": "1", "material": "PETG", "color": "#F82D29"})
        message = await hub.perform("c5", "set_slot", {"slot": "1", "material": "PETG", "color": "#F82D29"})
        fake.detail.update(status="printing", printFileName="a.3mf", printDuration=5)
        printer._detail = (await printer.call("/detail"))["detail"]
        printer.refresh()
        with pytest.raises(PrinterError, match="solange der Drucker nichts tut"):
            await hub.describe("c5", "set_slot", {"slot": "1", "material": "PETG", "color": "#F82D29"})
        return choices, text, message
    choices, text, message = with_hub(fake, tmp_path, scenario)
    assert len(choices["materials"]) == 21 and choices["colors"][8] == {"name": "Blau", "hex": "#4CAAF8"}
    assert choices["slots"][1] == {"slot": "1", "label": "Kopf 2", "material": "PETG", "color": "#F82D29",
                                   "spool": "Rot", "now": {"material": "PETG", "color": "#FFFFFF"}}
    assert choices["slots"][0]["material"] == "PLA" and choices["slots"][0]["spool"] == ""   # from the printer
    assert text == "C5: an Kopf 2 ist PETG, Rot eingelegt" and message.startswith("Erledigt")


# --- Preview images ------------------------------------------------------
def test_previews_of_files_and_of_the_running_print():
    fake = FakeCreator5()

    async def scenario(p):
        listed = await p.thumbnail("cube.gcode")
        again = await p.thumbnail("cube.gcode")           # kept, not asked again
        missing = await p.thumbnail("anchor knauf 3.3mf")
        idle = await p.thumbnail()                        # no print running
        fake.detail.update(status="printing", printFileName="anchor.3mf", printDuration=60)
        p._detail = (await p.call("/detail"))["detail"]
        p.refresh()
        running = await p.thumbnail()
        fake.thumbs["cube.gcode"] = "not base64!"
        p._thumbs.clear()
        broken = await p.thumbnail("cube.gcode")
        return listed, again, missing, idle, running, broken
    listed, again, missing, idle, running, broken = with_printer(fake, scenario)
    assert listed == again == (PNG, "image/png") and missing is None and idle is None and broken is None
    assert running == (BMP, "image/bmp")
    asked = [path for path, _ in fake.requests if path in ("/gcodeThumb", "/getThum")]
    assert asked == ["/gcodeThumb", "/gcodeThumb", "/getThum", "/gcodeThumb"]


def test_new_device_actions_over_the_web(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient

    from ampi.web import create_app
    monkeypatch.setattr("ampi.printers.flashforge.READBACK_S", (0,))
    fake = FakeCreator5()

    async def scenario(hub, printer):
        async with TestClient(TestServer(create_app(hub))) as client:
            hub.drivers["c5"], hub.states["c5"] = printer, printer.state     # the app start reloads the config
            act = lambda action, **params: client.post("/api/printers/c5/action",   # noqa: E731
                                                       json={"action": action, "params": params})
            ok = await act("set_z_offset", offset=0.1)
            too_far = await act("set_z_offset", offset=0.5)
            off = await act("set_auto_off", on=True, minutes=20)
            slot = await act("set_slot", slot="3", material="ABS", color="#1B1B1B")
            thumb = await client.get("/api/printers/c5/thumbnail?file=cube.gcode")
            none = await client.get("/api/printers/c5/thumbnail?file=nothing.3mf")
            slots = await client.get("/api/printers/c5/slots")
            return (ok.status, too_far.status, (await too_far.json())["error"], off.status, slot.status,
                    thumb.status, thumb.headers["Content-Type"], await thumb.read(), none.status,
                    [s["label"] for s in (await slots.json())["slots"]])
    result = with_hub(fake, tmp_path, scenario)
    assert result[:2] == (200, 400) and "höchstens um 0.2 mm" in result[2]
    assert result[3:8] == (200, 200, 200, "image/png", PNG) and result[8] == 404
    assert result[9] == ["Kopf 1", "Kopf 2", "Kopf 3", "Kopf 4"]
    assert fake.detail["zAxisCompensation"] == 0.1 and fake.detail["autoShutdownTime"] == 20
    assert fake.detail["matlStationInfo"]["slotInfos"][3]["materialName"] == "ABS"


# --- Compatibility report ------------------------------------------------
def test_report_is_anonymised_and_replays():
    cfg = {"name": "Werkstatt", "host": "192.168.1.50", "serial": SERIAL, "access_code": CODE, "model": "creator5pro"}
    detail = c5_detail(name="Peters Drucker", printFileName="Geheimprojekt.3mf", status="printing",
                       printDuration=60, serialNumber=SERIAL)
    report = report_from_flashforge(cfg, detail, files=2)
    text = dumps(report)
    for secret in (SERIAL, CODE, "192.168.1.50", "00:11:22:33:44:55", "Peters Drucker", "Geheimprojekt", "ABCDEFGH",
                   "Group A"):
        assert secret not in text, secret
    d = report["detail"]
    assert d["printFileName"] == "print-job.3mf" and d["model"] == "Creator 5 Pro" and d["firmwareVersion"] == "1.9.8"
    assert report["kind"] == "flashforge" and report["model"] == "creator5pro" and report["files"] == 2
    assert report["expected"] == summarize(replay(report))
    assert report["expected"]["status"] == "printing" and len(report["expected"]["heaters"]) == 6
    assert "files_error" not in report


def test_report_from_the_page_asks_for_the_file_list_too():
    """The report button uses the running driver; before 0.4.0 it left the file list out ("files": null), which
    looked like a refusal on the first real Creator 5 Pro although the list worked."""
    from ampi.diagnose import report_for
    cfg = {"id": "c5", "name": "C5", "type": "flashforge", "host": "127.0.0.1", "serial": SERIAL,
           "access_code": CODE, "model": "creator5pro"}

    async def report(printer):
        return await report_for(cfg, printer)
    fine = with_printer(FakeCreator5(), report)
    assert fine["files"] == 2 and "files_error" not in fine
    refused = FakeCreator5()
    refused.files_reply = {"code": 7, "message": "param error"}
    failed = with_printer(refused, report)
    assert failed["files"] is None and "param error" in failed["files_error"]
    assert failed["expected"]["status"] == "standby"


def test_report_keeps_why_the_file_list_failed(monkeypatch):
    from ampi.printers import flashforge
    fake = FakeCreator5()
    fake.files_reply = {"code": 7, "message": "param error"}      # e.g. a firmware that changed the call

    async def main():
        server = TestServer(fake.app)
        await server.start_server()
        monkeypatch.setattr(flashforge, "API_PORT", server.port)
        try:
            return await capture_flashforge({"id": "c5", "name": "C5", "host": "127.0.0.1", "serial": SERIAL,
                                             "access_code": CODE, "model": "creator5pro"})
        finally:
            await server.close()
    report = asyncio.run(main())
    assert report["files"] is None and "param error" in report["files_error"] and "7" in report["files_error"]
    assert SERIAL not in dumps(report) and CODE not in dumps(report)
    assert report["expected"]["status"] == "standby"                # the rest of the report is still there


# --- Sending a checked file with the head mapping ---------------------------
C5_GCODE = """; HEADER_BLOCK_START
; generated by OrcaSlicer 2.3.0 on 2026-01-01 at 10:00:00
; total layer number: 2
; HEADER_BLOCK_END

; EXECUTABLE_BLOCK_START
M140 S60
M104 T0 S215
M104 T1 S240
M190 S60
M109 T0 S215
M109 T1 S240
G90
M83
T0
;LAYER_CHANGE
;Z:0.2
;HEIGHT:0.2
G1 Z0.2 F600
G1 X10 Y10 F6000
G1 X60 Y10 E2.5 F3000
T1
G1 X60 Y60 E2.5 F3000
;LAYER_CHANGE
;Z:0.4
G1 Z0.4
T0
G1 X10 Y60 E2.5 F3000
PRINT_END
; EXECUTABLE_BLOCK_END
; CONFIG_BLOCK_START
; printer_model = Flashforge Creator 5 Pro 0.4 Nozzle
; filament_type = PLA;PETG
; filament_colour = #4CAAF8;#FFFFFF
; nozzle_diameter = 0.4,0.4,0.4,0.4
; printable_area = 0x0,256x0,256x256,0x256
; gcode_flavor = klipper
; CONFIG_BLOCK_END
"""


def c5_3mf(gcode: str = C5_GCODE) -> bytes:
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Metadata/plate_1.gcode", gcode)
        z.writestr("3D/3dmodel.model", "<model/>")
    return buf.getvalue()


def with_hub(fake: FakeCreator5, tmp_path, scenario, **cfg):
    from ampi.hub import Hub

    async def inner(printer):
        hub = Hub(tmp_path)
        hub.drivers["c5"], hub.states["c5"] = printer, printer.state
        return await scenario(hub, printer)
    return with_printer(fake, inner, **cfg)


@pytest.fixture
def unlocked(monkeypatch):
    """Sending is switched off for FlashForge printers for now except as a supervised test (flashforge.UPLOAD_LOCKED);
    the tests that take this keep the way it works checked for when it is switched on for everybody."""
    monkeypatch.setattr(flashforge, "UPLOAD_LOCKED", False)


def test_sending_is_switched_off_and_says_why(tmp_path):
    """A Creator 5 Pro with firmware 2.0.0 offered a file sent through /uploadGcode as a firmware update: nothing goes
    out by any way (send card, queue, the driver itself), the reason is shown, and files on the printer still start."""
    fake = FakeCreator5()

    async def scenario(hub, printer):
        assert not printer.state.can_upload and printer.state.upload_note
        with pytest.raises(NotSupported) as refused:
            await hub.send_file("c5", "plate.3mf", c5_3mf())
        with pytest.raises(NotSupported):
            await hub.enqueue("c5", "plate.3mf", c5_3mf(), copies=2)
        with pytest.raises(NotSupported):
            await printer.upload("plate.3mf", b"PK-data")
        await printer.start_print("cube.gcode")
        return str(refused.value), printer.state.upload_note
    message, note = with_hub(fake, tmp_path, scenario)
    assert fake.uploads == [] and not any(path == "/uploadGcode" for path, _ in fake.requests)
    assert message.startswith("C5: ") and note in message and "Firmware 2.0.0" in note
    assert [body["fileName"] for path, body in fake.requests if path == "/printGcode"] == ["cube.gcode"]


def test_sending_can_be_tested_from_firmware_2_0_2(tmp_path):
    """With the setting send_test and firmware 2.0.2 or later, a person can send from the send card, as OrcaSlicer does
    (seen working on a Creator 5 Pro with 2.0.2): the 3MF as it is, started with the upload, the mapping as base64 JSON.
    The queue, an AI and an MCP client cannot."""
    for version, words in (("1.9.8", "Firmware 1.9.8 ist älter als 2.0.2"), ("", "meldet keine Firmware-Version"),
                           ("2.0.0.205", "Firmware 2.0.0.205 ist älter")):
        fake = FakeCreator5()
        fake.detail["firmwareVersion"] = version

        async def locked(p):
            return p.state.can_upload, p.state.upload_trial, p.state.upload_note
        can, trial, note = with_printer(fake, locked, send_test=True)
        assert not can and not trial and words in note, note
    fake = FakeCreator5()
    fake.detail["firmwareVersion"] = "2.0.2"
    data = c5_3mf()

    async def scenario(hub, printer):
        state = printer.state
        assert state.can_upload and state.upload_trial and "Display des Druckers beobachten" in state.upload_note
        refusals = []
        for call in (lambda: hub.enqueue("c5", "plate.3mf", data, copies=2),
                     lambda: hub.send_file("c5", "plate.3mf", data, source="ai")):
            with pytest.raises(NotSupported) as refused:
                await call()
            refusals.append(str(refused.value))
        message = await hub.send_file("c5", "plate.3mf", data, mapping={"0": 4, "1": 2}, leveling=True)
        return refusals, message
    refusals, message = with_hub(fake, tmp_path, scenario, send_test=True)
    assert refusals == ["C5: Das Senden von Dateien ist vorerst ein Test – nur du kannst senden, über die Sendekarte, "
                        "eine Datei nach der anderen."] * 2
    assert "Filament 1 → Kopf 4, Filament 2 → Kopf 2" in message
    (sent,) = fake.uploads
    assert sent["filename"] == "plate.3mf" and sent["data"] == data          # the sliced 3MF as it is
    table = json.dumps(mapping_of(sent), separators=(",", ":"), sort_keys=True)
    assert sent["headers"] == {
        "serialNumber": SERIAL, "checkCode": CODE, "fileSize": str(len(data)), "printNow": "true",
        "levelingBeforePrint": "true", "flowCalibration": "false", "firstLayerInspection": "false",
        "timeLapseVideo": "false", "useMatlStation": "true", "gcodeToolCnt": "2",
        "materialMappings": base64.b64encode(table.encode()).decode()}
    assert mapping_of(sent) == [
        {"materialName": "PLA", "slotId": 4, "slotMaterialColor": "#000000", "toolId": 0, "toolMaterialColor": "#4CAAF8"},
        {"materialName": "PETG", "slotId": 2, "slotMaterialColor": "#FFFFFF", "toolId": 1,
         "toolMaterialColor": "#FFFFFF"}]
    assert not any(path == "/printGcode" for path, _ in fake.requests)      # the upload itself started it


def test_upload_never_sends_a_mapping_and_the_start_carries_it(unlocked):
    fake = FakeCreator5()
    mapping = [{"toolId": 0, "slotId": 4, "materialName": "PLA", "toolMaterialColor": "#4CAAF8",
                "slotMaterialColor": "#000000"}]

    async def scenario(p):
        assert p.state.can_upload and not p.state.upload_trial and p.state.upload_note == ""
        await p.upload("plate.3mf", b"PK-data")
        await p.upload_and_start("plate.3mf", b"PK-data", mappings=mapping, leveling=True)
        await p.start_print("cube.gcode", mappings=mapping)                 # a file already on the printer
    with_printer(fake, scenario)
    stored, started = fake.uploads
    assert stored["field"] == "gcodeFile" and stored["filename"] == "plate.3mf" and stored["size"] == 7
    assert stored["headers"] == {"serialNumber": SERIAL, "checkCode": CODE, "fileSize": "7", "printNow": "false",
                                 "levelingBeforePrint": "false", "flowCalibration": "false",
                                 "firstLayerInspection": "false", "timeLapseVideo": "false",
                                 "useMatlStation": "false", "gcodeToolCnt": "0", "materialMappings": NO_MAPPING}
    assert started["headers"]["printNow"] == "true" and started["headers"]["levelingBeforePrint"] == "true"
    assert started["headers"]["useMatlStation"] == "true" and started["headers"]["gcodeToolCnt"] == "1"
    assert mapping_of(started) == mapping
    (printed,) = [body for path, body in fake.requests if path == "/printGcode"]
    assert printed["fileName"] == "cube.gcode" and printed["materialMappings"] == mapping


def test_send_file_checks_uploads_and_starts_with_the_chosen_heads(tmp_path, unlocked):
    fake = FakeCreator5()
    data = c5_3mf()

    async def scenario(hub, printer):
        message = await hub.send_file("c5", "C:\\Users\\someone\\plate.3mf", data, mapping={"0": 4, "1": 2},
                                      leveling=True)
        return message, hub.events[-1]
    message, event = with_hub(fake, tmp_path, scenario)
    assert "Filament 1 → Kopf 4, Filament 2 → Kopf 2" in message
    assert event["kind"] == "action" and "„plate.3mf“ senden und den Druck starten" in event["text"]
    (sent,) = fake.uploads
    assert sent["filename"] == "plate.3mf" and sent["data"] == data          # the sliced 3MF as it is
    assert sent["headers"]["printNow"] == "true" and sent["headers"]["levelingBeforePrint"] == "true"
    assert not any(path == "/printGcode" for path, _ in fake.requests)
    assert mapping_of(sent) == [
        {"toolId": 0, "slotId": 4, "materialName": "PLA", "toolMaterialColor": "#4CAAF8", "slotMaterialColor": "#000000"},
        {"toolId": 1, "slotId": 2, "materialName": "PETG", "toolMaterialColor": "#FFFFFF",
         "slotMaterialColor": "#FFFFFF"}]


def test_an_emergency_stop_while_sending_cancels_the_print_it_started(tmp_path, unlocked):
    """The upload starts the print itself: an emergency stop that came while the file was on its way undoes the start."""
    fake = FakeCreator5()

    async def scenario(hub, printer):
        fake.on_upload = lambda: setattr(hub, "_stop_epoch", hub._stop_epoch + 1)
        with pytest.raises(PrinterError) as stopped:
            await hub.send_file("c5", "plate.3mf", c5_3mf())
        return str(stopped.value)
    message = with_hub(fake, tmp_path, scenario)
    assert message == "C5: Not-Aus während des Sendens – der dabei gestartete Druck wurde abgebrochen."
    assert len(fake.uploads) == 1 and {"cmd": "jobCtl_cmd", "args": {"jobID": "", "action": "cancel"}} in fake.control()


def test_an_emergency_stop_around_sending_never_reports_more_than_happened(tmp_path, unlocked, monkeypatch):
    """A stop while the file is checked sends nothing; a cancel that fails is reported as failed, not as done."""
    fake = FakeCreator5()

    async def scenario(hub, printer):
        check = printer.stored_file

        def stop_while_checking(*args):
            hub._stop_epoch += 1
            return check(*args)
        monkeypatch.setattr(printer, "stored_file", stop_while_checking)
        with pytest.raises(PrinterError) as before:
            await hub.send_file("c5", "plate.3mf", c5_3mf())
        sent_before = len(fake.uploads)
        monkeypatch.setattr(printer, "stored_file", check)

        async def unreachable():
            raise PrinterError("keine Antwort")
        monkeypatch.setattr(printer, "cancel", unreachable)
        fake.on_upload = lambda: setattr(hub, "_stop_epoch", hub._stop_epoch + 1)
        with pytest.raises(PrinterError) as during:
            await hub.send_file("c5", "plate.3mf", c5_3mf())
        return str(before.value), sent_before, str(during.value)
    before, sent_before, during = with_hub(fake, tmp_path, scenario)
    assert before == "C5: Not-Aus während der Prüfung – die Datei wurde nicht gestartet." and sent_before == 0
    assert during == ("C5: Not-Aus während des Sendens – der dabei gestartete Druck ließ sich nicht abbrechen "
                      "(keine Antwort). Bitte am Drucker stoppen.")


def test_the_queue_and_proposals_wait_while_sending_is_a_test(tmp_path):
    """During the supervised test an AI or MCP proposal is refused, and the queue starts nothing even with the plate
    confirmed clear: only a person sends, from the send card."""
    fake = FakeCreator5()
    fake.detail["firmwareVersion"] = "2.0.2"

    async def scenario(hub, printer):
        state = printer.state
        assert state.can_upload and state.upload_trial
        with pytest.raises(NotSupported) as proposal:
            await hub.queue_proposal("c5", "cube.gcode")
        state.upload_trial = False                    # a copy queued before the test began
        entry = await hub.enqueue("c5", "plate.3mf", c5_3mf(), copies=1)
        state.upload_trial = True
        hub.plates["c5"] = True
        await hub._dispatch("c5")
        await asyncio.sleep(0.05)
        return str(proposal.value), hub.queue.get(entry["id"])["status"]
    proposal, status = with_hub(fake, tmp_path, scenario, send_test=True)
    assert "vorerst ein Test" in proposal
    assert status == "waiting" and fake.uploads == []


def test_send_file_without_a_choice_uses_the_printers_own_order(tmp_path, unlocked):
    fake = FakeCreator5()

    async def scenario(hub, printer):
        await hub.send_file("c5", "plate.3mf", c5_3mf())
        await hub.send_file("c5", "cube.gcode", C5_GCODE.encode())          # plain G-code: no mapping at all
        await hub.send_file("c5", "later.3mf", c5_3mf(), start=False, mapping={"0": 3})   # only stored
    with_hub(fake, tmp_path, scenario)
    plate, cube, later = fake.uploads
    assert [m["slotId"] for m in mapping_of(plate)] == [1, 2] and plate["headers"]["printNow"] == "true"
    assert cube["headers"]["printNow"] == "true" and cube["headers"]["materialMappings"] == NO_MAPPING
    assert cube["headers"]["useMatlStation"] == "false" and cube["headers"]["gcodeToolCnt"] == "0"
    assert later["headers"]["printNow"] == "false" and later["headers"]["materialMappings"] == NO_MAPPING
    assert [u["filename"] for u in fake.uploads] == ["plate.3mf", "cube.gcode", "later.3mf"]
    assert not any(path == "/printGcode" for path, _ in fake.requests)


def test_send_file_refuses_what_does_not_fit(tmp_path, unlocked):
    import pytest

    from ampi.hub import CheckBlocked
    fake = FakeCreator5()

    async def scenario(hub, printer):
        errors = []
        for name, data, kwargs in [
            ("plate.3mf", c5_3mf(), {"mapping": {"0": 3}}),                 # head 3 has no filament
            ("plate.3mf", c5_3mf(), {"mapping": {"5": 1}}),                 # the file has no filament 6
            ("plate.3mf", c5_3mf(), {"mapping": {"0": 9}}),                 # no head 9
            ("cube.gcode", C5_GCODE.encode(), {"mapping": {"0": 2}}),       # plain G-code cannot choose
            ("notes.txt", b"hello", {}),
        ]:
            with pytest.raises(PrinterError) as info:
                await hub.send_file("c5", name, data, **kwargs)
            errors.append(str(info.value))
        broken = C5_GCODE.replace("M109 T0 S215\n", "").replace("M104 T0 S215\n", "M104 T0 S150\n")
        with pytest.raises(CheckBlocked) as blocked:
            await hub.send_file("c5", "cold.3mf", c5_3mf(broken))
        assert blocked.value.code == "gcode_check" and fake.uploads == []
        await hub.send_file("c5", "cold.3mf", c5_3mf(broken), force=True)       # a person may print anyway
        forced = hub.events[-1]["text"]
        with pytest.raises(CheckBlocked):                                       # the AI may not
            await hub.send_file("c5", "cold.3mf", c5_3mf(broken), force=True, source="ai")
        fake.detail["status"] = "printing"
        printer._detail = (await printer.call("/detail"))["detail"]
        printer.refresh()
        with pytest.raises(PrinterError, match="beschäftigt"):
            await hub.send_file("c5", "plate.3mf", c5_3mf())
        return errors, forced
    errors, forced = with_hub(fake, tmp_path, scenario)
    assert errors == ["Kopf 3 von C5 hat kein Filament.", "Die Datei verwendet kein Filament 6.",
                      "C5 hat keinen Kopf 9 für Filament 1.",
                      "Köpfe lassen sich nur bei 3MF-Dateien wählen: Eine reine G-Code-Datei druckt Filament 1 mit "
                      "Kopf 1, Filament 2 mit Kopf 2 und so weiter.",
                      "An einen Drucker lassen sich nur .gcode- und .3mf-Dateien senden."]
    assert "Prüfung übersprungen" in forced
    assert [u["filename"] for u in fake.uploads] == ["cold.3mf"]


def test_sending_over_the_web_needs_full_access(tmp_path, unlocked):
    from aiohttp.test_utils import TestClient

    from ampi.web import create_app
    fake = FakeCreator5()

    async def scenario(hub, printer):
        hub.config.data["server"].update(access_token="full-token", read_token="read-token")
        async with TestClient(TestServer(create_app(hub))) as client:
            hub.drivers["c5"], hub.states["c5"] = printer, printer.state     # the app start reloads the config
            url = "/api/printers/c5/send?name=plate.3mf&start=1&mapping=" + '{"0":4}'
            read = await client.post(url, data=c5_3mf(), headers={"Authorization": "Bearer read-token"})
            assert read.status == 403 and fake.uploads == []
            full = await client.post(url, data=c5_3mf(), headers={"Authorization": "Bearer full-token"})
            answer = await full.json()
            assert full.status == 200 and "Kopf 4" in answer["message"], answer
            bad = await client.post("/api/printers/c5/send?name=plate.3mf&mapping=[1", data=c5_3mf(),
                                    headers={"Authorization": "Bearer full-token"})
            assert bad.status == 400 and "Kopfzuordnung" in (await bad.json())["error"]
    with_hub(fake, tmp_path, scenario)


# --- Flash Studio files: the slicer's own head assignment ------------------
# Shaped like a real Flash Studio 1.7.24 file for a Creator 5 Pro: five filaments on four heads, filament 5 is T4 in the
# G-code and filament_map puts it on head 1; idle heads cool to a standby temperature (ooze prevention).
FS_GCODE = """; HEADER_BLOCK_START
; generated by Flash Studio 1.7.24 on 2026-12-13 at 18:37:57
; total layer number: 2
; filament: 2,5
; HEADER_BLOCK_END

; EXECUTABLE_BLOCK_START
M140 S55
G90
M83
T1
M109 S220 T1
;LAYER_CHANGE
;Z:0.2
;HEIGHT:0.2
G1 Z0.2 F600
G1 X10 Y10 F6000
G1 X60 Y10 E2.5 F3000
M104 S120 T1
M109 S220 T4
T4
G1 X60 Y60 E2.5 F3000
;LAYER_CHANGE
;Z:0.4
G1 Z0.4
M104 S120 T4
M109 S220 T1
T1
G1 X10 Y60 E2.5 F3000
PRINT_END
; EXECUTABLE_BLOCK_END
; CONFIG_BLOCK_START
; printer_model = Flashforge Creator 5 Pro
; filament_type = PLA;PLA;PLA;PLA;PLA
; filament_colour = #447322;#9F3008;#D0B954;#EE5E39;#447322
; filament_map = 1,2,3,4,1
; nozzle_diameter = 0.4,0.4,0.4,0.4
; printable_area = 0x0,256x0,256x256,0x256
; gcode_flavor = klipper
; CONFIG_BLOCK_END
"""
C5_TARGET = {"name": "C5", "kind": "flashforge", "model": "creator5pro", "volume": [256, 256, 256], "nozzles": 4}


def c5_filaments():
    from dataclasses import asdict
    return [asdict(f) for f in mapped(c5_detail()).filaments]


def test_flash_studio_puts_filament_5_on_head_1():
    report = analyze(FS_GCODE.encode(), "plate.gcode", {**C5_TARGET, "filaments": c5_filaments()})
    assert [(t["label"], t["index"], t["head"]) for t in report["tools"]] == [("Filament 2", 1, 1), ("Filament 5", 4, 0)]
    found = {(f["code"], f["text"]) for f in report["findings"]}
    codes = {code for code, _ in found}
    assert "too_many_tools" not in codes and "cold_extrusion" not in codes and "shared_head" not in codes
    # Filament 2 lands on head 2 (PETG), filament 5 on head 1 (blue PLA) – not on a "head 5" that does not exist
    assert ("wrong_filament", "Filament 2 ist für PLA geslict, an Kopf 2 ist PETG eingelegt. Beim Start die Köpfe "
                              "passend zuordnen oder neu slicen.") in found
    assert any(code == "other_color" and text.startswith("Filament 5:") and "an Kopf 1 ist Blau" in text
               for code, text in found), found
    # As in a real report: bright palette green at head 1, olive green in the file – both just "green" in words
    greens = c5_filaments()
    greens[0]["color"] = "#21CC3D"
    report = analyze(FS_GCODE.encode(), "plate.gcode", {**C5_TARGET, "filaments": greens})
    assert [f["text"] for f in report["findings"] if f["code"] == "other_color" and "Filament 5" in f["text"]] == [
        "Filament 5: Die Datei erwartet ein anderes Grün (#447322) als das Filament an Kopf 1 (#21CC3D). Das Teil "
        "bekommt die eingelegte Farbe."]


def test_two_filaments_on_one_head_are_reported():
    shared = FS_GCODE.replace("filament_map = 1,2,3,4,1", "filament_map = 1,2,3,4,2")
    report = analyze(shared.encode(), "plate.gcode", {**C5_TARGET, "filaments": c5_filaments()})
    assert [f["text"] for f in report["findings"] if f["code"] == "shared_head"] == [
        "Der Slicer druckt Filament 2, Filament 5 mit Kopf 2, der nur ein Filament fassen kann. Beim Senden "
        "verschiedene Köpfe wählen oder neu slicen."]
    broken = FS_GCODE.replace("filament_map = 1,2,3,4,1", "filament_map = 1,2,x,4,1")    # all or nothing
    assert [t["head"] for t in analyze(broken.encode(), "plate.gcode", C5_TARGET)["tools"]] == [None, None]


def test_sending_follows_the_slicers_heads(tmp_path, unlocked):
    fake = FakeCreator5()

    async def scenario(hub, printer):
        await hub.send_file("c5", "plate.3mf", c5_3mf(FS_GCODE))                        # no choice made
        await hub.send_file("c5", "plate.3mf", c5_3mf(FS_GCODE), mapping={"4": 4})      # filament 5 → head 4
    with_hub(fake, tmp_path, scenario)
    first, second = [mapping_of(u) for u in fake.uploads]
    assert [(m["toolId"], m["slotId"], m["toolMaterialColor"]) for m in first] == [(1, 2, "#9F3008"), (4, 1, "#447322")]
    assert [(m["toolId"], m["slotId"]) for m in second] == [(1, 2), (4, 4)]


def test_a_3mf_goes_out_as_it_is_with_one_plate_only(tmp_path, unlocked):
    """OrcaSlicer sends a Creator 5 its .gcode.3mf unchanged, and a Creator 5 Pro with firmware 2.0.2 printed it. The
    request cannot name a plate, so a 3MF with several sliced plates is refused before anything goes out."""
    import io
    import zipfile

    from ampi.gcode_check import plate_numbers

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Metadata/plate_2.gcode", C5_GCODE)
        z.writestr("Metadata/plate_10.gcode", "; plate 10")
        z.writestr("Metadata/plate_2.png", PNG)
    two_plates = buf.getvalue()
    one_plate = c5_3mf()
    fake = FakeCreator5()
    plain = C5_GCODE.encode()
    assert plate_numbers(two_plates) == [2, 10] and plate_numbers(one_plate) == [1]
    assert plate_numbers(plain) == [] and plate_numbers(b"PK-no-zip") == []

    async def scenario(hub, printer):
        assert printer.stored_file("cube.gcode", plain) == ("cube.gcode", plain)
        assert printer.stored_file("Benchy.gcode.3mf", one_plate) == ("Benchy.gcode.3mf", one_plate)
        assert printer.stored_file("broken.3mf", b"PK-no-zip") == ("broken.3mf", b"PK-no-zip")
        with pytest.raises(PrinterError, match="mehrere geslicte Platten"):
            await hub.send_file("c5", "Plates.gcode.3mf", two_plates, mapping={"0": 4})
        await hub.send_file("c5", "Benchy.gcode.3mf", one_plate, mapping={"0": 4})
        await hub.send_file("c5", "cube.gcode", plain, start=False)
        return hub.events[-2]["text"]
    text = with_hub(fake, tmp_path, scenario)
    first, second = fake.uploads                                              # nothing went out for two plates
    assert first["filename"] == "Benchy.gcode.3mf" and first["data"] == one_plate and "„Benchy.gcode.3mf“" in text
    assert first["headers"]["fileSize"] == str(len(one_plate))
    assert [(m["toolId"], m["slotId"]) for m in mapping_of(first)] == [(0, 4), (1, 2)]
    assert second["filename"] == "cube.gcode" and second["data"] == plain                     # plain G-code as it is


def test_the_send_card_can_ask_for_the_flow_calibration(tmp_path):
    """The upload's flowCalibration header, as OrcaSlicer sends it when its check box "flow calibration" is ticked, and
    the same field for a file on the printer; while sending is switched off nothing is offered."""
    async def offered(p):
        return p.state.can_flow_cali
    assert with_printer(FakeCreator5(), offered) is False
    fake = FakeCreator5()
    fake.detail["firmwareVersion"] = "2.0.2"

    async def scenario(hub, printer):
        assert printer.state.can_flow_cali
        await hub.send_file("c5", "plate.3mf", c5_3mf(), mapping={"0": 4, "1": 2}, flow_cali=True)
        await printer.start_print("cube.gcode", flow_cali=True)
    with_hub(fake, tmp_path, scenario, send_test=True)
    (sent,) = fake.uploads
    assert sent["headers"]["flowCalibration"] == "true" and sent["headers"]["levelingBeforePrint"] == "false"
    (printed,) = [body for path, body in fake.requests if path == "/printGcode"]
    assert printed["flowCalibration"] is True and printed["levelingBeforePrint"] is False
