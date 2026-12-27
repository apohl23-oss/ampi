"""The AI (and MCP) start a stored file on the Snapmaker U1 with a head assignment: see TASK.md."""
import asyncio
import json

import pytest

from ampi import mcp
from ampi.hub import Hub
from ampi.printers.base import PrinterError
from ampi.printers import bambu_files
from tests.test_bambu_send import a1, sliced_3mf
from tests.test_gcode import GOOD_BODY, coloured, orca_file
from tests.test_u1_send import FILE, REPORT, u1

PETG = coloured(orca_file(GOOD_BODY, model="Snapmaker U1", types="PETG"), "#000000")


def hub_with_u1(tmp_path, data: bytes, status=None):
    hub = Hub(tmp_path)
    driver = u1(lambda s: None, status=status)      # built outside a loop: the hub takes the state once it is set
    hub.drivers["u1"], hub.states["u1"] = driver, driver.state

    async def download(filename):
        return data
    driver.download = download
    return hub, driver


def test_the_ai_starts_a_stored_u1_file_on_the_head_with_its_material(tmp_path):
    hub, driver = hub_with_u1(tmp_path, PETG)
    report = asyncio.run(hub.analyze_printer_file("u1", "petg.gcode", PETG))
    assert report["verdict"] != "fehler", report.get("findings")

    async def scenario():
        reply = await hub.assistant.run_tool("start_print", {"printer": "u1", "file": "petg.gcode"})
        pending = next(iter(hub.pending.values()))
        before = list(driver.calls)
        message = await hub.confirm(pending.id)
        return reply, pending, before, message

    reply, pending, before, _message = asyncio.run(scenario())
    assert reply["done"] is False
    assert "Filament 1 → Kopf 2" in pending.description
    assert before == [] and driver.requests == []
    assert driver.calls[-1][:2] == ("server.files.start_local_print",
                                    {"path": "petg.gcode", "options": {"map_table": "[[0,1]]", "bed_level": 1, "flow_calibrate": 0}})
    assert not any("/printer/print/start" in r[1] for r in driver.requests)
    assert hub._start_heads["u1"] == ("petg.gcode", {0: 1})


def test_the_ai_takes_the_head_the_user_names(tmp_path):
    hub, driver = hub_with_u1(tmp_path, FILE)

    async def scenario():
        reply = await hub.assistant.run_tool("start_print", {"printer": "u1", "file": "zwei.gcode",
                                                             "slots": [{"filament": 1, "slot": "kopf  3"}]})
        pending = next(iter(hub.pending.values()))
        await hub.confirm(pending.id)
        return reply, pending

    reply, pending = asyncio.run(scenario())
    assert reply["done"] is False
    assert "Filament 1 → Kopf 3" in pending.description
    start = driver.calls[-1]
    assert start[0] == "server.files.start_local_print"
    table = json.loads(start[1]["options"]["map_table"])
    assert table[0] == [0, 2]


def test_a_named_slot_must_be_one_of_the_printer(tmp_path):
    async def scenario():
        hub, _driver = hub_with_u1(tmp_path, FILE)
        number = await hub.assistant.run_tool("start_print", {"printer": "u1", "file": "zwei.gcode",
                                                              "slots": [{"filament": 1, "slot": "2"}]})
        assert not hub.pending and "Kopf 1, Kopf 2" in number.get("error", "")
        three = await hub.assistant.run_tool("start_print", {"printer": "u1", "file": "zwei.gcode",
                                                             "slots": [{"filament": 3, "slot": "Kopf 1"}]})
        assert not hub.pending and "Filament 3" in three.get("error", "")
        hub.driver("u1").state.filaments[2].present = False
        empty = await hub.assistant.run_tool("start_print", {"printer": "u1", "file": "zwei.gcode",
                                                             "slots": [{"filament": 1, "slot": "Kopf 3"}]})
        assert not hub.pending and empty.get("error")
        flag = await hub.assistant.run_tool("start_print", {"printer": "u1", "file": "zwei.gcode",
                                                            "slots": [{"filament": True, "slot": "Kopf 1"}]})
        assert not hub.pending and "Zahl" in flag.get("error", "")
        half = await hub.assistant.run_tool("start_print", {"printer": "u1", "file": "zwei.gcode",
                                                            "slots": [{"filament": 1.5, "slot": "Kopf 1"}]})
        assert not hub.pending and "Zahl" in half.get("error", "")
        return number, three, empty

    number, three, empty = asyncio.run(scenario())
    assert number.get("error") and three.get("error") and empty.get("error")


