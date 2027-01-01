"""Terminal service (ADR 0010 section 4, ported from the hub mixin with both reviews applied):
the chokepoint, per-line recheck, per-line rate limit, demo printers under the same rules, bounded 100 ms ext
batches, sent history only for lines that reached the wire, and the extension lifecycle through the
real ExtensionHost. Fake drivers only; no printer is involved."""

import asyncio
import time
from collections import deque

import pytest

from ampi.extensions.host import ExtensionContext
from ampi.extensions.terminal import service as terminal_service
from ampi.extensions.terminal.service import TERMINAL_KEYS, TerminalService
from ampi.hub import Hub
from ampi.hub.common import MONITOR_MESSAGES
from ampi.printers.base import NotSupported, PrinterDriver, TerminalInfo, TerminalReply


def _info(family="marlin", simulated=False):
    return TerminalInfo(family=family, transport="usb", keepalive=True, emergency_parser=True,
                        marlin_1x_line_number=False, multi_line=True, max_line_length=255,
                        max_reply_lines=100, simulated=simulated)


class Fake(PrinterDriver):
    """A terminal driver honouring the pinned contract: busy before any await, recheck after the
    (simulated) lock wait and before writing, manual sent/received entries through _terminal_emit."""

    def __init__(self, cfg, on_update):
        super().__init__(cfg, on_update)
        self.sent = []
        self._running = False
        self._quarantined = False
        self._stopped = False
        self.block = None            # Event waited on before recheck (lock wait)
        self.hold = None             # Event waited on after the sent entry, before the reply
        self.started = None          # set once a send is inside the driver
        self.sent_started = None     # set once the manual sent entry went out
        self.on_sent = None
        self.reply_none = False
        self.macros_raises = False
        self.macros_block = None     # Event waited on inside terminal_macros
        self.macros_started = None   # set once terminal_macros is entered
        self.macros_result = None
        self.stuck = False           # send_terminal swallows cancellation and stays pending
        self.terminal_waiting = False
        self._info = _info()
        self.state.kind = "marlin"
        self.state.online = True
        self.state.status = "standby"
        self.state.updated = time.time()

    async def run(self):
        await asyncio.Event().wait()

    async def pause(self): pass
    async def resume(self, guard=None): pass
    async def cancel(self): pass
    async def set_temperature(self, heater_id, target): pass
    async def set_fan(self, fan_id, speed): pass
    async def heaters_off(self): pass

    @property
    def terminal_quarantined(self):
        return self._quarantined

    @property
    def terminal_stopped(self):
        return self._stopped

    def terminal_info(self):
        return self._info

    def terminal_commands(self):
        return frozenset({"M105", "G28"})

    async def terminal_macros(self, max_age_s=60.0):
        if self.macros_started is not None:
            self.macros_started.set()
        if self.macros_block is not None:
            await self.macros_block.wait()
        if self.macros_raises:
            raise RuntimeError("macro list unavailable")
        return self.macros_result

    async def send_terminal(self, line, *, command_id, timeout=None, recheck=None):
        if self._running:
            return TerminalReply("busy", error="terminal.busy")
        self._running = True
        try:
            if self.stuck:
                if self.started is not None:
                    self.started.set()
                while self.stuck:
                    try:
                        await asyncio.sleep(0.05)
                    except asyncio.CancelledError:
                        continue
            if self.started is not None:
                self.started.set()
            if self.block is not None:
                await self.block.wait()
            # like the built-in emergency paths, an exact M112 may skip the recheck entirely
            if recheck is not None and not (getattr(self, "bypass_recheck_m112", False)
                                            and line.strip().upper() == "M112"):
                key = recheck()
                if key:
                    return TerminalReply("aborted", error=key)
            if self.reply_none:
                return None
            self.sent.append(line)
            self._terminal_emit("sent", line, "manual", command_id)
            if self.sent_started is not None:
                self.sent_started.set()
            if self.hold is not None:
                await self.hold.wait()
            self._terminal_emit("received", "ok", "manual", command_id)
            if self.on_sent is not None:
                self.on_sent(line)
            return TerminalReply("ok", lines=["ok"])
        finally:
            self._running = False


def make_service(tmp_path, pid="p1", driver=None):
    hub = Hub(tmp_path)
    driver = driver or Fake({"id": pid, "name": "Fake"}, lambda state: None)
    driver.state.id = pid
    hub.drivers[pid] = driver
    hub.states[pid] = driver.state
    ctx = ExtensionContext(hub, "terminal", hub.extensions)
    return hub, TerminalService(ctx), driver


async def wait_done(service, pid="p1"):
    while service._tasks.get(pid):
        await asyncio.gather(*list(service._tasks[pid]), return_exceptions=True)
        await asyncio.sleep(0)


def run(coro):
    return asyncio.run(coro)


def test_descriptor_allow_history_and_not_recorded_entry(tmp_path):
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        try:
            desc = service.terminal_descriptor("p1")
            assert desc["available"] is True and desc["family"] == "marlin" and desc["settings_backup"] is True
            assert desc["quick_buttons"]
            result = await service.send_terminal("p1", "M105")
            assert result["status"] == "accepted" and len(result["command_ids"]) == 1
            await wait_done(service)
            cid = result["command_ids"][0]
            assert driver.sent == ["M105"]
            assert service.terminal_command("p1", cid) == {
                "state": "done", "outcome": "ok", "lines": ["ok"], "error": ""}
            assert service.terminal_command("p1", "nope") is None
            assert service.history.recent_sents("p1")[0]["line"] == "M105"
            entries = service.terminal_entries("p1")
            texts = [e["text"] for e in entries["entries"]]
            assert texts[0] == "terminal.not_recorded"          # ring begins at extension start
            assert texts[1:] == ["M105", "ok"]
            assert entries["history"] == ["M105"]
            assert (await service.send_terminal("p1", "; just a comment"))["status"] == "done"
            assert driver.sent == ["M105"] and len(service.history.recent_sents("p1")) == 1
        finally:
            await service.stop()

    run(scenario())


