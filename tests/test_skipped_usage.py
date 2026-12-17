"""Filament of objects a print left out: what each object takes per layer, read from the print file, and what the
hub does not charge after a skip (Bambu skip_objects, Klipper EXCLUDE_OBJECT)."""

import asyncio
import io
import zipfile

from ampi import gcode_check
from ampi.i18n import tr
from ampi.model import Filament, PrintObject
from ampi.monitor import Event
from ampi.object_use import ObjectUse, object_key
from ampi.printers import bambu_files
from ampi.printers.bambu_files import PlateObjects, read_plate
from tests.test_bambu_usage import RUNNING, bambu_hub, started, x1c


# --- The arithmetic --------------------------------------------------------------------------
def use_of_two_cubes() -> ObjectUse:
    """Tool 0: 4 mm purge line, two cubes of 10 mm per layer on layers 1–3 → 64 mm in all."""
    use = ObjectUse()
    use.add(None, 0, 0, 4.0)
    for layer in (1, 2, 3):
        use.add("A", 0, layer, 10.0)
        use.add("B", 0, layer, 10.0)
    return use


def test_the_layers_after_the_skip_are_not_used():
    use = use_of_two_cubes()
    assert use.total == {0: 64.0}
    assert use.left_out({"B": 1}) == {0: 20 / 64}               # layers 2 and 3 of B
    assert use.left_out({"B": 0}) == {0: 30 / 64}               # skipped before it was printed: all of B
    assert use.left_out({"A": 0, "B": 0}) == {0: 60 / 64}        # the purge line stays
    assert use.left_out({"B": 3}) == {}                         # skipped on its last layer: all printed


def test_the_layer_of_the_skip_is_charged():
    # The printer may have printed the object on that layer before the skip
    assert use_of_two_cubes().left_out({"A": 2}) == {0: 10 / 64}


def test_a_cancelled_print_ends_at_its_last_layer():
    use = use_of_two_cubes()
    assert use.left_out({"B": 0}, end_layer=2) == {0: 20 / 64}   # layer 3 was never printed by anything
    assert use.left_out({"B": 2}, end_layer=2) == {}



def test_a_cancelled_print_used_its_layers_up_to_the_last():
    use = use_of_two_cubes()
    assert use.printed_share(0) == {0: 4 / 64}                  # stopped in the start sequence: the purge line
    assert use.printed_share(1) == {0: 24 / 64}                 # the layer it stopped on counts in full
    assert use.printed_share(3) == {0: 1.0} and use.printed_share(9) == {0: 1.0}
    two = ObjectUse()
    two.add(None, 0, 0, 2.0)
    two.add("A", 0, 1, 8.0)
    two.add("B", 1, 2, 5.0)
    assert two.printed_share(1) == {0: 1.0, 1: 0.0}             # filament 2 had not started yet

def test_unknown_layers_and_objects_are_charged():
    use = use_of_two_cubes()
    assert use.left_out({"B": None}) == {}                      # when it was skipped is unknown
    assert use.left_out({"C": 0}) == {}                         # the file does not label it
    assert use.left_out({}) == {}


def test_tools_are_kept_apart():
    use = ObjectUse()
    use.add("A", 0, 1, 10.0)
    use.add("B", 1, 1, 4.0)
    use.add("B", 1, 2, 4.0)
    use.add(None, 1, 2, 2.0)                                    # a purge of tool 1
    assert use.left_out({"B": 1}) == {1: 0.4}
    assert use.left_out({"A": 0, "B": 0}) == {0: 1.0, 1: 0.8}


def test_object_names_compare_as_klipper_reports_them():
    assert object_key(" 'Cube_id_0_copy_0' ") == "CUBE_ID_0_COPY_0"
    use = ObjectUse()
    use.add(object_key("Cube_id_0"), 0, 1, 10.0)
    use.add(None, 0, 1, 10.0)
    assert use.left_out({"cube_id_0": 0}) == {0: 0.5}           # the state's id in any case


