"""RepRapFirmware (Duet): mapping of the object model and the requests AMPI sends in standalone and SBC mode.

The samples follow the RepRapFirmware object model documentation (3.5 to 3.7) and the G-codes Duet Web Control
sends. They are not recorded reports: once an owner sends ``ampi diagnose``, a real fixture joins
tests/fixtures/printers.
"""

import asyncio
import copy
import json
import zlib
from urllib.parse import unquote

from aiohttp import web
from aiohttp.test_utils import TestServer

from ampi.config import normalize_printer
from ampi.diagnose import dumps, replay, report_from_reprap, summarize
from ampi.gcode_check import analyze
from ampi.model import PrinterState
from ampi.printers import create_driver
from ampi.printers.base import PrinterError
from ampi.printers.reprap import RepRapPrinter, map_model, merge_model

PASSWORD, KEY = "geheim", "4711"


def duet_model(**state):
    """Object model of an idle two-tool printer (tool changer) with bed, chamber and three fan slots."""
    model = {
        "state": {"status": "idle", "currentTool": 0, "displayMessage": "", "messageBox": None, "upTime": 1200},
        "job": {"file": {"fileName": None, "size": 0, "numLayers": 0}, "filePosition": None, "duration": None,
                "layer": None, "timesLeft": {"file": None, "filament": None, "slicer": None},
                "lastFileName": None, "build": {"objects": [{"name": "Geheimteil.stl", "cancelled": False}]}},
        "heat": {
            "heaters": [
                {"current": 61.2, "active": 60, "standby": 0, "state": "active", "sensor": 0},
                {"current": 205.4, "active": 210, "standby": 150, "state": "active", "sensor": 1},
                {"current": 149.8, "active": 220, "standby": 150, "state": "standby", "sensor": 2},
                {"current": 30.1, "active": 0, "standby": 0, "state": "off", "sensor": 3},
            ],
            "bedHeaters": [0, -1, -1, -1], "chamberHeaters": [3, -1],
        },
        "tools": [
            {"number": 0, "name": "", "heaters": [1], "extruders": [0], "fans": [0], "state": "active",
             "active": [210], "standby": [150]},
            {"number": 1, "name": "", "heaters": [2], "extruders": [1], "fans": [0], "state": "standby",
             "active": [220], "standby": [150]},
        ],
        "fans": [
            {"actualValue": 0.5, "requestedValue": 0.5, "name": "", "thermostatic": {"sensors": []}},
            None,
            {"actualValue": 1.0, "requestedValue": 1.0, "name": "Hotend", "thermostatic": {"sensors": [1, 2]}},
        ],
        "move": {
            "axes": [
                {"letter": "X", "userPosition": 150.0, "machinePosition": 150.0, "homed": True, "min": 0, "max": 300},
                {"letter": "Y", "userPosition": 100.0, "machinePosition": 100.0, "homed": True, "min": 0, "max": 200},
                {"letter": "Z", "userPosition": 10.0, "machinePosition": 10.0, "homed": False, "min": 0, "max": 290},
            ],
            "extruders": [{"position": 0, "filament": "PLA"}, {"position": 0, "filament": ""}],
            "speedFactor": 1.0,
        },
        "sensors": {"filamentMonitors": [{"status": "ok", "filamentPresent": True}, {"status": "noFilament"}]},
        "boards": [{"firmwareName": "RepRapFirmware", "firmwareVersion": "3.7.1", "shortName": "MB6HC",
                    "name": "Duet 3 MB6HC", "uniqueId": "08DLM-956BA-NA3TN-6J9DD-3SN6K-1U4LH"}],
        "network": {"hostname": "werkstatt-duet", "interfaces": [{"actualIP": "192.168.1.50", "mac": "be:ef:de:ad:00:01"}]},
        "global": {"owner": "Peter"},
    }
    model["state"].update(state)
    return model


def printing(model, position=5000, status="processing"):
    model["state"]["status"] = status
    model["job"].update({"file": {"fileName": "0:/gcodes/teile/Halter.gcode", "size": 10000, "numLayers": 120},
                         "filePosition": position, "duration": 600, "layer": 40,
                         "timesLeft": {"file": 700, "filament": 650, "slicer": 900}})
    return model


def mapped(model, memo=None):
    state = PrinterState("duet", "Duet", "reprap")
    map_model(state, model, memo)
    return state


