"""Filament library: spools with remaining amount, scale, slots, consumption after a print and the G-code check."""

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi.db import Database
from ampi.gcode_check import analyze, propose_slots
from ampi.hub import Hub
from ampi.model import Filament, Heater, PrinterState
from ampi.monitor import Event
from ampi.spools import SpoolError, SpoolStore, from_scale, grams_to_metres, normalize, spool_material
from ampi.web import create_app
from tests.test_server import FakeDriver


def test_new_spool_is_full_and_named():
    spool = normalize({"vendor": "Polymaker", "material": "PLA", "color_name": "Black", "color": "1a1a1a",
                       "net_weight": "750"})
    assert spool["remaining"] == 750 and spool["name"] == "Polymaker PLA Black" and spool["color"] == "#1A1A1A"
    with pytest.raises(SpoolError):
        normalize({"net_weight": "viel"})


def test_scale_and_length():
    assert from_scale(1190, 190) == 1000
    assert from_scale(150, 190) == 0                     # lighter than the empty spool: nothing left
    with pytest.raises(SpoolError):
        from_scale(800, None)
    assert round(grams_to_metres(1000, 1.24, 1.75)) == 335   # 1 kg PLA 1.75 mm ≈ 335 m


def test_store_assign_weigh_consume(tmp_path):
    store = SpoolStore(Database(tmp_path / "ampi.db"))
    a = store.create({"name": "A", "net_weight": 1000, "spool_weight": 190, "printer_id": "u1", "slot": "0"})
    b = store.create({"name": "B", "net_weight": 1000, "remaining": 400})
    assert store.summary("u1", "0") == {"id": a["id"], "name": "A", "remaining": 1000, "net_weight": 1000,
                                        "share": 1.0, "color": "", "colors": [], "color_type": "single"}
    store.assign(b["id"], "u1", "0")                     # B takes the slot, A leaves it
    assert store.in_slot("u1", "0")["id"] == b["id"] and store.get(a["id"])["slot"] == ""
    assert store.weigh(a["id"], 640)["remaining"] == 450
    assert store.consume("u1", "0", 123.4)["remaining"] == 276.6
    assert store.consume("u1", "9", 50) is None          # no spool there
    store.archive(b["id"])
    assert store.in_slot("u1", "0") is None and [s["name"] for s in store.list()] == ["A"]


def tool_changer(hub: Hub) -> FakeDriver:
    driver = FakeDriver({"id": "u1", "name": "U1"}, hub._on_state)
    state = PrinterState(id="u1", name="U1", kind="moonraker", online=True, status="printing",
                         filename="part.gcode", progress=1.0)
    state.heaters = [Heater(f"extruder{i or ''}", f"Head {i + 1}", "nozzle", 200.0, 200.0) for i in range(2)]
    state.filaments = [Filament("0", "Head 1", "PLA", present=True), Filament("1", "Head 2", "PETG", present=True)]
    driver.state = state
    hub.drivers["u1"], hub.states["u1"] = driver, state
    return driver