def test_a_stored_u1_file_starts_with_the_heads_chosen_in_the_check(tmp_path):
    async def scenario():
        hub, driver = hub_with_u1(tmp_path, FILE)
        message = await hub.perform("u1", "start_print", {"file": "zwei.gcode", "mapping": {"0": 1, "1": 4},
                                                          "leveling": True})
        first = driver.calls[-1][:2]
        await hub.perform("u1", "start_print", {"file": "zwei.gcode", "mapping": {"0": 1, "1": 4},
                                                "flow_cali": True})       # the send card's flow calibration
        return first, driver, message

    first, driver, message = asyncio.run(scenario())
    assert first == ("server.files.start_local_print",
                     {"path": "zwei.gcode", "options": {"map_table": "[[0,0],[1,3]]", "bed_level": 1, "flow_calibrate": 0}})
    assert driver.calls[-1][1]["options"] == {"map_table": "[[0,0],[1,3]]", "bed_level": 0, "flow_calibrate": 1}
    assert "Filament 2 → Kopf 4" in message


def test_other_printers_start_as_before(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        status = {k: v for k, v in REPORT["status"].items() if k != "defect_detection"}
        driver = u1(hub._on_state, status=status)
        driver._machine["model"] = ""
        driver._apply()
        hub.drivers["u1"], hub.states["u1"] = driver, driver.state
        params = await hub.start_proposal("u1", "part.gcode")
        try:
            await hub.start_proposal("u1", "part.gcode", [{"filament": 1, "slot": "x"}])
            refused = None
        except PrinterError as exc:
            refused = str(exc)
        return driver, params, refused

    driver, params, refused = asyncio.run(scenario())
    assert not driver.remaps_gcode and params == {"file": "part.gcode"}
    assert refused


def test_mcp_start_print_proposes_the_heads(tmp_path):
    async def scenario():
        hub, _driver = hub_with_u1(tmp_path, PETG)
        answer = await mcp.call_tool(hub, "start_print", {"printer": "u1", "file": "petg.gcode"}, "full")
        pending = next(iter(hub.pending.values()))
        return answer, pending

    answer, pending = asyncio.run(scenario())
    assert not answer.get("isError")
    assert "Filament 1 → Kopf 2" in pending.description


def test_the_ai_is_told_of_check_errors_before_anybody_is_asked(tmp_path):
    # sliced for another printer (a Bambu model) and too big for the U1's bed
    big = coloured(orca_file(GOOD_BODY, model="Bambu Lab A1 mini", types="PETG", area="0x0,500x0,500x500,0x500"),
                   "#000000")

    async def scenario():
        hub, driver = hub_with_u1(tmp_path, big)
        reply = await hub.assistant.run_tool("start_print", {"printer": "u1", "file": "big.gcode"})
        return reply, list(hub.pending), driver.calls

    reply, pending, calls = asyncio.run(scenario())
    assert "G-Code-Prüfung" in reply.get("error", "") and not pending
    assert not any(c[0] == "server.files.start_local_print" for c in calls)


def test_a_file_changed_after_the_proposal_is_not_started(tmp_path):
    async def scenario():
        hub, driver = hub_with_u1(tmp_path, PETG)
        await hub.assistant.run_tool("start_print", {"printer": "u1", "file": "petg.gcode"})
        pending = next(iter(hub.pending.values()))

        async def download(filename):
            return FILE                                 # two filaments now
        driver.download = download
        message = await hub.confirm(pending.id)
        return message, driver.calls

    message, calls = asyncio.run(scenario())
    assert "geändert" in message
    assert not any(c[0] == "server.files.start_local_print" for c in calls)


def test_the_ai_proposes_ams_trays_for_a_stored_bambu_3mf(tmp_path, monkeypatch):
    monkeypatch.setattr(bambu_files, "fetch_file", lambda host, code, path: sliced_3mf())
    monkeypatch.setattr(bambu_files, "upload_file", lambda *a: pytest.fail("a file on the card is not sent again"))

    async def scenario():
        hub = Hub(tmp_path)
        printer = a1()
        hub.drivers["a1"], hub.states["a1"] = printer, printer.state
        reply = await hub.assistant.run_tool("start_print", {"printer": "a1", "file": "cache/plate.gcode.3mf"})
        pending = next(iter(hub.pending.values()))
        return reply, pending

    reply, pending = asyncio.run(scenario())
    assert reply["done"] is False
    assert isinstance(pending.params.get("mapping"), dict) and pending.params.get("slots")
    assert "Filament 1 → " in pending.description
