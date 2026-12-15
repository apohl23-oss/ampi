"""Filament use of Bambu Lab prints: the plate's grams from the print file, the trays from the report, and what the
hub takes off the spools of the filament library."""

import asyncio
import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from ampi.hub import Hub
from ampi.monitor import Event
from ampi.model import Filament
from ampi.printers import bambu, bambu_files
from ampi.printers.bambu import BambuPrinter, print_trays, slot_id, tray_number
from ampi.printers.bambu_files import PlateObjects, read_plate
from tests.test_server import FakeDriver

# A project with two plates: plate 1 with filament 1 only, plate 2 with filament 1 (2.97 g) and 2 (6.16 g), whose
# used_m is no grams and so left out; plate 3 has no filament entries at all (an old file)
SLICE_INFO = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <plate>
    <metadata key="index" value="1"/>
    <metadata key="label_object_enabled" value="true"/>
    <object identify_id="12" name="Other.stl" skipped="false" />
    <filament id="1" tray_info_idx="GFL99" type="PLA" color="#FFFFFFFF" used_m="10.0" used_g="30.1" />
  </plate>
  <plate>
    <metadata key="index" value="2"/>
    <metadata key="label_object_enabled" value="true"/>
    <object identify_id="47" name="Bracket.stl" skipped="false" />
    <filament id="1" tray_info_idx="GFL99" type="PLA" color="#FFFFFFFF" used_m="1.0" used_g="2.97" />
    <filament id="2" tray_info_idx="GFG99" type="PETG" color="#000000FF" used_m="2.0" used_g="6.16" />
  </plate>
  <plate>
    <metadata key="index" value="3"/>
    <metadata key="label_object_enabled" value="true"/>
    <object identify_id="61" name="Clip.stl" skipped="false" />
  </plate>
