"""Klipper multi-material units (Happy Hare v4, AFC) as filament slots: mapping, tool_slots, spool charging."""

import asyncio

from ampi.hub import Hub
from ampi.model import Filament, Heater, PrinterState
from ampi.monitor import Event
from ampi.printers.base import PrinterDriver
from ampi.printers.demo import DemoPrinter
from ampi.printers.moonraker import MoonrakerPrinter, afc_lanes, lane_slots, mmu_slots, mmu_tools, select_objects
from tests.test_mapping import u1_status


class FakeMMUDriver(PrinterDriver):
    """A driver that reports a Happy Hare-like mapping: T0 and T1 both print from gate 2."""

    kind = "moonraker"

    async def run(self):
        await asyncio.sleep(3600)

    async def pause(self):
        pass

    async def resume(self):
        pass

    async def cancel(self):
        pass

    async def set_temperature(self, heater_id, target):
        pass

    async def set_fan(self, fan_id, speed):
        pass

    async def heaters_off(self):
        pass

    def tool_slots(self):
        return {0: "gate2", 1: "gate2"}


HH = {"num_gates": 4, "gate": 1, "tool": 1, "filament": "Loaded", "ttg_map": [0, 1, 2, 3],
      "gate_status": [1, 1, 0, -1], "gate_material": ["PETG", "PLA", "", ""],
      "gate_color": ["abcdef", "00ae42", "", ""], "gate_filament_name": ["", "Basic Green", "", ""],
      "gate_vendor": ["", "Bambu", "", ""], "gate_spool_id": [-1, 7, -1, -1]}


def klipper(**status):
    """A Moonraker driver that has seen this status (no network involved)."""
    driver = MoonrakerPrinter({"id": "v", "name": "Voron", "host": "localhost"}, lambda s: None)
    driver._status = status
    driver.refresh()
    return driver


def afc_status():
    return {
        "AFC": {"current_load": "lane2", "lanes": ["lane1", "lane2", "lane3"]},
        "AFC_lane lane1": {"name": "lane1", "map": ["T0"], "current_map": "T0", "prep": True, "load": False,
                           "tool_loaded": False, "material": "PLA", "color": "#FF0000", "filament_name": "PLA Red",
                           "spool_vendor": "Prusament", "spool_id": 3, "multi_color_hexes": [], "color_mode": ""},
        "AFC_stepper lane2": {"name": "lane2", "map": ["T1", "T2"], "current_map": "T1", "prep": False,
                              "load": True, "tool_loaded": True, "material": None, "color": "00ff00",
                              "filament_name": "", "spool_vendor": "", "spool_id": None,
                              "multi_color_hexes": ["FF0000", "0000FF"], "color_mode": "coaxial"},
        "AFC_lane lane3": {},
    }


# --- Happy Hare -----------------------------------------------------------------
def test_happy_hare_gates_become_slots():
    slots = mmu_slots({"mmu": HH})
    assert [f.slot for f in slots] == ["gate0", "gate1", "gate2", "gate3"]
    assert [f.label for f in slots] == ["Gate 0", "Gate 1", "Gate 2", "Gate 3"]
    assert [f.material for f in slots] == ["PETG", "PLA", "", ""]
    assert [f.color for f in slots] == ["#ABCDEF", "#00AE42", "", ""]
    assert [f.vendor for f in slots] == ["", "Bambu", "", ""]
    assert [f.present for f in slots] == [True, True, False, None]
    assert [f.loaded for f in slots] == [False, True, False, False]


def test_happy_hare_gate_from_buffer_present_and_w3c_name():
    mmu = {**HH, "gate_status": [2, 1, 1, -1], "gate_color": ["red", "00ae42", "0x1e5bd8", ""]}
    slots = mmu_slots({"mmu": mmu})
    assert slots[0].present is True and slots[0].color == ""   # a W3C colour name is not a hex colour
    assert slots[2].color == ""


def test_without_mmu_nothing_changes():
    assert mmu_slots({}) == [] and mmu_slots({"mmu": {"num_gates": 0}}) == []
    assert mmu_tools({}) == {} and mmu_tools({"mmu": {"num_gates": 0, "ttg_map": [0]}}) == {}
    plain = klipper(**{"filament_switch_sensor e0": {"filament_detected": True}})
    assert [f.slot for f in plain.state.filaments] == ["e0"]
    u1 = klipper(**u1_status())
    assert [f.slot for f in u1.state.filaments] == ["0", "1", "2", "3"]


def test_happy_hare_state_and_tool_slots():
    driver = klipper(mmu=HH)
    assert [f.slot for f in driver.state.filaments] == ["gate0", "gate1", "gate2", "gate3"]
    assert driver.state.filaments[1].loaded and driver.state.filaments[1].color == "#00AE42"
    assert driver.tool_slots() == {0: "gate0", 1: "gate1", 2: "gate2", 3: "gate3"}


def test_u1_keeps_its_filaments_even_with_an_mmu():
    driver = klipper(**u1_status(), mmu=HH)
    assert [f.slot for f in driver.state.filaments] == ["0", "1", "2", "3"]


# --- AFC -------------------------------------------------------------------------
def test_afc_lanes():
    lanes = afc_lanes(afc_status())
    assert set(lanes) == {"lane1", "lane2", "lane3"}
    slots = mmu_slots(afc_status())
    assert [f.slot for f in slots] == ["lane:lane1", "lane:lane2"]     # lane3 has not connected: skipped
    assert [f.label for f in slots] == ["lane1 · T0", "lane2 · T1 · T2"]
    assert slots[0].color == "#FF0000" and slots[0].material == "PLA" and slots[0].vendor == "Prusament"
    assert slots[0].present is True and not slots[0].loaded
    assert slots[1].color == "#00FF00" and slots[1].material == ""
    assert slots[1].colors == ["#FF0000", "#0000FF"] and slots[1].color_type == "multi"
    assert slots[1].present is True and slots[1].loaded is True        # tool_loaded
    assert mmu_tools(afc_status()) == {0: "lane:lane1", 1: "lane:lane2", 2: "lane:lane2"}


