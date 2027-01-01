"""Moonraker manual terminal (ADR 0010 section 3, PLAN step 8): the shared ownership
lock, window attribution, gcode_store recovery, caps, timeout quarantine, emergency
line and the gcode_macro cache -- against a fake Moonraker, no printer involved."""

import asyncio
import contextlib
import time

import pytest

from ampi.printers.base import PrinterError
from ampi.printers.moonraker import MoonrakerPrinter
from ampi.printers.moonraker_terminal import (MAX_REPLY_BYTES, MAX_REPLY_LINES, StorePosition,
                                               command_timeout, recover_store_lines)
from ampi.extensions.terminal.safety import Caps, classify_line
from tests.terminal_recorder import record


def make_driver(objects=None, commands=("M105", "G28", "M106")):
    driver = MoonrakerPrinter({"id": "k1", "name": "K1", "host": "localhost"}, lambda s: None)
    record(driver)
    driver._machine = {"commands": list(commands)}
    driver.objects = list(objects or ["print_stats", "gcode_macro MY_MACRO"])
    driver.store = []
    driver.scripts = []
    driver.starts = []
    driver.start_owner = []
    driver.behavior = None          # async fn(driver, script) run by the fake script endpoint
    driver.objects_fail = False
    driver._term.set_macros_from_objects(driver.objects)

    async def request(method, path, **kwargs):
        if path.startswith("/server/gcode_store"):
            return {"result": {"gcode_store": list(driver.store)}}
        if path == "/printer/objects/list":
            if driver.objects_fail:
                raise ConnectionError("objects gone")
            return {"result": {"objects": list(driver.objects)}}
        if method == "POST" and path == "/printer/print/start":
            driver.starts.append((kwargs.get("params") or {}).get("filename"))
            owner = driver._term._owner
            driver.start_owner.append(owner.kind if owner is not None else None)
            return {}
        if method == "POST" and path == "/printer/gcode/script":
            script = (kwargs.get("params") or {}).get("script", "")
            driver.scripts.append(script)
            if driver.behavior is not None:
                await driver.behavior(driver, script)
            return {}
        raise AssertionError(f"{method} {path}")

    driver._request = request
    return driver


def system_texts(driver):
    return [e.text for e in driver.terminal_sink.recent(500) if e.direction == "system"]


def received(driver):
    return [(e.text, e.source) for e in driver.terminal_sink.recent(5000) if e.direction == "received"]


# --- Descriptor, commands, macros -------------------------------------------------------------------


def test_descriptor_commands_and_cached_macros():
    driver = make_driver()
    info = driver.terminal_info()
    assert (info.family, info.transport, info.max_line_length, info.max_reply_lines) == \
        ("klipper", "moonraker", 512, MAX_REPLY_LINES)
    assert driver.terminal_commands() == frozenset({"M105", "G28", "M106"})

    async def scenario():
        assert await driver.terminal_macros() == frozenset({"MY_MACRO"})

    asyncio.run(scenario())
    driver._machine["commands"] = None
    assert driver.terminal_commands() is None


def test_a_macro_added_after_connect_is_visible_after_the_refresh():
    driver = make_driver()

    async def scenario():
        assert await driver.terminal_macros(max_age_s=0) == frozenset({"MY_MACRO"})
        driver.objects.append("gcode_macro NEW_ONE")
        driver._term._macros_at = time.monotonic() - 61       # older than the send-time limit
        assert await driver.terminal_macros() == frozenset({"MY_MACRO", "NEW_ONE"})
        # the refreshed set shadows a built-in command in the classifier (X34)
        driver.objects.append("gcode_macro M106")
        driver._term._macros_at = time.monotonic() - 61
        macros = await driver.terminal_macros()
        verdict = classify_line("M106 S128", "klipper", "idle", Caps(klipper_macros=macros))
        assert verdict.level == "confirm" and verdict.klass == "unknown"   # unknown is confirm while idle

    asyncio.run(scenario())


def test_a_failed_macro_refresh_keeps_the_last_list_and_logs_a_system_entry():
    driver = make_driver()

    async def scenario():
        driver.objects_fail = True
        driver._term._macros_at = time.monotonic() - 61
        assert await driver.terminal_macros(max_age_s=0) == frozenset({"MY_MACRO"})
        assert "terminal.macros_unavailable" in system_texts(driver)

    asyncio.run(scenario())


