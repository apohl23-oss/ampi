"""Snapmaker U1 flow calibration (ADR 0004): FLOW_CALIBRATE of the active head, listed only with the command and
while the printer is idle, the script "T<n> A0\nFLOW_CALIBRATE" as a background task, progress from
machine_state_manager, the result from what the firmware says at the end (flow_calibrator.py: "Got pressure
advance", "abort calibration", "flow k is out of range"), not from the pressure advance alone.

The printer is the real U1 report in tests/fixtures/printers (firmware 2.0.0, standby, with gcode.commands and
machine_state_manager)."""

import asyncio
import copy
import json
import time
from pathlib import Path

import aiohttp
import pytest

from ampi.i18n import set_language
from ampi.printers.base import NotSupported, PrinterError
from ampi.printers.moonraker import MoonrakerPrinter, select_objects, u1_flow_outcome, u1_flow_targets

REPORT = json.loads((Path(__file__).parent / "fixtures" / "printers" / "snapmaker-u1.json").read_text(encoding="utf-8"))
FLOW_SCRIPT = "T2 A0\nFLOW_CALIBRATE"


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")     # the assertions below match the English texts
    set_language("en")
    yield
    set_language("de")


def u1(report=None, commands=None, model="u1", state="standby") -> MoonrakerPrinter:
    """A U1 as AMPI sees it after connecting: status from the report, commands from gcode.commands, print_stats in
    the given state. scripts collects the G-code passed to gcode(); say holds the lines the printer responds with
    while the script runs (as notify_gcode_response would bring them); release lets it finish; store is Moonraker's
    G-code store."""
    data = copy.deepcopy(report or REPORT)
    status = data["status"]
    status["print_stats"] = {**status.get("print_stats", {}), "state": state,
                             "filename": "" if state == "standby" else "box.gcode"}
    if commands is not None:
        status["gcode"] = {"commands": {k: {} for k in commands}}
    driver = MoonrakerPrinter({"id": "u1", "name": "U1", "host": "localhost"}, lambda s: None)
    driver._status = status
    driver._machine = {"model": model, "firmware": data["software"]["klipper"], "volume": [270, 270, 270],
                       "commands": list(((status.get("gcode") or {}).get("commands") or {}).keys())}
    driver.scripts, driver.say, driver.store, driver.paths = [], [], [], []
    driver.release = asyncio.Event()
    driver.error = None

    async def gcode(script, timeout=60, kind="internal"):
        assert kind == "flow"      # F2: the flow calibration names its window kind explicitly
        async with driver._term.owned(kind):   # the real gcode() opens exactly this window
            driver.scripts.append((script, timeout))
            await driver.release.wait()
            if driver._flow_run is not None:
                driver._flow_run["lines"].extend(driver.say)
            if driver.error is not None:
                raise PrinterError(driver.error)

    async def request(method, path, **kwargs):
        driver.paths.append(path)
        if path.startswith("/server/gcode_store"):
            return {"result": {"gcode_store": driver.store}}
        if path.endswith("gcode=commands"):
            return {"result": {"status": {"gcode": {"commands": {"FLOW_CALIBRATE": {}, "T0": {}}}}}}
        raise AssertionError(path)

    driver.gcode = gcode
    driver._request = request
    driver.refresh()
    return driver


async def finish(driver, *lines):
    driver.say = list(lines)
    driver.release.set()
    await driver._flow_task


# --- What the firmware says --------------------------------------------------------------------------------
@pytest.mark.parametrize("lines, expected", [
    (["// start flow calibration for extruder2", "// Got pressure advance: 0.020125"], (True, 0.020125, "")),
    (["// abort calibration: cancel_by_user"], (False, None, "The printer stopped the measurement (cancelled at the "
                                                             "printer).")),
    (["// abort calibration: generic"], (False, None, "The printer stopped the measurement (no reason given).")),
    (["// abort calibration: out_of_range", "// flow k is out of range, use default value:0.04"],
     (False, 0.04, "The measured value was out of range; the printer now uses the default of the material.")),
    (["// [flow_calibrate] flow calibration is disabled"],
     (False, None, "The printer did not measure because it is printing.")),
    (["// measure k: 0.05000", "// calculate next_k: 0.03000"], (None, None, "")),
    ([], (None, None, "")),
])
def test_the_outcome_comes_from_the_firmwares_closing_message(lines, expected):
    assert u1_flow_outcome(lines) == expected


