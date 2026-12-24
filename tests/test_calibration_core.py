"""The shared core of calibrations (ADR 0004), printer questions and macros (ADR 0005): the checks in base.py, the
risks in policy.py, the hub's describe/perform with the demo printer and a fake driver, the monitor's event and the
macros route. The drivers' own commands are tested with each driver."""

import asyncio
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import i18n, policy
from ampi.assistant import CRITICAL
from ampi.config import DEFAULTS
from ampi.hub import Hub
from ampi.model import Calibration, PrinterState
from ampi.monitor import Monitor
from ampi.printers import PrinterError, create_driver
from ampi.printers import demo as demo_module
from ampi.printers.base import check_calibration, check_prompt_answer
from ampi.web import create_app
from tests.test_server import FakeDriver, add_fake_printer

HEADS = [{"id": "extruder", "label": "Head 1"}, {"id": "extruder1", "label": "Head 2"}]


@pytest.fixture(autouse=True)
def english(monkeypatch):
    """The messages are matched in English (conftest.py switches back to German afterwards); a Hub reads the
    language again, so the environment says English too."""
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


def ready_state(**kw) -> PrinterState:
    state = PrinterState("p", "Printer", "moonraker", online=True, status="standby")
    state.calibrations = [Calibration("flow_dynamics", "Flow dynamics", HEADS),
                          Calibration("bed_mesh", "Bed mesh", clear_plate=True, heats=False),
                          Calibration("flow_ratio", "Flow ratio", available=False, note="Only in the slicer.")]
    for key, value in kw.items():
        setattr(state, key, value)
    return state


# --- check_calibration -------------------------------------------------------------------------------------------

def test_a_calibration_names_a_listed_routine_and_target():
    calibration, target = check_calibration(ready_state(), "flow_dynamics", "extruder1", None)
    assert calibration.kind == "flow_dynamics" and target == HEADS[1]
    calibration, target = check_calibration(ready_state(status="complete"), "bed_mesh", None, True)
    assert calibration.kind == "bed_mesh" and target is None


@pytest.mark.parametrize("change, kind, target, plate, words", [
    ({"status": "printing"}, "flow_dynamics", "extruder", None, "ready"),
    ({"status": "paused"}, "flow_dynamics", "extruder", None, "ready"),
    ({"online": False}, "flow_dynamics", "extruder", None, "ready"),
    ({"calibration": {"kind": "bed_mesh"}}, "flow_dynamics", "extruder", None, "running already"),
    ({"preheat": {"target": 60}}, "flow_dynamics", "extruder", None, "preheating"),
    ({}, "heater_tune", None, None, "no such calibration"),
    ({}, "flow_ratio", None, None, "Only in the slicer"),
    ({}, "flow_dynamics", "extruder3", None, "Head 1, Head 2"),
    ({}, "flow_dynamics", None, None, "choose one of"),
    ({}, "bed_mesh", None, None, "build plate is clear"),
    ({}, "bed_mesh", None, "yes", "build plate is clear"),     # only a real True confirms the plate
])
def test_a_calibration_is_refused_when_it_does_not_fit(change, kind, target, plate, words):
    with pytest.raises(PrinterError, match=words):
        check_calibration(ready_state(**change), kind, target, plate)


# --- check_prompt_answer -----------------------------------------------------------------------------------------

def prompt_state(**prompt) -> PrinterState:
    return ready_state(prompt={"id": "7", "title": "Probe", "message": "Insert the probe", **prompt})


def test_answers_to_a_question_are_checked_against_its_kind():
    assert check_prompt_answer(prompt_state(kind="ok"), "7", "ok") == "ok"
    assert check_prompt_answer(prompt_state(kind="ok_cancel"), 7, "cancel") == "cancel"
    assert check_prompt_answer(prompt_state(kind="info", cancel=True), "7", "cancel") == "cancel"
    assert check_prompt_answer(prompt_state(kind="choice", choices=["PLA", "PETG"]), "7", 1) == 1
    assert check_prompt_answer(prompt_state(kind="int", min=0, max=10), "7", "4") == 4
    assert check_prompt_answer(prompt_state(kind="float", min=0.1, max=2), "7", 0.25) == 0.25
    assert check_prompt_answer(prompt_state(kind="text", max=8), "7", "Spool 2") == "Spool 2"


