"""The rule book of policy.py: heating, moving and starting need a reachable printer with fresh data that nobody has
locked; pause, cancel, heaters off and the emergency stop are never held back. The same for every way in – a button,
the AI, an MCP client, a confirmed proposal, the print queue and the automatic reactions."""

import asyncio
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import mcp, policy
from ampi.assistant import summarize_state
from ampi.hub import Hub, with_reaction
from ampi.monitor import Event
from ampi.printers import PrinterError, create_driver
from ampi.web import create_app
from tests.test_queue import GCODE, settle
from tests.test_queue import TestPrinter as QueuePrinter
from tests.test_server import add_fake_printer


def configure(hub: Hub, *printers: tuple[str, str]) -> None:
    """Puts the test printers into the settings, as a real setup has them (a lock is kept only for those)."""
    hub.config.update({"printers": [{"id": pid, "name": name, "type": "demo"} for pid, name in printers]})


def demo_hub(tmp_path, scenario="idle", model="a1mini"):
    hub = Hub(tmp_path)
    driver = create_driver({"id": "d", "name": "Demo", "type": "demo", "model": model, "scenario": scenario},
                           hub._on_state)
    driver.refresh()
    hub.drivers["d"], hub.states["d"] = driver, driver.state
    configure(hub, ("d", "Demo"))
    return hub, driver


# --- The rules themselves -------------------------------------------------------------
def test_what_each_command_does_to_the_risk():
    for action in ("pause", "cancel", "heaters_off", "emergency_stop"):
        assert policy.risk(action) == policy.SAFE
    assert policy.risk("set_temperature", {"target": 0}) == policy.SAFE        # switching one heater off
    assert policy.risk("set_temperature", {"target": "0"}) == policy.SAFE
    assert policy.risk("set_temperature", {"target": 210}) == policy.HEAT
    assert policy.risk("preheat", {"material": "PLA"}) == policy.HEAT
    for action in ("jog", "home", "extrude", "set_z_offset"):
        assert policy.risk(action) == policy.MOVE
    for action in ("start_print", "resume", "plate_clear"):
        assert policy.risk(action) == policy.START
    for action in ("set_light", "set_fan", "set_speed", "set_slot", "set_auto_off", "skip_objects", "queue_file"):
        assert policy.risk(action) == ""                       # neither: the user's lock leaves them alone


def test_safe_commands_pass_whatever_the_state():
    from ampi.model import PrinterState
    now = time.time()
    gone = PrinterState("p", "P", "demo")                      # offline, never reported
    old = PrinterState("o", "O", "demo", online=True, status="printing", updated=now - 3600)
    for state in (gone, old):
        for action, params in (("pause", {}), ("cancel", {}), ("heaters_off", {}), ("set_temperature", {"target": 0})):
            assert policy.refusal(state, action, params, lock={"reason": "x", "since": now}, now=now) == ""
    assert "nicht erreichbar" in policy.refusal(gone, "set_temperature", {"target": 200}, lock=None, now=now)
    assert "60 min" in policy.refusal(old, "jog", {}, lock=None, now=now)
    assert policy.stale(old, now) and not policy.stale(gone, now)


# --- The lock -----------------------------------------------------------------------------
def test_a_locked_printer_is_not_heated_moved_or_started_but_stays_safe(tmp_path):
    async def scenario():
        hub, driver = demo_hub(tmp_path)
        lock = await hub.set_lock("d", True, "  changing   the nozzle ")
        assert lock["reason"] == "changing the nozzle" and driver.state.locked == lock
        for action, params in (("set_temperature", {"heater": "nozzle", "target": 200}),
                               ("preheat", {"material": "PLA"}), ("jog", {"axis": "x", "distance": 10}),
                               ("home", {}), ("extrude", {"length": 5})):
            with pytest.raises(PrinterError, match="gesperrt.*changing the nozzle"):
                await hub.perform("d", action, params)
        # Only heating, moving and starting: light, fans, speed and the safe commands keep working
        await hub.perform("d", "set_light", {"on": True})
        await hub.perform("d", "set_speed", {"level": 3})
        await hub.perform("d", "set_temperature", {"heater": "nozzle", "target": 0})
        await hub.perform("d", "heaters_off", {})
        assert any("gesperrt" in e["text"] for e in hub.events)      # locking is logged
        assert await hub.set_lock("d", False) is None
        assert driver.state.locked is None
        await hub.perform("d", "set_temperature", {"heater": "nozzle", "target": 200})
        assert any("Sperre aufgehoben" in e["text"] for e in hub.events)

    asyncio.run(scenario())


