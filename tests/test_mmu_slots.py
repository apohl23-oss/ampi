"""Entering the filament of a Happy Hare gate or an AFC lane: what reaches the G-code, read-back, hub, demo."""

import asyncio
import copy

import pytest

from ampi.hub import Hub
from ampi.printers import moonraker
from ampi.printers.base import PrinterError
from ampi.printers.demo import DemoPrinter
from ampi.printers.moonraker import MoonrakerPrinter
from tests.test_mapping import u1_status
from tests.test_moonraker_mmu import HH, afc_status, klipper


def ignore(_script, _status):
    pass


def played(driver, monkeypatch, effect=None, read_back_s=None):
    """Records the G-code a driver sends; effect(script, status) plays the unit on a copy of the status (so the module
    level HH and afc_status() stay as tests/test_moonraker_mmu.py expects them)."""
    sent = []
    status = copy.deepcopy(driver._status)

    async def gcode(script):
        sent.append(script)
        if effect is not None:
            effect(script, status)
            driver._status = copy.deepcopy(status)
            driver.refresh()

    monkeypatch.setattr(driver, "gcode", gcode)
    if read_back_s is not None:
        monkeypatch.setattr(moonraker, "MMU_READ_BACK_S", read_back_s)
    return sent


def gate_effect(_script, status):
    """Happy Hare's gate map after MMU_GATE_MAP: the gate takes material and colour (lower case hex)."""
    gate = int(_script.split("GATE=")[1].split()[0])
    material = _script.split('MATERIAL="')[1].split('"')[0]
    color = _script.split("COLOR=")[1].split()[0]
    mmu = status["mmu"]
    mmu["gate_material"][gate] = material
    mmu["gate_color"][gate] = color


def lane_effect(_script, status):
    """AFC after SET_MATERIAL and SET_COLOR: the lane object reports the new filament."""
    code = " ".join(_script.replace("\n", " ").split())
    lane = status["AFC_lane lane1"]
    lane["material"] = code.split('MATERIAL="')[1].split('"')[0]
    lane["color"] = "#" + code.split("COLOR=")[1].split()[0]


def slots_of(driver):
    return {f.slot: f for f in driver.state.filaments}


def test_happy_hare_gate_takes_material_colour_and_keeps_its_temperature(monkeypatch):
    status = {"mmu": {**HH, "gate_temperature": [210, 240, 0, 200]}, "print_stats": {"state": "standby"}}
    driver = klipper(**status)
    assert driver.state.status == "standby"
    assert driver.state.can_set_slots is True

    sent = played(driver, monkeypatch, gate_effect)

    async def scenario():
        await driver.set_slot("gate1", "PETG HF", "#1e5bd8")
        assert sent == ['MMU_GATE_MAP GATE=1 MATERIAL="PETG HF" COLOR=1e5bd8 TEMP=240 QUIET=1']
        await driver.set_slot("gate2", "PLA", "#FFFFFF")
        assert sent[1] == 'MMU_GATE_MAP GATE=2 MATERIAL="PLA" COLOR=ffffff QUIET=1'
    asyncio.run(scenario())
    slots = slots_of(driver)
    assert slots["gate1"].material == "PETG HF" and slots["gate1"].color == "#1E5BD8"
    assert slots["gate2"].material == "PLA" and slots["gate2"].color == "#FFFFFF"


@pytest.mark.parametrize("value", ["210\nG28", True, -5, 0, float("inf"), 5000, None],
                         ids=["string", "bool", "negative", "zero", "infinity", "too-hot", "none"])
def test_an_odd_gate_temperature_is_left_out(monkeypatch, value):
    driver = klipper(**{"mmu": {**HH, "gate_temperature": [value, value, value, value]},
                        "print_stats": {"state": "standby"}})
    sent = played(driver, monkeypatch, gate_effect)

    async def scenario():
        await driver.set_slot("gate1", "PLA", "#FFFFFF")
    asyncio.run(scenario())
    assert sent == ['MMU_GATE_MAP GATE=1 MATERIAL="PLA" COLOR=ffffff QUIET=1']


def test_afc_lane_takes_material_and_colour(monkeypatch):
    driver = klipper(**afc_status(), print_stats={"state": "standby"})
    sent = played(driver, monkeypatch, lane_effect)

    async def scenario():
        await driver.set_slot("lane:lane1", "PETG", "#00AE42")
    asyncio.run(scenario())
    assert sent == ['SET_MATERIAL LANE=lane1 MATERIAL="PETG"\nSET_COLOR LANE=lane1 COLOR=00AE42']


def bad_afc_status():
    status = afc_status()
    status["AFC_lane bad;lane"] = {"name": "bad;lane", "material": "PLA", "color": "#FF0000", "prep": True}
    return status


BAD_MATERIALS = ["PLA\nG28", 'PLA" X="1', "PLA;", "Unobtainium"]
BAD_COLORS = ["#FF0000 ;x", "red", "#12345", "FF0000", "#ff0000\nM112"]
BAD_SLOTS = ["gate9", "gate1;", "lane:lane9", "T0"]


@pytest.mark.parametrize("material, color, slot, status", [
    *[(m, "#FF0000", "gate1", {"mmu": HH}) for m in BAD_MATERIALS],
    *[("PLA", c, "gate1", {"mmu": HH}) for c in BAD_COLORS],
    *[("PLA", "#FF0000", s, {"mmu": HH}) for s in BAD_SLOTS],
    *[("PLA", "#FF0000", s, {"AFC": bad_afc_status()}) for s in BAD_SLOTS],
    ("PETG", "#00AE42", "lane:bad;lane", {"AFC": bad_afc_status()}),
])
def test_nothing_unchecked_reaches_the_gcode(monkeypatch, material, color, slot, status):
    driver = klipper(**status, print_stats={"state": "standby"})
    sent = played(driver, monkeypatch, ignore)

    async def scenario():
        with pytest.raises(PrinterError):
            await driver.set_slot(slot, material, color)
        with pytest.raises(PrinterError):
            driver.check_slot(slot, material, color)
    asyncio.run(scenario())
    assert sent == []