@pytest.mark.parametrize("prompt, prompt_id, answer, words", [
    ({"kind": "ok"}, "8", "ok", "no longer asks"),                       # the question changed meanwhile
    ({"kind": "ok"}, "7", "cancel", "cannot be cancelled"),
    ({"kind": "ok"}, "7", 1, "no answer"),
    ({"kind": "choice", "choices": ["A", "B"]}, "7", 2, "no answer"),
    ({"kind": "choice", "choices": ["A", "B"]}, "7", True, "no answer"),  # a bool is no index
    ({"kind": "int", "min": 0, "max": 10}, "7", 11, "between 0 and 10"),
    ({"kind": "int"}, "7", 2.5, "no answer"),
    ({"kind": "float"}, "7", float("nan"), "no answer"),
    ({"kind": "text"}, "7", "two\nlines", "no answer"),
    ({"kind": "text", "max": 999}, "7", "x" * 201, "no answer"),         # never longer than MAX_PROMPT_TEXT
    ({"kind": "text", "min": 3}, "7", "ab", "no answer"),
])
def test_answers_that_do_not_fit_the_question_are_refused(prompt, prompt_id, answer, words):
    with pytest.raises(PrinterError, match=words):
        check_prompt_answer(prompt_state(**prompt), prompt_id, answer)


def test_no_question_no_answer():
    with pytest.raises(PrinterError, match="no longer asks"):
        check_prompt_answer(ready_state(), "7", "ok")


# --- policy and who may use the actions --------------------------------------------------------------------------

def test_the_new_actions_carry_their_risk_and_stay_away_from_the_ai():
    assert policy.risk("calibrate", {"kind": "flow_dynamics"}) == policy.HEAT
    assert policy.risk("run_macro", {"macro": "0:/macros/x.g"}) == policy.HEAT
    assert policy.risk("answer_prompt", {"answer": "ok"}) == policy.MOVE
    assert policy.risk("answer_prompt", {"answer": "cancel"}) == policy.SAFE
    assert {"calibrate", "apply_calibration", "answer_prompt", "run_macro"} <= set(CRITICAL)
    locked = ready_state()
    assert policy.refusal(locked, "calibrate", {}, lock={"reason": "maintenance"}, now=time.time())
    assert not policy.refusal(locked, "answer_prompt", {"answer": "cancel"}, lock={"reason": "x"}, now=time.time())


# --- the demo printer through the hub ----------------------------------------------------------------------------

def add_demo(hub: Hub, model: str, scenario: str = "idle"):
    driver = create_driver({"id": "d", "name": "Demo", "type": "demo", "model": model, "scenario": scenario},
                           hub._on_state)
    driver.refresh()
    hub.drivers["d"], hub.states["d"] = driver, driver.state
    return driver


def test_a_demo_calibration_runs_and_reports_through_the_hub(tmp_path, monkeypatch):
    async def scenario():
        hub = Hub(tmp_path)
        x1 = add_demo(hub, "x1")
        assert [c.kind for c in x1.state.calibrations] == ["flow_dynamics"] and x1.state.calibrations[0].multi
        driver = add_demo(hub, "u1")
        kinds = {c.kind: c for c in driver.state.calibrations}
        assert set(kinds) == {"flow_dynamics"} and not kinds["flow_dynamics"].needs_apply
        head = kinds["flow_dynamics"].targets[1]
        params = {"kind": "flow_dynamics", "target": head["id"], "plate_clear": False}
        text = await hub.describe("d", "calibrate", params)
        assert head["label"] in text
        await hub.perform("d", "calibrate", params)
        driver.refresh()
        assert driver.state.status == "busy" and driver.state.calibration["target"] == head["id"]
        with pytest.raises(PrinterError):
            await hub.describe("d", "calibrate", params)
        monkeypatch.setattr(demo_module, "CALIBRATION_S", 0.0)
        driver.refresh()
        result = driver.state.calibration_result
        assert result["ok"] and result["applied"] and not result["applyable"] and result["value"] == "K 0.032"
        with pytest.raises(PrinterError, match="no calibration result"):
            await hub.describe("d", "apply_calibration", {})

    asyncio.run(scenario())


def test_a_result_that_needs_keeping_is_kept_through_the_hub(tmp_path):
    """RepRapFirmware heater tuning: the result is used at once, M500 keeps it (ADR 0004)."""
    from tests.test_reprap_calibration import driver as duet

    async def scenario():
        hub = Hub(tmp_path)
        printer = duet()
        printer.on_update = hub._on_state
        hub.drivers["d"], hub.states["d"] = printer, printer.state
        params = {"kind": "heater_tune", "target": "H0@80", "plate_clear": False}
        assert "Bed · 80 °C" in await hub.describe("d", "calibrate", params)
        await hub.perform("d", "calibrate", params)
        heater = printer.object_model["heat"]["heaters"][0]
        heater["state"] = "tuning"
        printer.refresh()
        heater.update(state="off", model={**heater["model"], "heatingRate": 0.9})
        printer.refresh()
        result = printer.state.calibration_result
        assert result["ok"] and result["applyable"] and not result["applied"]
        assert "heating 0.90" in await hub.describe("d", "apply_calibration", {})
        await hub.perform("d", "apply_calibration", {})
        assert printer.codes == ["M303 H0 S80", "M500"] and printer.state.calibration_result["applied"]
        with pytest.raises(PrinterError, match="no calibration result"):
            await hub.describe("d", "apply_calibration", {})

    asyncio.run(scenario())