def test_the_send_timeout_table():
    assert command_timeout("M105") == 60
    assert command_timeout("G28 X") == 300
    assert command_timeout("BED_MESH_CALIBRATE") == 600
    assert command_timeout("G29") == 600
    # SCREWS_TILT_CALCULATE waits while the user turns the screws: the levelling time-out, not the default
    assert command_timeout("SCREWS_TILT_CALCULATE") == 600
    assert command_timeout("Z_TILT_ADJUST") == command_timeout("QUAD_GANTRY_LEVEL") == 600
    assert command_timeout("M109 S200") == 1200
    assert command_timeout("M190 S60") == 1200
    assert command_timeout("PID_CALIBRATE HEATER=extruder") == 1800
    assert command_timeout("G28", timeout=5) == 5


# --- Window attribution -----------------------------------------------------------------------------


def test_replies_inside_the_window_are_the_manual_commands():
    driver = make_driver()

    async def behavior(drv, script):
        drv._term.on_gcode_response(["// T0:210 B:60", "// ok-ish"])

    driver.behavior = behavior

    async def scenario():
        reply = await driver.send_terminal("M105", command_id="c1")
        assert reply.outcome == "ok" and reply.lines == ["// T0:210 B:60", "// ok-ish"]
        assert received(driver) == [("// T0:210 B:60", "manual"), ("// ok-ish", "manual")]
        sent = [e for e in driver.terminal_sink.recent(50) if e.direction == "sent"]
        assert [(e.text, e.source, e.command_id) for e in sent] == [("M105", "manual", "c1")]
        driver._term.on_gcode_response(["// somebody else"])   # no window owner any more
        assert received(driver)[-1] == ("// somebody else", "unattributed")

    asyncio.run(scenario())


def test_a_second_manual_send_is_busy_at_once():
    driver = make_driver()
    release = asyncio.Event()

    async def behavior(drv, script):
        await release.wait()

    driver.behavior = behavior

    async def scenario():
        first = asyncio.create_task(driver.send_terminal("M105", command_id="c1"))
        await asyncio.sleep(0)
        second = await asyncio.wait_for(driver.send_terminal("M105", command_id="c2"), 1)
        assert (second.outcome, second.error) == ("busy", "terminal.busy")
        release.set()
        assert (await first).outcome == "ok"

    asyncio.run(scenario())


def test_recheck_aborts_before_anything_is_written():
    driver = make_driver()

    async def scenario():
        reply = await driver.send_terminal("M105", command_id="c1", recheck=lambda: "safety.stale_state")
        assert (reply.outcome, reply.error) == ("aborted", "safety.stale_state")
        assert driver.scripts == []

    asyncio.run(scenario())


# --- The shared lock: terminal against internal callers and flow, both orders -----------------------


def test_an_internal_gcode_waits_for_a_running_terminal_command():
    driver = make_driver()
    release = asyncio.Event()

    async def behavior(drv, script):
        if script == "M105":
            drv._term.on_gcode_response(["// manual"])
            await release.wait()
        else:
            drv._term.on_gcode_response(["// fan set"])

    driver.behavior = behavior

    async def scenario():
        terminal = asyncio.create_task(driver.send_terminal("M105", command_id="c1"))
        await asyncio.sleep(0)
        internal = asyncio.create_task(driver.gcode("SET_FAN_SPEED FAN=part SPEED=0.5"))
        await asyncio.sleep(0.05)
        assert driver.scripts == ["M105"]                    # the internal caller has not sent yet
        release.set()
        assert (await terminal).lines == ["// manual"]
        await internal
        assert driver.scripts == ["M105", "SET_FAN_SPEED FAN=part SPEED=0.5"]
        assert ("// fan set", "ampi-poll") in received(driver)   # the internal caller's own window

    asyncio.run(scenario())


def test_a_terminal_send_is_busy_while_an_internal_caller_owns_the_window():
    driver = make_driver()
    release = asyncio.Event()

    async def behavior(drv, script):
        await release.wait()

    driver.behavior = behavior

    async def scenario():
        internal = asyncio.create_task(driver.gcode("M106 S128"))
        await asyncio.sleep(0)
        assert driver.scripts == ["M106 S128"]
        reply = await asyncio.wait_for(driver.send_terminal("M105", command_id="c1"), 1)
        assert (reply.outcome, reply.error) == ("busy", "terminal.busy")
        release.set()
        await internal
        assert driver.scripts == ["M106 S128"]               # the terminal line never reached the printer

    asyncio.run(scenario())