# --- Mapping ------------------------------------------------------------
def test_idle_tool_changer():
    s = mapped(duet_model())
    assert s.status == "standby" and s.motion is True and s.light is None
    assert [(h.id, h.label, h.kind, h.actual, h.target) for h in s.heaters] == [
        ("T0", "Kopf 1", "nozzle", 205.4, 210), ("T1", "Kopf 2", "nozzle", 149.8, 150),
        ("bed", "Bett", "bed", 61.2, 60), ("chamber", "Kammer", "chamber", 30.1, 0.0)]
    assert [(f.id, f.label, f.speed, f.settable) for f in s.fans] == [
        ("F0", "Lüfter 0", 0.5, True), ("F2", "Hotend", 1.0, False)]
    assert [(f.slot, f.label, f.material, f.present) for f in s.filaments] == [
        ("0", "Kopf 1", "PLA", True), ("1", "Kopf 2", "", False)]
    assert s.active_tool == "Kopf 1" and s.position == [150.0, 100.0, 10.0] and s.homed == "xy"
    assert s.build_volume == [300, 200, 290] and s.speed_level == 2


def test_single_tool_and_rrf37_heater_mapping():
    model = duet_model()
    model["tools"] = model["tools"][:1]
    del model["heat"]["bedHeaters"], model["heat"]["chamberHeaters"]
    model["heat"]["bedHeaterMapping"] = [[0], [-1]]           # 3.7 groups heaters per bed
    s = mapped(model)
    assert [(h.id, h.label) for h in s.heaters] == [("T0", "Düse"), ("bed", "Bett")]


def test_job_progress_and_end():
    memo = {}
    s = mapped(printing(duet_model(), position=5000), memo)
    assert (s.status, s.progress, s.remaining_s, s.elapsed_s, s.layer, s.total_layers, s.filename) == \
        ("printing", 0.5, 900, 600, 40, 120, "teile/Halter.gcode")
    assert mapped(printing(duet_model(), status="changingTool"), memo).status == "printing"
    assert mapped(printing(duet_model(), status="paused"), memo).status == "paused"
    assert mapped(duet_model(status="busy")).status == "busy"                      # a macro without a job
    assert mapped(duet_model(status="simulating")).status == "busy"
    # Back to idle after reading only half of the file: cancelled
    done = mapped(duet_model(), memo)
    assert (done.status, done.filename) == ("cancelled", "teile/Halter.gcode")
    # Reading the whole file: finished, and it stays finished while idle
    memo = {}
    mapped(printing(duet_model(), position=9999), memo)
    finished = mapped(duet_model(), memo)
    assert (finished.status, finished.progress, finished.elapsed_s) == ("complete", 1.0, 600)
    assert mapped(duet_model(), memo).status == "complete"
    # DSF reports a cancel explicitly
    memo = {}
    mapped(printing(duet_model(), position=9999), memo)
    model = duet_model()
    model["job"]["lastFileCancelled"] = True
    assert mapped(model, memo).status == "cancelled"


def test_faults_messages_and_emergency_stop():
    model = duet_model(status="halted", messageBox={"message": "Filament wechseln?", "title": "", "seq": 7})
    model["heat"]["heaters"][1]["state"] = "fault"
    s = mapped(model)
    assert s.status == "error" and s.error.startswith("Not-Aus")
    assert [(a.key, a.level) for a in s.alerts] == [("heater-1-fault", "critical"), ("message-7", "warn")]
    assert s.alerts[0].text == "Kopf 1 meldet einen Heizungsfehler"
    assert s.heaters[0].target is None                    # a faulty heater has no target


def test_merge_live_values_element_wise():
    stored = {"heat": {"heaters": [{"current": 20, "max": 285}, {"current": 21, "max": 300}]}, "seqs": {}}
    merge_model(stored, {"heat": {"heaters": [{"current": 200}, {"current": 60}]}})
    assert stored["heat"]["heaters"] == [{"current": 200, "max": 285}, {"current": 60, "max": 300}]