def test_unavailable_and_unmapped_kind_refuse(tmp_path):
    _hub, service, driver = make_service(tmp_path)
    blind = Fake({"id": "p2", "name": "Blind"}, lambda state: None)
    blind._info = None
    blind.state.kind = "bambu"
    _hub.drivers["p2"] = blind
    _hub.states["p2"] = blind.state
    pluginish = Fake({"id": "p3", "name": "Plugin"}, lambda state: None)
    pluginish.state.kind = "someplugin"                          # descriptor claims marlin, kind does not map
    _hub.drivers["p3"] = pluginish
    _hub.states["p3"] = pluginish.state

    async def scenario():
        await service.start()
        try:
            assert service.terminal_descriptor("p2")["available"] is False
            refused = await service.send_terminal("p2", "M105")
            assert refused["status"] == "refused" and refused["error"] == "terminal.unavailable"
            verdict = service.classify_terminal("p3", "M105")
            assert verdict.level == "refuse" and verdict.reason_key == "safety.unknown_family"
            assert (await service.send_terminal("p3", "M105"))["status"] == "refused"
            assert blind.sent == [] and pluginish.sent == []
            assert service.terminal_descriptor("p3")["family"] == "unknown"
        finally:
            await service.stop()

    run(scenario())


def test_refuse_printing_confirm_and_stored_settings_tracking(tmp_path):
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        try:
            driver.state.status = "printing"
            assert (await service.send_terminal("p1", "M104 S200"))["status"] == "refused"
            driver.state.status = "paused"
            assert (await service.send_terminal("p1", "M201 X1000"))["status"] == "refused"   # ram_write
            assert driver.sent == [] and service.history.recent_sents("p1") == []
            driver.state.status = "standby"
            assert (await service.send_terminal("p1", "M500"))["status"] == "needs_confirm"
            assert (await service.send_terminal("p1", "M500", confirm=True))["status"] == "accepted"
            await wait_done(service)
            assert driver.sent == ["M500"]
            assert service._stored["p1"] is True                 # ok M500: stored settings now exist
        finally:
            await service.stop()

    run(scenario())


def test_batch_state_flip_aborts_rest_without_history_rows(tmp_path):
    """The recheck-aborted second line never reached the wire, so it gets no history row."""
    _hub, service, driver = make_service(tmp_path)

    def flip(line):
        if line == "M105":
            driver.state.status = "printing"
            driver.state.updated = time.time()

    driver.on_sent = flip

    async def scenario():
        await service.start()
        try:
            result = await service.send_terminal("p1", "M105\nM104 S200\nM106 S255")
            assert result["status"] == "accepted"
            await wait_done(service)
            outcomes = [service.terminal_command("p1", cid)["outcome"] for cid in result["command_ids"]]
            assert outcomes == ["ok", "aborted", "aborted"]
            assert driver.sent == ["M105"]                       # nothing after the flip was written
            assert [r["line"] for r in service.history.recent_sents("p1")] == ["M105"]
        finally:
            await service.stop()

    run(scenario())


def test_concurrent_client_gets_immediate_busy_and_m112_escapes(tmp_path):
    """The second client is refused at once (no command id, no history); the exact
    single-line M112 keeps its escape past the gate but still loses at the driver's own gate."""
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        try:
            driver.block = asyncio.Event()
            driver.started = asyncio.Event()
            first = await service.send_terminal("p1", "M105", client="a")
            await driver.started.wait()
            second = await service.send_terminal("p1", "M105", client="b")
            assert second["status"] == "busy" and "command_ids" not in second
            assert service.terminal_command("p1", first["command_ids"][0])["state"] == "queued"
            escape = await service.send_terminal("p1", "M112", client="b")
            assert escape["status"] == "accepted"                # exact-line escape past the hub gate
            driver.block.set()
            await wait_done(service)
            assert service.terminal_command("p1", first["command_ids"][0])["outcome"] == "ok"
            assert service.terminal_command("p1", escape["command_ids"][0])["outcome"] == "busy"
            assert driver.sent == ["M105"]                       # the busy loser wrote nothing
            assert [r["line"] for r in service.history.recent_sents("p1")] == ["M105"]
        finally:
            await service.stop()

    run(scenario())


def test_cancelled_before_first_step_ends_disconnected_without_history(tmp_path):
    """A send task cancelled before it ever runs still finalises its command as
    disconnected, and invents no sent-history row for a line that never reached the wire."""
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        try:
            driver.started = asyncio.Event()
            result = await service.send_terminal("p1", "M105")
            assert result["status"] == "accepted"
            await service.driver_removed("p1", driver)          # no await/step for the task in between
            await asyncio.sleep(0.05)
            record = service.terminal_command("p1", result["command_ids"][0])
            assert record == {"state": "done", "outcome": "disconnected", "lines": [],
                              "error": "terminal.disconnected"}
            assert driver.sent == [] and not driver.started.is_set()
            assert service.history.recent_sents("p1") == []
            assert driver.terminal_sink is None
        finally:
            await service.stop()

    run(scenario())