def test_an_internal_caller_in_the_flow_gap_does_not_feed_the_flow_run():
    # F2 scenario A: _flow_run is set (calibrate() already ran) but an internal caller
    # owns the window; its lines are ampi-poll, never flow results.
    driver = make_driver()
    driver._flow_run = {"lines": []}

    async def behavior(drv, script):
        drv._term.on_gcode_response(["// fan set"])

    driver.behavior = behavior

    async def scenario():
        await driver.gcode("M106 S128")
        assert driver._flow_run["lines"] == []
        assert received(driver) == [("// fan set", "ampi-poll")]

    asyncio.run(scenario())


def test_lines_with_no_owner_are_unattributed_even_while_a_flow_run_is_pending():
    # F2 scenario B: no window owner at all -- _flow_run alone must not claim the lines.
    driver = make_driver()
    driver._flow_run = {"lines": []}
    driver._term.on_gcode_response(["// late line"])
    assert driver._flow_run["lines"] == []
    assert received(driver) == [("// late line", "unattributed")]


def test_lines_inside_a_flow_owned_window_still_feed_the_flow_run():
    driver = make_driver()
    driver._flow_run = {"lines": []}

    async def scenario():
        async with driver._term.owned("flow"):
            driver._term.on_gcode_response(["// flow says ok"])
        assert driver._flow_run["lines"] == ["// flow says ok"]
        assert received(driver) == [("// flow says ok", "ampi-poll")]

    asyncio.run(scenario())


def test_a_manual_send_is_refused_when_an_internal_timeout_quarantines_during_the_macro_refresh():
    # R1: the post-macros recheck must include quarantine, not only the owner.
    driver = make_driver()
    release_macros = asyncio.Event()
    release_internal = asyncio.Event()
    original_request = driver._request

    async def behavior(drv, script):
        await release_internal.wait()
        raise asyncio.TimeoutError

    async def request(method, path, **kwargs):
        if path == "/printer/objects/list":
            await release_macros.wait()
            return {"result": {"objects": list(driver.objects)}}
        return await original_request(method, path, **kwargs)

    driver.behavior = behavior
    driver._request = request
    driver._term._macros_at = time.monotonic() - 61           # stale: send() refetches first

    async def scenario():
        manual = asyncio.create_task(driver.send_terminal("M105", command_id="c1"))
        await asyncio.sleep(0.05)
        internal = asyncio.create_task(driver.gcode("M106 S128"))
        await asyncio.sleep(0.05)
        release_internal.set()                                 # the internal script times out...
        with pytest.raises((asyncio.TimeoutError, TimeoutError)):
            await internal
        assert driver.terminal_quarantined is True             # ...and quarantines (F3)
        release_macros.set()
        reply = await asyncio.wait_for(manual, 2)
        assert (reply.outcome, reply.error) == ("busy", "terminal.quarantined")
        assert driver.scripts == ["M106 S128"]                 # the manual line was never written

    asyncio.run(scenario())


def test_calibrate_refuses_while_a_terminal_command_runs():
    driver = make_driver()
    release = asyncio.Event()

    async def behavior(drv, script):
        await release.wait()

    driver.behavior = behavior
    driver._flow_offered = lambda: True

    async def scenario():
        terminal = asyncio.create_task(driver.send_terminal("M105", command_id="c1"))
        await asyncio.sleep(0)
        with pytest.raises(PrinterError):   # refusal text is the existing catalogued calibration message
            await driver.calibrate("flow_dynamics", "extruder")
        release.set()
        await terminal

    asyncio.run(scenario())


# --- Timeout, quarantine, store recovery ------------------------------------------------------------


