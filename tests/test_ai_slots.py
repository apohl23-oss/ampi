"""The AI assistant and MCP clients enter the filament of a slot or place a library spool in it (see SPEC.md).

The real write to a Bambu AMS tray or a FlashForge head is covered by test_bambu_slots.py and test_flashforge.py: here
the driver's set_slot is replaced by a recorder, so the tests look at what the hub decides and hands over.
"""

import asyncio
import copy

import pytest

from ampi import mcp
from ampi.assistant import summarize_state
from ampi.hub import Hub
from ampi.printers import PrinterError
from ampi.printers.base import NotSupported
from ampi.printers.bambu import BambuPrinter
from tests.test_flashforge import FakeCreator5, with_hub
from tests.test_u1_send import u1

IDLE = {"gcode_state": "IDLE", "nozzle_temper": 25, "bed_temper": 24, "nozzle_diameter": "0.4",
        "ams": {"tray_now": "255", "ams": [{"id": "0", "tray": [
            {"id": "0", "tray_type": "PLA", "tray_color": "00AE42FF"},
            {"id": "1", "tray_type": "", "tray_color": "00000000"},          # a tray without RFID, never entered
        ]}]},
        "vt_tray": {"id": "254", "tray_type": "TPU", "tray_color": "FF6910FF"}}

LABELS = "AMS 1 · 1, AMS 1 · 2, Externe Spule"
NO_PLACE = "A1 mini hat keinen Platz „{slot}“. Möglich sind: " + LABELS
IDLE_ONLY = "A1 mini: Das Filament eines Platzes lässt sich nur eintragen, solange der Drucker nichts tut."
SPOOL_NUMBER = "Nenne die Spule mit ihrer Nummer aus der Filamentbibliothek."
NOT_WRITABLE = "AMPI kann bei diesem Drucker kein Filament für einen Platz eintragen."


def printer(report=IDLE, control=True) -> BambuPrinter:
    p = BambuPrinter({"id": "a1", "name": "A1 mini", "serial": "S", "model": "a1mini", "control": control,
                      "host": "192.168.1.50", "access_code": "12345678"}, lambda s: None)
    p._connected = True
    p._apply({"print": copy.deepcopy(report)})          # the store keeps parts of a report
    return p


def hub_with_a1(tmp_path, monkeypatch, report=IDLE, control=True):
    """A hub with a Bambu A1 mini; its set_slot only records (slot, material, colour)."""
    p = printer(report, control)
    written: list[tuple[str, str, str]] = []

    async def record(slot, material, color):
        written.append((slot, material, color))
    monkeypatch.setattr(p, "set_slot", record)
    hub = Hub(tmp_path)
    hub.drivers["a1"], hub.states["a1"] = p, p.state
    return hub, p, written


def hub_with_u1(tmp_path) -> Hub:
    """The Snapmaker U1 of tests/test_u1_send.py: four heads, it cannot store a slot's filament."""
    hub = Hub(tmp_path)
    driver = u1(lambda s: None)                       # built outside a loop: the hub takes the state once it is set
    hub.drivers["u1"], hub.states["u1"] = driver, driver.state
    return hub


def spool(hub, **data) -> dict:
    return hub.spools.create({"vendor": "X", **data})


def place(hub, args: dict) -> tuple[dict, list]:
    """run_tool("set_slot", args) as the AI would, and the pending actions it left."""
    async def scenario():
        reply = await hub.assistant.run_tool("set_slot", args)
        return reply, list(hub.pending.values())
    return asyncio.run(scenario())


# --- What the AI says ------------------------------------------------------
def test_the_ai_enters_the_filament_of_an_ams_tray_by_its_label(tmp_path, monkeypatch):
    hub, _p, written = hub_with_a1(tmp_path, monkeypatch)

    async def scenario():
        reply = await hub.assistant.run_tool("set_slot", {"printer": "A1 mini", "slot": "AMS 1 · 2",
                                                          "material": "PETG HF", "color": "#f82d29"})
        pending = list(hub.pending.values())
        before = list(written)
        message = await hub.confirm(pending[0].id)
        return reply, pending, before, message

    reply, pending, before, message = asyncio.run(scenario())
    assert reply["done"] is False and reply["action"] == "A1 mini: an AMS 1 · 2 ist PETG HF, Rot eingelegt"
    assert len(pending) == 1 and pending[0].action == "set_slot"
    assert pending[0].description == "A1 mini: an AMS 1 · 2 ist PETG HF, Rot eingelegt"
    assert before == []                                              # nothing reaches the printer before that
    assert written == [("1-2", "PETG HF", "#F82D29")]
    assert message.startswith("Erledigt:") and "AMS 1 · 2" in message


