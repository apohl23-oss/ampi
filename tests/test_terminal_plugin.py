"""The manual G-code terminal across the plugin-process boundary (ADR 0010 section 1, ADR 0003): a real
block process whose driver has a terminal, driven through its ProcessPrinter proxy."""

import asyncio
import time
from pathlib import Path

import pytest

from ampi import plugin_process
from ampi.plugin_process import process as process_module
from ampi.plugin_process.kinds import printer as printer_kind
from ampi.printers import NotSupported, create_driver
from ampi.printers.base import TerminalReply
from tests.test_plugin_process import registry, use, write_block  # noqa: F401 (registry is a fixture)

DRIVER = '''
import asyncio
import os

from ampi.printers.base import PrinterDriver, TerminalInfo, TerminalReply


class Werk(PrinterDriver):
    kind = "termwerk"

    def __init__(self, cfg, on_update):
        super().__init__(cfg, on_update)
        self._busy = False
        self._keepalive = True
        self.state.heaters = []

    async def run(self):
        self.state.online = True
        self.state.status = "standby"
        self._terminal_emit("received", "ready", "firmware-event", "")
        self.publish()
        while True:
            await asyncio.sleep(3600)

    async def pause(self):
        self._terminal_emit("received", "pause-entry", "firmware-event", "")

    async def resume(self):
        pass

    async def cancel(self):
        pass

    async def set_temperature(self, heater_id, target):
        pass

    async def set_fan(self, fan_id, speed):
        pass

    async def heaters_off(self):
        pass

    def terminal_info(self):
        return TerminalInfo(family="marlin", transport="usb", keepalive=self._keepalive,
                            emergency_parser=True, marlin_1x_line_number=False, multi_line=False,
                            max_line_length=200, max_reply_lines=100)

    def slot_options(self):
        return object() if getattr(self, "_bad_opts", False) else None

    def terminal_commands(self):
        return {"M105", "G28"}

    async def terminal_macros(self, max_age_s=60.0):
        if getattr(self, "_macros_fail", False):
            raise RuntimeError("macro list unavailable")
        return {"MY_MACRO"}

    async def send_terminal(self, line, *, command_id, timeout=None, recheck=None):
        if self._busy:
            return TerminalReply("busy", error="terminal.busy")
        self._busy = True
        try:
            if line == "FOREIGN":
                try:
                    await self._terminal_host.request(
                        "terminal.recheck", {"handle": self._terminal_handle, "command_id": "foreign-xyz"},
                        timeout=5)
                    return TerminalReply("error", error="terminal.not_denied")
                except Exception as exc:
                    return TerminalReply("error", error=f"denied:{type(exc).__name__}:{exc}")
            if recheck is not None:
                key = recheck()
                if key:
                    return TerminalReply("aborted", error=key)
            if line == "BADOPTS":
                self._bad_opts = True
                key = recheck() if recheck is not None else ""
                self._bad_opts = False
                if key:
                    return TerminalReply("aborted", error=key)
                self._terminal_emit("sent", line, "manual", command_id)
                return TerminalReply("ok", lines=["ok " + line])
            if line == "BADLIST":
                return {"outcome": ["ok"], "lines": [], "error": "", "elapsed_s": 0}
            if line == "BADDICT":
                return {"outcome": {"x": 1}, "lines": [], "error": "", "elapsed_s": 0}
            if line == "BADSTATE":
                self.state.status = object()          # cannot be serialised for the pre-recheck publish
                key = recheck() if recheck is not None else ""
                self.state.status = "standby"
                self.publish()
                if key:
                    return TerminalReply("aborted", error=key)
                self._terminal_emit("sent", line, "manual", command_id)
                return TerminalReply("ok", lines=["ok " + line])
            if line == "STATEPRINT":
                self.state.status = "printing"
                self.publish()
                key = recheck() if recheck is not None else ""
                self.state.status = "standby"
                self.publish()
                if key:
                    return TerminalReply("aborted", error=key)
                self._terminal_emit("sent", line, "manual", command_id)
                return TerminalReply("ok", lines=["ok " + line])
            self._terminal_emit("sent", line, "manual", command_id)
            if line == "MACROFAIL":
                self._macros_fail = True
                return TerminalReply("ok", lines=["ok " + line])
            if line == "BADLINES":
                return {"outcome": "ok", "lines": ["x"] * 3000, "error": "", "elapsed_s": 0.1}
            if line.startswith("SLEEPKA "):
                try:
                    await asyncio.sleep(float(line.split()[1]))
                except asyncio.CancelledError:
                    await asyncio.sleep(0.6)     # ignore the cancel, then finish late
                reply = "ok " + line
                self._terminal_emit("received", reply, "manual", command_id)
                return TerminalReply("ok", lines=[reply])
            if line == "INFOCHANGE":
                self._keepalive = False
                self._terminal_emit("received", "changed", "firmware-event", command_id)
                return TerminalReply("ok", lines=["changed"])
            if line == "BADOUTCOME":
                return {"outcome": "weird", "lines": ["x"], "error": "terminal.command_error",
                        "elapsed_s": 0.1}
            if line == "KILL":
                await asyncio.sleep(0.2)
                os._exit(3)
            if line.startswith("SLEEP "):
                await asyncio.sleep(float(line.split()[1]))
            reply = "ok " + line
            self._terminal_emit("received", reply, "manual", command_id)
            return TerminalReply("ok", lines=[reply])
        finally:
            self._busy = False
'''

