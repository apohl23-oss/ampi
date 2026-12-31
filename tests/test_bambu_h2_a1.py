"""Testers' reports of an A1 mini and an H2C: what AMPI makes of the A1 series' fans and of the H2 series' external
spools (print.vir_slot)."""

import asyncio
import json
from pathlib import Path

import pytest

from ampi import diagnose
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