def test_a_timeout_quarantines_until_a_reconnect_clears_it():
    driver = make_driver()
    never = asyncio.Event()

    async def behavior(drv, script):
        await never.wait()

    driver.behavior = behavior

    async def scenario():
        reply = await driver.send_terminal("G28", command_id="c1", timeout=0.05)
        assert (reply.outcome, reply.error) == ("timeout", "terminal.timeout")
        assert driver.terminal_quarantined is True
        assert driver.scripts == ["G28"]                     # sent once, never resent
        refused = await driver.send_terminal("M105", command_id="c2")
        assert (refused.outcome, refused.error) == ("busy", "terminal.quarantined")
        calls = []

        async def emergency_stop():
            calls.append(True)

        driver.emergency_stop = emergency_stop               # the emergency line is exempt from quarantine
        assert (await driver.send_terminal("M112", command_id="c9")).outcome == "not_confirmed"
        assert calls == [True]
        driver._term.clear_quarantine()                      # what a shutdown->ready generation does (F4)
        driver.behavior = None
        assert (await driver.send_terminal("M105", command_id="c3")).outcome == "ok"

    asyncio.run(scenario())


def test_recovery_from_the_store_after_a_dropped_connection():
    driver = make_driver()

    async def behavior(drv, script):
        drv.store = [{"type": "command", "message": script},
                     {"type": "response", "message": "// T0:210"},
                     {"type": "response", "message": "// ok"}]
        raise ConnectionError("websocket dropped")

    driver.behavior = behavior

    async def scenario():
        reply = await driver.send_terminal("M105", command_id="c1")
        assert reply.outcome == "ok" and reply.lines == ["// T0:210", "// ok"]
        assert driver.terminal_quarantined is False
        assert received(driver) == [("// T0:210", "manual"), ("// ok", "manual")]

    asyncio.run(scenario())


def test_an_identical_repeated_command_makes_the_recovery_uncertain():
    driver = make_driver()

    async def behavior(drv, script):
        drv.store = [{"type": "command", "message": script},
                     {"type": "response", "message": "// first run"},
                     {"type": "command", "message": script},
                     {"type": "response", "message": "// second run"}]
        raise ConnectionError("websocket dropped")

    driver.behavior = behavior

    async def scenario():
        reply = await driver.send_terminal("M105", command_id="c1")
        assert (reply.outcome, reply.error) == ("disconnected", "terminal.disconnected")
        assert reply.lines == []                             # nothing merged on an ambiguous boundary
        assert "terminal.recovery_uncertain" in system_texts(driver)
        assert driver.terminal_quarantined is True

    asyncio.run(scenario())


def test_a_truncated_store_makes_the_recovery_uncertain():
    driver = make_driver()
    driver.store = [{"type": "command", "message": "M115"}, {"type": "response", "message": "// fw"}]

    async def behavior(drv, script):
        drv.store = [{"type": "command", "message": script}, {"type": "response", "message": "// late"}]
        raise ConnectionError("websocket dropped")

    driver.behavior = behavior

    async def scenario():
        reply = await driver.send_terminal("M105", command_id="c1")
        assert reply.outcome == "disconnected" and reply.lines == []
        assert "terminal.recovery_uncertain" in system_texts(driver)

    asyncio.run(scenario())


def test_recovery_aligns_a_sliding_store_window_by_suffix():
    # F5: with >=500 entries the fetched window slides by the new entries, so the
    # captured prefix is a suffix of the old fetch, not an absolute-index prefix.
    prefix = tuple(("response", f"// old {n}") for n in range(500))
    entries = [{"type": t, "message": m} for t, m in prefix[3:]] + [
        {"type": "command", "message": "M105"},
        {"type": "response", "message": "// T0:210"},
        {"type": "response", "message": "// ok"}]
    lines = recover_store_lines(entries, StorePosition(500, prefix), "M105")
    assert lines == ["// T0:210", "// ok"]


def test_recovery_refuses_a_one_entry_coincidental_alignment():
    # Self-review round 1: a single shared generic entry ("ok") at the seam must not
    # fake a boundary -- alignment has to cover most of the captured window.
    prefix = (("command", "M115"), ("response", "ok"))
    entries = [{"type": "response", "message": "ok"},
               {"type": "command", "message": "M105"},
               {"type": "response", "message": "// somebody else's"}]
    assert recover_store_lines(entries, StorePosition(2, prefix), "M105") is None


def test_recovery_still_refuses_a_wholly_replaced_store():
    prefix = (("command", "M115"), ("response", "// fw"))
    entries = [{"type": "command", "message": "M105"}, {"type": "response", "message": "// late"}]
    assert recover_store_lines(entries, StorePosition(2, prefix), "M105") is None


