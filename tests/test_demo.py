"""Demo mode: simulated printers go through the real mapping functions; demo files exercise the G-code check."""

import asyncio
import json

from ampi.config import Config, normalize_printer
from ampi.gcode_check import analyze
from ampi.hub import Hub
from ampi.printers import create_driver
import time

import pytest

from ampi.printers.base import PrinterError
from ampi.printers.demo import DEMO_FILES, DEMO_PRINTERS, SENT_JOB_S, SWAP_EMPTY_S, demo_gcode, seed


def test_seed_writes_printers_and_events(tmp_path):
    seed(tmp_path)
    printers = Config(tmp_path / "config.json").data["printers"]
    assert [p["type"] for p in printers] == [p["type"] for p in DEMO_PRINTERS]
    assert {p.get("scenario") for p in printers} == {"printing", "alert", "idle", None}
    events = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e["kind"] == "printer_alert" for e in events)


def test_demo_printers_look_like_real_ones():
    states = {}
    for cfg in json.loads(json.dumps(DEMO_PRINTERS)):      # a copy, as the config would hand it over
        driver = create_driver(cfg, lambda s: None)
        driver.refresh()
        states[cfg["id"]] = driver.state
    u1 = states["demo-u1"]
    assert u1.status == "printing" and [h.label for h in u1.heaters][:4] == ["Kopf 1", "Kopf 2", "Kopf 3", "Kopf 4"]
    assert u1.detection["Spaghetti"] is True and u1.active_tool == "Kopf 2"
    x1 = states["demo-x1c"]
    assert x1.status == "printing" and len(x1.filaments) == 4 and x1.filaments[0].label == "AMS 1 · 1"
    alert = states["demo-a1mini"]
    assert alert.status == "paused" and alert.alerts and alert.alerts[0].level == "critical"
    assert states["demo-a1mini-2"].status == "standby"
    mmu = states["demo-mmu"]                     # a Voron with a four-gate Happy Hare MMU
    assert [f.label for f in mmu.filaments] == ["Gate 0", "Gate 1", "Gate 2", "Gate 3"]
    assert mmu.filaments[1].loaded and mmu.filaments[3].present is None


def test_demo_printer_without_camera():
    # Through the config normalisation, as `ampi serve --demo` loads them: it keeps only the keys it knows
    drivers = {}
    for raw in json.loads(json.dumps(DEMO_PRINTERS)):
        cfg = normalize_printer(raw, set())
        driver = create_driver(cfg, lambda s: None)
        driver.refresh()
        drivers[cfg["id"]] = driver
    assert drivers["demo-a1mini-2"].state.camera is False
    assert asyncio.run(drivers["demo-a1mini-2"].snapshot()) is None
    for pid, driver in drivers.items():
        if pid == "demo-a1mini-2":
            continue
        if pid == "demo-marlin":       # a Marlin board has no camera of its own in the demo either
            assert driver.state.camera is False, pid
        else:
            assert driver.state.camera is True, pid


def test_demo_files_trigger_different_findings():
    target = {"name": "Snapmaker U1", "kind": "moonraker", "model": "u1", "nozzles": 4}
    verdicts = {name: analyze(demo_gcode(name), name, target) for name in DEMO_FILES}
    assert verdicts["gearbox_housing_PETG.gcode"]["verdict"] == "ok", verdicts["gearbox_housing_PETG.gcode"]["findings"]
    assert {f["code"] for f in verdicts["lamp_shade_PLA.gcode"]["findings"]} >= {"flow", "no_fan"}
    assert "wrong_printer" in {f["code"] for f in verdicts["bracket_A1mini_profile.gcode"]["findings"]}


