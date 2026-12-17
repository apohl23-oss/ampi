"""Object skipping on Bambu Lab printers: the print's file, its objects, s_obj and the skip_objects command."""

import asyncio
import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from ampi.hub import Hub
from ampi.monitor import Event
from ampi.printers import PrinterError, bambu, bambu_files
from ampi.printers.bambu import BambuPrinter
from ampi.printers.bambu_files import PlateObjects, file_candidates, gcode_outlines, plate_hint, read_plate

# As Bambu Studio writes them: the object ids (identify_id) are not numbered from 1, and copies share a name
SLICE_INFO = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <plate>
    <metadata key="index" value="1"/>
    <metadata key="label_object_enabled" value="true"/>
    <object identify_id="12" name="Other.stl" skipped="false" />
  </plate>
  <plate>
    <metadata key="index" value="2"/>
    <metadata key="label_object_enabled" value="{labelled}"/>
    <object identify_id="47" name="Bracket.stl" skipped="false" />
    <object identify_id="58" name="Bracket.stl" skipped="false" />
    <object identify_id="61" name="Clip_small.stl" skipped="false" />
    <object identify_id="70" name="Spare.stl" skipped="true" />
  </plate>
</config>
"""
PLATE_2 = """; HEADER_BLOCK_START
; total layer number: 2
; HEADER_BLOCK_END
M83
G90
G1 X5 Y5 F3000
; start printing object, unique label id: 47
G1 X20 Y20 F3000
G1 X30 Y20 E1.2
G1 X30 Y30 E1.2
G1 X20 Y30 E1.2
G1 X20 Y20 E1.2
G1 X90 Y90 F9000
G1 X91 Y91 E-0.8
; stop printing object, unique label id: 47
; start printing object, unique label id: 58
G1 X60 Y20
G1 X70 Y20 E1 ; a comment X999
G2 X70 Y30 I0 J5 E1
G1 X60 Y30 E1
G1 X60 Y20 E1
; stop printing object, unique label id: 58
G1 X150 Y150 E5
; start printing object, unique label id: 61
G1 X40 Y50
G91
G1 X10 E1
G1 Y10 E1
G1 X-10 E1
G1 Y-10 E1
G90
; stop printing object, unique label id: 61
"""
PLATE_1 = "; total layer number: 9\n; start printing object, unique label id: 12\nG1 X1 Y1 E1\nG1 X9 Y9 E1\n"


def three_mf(plates=(1, 2), labelled="true") -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("Metadata/slice_info.config", SLICE_INFO.format(labelled=labelled))
        for number in plates:
            z.writestr(f"Metadata/plate_{number}.gcode", PLATE_2 if number == 2 else PLATE_1)
        z.writestr("Metadata/plate_2.json", '{"bbox_objects": [{"id": 73}]}')    # other ids: not used
    return data.getvalue()


# --- Finding and reading the file ------------------------------------------------
def test_file_candidates_from_the_report():
    assert file_candidates("Cube.gcode.3mf", "Cube") == [
        "/Cube.gcode.3mf", "/cache/Cube.gcode.3mf", "/Cube.3mf", "/cache/Cube.3mf"]
    # A path to the plate's G-code is no file name; "&amp;" also tried as "&", as the file on the printer has it
    names = file_candidates("/data/Metadata/plate_2.gcode", "Box &amp; Lid")
    assert names[:2] == ["/Box &amp; Lid.gcode.3mf", "/cache/Box &amp; Lid.gcode.3mf"]
    assert "/Box & Lid.gcode.3mf" in names and "/cache/Box & Lid.3mf" in names
    assert file_candidates("", "") == [] and file_candidates("", "a/b") == []


def test_plate_hint_from_the_file_name_or_plate_idx():
    assert plate_hint("/data/Metadata/plate_3.gcode", 1) == 3
    assert plate_hint("Part_plate_2.gcode.3mf", None) == 2
    assert plate_hint("Part.gcode.3mf", "2") == 2
    assert plate_hint("", None) is None and plate_hint("", 0) is None


def test_objects_of_the_running_plate():
    plate = read_plate(io.BytesIO(three_mf()), 2)
    assert plate.labelled and plate.layers == 2
    assert [(o.id, o.name, o.skipped) for o in plate.objects] == [
        ("47", "Bracket 1", False), ("58", "Bracket 2", False), ("61", "Clip small", False), ("70", "Spare", True)]
    first, second, clip, spare = plate.objects
    # Outlines only from extruding moves: travel and the wipe at 90/91 and the line outside every object do not count
    assert {tuple(p) for p in first.polygon} == {(20, 20), (30, 20), (30, 30), (20, 30)}
    assert first.center == [25.0, 25.0]
    assert {tuple(p) for p in second.polygon} == {(60, 20), (70, 20), (70, 30), (60, 30)}
    assert {tuple(p) for p in clip.polygon} == {(40, 50), (50, 50), (50, 60), (40, 60)}     # relative moves (G91)
    assert spare.polygon is None and spare.center is None         # never printed: listed, but without an outline


def test_the_plate_must_be_clear():
    assert [o.id for o in read_plate(io.BytesIO(three_mf(plates=(2,))), None).objects][0] == "47"   # the only one
    assert [o.id for o in read_plate(io.BytesIO(three_mf()), 1).objects] == ["12"]
    with pytest.raises(ValueError):
        read_plate(io.BytesIO(three_mf()), None)                   # two plates, the printer names none
    with pytest.raises(ValueError):
        read_plate(io.BytesIO(three_mf()), 5)
    with pytest.raises(ValueError):
        read_plate(io.BytesIO(three_mf(plates=())), 2)             # not sliced
    assert not read_plate(io.BytesIO(three_mf(labelled="false")), 2).labelled


def test_absolute_extrusion_counts_only_what_is_pushed_out():
    # Absolute E: a wipe that draws filament back (E falls) does not count, nor does the travel after it
    outlines, layers = gcode_outlines([
        "M82\n", "G92 E0\n", "; start printing object, unique label id: 5\n", "G1 X0 Y0\n",
        "G1 X10 Y0 E2\n", "G1 X10 Y10 E3\n", "G1 X50 Y50 E2.4\n", "G1 X0 Y10\n", "G1 E3\n", "G1 X0 Y0 E4\n"])
    assert layers is None
    assert {tuple(p) for p in outlines["5"]} == {(0, 0), (10, 0), (10, 10), (0, 10)}


# --- The driver --------------------------------------------------------------------
RUNNING = {"gcode_state": "RUNNING", "nozzle_temper": 220, "bed_temper": 60, "mc_percent": 10,
           "subtask_name": "brackets", "gcode_file": "/data/Metadata/plate_2.gcode", "gcode_start_time": "1765600000",
           "task_id": "0", "total_layer_num": 2, "s_obj": []}


def a1(control=True, **cfg) -> BambuPrinter:
    printer = BambuPrinter({"id": "a1", "name": "A1 mini", "serial": "S", "model": "a1mini", "control": control,
                            "host": "192.168.1.50", "access_code": "12345678", **cfg}, lambda s: None)
    return printer


def connect(printer: BambuPrinter) -> list[dict]:
    sent: list[dict] = []
    printer._client = SimpleNamespace(publish=lambda topic, data: (sent.append(json.loads(data)), SimpleNamespace(rc=0))[1])
    printer._connected = True
    return sent


def test_driver_reads_the_objects_once_per_print(monkeypatch):
    calls = []

    def load(host, code, gcode_file, subtask, plate_idx, layers):
        calls.append((gcode_file, subtask, plate_idx, layers))
        return read_plate(io.BytesIO(three_mf()), plate_hint(gcode_file, plate_idx))
    monkeypatch.setattr(bambu_files, "load_plate", load)

    async def scenario():
        printer = a1()
        printer._loop = asyncio.get_running_loop()
        printer._apply({"print": RUNNING})
        assert printer.state.objects == [] and not printer.state.skip_supported
        assert "werden vom Drucker gelesen" in printer.state.skip_note
        await printer._objects_task
        state = printer.state
        assert [o.name for o in state.objects] == ["Bracket 1", "Bracket 2", "Clip small", "Spare"]
        assert state.skip_supported and state.skip_note == "" and state.bed == [0.0, 0.0, 180.0, 180.0]
        printer._apply({"print": {"s_obj": [58], "mc_percent": 20}})      # the printer reports what it skips
        assert [o.skipped for o in printer.state.objects] == [False, True, False, True]
        assert len(calls) == 1 and calls[0] == ("/data/Metadata/plate_2.gcode", "brackets", None, 2)
        printer._apply({"print": {"gcode_state": "FINISH"}})
        assert printer.state.objects == [] and not printer.state.skip_supported and printer.state.skip_note == ""
    asyncio.run(scenario())


@pytest.mark.parametrize("result, note", [
    (None, "nicht gefunden"),
    (PlateObjects(objects=[], labelled=False), "ohne Objektbeschriftung"),
    (OSError("timed out"), "nicht vom Drucker lesen"),
])
def test_driver_says_why_it_cannot_skip(monkeypatch, result, note):
    def load(*args):
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(bambu_files, "load_plate", load)
    monkeypatch.setattr(bambu, "OBJECT_RETRY_S", 0)

    async def scenario():
        printer = a1()
        printer._loop = asyncio.get_running_loop()
        printer._apply({"print": RUNNING})
        await printer._objects_task
        assert not printer.state.skip_supported and note in printer.state.skip_note
    asyncio.run(scenario())


def layer_checked(calls):
    """load_plate on a printer that holds the plate of RUNNING (2 layers): with another layer count the file is
    passed over as an older one of that name, as bambu_files.load_plate does."""
    def load(host, code, gcode_file, subtask, plate_idx, layers):
        calls.append(layers)
        return read_plate(io.BytesIO(three_mf()), plate_hint(gcode_file, plate_idx)) if layers in (None, 2) else None
    return load


def test_driver_looks_again_once_the_printer_corrects_the_layer_count(monkeypatch):
    # An A1 mini reported the 47 layers of the print before for a while after the start; AMPI passed over its own
    # file of 50 layers and could not skip objects for the whole print
    calls = []
    monkeypatch.setattr(bambu_files, "load_plate", layer_checked(calls))
    monkeypatch.setattr(bambu, "OBJECT_RETRY_S", 0)

    async def scenario():
        printer = a1()
        printer._loop = asyncio.get_running_loop()
        printer._apply({"print": {**RUNNING, "total_layer_num": 47}})
        await printer._objects_task
        assert calls == [47, 47, 47] and not printer.state.skip_supported
        printer._apply({"print": {"mc_percent": 11}})                 # same count: no new search
        assert printer._objects_task.done() and len(calls) == 3
        printer._apply({"print": {"total_layer_num": 2}})
        assert "werden vom Drucker gelesen" in printer.state.skip_note
        await printer._objects_task
        assert calls[3:] == [2] and printer.state.skip_supported and len(printer.state.objects) == 4
    asyncio.run(scenario())


def test_driver_reads_the_layer_count_anew_for_every_try(monkeypatch):
    calls = []
    load = layer_checked(calls)

    async def scenario():
        printer = a1()

        def corrected(*args):
            plate = load(*args)
            printer._store["total_layer_num"] = 2       # the printer corrects it while AMPI waits between tries
            return plate
        monkeypatch.setattr(bambu_files, "load_plate", corrected)
        monkeypatch.setattr(bambu, "OBJECT_RETRY_S", 0)
        printer._loop = asyncio.get_running_loop()
        printer._apply({"print": {**RUNNING, "total_layer_num": 47}})
        await printer._objects_task
        assert calls == [47, 2] and printer.state.skip_supported
        assert printer._plate_hints[3] == 2               # what print_usage reads the grams with after the print
    asyncio.run(scenario())


def test_cloud_mode_cannot_skip(monkeypatch):
    monkeypatch.setattr(bambu_files, "load_plate", lambda *a: read_plate(io.BytesIO(three_mf()), 2))

    async def scenario():
        printer = a1(control=False)
        printer._loop = asyncio.get_running_loop()
        printer._apply({"print": RUNNING})
        await printer._objects_task
        assert printer.state.objects and not printer.state.skip_supported
        assert "Entwicklermodus" in printer.state.skip_note
    asyncio.run(scenario())


def test_skip_objects_sends_the_ids_and_waits_for_the_printer():
    async def scenario():
        printer = a1()
        sent = connect(printer)
        task = asyncio.create_task(printer.skip_objects(["47", "61"]))
        await asyncio.sleep(0)
        command = sent[-1]["print"]
        assert command["command"] == "skip_objects" and command["obj_list"] == [47, 61]
        # A status report that happens to carry the same sequence id is no answer
        printer._apply({"print": {"command": "push_status", "sequence_id": command["sequence_id"]}})
        await asyncio.sleep(0)
        assert not task.done()
        printer._apply({"print": {"command": "skip_objects", "sequence_id": command["sequence_id"],
                                  "result": "success"}})
        await task
        assert printer._acks == {}
    asyncio.run(scenario())


def test_skip_objects_reports_a_refusal_and_a_missing_answer(monkeypatch):
    monkeypatch.setattr(bambu, "SKIP_ACK_S", 0.05)

    async def scenario():
        printer = a1()
        sent = connect(printer)
        task = asyncio.create_task(printer.skip_objects(["47"]))
        await asyncio.sleep(0)
        printer._apply({"print": {"command": "skip_objects", "sequence_id": sent[-1]["print"]["sequence_id"],
                                  "result": "fail", "reason": "not supported"}})
        with pytest.raises(PrinterError, match="abgelehnt.*not supported"):
            await task
        with pytest.raises(PrinterError, match="noch nicht bestätigt"):
            await printer.skip_objects(["47"])
        printer._store["s_obj"] = [47]                     # no answer, but the printer reports it skipped
        await printer.skip_objects(["47"])
        with pytest.raises(PrinterError):
            await printer.skip_objects([])                 # an empty list is never sent
        assert all(m["print"]["obj_list"] for m in sent)
    asyncio.run(scenario())


def test_skip_through_the_hub_is_bound_to_the_running_print(tmp_path, monkeypatch):
    monkeypatch.setattr(bambu_files, "load_plate", lambda *a: read_plate(io.BytesIO(three_mf()), 2))
    monkeypatch.setattr(bambu, "SKIP_ACK_S", 0.05)

    async def scenario():
        hub = Hub(tmp_path)
        printer = a1()
        printer.on_update = hub._on_state
        sent = connect(printer)
        printer._loop = asyncio.get_running_loop()
        printer._apply({"print": RUNNING})
        await printer._objects_task
        hub.drivers["a1"], hub.states["a1"] = printer, printer.state
        job = hub.jobs.on_event(Event("a1", "A1 mini", "print_started", "info", "started"), printer.state)["uid"]
        params = {"objects": ["Bracket 2"], "job": job, "file": "brackets"}
        printer._store["s_obj"] = [58]                     # answer by report, as the A1 mini may give it
        assert "Bracket 2" in await hub.perform("a1", "skip_objects", params)
        assert sent[-1]["print"]["obj_list"] == [58]
        printer._apply({"print": {"s_obj": [58]}})
        with pytest.raises(PrinterError, match="schon übersprungen"):
            await hub.perform("a1", "skip_objects", params)
        with pytest.raises(PrinterError, match="alle verbleibenden"):
            await hub.perform("a1", "skip_objects", {**params, "objects": ["Bracket 1", "Clip small"]})
    asyncio.run(scenario())