# --- A Bambu Lab plate ------------------------------------------------------------------------
SLICE_INFO = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <plate>
    <metadata key="index" value="1"/>
    <metadata key="label_object_enabled" value="true"/>
    <object identify_id="47" name="Cube.stl" skipped="false" />
    <object identify_id="58" name="Cube.stl" skipped="false" />
    <filament id="1" type="PLA" used_g="9.2" />
    <filament id="2" type="PLA" used_g="2.8" />
  </plate>
</config>
"""
# As Bambu Studio writes it: "; CHANGE_LAYER" comes before the wipe and the stop of the layer's last object, and
# M73 L names the layer the printer reports after them. T255/T1000 are no filaments.
PLATE = """; total layer number: 2
M83
T1000
G1 X0 Y0 E2
; CHANGE_LAYER
M73 L1
; start printing object, unique label id: 47
G1 X1 Y1 E5
G1 X9 Y1 E5
G1 X9 Y9 E5
; stop printing object, unique label id: 47
T1
; start printing object, unique label id: 58
G1 X20 Y20 E4
; CHANGE_LAYER
G1 X21 Y20 E-1
; stop printing object, unique label id: 58
M73 L2
; start printing object, unique label id: 58
G1 X20 Y20 E1
G1 X25 Y25 E3
; stop printing object, unique label id: 58
T255
T0
; start printing object, unique label id: 47
G1 X1 Y1 E6
; stop printing object, unique label id: 47
"""


def plate_file() -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("Metadata/slice_info.config", SLICE_INFO)
        z.writestr("Metadata/plate_1.gcode", PLATE)
    return data.getvalue()


def test_the_plate_counts_each_object_per_layer():
    plate = read_plate(io.BytesIO(plate_file()))
    use = plate.use
    assert use.total == {0: 23.0, 1: 7.0}
    assert use.objects["47"] == {0: {1: 15.0, 2: 6.0}}
    assert use.objects["58"] == {1: {1: 3.0, 2: 4.0}}           # the wipe after "; CHANGE_LAYER" is layer 1's
    assert [o.id for o in plate.objects] == ["47", "58"] and plate.layers == 2      # the rest as before
    assert use.left_out({"58": 1}) == {1: 4 / 7}
    assert use.left_out({"47": 0, "58": 1}) == {0: 21 / 23, 1: 4 / 7}


def test_without_m73_the_layer_comments_count():
    plain = PLATE.replace("M73 L1\n", "").replace("M73 L2\n", "")
    outlines, layers = bambu_files.gcode_outlines(io.StringIO(plain), use := ObjectUse())
    assert layers == 2 and set(outlines) == {"47", "58"}
    assert use.objects["58"] == {1: {1: 4.0, 2: 3.0}}           # here the wipe falls on layer 2: a guess either way


def test_a_bambu_printer_names_the_share_of_the_print_that_ended(monkeypatch):
    use = ObjectUse()
    use.add("47", 0, 1, 6.0)
    use.add("47", 0, 2, 6.0)
    use.add(None, 0, 1, 8.0)
    plate = PlateObjects(objects=[PrintObject(id="47", name="Cube")], filaments={0: 2.0}, use=use)
    monkeypatch.setattr(bambu_files, "load_plate", lambda *args: plate)

    async def scenario():
        printer = x1c()
        printer._loop = asyncio.get_running_loop()
        assert await printer.skipped_share("two", {"47": 1}) is None           # no print of that name yet
        printer._apply({"print": RUNNING})
        await printer._objects_task
        printer._apply({"print": {"gcode_state": "FINISH"}})
        assert await printer.skipped_share("two", {"47": 1}) == {0: 0.3}
        assert await printer.skipped_share("two", {"47": 1}, end_layer=1) == {}
        assert await printer.skipped_share("other", {"47": 1}) is None
    asyncio.run(scenario())


# --- What the hub charges ------------------------------------------------------------------------
def test_the_hub_keeps_the_layer_of_each_skip(tmp_path):
    hub = bambu_hub(tmp_path)
    state = hub.states["x1"]
    state.status, state.layer = "printing", None
    state.objects = [PrintObject(id="47", name="A", skipped=True), PrintObject(id="58", name="B")]
    hub._note_skips(state)
    assert hub._skips["x1"] == {"47": None}                      # the printer has not named the layer yet
    state.layer = 5
    hub._note_skips(state)
    assert hub._skips["x1"] == {"47": 5}
    state.layer = 7
    state.objects[1].skipped = True
    hub._note_skips(state)
    assert hub._skips["x1"] == {"47": 5, "58": 7}                # the first layer seen stays
    (tmp_path / "other").mkdir()
    other = bambu_hub(tmp_path / "other")
    other.states["x1"].objects = [PrintObject(id="1", name="A")]
    other._note_skips(other.states["x1"])
    assert other._skips == {}                                   # nothing skipped, nothing kept


def test_the_hub_does_not_charge_what_skipped_objects_left(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        driver = hub.drivers["x1"]
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "1-2"})
        job = started(hub)
        driver.print_usage_result = [{"index": 0, "used_g": 10.0, "slot": "1-2"}]
        asked = []

        async def skipped_share(filename, skipped, end_layer=None):
            asked.append((filename, skipped, end_layer))
            return {0: 0.25}
        driver.skipped_share = skipped_share
        await hub._use_filament(job, 1.0, {"1-2"}, {"47": 3})
        assert asked == [("two", {"47": 3}, None)]
        assert round(hub.spools.list()[0]["remaining"], 1) == 992.5             # 10 g less a quarter
        assert hub.events[-1]["text"].endswith(tr("skipped objects not counted"))
    asyncio.run(scenario())


def test_the_hub_charges_in_full_when_the_share_is_unknown(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        driver = hub.drivers["x1"]
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "1-2"})
        job = started(hub)
        driver.print_usage_result = [{"index": 0, "used_g": 10.0, "slot": "1-2"}]

        async def broken(filename, skipped, end_layer=None):
            raise OSError("gone")
        driver.skipped_share = broken
        await hub._use_filament(job, 1.0, {"1-2"}, {"47": 3})
        assert round(hub.spools.list()[0]["remaining"], 1) == 990.0
        assert tr("skipped objects not counted") not in hub.events[-1]["text"]
    asyncio.run(scenario())


KLIPPER = """M83
G1 X0 Y0 E2
;LAYER_CHANGE
SET_PRINT_STATS_INFO CURRENT_LAYER=1
EXCLUDE_OBJECT_START NAME=Cube_id_0_copy_0
G1 X10 Y0 E10
EXCLUDE_OBJECT_END NAME=Cube_id_0_copy_0
EXCLUDE_OBJECT_START NAME=Cube_id_1_copy_0
G1 X20 Y0 E10
EXCLUDE_OBJECT_END NAME=Cube_id_1_copy_0
;LAYER_CHANGE
SET_PRINT_STATS_INFO CURRENT_LAYER=2
EXCLUDE_OBJECT_START NAME=Cube_id_0_copy_0
G1 X10 Y10 E10
EXCLUDE_OBJECT_END NAME=Cube_id_0_copy_0
EXCLUDE_OBJECT_START NAME=Cube_id_1_copy_0
G1 X20 Y10 E8
EXCLUDE_OBJECT_END NAME=Cube_id_1_copy_0
"""


def test_the_gcode_check_counts_klipper_objects():
    use = gcode_check.object_use(KLIPPER.encode(), "cubes.gcode")
    assert use.total == {0: 40.0}
    assert use.objects["CUBE_ID_1_COPY_0"] == {0: {1: 10.0, 2: 8.0}}
    assert use.left_out({"CUBE_ID_1_COPY_0": 1}) == {0: 0.2}
    # Without SET_PRINT_STATS_INFO the layer comments count, the first being layer 1, as Moonraker's would
    plain = "\n".join(line for line in KLIPPER.splitlines() if not line.startswith("SET_PRINT_STATS_INFO"))
    assert gcode_check.object_use(plain.encode(), "cubes.gcode").objects["CUBE_ID_1_COPY_0"] == {0: {1: 10.0, 2: 8.0}}
    assert gcode_check.scan(KLIPPER).use is None                # the normal check collects nothing of this


def test_the_hub_reads_the_file_of_a_klipper_print_once_more(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        driver = hub.drivers["x1"]
        hub.states["x1"].kind = "moonraker"
        hub.states["x1"].filaments = [Filament(slot="0", label="T0", material="PLA", present=True)]
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "0"})
        job = started(hub, "cubes.gcode")
        downloads, checked = [], []

        async def download(filename):
            downloads.append(filename)
            return KLIPPER.encode()

        async def analyze(printer_id, filename, data=None):
            checked.append(data is not None)
            return {"tools": [{"index": 0, "used_g": 40.0}]}
        driver.download, hub.analyze_printer_file = download, analyze
        await hub._use_filament(job, 1.0, {"0"}, {"Cube_id_1_copy_0": 1})
        assert downloads == ["cubes.gcode"] and checked == [True]              # one download for both
        assert round(hub.spools.list()[0]["remaining"], 1) == 968.0            # 40 g less 20 %
    asyncio.run(scenario())


def test_the_end_of_a_print_hands_over_its_skips(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        state = hub.states["x1"]
        job = started(hub)
        calls = []

        async def use_filament(job, share, slots=frozenset(), skipped=None, end_layer=None, heads=None):
            calls.append((job["uid"], share, skipped, end_layer))
        hub._use_filament = use_filament
        hub._skips["x1"] = {"47": 4}
        state.status, state.progress, state.layer = "cancelled", 0.5, 9
        await hub.handle_event(Event("x1", "X1C", "print_cancelled", "warn", "cancelled"), state)
        await asyncio.sleep(0.05)
        assert calls == [(job["uid"], 0.5, {"47": 4}, 9)]       # a cancelled print ends at its layer
        assert "x1" not in hub._skips                           # nothing left for the next print
    asyncio.run(scenario())


def test_a_cancelled_print_is_charged_by_the_progress_it_last_reported(tmp_path):
    # Both drivers report no progress once a print is cancelled (seen on the X1C, the A1 mini and the U1), so the
    # share handed on is the last one seen while it ran: the fallback where the file's layers are unknown
    async def scenario():
        hub = bambu_hub(tmp_path)
        state = hub.states["x1"]
        state.filename = "two"
        calls = []

        async def use_filament(job, share, slots=frozenset(), skipped=None, end_layer=None, heads=None):
            calls.append((job["file"], share, end_layer))
        hub._use_filament = use_filament
        state.status, state.progress, state.layer = "printing", 0.5, 20
        hub._on_state(state)                          # the monitor announces the start
        await asyncio.sleep(0.05)
        state.progress, state.layer = 0.93, 32
        hub._on_state(state)
        state.status, state.progress = "cancelled", None
        hub._on_state(state)                          # and the cancel
        await asyncio.sleep(0.05)
        assert calls == [("two", 0.93, 32)] and "x1" not in hub._progress
    asyncio.run(scenario())



def test_a_cancelled_print_is_charged_by_the_layers_of_its_file(tmp_path):
    # A cancel on the X1C at layer 3 of 33 reported 60 % (the slicer's M73 counts the start sequence's time) and
    # charged 4 g of 6.1 g; the layers up to the last one took a tenth of that
    async def scenario():
        hub = bambu_hub(tmp_path)
        driver = hub.drivers["x1"]
        hub.states["x1"].kind = "moonraker"
        hub.states["x1"].filaments = [Filament(slot="0", label="T0", material="PLA", present=True)]
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "0"})
        job = started(hub, "cubes.gcode")
        downloads, checked = [], []

        async def download(filename):
            downloads.append(filename)
            return KLIPPER.encode()

        async def analyze(printer_id, filename, data=None):
            checked.append(data is not None)
            return {"tools": [{"index": 0, "used_g": 40.0}]}
        driver.download, hub.analyze_printer_file = download, analyze
        await hub._use_filament(job, 0.9, {"0"}, None, 1)      # 2 mm before layer 1, 20 mm on it, of 40 mm
        assert downloads == ["cubes.gcode"] and checked == [True]
        assert round(hub.spools.list()[0]["remaining"], 1) == 978.0            # 55 %, not the 90 % reported
    asyncio.run(scenario())


def test_a_cancelled_bambu_print_is_charged_by_the_layers_of_its_plate(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        driver = hub.drivers["x1"]
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "x1", "slot": "1-2"})
        driver.print_usage_result = [{"index": 0, "used_g": 10.0, "slot": "1-2"}]
        asked, answers = [], [{0: 0.1}, None, {0: 0.5}]

        async def printed_share(filename, end_layer):
            asked.append((filename, end_layer))
            return answers.pop(0)

        async def skipped_share(filename, skipped, end_layer=None):
            return {0: 0.2}
        driver.printed_share, driver.skipped_share = printed_share, skipped_share
        remaining = []
        for skipped in (None, None, {"47": 1}):
            job = started(hub)
            await hub._use_filament(job, 0.6, {"1-2"}, skipped, 3)
            remaining.append(round(hub.spools.list()[0]["remaining"], 1))
        assert asked == [("two", 3)] * 3
        # 10 % of 10 g; unknown layers: the 60 % progress; half the plate less the fifth a skipped object left
        assert remaining == [999.0, 993.0, 990.0]
    asyncio.run(scenario())


def test_a_bambu_printer_names_what_a_cancelled_print_used(monkeypatch):
    use = ObjectUse()
    use.add("47", 0, 1, 6.0)
    use.add("47", 0, 2, 6.0)
    use.add(None, 0, 1, 8.0)
    plate = PlateObjects(objects=[PrintObject(id="47", name="Cube")], filaments={0: 2.0}, use=use)
    monkeypatch.setattr(bambu_files, "load_plate", lambda *args: plate)

    async def scenario():
        printer = x1c()
        printer._loop = asyncio.get_running_loop()
        assert await printer.printed_share("two", 1) is None                   # no print of that name yet
        printer._apply({"print": RUNNING})
        await printer._objects_task
        printer._apply({"print": {"gcode_state": "FAILED"}})
        assert await printer.printed_share("two", 1) == {0: 0.7}
        assert await printer.printed_share("other", 1) is None
    asyncio.run(scenario())


def test_the_end_of_a_print_hands_over_the_heads_it_was_started_on(tmp_path):
    async def scenario():
        hub = bambu_hub(tmp_path)
        state = hub.states["x1"]
        calls = []

        async def use_filament(job, share, slots=frozenset(), skipped=None, end_layer=None, heads=None):
            calls.append(heads)
        hub._use_filament = use_filament
        for stored in ("cache/two", "other"):
            started(hub)
            hub._note_heads("x1", stored, {0: 2, 1: 3})
            state.status = "complete"
            await hub.handle_event(Event("x1", "X1C", "print_finished", "info", "done"), state)
            await asyncio.sleep(0.05)
            assert "x1" not in hub._start_heads                 # used once, by the print that ended
        return calls
    # The file the heads were noted for must be the one that ended: one started on the display knows none
    assert asyncio.run(scenario()) == [{0: 2, 1: 3}, None]