def test_the_lock_survives_a_restart_and_a_saved_settings_page(tmp_path):
    async def scenario():
        hub, _driver = demo_hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/printers/d/lock", json={"locked": True, "reason": "maintenance"})
            assert resp.status == 200 and (await resp.json())["locked"]["reason"] == "maintenance"
            # A settings page loaded before (or after) the lock saves its copy: the lock is not part of it
            page = await (await client.get("/api/config")).json()
            page.pop("locks", None)
            assert (await client.put("/api/config", json=page)).status == 200
            assert hub.lock_of("d")["reason"] == "maintenance"
            stale = {**page, "locks": {}}                             # a page that sends an empty section
            assert (await client.put("/api/config", json=stale)).status == 200
            assert hub.lock_of("d") is not None
            assert (await client.post("/api/printers/d/lock", json={"locked": "yes"})).status == 400
        await hub.stop()
        assert Hub(tmp_path).lock_of("d")["reason"] == "maintenance"       # after a restart

    asyncio.run(scenario())


def test_the_monitoring_token_cannot_lock_or_unlock(tmp_path):
    async def scenario():
        hub, _driver = demo_hub(tmp_path)
        hub.config.data["server"].update(access_token="full", read_token="read")
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/printers/d/lock", json={"locked": True},
                                     headers={"Authorization": "Bearer read"})
            assert resp.status == 403 and hub.lock_of("d") is None

    asyncio.run(scenario())


def test_locking_takes_back_the_clear_plate_and_holds_the_queue(tmp_path):
    async def scenario(hub, printer):
        configure(hub, ("p1", "P1"))
        await hub.enqueue("p1", "part.gcode", GCODE, copies=2)
        hub.plates["p1"] = True                             # confirmed clear before somebody started working on it
        await hub.set_lock("p1", True, "")
        assert hub.plates["p1"] is False
        with pytest.raises(PrinterError, match="gesperrt"):
            await hub.confirm_plate_clear("p1")             # it would start the next copy
        hub.plates["p1"] = True                             # even a plate marked clear starts nothing while locked
        await hub._dispatch("p1")
        await settle()
        assert printer.sent == [] and hub.queue.head("p1")["status"] == "waiting"   # waits, does not fail
        hub.plates["p1"] = False
        await hub.set_lock("p1", False)
        await hub._dispatch("p1")
        assert printer.sent == []                           # unlocking alone starts nothing: confirm the plate
        await hub.confirm_plate_clear("p1")
        await settle()
        assert [s[0] for s in printer.sent] == ["upload", "start"]

    with_hub(tmp_path, scenario)


def with_hub(tmp_path, scenario):
    async def main():
        hub = Hub(tmp_path)
        printer = QueuePrinter({"id": "p1", "name": "P1"}, hub._on_state)
        printer.publish()
        hub.drivers["p1"], hub.states["p1"] = printer, printer.state
        return await scenario(hub, printer)
    return asyncio.run(main())


def test_ai_and_mcp_see_the_lock_and_their_proposals_are_refused(tmp_path):
    async def scenario():
        hub, driver = demo_hub(tmp_path)
        await hub.set_lock("d", True, "cleaning")
        assert "gesperrt" in summarize_state(driver.state)["control"]
        with pytest.raises(PrinterError, match="gesperrt"):
            await hub.propose("d", "set_temperature", {"heater": "nozzle", "target": 200})
        with pytest.raises(PrinterError, match="gesperrt"):      # the /mcp endpoint hands the text to the model
            await mcp.call_tool(hub, "set_temperature", {"printer": "Demo", "heater": "nozzle", "target": 200}, "full")
        assert not hub.pending
        pending = await hub.propose("d", "heaters_off", {})          # the safe ones are still proposed
        assert pending.action == "heaters_off"

    asyncio.run(scenario())


def test_a_lock_set_after_a_proposal_holds_at_the_confirmation(tmp_path):
    async def scenario():
        hub, driver = demo_hub(tmp_path)
        pending = await hub.propose("d", "set_temperature", {"heater": "nozzle", "target": 200}, source="ai")
        await hub.set_lock("d", True, "")
        assert "gesperrt" in await hub.confirm(pending.id)
        assert all(not h.target for h in driver.state.heaters)

    asyncio.run(scenario())


