"""Spool detection: Bambu spools with an RFID tag go into the filament library on their own, a spool without one
makes AMPI ask which library spool it is."""

import asyncio

from aiohttp.test_utils import TestClient, TestServer

from ampi.hub import Hub
from ampi.model import Filament, PrinterState
from ampi.printers.bambu import map_report, merge_report
from ampi.spool_watch import SPOOL_GONE_S, spool_from_tag
from ampi.web import create_app
from tests.test_server import FakeDriver

UUID = "1F2E3D4C5B6A79881F2E3D4C5B6A7988"      # made up


class AmsPrinter(FakeDriver):
    kind = "bambu"
    detects_spools = True


def ams_printer(hub: Hub, pid: str = "a1", name: str = "A1 mini") -> PrinterState:
    driver = AmsPrinter({"id": pid, "name": name}, hub._on_state)
    state = PrinterState(id=pid, name=name, kind="bambu", online=True, status="standby")
    state.filaments = [empty("1-1"), empty("1-2")]
    driver.state = state
    hub.drivers[pid], hub.states[pid] = driver, state
    return state


def tagged(slot: str, tag: str = "bambu:aaaa", material: str = "PLA", color: str = "#000000",
           remaining: int | None = 97) -> Filament:
    return Filament(slot, f"AMS 1 · {slot[-1]}", material, color, present=True, remaining=remaining,
                    rfid={"tag": tag, "vendor": "Bambu Lab", "name": "PLA Matte", "product": "A01-K1",
                          "weight": 1000.0, "diameter": 1.75})


def plain(slot: str, material: str = "PLA", color: str = "#AF7933") -> Filament:
    return Filament(slot, f"AMS 1 · {slot[-1]}", material, color, present=True)


def empty(slot: str) -> Filament:
    return Filament(slot, f"AMS 1 · {slot[-1]}", present=False)


def test_the_rfid_tag_of_a_bambu_spool_is_read_and_only_kept_as_a_hash():
    store: dict = {}
    merge_report(store, {"print": {"ams": {"ams": [{"id": "0", "tray": [
        {"id": "0", "state": 11, "tray_type": "PLA", "tray_color": "000000FF", "tray_sub_brands": "PLA Matte",
         "tray_id_name": "A01-K1", "tray_info_idx": "GFA01", "tray_weight": "1000", "tray_diameter": "1.75",
         "remain": 97, "tag_uid": "0123456789ABCDEF", "tray_uuid": UUID},
        # set by hand (Generic PLA Silk): the AMS reports zeros and no product code
        {"id": "1", "state": 3, "tray_type": "PLA", "tray_color": "AF7933FF", "tray_sub_brands": "",
         "tray_id_name": "", "tray_info_idx": "GFL96", "tray_weight": "0", "tray_diameter": "0.00",
         "tag_uid": "0000000000000000", "tray_uuid": "0" * 32}]}]}}})
    state = PrinterState("a1", "A1 mini", "bambu")
    map_report(state, store, "a1mini", now=1_800_000_000)
    with_tag, without = state.filaments[:2]
    assert with_tag.rfid == {"tag": with_tag.rfid["tag"], "vendor": "Bambu Lab", "name": "PLA Matte",
                             "product": "A01-K1", "weight": 1000.0, "diameter": 1.75, "clear": False}
    assert with_tag.rfid["tag"].startswith("bambu:") and UUID not in str(state.to_dict())
    assert without.rfid is None