PLAIN = '''
import asyncio

from ampi.printers.base import PrinterDriver


class Plain(PrinterDriver):
    kind = "plainwerk"

    async def run(self):
        self.state.online = True
        self.state.status = "standby"
        self.publish()
        while True:
            await asyncio.sleep(3600)

    async def pause(self):
        pass

    async def resume(self):
        pass

    async def cancel(self):
        pass

    async def set_temperature(self, heater_id, target):
        pass

    async def set_fan(self, fan_id, speed):
        pass

    async def heaters_off(self):
        pass
'''


def add_blocks(tmp_path):
    folder = tmp_path / "plugins"
    write_block(folder, "termwerk", DRIVER, id="printer.termwerk", kind="printer", key="termwerk",
                entry="proc_termwerk:Werk", fields=[])
    write_block(folder, "plainwerk", PLAIN, id="printer.plainwerk", kind="printer", key="plainwerk",
                entry="proc_plainwerk:Plain", fields=[])
    return folder


def cfg(**changes):
    values = {"id": "w1", "name": "Werk 1", "type": "termwerk", "enabled": True, "host": "192.168.1.50",
              "camera_url": ""}
    values.update(changes)
    return values


async def until(check, seconds: float = 15.0) -> None:
    end = time.monotonic() + seconds
    while not check():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        await asyncio.sleep(0.05)


def _subprocess_uses_this_clone(monkeypatch) -> None:
    """The host process must import the code under test, not an installed copy: put this checkout first."""
    original = process_module.minimal_env
    root = str(Path(__file__).resolve().parents[1])
    monkeypatch.setattr(process_module, "minimal_env", lambda: {**original(), "PYTHONPATH": root})


