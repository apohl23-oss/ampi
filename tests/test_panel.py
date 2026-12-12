"""Device panel: jog, home, extrude, speed modes and light – mapping, locks and limits."""

import asyncio

import pytest

from ampi.hub import Hub
from ampi.model import PrinterState
from ampi.printers import PrinterError, create_driver
from ampi.printers.bambu import JOG_GCODE, BambuPrinter, map_report
from ampi.printers.moonraker import build_state, is_light, light_object


def test_moonraker_reports_position_speed_and_light():
    state = PrinterState("u1", "U1", "moonraker")
    build_state(state, {
        "webhooks": {"state": "ready"}, "print_stats": {"state": "standby"},
        "toolhead": {"extruder": "extruder", "position": [5.1, 5.123, 199.9, 0], "homed_axes": "xyz"},
        "gcode_move": {"speed_factor": 1.24},
        "led cavity_led": {"color_data": [[0, 0, 0, 1.0]]},
        "output_pin e0_heat_sw": {"value": 1.0},
    })
    assert state.motion and state.position == [5.1, 5.12, 199.9] and state.homed == "xyz"
    assert state.speed_level == 3 and state.light is True


def test_only_real_lights_are_switched():
    assert is_light("led cavity_led") and is_light("neopixel chamber") and is_light("output_pin caselight_led")
    assert is_light("output_pin work_light")
    assert not is_light("output_pin e0_heat_sw") and not is_light("output_pin disabled_pin")
    assert light_object({"led status": {}, "led cavity_led": {}}) == "led cavity_led"     # the chamber light wins
    state = PrinterState("k", "K", "moonraker")
    build_state(state, {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"}})
    assert state.light is None and state.speed_level is None


def test_bambu_speed_level_and_chamber_light():
    state = PrinterState("x", "X1C", "bambu")
    map_report(state, {"gcode_state": "IDLE", "nozzle_temper": 25, "spd_lvl": 4, "spd_mag": 166,
                       "lights_report": [{"node": "chamber_light", "mode": "off"}]}, "x1")
    assert state.speed_level == 4 and state.speed_factor == 1.66 and state.light is False


def test_bambu_jog_uses_soft_endstops_and_restores_the_mode():
    sent = []
    printer = BambuPrinter({"id": "b", "name": "B", "serial": "S", "model": "x1", "control": True}, lambda s: None)
    printer._command = lambda command, **extra: sent.append((command, extra))
    asyncio.run(printer.jog("x", -10))
    command, extra = sent[0]
    assert command == "gcode_line" and extra["param"] == JOG_GCODE.format(axis="X", distance=-10, feed=3000)
    assert "M211 X1 Y1 Z1" in extra["param"] and "pop_ref_mode" in extra["param"]


def _hub_with(tmp_path, scenario="idle", model="a1mini"):
    hub = Hub(tmp_path)
    driver = create_driver({"id": "d", "name": "Demo", "type": "demo", "model": model, "scenario": scenario},
                           hub._on_state)
    driver.refresh()
    hub.drivers["d"], hub.states["d"] = driver, driver.state
    return hub, driver


def test_jog_home_speed_and_light_on_an_idle_printer(tmp_path):
    async def scenario():
        hub, driver = _hub_with(tmp_path)
        assert driver.state.position is None          # Bambu printers do not report the head position
        x = driver.pos[0]
        await hub.perform("d", "jog", {"axis": "x", "distance": 10})
        assert driver.pos[0] == x + 10
        await hub.perform("d", "home", {})
        assert driver.pos[:2] == [0.0, 0.0]
        await hub.perform("d", "set_speed", {"level": 3})
        assert driver.state.speed_level == 3
        await hub.perform("d", "set_light", {"on": True})
        assert driver.state.light is True
        logged = [e["text"] for e in hub.events]
        assert not any("Licht" in text or "verfahren" in text for text in logged)    # quiet actions
        assert any("Referenzfahrt" in text for text in logged)

    asyncio.run(scenario())


def test_motion_is_locked_while_printing(tmp_path):
    async def scenario():
        hub, _driver = _hub_with(tmp_path, scenario="printing", model="x1")
        for action, params in (("jog", {"axis": "z", "distance": 1}), ("home", {}),
                               ("extrude", {"length": 10})):
            with pytest.raises(PrinterError, match="gesperrt"):
                await hub.perform("d", action, params)
        await hub.perform("d", "set_speed", {"level": 1})          # speed and light stay available
        await hub.perform("d", "set_light", {"on": False})

    asyncio.run(scenario())


def test_limits_and_cold_extrusion(tmp_path):
    async def scenario():
        hub, driver = _hub_with(tmp_path)
        with pytest.raises(PrinterError, match="Achse"):
            await hub.perform("d", "jog", {"axis": "e", "distance": 1})
        with pytest.raises(PrinterError, match="50 mm"):
            await hub.perform("d", "jog", {"axis": "x", "distance": 80})
        with pytest.raises(PrinterError, match="170"):
            await hub.perform("d", "extrude", {"length": 10})
        with pytest.raises(PrinterError, match="Geschwindigkeitsmodus"):
            await hub.perform("d", "set_speed", {"level": 9})
        await hub.perform("d", "set_temperature", {"heater": "nozzle", "target": 220})
        driver.refresh()
        assert "extrudieren" in await hub.perform("d", "extrude", {"length": 10})
        assert "zurückziehen" in await hub.perform("d", "extrude", {"length": -5})

    asyncio.run(scenario())


def test_only_the_active_head_extrudes_on_a_toolchanger(tmp_path):
    async def scenario():
        hub, driver = _hub_with(tmp_path, scenario="idle", model="u1")
        for heater in ("extruder", "extruder1"):
            await hub.perform("d", "set_temperature", {"heater": heater, "target": 220})
        driver.refresh()
        assert driver.state.active_tool == "Kopf 2"
        await hub.perform("d", "extrude", {"length": 5})                     # active head by default
        with pytest.raises(PrinterError, match="aktive Kopf"):
            await hub.perform("d", "extrude", {"heater": "extruder", "length": 5})

    asyncio.run(scenario())