def test_a_colour_by_its_name_and_a_material_in_any_case(tmp_path, monkeypatch):
    hub, _p, _written = hub_with_a1(tmp_path, monkeypatch)

    async def scenario():
        return (await hub.slot_request("a1", "AMS 1 · 2", material="petg hf", color="rot"),
                await hub.slot_request("a1", "AMS 1 · 2", material="PLA", color=" #ffffff "),
                await hub.slot_request("a1", "AMS 1 · 2", material="PLA", color="#00ff00"))

    red, white, hex_green = asyncio.run(scenario())
    assert red == {"slot": "1-2", "material": "PETG HF", "color": "#E02020"}
    assert white == {"slot": "1-2", "material": "PLA", "color": "#FFFFFF"}
    assert hex_green == {"slot": "1-2", "material": "PLA", "color": "#00FF00"}


def test_only_the_label_names_a_slot_never_its_id(tmp_path, monkeypatch):
    hub, _p, written = hub_with_a1(tmp_path, monkeypatch)
    for slot in ("1-2", "2", 2):
        reply, pending = place(hub, {"printer": "a1", "slot": slot, "material": "PLA", "color": "#FFFFFF"})
        assert reply.get("error") == NO_PLACE.format(slot=slot), reply
        assert not pending and not written


def test_an_unknown_material_or_colour_name_is_refused(tmp_path, monkeypatch):
    hub, _p, written = hub_with_a1(tmp_path, monkeypatch)
    reply, pending = place(hub, {"printer": "a1", "slot": "AMS 1 · 2", "material": "PEEK", "color": "#FFFFFF"})
    assert reply.get("error", "").startswith("Der Drucker kennt nur diese Materialien: PLA")
    colour, colour_pending = place(hub, {"printer": "a1", "slot": "AMS 1 · 2", "material": "PLA",
                                         "color": "blurple"})
    assert colour.get("error", "").startswith("Nenne eine Farbe als #RRGGBB oder mit Namen: ")
    assert "Rot" in colour["error"]                                  # the names the printer knows are listed
    assert not pending and not colour_pending and not written


def test_a_flashforge_head_gets_the_nearest_palette_colour(tmp_path):
    from ampi.printers import flashforge

    async def scenario(hub, _printer):
        params = await hub.slot_request("c5", "Kopf 2", color="#FF0000", material="PLA")
        named = await hub.slot_request("c5", "kopf  2", material="PLA", color="Rot")
        return params, named

    red, named = with_hub(FakeCreator5(), tmp_path, scenario)
    assert red == {"slot": "1", "material": "PLA", "color": "#F82D29"}
    assert flashforge.slot_color("#FF0000") == "#F82D29"
    assert named == {"slot": "1", "material": "PLA", "color": "#F82D29"}     # "Rot" is #F82D29 in its palette


# --- Library spools -------------------------------------------------------
def test_a_library_spool_brings_material_and_colour_and_is_assigned(tmp_path, monkeypatch):
    hub, _p, written = hub_with_a1(tmp_path, monkeypatch)
    spool_7 = spool(hub, name="Rolle 7", material="PLA", color="#AF7933")

    async def scenario():
        reply = await hub.assistant.run_tool("set_slot", {"printer": "a1", "slot": "AMS 1 · 2",
                                                          "spool": spool_7["id"]})
        pending = list(hub.pending.values())
        message = await hub.confirm(pending[0].id)
        return reply, pending, message

    reply, pending, message = asyncio.run(scenario())
    assert reply["done"] is False and len(pending) == 1
    assert pending[0].params == {"slot": "1-2", "material": "PLA", "color": "#AF7933", "spool_id": spool_7["id"]}
    assert pending[0].description == "A1 mini: an AMS 1 · 2 ist PLA, Orange eingelegt – Spule „Rolle 7“"
    assert written == [("1-2", "PLA", "#AF7933")]
    assert hub.spools.in_slot("a1", "1-2")["id"] == spool_7["id"]
    assert message.startswith("Erledigt:")


