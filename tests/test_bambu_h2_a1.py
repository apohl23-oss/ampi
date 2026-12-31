"""Testers' reports of an A1 mini and an H2C: what AMPI makes of the A1 series' fans and of the H2 series' external
spools (print.vir_slot)."""

import asyncio
import copy
import json
from pathlib import Path

import pytest

from ampi import diagnose
from ampi.gcode_check import material_key, propose_slots
from ampi.i18n import tr
from ampi.printers import PrinterError
from ampi.printers.bambu import BambuPrinter

FIXTURES = Path(__file__).parent / "fixtures" / "printers"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def replay(name: str):
    return diagnose.replay(load(name))


# --- A1 series: the part fan only ------------------------------------------
def test_an_a1_mini_has_only_its_part_fan():
    # Its firmware sends big_fan1_speed and big_fan2_speed ("0") though the A1 mini has neither fan
    report = load("bambu-a1mini-ams-lite-ext")
    assert {"big_fan1_speed", "big_fan2_speed"} <= set(report["report"])
    assert [f.id for f in diagnose.replay(report).fans] == ["part"]


@pytest.mark.parametrize("model", ["a1", "a1mini"])
def test_the_whole_a1_series_drops_the_phantom_fans(model):
    report = load("bambu-a1mini-ams-lite-ext")
    report["model"] = model
    assert [f.id for f in diagnose.replay(report).fans] == ["part"]


@pytest.mark.parametrize("name", ["bambu-p1s-external-spool", "bambu-x1c-ams"])
def test_other_models_keep_their_aux_and_chamber_fans(name):
    assert [f.id for f in replay(name).fans] == ["part", "aux", "chamber"]


def test_an_a1_mini_refuses_the_aux_fan():
    printer = BambuPrinter({"id": "a1", "name": "A1 mini", "serial": "S", "model": "a1mini", "control": True},
                           lambda s: None)
    printer.state = diagnose.replay(load("bambu-a1mini-ams-lite-ext"))
    printer.state.can_control = True
    sent = []
    printer._gcode = sent.append
    with pytest.raises(PrinterError):
        asyncio.run(printer.set_fan("aux", 0.5))
    asyncio.run(printer.set_fan("part", 0.5))
    assert sent == ["M106 P1 S128"]


# --- H2 series: an external spool per nozzle, only in vir_slot ---------------
def h2c(**changes) -> dict:
    """The tester's H2C (idle, left nozzle active, PLA in the left external spool 254, the right one 255 empty)."""
    report = copy.deepcopy(load("bambu-h2c-idle"))
    store = report["report"]
    if "right" in changes:                    # something in the right external spool (255)
        right = next(s for s in store["vir_slot"] if s["id"] == "255")
        right.update(tray_type=changes["right"][0], tray_color=changes["right"][1].lstrip("#") + "FF")
    if "snow" in changes:                     # what each nozzle is fed from: {extruder id: snow}
        for extruder in store["device"]["extruder"]["info"]:
            extruder["snow"] = changes["snow"].get(extruder["id"], extruder["snow"])
    return report


def externals(report: dict) -> list[tuple]:
    return [(f.slot, f.label, f.material, f.color, f.loaded, f.head)
            for f in diagnose.replay(report).filaments if f.slot.startswith("ext")]


def test_the_h2c_shows_its_left_external_spool_on_the_left_nozzle():
    # Extruder 1 (left) reports snow 0xFEFF: fed from 254, the left external spool; 255 names no material
    report = load("bambu-h2c-idle")
    assert "vt_tray" not in report["report"]
    assert externals(report) == [("ext-l", tr("External spool (left)"), "PLA", "#161616", True, tr("Left nozzle"))]


def test_both_external_spools_left_before_right_each_on_its_nozzle():
    report = h2c(right=("PETG", "#FF0000"), snow={0: 0xFFFE})       # the right nozzle fed from 255
    assert externals(report) == [
        ("ext-l", tr("External spool (left)"), "PLA", "#161616", True, tr("Left nozzle")),
        ("ext-r", tr("External spool (right)"), "PETG", "#FF0000", True, tr("Right nozzle"))]


def test_an_external_spool_no_nozzle_is_fed_from_is_not_loaded():
    report = h2c(right=("PETG", "#FF0000"), snow={1: 0xFFFF})       # the left nozzle fed from nothing
    assert [(slot, loaded, head) for slot, _l, _m, _c, loaded, head in externals(report)] == [
        ("ext-l", False, ""), ("ext-r", False, "")]


def test_a_vt_tray_stays_the_one_external_spool():
    report = h2c()
    report["report"]["vt_tray"] = {"id": "254", "tray_type": "PETG", "tray_color": "FFFFFFFF"}
    assert [(slot, material) for slot, _l, material, *_ in externals(report)] == [("ext", "PETG")]


def test_single_nozzle_printers_keep_their_ext_slot():
    report = load("bambu-a1mini-ams-lite-ext")
    assert externals(report) == [("ext", tr("External spool"), "PETG", "#000000", False, "")]
    assert [f.slot for f in replay("bambu-p1s-external-spool").filaments] == ["ext"]


def h2c_printer() -> BambuPrinter:
    printer = BambuPrinter({"id": "h2c", "name": "H2C", "serial": "S", "model": "h2c", "control": True},
                           lambda s: None)
    printer.state = diagnose.replay(load("bambu-h2c-idle"))
    printer.state.can_control = True
    return printer


def tools(*pairs):
    return [{"index": i, "label": f"Filament {i + 1}", "type": m, "material": material_key(m), "color": c}
            for i, m, c in pairs]


def test_an_h2_external_spool_is_shown_only():
    # Neither a start nor ams_filament_setting is measured for it: AMPI never proposes it, sends from it or stores
    # a filament in it
    printer = h2c_printer()
    filaments = [vars(f) for f in printer.state.filaments]
    assert propose_slots(filaments, tools((0, "PLA", "#161616"))) == {"0": "2-4"}
    only_external = [f for f in filaments if f["slot"] in ("ext-l", "1-4")]       # PETG in 1-4: no PLA but ext-l
    assert propose_slots(only_external, tools((0, "PLA", "#161616"))) == {}
    with pytest.raises(PrinterError):
        printer.filament_mapping(tools((0, "PLA", "#161616")), {"0": "ext-l"})
    with pytest.raises(PrinterError):
        printer.check_slot("ext-l", "PLA", "#161616")
