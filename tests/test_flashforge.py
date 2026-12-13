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
        self.uploads: list[dict] = []
        self.app = web.Application(client_max_size=64 * 1024 * 1024)
        for path in ("/detail", "/control", "/gcodeList", "/printGcode"):
            self.app.router.add_post(path, self.handle)
        self.app.router.add_post("/uploadGcode", self.upload)

    async def upload(self, request: web.Request) -> web.Response:
        """multipart field gcodeFile, credentials and options as headers (booleans as "true"/"false")."""
        headers = {k: request.headers.get(k) for k in ("serialNumber", "checkCode", "fileSize", "printNow",
                                                        "levelingBeforePrint", "materialMappings")}
        part = await (await request.multipart()).next()
        data = await part.read()
        self.uploads.append({"field": part.name, "filename": part.filename, "size": len(data), "headers": headers})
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


def with_hub(fake: FakeCreator5, tmp_path, scenario):
    from ampi.hub import Hub

    async def inner(printer):
        hub = Hub(tmp_path)
        hub.drivers["c5"], hub.states["c5"] = printer, printer.state
        return await scenario(hub, printer)
    return with_printer(fake, inner)


def test_upload_never_sends_a_mapping_and_the_start_carries_it():
    fake = FakeCreator5()
    mapping = [{"toolId": 0, "slotId": 4, "materialName": "PLA", "toolMaterialColor": "#4CAAF8",
                "slotMaterialColor": "#000000"}]

    async def scenario(p):
        assert p.state.can_upload
        await p.upload("plate.3mf", b"PK-data")
        await p.start_print("plate.3mf", mappings=mapping, leveling=True)
    with_printer(fake, scenario)
    sent = fake.uploads[0]
    assert sent["field"] == "gcodeFile" and sent["filename"] == "plate.3mf" and sent["size"] == 7
    assert sent["headers"] == {"serialNumber": SERIAL, "checkCode": CODE, "fileSize": "7", "printNow": "false",
                               "levelingBeforePrint": "false", "materialMappings": None}
    started = [body for path, body in fake.requests if path == "/printGcode"][0]
    assert started["fileName"] == "plate.3mf" and started["levelingBeforePrint"] is True
    assert started["materialMappings"] == mapping


def test_send_file_checks_uploads_and_starts_with_the_chosen_heads(tmp_path):
    fake = FakeCreator5()
    data = c5_3mf()

    async def scenario(hub, printer):
        message = await hub.send_file("c5", "C:\\Users\\someone\\plate.3mf", data, mapping={"0": 4, "1": 2},
                                      leveling=True)
        return message, hub.events[-1]
    message, event = with_hub(fake, tmp_path, scenario)
    assert "Filament 1 → Kopf 4, Filament 2 → Kopf 2" in message
    assert event["kind"] == "action" and "„plate.3mf“ senden und den Druck starten" in event["text"]
    assert fake.uploads[0]["filename"] == "plate.3mf" and fake.uploads[0]["headers"]["materialMappings"] is None
    started = [body for path, body in fake.requests if path == "/printGcode"][0]
    assert started["levelingBeforePrint"] is True
    assert started["materialMappings"] == [
        {"toolId": 0, "slotId": 4, "materialName": "PLA", "toolMaterialColor": "#4CAAF8", "slotMaterialColor": "#000000"},
        {"toolId": 1, "slotId": 2, "materialName": "PETG", "toolMaterialColor": "#FFFFFF",
         "slotMaterialColor": "#FFFFFF"}]


def test_send_file_without_a_choice_uses_the_printers_own_order(tmp_path):
    fake = FakeCreator5()

    async def scenario(hub, printer):
        await hub.send_file("c5", "plate.3mf", c5_3mf())
        await hub.send_file("c5", "cube.gcode", C5_GCODE.encode())          # plain G-code: no mapping at all
        await hub.send_file("c5", "later.3mf", c5_3mf(), start=False, mapping={"0": 3})   # only stored
    with_hub(fake, tmp_path, scenario)
    starts = [body for path, body in fake.requests if path == "/printGcode"]
    assert [m["slotId"] for m in starts[0]["materialMappings"]] == [1, 2]
    assert starts[1]["fileName"] == "cube.gcode" and "materialMappings" not in starts[1]
    assert len(starts) == 2 and [u["filename"] for u in fake.uploads] == ["plate.3mf", "cube.gcode", "later.3mf"]


def test_send_file_refuses_what_does_not_fit(tmp_path):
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


def test_sending_over_the_web_needs_full_access(tmp_path):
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