# --- Listing ---------------------------------------------------------------------------------------------
def test_the_excerpt_lists_all_four_heads():
    driver = u1()
    assert driver.state.status == "standby"
    assert [c.kind for c in driver.state.calibrations] == ["flow_dynamics"]
    found = driver.state.calibrations[0]
    assert found.label == "Flow dynamics (pressure advance)"
    assert found.targets == [{"id": t, "label": f"Head {n}"}
                             for n, t in enumerate(["extruder", "extruder1", "extruder2", "extruder3"], 1)]
    assert (found.heats, found.moves, found.clear_plate, found.minutes, found.needs_apply) == (True, True, False, 4,
                                                                                                False)
    assert "purge position" in found.note and "every print start" in found.note


def test_select_objects_subscribes_machine_state_manager():
    objects = REPORT["objects"]
    assert "machine_state_manager" in objects
    assert "machine_state_manager" in select_objects(objects)


def test_only_heads_with_filament_are_listed():
    report = copy.deepcopy(REPORT)
    report["status"]["print_task_config"]["filament_type"] = ["PLA", "NONE", "", "PETG"]
    report["status"]["filament_motion_sensor e3_filament"]["filament_detected"] = False
    driver = u1(report)
    assert [t["id"] for t in driver.state.calibrations[0].targets] == ["extruder"]
    report["status"]["filament_motion_sensor e3_filament"]["filament_detected"] = True
    assert [t["id"] for t in u1(report).state.calibrations[0].targets] == ["extruder", "extruder3"]
    assert u1_flow_targets(REPORT["status"])[2] == {"id": "extruder2", "label": "Head 3"}


def test_a_disabled_runout_sensor_does_not_hide_its_head():
    status = copy.deepcopy(REPORT["status"])          # the firmware only checks an enabled sensor
    status["filament_motion_sensor e1_filament"] = {"filament_detected": False, "enabled": False}
    assert "extruder1" in [t["id"] for t in u1_flow_targets(status)]
    status["filament_motion_sensor e1_filament"]["enabled"] = True
    assert "extruder1" not in [t["id"] for t in u1_flow_targets(status)]


def test_no_calibrations_without_the_command_or_on_other_printers():
    assert u1(commands=["T0", "T1", "G28"]).state.calibrations == []
    assert u1(commands=[]).state.calibrations == []
    assert u1(model="").state.calibrations == []


def test_no_calibrations_while_printing():
    driver = u1()
    driver._status["print_stats"] = {"state": "printing", "filename": ""}
    driver.refresh()
    assert driver.state.status == "printing"
    assert driver.state.calibrations == []
    driver._status["print_stats"]["state"] = "paused"
    driver._status["pause_resume"] = {"is_paused": True}
    driver.refresh()
    assert driver.state.status == "paused"
    assert driver.state.calibrations == []


def test_no_calibrations_while_the_printer_runs_a_routine_of_its_own():
    driver = u1()
    driver._status["machine_state_manager"] = {"main_state": 3, "action_code": 0}    # e.g. bed levelling
    driver.refresh()
    assert driver.state.status == "standby"
    assert driver.state.calibrations == [] and driver.state.calibration is None

    async def scenario():
        with pytest.raises(PrinterError, match="ready"):
            await driver.calibrate("flow_dynamics", "extruder2")
        assert driver.scripts == []

    asyncio.run(scenario())


def test_the_commands_are_asked_again_when_they_were_not_readable():
    async def scenario():
        driver = u1()
        driver._machine["commands"] = None        # the query at connect failed
        driver.refresh()
        assert driver.state.calibrations == []
        await driver._commands_task
        assert [c.kind for c in driver.state.calibrations] == ["flow_dynamics"]
        assert driver.paths == ["/printer/objects/query?gcode=commands"]
        driver._machine["commands"] = None
        driver.refresh()                           # not again within a minute
        assert driver.paths == ["/printer/objects/query?gcode=commands"]

    asyncio.run(scenario())