def test_afc_current_load_marks_the_lane():
    status = afc_status()
    status["AFC"]["current_load"] = "lane1"
    status["AFC_stepper lane2"]["tool_loaded"] = False
    slots = lane_slots(afc_lanes(status), status["AFC"]["current_load"])
    assert [f.loaded for f in slots] == [True, False]


def test_afc_gradient_and_lane_object_without_stepper():
    status = {"AFC": {"current_load": None, "lanes": ["lane1"]},
              "AFC_lane lane1": {"name": "lane1", "map": [], "material": "PETG", "color": "",
                                 "multi_color_hexes": ["AA0000", "FFFFFF"], "color_mode": "gradient"},
              "AFC_stepper lane1": {}}
    slots = mmu_slots(status)
    assert len(slots) == 1 and slots[0].label == "lane1"
    assert slots[0].color_type == "gradient" and slots[0].color == "#AA0000"
    assert mmu_tools(status) == {}


def test_select_objects_with_mmu_and_afc():
    available = ["gcode", "print_stats", "extruder", "mmu", "AFC", "AFC_lane lane1", "AFC_stepper lane2",
                 "AFC_buffer Turtle_1", "mmu_machine", "gcode_macro T0"]
    chosen = select_objects(available)
    assert {"mmu", "AFC", "AFC_lane lane1", "AFC_stepper lane2", "print_stats", "extruder"} <= set(chosen)
    assert "AFC_buffer Turtle_1" not in chosen and "mmu_machine" not in chosen


# --- Charging spools per tool -----------------------------------------------------
def mmu_driver(hub: Hub) -> FakeMMUDriver:
    driver = FakeMMUDriver({"id": "v", "name": "Voron"}, hub._on_state)
    driver.state = PrinterState(id="v", name="Voron", kind="moonraker", online=True, status="printing",
                                filename="tray_set.gcode", progress=1.0)
    driver.state.heaters = [Heater("extruder", "Nozzle", "nozzle", 240.0, 240.0)]
    driver.state.filaments = [Filament(f"gate{i}", f"Gate {i}", "PLA", present=True) for i in range(4)]
    hub.drivers["v"], hub.states["v"] = driver, driver.state
    return driver


def analysis(*grams):
    async def analyze(printer_id, filename):
        return {"tools": [{"index": i, "used_g": g} for i, g in enumerate(grams)]}
    return analyze


def test_two_tools_on_one_gate_charge_that_spool(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        mmu_driver(hub)
        hub.analyze_printer_file = analysis(100.0, 25.0, 50.0)
        spool = hub.spools.create({"name": "Weiß", "net_weight": 1000, "printer_id": "v", "slot": "gate2"})
        other = hub.spools.create({"name": "Rot", "net_weight": 1000, "printer_id": "v", "slot": "gate0"})
        state = hub.states["v"]
        hub._on_state(state)
        await hub.handle_event(Event("v", "Voron", "print_finished", "info", "done"), state)
        await asyncio.sleep(0.05)
        left = {s["name"]: s["remaining"] for s in hub.spools.list()}
        assert left == {"Weiß": 875.0, "Rot": 1000.0}          # T0 and T1 both from gate2, T2 unmapped
        assert spool["id"] and other["id"]

        # a cancelled print at 40 %: both tools share the progress
        state.progress = 0.4
        await hub.handle_event(Event("v", "Voron", "print_cancelled", "info", "cancelled"), state)
        await asyncio.sleep(0.05)
        assert round(hub.spools.get(spool["id"])["remaining"]) == 825       # 125 g × 0.4
    asyncio.run(scenario())


def test_per_tool_without_a_spool_charges_nothing():
    used = Hub._use_per_tool([{"index": 0, "used_g": 10.0}, {"index": 1, "used_g": 5.0}], {0: "gate0", 1: "gate1"},
                             {"gate2": 7}, 1.0)
    assert used == {}
    assert Hub._use_per_tool([{"index": 0, "used_g": 10.0}, {"index": 4, "used_g": 5.0}], {0: "gate0"},
                             {"gate0": 7}, 0.5) == {7: 5.0}


def test_gcode_target_has_tool_slots(tmp_path):
    hub = Hub(tmp_path)
    mmu_driver(hub)
    target = hub.gcode_target("v")
    assert target["tool_slots"] == {"0": "gate2", "1": "gate2"}
    driver = klipper(mmu=HH)
    hub.drivers["v"], hub.states["v"] = driver, driver.state
    target = hub.gcode_target("v")
    assert target["tool_slots"] == {"0": "gate0", "1": "gate1", "2": "gate2", "3": "gate3"}
    assert [f["slot"] for f in target["filaments"]] == ["gate0", "gate1", "gate2", "gate3"]


def test_demo_mmu_printer_has_gate_slots():
    demo = DemoPrinter({"id": "demo-mmu", "name": "Voron 2.4 (Happy Hare)", "model": "hh", "scenario": "printing"},
                       lambda s: None)
    demo.refresh()
    assert [f.slot for f in demo.state.filaments] == ["gate0", "gate1", "gate2", "gate3"]
    assert demo.state.filaments[1].loaded and demo.tool_slots() == {0: "gate0", 1: "gate1", 2: "gate2", 3: "gate3"}