def test_terminal_round_trip_through_a_block_process(registry, tmp_path, monkeypatch):
    _subprocess_uses_this_clone(monkeypatch)
    monkeypatch.setattr(printer_kind, "COMMAND_TIMEOUT_S", 0.3)
    use(add_blocks(tmp_path), "printer.termwerk", "printer.plainwerk")

    async def scenario():
        entries = []
        driver = create_driver(cfg(), lambda _state: None)
        driver.terminal_sink = lambda *args: entries.append(args)
        await driver.start()
        await until(lambda: driver.state.online and driver.terminal_info() is not None)
        info = driver.terminal_info()
        assert (info.family, info.transport, info.keepalive, info.max_line_length) == ("marlin", "usb", True, 200)
        assert driver.terminal_commands() == frozenset({"M105", "G28"})
        assert await driver.terminal_macros() == frozenset({"MY_MACRO"})
        assert not driver.terminal_quarantined and not driver.terminal_stopped

        await until(lambda: any(item[1] == "ready" for item in entries))
        stamps = [item[4] for item in entries]
        assert stamps == sorted(stamps)                      # origin stamps preserved, in order

        reply = await driver.send_terminal("M105", command_id="c1", timeout=5, recheck=lambda: "")
        assert isinstance(reply, TerminalReply) and reply.outcome == "ok" and reply.lines == ["ok M105"]
        assert [item[1] for item in entries if item[3] == "c1"] == ["M105", "ok M105"]

        aborted = await driver.send_terminal("M105", command_id="c2", timeout=5,
                                             recheck=lambda: "safety.test_stop")
        assert aborted.outcome == "aborted" and aborted.error == "safety.test_stop"
        assert not any(item[3] == "c2" for item in entries)  # nothing was written

        weird = await driver.send_terminal("BADOUTCOME", command_id="c3", timeout=5, recheck=lambda: "")
        assert weird.outcome == "error" and weird.error == "terminal.error" and weird.lines == []

        badlines = await driver.send_terminal("BADLINES", command_id="c3b", timeout=5, recheck=lambda: "")
        assert badlines.outcome == "error" and badlines.error == "terminal.error" and badlines.lines == []

        for line, cid in (("BADLIST", "c3c"), ("BADDICT", "c3d")):
            bad = await asyncio.wait_for(driver.send_terminal(line, command_id=cid, timeout=5,
                                                              recheck=lambda: ""), 10)
            assert (bad.outcome, bad.error) == ("error", "terminal.error")      # resolved at once, not wedged

        bad_opts = await driver.send_terminal("BADOPTS", command_id="c3e", timeout=5, recheck=lambda: "")
        assert bad_opts.outcome == "aborted" and bad_opts.error == "terminal.disconnected"
        assert not any(item[3] == "c3e" for item in entries)
        assert (await driver.send_terminal("M105", command_id="c3f", timeout=5,
                                           recheck=lambda: "")).outcome == "ok"

        foreign = await driver.send_terminal("FOREIGN", command_id="c4", timeout=5, recheck=lambda: "")
        assert foreign.outcome == "error" and foreign.error.startswith("denied:HostApiError:")
        assert "denied" in foreign.error

        printing = await driver.send_terminal(
            "STATEPRINT", command_id="c4b", timeout=5,
            recheck=lambda: "safety.test_stop" if driver.state.status == "printing" else "")
        assert printing.outcome == "aborted" and printing.error == "safety.test_stop"
        assert not any(item[3] == "c4b" for item in entries)          # the line was never written
        await until(lambda: driver.state.status == "standby")

        assert (await driver.send_terminal("MACROFAIL", command_id="c4c", timeout=5,
                                           recheck=lambda: "")).outcome == "ok"
        assert await driver.terminal_macros() is None

        # A descriptor change reaches the proxy without an unrelated state publish.
        assert (await driver.send_terminal("INFOCHANGE", command_id="c5", timeout=5,
                                           recheck=lambda: "")).outcome == "ok"
        await until(lambda: driver.terminal_info().keepalive is False)

        # A long command outlives the generic RPC time-out; a second printer of the same process answers.
        other = create_driver(cfg(id="w2", name="Werk 2"), lambda _state: None)
        await other.start()
        await until(lambda: other.state.online)
        sleeping = asyncio.create_task(driver.send_terminal("SLEEP 1.2", command_id="c6", timeout=5,
                                                            recheck=lambda: ""))
        await asyncio.sleep(0.15)
        await asyncio.wait_for(other.pause(), 5)
        reply = await sleeping
        assert reply.outcome == "ok" and reply.elapsed_s >= 0

        # Cancelling the caller propagates instead of being swallowed as a reply.
        doomed = asyncio.create_task(driver.send_terminal("SLEEP 2", command_id="c8", timeout=30,
                                                          recheck=lambda: ""))
        await asyncio.sleep(0.15)
        doomed.cancel()
        with pytest.raises(asyncio.CancelledError):
            await doomed

        plain = create_driver(cfg(id="w3", name="Plain", type="plainwerk"), lambda _state: None)
        await plain.start()
        await until(lambda: plain.state.online)
        assert plain.terminal_info() is None and plain.terminal_commands() is None
        with pytest.raises(NotSupported):
            await plain.send_terminal("M105", command_id="c7")
        await plain.stop()
        await other.stop()
        await driver.stop()
        await plugin_process.HOSTS.stop_all()

    asyncio.run(scenario())


def test_a_killed_process_ends_open_terminal_commands_disconnected(registry, tmp_path, monkeypatch):
    _subprocess_uses_this_clone(monkeypatch)
    use(add_blocks(tmp_path), "printer.termwerk")

    async def scenario():
        driver = create_driver(cfg(), lambda _state: None)
        await driver.start()
        await until(lambda: driver.terminal_info() is not None)
        reply = await driver.send_terminal("KILL", command_id="c1", timeout=30, recheck=lambda: "")
        assert reply.outcome == "disconnected" and reply.error == "terminal.disconnected"
        await driver.stop()
        await plugin_process.HOSTS.stop_all()

    asyncio.run(scenario())