# --- Starting and finishing --------------------------------------------------------------------------------
def test_calibrate_runs_the_script_as_a_background_task():
    async def scenario():
        driver = u1()
        await driver.calibrate("flow_dynamics", "extruder2")
        # returned at once, before the printer answered
        entry = driver.state.calibration
        assert (entry["kind"], entry["target"], entry["target_label"]) == ("flow_dynamics", "extruder2", "Head 3")
        assert entry["label"] == "Flow dynamics (pressure advance)"
        assert entry["text"] == "Switching to Head 3 …"
        assert entry["since"] > 0
        assert driver.state.calibrations == []
        with pytest.raises(PrinterError, match="running already"):
            await driver.calibrate("flow_dynamics", "extruder")
        await asyncio.sleep(0)
        assert driver.scripts == [(FLOW_SCRIPT, 1200)]
        # machine_state_manager: main_state 4, action_code 322 = head 3 flow calibrating
        driver._status["machine_state_manager"] = {"main_state": 4, "action_code": 322}
        driver.refresh()
        assert driver.state.calibration["text"] == "Measuring pressure advance of Head 3"
        assert driver.state.calibration["since"] == entry["since"]
        driver._status["extruder2"]["pressure_advance"] = 0.05      # a test value of the run, not the result
        await finish(driver, "// measure k: 0.05000", "// Got pressure advance: 0.020125")
        result = driver.state.calibration_result
        assert driver.state.calibration is None
        assert result["ok"] is True and result["text"] == "" and result["value"] == "K 0.0201"
        assert (result["kind"], result["target"], result["target_label"]) == ("flow_dynamics", "extruder2", "Head 3")
        assert (result["applyable"], result["applied"]) == (False, True)
        assert result["at"] > 0
        with pytest.raises(NotSupported):
            await driver.apply_calibration()
        # the printer still reports the run: it is not shown again, and nothing can start yet
        driver.refresh()
        assert driver.state.calibration is None and driver.state.calibrations == []
        driver._status["machine_state_manager"] = {"main_state": 0, "action_code": 0}
        driver.refresh()
        assert [c.kind for c in driver.state.calibrations] == ["flow_dynamics"]
        assert driver.state.calibration_result == result      # kept across updates

    asyncio.run(scenario())


def test_the_value_comes_from_the_head_that_was_calibrated():
    async def scenario():
        driver = u1()
        await driver.calibrate("flow_dynamics", "extruder")
        await asyncio.sleep(0)
        assert driver.scripts[0][0] == "T0 A0\nFLOW_CALIBRATE"
        await finish(driver, "// Got pressure advance: 0.03215")
        assert driver.state.calibration_result["value"] == "K 0.0321"
        assert driver.state.calibration_result["ok"] is True

    asyncio.run(scenario())


def test_a_failed_calibration_shows_the_printers_message():
    async def scenario():
        driver = u1()
        driver.error = "e2_filament runout"
        await driver.calibrate("flow_dynamics", "extruder2")
        await asyncio.sleep(0)
        await finish(driver)
        result = driver.state.calibration_result
        assert result["ok"] is False
        assert result["text"] == "e2_filament runout"
        assert result["value"] == "" and result["applied"] is False and result["applyable"] is False
        assert driver.state.calibration is None

    asyncio.run(scenario())


def test_a_run_cancelled_at_the_printer_is_no_success_although_the_value_changed():
    async def scenario():
        driver = u1()
        await driver.calibrate("flow_dynamics", "extruder3")
        await asyncio.sleep(0)
        driver._status["extruder3"]["pressure_advance"] = 0.05       # the last test value stays set
        await finish(driver, "// measure k: 0.05000", "// abort calibration: cancel_by_user")
        result = driver.state.calibration_result
        assert (result["ok"], result["applied"], result["value"]) == (False, False, "")
        assert result["text"] == "The printer stopped the measurement (cancelled at the printer)."

    asyncio.run(scenario())


def test_an_out_of_range_measurement_reports_the_default_value():
    async def scenario():
        driver = u1()
        await driver.calibrate("flow_dynamics", "extruder1")
        await asyncio.sleep(0)
        await finish(driver, "// abort calibration: out_of_range", "// flow k is out of range, use default value:0.04")
        result = driver.state.calibration_result
        assert (result["ok"], result["applied"], result["value"]) == (False, False, "K 0.0400")
        assert "out of range" in result["text"]

    asyncio.run(scenario())


def test_the_result_is_read_from_moonrakers_store_when_the_websocket_missed_it():
    async def scenario():
        driver = u1()
        driver.store = [{"message": "FLOW_CALIBRATE", "type": "command"},
                        {"message": "// abort calibration: cancel_by_user", "type": "response"},
                        {"message": "T2 A0\nFLOW_CALIBRATE", "type": "command"},
                        {"message": "// Got pressure advance: 0.0187", "type": "response"}]
        await driver.calibrate("flow_dynamics", "extruder2")
        await asyncio.sleep(0)
        await finish(driver)                        # no response reached AMPI during the run
        result = driver.state.calibration_result
        assert (result["ok"], result["value"]) == (True, "K 0.0187")
        assert driver.paths[-1] == "/server/gcode_store?count=200"
        driver.store, driver.release = [], asyncio.Event()
        await driver.calibrate("flow_dynamics", "extruder2")
        await asyncio.sleep(0)
        await finish(driver)
        result = driver.state.calibration_result
        assert result["ok"] is False and "could not read the result" in result["text"]

    asyncio.run(scenario())


