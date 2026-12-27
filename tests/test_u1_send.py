"""Sending and printing on the Snapmaker U1: upload over Moonraker, a head for every filament (MAP_TABLE pairs sent
with server.files.start_local_print, as Snapmaker's own Moonraker offers it over the WebSocket), bed levelling, and a
G-code check that looks at the chosen heads.

The printer is the real U1 report in tests/fixtures (heads: PLA white, PETG black, PLA white, PLA magenta)."""

import asyncio
import copy
import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ampi.gcode_check import analyze
from ampi.hub import CheckBlocked, Hub
from ampi.monitor import Event
from ampi.printers.base import NotSupported, PrinterError
from ampi.printers.moonraker import MoonrakerPrinter
from tests.test_gcode import GOOD_BODY, coloured, orca_file

REPORT = json.loads((Path(__file__).parent / "fixtures" / "printers" / "snapmaker-u1.json").read_text(encoding="utf-8"))
TWO = GOOD_BODY.replace("M106 S255\n", "M106 S255\nT1\nM109 T1 S215\nG1 X10 Y60 E2.5 F3000\nT0\n", 1)
FILE = coloured(orca_file(TWO, model="Snapmaker U1", types="PLA;PLA"), "#FFFFFF;#D81B60")


def u1(on_update=lambda s: None, status=None) -> MoonrakerPrinter:
    """A U1 as AMPI sees it after connecting; G-code it would send lands in driver.sent, WebSocket calls in calls."""
    driver = MoonrakerPrinter({"id": "u1", "name": "U1", "host": "127.0.0.1"}, on_update)
    status = copy.deepcopy(status or REPORT["status"])
    status["print_stats"] = {**status.get("print_stats", {}), "state": "standby", "filename": ""}
    driver._status = status
    driver._machine = {"model": "u1", "firmware": "2.0.0.205_20260914173503", "volume": [270, 270, 270],
                       "nozzle_diameter": 0.4, "bed": [0, 0, 270, 270]}
    driver.calls, driver.requests = [], []

    async def call(method, params=None, timeout=5.0):
        driver.calls.append((method, params, timeout))
        return driver.answer
    driver.answer = {"state": "success", "message": "Print started"}
    driver._call = call

    async def request(method, path, **kwargs):
        driver.requests.append((method, path, kwargs.get("params")))
        return {"result": "ok"}
    driver._request = request
    driver._apply()
    return driver


def tools(*specs):
    return [{"index": i, "material": m, "type": m, "color": c, "head": h} for i, m, c, h in specs]


# --- Which head prints which filament ------------------------------------------------
def test_the_proposal_follows_material_and_colour():
    driver = u1()
    assert [(f.slot, f.material, f.color) for f in driver.state.filaments][:4] == [
        ("0", "PLA Matte", "#FFFFFF"), ("1", "PETG", "#000000"), ("2", "PLA", "#FFFFFF"), ("3", "PLA", "#D81B60")]
    assert driver.state.can_upload and driver.remaps_gcode
    # filament 2 is magenta PLA: head 2 holds PETG, head 4 the magenta PLA
    assert driver.slot_proposal(tools((0, "PLA", "#FFFFFF", None), (1, "PLA", "#D81B60", None))) == {"0": "1", "1": "4"}
    # two white PLA filaments get the two white heads; T5 (beyond the four heads) is placed too
    assert driver.slot_proposal(tools((0, "PLA", "#FFFFFF", None), (5, "PLA", "#FFFFFF", None))) == {"0": "1", "5": "3"}
    # the slicer's own head wins when it holds the material in a fitting colour
    assert driver.slot_proposal(tools((0, "PLA", "#FFFFFF", 2))) == {"0": "3"}
    # a material no head holds stays on the slicer's head (the check then warns)
    assert driver.slot_proposal(tools((0, "ASA", "#FFFFFF", None))) == {"0": "1"}


def test_a_chosen_head_becomes_a_map_table_pair():
    driver = u1()
    two = tools((0, "PLA", "#FFFFFF", None), (1, "PLA", "#D81B60", None))
    assert driver.filament_mapping(two, None) == ([[0, 0], [1, 3]], ["Filament 1 → Kopf 1", "Filament 2 → Kopf 4"])
    assert driver.filament_mapping(two, {"1": 3})[0] == [[0, 0], [1, 2]]
    assert driver.mapped_heads([[0, 0], [1, 2]]) == {0: 0, 1: 2}
    with pytest.raises(PrinterError, match="keinen Kopf 5"):
        driver.filament_mapping(two, {"1": 5})
    with pytest.raises(PrinterError, match="Filament 3"):
        driver.filament_mapping(two, {"2": 1})
    driver.state.filaments[2].present = False
    with pytest.raises(PrinterError, match="Kopf 3 von U1 hat kein Filament"):
        driver.filament_mapping(two, {"1": 3})