def test_finished_print_takes_its_filament_off_the_spools(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        tool_changer(hub)
        hub.spools.create({"name": "PLA schwarz", "net_weight": 1000, "printer_id": "u1", "slot": "0"})
        hub.spools.create({"name": "PETG blau", "net_weight": 1000, "remaining": 300, "printer_id": "u1", "slot": "1"})

        async def analyze_file(printer_id, filename):
            return {"tools": [{"index": 0, "used_g": 120.0}, {"index": 1, "used_g": 30.5}]}
        hub.analyze_printer_file = analyze_file
        state = hub.states["u1"]
        hub._on_state(state)
        assert state.filaments[0].spool["remaining"] == 1000
        await hub.handle_event(Event("u1", "U1", "print_finished", "info", "fertig"), state)
        await asyncio.sleep(0.05)
        assert [round(s["remaining"], 1) for s in hub.spools.list()] == [880.0, 269.5]
        assert state.filaments[1].spool["remaining"] == 270 and hub.events[-1]["kind"] == "spool_used"

        state.progress = 0.5                              # a cancelled print used about half
        await hub.handle_event(Event("u1", "U1", "print_cancelled", "info", "abgebrochen"), state)
        await asyncio.sleep(0.05)
        assert round(hub.spools.in_slot("u1", "0")["remaining"]) == 820
    asyncio.run(scenario())


def test_gcode_check_warns_when_the_spool_is_too_short():
    from tests.test_gcode import GOOD_BODY, U1, orca_file
    data = orca_file(GOOD_BODY.replace("E2.5", "E2500"))          # 5 m of PLA on head 1, about 15 g

    def check(remaining):
        target = {**U1, "filaments": [{"slot": "0", "label": "Head 1", "material": "PLA", "present": True,
                                       "spool": {"remaining": remaining}}]}
        report = analyze(data, "part.gcode", target)
        assert report["tools"][0]["used_g"] > 10
        return {f["code"] for f in report["findings"]}
    assert "spool_short" in check(5) and "spool_left" not in check(5)
    assert "spool_left" in check(500) and "spool_short" not in check(500)


def test_on_a_bambu_the_spool_hint_follows_the_proposed_tray():
    """The start chooses the tray, so the hint is about the tray the send card proposes, not about whichever tray
    happens to hold the only library spool."""
    from tests.test_gcode import GOOD_BODY, orca_file
    data = orca_file(GOOD_BODY.replace("E2.5", "E2500"), model="Bambu Lab A1 mini", types="PLA")

    def check(spool_at):
        trays = [{"slot": "1-1", "label": "AMS 1 · 1", "material": "PLA", "color": "#00AE42", "present": True},
                 {"slot": "1-2", "label": "AMS 1 · 2", "material": "PLA", "color": "#AF7933", "present": True}]
        for tray in trays:
            if tray["slot"] == spool_at:
                tray["spool"] = {"remaining": 500}
        target = {"name": "A1 mini", "kind": "bambu", "model": "a1mini", "nozzles": 1, "slots": 2, "filaments": trays}
        report = analyze(data, "part.gcode", target)
        assert propose_slots(trays, report["tools"]) == {"0": "1-1"}
        return [f["text"] for f in report["findings"] if f["code"] in ("spool_left", "spool_short")]
    assert check("1-2") == []                            # the spool is in a tray this print does not use
    assert len(check("1-1")) == 1 and "AMS 1 · 1" in check("1-1")[0]


def test_spool_api(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/spools", json={"vendor": "Sunlu", "material": "PETG", "net_weight": 1000,
                                                          "spool_weight": 189})
            spool = await resp.json()
            assert resp.status == 200 and spool["remaining"] == 1000
            resp = await client.post(f"/api/spools/{spool['id']}/weigh", json={"gross": 689})
            assert (await resp.json())["remaining"] == 500
            data = await (await client.get("/api/spools")).json()
            assert data["sizes"][0] == 250 and 8000 in data["sizes"] and data["typical_tare"]["1000"] == [155, 190]
            catalog = await (await client.get("/api/catalog?q=pla")).json()
            assert catalog["loaded"] is False and catalog["results"] == []      # nothing downloaded yet
            assert (await client.delete(f"/api/spools/{spool['id']}")).status == 200
            assert (await (await client.get("/api/spools")).json())["spools"] == []
    asyncio.run(scenario())


def test_a_silk_pla_is_named_so_for_the_printer():
    # Labels print Silk as the product line: it lands in the name or colour name, the material stays PLA
    assert spool_material({"material": "PLA", "name": "X PLA Silk Rainbow"}) == "PLA Silk"
    assert spool_material({"material": "pla", "name": "Gold", "color_name": "silk gold"}) == "PLA Silk"
    assert spool_material({"material": "PLA", "name": "Silky Matte"}) == "PLA"         # a word of its own only
    assert spool_material({"material": "PETG", "name": "PETG Silk"}) == "PETG"         # only PLA has a silk profile
    assert spool_material({"material": "PLA Matte", "name": "Silk"}) == "PLA Matte"
    assert spool_material({}) == ""


def test_a_spool_keeps_what_it_cost(tmp_path):
    store = SpoolStore(Database(tmp_path / "ampi.db"))
    spool = store.create({"name": "A", "price": "19,99"})          # a comma as the decimal sign
    assert spool["price"] == 19.99
    assert store.update(spool["id"], {"name": "B"})["price"] == 19.99   # other changes keep it
    assert store.update(spool["id"], {"price": ""})["price"] is None    # emptied: unknown again
    assert store.create({"name": "C"})["price"] is None
    with pytest.raises(SpoolError):
        normalize({"price": "a lot"})