def test_proxy_watchdog_uses_the_largest_family_bound(registry, tmp_path, monkeypatch):
    _subprocess_uses_this_clone(monkeypatch)
    use(add_blocks(tmp_path), "printer.termwerk")

    async def scenario():
        driver = create_driver(cfg(), lambda _state: None)
        await driver.start()
        await until(lambda: driver.terminal_info() is not None)
        small = {"inactivity_timeout_s": 0.1, "absolute_deadline_s": 0.1, "long_cap_s": 0.1}
        monkeypatch.setattr(printer_kind, "TERMINAL_WATCHDOG_MARGIN_S", 0.0)
        monkeypatch.setattr(printer_kind, "_terminal_deadlines", lambda *args: small)
        monkeypatch.setattr(printer_kind, "_klipper_timeout", lambda line: 5.0)   # Klipper-sized bound wins
        reply = await driver.send_terminal("SLEEP 0.4", command_id="w1", recheck=lambda: "")
        assert reply.outcome == "ok"
        monkeypatch.setattr(printer_kind, "_klipper_timeout", lambda line: 0.1)
        wide = {"inactivity_timeout_s": 0.1, "absolute_deadline_s": 0.1, "long_cap_s": 5.0}
        monkeypatch.setattr(printer_kind, "_terminal_deadlines", lambda *args: wide)  # keep-alive extension wins
        reply = await driver.send_terminal("SLEEP 0.4", command_id="w2", recheck=lambda: "")
        assert reply.outcome == "ok"
        await driver.stop()
        await plugin_process.HOSTS.stop_all()

    asyncio.run(scenario())


def test_proxy_abandonment_tombstones_until_the_final_reply(registry, tmp_path, monkeypatch):
    _subprocess_uses_this_clone(monkeypatch)
    use(add_blocks(tmp_path), "printer.termwerk")

    async def scenario():
        entries = []
        driver = create_driver(cfg(), lambda _state: None)
        driver.terminal_sink = lambda *args: entries.append(args)
        await driver.start()
        await until(lambda: driver.terminal_info() is not None)
        monkeypatch.setattr(printer_kind, "TERMINAL_WATCHDOG_MARGIN_S", 0.0)
        monkeypatch.setattr(printer_kind, "_terminal_deadlines",
                            lambda *args: {"inactivity_timeout_s": 0.2, "absolute_deadline_s": 0.2,
                                           "long_cap_s": 0.2})
        monkeypatch.setattr(printer_kind, "_klipper_timeout", lambda line: 0.2)
        reply = await driver.send_terminal("SLEEPKA 2", command_id="t1", recheck=lambda: "")
        assert reply.outcome == "timeout" and reply.error == "terminal.timeout"
        assert any(item[0] == "sent" and item[3] == "t1" for item in entries)   # it reached the wire
        assert driver.terminal_quarantined            # the proxy latch holds...
        refused = await driver.send_terminal("M105", command_id="t2", recheck=lambda: "")
        assert refused.outcome == "busy" and refused.error == "terminal.quarantined"
        await until(lambda: not driver.terminal_quarantined)   # ...until the late final reply clears it
        assert (await driver.send_terminal("M105", command_id="t3", timeout=5,
                                           recheck=lambda: "")).outcome == "ok"
        await driver.stop()
        await plugin_process.HOSTS.stop_all()

    asyncio.run(scenario())


def test_a_lost_recheck_answer_aborts_and_writes_nothing(registry, tmp_path, monkeypatch):
    _subprocess_uses_this_clone(monkeypatch)
    use(add_blocks(tmp_path), "printer.termwerk")

    async def scenario():
        entries = []
        driver = create_driver(cfg(), lambda _state: None)
        driver.terminal_sink = lambda *args: entries.append(args)
        await driver.start()
        await until(lambda: driver.terminal_info() is not None)

        def slow():
            time.sleep(6)             # longer than the block-side recheck timeout (5 s)
            return ""

        reply = await driver.send_terminal("M105", command_id="lost1", timeout=30, recheck=slow)
        assert reply.outcome == "aborted" and reply.error == "terminal.disconnected"
        assert not any(item[3] == "lost1" for item in entries)
        await driver.stop()
        await plugin_process.HOSTS.stop_all()

    asyncio.run(scenario())