def test_a_silk_spool_gets_the_silk_material(tmp_path, monkeypatch):
    hub, _p, written = hub_with_a1(tmp_path, monkeypatch)
    silk = spool(hub, name="X Silk Rainbow", material="PLA", color="#E53935")

    async def scenario():
        await hub.assistant.run_tool("set_slot", {"printer": "a1", "slot": "AMS 1 · 2", "spool": silk["id"]})
        pending = list(hub.pending.values())
        await hub.confirm(pending[0].id)
        return pending

    pending = asyncio.run(scenario())
    assert (pending[0].params["material"], pending[0].params["color"]) == ("PLA Silk", "#E53935")
    assert written == [("1-2", "PLA Silk", "#E53935")]


def test_a_spool_goes_into_a_u1_head_in_the_library_only(tmp_path):
    hub = hub_with_u1(tmp_path)
    calls = []
    hub.drivers["u1"].set_slot = lambda *args: calls.append(args)     # the U1 cannot write a slot
    spool_7 = spool(hub, name="Rolle 7", material="PETG", color="#000000")

    async def scenario():
        reply = await hub.assistant.run_tool("set_slot", {"printer": "u1", "slot": "Kopf 2",
                                                          "spool": spool_7["id"]})
        pending = list(hub.pending.values())
        message = await hub.confirm(pending[0].id)
        return reply, pending, message

    reply, pending, message = asyncio.run(scenario())
    assert reply["done"] is False and len(pending) == 1
    assert pending[0].description == ("U1: Spule „Rolle 7“ an Kopf 2 zuordnen (nur in der Filamentbibliothek; der "
                                      "Drucker behält seine Einstellung)")
    assert pending[0].params == {"slot": "1", "spool_id": spool_7["id"]}
    assert calls == []                                                # the printer keeps its own filament table
    assert hub.spools.in_slot("u1", "1")["id"] == spool_7["id"]
    assert message.startswith("Erledigt:")


def test_a_u1_cannot_take_a_slot_filament_without_a_spool(tmp_path):
    hub = hub_with_u1(tmp_path)
    reply, pending = place(hub, {"printer": "u1", "slot": "Kopf 2", "material": "PETG", "color": "#000000"})
    assert reply.get("error") == NOT_WRITABLE
    assert not pending
    with pytest.raises(NotSupported, match="kein Filament für einen Platz eintragen"):
        asyncio.run(hub.slot_request("u1", "Kopf 2", "PETG", "#000000"))


def test_a_spool_is_named_by_its_number(tmp_path, monkeypatch):
    hub, _p, written = hub_with_a1(tmp_path, monkeypatch)
    archived = spool(hub, name="Alt", material="PLA", color="#FFFFFF", archived=True)
    args = {"printer": "a1", "slot": "AMS 1 · 2", "material": "PLA", "color": "#FFFFFF"}
    for bad in (True, 1.5, "abc", 0, "²", -3):
        reply, pending = place(hub, {**args, "spool": bad})
        assert reply.get("error") == SPOOL_NUMBER, (bad, reply)
        assert not pending
    missing, _ = place(hub, {**args, "spool": 999})
    assert missing.get("error") == "Spule nicht gefunden."
    old, _ = place(hub, {**args, "spool": archived["id"]})
    assert old.get("error") == "Die Spule „Alt“ ist archiviert."
    assert not hub.pending and not written and hub.spools.assigned("a1") == {}


def test_a_tray_with_an_rfid_tag_is_left_to_ampi(tmp_path, monkeypatch):
    hub, p, written = hub_with_a1(tmp_path, monkeypatch)
    spool_7 = spool(hub, name="Rolle 7", material="PLA", color="#AF7933")
    next(f for f in p.state.filaments if f.slot == "1-2").rfid = {"tag": "ABC"}
    reply, pending = place(hub, {"printer": "a1", "slot": "AMS 1 · 2", "spool": spool_7["id"]})
    assert reply.get("error") == "In AMS 1 · 2 steckt eine Spule mit RFID-Etikett; AMPI erkennt sie selbst."
    assert not pending and not written and hub.spools.assigned("a1") == {}