def test_driver_replaced_mid_batch_disconnects_without_invented_history(tmp_path):
    """Line 1 was written (manual sent entry) so its disconnected row is real history;
    line 2 never reached the wire and gets no row."""
    _hub, service, driver = make_service(tmp_path)
    replacement = Fake({"id": "p1", "name": "New"}, lambda state: None)

    async def scenario():
        await service.start()
        try:
            driver.hold = asyncio.Event()
            driver.sent_started = asyncio.Event()
            result = await service.send_terminal("p1", "M105\nM106 S255")
            await driver.sent_started.wait()
            _hub.drivers["p1"] = replacement
            _hub.states["p1"] = replacement.state
            await service.driver_removed("p1", driver)
            await service.driver_added("p1", replacement)
            await wait_done(service)
            await asyncio.sleep(0.05)
            outcomes = [service.terminal_command("p1", cid)["outcome"] for cid in result["command_ids"]]
            assert outcomes == ["disconnected", "disconnected"]
            assert [(r["line"], r["outcome"]) for r in service.history.recent_sents("p1")] == [
                ("M105", "disconnected")]
            assert driver.terminal_sink is None and replacement.terminal_sink is not None
            assert replacement.sent == []
        finally:
            await service.stop()

    run(scenario())


def test_quarantine_survives_a_sink_install(tmp_path):
    """Installing a sink never clears a driver's quarantine; only the driver clears it."""
    _hub, service, driver = make_service(tmp_path)
    driver._quarantined = True

    async def scenario():
        await service.start()                                   # installs the sink on this driver
        try:
            assert driver.terminal_sink is not None
            assert driver.terminal_quarantined is True          # untouched by the install
            await service.driver_added("p1", driver)            # and again, explicitly
            assert driver.terminal_quarantined is True
            refused = await service.send_terminal("p1", "M105")
            assert refused["status"] == "refused" and refused["error"] == "terminal.quarantined"
            assert driver.sent == []
        finally:
            await service.stop()

    run(scenario())


def test_rate_limit_counts_per_line_with_m112_exemption(tmp_path):
    """Ten sends a minute per client, counted per line -- a 6-line blob twice overflows."""
    _hub, service, driver = make_service(tmp_path)
    blob = "\n".join(["M105", "M114", "M119", "M105", "M114", "M119"])

    async def scenario():
        await service.start()
        try:
            assert (await service.send_terminal("p1", blob, client="c1"))["status"] == "accepted"
            await wait_done(service)
            limited = await service.send_terminal("p1", blob, client="c1")
            assert limited["status"] == "rate_limited" and limited["error"] == "terminal.rate_limited"
            assert (await service.send_terminal("p1", "M112", client="c1"))["status"] == "accepted"
            await wait_done(service)
            assert (await service.send_terminal("p1", blob, client="c2"))["status"] == "accepted"
            await wait_done(service)
            assert len(driver.sent) == 6 + 1 + 6
        finally:
            await service.stop()

    run(scenario())


def test_demo_printers_follow_the_real_rules(tmp_path):
    """Demo printers are classified like every other printer (owner decision of 2027-01-01): a refused line
    never reaches the simulated driver, a confirm line waits for the confirmation, an allowed line goes
    through normalised; only the replies are simulated, and only sent lines enter the history."""
    from ampi.printers.demo import DemoMarlinPrinter, DemoPrinter

    def instrument(demo, status):
        demo.sent = []

        async def fake_send(line, *, command_id, timeout=None, recheck=None):
            if recheck is not None:
                key = recheck()
                if key:
                    return TerminalReply("aborted", error=key)
            demo.sent.append(line)
            demo._terminal_emit("sent", line, "manual", command_id)
            demo._terminal_emit("received", "ok", "manual", command_id)
            return TerminalReply("ok", lines=["ok"])

        demo.send_terminal = fake_send
        demo.state.kind = "marlin"
        demo.state.online = True
        demo.state.status = status
        demo.state.updated = time.time()
        return demo

    _hub, service, _driver = make_service(tmp_path)
    printing = instrument(DemoPrinter({"id": "demo", "name": "Demo"}, lambda state: None), "printing")
    idle = instrument(DemoMarlinPrinter({"id": "demo-marlin", "name": "Marlin"}, lambda state: None), "standby")
    for pid, demo in (("demo", printing), ("demo-marlin", idle)):
        _hub.drivers[pid] = demo
        _hub.states[pid] = demo.state

    async def scenario():
        await service.start()
        try:
            for blob in ("M104 S200", "G28", "M500", "RUN_SHELL_COMMAND ECHO hi", 'M587 S"secret" P"password"',
                         "M28"):
                refused = await service.send_terminal("demo", blob)
                assert refused["status"] == "refused", blob
            assert printing.sent == []                          # nothing refused reaches the simulated driver
            assert (await service.send_terminal("demo", "m115 ; firmware"))["status"] == "accepted"
            await wait_done(service, "demo")
            assert printing.sent == ["M115"]                    # normalised, comment stripped
            assert (await service.send_terminal("demo-marlin", "M500"))["status"] == "needs_confirm"
            assert idle.sent == []
            assert (await service.send_terminal("demo-marlin", "M500", confirm=True))["status"] == "accepted"
            await wait_done(service, "demo-marlin")
            assert idle.sent == ["M500"]
            assert [r["line"] for r in service.history.recent_sents("demo")] == ["M115"]
        finally:
            await service.stop()

    run(scenario())


def test_m108_policy_mapping_uses_a_real_move_risk_action(tmp_path):
    """M108/M876 map to answer_prompt (MOVE risk in policy.py), so stale/locked data holds
    a waiting-job line back; with fresh data and a truly waiting firmware it goes."""
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        try:
            driver.state.status = "printing"
            assert (await service.send_terminal("p1", "M108"))["status"] == "refused"   # not waiting
            driver.terminal_waiting = True
            driver.state.updated = time.time() - 1000             # stale: the rule book holds it back
            assert (await service.send_terminal("p1", "M108"))["status"] == "refused"
            assert driver.sent == []
            driver.state.updated = time.time()
            assert (await service.send_terminal("p1", "M108"))["status"] == "accepted"
            await wait_done(service)
            assert driver.sent == ["M108"]
        finally:
            await service.stop()

    run(scenario())