def test_sink_installation_is_forwarded_on_and_off(registry, tmp_path, monkeypatch):
    _subprocess_uses_this_clone(monkeypatch)
    use(add_blocks(tmp_path), "printer.termwerk")

    async def scenario():
        entries, updates = [], []
        driver = create_driver(cfg(), updates.append)
        driver.terminal_sink = lambda *args: entries.append(args)
        await driver.start()
        await until(lambda: any(item[1] == "ready" for item in entries))
        # "ready" crosses the pipe before the block's first publish: until its traits say the block has pause,
        # the proxy answers pause() as PrinterDriver does, doing nothing (lost a race on a slow macOS runner).
        await until(lambda: driver.provides("pause"))
        async def settled():
            while True:
                count = len(updates)
                await asyncio.sleep(0.3)
                if len(updates) == count:
                    return len(entries), len(updates)

        await driver.pause()
        await until(lambda: any(item[1] == "pause-entry" for item in entries))
        entries_n, updates_n = await settled()   # let the publish that entry triggered land before counting
        driver.terminal_sink = None
        await asyncio.sleep(0.5)
        await driver.pause()
        entries_after, updates_after = await settled()
        assert entries_after == entries_n and updates_after == updates_n   # nothing crossed, no publish
        again = []
        driver.terminal_sink = lambda *args: again.append(args)
        await asyncio.sleep(0.5)
        await driver.pause()
        await until(lambda: any(item[1] == "pause-entry" for item in again))
        driver.terminal_sink = None
        await asyncio.sleep(0.5)
        again_n = len(again)
        await driver.pause()
        await asyncio.sleep(0.5)
        assert len(again) == again_n
        await driver.stop()
        await plugin_process.HOSTS.stop_all()

    asyncio.run(scenario())


def test_service_round_trip_and_unmapped_kind_refusal(registry, tmp_path, monkeypatch):
    _subprocess_uses_this_clone(monkeypatch)
    use(add_blocks(tmp_path), "printer.termwerk")
    from ampi.extensions.host import ExtensionContext
    from ampi.extensions.terminal import service as service_module
    from ampi.extensions.terminal.service import TerminalService
    from ampi.hub import Hub

    async def scenario(mapped: bool):
        hub = Hub(tmp_path / ("mapped" if mapped else "plain"))
        driver = create_driver(cfg(), lambda _state: None)
        hub.drivers["w1"], hub.states["w1"] = driver, driver.state
        service = TerminalService(ExtensionContext(hub, "terminal", hub.extensions))
        await driver.start()
        await until(lambda: driver.terminal_info() is not None)
        original = service_module.family_of
        if mapped:
            monkeypatch.setattr(service_module, "family_of",
                                lambda kind: "marlin" if kind == "termwerk" else original(kind))
        await service.start()
        try:
            if not mapped:
                verdict = service.classify_terminal("w1", "M105")
                assert verdict.level == "refuse" and verdict.reason_key == "safety.unknown_family"
                assert service.terminal_descriptor("w1")["family"] == "unknown"
                assert (await service.send_terminal("w1", "M105"))["status"] == "refused"
                return
            result = await service.send_terminal("w1", "M105")
            assert result["status"] == "accepted"
            while service._tasks.get("w1"):
                await asyncio.gather(*list(service._tasks["w1"]), return_exceptions=True)
                await asyncio.sleep(0)
            cid = result["command_ids"][0]
            assert service.terminal_command("w1", cid) == {"state": "done", "outcome": "ok",
                                                           "lines": ["ok M105"], "error": ""}
            assert any(item["line"] == "M105" for item in service.history.recent_sents("w1"))
        finally:
            await service.stop()
            await driver.stop()
            await plugin_process.HOSTS.stop_all()

    asyncio.run(scenario(False))
    asyncio.run(scenario(True))


def test_tombstone_clears_when_no_block_task_was_running(registry, tmp_path, monkeypatch):
    _subprocess_uses_this_clone(monkeypatch)
    use(add_blocks(tmp_path), "printer.termwerk")
    from ampi.plugin_process.process import RemoteError

    async def scenario():
        driver = create_driver(cfg(), lambda _state: None)
        await driver.start()
        await until(lambda: driver.terminal_info() is not None)
        process = driver._process
        real_ask = process.ask

        async def refused(method, params=None, timeout=30.0):
            if method == "call" and isinstance(params, dict) and params.get("method") == "send_terminal":
                raise RemoteError("refused", type="BlockError")
            return await real_ask(method, params, timeout)

        process.ask = refused          # direct assignment: monkeypatch would fight the class method at teardown
        reply = await driver.send_terminal("M105", command_id="r1", recheck=lambda: "")
        assert reply.outcome == "disconnected"
        await until(lambda: not driver.terminal_quarantined)   # cancel answer: nothing was running
        process.__dict__.pop("ask", None)
        assert (await driver.send_terminal("M105", command_id="r2", timeout=5,
                                           recheck=lambda: "")).outcome == "ok"
        await driver.stop()
        await plugin_process.HOSTS.stop_all()

    asyncio.run(scenario())