def test_config_and_gcode_check():
    cfg = normalize_printer({"type": "reprap", "name": "Duet", "host": "192.168.1.50", "password": PASSWORD}, set())
    assert {k: cfg[k] for k in ("type", "port", "password")} == {"type": "reprap", "port": 80, "password": PASSWORD}
    assert isinstance(create_driver(cfg, lambda s: None), RepRapPrinter)
    body = ("; printer_model = Bambu Lab A1 mini\n; gcode_flavor = marlin2\n; filament_type = PLA\nG90\nM83\n"
            ";LAYER_CHANGE\nG1 Z0.2\nM620 S0A\nG1 X10 Y10 E5 F3000\n")
    target = {"name": "Duet", "kind": "reprap", "model": "", "volume": [300, 200, 290], "nozzles": 2}
    findings = {f["code"]: f["text"] for f in analyze(body.encode(), "a1.gcode", target)["findings"]}
    assert "RepRapFirmware nicht kennt" in findings["bambu_gcode"]


# --- Simulated Duet ---------------------------------------------------------
class FakeDuet:
    """A Duet in standalone mode (rr_ requests) or SBC mode (DSF REST API), recording what it receives."""

    def __init__(self, sbc=False):
        self.sbc = sbc
        self.model = duet_model()
        self.seqs = {"state": 1, "job": 1, "heat": 1, "tools": 1, "fans": 1, "move": 1, "sensors": 1, "boards": 1}
        self.codes: list[str] = []
        self.raw_queries: list[str] = []
        self.uploads: list[tuple] = []
        self.files = {"0:/gcodes": [{"type": "d", "name": "teile", "size": 0, "date": "2026-12-01T10:00:00"},
                                    {"type": "f", "name": "Würfel.gcode", "size": 1234, "date": "2026-12-10T08:30:00"}],
                      "0:/gcodes/teile": [{"type": "f", "name": "Halter.gcode", "size": 10000,
                                           "date": "2026-12-11T09:00:00"}]}
        app = web.Application()
        if sbc:
            app.router.add_get("/machine/connect", self.machine_connect)
            app.router.add_get("/machine/model", self.machine_model)
            app.router.add_post("/machine/code", self.machine_code)
            app.router.add_get("/machine/directory/{path}", self.machine_directory)
            app.router.add_get("/machine/file/{path}", self.machine_file)
            app.router.add_put("/machine/file/{path}", self.machine_put)
        else:
            for name in ("rr_connect", "rr_model", "rr_gcode", "rr_filelist", "rr_download"):
                app.router.add_get(f"/{name}", getattr(self, name))
            app.router.add_post("/rr_upload", self.rr_upload)
        self.app = app

    def authorised(self, request):
        return request.headers.get("X-Session-Key") == KEY

    # standalone
    async def rr_connect(self, request):
        if request.query.get("password") != PASSWORD:
            return web.json_response({"err": 1})
        return web.json_response({"err": 0, "sessionTimeout": 8000, "boardType": "duet3mb6hc101", "apiLevel": 2,
                                  "sessionKey": KEY if request.query.get("sessionKey") == "yes" else None})

    async def rr_model(self, request):
        if not self.authorised(request):
            raise web.HTTPUnauthorized()
        key, flags = request.query.get("key", ""), request.query.get("flags", "")
        if key == "seqs":
            return web.json_response({"key": key, "flags": flags, "result": self.seqs})
        if not key:              # live query: the live keys (here in full, enough for the simulation) plus seqs
            live = ("state", "job", "heat", "fans", "move")
            result = {**copy.deepcopy({k: self.model[k] for k in live}), "seqs": self.seqs}
            return web.json_response({"key": "", "flags": flags, "result": result})
        return web.json_response({"key": key, "flags": flags, "result": self.model.get(key)})

    async def rr_gcode(self, request):
        if not self.authorised(request):
            raise web.HTTPUnauthorized()
        self.raw_queries.append(request.rel_url.raw_query_string)
        self.codes.append(request.query["gcode"])
        return web.json_response({"buff": 255})

    async def rr_filelist(self, request):
        if not self.authorised(request):
            raise web.HTTPUnauthorized()
        items = self.files.get(request.query["dir"])
        if items is None:
            return web.json_response({"dir": request.query["dir"], "first": 0, "files": [], "next": 0, "err": 2})
        first = int(request.query.get("first", 0))      # one entry per page, to exercise paging
        return web.json_response({"dir": request.query["dir"], "first": first, "files": items[first:first + 1],
                                  "next": first + 1 if first + 1 < len(items) else 0, "err": 0})

    async def rr_download(self, request):
        if not self.authorised(request):
            raise web.HTTPUnauthorized()
        if request.query["name"] != "0:/gcodes/teile/Halter.gcode":
            raise web.HTTPNotFound()
        return web.Response(body=b"G28\nG1 X10\n")

    # SBC
    async def machine_connect(self, request):
        if request.query.get("password") != PASSWORD:
            raise web.HTTPForbidden()
        return web.json_response({"sessionKey": KEY})

    async def machine_model(self, request):
        if not self.authorised(request):
            raise web.HTTPUnauthorized()
        return web.json_response(self.model)

    async def machine_code(self, request):
        if not self.authorised(request):
            raise web.HTTPUnauthorized()
        self.codes.append(await request.text())
        return web.Response(text="")

    async def machine_directory(self, request):
        items = self.files.get(unquote(request.match_info["path"]))
        if items is None:
            raise web.HTTPNotFound()
        return web.json_response(items)

    async def rr_upload(self, request):
        """Like RRF: the body is the file; a crc32 that does not match is refused with err 1."""
        data = await request.read()
        if request.query.get("crc32") != format(zlib.crc32(data) & 0xFFFFFFFF, "x"):
            return web.json_response({"err": 1})
        self.uploads.append((request.query["name"], request.query.get("time"), data))
        return web.json_response({"err": 0})

    async def machine_put(self, request):
        self.uploads.append((unquote(request.match_info["path"]), request.query.get("timeModified"),
                             await request.read()))
        return web.Response(status=201)

    async def machine_file(self, request):
        if unquote(request.match_info["path"]) != "0:/gcodes/teile/Halter.gcode":
            raise web.HTTPNotFound()
        return web.Response(body=b"G28\n")


