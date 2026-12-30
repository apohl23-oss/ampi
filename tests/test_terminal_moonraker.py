"""Moonraker manual terminal (ADR 0010 section 3, PLAN step 8): the shared ownership
lock, window attribution, gcode_store recovery, caps, timeout quarantine, emergency
line and the gcode_macro cache -- against a fake Moonraker, no printer involved."""

import asyncio
import time

import pytest

from ampi.printers.base import PrinterError
from ampi.printers.moonraker import MoonrakerPrinter
from ampi.printers.moonraker_terminal import MAX_REPLY_BYTES, MAX_REPLY_LINES, command_timeout
from ampi.extensions.terminal.safety import Caps, classify_line
from tests.terminal_recorder import record


def make_driver(objects=None, commands=("M105", "G28", "M106")):
    driver = MoonrakerPrinter({"id": "k1", "name": "K1", "host": "localhost"}, lambda s: None)
    record(driver)
    driver._machine = {"commands": list(commands)}
    driver.objects = list(objects or ["print_stats", "gcode_macro MY_MACRO"])
    driver.store = []
    driver.scripts = []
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
        driver._term.clear_quarantine()                      # what _subscribe does on a reconnect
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


# --- Emergency line ------------------------------------------------------------------------------------


@pytest.mark.parametrize("line", ["M112", "EMERGENCY_STOP", "  m112  "])
def test_the_exact_emergency_line_calls_the_drivers_emergency_stop(line):
    driver = make_driver()
    calls = []

    async def emergency_stop():
        calls.append(True)

    driver.emergency_stop = emergency_stop

    async def scenario():
        reply = await driver.send_terminal(line, command_id="c1")
        assert (reply.outcome, reply.error) == ("not_confirmed", "terminal.not_confirmed")
        assert calls == [True] and driver.scripts == []

    asyncio.run(scenario())
