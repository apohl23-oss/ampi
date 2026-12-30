"""The SwapTek tool changers (Bambu Lab H3C, P3C) report their heads, external spools and AMS climate in their own
layout. Both fixtures are real reports: a tester's H3C while it printed, a tester's P3C after a print."""

import asyncio
import copy
import json
from pathlib import Path

import pytest

from ampi import diagnose
from ampi.hub import Hub
from ampi.i18n import tr
from ampi.printers import PrinterError, bambu
from ampi.printers.bambu import BambuPrinter
from tests.test_spool_watch import ams_printer, plain, tagged

FIXTURES = Path(__file__).parent / "fixtures" / "printers"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def replay(name: str):
    return diagnose.replay(load(name))


def test_the_nozzle_is_the_mounted_heads_not_the_top_level_value():
    # The H3C printed at 220 °C while nozzle_temper said 35 and nozzle_target_temper 0
    assert [(h.actual, h.target) for h in replay("bambu-h3c-printing").heaters_of("nozzle")] == [(220.0, 220.0)]
    assert [(h.actual, h.target) for h in replay("bambu-p3c-finished").heaters_of("nozzle")] == [(171.0, 0.0)]
    # Other single-nozzle printers keep the top-level value (finer than the packed whole degrees)
    assert [h.actual for h in replay("bambu-p1s-external-spool").heaters_of("nozzle")] == [139.9375]


def test_the_mounted_head_is_the_active_tool_and_feeds_the_loaded_tray():
    state = replay("bambu-h3c-printing")
    head = tr("Head {n}", n=8)
    assert state.active_tool == head
    assert [(f.slot, f.head) for f in state.filaments if f.loaded] == [("33-8", head)]
    assert replay("bambu-p3c-finished").active_tool == ""          # every head parked after the print


def test_each_heads_external_spool_is_shown():
    spools = {f.slot: f for f in replay("bambu-h3c-printing").filaments if f.slot.startswith("ext")}
    assert list(spools) == ["ext-247", "ext-248", "ext-249", "ext-250"]
    tpu = spools["ext-247"]                                       # head 9 printed from it before
    assert (tpu.label, tpu.material, tpu.color, tpu.vendor, tpu.remaining, tpu.loaded) == (
        tr("Head {n} · external spool", n=9), "TPU", "#FBDB65", "TPU 75A (2.85mm)", 86, False)
    assert spools["ext-249"].remaining is None                    # -1: not known
    # A P3C without external spools reports seven empty virtual slots: none of them is a filament
    assert not [f for f in replay("bambu-p3c-finished").filaments if f.slot.startswith("ext")]
    # Odd entries are skipped, never fatal
    assert bambu._head_spools(["x", None, {"id": "12", "tray_type": "PLA"}], {}, "") == []


def test_an_external_head_spool_is_never_entered_on_the_printer():
    p = BambuPrinter({"id": "h3c", "name": "H3C", "serial": "S", "model": "h3c", "control": True,
                      "host": "192.168.1.50", "access_code": "12345678"}, lambda s: None)
    p._apply({"print": copy.deepcopy(load("bambu-h3c-printing")["report"])})
    assert any(f.slot == "ext-247" for f in p.state.filaments)
    with pytest.raises(PrinterError):
        p.check_slot("ext-247", "TPU", "#FFFFFF")


def test_external_head_spools_stay_out_of_the_spool_watch(tmp_path):
    # Like the Bambu external spool, nothing reports a spool going out or in there: no library entry, no question
    async def scenario():
        hub = Hub(tmp_path)
        state = ams_printer(hub, "h3c", "H3C")
        state.filaments = [tagged("ext-247"), plain("ext-249")]
        hub._on_state(state)
        await asyncio.sleep(0.05)
        assert hub.spools.list() == [] and hub.spool_watch.list() == []
    asyncio.run(scenario())


def test_the_built_in_ams_reports_humidity_per_drying_zone():
    h3c = replay("bambu-h3c-printing").ams
    assert [(u["id"], u["humidity_pct"], u["temp_c"]) for u in h3c] == [("32-0", 26, 30.7), ("32-1", 23, 31.6)]
    assert [u["label"] for u in h3c] == [tr("{ams} · slots {slots}", ams=tr("Built-in AMS"), slots=slots)
                                         for slots in ("6, 8", "1, 2, 3, 4, 5, 7, 9")]
    # One zone only: the AMS keeps its own name and id
    assert [(u["id"], u["label"], u["humidity_pct"]) for u in replay("bambu-p3c-finished").ams] == [
        ("33", tr("Built-in AMS"), 33)]
    # A classic AMS still reports at unit level
    assert [(u["id"], u["humidity_pct"]) for u in replay("bambu-x1c-ams").ams] == [("0", 34)]