def with_duet(fake: FakeDuet, scenario, password=PASSWORD):
    async def main():
        server = TestServer(fake.app)
        await server.start_server()
        printer = RepRapPrinter({"id": "duet", "name": "Duet", "type": "reprap", "host": "127.0.0.1",
                                 "port": server.port, "password": password}, lambda s: None)
        try:
            return await scenario(printer)
        finally:
            await printer.close()
            await server.close()
    return asyncio.run(main())


def test_standalone_connect_poll_and_commands():
    fake = FakeDuet()

    async def scenario(p):
        await p.connect()
        await p.load()
        p.refresh()
        assert p.mode == "standalone" and p.state.status == "standby"
        fake.model["heat"]["heaters"][1]["current"] = 212.0          # live value
        fake.model["tools"][1]["heaters"] = [2]
        fake.model["move"]["extruders"][1]["filament"] = "PETG"     # non-live: needs the seqs counter
        fake.seqs["move"] += 1
        await p.poll()
        p.refresh()
        assert p.state.heaters[0].actual == 212.0 and p.state.filaments[1].material == "PETG"
        await p.set_temperature("T1", 215)
        await p.set_temperature("bed", 0)
        await p.set_fan("F0", 0.3)
        await p.jog("z", -0.5)
        await p.home()
        await p.extrude("T0", 10)
        try:
            await p.extrude("T1", 10)                                  # not the active tool
        except PrinterError as exc:
            refused = str(exc)
        await p.set_speed(3)
        await p.heaters_off()
        await p.start_print("teile/Halter's \"v2\".gcode")
        return refused
    refused = with_duet(fake, scenario)
    assert refused == "Wähle zuerst Kopf 2 am Drucker – AMPI wechselt keine Werkzeuge."
    assert fake.codes == [
        "M568 P1 S215\nM568 P1 A2", "M140 P0 S-273.15", "M106 P0 S0.30", "M120\nG91\nG1 Z-0.5 F6000\nM121",
        "G28", "M120\nM83\nG1 E10.0 F300\nM121", "M220 S124",
        "M568 P0 A0\nM568 P1 A0\nM140 P0 S-273.15\nM141 P0 S-273.15",
        'M32 "0:/gcodes/teile/Halter\'\'s ""v2"".gcode"']
    # Spaces and line breaks are percent-encoded like encodeURIComponent, never as "+"
    assert "+" not in "".join(fake.raw_queries) and "%20" in fake.raw_queries[0]


def test_cancel_pauses_first():
    fake = FakeDuet()

    async def scenario(p):
        await p.connect()
        p.state.status = "printing"
        task = asyncio.create_task(p.cancel())
        await asyncio.sleep(0.2)
        assert fake.codes == ["M25"]
        p.state.status = "paused"                                     # what the next poll would report
        await task
    with_duet(fake, scenario)
    assert fake.codes == ["M25", "M0"]