def test_recovery_from_a_full_store_after_a_dropped_connection():
    driver = make_driver()
    driver.store = [{"type": "response", "message": f"// old {n}"} for n in range(500)]

    async def behavior(drv, script):
        drv.store = (drv.store + [{"type": "command", "message": script},
                                  {"type": "response", "message": "// T0:210"},
                                  {"type": "response", "message": "// ok"}])[-500:]
        raise ConnectionError("websocket dropped")

    driver.behavior = behavior

    async def scenario():
        reply = await driver.send_terminal("M105", command_id="c1")
        assert reply.outcome == "ok" and reply.lines == ["// T0:210", "// ok"]
        assert driver.terminal_quarantined is False

    asyncio.run(scenario())


def test_store_lines_that_disagree_with_the_socket_are_not_merged():
    driver = make_driver()

    async def behavior(drv, script):
        drv._term.on_gcode_response(["// seen over the socket"])
        drv.store = [{"type": "command", "message": script},
                     {"type": "response", "message": "// something else"}]
        raise ConnectionError("websocket dropped")

    driver.behavior = behavior

    async def scenario():
        reply = await driver.send_terminal("M105", command_id="c1")
        assert reply.outcome == "disconnected" and reply.lines == ["// seen over the socket"]
        assert "terminal.recovery_uncertain" in system_texts(driver)

    asyncio.run(scenario())


# --- Quarantine binds internal callers too (F3), cancellation quarantines (F7) ------------------------


def test_an_internal_gcode_is_refused_while_quarantined():
    driver = make_driver()
    driver._term._quarantined = True

    async def scenario():
        with pytest.raises(PrinterError):
            await driver.gcode("M106 S128")
        assert driver.scripts == []

    asyncio.run(scenario())


def test_a_terminal_line_is_busy_while_a_calibration_flow_runs():
    driver = make_driver()
    driver._flow_run = {"kind": "flow_dynamics", "target": "extruder"}

    async def scenario():
        reply = await driver.send_terminal("M105", command_id="during-flow")
        assert (reply.outcome, reply.error) == ("busy", "terminal.busy")
        assert driver.scripts == [] and received(driver) == []
        driver._flow_run = None                 # the flow ended: the next line goes through
        assert (await driver.send_terminal("M105", command_id="after-flow")).outcome == "ok"
        assert driver.scripts == ["M105"]

    asyncio.run(scenario())


def test_calibrate_is_refused_while_quarantined():
    driver = make_driver()
    driver._term._quarantined = True
    driver._flow_offered = lambda: True

    async def scenario():
        with pytest.raises(PrinterError):
            await driver.calibrate("flow_dynamics", "extruder")
        assert driver._flow_run is None and driver.scripts == []

    asyncio.run(scenario())


def test_an_internal_gcode_transport_loss_sets_quarantine():
    # R3: a dropped connection (not a timeout) from an internal script must
    # quarantine too -- the script may still be running server-side. An HTTP
    # PrinterError stays exempt (the server demonstrably rejected it).
    driver = make_driver()

    async def behavior(drv, script):
        raise ConnectionError("connection dropped")

    driver.behavior = behavior

    async def scenario():
        with pytest.raises(ConnectionError):
            await driver.gcode("G28")
        assert driver.terminal_quarantined is True
        driver.behavior = None
        with pytest.raises(PrinterError):       # the next internal caller is refused
            await driver.gcode("M106 S128")
        refused = await driver.send_terminal("M105", command_id="c2")   # ...and so is a manual send
        assert (refused.outcome, refused.error) == ("busy", "terminal.quarantined")
        assert driver.scripts == ["G28"]

    asyncio.run(scenario())


def test_an_internal_gcode_timeout_sets_quarantine():
    driver = make_driver()

    async def behavior(drv, script):
        raise asyncio.TimeoutError

    driver.behavior = behavior

    async def scenario():
        with pytest.raises((asyncio.TimeoutError, TimeoutError)):
            await driver.gcode("G28")
        assert driver.terminal_quarantined is True
        driver.behavior = None
        with pytest.raises(PrinterError):       # and the next internal caller is refused too
            await driver.gcode("M106 S128")
        assert driver.scripts == ["G28"]

    asyncio.run(scenario())