</config>
"""
PLATE = "; total layer number: 3\n; start printing object, unique label id: 12\nG1 X1 Y1 E1\nG1 X9 Y9 E1\n"


def three_mf(plates=(1, 2, 3)) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("Metadata/slice_info.config", SLICE_INFO)
        for number in plates:
            z.writestr(f"Metadata/plate_{number}.gcode", PLATE)
    return data.getvalue()


# --- The file ----------------------------------------------------------------------
def test_the_plate_says_what_each_filament_uses():
    plate = read_plate(io.BytesIO(three_mf()), 2)
    assert plate.filaments == {0: 2.97, 1: 6.16}                # the slicer's 1-based ids, 0-based keys
    assert all(isinstance(g, float) for g in plate.filaments.values())
    assert [o.name for o in plate.objects] == ["Bracket"] and plate.layers == 3     # the rest as before
    assert read_plate(io.BytesIO(three_mf()), 1).filaments == {0: 30.1}
    assert read_plate(io.BytesIO(three_mf()), 3).filaments == {}                   # no filament entries
    assert [o.name for o in read_plate(io.BytesIO(three_mf()), 3).objects] == ["Clip"]


# --- The trays of the report -------------------------------------------------------
def test_the_x1c_mapping_names_the_ams_tray():
    # A real X1C report: filament 4 from AMS unit 0 tray 3 (0-based) → "1-4", the others not used on this plate
    assert print_trays({"mapping": [65535, 65535, 65535, 3]}) == {3: "1-4"}
    assert print_trays({"mapping": [(2 << 8) | 1]}) == {0: "3-2"}
    assert print_trays({"mapping": [(128 << 8) | 0]}) == {0: "129-1"}          # an AMS HT is its own id


def test_ams_mapping_and_the_external_spool():
    assert print_trays({"ams_mapping": [0, 1]}) == {0: "1-1", 1: "1-2"}
    assert print_trays({"ams_mapping": [5, -1, 6]}) == {0: "2-2", 2: "2-3"}
    assert print_trays({"ams_mapping": [128]}) == {0: "129-1"}
    assert print_trays({"ams_mapping": [254]}) == {0: "ext"}
    assert print_trays({"ams_mapping": [255]}) == {0: "ext"}
    assert print_trays({"ams_mapping": [-1]}) == {}
    assert print_trays({"ams_mapping": []}) == {}


def test_ams_mapping2_is_the_fallback():
    # A real P1S printing from the external spool: ams_mapping -1, ams_mapping2 names AMS 255
    assert print_trays({"ams_mapping": [-1], "ams_mapping2": [{"ams_id": 255, "slot_id": 0}]}) == {0: "ext"}
    assert print_trays({"ams_mapping2": [{"ams_id": 0, "slot_id": 2}]}) == {0: "1-3"}
    assert print_trays({"ams_mapping2": [{"ams_id": 255, "slot_id": 255}]}) == {}   # 255 in slot_id: not used


def test_mapping_wins_and_nothing_is_none():
    assert print_trays({"mapping": [0x100], "ams_mapping": [0], "ams_mapping2": [{"ams_id": 0, "slot_id": 1}]}) == {0: "2-1"}
    assert print_trays({"mapping": [4, 0x8000, 0x8001, 0xFE00]}) == {1: "129-1", 3: "ext"}   # no tray 5, HT has one
    assert print_trays({"gcode_state": "RUNNING"}) is None and print_trays({}) is None


def test_slot_ids_are_the_ones_the_report_names():
    for slot in ("1-1", "1-4", "2-1", "4-4", "129-1", "135-1"):
        unit, tray = (int(n) - 1 for n in slot.split("-"))
        assert slot_id(unit, tray) == slot
    assert slot_id(254, 0) == "ext" and slot_id(255, 0) == "ext"
    assert tray_number("3-2") == 9                                  # the same numbering as ams_mapping


# --- The driver ---------------------------------------------------------------------
IDLE = {"gcode_state": "IDLE", "nozzle_temper": 25, "bed_temper": 24, "mc_percent": 0, "task_id": "0",
        "ams": {"ams": [{"id": "0", "tray": [{"id": str(i), "tray_type": t} for i, t in
                                             enumerate(("PLA", "PETG", "PLA", "PLA"))]}], "tray_now": "255"}}
RUNNING = {"gcode_state": "RUNNING", "nozzle_temper": 220, "bed_temper": 60, "mc_percent": 10,
           "subtask_name": "two", "gcode_file": "/data/Metadata/plate_2.gcode", "gcode_start_time": "1765600000",
           "task_id": "0", "total_layer_num": 3}

ECHO = {"ams_mapping": [1, 2, -1]}           # filament 1 → "1-2", filament 2 → "1-3", filament 3 unused


def x1c(**cfg) -> BambuPrinter:
    printer = BambuPrinter({"id": "x1", "name": "X1C", "serial": "S", "model": "x1c", "control": True,
                            "host": "192.168.1.50", "access_code": "12345678", **cfg}, lambda s: None)
    printer._apply({"print": IDLE})
    return printer


def plate_of(grams: dict[int, float]):
    return lambda *args: PlateObjects(labelled=False, filaments=grams)


def test_usage_after_an_echo_then_a_print(monkeypatch):
    """The ams_mapping echo comes while idle, just before the print: its trays belong to the print that starts next.
    The plate is read while the print runs, and its grams and trays are still there after the end."""
    monkeypatch.setattr(bambu_files, "load_plate", plate_of({0: 2.97, 1: 6.16}))

    async def scenario():
        printer = x1c()
        printer._loop = asyncio.get_running_loop()
        printer._apply({"print": ECHO})
        await asyncio.sleep(0.05)
        assert printer.state.status == "standby"
        assert await printer.print_usage("two") is None                 # no print of that name has run
        printer._apply({"print": {**RUNNING, **ECHO}})
        await printer._objects_task
        printer._apply({"print": {"gcode_state": "FINISH", "mc_percent": 100}})
        assert printer.state.status == "complete"
        assert await printer.print_usage("two") == [
            {"index": 0, "used_g": 2.97, "slot": "1-2"}, {"index": 1, "used_g": 6.16, "slot": "1-3"}]
        assert (await printer.print_usage("/cache/two.gcode.3mf"))[0]["used_g"] == 2.97   # the file's name
        assert await printer.print_usage("other") is None               # not this print
        assert printer._pending_trays == {}                             # nothing to leak into the next print
    asyncio.run(scenario())


def test_a_stale_echo_does_not_leak_into_the_next_print(monkeypatch):
    """The firmware keeps mapping after a print. Only a report from outside a print counts as the next print's
    echo, and the hub also checks the trays against the slots it saw loaded."""
    monkeypatch.setattr(bambu_files, "load_plate", plate_of({0: 2.97, 1: 6.16}))

    async def scenario():
        printer = x1c()
        printer._loop = asyncio.get_running_loop()
        printer._apply({"print": ECHO})
        printer._apply({"print": {**RUNNING, **ECHO}})
        await printer._objects_task
        printer._apply({"print": {"gcode_state": "FINISH"}})
        printer._apply({"print": {**ECHO}})                              # a stale echo while idle: dropped at the end
        printer._apply({"print": {**ECHO, "gcode_state": "IDLE"}})       # still the old mapping
        printer._apply({"print": {"gcode_state": "IDLE"}})
        assert printer._pending_trays == {}
        next_run = {**RUNNING, "subtask_name": "next", "gcode_start_time": "1765700000"}
        printer._apply({"print": next_run})                              # started without any mapping
        await printer._objects_task
        printer._apply({"print": {"gcode_state": "FINISH"}})
        assert await printer.print_usage("next") == [
            {"index": 0, "used_g": 2.97, "slot": None}, {"index": 1, "used_g": 6.16, "slot": None}]
    asyncio.run(scenario())


def test_grams_are_read_after_the_print_when_the_plate_failed(monkeypatch):
    calls = []

    def load(host, code, gcode_file, subtask, plate_idx, layers):
        calls.append((gcode_file, subtask, plate_idx, layers))
        if len(calls) < bambu.OBJECT_TRIES + 1:
            return None                                                 # the printer was still busy with the file
        return PlateObjects(labelled=False, filaments={0: 12.5})
    monkeypatch.setattr(bambu_files, "load_plate", load)
    monkeypatch.setattr(bambu, "OBJECT_TRIES", 1)
    monkeypatch.setattr(bambu, "OBJECT_RETRY_S", 0)
    monkeypatch.setattr(bambu, "USAGE_TRIES", 1)

    async def scenario():
        printer = x1c()
        printer._loop = asyncio.get_running_loop()
        printer._apply({"print": {"mapping": [3], **RUNNING, "subtask_name": "slow"}})
        await printer._objects_task
        printer._apply({"print": {"gcode_state": "FINISH"}})
        assert await printer.print_usage("slow") == [{"index": 0, "used_g": 12.5, "slot": "1-4"}]
        assert calls[-1] == ("/data/Metadata/plate_2.gcode", "slow", None, 3)
    asyncio.run(scenario())


def test_no_usage_without_the_lan_or_the_file(monkeypatch):
    def failing(*args):
        raise OSError("no route to host")
    monkeypatch.setattr(bambu_files, "load_plate", failing)
    monkeypatch.setattr(bambu, "USAGE_TRIES", 1)
    monkeypatch.setattr(bambu, "OBJECT_RETRY_S", 0)

    async def scenario():
        printer = x1c()
        printer._loop = asyncio.get_running_loop()
        printer._apply({"print": {"ams_mapping": [3], **RUNNING, "subtask_name": "gone"}})
        await printer._objects_task
        printer._apply({"print": {"gcode_state": "FINISH"}})
        assert await printer.print_usage("gone") is None                 # the plate cannot be read
        cloud = x1c(host="")
        assert await cloud.print_usage("anything") is None               # nothing to download from
    asyncio.run(scenario())


def test_a_print_ampi_starts_knows_its_trays(monkeypatch):
    """The ams_mapping AMPI sends is kept as the pending trays, in case the echo is missed; the external spool has
    no tray number there and is named only when the print uses that one filament."""
    async def scenario():
        printer = x1c()
        printer._loop = asyncio.get_running_loop()
        sent: list[dict] = []
        printer._client = SimpleNamespace(publish=lambda topic, data: (
            sent.append(json.loads(data)), SimpleNamespace(rc=0))[1])
        printer._connected = True

        async def answer(mappings):
            task = asyncio.create_task(printer.start_print("plate.3mf", mappings=mappings))
            await asyncio.sleep(0)
            command = sent[-1]["print"]
            printer._apply({"print": {"command": "project_file", "sequence_id": command["sequence_id"],
                                      "result": "success"}})
            await task
            return dict(printer._pending_trays)
        assert await answer({"use_ams": True, "ams_mapping": [1, -1, 2]}) == {0: "1-2", 2: "1-3"}
        assert await answer({"use_ams": False, "ams_mapping": [0]}) == {0: "ext"}
    asyncio.run(scenario())


# --- What the hub charges --------------------------------------------------------------
def bambu_hub(tmp_path) -> Hub:
    """A hub with a Bambu driver whose print_usage answers print_usage_result and records its calls."""
    hub = Hub(tmp_path)
    driver = FakeDriver({"id": "x1", "name": "X1C"}, hub._on_state)
    state = driver.state
    state.kind, state.online, state.status = "bambu", True, "complete"
    state.filaments = [Filament(slot=s, label=s, material="PLA", present=True) for s in ("1-1", "1-2", "1-3", "1-4")]
    driver.print_usage_result = None
    driver.calls = []

    async def print_usage(filename):
        driver.calls.append(filename)
        return driver.print_usage_result
    driver.print_usage = print_usage
    hub.drivers["x1"], hub.states["x1"] = driver, state
    return hub


def started(hub: Hub, file: str = "two") -> dict:
    """Starts the job of a print named file, with the spools loaded now, as handle_event does."""
    hub.states["x1"].filename = file
    return hub.jobs.on_event(Event("x1", "X1C", "print_started", "info", "started"), hub.states["x1"],
                             hub.spools.assigned("x1"))


def test_hub_charges_each_filament_to_its_tray(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        driver = hub.drivers["x1"]
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "1-2"})
        hub.spools.create({"name": "B", "net_weight": 1000, "printer_id": "x1", "slot": "1-3"})
        job = started(hub)
        driver.print_usage_result = [{"index": 0, "used_g": 2.97, "slot": "1-2"},
                                     {"index": 1, "used_g": 6.16, "slot": "1-3"}]
        assert driver.calls == []
        await hub._use_filament(job, 1.0, {"1-2", "1-3"})
        assert [round(s["remaining"], 1) for s in hub.spools.list()] == [997.0, 993.8]
        assert driver.calls == ["two"] and hub.events[-1]["kind"] == "spool_used"
    asyncio.run(scenario())


def test_hub_sums_filaments_that_share_a_tray(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        driver = hub.drivers["x1"]
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "1-2"})
        job = started(hub)
        driver.print_usage_result = [{"index": 0, "used_g": 2.97, "slot": "1-2"},
                                     {"index": 1, "used_g": 6.16, "slot": "1-2"}]
        await hub._use_filament(job, 1.0, {"1-2"})
        assert round(hub.spools.list()[0]["remaining"], 1) == 990.9      # 2.97 + 6.16
    asyncio.run(scenario())


def test_hub_charges_the_trays_that_hold_a_library_spool(tmp_path):
    """Both trays are known and were seen loaded; only one holds a spool of the library: that one is charged."""
    async def scenario():
        hub = bambu_hub(tmp_path)
        driver = hub.drivers["x1"]
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "1-2"})
        job = started(hub)
        driver.print_usage_result = [{"index": 0, "used_g": 2.97, "slot": "1-2"},
                                     {"index": 1, "used_g": 6.16, "slot": "1-3"}]
        await hub._use_filament(job, 1.0, {"1-2", "1-3"})
        assert round(hub.spools.list()[0]["remaining"], 1) == 997.0
    asyncio.run(scenario())


def test_hub_does_not_trust_a_tray_it_saw_unloaded(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        driver = hub.drivers["x1"]
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "1-2"})
        hub.spools.create({"name": "B", "net_weight": 1000, "printer_id": "x1", "slot": "1-3"})
        job = started(hub)
        driver.print_usage_result = [{"index": 0, "used_g": 2.97, "slot": "1-2"},
                                     {"index": 1, "used_g": 6.16, "slot": "1-3"}]
        await hub._use_filament(job, 1.0, {"1-2"})                       # "1-3" was never seen loaded
        assert [s["remaining"] for s in hub.spools.list()] == [1000, 1000]   # a stale echo: nothing charged
        assert [e["kind"] for e in hub.events] != ["spool_used"]
    asyncio.run(scenario())


def test_hub_falls_back_to_the_only_spool_for_one_filament(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        driver = hub.drivers["x1"]
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "1-2"})
        job = started(hub)
        driver.print_usage_result = [{"index": 0, "used_g": 10.0, "slot": "1-4"}]        # a tray we did not see
        await hub._use_filament(job, 1.0, {"1-2"})
        assert round(hub.spools.list()[0]["remaining"], 1) == 990.0      # the only spool in the seen slots
    asyncio.run(scenario())


def test_hub_charges_a_cancelled_print_by_its_share(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        driver = hub.drivers["x1"]
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "1-2"})
        hub.spools.create({"name": "B", "net_weight": 1000, "printer_id": "x1", "slot": "1-3"})
        job = started(hub)
        driver.print_usage_result = [{"index": 0, "used_g": 10.0, "slot": "1-2"},
                                     {"index": 1, "used_g": 20.0, "slot": "1-3"}]
        await hub._use_filament(job, 0.5, {"1-2", "1-3"})
        assert [round(s["remaining"], 1) for s in hub.spools.list()] == [995.0, 990.0]
    asyncio.run(scenario())


def test_hub_still_asks_the_gcode_check_without_usage(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        hub.states["x1"].kind = "moonraker"
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "1-2"})
        job = started(hub, "part.gcode")
        asked = []

        async def analyze(printer_id, filename):
            asked.append(filename)
            return {"tools": [{"index": 0, "used_g": 40.0}]}
        hub.analyze_printer_file = analyze
        await hub._use_filament(job, 1.0, {"1-2"})                     # print_usage None: the analysis charges
        assert asked == ["part.gcode"] and round(hub.spools.list()[0]["remaining"], 1) == 960.0
    asyncio.run(scenario())