# The far end of the lane: a status that is AFC in lane_slots and Happy Hare in mmu_slots is impossible, so the lane
# "bad;lane" is checked on a driver whose state holds a slot of that name.
def test_a_lane_outside_the_allowed_name_is_refused(monkeypatch):
    driver = klipper(**afc_status(), print_stats={"state": "standby"})
    driver.state.filaments.append(type(driver.state.filaments[0])(slot="lane:bad;lane", label="bad;lane",
                                                                  material="PLA", color="#FF0000", present=True))
    sent = played(driver, monkeypatch, ignore)

    async def scenario():
        with pytest.raises(PrinterError, match="bad;lane"):
            await driver.set_slot("lane:bad;lane", "PLA", "#00AE42")
    asyncio.run(scenario())
    assert sent == []


def may_set(driver):
    return driver.state.can_set_slots, driver.slot_options()


def test_entering_is_offered_only_where_the_unit_takes_it(monkeypatch):
    hh = klipper(**{"mmu": HH}, print_stats={"state": "standby"})
    afc = klipper(**afc_status(), print_stats={"state": "standby"})
    pull = klipper(**{"mmu": {**HH, "spoolman_support": "pull"}}, print_stats={"state": "standby"})
    disabled = klipper(**{"mmu": {**HH, "enabled": False}}, print_stats={"state": "standby"})
    plain = klipper(**{"filament_switch_sensor e0": {"filament_detected": True}}, print_stats={"state": "standby"})
    u1 = klipper(**{"mmu": HH, "print_stats": {"state": "standby"}, **u1_status()})      # print_task_config wins
    for driver in (hh, afc):
        can, options = may_set(driver)
        assert can is True and isinstance(options, dict)
    for driver in (pull, disabled, plain, u1):
        can, options = may_set(driver)
        assert can is False and options is None
    sent = played(hh, monkeypatch, ignore, read_back_s=0.3)
    for driver in (pull, disabled, plain, u1):
        with pytest.raises(PrinterError):
            driver.check_slot("gate1", "PLA", "#FF0000")

        async def scenario(driver=driver):
            with pytest.raises(PrinterError):
                await driver.set_slot("gate1", "PLA", "#FF0000")
        asyncio.run(scenario())
    assert sent == []


def test_a_change_the_unit_does_not_take_is_reported(monkeypatch):
    driver = klipper(**{"mmu": HH}, print_stats={"state": "standby"})
    sent = played(driver, monkeypatch, ignore)

    async def scenario():
        with pytest.raises(PrinterError, match="Spoolman"):
            await driver.set_slot("gate1", "PLA", "#000000")
    asyncio.run(scenario())
    assert sent == ['MMU_GATE_MAP GATE=1 MATERIAL="PLA" COLOR=000000 QUIET=1']


def test_a_busy_printer_takes_no_filament(monkeypatch):
    driver = klipper(**{"mmu": HH}, print_stats={"state": "printing"})
    sent = played(driver, monkeypatch, ignore)

    async def scenario():
        with pytest.raises(PrinterError, match="beschäftigt"):
            await driver.set_slot("gate1", "PLA", "#FF0000")
    asyncio.run(scenario())
    assert sent == []


def test_the_hub_describes_and_enters_a_gate(tmp_path, monkeypatch):
    async def scenario():
        hub = Hub(tmp_path)
        driver = MoonrakerPrinter({"id": "hh", "name": "Voron", "host": "localhost"}, hub._on_state)
        driver._status = {"mmu": HH, "print_stats": {"state": "standby"}}
        driver.refresh()
        hub.drivers["hh"], hub.states["hh"] = driver, driver.state
        sent = played(driver, monkeypatch, gate_effect)

        choices = await hub.slot_choices("hh")
        assert "PETG HF" in choices["materials"] and choices["any_color"] is True and choices["note"]
        assert [s["slot"] for s in choices["slots"]] == ["gate0", "gate1", "gate2", "gate3"]
        assert [s["material"] for s in choices["slots"]] == ["PETG", "PLA", "", ""]
        assert [s["color"] for s in choices["slots"]] == ["#ABCDEF", "#00AE42", "", ""]
        message = await hub.perform("hh", "set_slot", {"slot": "gate1", "material": "PETG", "color": "#1E5BD8"})
        return sent, message
    sent, message = asyncio.run(scenario())
    assert sent == ['MMU_GATE_MAP GATE=1 MATERIAL="PETG" COLOR=1e5bd8 QUIET=1']
    assert "PETG" in message


def test_demo_happy_hare_remembers_a_gate():
    demo = DemoPrinter({"id": "demo-mmu", "name": "Voron 2.4 (Happy Hare)", "model": "hh", "scenario": "idle"},
                       lambda s: None)
    demo.refresh()
    assert demo.state.can_set_slots is True

    async def scenario():
        await demo.set_slot("gate3", "TPU", "#FF7F00")
        demo.refresh()
        gate3 = next(f for f in demo.state.filaments if f.slot == "gate3")
        assert (gate3.material, gate3.color) == ("TPU", "#FF7F00")
        printing = DemoPrinter({"id": "demo-mmu-2", "name": "Voron 2.4 (Happy Hare)", "model": "hh",
                                "scenario": "printing"}, lambda s: None)
        printing.refresh()
        with pytest.raises(PrinterError):
            await printing.set_slot("gate3", "TPU", "#FF7F00")
    asyncio.run(scenario())