def test_a_printing_demo_printer_offers_no_calibration(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_demo(hub, "u1", "printing")
        assert driver.state.calibrations == []
        with pytest.raises(PrinterError, match="ready"):
            await hub.describe("d", "calibrate", {"kind": "flow_dynamics", "target": "extruder"})

    asyncio.run(scenario())


# --- the monitor's event -----------------------------------------------------------------------------------------

def test_a_new_calibration_result_is_announced_once():
    rules = DEFAULTS["rules"]
    monitor = Monitor()
    old = {"kind": "flow_dynamics", "label": "Flow dynamics", "target_label": "Head 1", "at": 100.0, "ok": True,
           "value": "K 0.030", "applyable": False, "applied": True}
    assert monitor.evaluate(ready_state(calibration_result=old), rules, 0) == []    # seen at startup: silent
    assert monitor.evaluate(ready_state(calibration_result=old), rules, 10) == []
    new = {**old, "at": 200.0, "value": "K 0.027", "applyable": True, "applied": False}
    events = monitor.evaluate(ready_state(calibration_result=new), rules, 20)
    assert [e.kind for e in events] == ["calibration_done"] and events[0].severity == "info"
    assert "Head 1" in events[0].text and "K 0.027" in events[0].text
    assert monitor.evaluate(ready_state(calibration_result=new), rules, 30) == []
    failed = {**old, "at": 300.0, "ok": False, "text": "no filament"}
    events = monitor.evaluate(ready_state(calibration_result=failed), rules, 40)
    assert events[0].severity == "warn" and "no filament" in events[0].text


# --- questions and macros through the hub and the web API --------------------------------------------------------

class AskingDriver(FakeDriver):
    """A fake printer that asks a question and has two macros."""

    async def answer_prompt(self, prompt_id, answer):
        self.calls.append(("answer", prompt_id, answer))

    async def list_macros(self):
        return [{"id": "0:/macros/Load PLA.g", "label": "Load PLA"}, {"id": "0:/macros/Park", "label": "Park"}]

    async def run_macro(self, macro_id):
        self.calls.append(("macro", macro_id))


def add_asking_printer(hub: Hub) -> AskingDriver:
    driver = AskingDriver({"id": "u1", "name": "U1"}, hub._on_state)
    driver.state.online, driver.state.status, driver.state.can_run_macros = True, "standby", True
    driver.state.prompt = {"id": "12", "title": "Filament", "message": "Which one?", "kind": "choice",
                           "choices": ["PLA", "PETG"], "cancel": True}
    hub.drivers["u1"], hub.states["u1"] = driver, driver.state
    return driver


def test_a_question_is_answered_through_the_hub(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_asking_printer(hub)
        assert "PETG" in await hub.describe("u1", "answer_prompt", {"id": "12", "answer": 1})
        await hub.perform("u1", "answer_prompt", {"id": "12", "answer": 1})
        await hub.perform("u1", "answer_prompt", {"id": "12", "answer": "cancel"})
        assert driver.calls == [("answer", "12", 1), ("answer", "12", "cancel")]
        with pytest.raises(PrinterError, match="no longer asks"):
            await hub.perform("u1", "answer_prompt", {"id": "11", "answer": 0})

    asyncio.run(scenario())


def test_only_listed_macros_run_and_only_on_a_ready_printer(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_asking_printer(hub)
        assert "Load PLA" in await hub.describe("u1", "run_macro", {"macro": "0:/macros/Load PLA.g"})
        await hub.perform("u1", "run_macro", {"macro": "0:/macros/Load PLA.g"})
        assert driver.calls == [("macro", "0:/macros/Load PLA.g")]
        with pytest.raises(PrinterError, match="no macro"):
            await hub.perform("u1", "run_macro", {"macro": "0:/sys/config.g"})
        driver.state.status = "printing"
        with pytest.raises(PrinterError, match="ready"):
            await hub.describe("u1", "run_macro", {"macro": "0:/macros/Park"})

    asyncio.run(scenario())


def test_the_macros_route(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            add_asking_printer(hub)
            resp = await client.get("/api/printers/u1/macros")
            assert resp.status == 200 and [m["label"] for m in await resp.json()] == ["Load PLA", "Park"]
            resp = await client.post("/api/printers/u1/action",
                                     json={"action": "run_macro", "params": {"macro": "0:/macros/Park"}})
            assert resp.status == 200, await resp.text()
            add_fake_printer(hub)                                 # a printer without macros
            resp = await client.get("/api/printers/u1/macros")
            assert resp.status != 200 and "error" in await resp.json()

    asyncio.run(scenario())