def test_other_klipper_printers_send_without_a_head_choice(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        status = {k: v for k, v in REPORT["status"].items() if k != "defect_detection"}
        driver = u1(hub._on_state, status=status)
        driver._machine["model"] = ""
        driver._apply()
        hub.drivers["u1"], hub.states["u1"] = driver, driver.state
        sent = []

        async def upload(name, data):
            sent.append(name)
        driver.upload = upload
        message = await hub.send_file("u1", "zwei.gcode", FILE, start=True, leveling=True)
        try:
            await hub.send_file("u1", "zwei.gcode", FILE, start=True, mapping={"0": 1, "1": 4})
            refused = ""
        except PrinterError as exc:
            refused = str(exc)
        return driver, message, sent, refused
    driver, message, sent, refused = asyncio.run(scenario())
    assert driver.state.can_upload and not driver.remaps_gcode and driver.slot_proposal(tools()) == {}
    with pytest.raises(NotSupported):
        driver.filament_mapping(tools((0, "PLA", "#FFFFFF", None)), None)
    assert sent == ["zwei.gcode"] and "Filament" not in message                   # printed as sliced
    assert driver.requests == [("POST", "/printer/print/start", {"filename": "zwei.gcode"})] and not driver.calls
    assert "3MF" in refused                                                         # no head choice on plain Klipper


def test_klipper_takes_gcode_only():
    driver = u1()
    driver._machine["model"] = ""
    with pytest.raises(PrinterError, match="druckt G-Code-Dateien"):
        asyncio.run(driver.upload("teil.gcode.3mf", FILE))


# --- Upload and start ----------------------------------------------------------------
def test_upload_and_start_with_map_table_and_levelling():
    async def scenario():
        received = {}

        async def upload(request):
            form = await request.post()
            received.update(root=form["root"], name=form["file"].filename, size=len(form["file"].file.read()))
            return web.json_response({"result": {"item": {"path": form["file"].filename, "root": "gcodes"},
                                                 "action": "create_file"}})

        async def broken(request):
            return web.json_response({"error": {"message": "disk full"}}, status=507)

        app = web.Application()
        app.router.add_post("/server/files/upload", upload)
        async with TestServer(app) as server:
            driver = u1()
            driver.base = str(server.make_url("")).rstrip("/")
            await driver.upload("zwei.gcode", FILE)
            with pytest.raises(PrinterError, match="G-Code"):
                await driver.upload("zwei.gcode.3mf", FILE)                 # Klipper takes G-code only
            await driver.start_print("zwei.gcode", mappings=[[0, 0], [1, 3]], leveling=True)
            start = driver.calls[-1]
            driver.answer = {"state": "error", "message": "Printer is busy, cannot start print"}
            with pytest.raises(PrinterError, match="busy"):
                await driver.start_print("zwei.gcode", mappings=[[0, 0]], leveling=False)
            await driver.start_print("alt.gcode")                            # from the file list: plain start
            app2 = web.Application()
            app2.router.add_post("/server/files/upload", broken)
            async with TestServer(app2) as server2:
                driver.base = str(server2.make_url("")).rstrip("/")
                with pytest.raises(PrinterError, match="disk full"):
                    await driver.upload("zwei.gcode", FILE)
            await driver.close()
            return received, start, driver.requests
    received, start, requests = asyncio.run(scenario())
    assert received == {"root": "gcodes", "name": "zwei.gcode", "size": len(FILE)}
    method, params, timeout = start
    assert method == "server.files.start_local_print" and timeout >= 60
    assert params == {"path": "zwei.gcode", "options": {"map_table": "[[0,0],[1,3]]", "bed_level": 1, "flow_calibrate": 0}}
    assert requests == [("POST", "/printer/print/start", {"filename": "alt.gcode"})]


def test_the_file_name_reaches_moonraker_as_it_is():
    """Moonraker stores a file under the name of its upload part as written: aiohttp's default percent-encoding
    of that name stored “AMPI%20-%20…”, and the start with the real name then found no file."""
    name = "AMPI - Begrüßt \"V1\"_PLA.gcode"

    async def scenario():
        received = {}

        async def upload(request):
            received["raw"] = await request.read()
            return web.json_response({"result": {"item": {"path": name, "root": "gcodes"}, "action": "create_file"}})

        app = web.Application()
        app.router.add_post("/server/files/upload", upload)
        async with TestServer(app) as server:
            driver = u1()
            driver.base = str(server.make_url("")).rstrip("/")
            await driver.upload(name, FILE)
            await driver.close()
        return received["raw"]
    raw = asyncio.run(scenario())
    assert 'filename="AMPI - Begrüßt \\"V1\\"_PLA.gcode"'.encode() in raw      # quotes escaped, nothing encoded
    assert b"%20" not in raw and b"%C3" not in raw


# --- The check looks at the chosen heads -------------------------------------------------
def test_the_check_follows_the_chosen_heads():
    target = {"name": "U1", "kind": "moonraker", "model": "u1", "nozzles": 4,
              "filaments": [{"slot": "0", "label": "Kopf 1", "material": "PLA", "color": "#FFFFFF", "present": True},
                            {"slot": "1", "label": "Kopf 2", "material": "PLA", "color": "#D81B60",
                             "present": False},
                            {"slot": "2", "label": "Kopf 3", "material": "PLA", "color": "#FFFFFF", "present": True},
                            {"slot": "3", "label": "Kopf 4", "material": "PLA", "color": "#D81B60", "present": True}]}
    plain = analyze(FILE, "zwei.gcode", target)
    assert plain["verdict"] == "fehler" and "no_filament" in {f["code"] for f in plain["findings"]}   # head 2 empty
    mapped = analyze(FILE, "zwei.gcode", {**target, "head_map": {"0": 0, "1": 3}})
    assert "no_filament" not in {f["code"] for f in mapped["findings"]} and mapped["verdict"] != "fehler"
    shared = analyze(FILE, "zwei.gcode", {**target, "head_map": {"0": 0, "1": 0}})
    warning = next(f["text"] for f in shared["findings"] if f["code"] == "shared_head")
    assert warning.startswith("Filament 1, Filament 2 sollen mit Kopf 1 drucken")


def test_sending_checks_the_heads_it_will_use(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = u1(hub._on_state)
        driver.state.filaments[1].present = False                # head 2 empty: filament 2 must go elsewhere
        hub.drivers["u1"], hub.states["u1"] = driver, driver.state
        sent = []

        async def upload(name, data):
            sent.append(name)
        driver.upload = upload
        message = await hub.send_file("u1", "zwei.gcode", FILE, start=True, mapping={"0": 1, "1": 4}, leveling=True)
        try:
            await hub.send_file("u1", "zwei.gcode", FILE, start=True, mapping={"0": 1, "1": 2})
            blocked = None
        except (CheckBlocked, PrinterError) as exc:
            blocked = str(exc)
        return message, sent, driver.calls, blocked
    message, sent, calls, blocked = asyncio.run(scenario())
    assert sent == ["zwei.gcode"] and "Filament 2 → Kopf 4" in message
    assert calls[0][1]["options"] == {"map_table": "[[0,0],[1,3]]", "bed_level": 1, "flow_calibrate": 0}
    assert blocked and "Kopf 2" in blocked and len(calls) == 1            # the empty head is refused, nothing starts


# --- Pause, resume and cancel ----------------------------------------------------------
def test_pause_resume_and_cancel_wait_for_the_printers_macro():
    # Moonraker answers only when PAUSE, RESUME or CANCEL_PRINT has run; the U1's RESUME took longer than the 15 s
    # of other requests, and AMPI reported an internal error for a print that went on
    driver = u1()
    seen = []

    async def request(method, path, **kwargs):
        seen.append((method, path, kwargs["timeout"].total))
        return {"result": "ok"}
    driver._request = request

    async def scenario():
        await driver.pause()
        await driver.resume()
        await driver.cancel()
    asyncio.run(scenario())
    assert seen == [("POST", f"/printer/print/{what}", 300) for what in ("pause", "resume", "cancel")]


def test_a_print_is_charged_to_the_heads_it_was_started_on(tmp_path):
    # Filament 1 printed with head 3 and filament 2 with head 4: their spools pay, not those of heads 1 and 2 (filament
    # n → head n holds only for a print started without a map table)
    async def scenario():
        hub = Hub(tmp_path)
        driver = u1(hub._on_state)
        hub.drivers["u1"], hub.states["u1"] = driver, driver.state
        for slot in ("0", "1", "2", "3"):
            hub.spools.create({"name": f"Head {int(slot) + 1}", "net_weight": 1000, "printer_id": "u1", "slot": slot})

        async def upload(name, data): ...

        async def download(name):
            return FILE
        driver.upload, driver.download = upload, download
        await hub.send_file("u1", "zwei.gcode", FILE, start=True, mapping={"0": 3, "1": 4})
        assert hub._start_heads["u1"] == ("zwei.gcode", {0: 2, 1: 3})

        async def analyze(printer_id, filename, data=None):         # the test file's grams round to nothing
            return {"tools": [{"index": 0, "used_g": 4.0}, {"index": 1, "used_g": 2.0}]}
        hub.analyze_printer_file = analyze
        state = driver.state
        state.status, state.filename = "printing", "zwei.gcode"
        hub.jobs.on_event(Event("u1", "U1", "print_started", "info", "started"), state, hub.spools.assigned("u1"))
        state.status = "complete"
        await hub.handle_event(Event("u1", "U1", "print_finished", "info", "done"), state)
        for _ in range(20):
            await asyncio.sleep(0.05)
            if any(e["kind"] == "spool_used" for e in hub.events):
                break
        return {s["name"]: s["remaining"] for s in hub.spools.list()}
    left = asyncio.run(scenario())
    assert left == {"Head 1": 1000, "Head 2": 1000, "Head 3": 996, "Head 4": 998}

# --- Fans ----------------------------------------------------------------------------
def test_the_u1_part_fan_follows_the_active_head():
    # u1-klipper binds the active head's part fan to [fan] (each extruder's `fan` option); AMPI reads that binding
    # with the machine data and names the fan after the head it drives now
    driver = u1()
    settings = {"extruder": {"fan": "fan", "nozzle_diameter": 0.4}, "extruder1": {"fan": "fan_generic e1_fan"},
                "extruder2": {"fan": "fan_generic e2_fan"}, "extruder3": {"fan": "fan_generic e3_fan"}}

    async def request(method, path, **kwargs):
        driver.requests.append((method, path, kwargs.get("params")))
        if "configfile" in path:
            return {"result": {"status": {"configfile": {"settings": settings}}}}
        return {"result": {"software_version": "2.0.0.205_20260914173503"}}
    driver._request = request

    async def scenario():
        await driver._read_machine(list(REPORT["objects"]))
        driver._status["toolhead"] = {**driver._status.get("toolhead", {}), "extruder": "extruder2"}
        driver._apply()
        fans = [(f.id, f.label) for f in driver.state.fans if f.settable]    # the heater fans follow, read only
        await driver.set_fan("Bauteillüfter Kopf 3 (aktiv)", 50)
        await driver.set_fan("Bauteillüfter Kopf 2", 100)
        return fans
    fans = asyncio.run(scenario())
    assert driver._machine["fan_binding"]["extruder2"] == "fan_generic e2_fan"
    assert fans == [("fan_generic e1_fan", "Bauteillüfter Kopf 2"), ("fan", "Bauteillüfter Kopf 3 (aktiv)"),
                    ("fan_generic e3_fan", "Bauteillüfter Kopf 4"), ("fan_generic cavity_fan", "Kammerlüfter")]
    assert [r[2]["script"] for r in driver.requests if r[1] == "/printer/gcode/script"] == [
        "M106 S128", "SET_FAN_SPEED FAN=e1_fan SPEED=1.00"]


def test_the_send_card_can_ask_the_u1_for_its_flow_calibration(tmp_path):
    """FLOW_CALIBRATE=1 with start_local_print (u1-klipper print_task_config): the firmware then calibrates each head
    the first time it prints. Other Klipper printers have no such start parameter."""
    async def scenario():
        hub = Hub(tmp_path)
        driver = u1(hub._on_state)
        hub.drivers["u1"], hub.states["u1"] = driver, driver.state

        async def upload(name, data):
            pass
        driver.upload = upload
        await hub.send_file("u1", "zwei.gcode", FILE, start=True, mapping={"0": 1, "1": 4}, leveling=False,
                            flow_cali=True)
        return driver.state.can_flow_cali, driver.calls
    offered, calls = asyncio.run(scenario())
    assert offered
    assert calls[0][1]["options"] == {"map_table": "[[0,0],[1,3]]", "bed_level": 0, "flow_calibrate": 1}