# --- Unreachable printers and old data ------------------------------------------------------
def test_an_unreachable_printer_still_gets_the_safe_commands(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_fake_printer(hub)
        driver.state.online, driver.state.status = False, "offline"
        with pytest.raises(PrinterError, match="nicht erreichbar"):
            await hub.perform("u1", "set_temperature", {"heater": "extruder", "target": 200})
        await hub.perform("u1", "heaters_off", {})       # it may still arrive: AMPI never holds it back
        await hub.perform("u1", "cancel", {})
        assert driver.calls == ["heaters_off", "cancel"]

    asyncio.run(scenario())


def test_old_data_does_not_clear_a_printer_for_heating_or_starting(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_fake_printer(hub)
        driver.state.updated = time.time() - policy.STALE_S - 60        # the last report is six minutes old
        with pytest.raises(PrinterError, match="keine Daten"):
            await hub.perform("u1", "set_temperature", {"heater": "extruder", "target": 215})
        await hub.perform("u1", "pause", {})
        await hub.perform("u1", "set_temperature", {"heater": "extruder", "target": 0})
        assert driver.calls == ["pause", ("temp", "extruder", 0.0)]
        driver.state.updated = time.time()                                # fresh data again
        await hub.perform("u1", "set_temperature", {"heater": "extruder", "target": 215})
        assert driver.calls[-1] == ("temp", "extruder", 215.0)

    asyncio.run(scenario())


def test_no_start_while_printing_and_no_resume_without_a_paused_print(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_fake_printer(hub)                   # printing
        with pytest.raises(PrinterError, match="läuft ein Druck"):
            await hub.perform("u1", "start_print", {"file": "other.gcode", "force": True})
        with pytest.raises(PrinterError, match="keinen pausierten Druck"):
            await hub.perform("u1", "resume", {})
        driver.state.status = "paused"
        await hub.perform("u1", "resume", {})
        assert driver.calls == ["resume"]

    asyncio.run(scenario())


# --- Confirmations hold for their print only ------------------------------------------------
def test_a_proposal_is_confirmed_only_for_the_print_it_was_made_for(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_fake_printer(hub)
        state = driver.state
        hub.jobs.on_event(Event("u1", "U1", "print_started", "info", "started"), state)
        cancel = await hub.propose("u1", "cancel", {}, source="ai")
        off = await hub.propose("u1", "heaters_off", {}, source="ai")
        hub.jobs.on_event(Event("u1", "U1", "print_finished", "info", "done"), state)
        hub.jobs.on_event(Event("u1", "U1", "print_started", "info", "the next one"), state)
        assert "anderer Druck" in await hub.confirm(cancel.id)
        assert "cancel" not in driver.calls                      # the next print goes on
        await hub.confirm(off.id)                                 # heaters off is right whatever runs
        assert driver.calls == ["heaters_off"]

    asyncio.run(scenario())


# --- Automatic reactions and the emergency stop -------------------------------------------
def test_automatic_pause_and_the_emergency_stop_work_on_a_locked_printer_with_old_data(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        configure(hub, ("u1", "U1"))
        driver = add_fake_printer(hub)
        await hub.set_lock("u1", True, "")
        driver.state.updated = time.time() - 3600
        text = await hub._auto_action(Event("u1", "U1", "vision_alert", "critical", "spaghetti",
                                            action="pause_heaters_off"))
        assert driver.calls == ["pause", "heaters_off"] and "pausiert" in text
        result = await hub.emergency_stop()
        assert driver.calls[-2:] == ["cancel", "heaters_off"] and result["printers"][0]["ok"] is True

    asyncio.run(scenario())


def test_the_reaction_follows_an_alarm_as_a_sentence_of_its_own(tmp_path):
    """The image check's reason ends without a full stop; the pause must not run into it ("…daneben Ich habe…"), and
    an alarm without a reaction keeps its text as it was (no trailing blank)."""
    async def scenario():
        hub = Hub(tmp_path)
        configure(hub, ("u1", "U1"))
        driver = add_fake_printer(hub)
        text = "U1: possible failure – loose filament next to the part"
        await hub.handle_event(Event("u1", "U1", "vision_alert", "critical", text, action="pause"))
        driver.state.status = "paused"                  # already paused: nothing left to do
        await hub.handle_event(Event("u1", "U1", "vision_alert", "critical", text, action="pause"))
        return driver.calls, [e["text"] for e in hub.events]

    calls, texts = asyncio.run(scenario())
    assert calls == ["pause"]
    assert texts == ["U1: possible failure – loose filament next to the part. Ich habe den Druck pausiert.",
                     "U1: possible failure – loose filament next to the part"]


@pytest.mark.parametrize("text, reaction, expected", [
    ("U1: too hot.", "Heizungen aus.", "U1: too hot. Heizungen aus."),
    ("U1: too hot!  ", "Heizungen aus.", "U1: too hot! Heizungen aus."),
    ("U1: too hot", "", "U1: too hot"),
])
def test_with_reaction_adds_a_full_stop_only_where_one_is_missing(text, reaction, expected):
    assert with_reaction(text, reaction) == expected
