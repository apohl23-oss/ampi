"""FlashForge Creator 5 / 5 Pro: mapping of /detail and the requests AMPI sends to a simulated printer.

The sample follows the community documentation of firmware 1.9.2–1.9.8 (Parallel-7/flashforge-api-docs). It is
not a recorded report: once an owner sends ``ampi diagnose``, a real fixture joins tests/fixtures/printers.
"""

import asyncio
import json

from aiohttp import web
from aiohttp.test_utils import TestServer

from ampi.config import normalize_printer
from ampi.diagnose import capture_flashforge, dumps, replay, report_from_flashforge, summarize
from ampi.gcode_check import analyze, model_info, model_key
from ampi.model import PrinterState
from ampi.printers import create_driver
from ampi.printers.base import NotSupported, PrinterError
from ampi.printers.flashforge import FlashForgePrinter, first_jpeg, map_detail, model_from_pid

SERIAL, CODE = "SNTEST0001", "0a1b2c3d"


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
    assert [(f.id, f.speed, f.settable) for f in s.fans] == [("part", 0.0, False), ("chamber", 1.0, False)]
    assert s.light is True and s.motion is False and s.nozzle_diameter == 0.4 and s.speed_level == 2
    assert s.progress is None and s.alerts == []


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
        self.app = web.Application()
        for path in ("/detail", "/control", "/gcodeList", "/printGcode"):
            self.app.router.add_post(path, self.handle)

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


def test_no_print_start_while_busy_and_no_fans():
    fake = FakeCreator5()
    fake.detail = c5_detail(status="printing", printFileName="anchor.3mf", printDuration=60)

    async def scenario(p):
        errors = []
        for call in (lambda: p.start_print("cube.gcode"), lambda: p.set_fan("part", 0.5)):
            try:
                await call()
            except PrinterError as exc:
                errors.append(type(exc))
        return errors
    assert with_printer(fake, scenario) == [PrinterError, NotSupported]
    assert not [path for path, _ in fake.requests if path == "/printGcode"]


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
    """The report button uses the running driver; before 0.3.1 it left the file list out ("files": null), which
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
