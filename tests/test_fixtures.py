"""Real printers as regression tests: every report in tests/fixtures/printers is replayed through the mapping.

A new report comes from `ampi diagnose` or Control → "Download report". If a deliberate change alters what AMPI makes
of a printer, review the difference with `python -m ampi diagnose --replay tests/fixtures/printers/*.json` and accept
it with `--update`.
"""

import json
from pathlib import Path

import pytest

from ampi import diagnose
from ampi.model import STATUSES

FIXTURES = sorted((Path(__file__).parent / "fixtures" / "printers").glob("*.json"))


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_there_are_reports_for_both_printer_families():
    kinds = {load(p)["kind"] for p in FIXTURES}
    assert {"moonraker", "bambu"} <= kinds


@pytest.mark.parametrize("path", FIXTURES, ids=[p.stem for p in FIXTURES])
def test_report_still_maps_the_same(path):
    report = load(path)
    current = diagnose.summarize(diagnose.replay(report))
    assert current == report["expected"], (
        f"{path.name}: AMPI now maps this printer differently. Check with "
        f"`python -m ampi diagnose --replay {path.as_posix()}`; accept with --update.")


@pytest.mark.parametrize("path", FIXTURES, ids=[p.stem for p in FIXTURES])
def test_report_is_complete_and_anonymous(path):
    report = load(path)
    assert report["ampi_diagnose"] == diagnose.FORMAT and report["kind"] in ("moonraker", "bambu", "flashforge", "reprap")
    state = diagnose.replay(report)
    assert state.online and state.status in STATUSES
    if path.stem != "fly-c8":  # a controller board without extruder/bed (kinematics: none)
        assert any(h.kind == "nozzle" for h in state.heaters) and any(h.kind == "bed" for h in state.heaters)
    assert diagnose.sanitize(report) == report, "the stored report still contains something the sanitiser removes"