def test_a_spool_with_an_rfid_tag_goes_into_the_library_on_its_own(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        clock = [1_800_000_000.0]
        hub.spool_watch.clock = lambda: clock[0]
        state = ams_printer(hub)
        state.filaments[0] = tagged("1-1")
        hub._on_state(state)
        await asyncio.sleep(0.05)
        [spool] = hub.spools.list()
        assert (spool["name"], spool["vendor"], spool["material"], spool["color_name"]) == \
            ("Bambu Lab PLA Matte Schwarz", "Bambu Lab", "PLA", "Schwarz")
        assert (spool["remaining"], spool["net_weight"], spool["source"], spool["notes"]) == (970, 1000, "rfid",
                                                                                              "RFID A01-K1")
        assert (spool["printer_id"], spool["slot"]) == ("a1", "1-1") and state.filaments[0].spool["id"] == spool["id"]
        assert hub.events[-1]["kind"] == "spool_detected" and "Filamentbibliothek" in hub.events[-1]["text"]
        hub._on_state(state)                                  # the next report changes nothing
        await asyncio.sleep(0.05)
        assert len(hub.spools.list()) == 1 and len(hub.events) == 1

        # Out of the tray for good, then into another printer: the same entry, with AMPI's own rest
        state.filaments[0] = empty("1-1")
        hub._on_state(state)
        clock[0] += SPOOL_GONE_S + 1
        hub.spool_watch.tick(clock[0])
        assert hub.spools.get(spool["id"])["slot"] == ""
        other = ams_printer(hub, "x1", "X1C")
        other.filaments[1] = tagged("1-2", remaining=50)
        hub._on_state(other)
        await asyncio.sleep(0.05)
        [again] = hub.spools.list()
        assert (again["id"], again["printer_id"], again["slot"], again["remaining"]) == (spool["id"], "x1", "1-2", 970)
        assert "erkannt" in hub.events[-1]["text"] and hub.spool_watch.list() == []
    asyncio.run(scenario())


def test_two_trays_reporting_the_same_tag_do_not_pull_the_spool_back_and_forth(tmp_path):
    """Two printers reporting one spool (two demo X1C did) once moved it on every report, each move ran every
    printer's state again, and AMPI ended in a RecursionError after thousands of spool_detected events."""
    async def scenario():
        hub = Hub(tmp_path)
        first, second = ams_printer(hub, "x1", "X1C"), ams_printer(hub, "x2", "X1C 2")
        first.filaments[0], second.filaments[0] = tagged("1-1"), tagged("1-1")
        for _ in range(3):
            hub._on_state(first)
            hub._on_state(second)
        await asyncio.sleep(0.05)
        [spool] = hub.spools.list()
        assert (spool["printer_id"], spool["slot"]) == ("x1", "1-1") and second.filaments[0].spool is None
        assert [e["kind"] for e in hub.events] == ["spool_detected"]

        # Once the first tray lets it go, the second one's next report takes it
        first.filaments[0] = empty("1-1")
        hub._on_state(first)
        hub._on_state(second)
        await asyncio.sleep(0.05)
        moved = hub.spools.get(spool["id"])
        assert (moved["printer_id"], moved["slot"]) == ("x2", "1-1") and "erkannt" in hub.events[-1]["text"]
    asyncio.run(scenario())


def test_a_spool_moved_within_the_ams_follows_in_the_same_report(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        state = ams_printer(hub)
        state.filaments[1] = tagged("1-2")
        hub._on_state(state)
        state.filaments = [tagged("1-1"), empty("1-2")]       # the tray it left is checked after the one it went to
        hub._on_state(state)
        await asyncio.sleep(0.05)
        [spool] = hub.spools.list()
        assert (spool["printer_id"], spool["slot"]) == ("a1", "1-1")
    asyncio.run(scenario())


def test_a_clear_filament_is_not_taken_for_a_black_one():
    store: dict = {}
    merge_report(store, {"print": {"ams": {"ams": [{"id": "0", "tray": [
        {"id": "0", "state": 3, "tray_type": "PETG", "tray_color": "00000000", "tray_sub_brands": "PETG Translucent",
         "tray_id_name": "G01-C0", "tray_weight": "1000", "remain": 100, "tray_uuid": UUID}]}]}}})
    state = PrinterState("a1", "A1 mini", "bambu")
    map_report(state, store, "a1mini", now=1_800_000_000)
    spool = spool_from_tag(state, state.filaments[0])
    assert (spool["name"], spool["color"], spool["color_name"]) == ("Bambu Lab PETG Translucent", "", "")


def test_a_spool_entered_by_hand_gets_the_tag_instead_of_a_second_entry(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        state = ams_printer(hub)
        mine = hub.spools.create({"name": "Bambu PLA Matte schwarz", "material": "PLA", "color": "#101010",
                                  "remaining": 400, "printer_id": "a1", "slot": "1-1"})
        petg = hub.spools.create({"name": "Sunlu PETG", "material": "PETG", "printer_id": "a1", "slot": "1-2"})
        state.filaments = [tagged("1-1"), tagged("1-2", tag="bambu:bbbb", color="#FFFFFF")]
        hub._on_state(state)
        await asyncio.sleep(0.05)
        spools = {s["id"]: s for s in hub.spools.list()}
        # Same filament in the tray: the hand-made entry keeps its rest and gets the tag
        assert spools[mine["id"]]["tag"] == "bambu:aaaa" and spools[mine["id"]]["remaining"] == 400
        # Another filament (PLA where PETG was entered): a new entry takes the tray, the PETG leaves it
        new = next(s for s in spools.values() if s["id"] not in (mine["id"], petg["id"]))
        assert (new["tag"], new["slot"]) == ("bambu:bbbb", "1-2") and spools[petg["id"]]["slot"] == ""
        assert len(spools) == 3
    asyncio.run(scenario())


def take_out_and_put_in(hub: Hub, state: PrinterState, clock: list, slot: str = "1-2") -> None:
    index = int(slot[-1]) - 1
    state.filaments[index] = empty(slot)
    hub._on_state(state)
    clock[0] += SPOOL_GONE_S + 1
    hub.spool_watch.tick(clock[0])
    state.filaments[index] = plain(slot)
    hub._on_state(state)


def test_a_spool_without_a_tag_makes_ampi_ask_which_one_it_is(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        clock = [1_800_000_000.0]
        hub.spool_watch.clock = lambda: clock[0]
        state = ams_printer(hub)
        silk = hub.spools.create({"name": "ERYONE PLA Silk Rainbow", "material": "PLA", "color": "#AF7933",
                                  "printer_id": "a1", "slot": "1-2"})
        state.filaments[1] = plain("1-2")
        hub._on_state(state)                                  # first look after a start: nothing to ask
        # A few seconds empty, as while the filament of the tray is set: not a swap
        state.filaments[1] = empty("1-2")
        hub._on_state(state)
        clock[0] += 5
        hub.spool_watch.tick(clock[0])
        state.filaments[1] = plain("1-2")
        hub._on_state(state)
        assert hub.spool_watch.list() == [] and hub.spools.in_slot("a1", "1-2")["id"] == silk["id"]

        # Taken out for good: the spool leaves the tray, and the next one makes AMPI ask
        state.filaments[1] = empty("1-2")
        hub._on_state(state)
        clock[0] += SPOOL_GONE_S + 1
        hub.spool_watch.tick(clock[0])
        assert hub.spools.in_slot("a1", "1-2") is None
        state.filaments[1] = plain("1-2")
        hub._on_state(state)
        await asyncio.sleep(0.05)
        [question] = hub.spool_watch.list()
        assert (question["printer_id"], question["slot"], question["previous"], question["material"],
                question["color"]) == ("a1", "1-2", silk["id"], "PLA", "#AF7933")
        assert hub.hello()["spool_questions"] == [question] and "welche" in hub.events[-1]["text"]
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/spools/question",
                                     json={"printer_id": "a1", "slot": "1-2", "spool_id": silk["id"]})
            assert resp.status == 200
            assert hub.spools.in_slot("a1", "1-2")["id"] == silk["id"] and hub.spool_watch.list() == []
            resp = await client.post("/api/spools/question", json={"printer_id": "a1", "slot": "1-2", "spool_id": None})
            assert resp.status == 400                         # answered already
    asyncio.run(scenario())


def test_the_question_goes_when_the_library_answers_it_or_nobody_wants_one(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        clock = [1_800_000_000.0]
        hub.spool_watch.clock = lambda: clock[0]
        state = ams_printer(hub)
        petg = hub.spools.create({"name": "Sunlu PETG", "material": "PETG"})
        state.filaments[1] = plain("1-2")
        hub._on_state(state)
        take_out_and_put_in(hub, state, clock)
        assert len(hub.spool_watch.list()) == 1
        hub.spools.update(petg["id"], {"printer_id": "a1", "slot": "1-2"})      # put in from the library
        hub.spools_changed()
        assert hub.spool_watch.list() == []

        take_out_and_put_in(hub, state, clock)               # the PETG came out, another spool went in
        assert hub.spools.in_slot("a1", "1-2") is None and hub.spool_watch.list()[0]["previous"] == petg["id"]
        await hub.spool_watch.answer("a1", "1-2", None)      # "Ignore": the tray stays without a spool
        assert hub.spool_watch.list() == [] and hub.spools.in_slot("a1", "1-2") is None

        take_out_and_put_in(hub, state, clock)
        state.filaments[1] = empty("1-2")                     # taken out again before anybody answered
        hub._on_state(state)
        clock[0] += SPOOL_GONE_S + 1
        hub.spool_watch.tick(clock[0])
        assert hub.spool_watch.list() == []
        await asyncio.sleep(0.05)
    asyncio.run(scenario())


def test_printers_without_spool_detection_are_left_alone(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        state = ams_printer(hub)
        hub.drivers["a1"].detects_spools = False
        state.filaments[0] = tagged("1-1")
        hub._on_state(state)
        state.online = False
        hub.drivers["a1"].detects_spools = True
        hub._on_state(state)
        assert hub.spools.list() == [] and hub.spool_watch.slots == {}
    asyncio.run(scenario())