def test_an_internal_caller_waiting_on_the_lock_is_refused_after_a_manual_timeout():
    # The quarantine check must repeat inside the lock: the waiter entered gcode()
    # before the quarantine was set and must not slip in right behind the timeout.
    driver = make_driver()
    never = asyncio.Event()

    async def behavior(drv, script):
        await never.wait()

    driver.behavior = behavior

    async def scenario():
        manual = asyncio.create_task(driver.send_terminal("G28", command_id="c1", timeout=0.05))
        await asyncio.sleep(0)
        internal = asyncio.create_task(driver.gcode("M106 S128"))
        await asyncio.sleep(0)
        assert (await manual).outcome == "timeout"
        with pytest.raises(PrinterError):
            await internal
        assert driver.scripts == ["G28"]

    asyncio.run(scenario())


def test_cancelling_a_manual_send_in_flight_quarantines():
    driver = make_driver()
    never = asyncio.Event()

    async def behavior(drv, script):
        await never.wait()

    driver.behavior = behavior

    async def scenario():
        running = asyncio.create_task(driver.send_terminal("G28", command_id="c1"))
        await asyncio.sleep(0.05)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert driver.terminal_quarantined is True   # the script may still run server-side

    asyncio.run(scenario())


def test_a_same_generation_reconnect_does_not_clear_quarantine():
    # F4: a WebSocket flap against the same still-running Klippy proves nothing about
    # the timed-out script; only a shutdown/disconnected -> ready generation does.
    driver = make_driver()
    driver._term._quarantined = True
    seen = []

    class FakeSession:
        def ws_connect(self, url, **kwargs):
            @contextlib.asynccontextmanager
            async def connect():
                yield object()
            return connect()

    async def ensure_session():
        return FakeSession()

    async def listen(ws, objects):
        seen.append(driver.terminal_quarantined)
        return False

    driver._ensure_session = ensure_session
    driver._listen = listen

    async def scenario():
        await driver._subscribe([])
        assert seen == [True] and driver.terminal_quarantined is True

    asyncio.run(scenario())


def test_a_shutdown_to_ready_generation_clears_quarantine(monkeypatch):
    driver = make_driver()
    driver._term._quarantined = True
    states = ["shutdown", "ready"]

    async def request(method, path, **kwargs):
        return {"result": {"klippy_state": states.pop(0)}}

    async def no_sleep(seconds):
        return None

    driver._request = request
    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    async def scenario():
        await driver._wait_klippy_ready()
        assert driver.terminal_quarantined is False

    asyncio.run(scenario())


def test_cancelling_during_the_pre_send_store_fetch_never_writes():
    # Self-review round 1 (F7): _store() must not swallow CancelledError and then
    # let the send proceed to write after its caller was cancelled.
    driver = make_driver()
    never = asyncio.Event()
    original_request = driver._request

    async def request(method, path, **kwargs):
        if path.startswith("/server/gcode_store"):
            await never.wait()
        return await original_request(method, path, **kwargs)

    driver._request = request

    async def scenario():
        running = asyncio.create_task(driver.send_terminal("M105", command_id="c1"))
        await asyncio.sleep(0.05)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, 2)
        # R4: nothing was written, so nothing can still arrive: no quarantine.
        assert driver.terminal_quarantined is False
        assert driver.scripts == []
        driver._request = original_request
        assert (await driver.send_terminal("M105", command_id="c2")).outcome == "ok"

    asyncio.run(scenario())


def _klippy_states(driver, states, monkeypatch):
    async def request(method, path, **kwargs):
        return {"result": {"klippy_state": states.pop(0)}}

    async def no_sleep(seconds):
        return None

    driver._request = request
    monkeypatch.setattr(asyncio, "sleep", no_sleep)


def test_a_disconnected_poll_without_a_restart_keeps_quarantine(monkeypatch):
    # R5: a bare disconnected poll (Moonraker-Klippy link flap, process possibly
    # alive and still executing) is not a new generation.
    driver = make_driver()
    driver._term._quarantined = True
    _klippy_states(driver, ["disconnected", "ready"], monkeypatch)

    async def scenario():
        await driver._wait_klippy_ready()
        assert driver.terminal_quarantined is True

    asyncio.run(scenario())