def test_demo_commands_change_the_simulation(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = create_driver({"id": "d", "name": "Demo", "type": "demo", "model": "u1", "scenario": "printing"},
                               hub._on_state)
        hub.drivers["d"], hub.states["d"] = driver, driver.state
        await hub.perform("d", "pause", {})
        assert driver.state.status == "paused"
        await hub.perform("d", "resume", {})
        assert driver.state.status == "printing"
        files = await hub.list_files("d")
        report = await hub.analyze_printer_file("d", files[0]["name"])
        assert report["target"] == "Demo"

    asyncio.run(scenario())


def demo(pid: str, **extra):
    cfg = dict(next(p for p in DEMO_PRINTERS if p["id"] == pid), **extra)
    driver = create_driver(cfg, lambda s: None)
    driver.refresh()
    return driver


def test_a_demo_bambu_printer_takes_a_file_prints_it_and_finishes():
    async def scenario():
        x1 = demo("demo-x1c")
        assert x1.state.can_upload and x1.state.can_set_slots
        with pytest.raises(PrinterError):
            await x1.upload("teil.3mf", b"data")                      # it is still printing its own job
        await x1.cancel()
        await x1.upload("teil.3mf", b"data")
        assert x1.card["/teil.3mf"][0] == 4
        assert await x1.download("teil.3mf") == b"data"                 # read back for the check on confirmation
        tools = [{"index": 0, "type": "PETG", "color": "#1E5BD8"}]
        payload, words = x1.filament_mapping(tools, None)              # BambuPrinter's checks on the demo AMS
        assert payload == {"use_ams": True, "ams_mapping": [2]} and words == ["Filament 1 → AMS 1 · 3"]
        await x1.start_print("teil.3mf", mappings=payload, leveling=True, plate=1)
        x1.refresh()
        assert x1.state.status == "printing" and x1.state.filename == "teil.3mf"
        x1.started -= SENT_JOB_S + 1                                  # a minute later
        x1.refresh()
        assert x1.state.status == "complete" and x1.state.progress == 1.0
        await x1.start_print("Benchy_multicolor.3mf")                 # a file of its own prints as long as before
        assert not x1.short and x1.total_s > SENT_JOB_S * 6
    asyncio.run(scenario())


def test_a_sent_demo_print_reports_what_it_used_like_a_real_bambu_printer():
    """The grams come from the plate of the sent 3MF, the trays from the start's ams_mapping – as print_usage of a
    real Bambu printer reads them from the print file and the report. The demo's own prints and Klipper printers have
    none: the hub reads those through the G-code check."""
    import io

    from ampi.printers.bambu_files import read_plate
    from tests.test_bambu_usage import three_mf

    async def scenario():
        x1 = demo("demo-x1c")
        await x1.cancel()
        await x1.upload("organizer.gcode.3mf", three_mf(plates=(2,)))
        await x1.start_print("organizer.gcode.3mf", mappings={"use_ams": True, "ams_mapping": [1, 2]}, plate=2)
        expected = [{"index": 0, "used_g": 2.97, "slot": "1-2"}, {"index": 1, "used_g": 6.16, "slot": "1-3"}]
        assert await x1.print_usage("organizer.gcode.3mf") == expected            # while it runs
        x1.started -= SENT_JOB_S + 1
        x1.refresh()
        assert x1.state.status == "complete"
        assert await x1.print_usage("/organizer.gcode.3mf") == expected           # after it, by the file's name
        assert await x1.print_usage("other.3mf") is None                          # not this print
        plate = read_plate(io.BytesIO(three_mf(plates=(2,))), 2)                 # the same plate pass as a real one
        assert await x1.skipped_share("organizer.gcode.3mf", {"12": 1}) == plate.use.left_out({"12": 1}, None)
        assert await x1.printed_share("organizer.gcode.3mf", 2) == plate.use.printed_share(2)
        await x1.start_print("Benchy_multicolor.3mf")                             # a file of its own
        assert await x1.print_usage("Benchy_multicolor.3mf") is None
        await x1.upload("plain.3mf", b"not a zip")
        x1.active = False
        await x1.start_print("plain.3mf", mappings={"use_ams": False, "ams_mapping": [0]})
        assert x1.sent_trays == {0: "ext"} and await x1.print_usage("plain.3mf") is None
        u1 = demo("demo-u1")
        assert await u1.print_usage(u1.state.filename or "x.gcode") is None
    asyncio.run(scenario())


def test_the_hub_takes_a_sent_demo_print_off_its_spools(tmp_path):
    from ampi.monitor import Event
    from tests.test_bambu_usage import three_mf

    async def scenario():
        hub = Hub(tmp_path)
        cfg = dict(next(p for p in DEMO_PRINTERS if p["id"] == "demo-x1c"))
        x1 = create_driver(cfg, hub._on_state)
        x1.refresh()
        hub.drivers[x1.state.id], hub.states[x1.state.id] = x1, x1.state
        await x1.cancel()
        await x1.upload("organizer.gcode.3mf", three_mf(plates=(2,)))
        await x1.start_print("organizer.gcode.3mf", mappings={"use_ams": True, "ams_mapping": [1, 2]}, plate=2)
        x1.refresh()
        loaded = hub.spools.assigned(x1.state.id)                   # the demo AMS's tagged spools, as AMPI keeps them
        assert {"1-2", "1-3"} <= set(loaded)
        before = {s["id"]: s["remaining"] for s in hub.spools.list()}
        job = hub.jobs.on_event(Event(x1.state.id, x1.state.name, "print_started", "info", "started"), x1.state,
                                hub.spools.assigned(x1.state.id))
        await hub._use_filament(job, 1.0, {"1-1", "1-2", "1-3", "1-4"})
        used = {s["id"]: before[s["id"]] - s["remaining"] for s in hub.spools.list()}    # kept to 0.1 g
        assert used[loaded["1-2"]] == pytest.approx(2.97, abs=0.05)
        assert used[loaded["1-3"]] == pytest.approx(6.16, abs=0.05)
        assert sum(used.values()) == pytest.approx(2.97 + 6.16, abs=0.1)   # no other spool is charged
        assert hub.events[-1]["kind"] == "spool_used"
    asyncio.run(scenario())


TWO_COLOUR_X1C = "\n".join([
    "; HEADER_BLOCK_START", "; generated by BambuStudio 02.04.00.70",
    "; model printing time: 30m 0s; total estimated time: 31m 0s", "; total layer number: 1",
    "; total filament weight [g] : 4.20,3.15", "; HEADER_BLOCK_END", "; EXECUTABLE_BLOCK_START",
    "M83", "M620 S0A", "T0", "M621 S0A", "M109 S220", ";LAYER_CHANGE", ";Z:0.2", "G1 Z0.2 F600",
    "G1 X70 Y70 F12000", "G1 X120 Y70 E2.2 F6000", "M620 S1A", "T1", "M621 S1A", "M109 S220", "G1 X130 Y70 F12000",
    "G1 X180 Y70 E2.2 F6000",
    "; EXECUTABLE_BLOCK_END", "; CONFIG_BLOCK_START", "; printer_model = Bambu Lab X1 Carbon",
    "; nozzle_diameter = 0.4", "; filament_type = PLA;PLA", "; filament_colour = #161616;#F2F2F2",
    "; CONFIG_BLOCK_END", ""]).encode()


def test_the_check_treats_a_demo_printer_like_the_one_it_plays(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        for pid in ("demo-x1c", "demo-u1"):
            driver = create_driver(dict(next(p for p in DEMO_PRINTERS if p["id"] == pid)), hub._on_state)
            hub.drivers[pid], hub.states[pid] = driver, driver.state
            driver.refresh()
        x1 = hub.drivers["demo-x1c"]
        await x1.cancel()
        x1.refresh()                                                # idle: the hub takes in the AMS's tagged spools
        hub._on_state(x1.state)                                     # as the monitoring loop hands on each report
        target = hub.gcode_target("demo-x1c")
        assert (target["kind"], target["slots"]) == ("bambu", 4)
        assert hub.gcode_target("demo-u1")["kind"] == "moonraker"
        loaded = hub.spools.assigned("demo-x1c")                   # the RFID spools of the demo AMS
        assert {"1-1", "1-2"} <= set(loaded)
        codes = lambda report: [f["code"] for f in report["findings"]]
        report = await hub.analyze_gcode(TWO_COLOUR_X1C, "organizer.gcode", "demo-x1c")
        assert codes(report).count("spool_left") == 2               # black from 1-1, white from 1-2: enough on both
        assert "spool_short" not in codes(report)
        hub.spools.update(loaded["1-2"], {"remaining": 2})
        hub.spools_changed()
        report = await hub.analyze_gcode(TWO_COLOUR_X1C, "organizer.gcode", "demo-x1c")
        assert codes(report).count("spool_short") == 1 and codes(report).count("spool_left") == 1
    asyncio.run(scenario())


def test_a_demo_bambu_printer_takes_the_filament_of_a_slot():
    async def scenario():
        x1, mini = demo("demo-x1c"), demo("demo-a1mini-2")
        with pytest.raises(PrinterError):
            await x1.set_slot("1-4", "PLA Silk", "#FF8800")            # busy printing
        await x1.cancel()
        with pytest.raises(PrinterError):
            x1.check_slot("1-4", "Unobtainium", "#FF8800")
        assert x1.slot_options()["materials"] and x1.slot_suggestion("PLA Matte", "#ff8800")[1] == "#FF8800"
        await x1.set_slot("1-1", "PETG HF", "#FF8800")
        slot = next(f for f in x1.state.filaments if f.slot == "1-1")
        assert (slot.material, slot.color, slot.rfid) == ("PETG", "#FF8800", None)   # entered by hand: no tag
        assert slot.remaining == 80                                    # the rest stays the same spool's
        await mini.set_slot("ext", "PLA", "#2244AA")
        assert [(f.slot, f.material, f.color) for f in mini.state.filaments] == [("ext", "PLA", "#2244AA")]
        u1 = demo("demo-u1")
        assert u1.slot_options() is None
        with pytest.raises(PrinterError):
            await u1.upload("teil.gcode", b"G1")
    asyncio.run(scenario())


def test_the_demo_a1_mini_pauses_for_what_a_real_one_reports(tmp_path):
    """A real A1 mini has no spaghetti detection: Bambu's texts for it hold no such code, and its xcam only knows the
    build plate marker. Its demo pauses because the external spool ran out, with the print error a real one sends."""
    mini = demo("demo-a1mini")
    [alert] = mini.state.alerts
    assert (mini.state.status, alert.level, alert.code) == ("paused", "critical", "07FF_8011")
    assert alert.text == mini.state.message == "Filament ist aufgebraucht"     # a text of its own, offline
    assert mini.state.detection == {"Bauplatte erkennen": True}
    assert "Spaghetti" in demo("demo-x1c").state.detection                      # the X1C has one
    seed(tmp_path)
    past = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [e["text"] for e in past if e["printer_id"] == "demo-a1mini"] == [
        "A1 mini: Filament ist aufgebraucht.", "A1 mini: Der Druck ist pausiert. Grund: Filament ist aufgebraucht."]


def test_two_demo_x1c_carry_spools_of_their_own():
    tags = lambda driver: {f.rfid["tag"] for f in driver.state.filaments if f.rfid}
    one, two = demo("demo-x1c"), demo("demo-x1c", id="demo-x1c-2", name="Bambu X1C 2")
    assert len(tags(one)) == len(tags(two)) == 3 and not tags(one) & tags(two)
    assert tags(demo("demo-x1c")) == tags(one)                        # the same printer keeps its spools


def test_the_demo_x1c_can_swap_a_spool_without_a_tag(tmp_path):
    x1 = demo("demo-x1c")
    assert x1.swap_at is None                                         # off unless the settings ask for it
    x1 = demo("demo-x1c", spool_swap_s=30)
    slot4 = lambda: next(f for f in x1.state.filaments if f.slot == "1-4")
    assert slot4().present and slot4().rfid is None
    x1.swap_at = time.time() - 1
    x1.refresh()
    assert not slot4().present
    x1.swap_at = time.time() - SWAP_EMPTY_S - 1
    x1.refresh()
    assert slot4().present and slot4().color == "#F57C00" and x1.swap_at is None
    config = Config(tmp_path / "config.json")
    config.update({"printers": [dict(DEMO_PRINTERS[1], spool_swap_s="45"), dict(DEMO_PRINTERS[2], spool_swap_s="x")]})
    assert [p.get("spool_swap_s") for p in config.data["printers"]] == [45.0, None]