def test_files_and_download_standalone():
    fake = FakeDuet()

    async def scenario(p):
        await p.connect()
        files = await p.list_files()
        data = await p.download("teile/Halter.gcode")
        try:
            await p.download("fehlt.gcode")
        except PrinterError as exc:
            return files, data, str(exc)
    files, data, missing = with_duet(fake, scenario)
    assert [f["name"] for f in files] == ["teile/Halter.gcode", "Würfel.gcode"]      # newest first, subfolders
    assert files[0]["size"] == 10000 and files[0]["modified"] > files[1]["modified"]
    assert data == b"G28\nG1 X10\n" and missing == "Datei „fehlt.gcode“ gibt es auf dem Drucker nicht."


def test_wrong_password_is_explained():
    async def scenario(p):
        try:
            await p.connect()
        except PrinterError as exc:
            return str(exc)
    assert with_duet(FakeDuet(), scenario, password="falsch") == "Der Drucker hat das Passwort abgelehnt."
    assert with_duet(FakeDuet(sbc=True), scenario, password="falsch") == "Der Drucker hat das Passwort abgelehnt."


def test_sbc_mode():
    fake = FakeDuet(sbc=True)
    fake.model = printing(fake.model)

    async def scenario(p):
        await p.connect()
        await p.load()
        p.refresh()
        await p.pause()
        files = await p.list_files()
        data = await p.download("teile/Halter.gcode")
        return p.mode, p.state.status, p.state.progress, files, data
    mode, status, progress, files, data = with_duet(fake, scenario)
    assert (mode, status, progress) == ("sbc", "printing", 0.5)
    assert fake.codes == ["M25"]
    assert [f["name"] for f in files] == ["teile/Halter.gcode", "Würfel.gcode"] and data == b"G28\n"


# --- Compatibility report ------------------------------------------------
def test_report_is_anonymised_and_replays():
    cfg = {"name": "Werkstatt", "host": "192.168.1.50", "password": PASSWORD}
    report = report_from_reprap(cfg, printing(duet_model()), "standalone")
    text = dumps(report)
    for secret in (PASSWORD, "192.168.1.50", "werkstatt-duet", "be:ef", "08DLM", "Halter", "Geheimteil", "Peter"):
        assert secret not in text, secret
    assert report["software"] == {"firmware": "RepRapFirmware", "version": "3.7.1", "board": "MB6HC",
                                  "mode": "standalone"}
    assert report["object_model"]["job"]["file"]["fileName"] == "print-job.gcode"
    assert report["expected"] == summarize(replay(report)) and report["expected"]["status"] == "printing"
    assert json.loads(text)["kind"] == "reprap"


def test_upload_and_start_in_both_modes():
    async def scenario(p):
        await p.connect()
        await p.load()
        p.refresh()
        await p.upload("Würfel 2.gcode", b"G28\nG1 X10\n")
        await p.start_print("Würfel 2.gcode", mappings=None, leveling=True)
        try:
            await p.upload("teil.gcode.3mf", b"PK")
        except PrinterError as exc:
            return p.state.can_upload, str(exc)
    for fake in (FakeDuet(), FakeDuet(sbc=True)):
        upload_ok, refused = with_duet(fake, scenario)
        name, stamp, data = fake.uploads[0]
        assert upload_ok and name == "0:/gcodes/Würfel 2.gcode" and data == b"G28\nG1 X10\n" and len(stamp) == 19
        assert fake.codes[-1] == 'M32 "0:/gcodes/Würfel 2.gcode"' and "G-Code-Dateien" in refused


def test_a_refused_upload_is_reported():
    fake = FakeDuet()

    async def refuse(request):
        await request.read()
        return web.json_response({"err": 1})
    fake.rr_upload = refuse                       # the route calls the bound method looked up at start
    app = web.Application()
    for name in ("rr_connect", "rr_model", "rr_gcode", "rr_filelist", "rr_download"):
        app.router.add_get(f"/{name}", getattr(fake, name))
    app.router.add_post("/rr_upload", refuse)
    fake.app = app

    async def scenario(p):
        await p.connect()
        try:
            await p.upload("a.gcode", b"G28\n")
        except PrinterError as exc:
            return str(exc)
    assert with_duet(fake, scenario) == "Der Drucker hat die Datei nicht gespeichert (err 1)."