def test_an_immediately_ready_poll_keeps_quarantine(monkeypatch):
    # R7: the real reconnect path (run() -> _wait_klippy_ready with Klippy already
    # ready on the first poll) must not clear -- pin it at the poll itself.
    driver = make_driver()
    driver._term._quarantined = True
    _klippy_states(driver, ["ready"], monkeypatch)

    async def scenario():
        await driver._wait_klippy_ready()
        assert driver.terminal_quarantined is True

    asyncio.run(scenario())


def test_a_klippy_restart_notify_clears_quarantine_at_the_next_ready(monkeypatch):
    # R5: _listen reported klippy disconnected/shutdown (run() sets the flag);
    # the next ready is a new generation even if no shutdown poll was seen.
    driver = make_driver()
    driver._term._quarantined = True
    driver._klippy_restarted = True
    _klippy_states(driver, ["ready"], monkeypatch)

    async def scenario():
        await driver._wait_klippy_ready()
        assert driver.terminal_quarantined is False
        assert driver._klippy_restarted is False

    asyncio.run(scenario())


# --- Caps ------------------------------------------------------------------------------------------------


def test_a_reply_flood_is_capped_with_a_truncation_entry():
    driver = make_driver()

    async def behavior(drv, script):
        drv._term.on_gcode_response([f"// line {n}" for n in range(MAX_REPLY_LINES + 50)])

    driver.behavior = behavior

    async def scenario():
        reply = await driver.send_terminal("M503", command_id="c1")
        assert reply.outcome == "ok" and len(reply.lines) == MAX_REPLY_LINES
        assert "terminal.reply_truncated" in system_texts(driver)

    asyncio.run(scenario())


def test_a_single_overlong_reply_line_is_cut_to_the_byte_cap():
    driver = make_driver()

    async def behavior(drv, script):
        drv._term.on_gcode_response(["x" * (MAX_REPLY_BYTES + 5000)])

    driver.behavior = behavior

    async def scenario():
        reply = await driver.send_terminal("M503", command_id="c1")
        assert len(reply.lines) == 1 and len(reply.lines[0].encode()) == MAX_REPLY_BYTES
        assert "terminal.reply_truncated" in system_texts(driver)

    asyncio.run(scenario())


# --- Print starts take the same gate (F9) -------------------------------------------------------------


def test_start_print_is_refused_while_a_manual_command_runs_or_quarantined():
    driver = make_driver()
    release = asyncio.Event()

    async def behavior(drv, script):
        await release.wait()

    driver.behavior = behavior

    async def scenario():
        running = asyncio.create_task(driver.send_terminal("G28", command_id="c1"))
        await asyncio.sleep(0.05)
        with pytest.raises(PrinterError):
            await driver.start_print("box.gcode")
        assert driver.starts == []
        release.set()
        await running
        driver._term._quarantined = True
        with pytest.raises(PrinterError):
            await driver.start_print("box.gcode")
        assert driver.starts == []

    asyncio.run(scenario())


def test_start_print_queued_behind_a_timing_out_caller_is_refused_on_acquire():
    # R2: the gate must be rechecked inside owned() -- queued behind an internal
    # caller that times out (and quarantines), the start must not go through.
    driver = make_driver()
    release = asyncio.Event()

    async def behavior(drv, script):
        await release.wait()
        raise asyncio.TimeoutError

    driver.behavior = behavior

    async def scenario():
        internal = asyncio.create_task(driver.gcode("G28"))
        await asyncio.sleep(0.05)
        assert driver.scripts == ["G28"]
        starting = asyncio.create_task(driver.start_print("box.gcode"))
        await asyncio.sleep(0.05)
        release.set()
        with pytest.raises((asyncio.TimeoutError, TimeoutError)):
            await internal
        with pytest.raises(PrinterError):
            await starting
        assert driver.starts == []

    asyncio.run(scenario())


def test_start_print_holds_the_internal_window_while_idle():
    driver = make_driver()

    async def scenario():
        await driver.start_print("box.gcode")
        assert driver.starts == ["box.gcode"] and driver.start_owner == ["internal"]

    asyncio.run(scenario())


# --- Emergency line ------------------------------------------------------------------------------------