def test_the_printers_responses_are_collected_only_during_a_run():
    class Message:
        type = aiohttp.WSMsgType.TEXT

        def __init__(self, data):
            self.data = data

        def json(self):
            return self.data

    class Socket:
        def __init__(self, messages):
            self.messages = messages

        async def send_json(self, data):
            pass

        def __aiter__(self):
            return self._iterate()

        async def _iterate(self):
            for message in self.messages:
                yield Message(message)

    async def scenario():
        driver = u1()
        line = {"jsonrpc": "2.0", "method": "notify_gcode_response", "params": ["// Got pressure advance: 0.0199"]}
        await driver._listen(Socket([line]), [])
        await driver.calibrate("flow_dynamics", "extruder2")
        await asyncio.sleep(0)     # the flow task runs and opens its flow-owned window (F2)
        await driver._listen(Socket([line]), [])
        assert driver._flow_run["lines"] == ["// Got pressure advance: 0.0199"]
        driver.release.set()
        await driver._flow_task
        assert driver.state.calibration_result["value"] == "K 0.0199"

    asyncio.run(scenario())


def test_a_print_that_starts_before_the_script_is_sent_stops_the_calibration():
    async def scenario():
        driver = u1()
        await driver.calibrate("flow_dynamics", "extruder2")
        driver._status["print_stats"] = {"state": "printing", "filename": "box.gcode"}
        driver.refresh()
        await driver._flow_task
        assert driver.scripts == []
        result = driver.state.calibration_result
        assert result["ok"] is False and "ready" in result["text"]
        assert driver.state.calibration is None

    asyncio.run(scenario())


def test_stop_ends_the_wait_and_clears_the_run():
    async def scenario():
        driver = u1()
        await driver.calibrate("flow_dynamics", "extruder2")
        await asyncio.sleep(0)
        task = driver._flow_task
        await driver.stop()
        assert task.cancelled()
        assert driver._flow_task is None and driver._flow_run is None
        assert driver.state.calibration is None

    asyncio.run(scenario())


def test_a_run_started_at_the_printer_keeps_its_start_time():
    driver = u1()
    driver._status["machine_state_manager"] = {"main_state": 4, "action_code": 322}
    driver.refresh()
    entry = driver.state.calibration
    assert (entry["target"], entry["target_label"]) == ("extruder2", "Head 3")
    assert entry["text"] == "Measuring pressure advance of Head 3"
    assert driver.state.calibrations == []
    time.sleep(0.01)
    driver._status["extruder2"]["temperature"] = 215.0
    driver.refresh()
    assert driver.state.calibration["since"] == entry["since"]
    driver._status["machine_state_manager"] = {"main_state": 4, "action_code": 0}
    driver.refresh()
    assert driver.state.calibration is None       # action_code does not name the head
    assert driver.state.calibrations == []        # main_state 4: still calibrating
    driver._status["machine_state_manager"] = {"main_state": 0, "action_code": 0}
    driver.refresh()
    assert driver.state.calibration is None and driver.state.calibration_result is None
    assert [c.kind for c in driver.state.calibrations] == ["flow_dynamics"]


def test_calibrate_checks_the_request():
    async def scenario():
        driver = u1()
        with pytest.raises(NotSupported):
            await u1(commands=["T0"]).calibrate("flow_dynamics", "extruder")
        with pytest.raises(PrinterError, match="no such calibration"):
            await driver.calibrate("bed_mesh", "extruder")
        with pytest.raises(PrinterError, match="not offered"):
            await driver.calibrate("flow_dynamics", "extruder9")
        report = copy.deepcopy(REPORT)
        report["status"]["print_task_config"]["filament_type"][1] = "NONE"
        report["status"]["filament_motion_sensor e2_filament"]["filament_detected"] = False
        with pytest.raises(PrinterError, match="not offered"):
            await u1(report).calibrate("flow_dynamics", "extruder1")
        with pytest.raises(PrinterError, match="not offered"):
            await u1(report).calibrate("flow_dynamics", "extruder2")
        with pytest.raises(PrinterError, match="ready"):
            await u1(state="printing").calibrate("flow_dynamics", "extruder2")
        assert driver.scripts == [] and driver.state.calibration is None

    asyncio.run(scenario())


def test_a_calibration_starts_after_a_finished_print_too():
    async def scenario():
        driver = u1(state="complete")
        assert driver.state.status == "complete"
        assert [c.kind for c in driver.state.calibrations] == ["flow_dynamics"]
        await driver.calibrate("flow_dynamics", "extruder1")
        await asyncio.sleep(0)
        assert driver.scripts == [("T1 A0\nFLOW_CALIBRATE", 1200)]
        await finish(driver, "// Got pressure advance: 0.0251")

    asyncio.run(scenario())