def test_a_failed_write_leaves_the_spool_in_the_library(tmp_path, monkeypatch):
    hub, p, _written = hub_with_a1(tmp_path, monkeypatch)
    spool_7 = spool(hub, name="Rolle 7", material="PLA", color="#AF7933")

    async def refuse(slot, material, color):
        raise PrinterError("Der Drucker hat den Befehl abgelehnt.")
    monkeypatch.setattr(p, "set_slot", refuse)

    async def scenario():
        await hub.assistant.run_tool("set_slot", {"printer": "a1", "slot": "AMS 1 · 2", "spool": spool_7["id"]})
        pending = list(hub.pending.values())
        return await hub.confirm(pending[0].id)

    message = asyncio.run(scenario())
    assert message.startswith("Fehlgeschlagen:") and "abgelehnt" in message
    assert hub.spools.in_slot("a1", "1-2") is None and hub.spools.assigned("a1") == {}
    assert hub.spools.get(spool_7["id"])["printer_id"] == ""


def test_moving_a_spool_names_where_it_comes_from_and_what_comes_out(tmp_path, monkeypatch):
    hub, _p, written = hub_with_a1(tmp_path, monkeypatch)
    a = spool(hub, name="A", material="PLA", color="#D81B60")
    b = spool(hub, name="B", material="PLA", color="#000000")
    hub.spools.assign(a["id"], "a1", "1-1")
    hub.spools.assign(b["id"], "a1", "1-2")

    async def scenario():
        await hub.assistant.run_tool("set_slot", {"printer": "a1", "slot": "AMS 1 · 2", "spool": a["id"]})
        pending = list(hub.pending.values())
        await hub.confirm(pending[0].id)
        return pending

    pending = asyncio.run(scenario())
    text = pending[0].description
    assert text.startswith("A1 mini: an AMS 1 · 2 ist PLA, ") and text.endswith(
        "– Spule „A“ (bisher A1 mini AMS 1 · 1) („B“ kommt heraus)")
    assert written == [("1-2", "PLA", "#D81B60")]
    assert hub.spools.in_slot("a1", "1-2")["id"] == a["id"] and hub.spools.in_slot("a1", "1-1") is None
    assert hub.spools.get(b["id"])["slot"] == ""


# --- Only while idle ------------------------------------------------------
def test_a_printing_bambu_refuses_a_slot_filament_and_a_spool_too(tmp_path, monkeypatch):
    hub, _p, written = hub_with_a1(tmp_path, monkeypatch, report={**IDLE, "gcode_state": "RUNNING"})
    spool_7 = spool(hub, name="Rolle 7", material="PLA", color="#AF7933")
    plain, plain_pending = place(hub, {"printer": "a1", "slot": "AMS 1 · 2", "material": "PLA",
                                       "color": "#FFFFFF"})
    with_spool, spool_pending = place(hub, {"printer": "a1", "slot": "AMS 1 · 2", "spool": spool_7["id"]})
    assert plain.get("error") == IDLE_ONLY and with_spool.get("error") == IDLE_ONLY
    assert not plain_pending and not spool_pending and not written


def test_a_printing_u1_takes_a_spool_into_the_library(tmp_path):
    hub = hub_with_u1(tmp_path)
    hub.states["u1"].status = "printing"                 # no idle check for a library-only placement
    spool_7 = spool(hub, name="Rolle 7", material="PLA", color="#AF7933")

    async def scenario():
        reply = await hub.assistant.run_tool("set_slot", {"printer": "u1", "slot": "Kopf 2", "spool": spool_7["id"]})
        pending = list(hub.pending.values())
        await hub.confirm(pending[0].id)
        return reply, pending

    reply, pending = asyncio.run(scenario())
    assert reply["done"] is False and len(pending) == 1
    assert pending[0].description.startswith("U1: Spule „Rolle 7“ an Kopf 2 zuordnen")
    assert "nur in der Filamentbibliothek" in pending[0].description
    assert hub.spools.in_slot("u1", "1")["id"] == spool_7["id"]


# --- Listing spools and the state -----------------------------------------
def test_list_spools_filters_and_names_the_place(tmp_path, monkeypatch):
    hub, _p, _written = hub_with_a1(tmp_path, monkeypatch)
    spool_7 = spool(hub, name="Rolle 7", material="PLA", color="#AF7933")
    spool(hub, name="Rolle 8", vendor="Prusament", material="PLA", color="#FFFFFF")
    spool(hub, name="Rolle alt", material="PLA", color="#000000", archived=True)
    spool(hub, name="Rolle 9", material="PETG", color="#000000")
    hub.spools.assign(spool_7["id"], "a1", "1-2")

    async def scenario():
        return (await hub.assistant.run_tool("list_spools", {"query": "pla rolle"}),
                await hub.assistant.run_tool("list_spools", {}))

    filtered, everything = asyncio.run(scenario())
    assert [s["name"] for s in filtered["spools"]] == ["Rolle 7", "Rolle 8"]     # every word must match
    assert {s["name"]: s["place"] for s in filtered["spools"]} == {
        "Rolle 7": "A1 mini AMS 1 · 2", "Rolle 8": "in keinem Drucker"}
    assert filtered["spools"][0] == {"number": spool_7["id"], "name": "Rolle 7", "material": "PLA",
                                     "colour": "Orange", "left": "1000 g", "place": "A1 mini AMS 1 · 2"}
    assert "Rolle alt" not in [s["name"] for s in everything["spools"]]
    assert len(everything["spools"]) == 3