def test_an_emergency_line_reaches_the_stop_while_a_manual_command_runs():
    # F1: the escape must not wait for the running manual command's busy gate.
    driver = make_driver()
    release = asyncio.Event()
    calls = []

    async def behavior(drv, script):
        await release.wait()

    async def emergency_stop():
        calls.append(True)

    driver.behavior = behavior
    driver.emergency_stop = emergency_stop

    async def scenario():
        running = asyncio.create_task(driver.send_terminal("G28", command_id="c1"))
        await asyncio.sleep(0.05)
        reply = await asyncio.wait_for(driver.send_terminal("M112", command_id="c2"), 1)
        assert (reply.outcome, reply.error) == ("not_confirmed", "safety.emergency_unconfirmed")
        assert calls == [True] and driver.scripts == ["G28"]   # stop called at once, script endpoint untouched
        release.set()
        assert (await running).outcome == "ok"

    asyncio.run(scenario())


def test_a_manual_send_is_busy_when_an_internal_caller_starts_during_the_macro_refresh():
    # F6: the owner check must be repeated after the macros() await, not queue behind the lock.
    driver = make_driver()
    release_macros = asyncio.Event()
    release_internal = asyncio.Event()
    original_request = driver._request

    async def behavior(drv, script):
        await release_internal.wait()

    async def request(method, path, **kwargs):
        if path == "/printer/objects/list":
            await release_macros.wait()
            return {"result": {"objects": list(driver.objects)}}
        return await original_request(method, path, **kwargs)

    driver.behavior = behavior
    driver._request = request
    driver._term._macros_at = time.monotonic() - 61           # stale: send() refetches first

    async def scenario():
        manual = asyncio.create_task(driver.send_terminal("M105", command_id="c1"))
        await asyncio.sleep(0.05)
        internal = asyncio.create_task(driver.gcode("M106 S128"))
        await asyncio.sleep(0.05)
        assert driver.scripts == ["M106 S128"]
        release_macros.set()
        reply = await asyncio.wait_for(manual, 1)             # busy at once, not queued on the lock
        assert (reply.outcome, reply.error) == ("busy", "terminal.busy")
        release_internal.set()
        await internal
        assert driver.scripts == ["M106 S128"]                # the terminal line never reached the printer

    asyncio.run(scenario())


def test_an_exact_emergency_line_is_never_blocked_by_a_recheck():
    # R6 decision (ADR 0010 section 3: the exact M112 is the gate's only exception):
    # even a recheck that vetoes every normal write must not block the stop.
    driver = make_driver()
    calls = []

    async def emergency_stop():
        calls.append(True)

    driver.emergency_stop = emergency_stop

    async def scenario():
        reply = await driver.send_terminal("M112", command_id="c1", recheck=lambda: "safety.stale_state")
        assert (reply.outcome, reply.error) == ("not_confirmed", "safety.emergency_unconfirmed")
        assert calls == [True] and driver.scripts == []

    asyncio.run(scenario())


def test_the_emergency_line_is_logged_as_sent_only_when_the_stop_went_out():
    driver = make_driver()
    outcomes = [OSError("link down"), None]

    async def emergency_stop():
        failure = outcomes.pop(0)
        if failure is not None:
            raise failure

    driver.emergency_stop = emergency_stop

    def sent():
        return [(e.text, e.source, e.command_id) for e in driver.terminal_sink.entries if e.direction == "sent"]

    async def scenario():
        failed = await driver.send_terminal("M112", command_id="c1")
        assert (failed.outcome, failed.error) == ("disconnected", "terminal.disconnected")
        assert sent() == []                        # nothing went out, so nothing is logged as sent
        reply = await driver.send_terminal("M112", command_id="c2")
        assert (reply.outcome, reply.error) == ("not_confirmed", "safety.emergency_unconfirmed")
        assert sent() == [("M112", "manual", "c2")]

    asyncio.run(scenario())


@pytest.mark.parametrize("line", ["M112", "EMERGENCY_STOP", "  m112  "])
def test_the_exact_emergency_line_calls_the_drivers_emergency_stop(line):
    driver = make_driver()
    calls = []

    async def emergency_stop():
        calls.append(True)

    driver.emergency_stop = emergency_stop

    async def scenario():
        reply = await driver.send_terminal(line, command_id="c1")
        assert (reply.outcome, reply.error) == ("not_confirmed", "safety.emergency_unconfirmed")
        assert calls == [True] and driver.scripts == []

    asyncio.run(scenario())