def test_stop_removes_sinks_and_nothing_keeps_running(tmp_path):
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        assert driver.terminal_sink is not None
        assert service._flush_task is not None and not service._flush_task.done()
        flush_task = service._flush_task
        await service.send_terminal("p1", "M105")
        await wait_done(service)
        await service.stop()
        assert driver.terminal_sink is None
        assert flush_task.done()
        assert not service._tasks
        before = len(service._logs["p1"])
        driver._terminal_emit("received", "ok", "manual", "")     # no sink: nothing is recorded
        assert len(service._logs["p1"]) == before

    run(scenario())


def test_ext_messages_carry_key_terminal_and_never_reach_monitoring(tmp_path):
    _hub, service, driver = make_service(tmp_path)
    messages = []

    async def capture(message):
        messages.append(message)

    _hub.broadcast = capture          # ctx.broadcast wraps and calls hub.broadcast(message)

    async def scenario():
        await service.start()
        try:
            accepted = await service.send_terminal("p1", "M105", client="ws")
            await wait_done(service)
            await asyncio.sleep(0.35)                           # one 100 ms flush
            return accepted
        finally:
            await service.stop()

    accepted = run(scenario())
    assert "ext" not in MONITOR_MESSAGES and "terminal" not in MONITOR_MESSAGES
    wrapped = [m for m in messages if m.get("type") == "ext"]
    assert wrapped and all(m["key"] == "terminal" for m in wrapped)
    assert not Hub.visible(wrapped[0], "read")                  # monitoring pages never get it
    data = wrapped[-1]["data"]
    assert data["kind"] == "terminal" and data["printer_id"] == "p1"
    assert data["outcomes"] == {accepted["command_ids"][0]: "ok"}
    assert [e["text"] for e in data["entries"] if e["direction"] != "system"] == ["M105", "ok"]