def test_known_details_of_the_maintainers_printers():
    by_name = {p.stem: diagnose.summarize(diagnose.replay(load(p))) for p in FIXTURES}
    u1 = by_name["snapmaker-u1"]
    assert [h[0] for h in u1["heaters"]][:4] == ["extruder", "extruder1", "extruder2", "extruder3"]
    assert u1["light"] is not None and u1["position"] and u1["detection_flags"] >= 4
    x1c = by_name["bambu-x1c-ams"]
    assert ["chamber", "chamber", False] in x1c["heaters"]        # firmware 01.12 reports it in device.ctc
    assert len(x1c["filaments"]) == 4
    assert len(by_name["bambu-a1mini-ams-lite"]["filaments"]) == 4
    assert [f[0] for f in by_name["bambu-a1mini-external-spool"]["filaments"]] == ["ext"]
    # A tester's P1S (firmware 01.10.00.00) during bed levelling: its chamber_temper of 5 is no sensor, so no chamber
    p1s = by_name["bambu-p1s-external-spool"]
    assert p1s["model"] == "p1" and p1s["status"] == "printing" and p1s["light"] is True
    assert [h[0] for h in p1s["heaters"]] == ["nozzle", "bed"]
    # A tester's P3C (firmware 01.01.00.00) after a print: the built-in AMS has id 33 and seven slots, its HMS fan
    # message is kept, and the chamber comes from device.ctc
    p3c = by_name["bambu-p3c-finished"]
    assert p3c["model"] == "p3c" and p3c["status"] == "complete" and len(p3c["filaments"]) == 7
    assert p3c["alerts"] == ["hms-0300_3300_0001_0001"] and ["chamber", "chamber", False] in p3c["heaters"]
    # A tester's X1C (firmware 01.12.01.00, no AMS) at layer 1 of a cloud print from the external spool: tray_now 254
    # is that spool, its vir_slot entry is no second one, the chamber comes from device.ctc, and stg_cur 0 (printing)
    # names no stage
    x1c_ext = by_name["bambu-x1c-external-spool"]
    assert x1c_ext["status"] == "printing" and x1c_ext["filaments"] == [["ext", "PLA", "#161616"]]
    assert ["chamber", "chamber", False] in x1c_ext["heaters"] and x1c_ext["alerts"] == []
    x1c_state = diagnose.replay(load(next(p for p in FIXTURES if p.stem == "bambu-x1c-external-spool")))
    assert x1c_state.progress == 0.16 and x1c_state.remaining_s == 40 * 60
    assert (x1c_state.layer, x1c_state.total_layers) == (1, 30)
    assert x1c_state.filaments[0].loaded and x1c_state.message == ""
    # A tester's VzBot 330 on RepRapFirmware 3.4.6: fan 1 follows the hotend (thermostatic.heaters before RRF 3.5),
    # so AMPI must not offer to set it
    vzbot = by_name["reprap-vzbot-rrf346"]
    assert ["F1", False] in vzbot["fans"] and ["F0", True] in vzbot["fans"]
    assert [h[1] for h in vzbot["heaters"]] == ["nozzle", "bed"]
    # The same P1S after a print of 1050 layers: FINISH with an empty gcode_file, print_type idle and stg_cur 255
    done = by_name["bambu-p1s-finished"]
    assert done["status"] == "complete" and done["light"] is True and done["alerts"] == []
    assert [h[0] for h in done["heaters"]] == ["nozzle", "bed"] and done["filaments"] == [["ext", "PLA", "#FFFFFF"]]
    state = diagnose.replay(load(next(p for p in FIXTURES if p.stem == "bambu-p1s-finished")))
    assert state.progress == 1.0 and state.layer == state.total_layers == 1050 and state.filename == "print-job"
    assert [f[0] for f in p1s["fans"]] == ["part", "aux", "chamber"]
    assert p1s["filaments"] == [["ext", "PLA", "#FFFFFF"]]
    p1s_state = diagnose.replay(load(next(p for p in FIXTURES if p.stem == "bambu-p1s-external-spool")))
    assert p1s_state.progress == 0.02 and p1s_state.remaining_s == 273 * 60 and p1s_state.total_layers == 339
    assert p1s_state.filaments[0].loaded                                  # tray_now 254: the external spool
    assert p1s_state.message == "Bett wird vermessen"                   # stg_cur 1, the nozzle at 140 °C
    # First real FlashForge: a colleague's Creator 5 Pro on firmware 2.0.0 (the driver follows docs for 1.9.x)
    c5 = by_name["flashforge-creator5pro"]
    assert c5["model"] == "creator5pro" and c5["status"] == "standby" and c5["light"] is True
    assert [h[0] for h in c5["heaters"]] == ["T0", "T1", "T2", "T3", "bed", "chamber"]
    assert ["chamber", "chamber", True] in c5["heaters"]                  # the Pro heats its chamber
    assert [(f[1], f[2]) for f in c5["filaments"]] == [("PETG", "#21CC3D"), ("PETG", "#F82D29"),
                                                       ("PETG", "#1B1B1B"), ("PETG", "#FFFFFF")]
    c5_state = diagnose.replay(load(next(p for p in FIXTURES if p.stem == "flashforge-creator5pro")))
    assert c5_state.disk_free_gb == 4.01 and not c5_state.can_manage_storage     # free space, but no delete command
    # The colleague's Creator 5 Pro on firmware 2.0.2 after a 6-hour print: "completed" with printProgress 0.0 and
    # layer 1000 of 1000 is a finished print at 100 %
    c5_done = by_name["flashforge-creator5pro-complete"]
    assert c5_done["status"] == "complete" and c5_done["active_head"] == "" and c5_done["alerts"] == []
    done_state = diagnose.replay(load(next(p for p in FIXTURES if p.stem == "flashforge-creator5pro-complete")))
    assert done_state.progress == 1.0 and done_state.remaining_s == 0.0 and done_state.elapsed_s == 21553
    # The next print, layer 2: head 3 prints at 245 °C while head 1 warms up to 170 °C for its turn; the active head is
    # the one in currentSlot (3), not the one with a target
    c5_next = by_name["flashforge-creator5pro-preheat"]
    assert c5_next["status"] == "printing" and c5_next["active_head"] == "T2"
    next_state = diagnose.replay(load(next(p for p in FIXTURES if p.stem == "flashforge-creator5pro-preheat")))
    assert [h.target for h in next_state.heaters if h.kind == "nozzle"] == [170, 0, 245, 0]