def test_the_state_says_when_a_slot_can_be_entered(tmp_path, monkeypatch):
    hub, _p, _written = hub_with_a1(tmp_path, monkeypatch)
    assert summarize_state(hub.states["a1"])["slots_settable"] == \
        "Material und Farbe lassen sich eintragen, solange der Drucker nichts tut"
    u1_hub = hub_with_u1(tmp_path / "u1")
    assert "slots_settable" not in summarize_state(u1_hub.states["u1"])
    no_lan = hub_with_a1(tmp_path / "off", monkeypatch, control=False)[0]
    assert "slots_settable" not in summarize_state(no_lan.states["a1"])


# --- MCP ------------------------------------------------------------------
def test_mcp_lists_spools_for_everyone_and_enters_a_slot_after_confirmation(tmp_path, monkeypatch):
    hub, _p, written = hub_with_a1(tmp_path, monkeypatch)
    spool_7 = spool(hub, name="Rolle 7", material="PLA", color="#AF7933")
    hub.spools.assign(spool_7["id"], "a1", "1-2")

    async def list_tools(level):
        _, answer = await mcp.handle(hub, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, level)
        return {t["name"]: t for t in answer["result"]["tools"]}

    full = asyncio.run(list_tools("full"))
    reading = asyncio.run(list_tools("read"))
    assert {"set_slot", "list_spools"} <= set(full)
    assert full["list_spools"]["annotations"]["readOnlyHint"] is True
    assert full["set_slot"]["inputSchema"]["required"] == ["slot"]

    async def scenario():
        refused = await mcp.call_tool(hub, "set_slot", {"printer": "a1", "slot": "AMS 1 · 2", "material": "PLA",
                                                        "color": "#FFFFFF"}, "read")
        left_open = len(hub.pending)                   # right after the refusal, before the next proposal
        spools = await mcp.call_tool(hub, "list_spools", {"query": "rolle"}, "read")
        proposed = await mcp.call_tool(hub, "set_slot", {"printer": "a1", "slot": "AMS 1 · 2",
                                                         "material": "PETG HF", "color": "#f82d29"}, "full")
        by_ai = await hub.assistant.run_tool("set_slot", {"printer": "a1", "slot": "AMS 1 · 3",
                                                          "material": "PETG HF", "color": "#f82d29"})
        return refused, left_open, spools, proposed, by_ai

    refused, left_open, spools, proposed, _by_ai = asyncio.run(scenario())
    assert "list_spools" in reading and "set_slot" not in reading     # a monitoring token sees reading tools only
    assert refused["isError"] and left_open == 0
    assert spools["structuredContent"]["spools"][0]["place"] == "A1 mini AMS 1 · 2"
    ours = [p for p in hub.pending.values() if p.source == "mcp"]
    assert len(ours) == 1 and not written
    assert ours[0].description == "A1 mini: an AMS 1 · 2 ist PETG HF, Rot eingelegt"
    assert proposed["structuredContent"]["action"] == ours[0].description

    async def same_as_the_assistant():
        await mcp.call_tool(hub, "set_slot", {"printer": "a1", "slot": "AMS 1 · 1", "material": "PLA",
                                              "color": "#FFFFFF"}, "full")
        mcp_pending = [p for p in hub.pending.values() if p.source == "mcp"][-1]
        ai = await hub.assistant.run_tool("set_slot", {"printer": "a1", "slot": "AMS 1 · 1", "material": "PLA",
                                                       "color": "#FFFFFF"})
        return mcp_pending.description, ai["action"]

    mcp_text, ai_text = asyncio.run(same_as_the_assistant())
    assert mcp_text == ai_text == "A1 mini: an AMS 1 · 1 ist PLA, Weiß eingelegt"
