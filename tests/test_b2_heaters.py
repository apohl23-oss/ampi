"""B2: printers whose heaters cannot be set from AMPI (OctoPrint, PrusaLink, Marlin stage 1) must not be
offered heaters_off/preheat, and rule reactions must not try to switch their heaters off."""

import asyncio
import copy

import pytest

from ampi import i18n
from ampi.config import DEFAULTS
from ampi.hub import Hub
from ampi.model import Heater, PrinterState, can_heat
from ampi.monitor import Event, Monitor
from ampi.printers import PrinterError, create_driver
from ampi.printers.octoprint import apply_state as octo_apply
from ampi.printers.prusalink import apply_state as prusa_apply


def test_octoprint_state_has_no_settable_heater_or_fan():
    state = PrinterState("o1", "Octo", "octoprint", online=True, status="standby")
    octo_apply(state,
               {"state": {"text": "Operational", "flags": {"operational": True, "ready": True}},
                "temperature": {"tool0": {"actual": 201.5, "target": 210.0},
                                "bed": {"actual": 59.0, "target": 60.0}}},
               {"state": "Operational", "progress": {"completion": 0.0}})
    assert state.heaters and all(not h.settable for h in state.heaters)
    assert all(not f.settable for f in state.fans)
    assert not can_heat(state)


def test_prusalink_state_has_no_settable_heater_or_fan():
    state = PrinterState("p1", "Prusa", "prusalink", online=True, status="standby")
    prusa_apply(state, {"printer": {"state": "IDLE", "temp_nozzle": 214.9, "target_nozzle": 215.0,
                                    "temp_bed": 59.5, "target_bed": 60.0},
                        "job": {}, "storage": {}}, {})
    assert state.heaters and all(not h.settable for h in state.heaters)
    assert all(not f.settable for f in state.fans)
    assert not can_heat(state)


def test_can_heat_with_a_settable_heater():
    state = PrinterState("m1", "Klipper", "moonraker", heaters=[Heater("e", "Nozzle", "nozzle", 200.0, 210.0)])
    assert can_heat(state)


def test_rule_pause_heaters_off_becomes_pause_only_for_readonly_heaters():
    rules = copy.deepcopy(DEFAULTS["rules"])
    state = PrinterState("o1", "Octo", "octoprint", online=True, status="printing", progress=0.3,
                         heaters=[Heater("tool0", "Nozzle", "nozzle", 312.0, 210.0, settable=False)])
    monitor = Monitor()
    monitor.evaluate(PrinterState("o1", "Octo", "octoprint", online=True, status="printing", progress=0.3,
                                  heaters=[Heater("tool0", "Nozzle", "nozzle", 200.0, 210.0, settable=False)]), rules, 0)
    events = monitor.evaluate(state, rules, 1)
    assert [e.kind for e in events] == ["temp_limit"]
    assert events[0].action == "pause"          # the heaters_off part is dropped, the pause stays


def make_hub(tmp_path):
    hub = Hub(tmp_path)
    driver = create_driver({"id": "d", "name": "Demo", "type": "demo", "model": "a1mini",
                            "scenario": "idle"}, hub._on_state)
    driver.refresh()
    hub.drivers["d"], hub.states["d"] = driver, driver.state
    hub.config.update({"printers": [{"id": "d", "name": "Demo", "type": "demo"}]})
    for heater in driver.state.heaters:          # simulate a printer that cannot set its heaters
        heater.settable = False
    return hub, driver


def test_describe_refuses_heaters_off_and_preheat_for_readonly_heaters(tmp_path):
    async def scenario():
        hub, driver = make_hub(tmp_path)
        assert driver.state.heaters and not can_heat(driver.state)
        with pytest.raises(PrinterError, match="nicht setzen kann"):
            await hub.describe("d", "heaters_off", {})
        with pytest.raises(PrinterError, match="nicht vorheizen"):
            await hub.describe("d", "preheat", {"material": "PLA"})
        with pytest.raises(PrinterError, match="nicht setzen kann"):
            await hub.propose("d", "heaters_off", {}, source="ai")   # the assistant/MCP way in
        await hub.stop()

    asyncio.run(scenario())


def test_auto_action_pauses_but_does_not_try_heaters_off(tmp_path):
    async def scenario():
        hub, driver = make_hub(tmp_path)
        calls = []
        async def pause():
            calls.append("pause")
        async def heaters_off():
            calls.append("heaters_off")
            raise AssertionError("must not be called for a read-only-heater printer")
        driver.pause, driver.heaters_off = pause, heaters_off
        driver.state.status = "printing"
        text = await hub._auto_action(Event("d", "Demo", "temp_limit", "critical", "too hot",
                                            action="pause_heaters_off"))
        assert calls == ["pause"]
        assert "übersprungen" in text and "Netzschalter" in text
        await hub.stop()

    asyncio.run(scenario())


def test_demo_marlin_heaters_are_read_only_like_a_real_marlin():
    """The demo Marlin refuses every heater command, so the guards must see its heaters as read only."""
    from ampi.printers.demo import DemoMarlinPrinter
    driver = DemoMarlinPrinter({"id": "demo-marlin", "name": "Marlin USB (Demo)", "type": "marlin"}, lambda *a: None)
    assert driver.state.heaters and not can_heat(driver.state)


def test_describe_refuses_a_heater_or_fan_that_can_only_be_read(tmp_path):
    async def scenario():
        hub, driver = make_hub(tmp_path)
        heater = driver.state.heaters[0]
        with pytest.raises(PrinterError, match="nur anzeigen"):
            await hub.describe("d", "set_temperature", {"heater": heater.id, "target": 200})
        if driver.state.fans:
            fan = driver.state.fans[0]
            fan.settable = False
            with pytest.raises(PrinterError, match="nur anzeigen"):
                await hub.describe("d", "set_fan", {"fan": fan.id, "speed": 0.5})
        await hub.stop()

    asyncio.run(scenario())