def test_history_write_failure_never_strands_the_batch(tmp_path, monkeypatch):
    """A failing history write is logged, but every record settles and every outcome queues."""
    # The queue is read below: no 100 ms flush may send it off first (a slow Windows runner took longer than that).
    monkeypatch.setattr(terminal_service, "_BATCH_FLUSH_S", 3600)
    _hub, service, driver = make_service(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    service.history.add_sent = boom

    async def scenario():
        await service.start()
        try:
            result = await service.send_terminal("p1", "M105\nM106 S255")
            await wait_done(service)
            outcomes = [service.terminal_command("p1", cid) for cid in result["command_ids"]]
            assert [o["outcome"] for o in outcomes] == ["ok", "ok"]
            assert all(o["state"] == "done" for o in outcomes)
            pending = service._pending["p1"]["outcomes"]
            assert set(pending) == set(result["command_ids"])
        finally:
            await service.stop()

    run(scenario())


def test_macro_refresh_failure_keeps_last_list_and_logs(tmp_path):
    """A failed macro refresh keeps the cached list and writes a system entry."""
    _hub, service, driver = make_service(tmp_path)
    driver.state.kind = "klipper"
    service._caps_cache["p1"] = (frozenset({"M105"}), frozenset({"MYMACRO"}))
    driver.macros_raises = True

    async def scenario():
        await service.start()
        try:
            assert (await service.send_terminal("p1", "M105"))["status"] == "accepted"
            await wait_done(service)
            assert service._caps_cache["p1"][1] == frozenset({"MYMACRO"})   # last list kept
            texts = [e["text"] for e in service.terminal_entries("p1")["entries"]]
            assert "terminal.macros_unavailable" in texts
            assert "terminal.macros_unavailable" in TERMINAL_KEYS
        finally:
            await service.stop()

    run(scenario())


def test_driver_returning_none_is_an_error_not_ok(tmp_path):
    """A driver returning None from send_terminal is an error, never ok, no history."""
    _hub, service, driver = make_service(tmp_path)
    driver.reply_none = True

    async def scenario():
        await service.start()
        try:
            result = await service.send_terminal("p1", "M500", confirm=True)
            await wait_done(service)
            record = service.terminal_command("p1", result["command_ids"][0])
            assert record["outcome"] == "error" and record["error"] == "terminal.error"
            assert service.history.recent_sents("p1") == []
            assert "p1" not in service._stored
        finally:
            await service.stop()

    run(scenario())


def test_entries_since_filters_ampi_before_the_limit(tmp_path):
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        try:
            await service.send_terminal("p1", "M105")
            await wait_done(service)
            sent_seq = service._logs["p1"].entries[-2].seq
            driver._terminal_emit("received", "ok T:24", "ampi-poll")
            driver._terminal_emit("received", "ok T:25", "manual")
            page = service.terminal_entries("p1", since_seq=sent_seq + 1, include_ampi=False, limit=1)
            assert [e["text"] for e in page["entries"]] == ["ok T:25"]
        finally:
            await service.stop()

    run(scenario())


def test_driver_replacement_clears_caps_and_stored_flags(tmp_path):
    """A new driver generation does not inherit the old one's macro cache or the
    stored-settings flag earned on the old device."""
    _hub, service, driver = make_service(tmp_path)
    replacement = Fake({"id": "p1", "name": "New"}, lambda state: None)

    async def scenario():
        await service.start()
        try:
            service._caps_cache["p1"] = (frozenset({"M105"}), frozenset({"OLD"}))
            service._stored["p1"] = True
            _hub.drivers["p1"] = replacement
            await service.driver_removed("p1", driver)
            await service.driver_added("p1", replacement)
            assert "p1" not in service._caps_cache and "p1" not in service._stored
        finally:
            await service.stop()

    run(scenario())


def test_blocked_broadcast_bounds_pending_plus_inflight_and_flushes_in_order(tmp_path):
    """With a broadcast genuinely in flight (blocked after the swap), pending
    plus in-flight outcomes and entries stay bounded at 500 with one reserved truncation slot, and
    every emitted batch respects the bound."""
    hub, service, driver = make_service(tmp_path)
    entered = None
    release = None
    messages = []

    async def scenario():
        nonlocal entered, release
        entered, release = asyncio.Event(), asyncio.Event()

        async def capture(message):
            entered.set()
            await release.wait()
            messages.append(message)

        hub.broadcast = capture
        await service.start()
        try:
            driver._terminal_emit("received", "first", "manual", "")
            await asyncio.wait_for(entered.wait(), timeout=5)      # batch 1 is in flight, blocked
            for i in range(600):
                service._queue_outcome("p1", f"c{i}", "ok")
            for i in range(600):
                driver._terminal_emit("received", f"line{i}", "ampi-poll", "")
            pending = service._pending["p1"]
            total_outcomes = len(pending["outcomes"]) + len(pending["inflight_outcomes"])
            total_entries = len(pending["entries"]) + len(pending["inflight_entries"])
            assert total_outcomes <= 500 and total_entries <= 500
            texts = [e["text"] for e in pending["entries"] + pending["inflight_entries"]]
            assert texts.count("terminal.reply_truncated") == 1
            release.set()
            deadline = time.monotonic() + 5
            while len(messages) < 2 and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert len(messages) >= 2
        finally:
            await service.stop()

    run(scenario())
    for message in messages:
        data = message["data"]
        assert len(data["entries"]) <= 500 and len(data["outcomes"]) <= 500


def test_command_registry_is_bounded_and_running_records_survive_pruning(tmp_path):
    _hub, service, _driver = make_service(tmp_path)
    for i in range(505):
        service._commands[f"done{i}"] = {"printer_id": "p1", "state": "done", "outcome": "ok",
                                         "lines": [], "error": ""}
    service._commands["live"] = {"printer_id": "p1", "state": "queued", "outcome": "", "lines": [], "error": ""}
    service._prune_commands()
    assert len(service._commands) == 501
    assert "live" in service._commands and "done0" not in service._commands


def test_extension_lifecycle_through_the_real_host(tmp_path):
    """Start/stop through ExtensionHost (the tests/test_extensions.py way): a fresh service per
    start, sinks installed then removed, the not-recorded entry first in each new ring."""
    hub = Hub(tmp_path)
    hub.config.data["server"].update(access_token="full-token", read_token="read-token")
    hub.config.data["printers"] = [{"id": "u1", "name": "U1", "type": "demo", "enabled": True}]

    async def scenario():
        await hub.set_plugin("extension.terminal", enabled=True)
        record = hub.extensions.get("terminal")
        page = record.instance.page()
        assert record is not None and page is not None and page.tab_id == "terminal" and len(record.routes) == 8
        first_service = record.instance.service
        driver = hub.drivers["u1"]
        assert driver.terminal_sink is not None
        ring = first_service._logs["u1"]
        assert ring.entries and ring.entries[0].text == "terminal.not_recorded"
        await hub.set_plugin("extension.terminal", enabled=False)
        assert hub.extensions.get("terminal") is None
        assert driver.terminal_sink is None                     # nothing stays installed while off
        await hub.set_plugin("extension.terminal", enabled=True)
        record = hub.extensions.get("terminal")
        assert record is not None and record.instance.service is not first_service
        ring = record.instance.service._logs["u1"]
        assert ring.entries and ring.entries[0].text == "terminal.not_recorded"
        await hub.set_plugin("extension.terminal", enabled=False)
        await hub.stop()

    run(scenario())


def test_not_supported_driver_reply_is_an_error_without_history(tmp_path):
    _hub, service, driver = make_service(tmp_path)

    async def broken(line, *, command_id, timeout=None, recheck=None):
        raise NotSupported("no terminal")

    driver.send_terminal = broken

    async def scenario():
        await service.start()
        try:
            result = await service.send_terminal("p1", "M105")
            await wait_done(service)
            record = service.terminal_command("p1", result["command_ids"][0])
            assert record["outcome"] == "error" and record["error"] == "terminal.unavailable"
            assert service.history.recent_sents("p1") == []
        finally:
            await service.stop()

    run(scenario())


def test_recheck_family_change_aborts_and_raising_waiting_flag_is_guarded(tmp_path):
    """A kind/family change mid-batch aborts at recheck with terminal.state_changed,
    and a terminal_waiting property that raises reads as not waiting instead of escaping into the driver."""
    _hub, service, driver = make_service(tmp_path)

    class RaisingWaiting(Fake):
        @property
        def terminal_waiting(self):
            raise RuntimeError("boom")

        @terminal_waiting.setter
        def terminal_waiting(self, value):
            pass

    raiser = RaisingWaiting({"id": "p2", "name": "Raiser"}, lambda state: None)
    _hub.drivers["p2"] = raiser
    _hub.states["p2"] = raiser.state

    def flip_kind(line):
        if line == "M105":
            driver.state.kind = "klipper"

    driver.on_sent = flip_kind

    async def scenario():
        await service.start()
        try:
            refused = await service.send_terminal("p2", "M108")
            assert refused["status"] == "refused" and refused["error"] == "safety.continues_waiting_job"
            result = await service.send_terminal("p1", "M105\nM106 S255")
            await wait_done(service)
            outcomes = [service.terminal_command("p1", cid)["outcome"] for cid in result["command_ids"]]
            assert outcomes == ["ok", "aborted"]
            assert service.terminal_command("p1", result["command_ids"][1])["error"] == (
                "terminal.state_changed")
            assert [r["line"] for r in service.history.recent_sents("p1")] == ["M105"]
        finally:
            await service.stop()

    run(scenario())


def test_late_removal_of_old_driver_spared_the_new_drivers_command(tmp_path):
    """Self-review round 1: finalisation on driver_removed is scoped to that driver; a late removal
    of the old generation must not disconnect a command running on the replacement."""
    _hub, service, old = make_service(tmp_path)
    new = Fake({"id": "p1", "name": "New"}, lambda state: None)

    async def scenario():
        await service.start()
        try:
            _hub.drivers["p1"] = new
            await service.driver_added("p1", new)
            new.block = asyncio.Event()
            new.started = asyncio.Event()
            accepted = await service.send_terminal("p1", "M105")
            await new.started.wait()
            await service.driver_removed("p1", old)             # late, against the old generation
            record = service.terminal_command("p1", accepted["command_ids"][0])
            assert record["state"] == "queued" and record["outcome"] == ""
            new.block.set()
            await wait_done(service)
            assert service.terminal_command("p1", accepted["command_ids"][0])["outcome"] == "ok"
        finally:
            await service.stop()

    run(scenario())


def test_stopped_service_accepts_no_send_and_installs_no_sink(tmp_path):
    """Self-review round 2: after stop(), a direct send is refused without starting a task and a
    late driver_added installs no sink -- nothing runs while the extension is off, also for a
    caller still holding the dropped service object."""
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        await service.stop()
        refused = await service.send_terminal("p1", "M105")
        assert refused["status"] == "refused" and refused["error"] == "terminal.unavailable"
        assert "command_ids" not in refused and driver.sent == []
        assert not service._tasks and not service._gate
        await service.driver_added("p1", driver)
        assert driver.terminal_sink is None

    run(scenario())


def _start_through_host(hub):
    from ampi import plugins

    plugins.REGISTRY.configure({"extension.terminal": {"enabled": True}})
    plugin = plugins.REGISTRY.get("extension.terminal")
    assert plugin is not None
    return hub.extensions._start(plugin)


def test_pending_send_in_blocked_macros_never_reaches_replaced_driver(tmp_path):
    """A send suspended in the capability refresh when its driver is replaced
    must never call the old driver's send. An exact M112 skips the refresh (see the M112 test below)."""
    for blob in ("M105",):
        _hub, service, old = make_service(tmp_path)
        new = Fake({"id": "p1", "name": "New"}, lambda state: None)
        old.macros_block = asyncio.Event()
        old.macros_started = asyncio.Event()
        old.bypass_recheck_m112 = True

        async def scenario():
            await service.start()
            try:
                task = asyncio.create_task(service.send_terminal("p1", blob))
                await asyncio.wait_for(old.macros_started.wait(), timeout=5)
                _hub.drivers["p1"] = new
                await service.driver_removed("p1", old)
                await service.driver_added("p1", new)
                old.macros_block.set()
                result = await asyncio.gather(task, return_exceptions=True)
                outcome = result[0]
                # only the refresh is cancelled, never the caller: it gets a clean refusal
                assert isinstance(outcome, dict) and outcome["status"] == "refused" \
                    and outcome["error"] == "terminal.disconnected", outcome
                assert old.sent == []
                assert service.history.recent_sents("p1") == []
            finally:
                await service.stop()

        run(scenario())


def test_pending_send_in_blocked_macros_never_reaches_printer_after_host_stop(tmp_path):
    """Through the real host: stop while the refresh is blocked, release the fetch,
    and the old driver is never called."""
    for blob in ("M105",):
        hub, _service, old = make_service(tmp_path)
        old.macros_block = asyncio.Event()
        old.macros_started = asyncio.Event()
        old.bypass_recheck_m112 = True

        async def scenario():
            await _start_through_host(hub)
            record = hub.extensions.get("terminal")
            assert record is not None
            service = record.instance.service
            task = asyncio.create_task(service.send_terminal("p1", blob))
            await asyncio.wait_for(old.macros_started.wait(), timeout=5)
            await hub.extensions._stop("terminal")
            old.macros_block.set()
            result = await asyncio.gather(task, return_exceptions=True)
            outcome = result[0]
            assert isinstance(outcome, dict) and outcome["status"] == "refused" \
                and outcome["error"] == "terminal.disconnected", outcome
            assert old.sent == []
            assert old.terminal_sink is None

        run(scenario())


def test_exactly_one_flush_loop_after_host_start(tmp_path):
    """A normal host start (sink install queues the start entry) must not spawn a
    second flush loop beside the one _ensure_flush already created."""
    hub, _service, _driver = make_service(tmp_path)

    async def scenario():
        await _start_through_host(hub)
        try:
            loops = [t for t in asyncio.all_tasks()
                     if t.get_coro() is not None and t.get_coro().__qualname__.endswith("_flush_loop")]
            assert len(loops) == 1
        finally:
            await hub.extensions._stop("terminal")

    run(scenario())


def test_escape_ordering_m112_first_then_m105_busy_and_reverse(tmp_path):
    """An escape on a free gate takes the gate (a following ordinary send is
    busy); an escape over an occupied gate still proceeds (and loses at the driver's own gate)."""
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        try:
            driver.block, driver.started = asyncio.Event(), asyncio.Event()
            first = await service.send_terminal("p1", "M112")
            assert first["status"] == "accepted"
            await driver.started.wait()
            second = await service.send_terminal("p1", "M105")
            assert second["status"] == "busy" and "command_ids" not in second
            driver.block.set()
            await wait_done(service)
            driver.block, driver.started = asyncio.Event(), asyncio.Event()
            third = await service.send_terminal("p1", "M105")
            await driver.started.wait()
            fourth = await service.send_terminal("p1", "M112")
            assert fourth["status"] == "accepted"
            driver.block.set()
            await wait_done(service)
            assert service.terminal_command("p1", fourth["command_ids"][0])["outcome"] == "busy"
            assert driver.sent == ["M112", "M105"]
        finally:
            await service.stop()

    run(scenario())


def test_ten_m112_while_one_blocked_coalesce_to_one_task_and_record(tmp_path):
    """At most one escape in flight per printer; repeated exact M112 coalesces onto
    the in-flight command id -- one task, one record, one write."""
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        try:
            driver.block, driver.started = asyncio.Event(), asyncio.Event()
            first = await service.send_terminal("p1", "M112")
            await driver.started.wait()
            results = [first] + [await service.send_terminal("p1", "M112") for _ in range(9)]
            cids = {r["command_ids"][0] for r in results}
            assert len(cids) == 1 and all(r["status"] == "accepted" for r in results)
            assert all(r.get("coalesced") for r in results[1:])
            assert len(service._tasks["p1"]) == 1
            records = [r for r in service._commands.values() if r["printer_id"] == "p1"]
            assert len(records) == 1
            driver.block.set()
            await wait_done(service)
            assert driver.sent == ["M112"]
        finally:
            await service.stop()

    run(scenario())


def test_old_generation_refresh_never_writes_caps_cache(tmp_path):
    """A blocked refresh of the old driver finishing after replacement must not
    repopulate the caps cache (its macros must not influence the new driver's verdict)."""
    _hub, service, old = make_service(tmp_path)
    old.state.kind = "klipper"
    old.macros_block = asyncio.Event()
    old.macros_started = asyncio.Event()
    old.macros_result = frozenset({"M104"})
    new = Fake({"id": "p1", "name": "New"}, lambda state: None)
    new.state.kind = "klipper"
    new.macros_result = None

    async def scenario():
        await service.start()
        try:
            task = asyncio.create_task(service._context("p1", old))
            await asyncio.wait_for(old.macros_started.wait(), timeout=5)
            _hub.drivers["p1"] = new
            await service.driver_removed("p1", old)
            await service.driver_added("p1", new)
            old.macros_block.set()
            await asyncio.wait_for(task, timeout=5)
            cached = service._caps_cache.get("p1", (None, None))
            assert "M104" not in (cached[1] or frozenset())
            verdict = service.classify_terminal("p1", "M104 S200")
            assert verdict.klass == "heat"
        finally:
            await service.stop()

    run(scenario())


def test_demo_reclassification_rejects_classifier_bad_characters(tmp_path):
    """The demo force path splits on CR/LF only and rejects what the classifier
    rejects -- vertical tab and U+2028 must refuse even for an exact demo class."""
    from ampi.printers.demo import DemoPrinter

    _hub, service, _driver = make_service(tmp_path)
    demo = DemoPrinter({"id": "demo", "name": "Demo"}, lambda state: None)
    demo.sent = []

    async def fake_send(line, *, command_id, timeout=None, recheck=None):
        demo.sent.append(line)
        demo._terminal_emit("sent", line, "manual", command_id)
        return TerminalReply("ok", lines=["ok"])

    demo.send_terminal = fake_send
    demo.state.kind = "marlin"
    demo.state.online = True
    demo.state.status = "printing"
    demo.state.updated = time.time()
    _hub.drivers["demo"] = demo
    _hub.states["demo"] = demo.state

    async def scenario():
        await service.start()
        try:
            for blob in ("M105\vM104 S200", "M105\u2028M104 S200"):
                refused = await service.send_terminal("demo", blob)
                assert refused["status"] == "refused", repr(blob)
            assert demo.sent == []
        finally:
            await service.stop()

    run(scenario())


def test_stop_through_host_is_bounded_when_driver_swallows_cancellation(tmp_path):
    """A driver task that suppresses cancellation must not hang switch-off; stop
    returns within the host budget, sinks are removed and records are settled."""
    hub, _service, driver = make_service(tmp_path)
    driver.stuck = True
    driver.started = asyncio.Event()

    async def scenario():
        await _start_through_host(hub)
        record = hub.extensions.get("terminal")
        service = record.instance.service
        accepted = await service.send_terminal("p1", "M105")
        await asyncio.wait_for(driver.started.wait(), timeout=5)
        started = time.monotonic()
        try:
            await asyncio.wait_for(hub.extensions._stop("terminal"), timeout=20)
            assert time.monotonic() - started < 20
            assert driver.terminal_sink is None
            settled = service.terminal_command("p1", accepted["command_ids"][0])
            assert settled["state"] == "done" and settled["outcome"] == "disconnected"
        finally:
            driver.stuck = False          # let the suppressed task end so the loop can close

    run(scenario())


def test_late_driver_removed_keeps_replacement_caps_and_stored(tmp_path):
    """A late duplicate removal of the old generation must not wipe the
    replacement's caps cache or stored-settings flag."""
    _hub, service, old = make_service(tmp_path)
    new = Fake({"id": "p1", "name": "New"}, lambda state: None)

    async def scenario():
        await service.start()
        try:
            _hub.drivers["p1"] = new
            await service.driver_added("p1", new)
            service._caps_cache["p1"] = (frozenset({"M105"}), frozenset({"NEWMACRO"}))
            service._stored["p1"] = True
            await service.driver_removed("p1", old)
            assert service._stored["p1"] is True
            assert service._caps_cache["p1"][1] == frozenset({"NEWMACRO"})
            assert new.terminal_sink is not None
        finally:
            await service.stop()

    run(scenario())


def test_written_evidence_only_for_known_ids_and_always_discarded(tmp_path):
    """Manual sent entries for unknown command ids are not recorded, and
    _finish_record's early-return path still discards wire evidence."""
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        try:
            driver._terminal_emit("sent", "M105", "manual", "no-such-command")
            assert "no-such-command" not in service._written
            result = await service.send_terminal("p1", "M105")
            await wait_done(service)
            cid = result["command_ids"][0]
            service._written.add(cid)
            assert service._finish_record("p1", cid, "M105", "ok") is False
            assert cid not in service._written
        finally:
            await service.stop()

    run(scenario())


def test_never_started_task_finalises_without_any_hook(tmp_path):
    """Cancelling the registered send task before its first step -- with no
    driver_removed/stop hook involved -- ends it disconnected, writes no history, releases the gate.
    This isolates the done-callback path from synchronous removal finalisation."""
    _hub, service, driver = make_service(tmp_path)

    async def scenario():
        await service.start()
        try:
            result = await service.send_terminal("p1", "M105")
            task = next(iter(service._tasks["p1"]))
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(0)
            record = service.terminal_command("p1", result["command_ids"][0])
            assert record["state"] == "done" and record["outcome"] == "disconnected"
            assert driver.sent == [] and service.history.recent_sents("p1") == []
            assert "p1" not in service._gate
        finally:
            await service.stop()

    run(scenario())


def test_exact_m112_never_waits_for_a_blocked_macro_refresh(tmp_path):
    """An emergency stop must not wait for the macro list (a stale list means an HTTP fetch of up to the
    driver's time-out). It is accepted and written while the refresh hangs; a second M112 coalesces onto
    its recorded command. Replaced while it waits for the driver slot, it never writes to the old driver."""
    _hub, service, old = make_service(tmp_path)
    old.macros_block, old.macros_started = asyncio.Event(), asyncio.Event()     # never released
    old.bypass_recheck_m112 = True

    async def scenario():
        await service.start()
        try:
            first = await asyncio.wait_for(service.send_terminal("p1", "M112"), timeout=5)
            assert first["status"] == "accepted"
            await asyncio.wait_for(wait_done(service), timeout=5)
            assert old.sent == ["M112"] and not old.macros_started.is_set()
            assert service.terminal_command("p1", first["command_ids"][0])["outcome"] == "ok"

            old.block, old.started = asyncio.Event(), asyncio.Event()
            second = await service.send_terminal("p1", "M112", client="c2")
            await asyncio.wait_for(old.started.wait(), timeout=5)
            third = await service.send_terminal("p1", "M112", client="c3")
            assert third.get("coalesced") and third["command_id"] == second["command_id"]
            new = Fake({"id": "p1", "name": "New"}, lambda state: None)
            _hub.drivers["p1"] = new
            await service.driver_removed("p1", old)
            await service.driver_added("p1", new)
            old.block.set()
            await asyncio.wait_for(wait_done(service), timeout=5)
            assert old.sent == ["M112"] and new.sent == []
            record = service.terminal_command("p1", second["command_id"])
            assert record["outcome"] == "disconnected", record
        finally:
            await service.stop()

    run(scenario())


def test_rate_window_keeps_no_deque_for_an_idle_client(tmp_path):
    """Expired stamps leave no per-client deque behind, also when the send
    that pruned them is rate-limited; an accepted send keeps only its own fresh stamps."""
    _hub, service, _driver = make_service(tmp_path)
    blob = "\n".join(["M105"] * 6)

    async def scenario():
        await service.start()
        try:
            assert (await service.send_terminal("p1", blob, client="c1"))["status"] == "accepted"
            await wait_done(service)
            assert len(service._rate["c1"]) == 6
            service._rate["c1"] = deque([time.monotonic() - 120.0] * 6)          # an idle client
            too_many = "\n".join(["M105"] * 11)
            limited = await service.send_terminal("p1", too_many, client="c1")
            assert limited["status"] == "rate_limited" and "c1" not in service._rate
            service._rate["c1"] = deque([time.monotonic() - 120.0] * 6)
            assert (await service.send_terminal("p1", blob, client="c1"))["status"] == "accepted"
            await wait_done(service)
            assert len(service._rate["c1"]) == 6
        finally:
            await service.stop()

    run(scenario())


def test_cancelling_the_caller_during_the_refresh_still_cancels_the_caller(tmp_path):
    """The refresh task is the caller's child: cancelling the caller (a client gone away) cancels both
    and propagates; the gate and the pending entry are released, and nothing reaches the driver."""
    _hub, service, driver = make_service(tmp_path)
    driver.macros_block, driver.macros_started = asyncio.Event(), asyncio.Event()

    async def scenario():
        await service.start()
        try:
            task = asyncio.create_task(service.send_terminal("p1", "M105"))
            await asyncio.wait_for(driver.macros_started.wait(), timeout=5)
            task.cancel()
            result = await asyncio.gather(task, return_exceptions=True)
            assert isinstance(result[0], asyncio.CancelledError), result
            assert "p1" not in service._gate and not service._pending_sends
            assert driver.sent == []
            driver.macros_block.set()
            assert (await service.send_terminal("p1", "M105"))["status"] == "accepted"
            await wait_done(service)
            assert driver.sent == ["M105"]
        finally:
            await service.stop()

    run(scenario())