def test_unserialisable_state_before_recheck_fails_closed(registry, tmp_path, monkeypatch):
    _subprocess_uses_this_clone(monkeypatch)
    use(add_blocks(tmp_path), "printer.termwerk")

    async def scenario():
        entries = []
        driver = create_driver(cfg(), lambda _state: None)
        driver.terminal_sink = lambda *args: entries.append(args)
        await driver.start()
        await until(lambda: driver.terminal_info() is not None)
        reply = await driver.send_terminal("BADSTATE", command_id="b1", timeout=5, recheck=lambda: "")
        assert reply.outcome == "aborted" and reply.error == "terminal.disconnected"
        assert not any(item[3] == "b1" for item in entries)
        assert (await driver.send_terminal("M105", command_id="b2", timeout=5,
                                           recheck=lambda: "")).outcome == "ok"
        await driver.stop()
        await plugin_process.HOSTS.stop_all()

    asyncio.run(scenario())


def test_malformed_terminal_values_are_isolated():
    with pytest.raises(ValueError):
        printer_kind._terminal_info_from({"family": 3})
    with pytest.raises(ValueError):
        printer_kind._terminal_info_from({"family": "marlin", "surprise": True})
    assert printer_kind._terminal_info_from(None) is None
    reply = printer_kind._terminal_reply_from({"outcome": "nope", "lines": "x", "elapsed_s": "y"})
    assert reply.outcome == "error" and reply.lines == [] and reply.elapsed_s == 0.0
    good_info = {"family": "marlin", "transport": "usb", "keepalive": True, "emergency_parser": True,
                 "marlin_1x_line_number": False, "multi_line": False, "max_line_length": 200,
                 "max_reply_lines": 100}
    assert printer_kind._terminal_info_from(good_info).max_line_length == 200
    for mutation in ({"max_line_length": 200.0}, {"family": "bambu"}, {"transport": "carrier-pigeon"},
                     {"max_line_length": -1}, {"keepalive": "yes"}, {"family": "x" * 5000}):
        with pytest.raises(ValueError):
            printer_kind._terminal_info_from({**good_info, **mutation})
    bad_replies = (
        {"outcome": "ok", "lines": "x", "error": "", "elapsed_s": 0.1},
        {"outcome": "ok", "lines": ["x"] * 2001, "error": "", "elapsed_s": 0.1},
        {"outcome": "ok", "lines": [3], "error": "", "elapsed_s": 0.1},
        {"outcome": "ok", "lines": [], "error": "", "elapsed_s": -1.0},
        {"outcome": "ok", "lines": [], "error": "", "elapsed_s": float("nan")},
        {"outcome": "ok", "lines": [], "error": "", "elapsed_s": 0.1, "extra": 1},
    )
    for value in bad_replies:
        reply = printer_kind._terminal_reply_from(value)
        assert (reply.outcome, reply.error, reply.lines) == ("error", "terminal.error", [])
    for outcome in (["ok"], {"x": 1}):
        reply = printer_kind._terminal_reply_from({"outcome": outcome, "lines": [], "error": "",
                                                   "elapsed_s": 0})
        assert (reply.outcome, reply.error) == ("error", "terminal.error")
    with pytest.raises(ValueError):
        printer_kind._terminal_info_from({**good_info, "family": ["marlin"]})
    with pytest.raises(ValueError):
        printer_kind._terminal_info_from({**good_info, "transport": {"usb": True}})


def test_unknown_ref_terminal_notifications_keep_no_state():
    class FakeProcess:
        id = "fake"

    process = FakeProcess()
    for index in range(5000):
        printer_kind._route_terminal(process, "entry",
                                     {"ref": 999999, "direction": "sent", "text": str(index),
                                      "source": "manual", "command_id": "x", "stamp": 1.0})
    assert printer_kind._routes(process) == {}
    assert not hasattr(printer_kind, "_EARLY")
