"""Marlin terminal (ADR 0010 steps 6-7): marlin_terminal logic and marlin.py wiring,
against the bench-faithful fake. D1/D2/D4/D5/D17/D21/X14/X22/X27/X38."""

import asyncio
import time

import pytest

from ampi import i18n, marlin_protocol as mp, usb
from ampi.printers import marlin_terminal as mterm
from tests.fake_marlin import FakeMarlin, OLD_MINTEMP_BLOCK
from tests.terminal_recorder import record
from tests.test_marlin_driver import FakeClock, advance_both, connect, make_driver, quiesce, settle


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


@pytest.fixture(autouse=True)
def free_port(monkeypatch):
    monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "free")


async def _connected(fake=None, clock=None):
    fake = fake or FakeMarlin()
    clock = clock or FakeClock()
    driver = make_driver(fake, clock=clock)
    record(driver)
    assert await connect(driver, clock)
    await quiesce(driver, stop_poller=True)
    return driver, fake, clock


async def until(predicate, desc="condition", timeout=10.0):
    """Poll `predicate` every 10 ms of real time until it holds (reader-thread
    delivery has no fixed settle count that is safe under load). Fails loudly."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"timed out after {timeout}s waiting for {desc}")


async def advance_past_lost_reply(fake, clock, task, started, desc, seconds=15.0):
    """Move both clocks past a lost reply's 10 s window once `started()` says the window runs, then wait (bounded)
    for the send to end. The window counts from the last line read, and the driver checks it only when the fake
    clock moves: a fixed 15 s that began before the reader had handed those lines over (a loaded runner) ended
    inside the window, nothing moved the clock again, and the test hung until the job's time limit (GitHub
    windows-latest, Python 3.11)."""
    await until(started, desc)
    await advance_both(fake, clock, seconds)
    await until(task.done, "the send to time out")


def _swallow_write(fake, needle: bytes):
    """Wrap fake.write so lines containing `needle` are recorded but never delivered
    to the fake board (the driver-side exchange can then be driven line by line)."""
    orig = fake.write
    def wrapper(data):
        if needle in bytes(data):
            fake.received.append(data.decode("ascii", "replace").strip())
            return len(bytes(data))
        return orig(data)
    fake.write = wrapper
    return orig


# --- timeout table (D4) and validate (X14/X27) --------------------------------


def test_timeout_table_rows():
    assert mterm.deadline_overrides("M105") == {
        "inactivity_timeout_s": 10.0, "absolute_deadline_s": 60.0, "long_cap_s": 1200.0}
    assert mterm.deadline_overrides("G28", keepalive=True) == {
        "inactivity_timeout_s": 10.0, "absolute_deadline_s": 600.0, "long_cap_s": 1200.0}
    assert mterm.deadline_overrides("M109 S200", keepalive=None)["inactivity_timeout_s"] == 1800.0
    assert mterm.deadline_overrides("M109 S200", keepalive=True)["inactivity_timeout_s"] == 10.0
    assert mterm.deadline_overrides("M303", keepalive=None)["absolute_deadline_s"] == 1800.0
    assert mterm.deadline_overrides("G28", keepalive=None) == {
        "inactivity_timeout_s": 600.0, "absolute_deadline_s": 900.0, "long_cap_s": 900.0}
    assert mterm.deadline_overrides("G29", keepalive=None)["long_cap_s"] == 900.0
    assert mterm.deadline_overrides("M600", keepalive=True)["long_cap_s"] == 1200.0
    assert mterm.deadline_overrides("G4 P60000")["inactivity_timeout_s"] == 90.0
    assert mterm.deadline_overrides("G4 S3")["absolute_deadline_s"] == 60.0
    assert mterm.deadline_overrides("M109 S200")["long_cap_s"] == 1800.0
    assert mterm.deadline_overrides("M303")["long_cap_s"] == 1800.0
    assert mterm.deadline_overrides("M0")["long_cap_s"] == 3600.0
    assert mterm.deadline_overrides("M108")["long_cap_s"] == 1200.0


def test_validate_last_defence():
    from ampi.printers.base import TerminalInfo
    info_unknown = TerminalInfo("marlin", "usb", None, None, None, True, 255, 500)
    assert mterm.validate("M105", info_unknown) == ""
    assert mterm.validate("M105 ; NOTE", info_unknown) == "terminal.invalid_line"  # capital N, 1.x unknown (X14)
    info_2x = TerminalInfo("marlin", "usb", None, True, False, True, 255, 500)
    assert mterm.validate("M105 ; NOTE", info_2x) == ""
    assert mterm.validate("N42 G28", info_2x) == "terminal.invalid_line"
    assert mterm.validate("n42 g28", info_2x) == "terminal.invalid_line"
    assert mterm.validate("M105*12", info_2x) == "terminal.invalid_line"
    assert mterm.validate("Mé105", info_2x) == "terminal.invalid_line"  # non-ASCII
    assert mterm.validate("M118 " + "x" * 300, info_2x) == "terminal.invalid_line"  # X27 raw length
    assert mterm.validate("", info_2x) == "terminal.invalid_line"
    assert mterm.validate("M105\nM105", info_2x) == "terminal.invalid_line"  # ONE line only
    assert set(mterm.TERMINAL_KEYS) >= {"terminal.busy", "terminal.quarantined"}


def test_waiting_and_read_tokens():
    assert mterm.is_waiting_token("M0") and mterm.is_waiting_token("M43 W")
    assert not mterm.is_waiting_token("M43") and not mterm.is_waiting_token("M108")
    assert mterm.is_read_line("M105") and mterm.is_read_line("M27") and not mterm.is_read_line("M104 S200")
    assert mterm.expect_extra_ok("M999") and not mterm.expect_extra_ok("M105")
# --- driver-level sends --------------------------------------------------------


def test_grouping_m503_and_send_log_sources():
    async def scenario():
        driver, fake, clock = await _connected()
        reply = await driver.send_terminal("M503", command_id="c1")
        assert reply.outcome == "ok" and len(reply.lines) > 10
        sent = [e for e in driver.terminal_sink.recent(50) if e.direction == "sent" and e.text == "M503"]
        assert sent and sent[-1].source == "manual" and sent[-1].command_id == "c1"
        got = [e for e in driver.terminal_sink.recent(50) if e.command_id == "c1" and e.direction == "received"]
        assert got and all(e.source == "manual" for e in got)
        await driver.close()
    asyncio.run(scenario())


def test_two_direct_calls_second_is_immediate_busy_d5():
    async def scenario():
        driver, fake, clock = await _connected()
        task = asyncio.create_task(driver.send_terminal("G4 P60000", command_id="long"))
        await until(lambda: driver._pending is not None, "G4 pending")
        reply = await driver.send_terminal("M105", command_id="second")
        assert (reply.outcome, reply.error) == ("busy", "terminal.busy")  # at once, before any await
        assert not task.done()
        await advance_both(fake, clock, 65.0)
        assert (await task).outcome == "ok"
        await driver.close()
    asyncio.run(scenario())


def test_recheck_aborts_before_write_after_slot_held():
    async def scenario():
        driver, fake, clock = await _connected()
        before = list(fake.received)
        reply = await driver.send_terminal("M500", command_id="r1", recheck=lambda: "safety.locked_or_stale")
        assert (reply.outcome, reply.error) == ("aborted", "safety.locked_or_stale")
        assert "M500" not in fake.received[len(before):]
        assert driver._sm.state == mp.IDLE
        await driver.close()
    asyncio.run(scenario())


def test_long_g28_no_caps_silent_row_and_g4_dwell():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, busy_interval_s=0)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        # G4 S3 on the silent 1.x board completes despite >10 s fake silence would kill defaults:
        # here the dwell itself is 3 s; the row gives it 60 s.
        task = asyncio.create_task(driver.send_terminal("G4 S3", command_id="g4"))
        # The fake's dwell counts from the moment G4 reaches it: move the clocks only then (a send that began
        # late wrote G4 after a fixed 4 s had passed, and the fake never answered: the test hung).
        await until(lambda: "G4 S3" in fake.received, "G4 written")
        await advance_both(fake, clock, 4.0)
        await until(task.done, "G4 ok")
        reply = await task
        assert reply.outcome == "ok"
        await driver.close()
    asyncio.run(scenario())
def test_m999_double_ok_poll_cannot_slip_between_d1_x38():
    async def scenario():
        driver, fake, clock = await _connected()
        reply_task = asyncio.create_task(driver.send_terminal("M999", command_id="m999"))
        await advance_both(fake, clock, 2.0)
        reply = await reply_task
        assert reply.outcome == "ok" and "Resend: 1" in reply.lines
        await until(lambda: driver._sm.state == mp.IDLE, "drain done")
        follow = await driver.send_terminal("M105", command_id="after")
        assert follow.outcome == "ok" and any("T:" in line for line in follow.lines)
        await driver.close()
    asyncio.run(scenario())


def test_m0_wait_then_priority_m108_two_ok():
    async def scenario():
        driver, fake, clock = await _connected()
        task = asyncio.create_task(driver.send_terminal("M0 Continue?", command_id="wait"))
        await until(lambda: driver.terminal_waiting, "M0 waiting")
        assert fake.waiting
        release = await driver.send_terminal("M108", command_id="rel")
        assert release.outcome == "ok" and release.lines == []
        await advance_both(fake, clock, 2.0)
        await until(lambda: task.done(), "M0 task")
        assert (await task).outcome == "ok"
        assert driver._sm.state == mp.IDLE
        await driver.close()
    asyncio.run(scenario())


def test_typed_m112_with_parser_is_not_confirmed_x22():
    async def scenario():
        driver, fake, clock = await _connected()
        reply = await driver.send_terminal("M112", command_id="emg")
        assert reply.outcome == "not_confirmed" and reply.error == "safety.emergency_unconfirmed"
        assert fake.halted
        await driver.close()
    asyncio.run(scenario())


def test_typed_m112_caps_less_1x_answers_ok_but_unconfirmed():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        reply = await driver.send_terminal("M112", command_id="emg1")
        assert reply.outcome == "not_confirmed" and reply.error == "safety.emergency_unconfirmed"
        assert not fake.halted          # 1.0 M112 answered ok only, no halt (bench)
        await driver.close()
    asyncio.run(scenario())
def test_validation_rejections_never_reach_the_wire_x14_x27():
    async def scenario():
        driver, fake, clock = await _connected()
        before = list(fake.received)
        for line in ("N5 M105", "M105*7", "M118 " + "y" * 300):
            reply = await driver.send_terminal(line, command_id="bad")
            assert reply.outcome == "error" and reply.error == "terminal.invalid_line", line
        assert fake.received[len(before):] == []
        await driver.close()
    asyncio.run(scenario())


def test_lost_reply_quarantines_and_closes_port():
    async def scenario():
        driver, fake, clock = await _connected()
        fake.drop_next_ok()
        task = asyncio.create_task(driver.send_terminal("M105", command_id="lost"))
        await advance_past_lost_reply(fake, clock, task, lambda: driver._pending is not None, "M105 written")
        reply = await task
        assert (reply.outcome, reply.error) == ("timeout", "terminal.timeout")
        assert driver.terminal_quarantined
        again = await driver.send_terminal("M105", command_id="again")
        assert (again.outcome, again.error) == ("busy", "terminal.quarantined")
        await driver.close()
    asyncio.run(scenario())


def test_manual_m27_applies_report_d17():
    async def scenario():
        driver, fake, clock = await _connected()
        fake.start_print_at_board()
        reply = await driver.send_terminal("M27", command_id="m27")
        assert reply.outcome == "ok"
        assert driver.state.status == "printing"
        await driver.close()
    asyncio.run(scenario())


def test_queued_behind_sd_dwell_d21_m105_waits_for_dwell_end():
    async def scenario():
        driver, fake, clock = await _connected()
        fake.begin_sd_dwell(20.0)
        task = asyncio.create_task(driver.send_terminal("M105", command_id="q"))
        await until(lambda: fake.received and fake.received[-1] == "M105", "M105 written")
     # written (queued at the board), not yet answered
        assert not task.done()                  # display state would be queued, not running-ok
        fake.advance(21.0)                      # dwell ends; the queued M105 answers at the board
        await until(lambda: task.done(), "queued M105 answered")
        await clock.advance(2.0)
        reply = await task
        assert reply.outcome == "ok"
        await driver.close()
    asyncio.run(scenario())
# --- step 7 wiring ----------------------------------------------------------------


def test_descriptor_before_and_after_m115_and_caps_less():
    async def scenario():
        clock = FakeClock()
        driver = make_driver(FakeMarlin(), clock=clock)
        info = driver.terminal_info()
        assert info.family == "marlin" and info.keepalive is None
        assert info.marlin_1x_line_number is None      # caps {} unknown => 1.x treatment, no inference
        assert info.emergency_parser is None
        assert await connect(driver, clock)
        info = driver.terminal_info()
        assert info.emergency_parser is True           # Cap:EMERGENCY_PARSER:1
        assert info.keepalive is None                  # still unknown: never inferred from non-empty caps (D4)
        assert info.marlin_1x_line_number is False
        await driver.close()
        fake = FakeMarlin(firmware_1x=True)
        clock2 = FakeClock()
        driver2 = make_driver(fake, clock=clock2)
        assert await connect(driver2, clock2)
        info2 = driver2.terminal_info()
        assert info2.keepalive is None and info2.emergency_parser is None
        assert info2.marlin_1x_line_number is None     # no Cap: lines at all on 1.0
        await driver2.close()
    asyncio.run(scenario())


def test_old_mintemp_stopped_reads_and_gated_m999_only_d2():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        fake.trigger_old_mintemp_block()
        await until(lambda: driver.terminal_stopped, "stopped flag")
        assert driver._connected and driver._port is not None   # port stays open (not _fatal_halt)
        read = await driver.send_terminal("M105", command_id="read")
        assert read.outcome == "ok"
        blocked = await driver.send_terminal("M104 S200", command_id="write")
        assert (blocked.outcome, blocked.error) == ("aborted", "terminal.stopped_state")
        assert "M104 S200" not in fake.received
        task = asyncio.create_task(driver.send_terminal("M999", command_id="rec"))
        await advance_both(fake, clock, 3.0)
        reply = await task
        assert reply.outcome == "ok"
        await until(lambda: not driver.terminal_stopped, "stopped cleared")
            # cleared only by the drained M999
        assert not fake.old_stopped
        await driver.close()
    asyncio.run(scenario())


def test_send_before_connect_is_disconnected_without_quarantine():
    async def scenario():
        driver = make_driver(FakeMarlin(), clock=FakeClock())
        reply = await driver.send_terminal("M105", command_id="early")
        assert (reply.outcome, reply.error) == ("disconnected", "terminal.disconnected")
        assert not driver.terminal_quarantined
        await driver.close()
    asyncio.run(scenario())


def test_old_block_detector_matches_only_the_bench_block():
    driver = make_driver(FakeMarlin(), clock=FakeClock())
    assert driver._old_block_line("Error:0")
    assert driver._old_block_line(": Extruder switched off. MINTEMP triggered !")
    assert driver._old_block_line("Error:Printer stopped due to errors. Fix the error")
    assert not driver._old_block_line("Error:-1")      # other old-form fatals stay on _fatal_halt
    assert not driver._old_block_line("Error:MINTEMP triggered, system stopped! Heater_ID: E0")
    assert not driver._old_block_line("ok")


def test_old_mintemp_m999_unfixed_reblocks_after_drain():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=False)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        fake.trigger_old_mintemp_block()
        await until(lambda: driver.terminal_stopped, "stopped flag")
        task = asyncio.create_task(driver.send_terminal("M999", command_id="rec2"))
        await advance_both(fake, clock, 3.0)
        assert (await task).outcome == "ok"
        await until(lambda: driver.terminal_stopped, "block returned")
        assert driver.terminal_stopped                # bench: the block returns, cause not fixed
        assert fake.old_stopped
        await driver.close()
    asyncio.run(scenario())


def test_fake_1x_resend_and_silent_long_shapes():
    fake = FakeMarlin(firmware_1x=True)
    fake.write_line("M118 SYNC-TEST")
    out = fake.read_available()
    assert "Line Number is not Last Line Number+1" in out and "Resend:" in out
    fake2 = FakeMarlin()
    fake2.write_line("M999")
    assert fake2.read_available().count("ok") == 2
    fake3 = FakeMarlin()
    fake3.write_line("M0 hi")
    assert fake3.waiting
    fake3.write_line("M108")
    assert fake3.read_available().count("ok") == 2


# --- review a#1/b#2 and a#2/b#1 (BLOCKING) --------------------------------------


def test_old_block_during_pending_command_recovers_read_and_m999():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        task = asyncio.create_task(driver.send_terminal("G4 P60000", command_id="dwell"))
        await until(lambda: driver._pending is not None, "G4 pending")
        assert driver._pending is not None and driver._sm.state == mp.WAIT_OK
        fake.trigger_old_mintemp_block()
        await until(lambda: driver._sm.state == mp.DRAIN, "stopped drain")
        # The written G4 still owes its possibly-late ok: the SM drains it (b-N1)
        # instead of returning to IDLE where that ok could complete a later read.
        assert driver._sm.state == mp.DRAIN and not task.done()
        busy = await driver.send_terminal("M105", command_id="during")
        assert (busy.outcome, busy.error) == ("busy", "terminal.busy")
        await advance_both(fake, clock, 65.0)   # G4 ends at the board; its ok drains
        reply = await task
        assert reply.outcome == "halted"
        assert driver.terminal_stopped
        assert driver._sm.state == mp.IDLE and driver._pending is None  # SM not stranded
        read = await driver.send_terminal("M105", command_id="read")
        assert read.outcome == "ok" and any("T:" in ln for ln in read.lines)
        rec = asyncio.create_task(driver.send_terminal("M999", command_id="rec"))
        await advance_both(fake, clock, 3.0)
        assert (await rec).outcome == "ok"
        await until(lambda: not driver.terminal_stopped, "stopped cleared")
        await driver.close()
    asyncio.run(scenario())


def test_old_block_late_ok_never_completes_the_recovery_read():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        task = asyncio.create_task(driver.send_terminal("G4 P60000", command_id="dwell-late"))
        await until(lambda: driver._pending is not None, "G4 pending")
        fake.trigger_old_mintemp_block()
        await until(lambda: driver._sm.state == mp.DRAIN, "stopped drain")
        fake._emit("ok")   # the abandoned G4's late ok arrives before any recovery read
        await until(lambda: task.done(), "halted task")
        assert (await task).outcome == "halted"
        assert driver._sm.state == mp.IDLE
        await advance_both(fake, clock, 65.0)   # board-side G4 ends (its ok is IDLE noise now)
        read = await driver.send_terminal("M105", command_id="read-late")
        assert read.outcome == "ok" and any("T:" in ln for ln in read.lines)
        await driver.close()
    asyncio.run(scenario())


def test_stopped_drain_preserves_owed_extra_oks_sm():
    # M999 shape: own ok + one extra already queued -> stopped drain owes both (R2-N2).
    sm = mp.ReplyStateMachine()
    sm.begin("M999", now=0.0, expect_extra_ok=True)
    sm.enter_stopped_drain(now=1.0)
    assert sm.state == mp.DRAIN and sm.drain_oks_left == 2
    assert sm.feed("ok", now=1.0).outcome == "drained" and sm.state == mp.DRAIN
    with pytest.raises(RuntimeError):
        sm.begin("M105", now=1.0)          # a recovery writer cannot slip between the oks
    assert sm.feed("ok", now=1.0).outcome == "drained" and sm.state == mp.IDLE
    sm.begin("M105", now=2.0)
    assert sm.feed("ok T:25.0 /0.0", now=2.0).completed_command == "M105"
    # Owned M0 + priority M108 shape: queue_extra_ok before the block -> still two owed.
    sm2 = mp.ReplyStateMachine()
    sm2.begin("M0 Continue?", now=0.0)
    sm2.queue_extra_ok(1, now=0.0)
    sm2.enter_stopped_drain(now=1.0)
    assert sm2.drain_oks_left == 2
    sm2.feed("ok", now=1.0)
    assert sm2.state == mp.DRAIN
    sm2.feed("ok", now=1.0)
    assert sm2.state == mp.IDLE


def test_old_block_during_m999_preserves_two_ok_ownership():
    async def scenario():
        driver, fake, clock = await _connected(FakeMarlin(firmware_1x=True, mintemp_fixed=True), FakeClock())
        _swallow_write(fake, b"M999")   # driver writes it; the board side stays silent for now
        task = asyncio.create_task(driver.send_terminal("M999", command_id="rec-int"))
        await until(lambda: driver._pending is not None, "M999 pending")
        for line in OLD_MINTEMP_BLOCK:
            driver._handle_line(line)
        await until(lambda: driver._sm.state == mp.DRAIN, "stopped drain")
        assert driver._sm.drain_oks_left == 2   # own ok + M999's extra ok (R2-N2)
        driver._handle_line("ok")
        assert driver._sm.state == mp.DRAIN
        busy = await driver.send_terminal("M105", command_id="between-oks")
        assert busy.outcome == "busy"   # no recovery writer between the two oks
        driver._handle_line("ok")
        await until(lambda: task.done(), "M999 task")
        assert (await task).outcome == "halted"
        assert driver._sm.state == mp.IDLE and driver.terminal_stopped
        await driver.close()
    asyncio.run(scenario())


def test_old_block_during_owned_m0_m108_preserves_two_ok_ownership():
    async def scenario():
        driver, fake, clock = await _connected()
        task = asyncio.create_task(driver.send_terminal("M0 Continue?", command_id="wait-int"))
        await until(lambda: driver.terminal_waiting, "M0 prompt shown")
        _swallow_write(fake, b"M108")   # priority M108 queues its extra ok; board never sees it
        release = await driver.send_terminal("M108", command_id="rel-int")
        assert release.outcome == "ok" and driver._sm._extra_oks_after == 1
        for line in OLD_MINTEMP_BLOCK:
            driver._handle_line(line)
        await until(lambda: driver._sm.state == mp.DRAIN, "stopped drain")
        assert driver._sm.drain_oks_left == 2
        driver._handle_line("ok")
        assert driver._sm.state == mp.DRAIN
        busy = await driver.send_terminal("M105", command_id="between-oks-0")
        assert busy.outcome == "busy"
        driver._handle_line("ok")
        await until(lambda: task.done(), "M0 task")
        assert (await task).outcome == "halted" and driver._sm.state == mp.IDLE
        await driver.close()
    asyncio.run(scenario())


def test_lone_error0_does_not_resolve_pending_command():
    async def scenario():
        driver, fake, clock = await _connected()
        task = asyncio.create_task(driver.send_terminal("G4 P60000", command_id="dwell2"))
        await until(lambda: driver._pending is not None, "G4 pending")
        fake._emit("Error:0")
        await settle(6)   # negative assertion: give the reader time to (wrongly) resolve
        assert not task.done() and driver._pending is not None
        await advance_both(fake, clock, 65.0)
        assert (await task).outcome == "ok"
        await driver.close()
    asyncio.run(scenario())


def test_drain_clock_not_refreshed_by_unrelated_traffic():
    sm = mp.ReplyStateMachine()
    sm.begin("M999", now=0.0, expect_extra_ok=True, inactivity_timeout_s=10.0)
    sm.feed("ok", now=1.0)
    assert sm.state == mp.DRAIN
    for t in (3.0, 6.0, 9.0):
        sm.feed("T:25.0 /0.0 B:25.0 /0.0", now=t)
        sm.feed("echo:busy-ish chatter", now=t)
    assert sm.check_deadline(11.5) is not None  # 10 s after the consumed ok, T: lines ignored


def test_parser_m112_is_logged_sent_manual():
    async def scenario():
        driver, fake, clock = await _connected()
        reply = await driver.send_terminal("M112", command_id="emglog")
        assert reply.outcome == "not_confirmed"
        sent = [e for e in driver.terminal_sink.recent(50)
                if e.direction == "sent" and e.text == "M112" and e.command_id == "emglog"]
        assert sent and sent[-1].source == "manual"
        await driver.close()
    asyncio.run(scenario())


def test_no_parser_m112_while_busy_answers_at_once_not_queued():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        task = asyncio.create_task(driver.send_terminal("G4 P60000", command_id="dwell3"))
        await until(lambda: driver._pending is not None, "G4 pending")
        reply = await driver.send_terminal("M112", command_id="emgbusy")
        assert (reply.outcome, reply.error) == ("busy", "terminal.emergency_not_sent")
        assert "terminal.emergency_not_sent" in mterm.TERMINAL_KEYS
        assert not task.done() and "M112" not in fake.received
        await advance_both(fake, clock, 65.0)
        assert (await task).outcome == "ok"
        await driver.close()
    asyncio.run(scenario())


def test_quarantined_driver_still_attempts_exact_m112():
    async def scenario():
        driver, fake, clock = await _connected()
        driver._terminal_quarantined = True
        reply = await driver.send_terminal("M112", command_id="emg-quar")
        assert (reply.outcome, reply.error) == ("not_confirmed", "safety.emergency_unconfirmed")
        assert fake.halted   # the attempt really reached the board
        await driver.close()
    asyncio.run(scenario())


def test_stopped_no_parser_m112_is_attempted_and_answers_ok_unconfirmed():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        fake.trigger_old_mintemp_block()
        await until(lambda: driver.terminal_stopped, "stopped flag")
        task = asyncio.create_task(driver.send_terminal("M112", command_id="emg-stop"))
        await until(lambda: "M112" in fake.received, "M112 attempted")
        assert "M112" in fake.received   # attempted despite the stopped state (b-N4)
        reply = await task
        # Bench: stopped 1.0 answers M112 with ok only; the halt stays unconfirmed.
        assert (reply.outcome, reply.error) == ("not_confirmed", "safety.emergency_unconfirmed")
        await driver.close()
    asyncio.run(scenario())


def test_terminal_refused_while_control_waiting():
    async def scenario():
        driver, fake, clock = await _connected()
        driver._control_waiting = True
        before = list(fake.received)
        reply = await driver.send_terminal("M105", command_id="vsctl")
        assert (reply.outcome, reply.error) == ("busy", "terminal.busy")
        assert fake.received[len(before):] == []
        driver._control_waiting = False
        await driver.close()
    asyncio.run(scenario())


def test_internal_writers_refused_while_stopped():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        fake.trigger_old_mintemp_block()
        await until(lambda: driver.terminal_stopped, "stopped flag")
        before = list(fake.received)
        outcome = await driver._send_ordinary("M25")
        assert outcome.outcome == "aborted" and outcome.error and outcome.error != "terminal.stopped_state"
        assert fake.received[len(before):] == []
        with pytest.raises(Exception):
            await driver.list_files()
        await driver.close()
    asyncio.run(scenario())


def test_m108_recheck_runs_under_lock_and_stopped_refuses():
    async def scenario():
        driver, fake, clock = await _connected()
        task = asyncio.create_task(driver.send_terminal("M0 Continue?", command_id="wait2"))
        await until(lambda: driver.terminal_waiting, "M0 waiting")
        calls = []
        driver._write_lock.acquire()
        try:
            reply = await driver.send_terminal(
                "M108", command_id="rel-lock",
                recheck=lambda: calls.append(1) or "safety.locked_or_stale")
        finally:
            driver._write_lock.release()
        assert reply.outcome == "disconnected" and calls == []  # recheck never ran before the lock
        assert driver._sm._extra_oks_after == 0
        before = list(fake.received)
        reply = await driver.send_terminal(
            "M108", command_id="rel-refused", recheck=lambda: "safety.locked_or_stale")
        assert (reply.outcome, reply.error) == ("aborted", "safety.locked_or_stale")
        assert "M108" not in fake.received[len(before):] and driver._sm._extra_oks_after == 0
        driver._terminal_stopped_flag = True
        reply = await driver.send_terminal("M108", command_id="rel-stopped")
        assert (reply.outcome, reply.error) == ("aborted", "terminal.stopped_state")
        assert "M108" not in fake.received[len(before):]
        driver._terminal_stopped_flag = False
        reply = await driver.send_terminal("M108", command_id="rel-ok")
        assert reply.outcome == "ok"
        await advance_both(fake, clock, 2.0)
        await until(lambda: task.done(), "M0 task")
        assert (await task).outcome == "ok"
        await driver.close()
    asyncio.run(scenario())


def test_m108_write_failure_is_uncertain_emission_and_faults_link():
    async def scenario():
        driver, fake, clock = await _connected()
        task = asyncio.create_task(driver.send_terminal("M0 Continue?", command_id="wait-fail"))
        await until(lambda: driver.terminal_waiting, "M0 waiting")
        orig_write = fake.write
        def bad_write(data):
            if b"M108" in bytes(data):
                orig_write(data)   # the line DID reach the board: both release oks follow
                raise OSError("boom")
            return orig_write(data)
        fake.write = bad_write
        try:
            reply = await driver.send_terminal("M108", command_id="rel-fail")
        finally:
            fake.write = orig_write
        assert reply.outcome == "disconnected" and "M108" in fake.received
        # Uncertain emission: link faulted/closed, pending M0 failed, quarantined -
        # ownership was NOT retracted for a poll to own the second release ok (b-N2).
        assert driver._faulted and not driver._connected and driver.terminal_quarantined
        assert (await task).outcome == "timeout"
        await driver.close()
    asyncio.run(scenario())


def test_silent_heat_wait_on_1x_survives_past_10s():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, busy_interval_s=0, silent_heat=True, heating_watch_s=25.0)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        task = asyncio.create_task(driver.send_terminal("M109 S200", command_id="heat"))
        await advance_both(fake, clock, 20.0)
        # Silent >10 s must not look like a lost reply: still pending, link alive.
        # (The fake's heating watch would halt at its 25 s end, so stop before it.)
        assert not task.done() and driver._connected and not driver.terminal_quarantined
        await driver.close()
    asyncio.run(scenario())


def test_reply_byte_caps_and_truncation_event():
    async def scenario():
        driver, fake, clock = await _connected()
        task = asyncio.create_task(driver.send_terminal("G4 P60000", command_id="big"))
        await until(lambda: driver._pending is not None, "G4 pending")
        fake._emit("x" * 5000)
        fake._emit("a" * 1023 + "€")   # multi-byte char split at the 1024 cap (b-N9)
        for _ in range(40):
            fake._emit("y" * 2000)
        await until(lambda: driver._pending is not None and driver._pending.reply_bytes >= 30000
                    or driver._pending is not None and driver._pending.truncated, "reply filled")
        await advance_both(fake, clock, 65.0)
        reply = await task
        assert reply.outcome == "ok"
        assert all(len(line.encode()) <= 1024 for line in reply.lines)
        assert sum(len(line.encode()) for line in reply.lines) <= 32768
        events = [e for e in driver.terminal_sink.recent(100)
                  if e.direction == "system" and e.text == "terminal.reply_truncated"]
        assert events
        await driver.close()
    asyncio.run(scenario())


def test_error_m999_does_not_clear_stopped_state():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True, m999_error=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        fake.trigger_old_mintemp_block()
        await until(lambda: driver.terminal_stopped, "stopped flag")
        task = asyncio.create_task(driver.send_terminal("M999", command_id="badrec"))
        await advance_both(fake, clock, 3.0)
        reply = await task
        assert (reply.outcome, reply.error) == ("error", "terminal.command_error")
        await until(lambda: driver._sm.state == mp.IDLE, "error drain done")
        assert driver.terminal_stopped   # error drain proves no recovery
        await driver.close()
    asyncio.run(scenario())


def test_descriptor_emergency_parser_false_once_caps_seen():
    async def scenario():
        clock = FakeClock()
        driver = make_driver(FakeMarlin(caps={"EMERGENCY_PARSER": None}), clock=clock)
        assert await connect(driver, clock)
        info = driver.terminal_info()
        assert info.emergency_parser is False
        assert info.max_reply_lines == usb.MAX_LINES
        await driver.close()
    asyncio.run(scenario())


def test_m108_after_firmware_side_prompt_show_releases_both_oks():
    async def scenario():
        driver, fake, clock = await _connected()
        fake.begin_firmware_wait()
        await until(lambda: driver.terminal_waiting, "prompt shown")
        assert driver._pending is None and driver.terminal_waiting  # shown, not drafted
        release = await asyncio.wait_for(driver.send_terminal("M108", command_id="fwrel"), timeout=5)
        assert release.outcome == "ok"
        await until(lambda: driver._sm.state == mp.IDLE and not driver.terminal_waiting, "both oks drained")
        follow = await driver.send_terminal("M105", command_id="fwafter")
        assert follow.outcome == "ok" and any("T:" in line for line in follow.lines)
        await driver.close()
    asyncio.run(scenario())


def test_prompt_resolved_by_report_clears_shown_wait():
    async def scenario():
        driver, fake, clock = await _connected()
        fake.begin_firmware_wait()
        await until(lambda: driver.terminal_waiting, "prompt shown")
        driver._handle_line("SD printing byte 100/1000")   # baseline report
        assert driver.terminal_waiting
        driver._handle_line("SD printing byte 200/1000")   # print moved past the prompt
        assert not driver.terminal_waiting   # answered at the display: no phantom M108 drain
        await driver.close()
    asyncio.run(scenario())


def test_own_control_prompt_show_does_not_clear_shown_wait():
    async def scenario():
        driver, fake, clock = await _connected()
        fake.begin_firmware_wait()
        await until(lambda: driver.terminal_waiting, "prompt shown")
        driver._control_waiting = True
        for line in ("//action:prompt_begin Pause SD", "//action:prompt_button Continue",
                     "//action:prompt_show"):
            driver._handle_line(line)
        driver._control_waiting = False
        assert driver.terminal_waiting   # earlier real wait still unanswered
        await driver.close()
    asyncio.run(scenario())


def test_ep_cancel_m524_refused_when_stopped_races_in():
    async def scenario():
        from ampi.printers.base import PrinterError as _PE
        driver, fake, clock = await _connected()
        driver._sd_print_active = True
        driver._terminal_stopped_flag = True
        driver.state.message = "stopped prose (test)"
        before = list(fake.received)
        result = await driver._control_run_ep_cancel(driver._generation)
        assert isinstance(result, _PE)
        assert "M524" not in fake.received[len(before):]
        assert driver._sm.state != mp.SYNC_WAIT
        await driver.close()
    asyncio.run(scenario())


def test_fake_1x_bench_shapes_no_effect_codes():
    fake = FakeMarlin(firmware_1x=True)
    assert fake.caps == {} and fake.cap("EMERGENCY_PARSER") is None
    fake.write_line("M155 S1")
    assert fake.read_available().strip() == "ok"
    fake.advance(5.0)
    assert "T:" not in fake.read_available()   # M155 enabled nothing on 1.0
    fake.write_line("M108")
    assert fake.read_available().strip() == "ok"   # ok, not Unknown
    fake.start_print_at_board()
    fake.write_line("M524")
    assert "ok" in fake.read_available()
    assert fake._printing and fake._selected is not None   # no abort happened
    # M108 does not release a heat wait on 1.x (queued behind it, b#4)
    fake.write_line("M109 S200")
    fake.write_line("M108")
    assert fake._pending is not None and fake._pending["kind"] == "heat_wait"
    assert "ok" not in fake.read_available()


def test_oversized_fatal_line_still_halts_pending():
    async def scenario():
        driver, fake, clock = await _connected()
        task = asyncio.create_task(driver.send_terminal("G4 P60000", command_id="fatal-line"))
        await until(lambda: driver._pending is not None, "G4 pending")
        fake._emit("x" * 1100 + "Printer halted. kill() called!")
        await until(lambda: task.done(), "halted task")
        assert (await task).outcome == "halted"   # cap never hides a halt (b-N5)
        await driver.close()
    asyncio.run(scenario())


def test_old_block_candidates_obey_reply_budgets():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        task = asyncio.create_task(driver.send_terminal("G4 P60000", command_id="block-big"))
        await until(lambda: driver._pending is not None, "G4 pending")
        fake._emit("Error:0")
        fake._emit("x" * 5000 + " switched off. MINTEMP triggered")
        fake._emit("Error:Printer stopped due to errors. Fix the error and use M999 to restart.")
        await until(lambda: driver._sm.state == mp.DRAIN, "stopped drain")
        fake._emit("ok")   # drain the written G4's late ok so the halted reply resolves
        await until(lambda: task.done(), "halted task")
        reply = await task
        assert reply.outcome == "halted"
        assert all(len(ln.encode()) <= 1024 for ln in reply.lines)
        assert sum(len(ln.encode()) for ln in reply.lines) <= 32768
        events = [e for e in driver.terminal_sink.recent(100)
                  if e.direction == "system" and e.text == "terminal.reply_truncated"]
        assert events
        await driver.close()
    asyncio.run(scenario())


def test_old_block_joint_reply_budget_with_pending_lines():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        task = asyncio.create_task(driver.send_terminal("G4 P60000", command_id="joint"))
        await until(lambda: driver._pending is not None, "G4 pending")
        for _ in range(100):
            fake._emit("y" * 200)
        await until(lambda: driver._pending is not None and driver._pending.reply_bytes >= 20000,
                    "pending reply filled")
        driver._handle_line("Error:0")
        for _ in range(100):
            driver._handle_line("x" * 200 + " switched off. MINTEMP triggered")
        driver._handle_line("Error:Printer stopped due to errors. Fix the error")
        await until(lambda: driver._sm.state == mp.DRAIN, "stopped drain")
        driver._handle_line("ok")
        await until(lambda: task.done(), "halted task")
        reply = await task
        assert reply.outcome == "halted"
        assert len(reply.lines) <= 200 and sum(len(ln.encode()) for ln in reply.lines) <= 32768
        events = [e for e in driver.terminal_sink.recent(100)
                  if e.direction == "system" and e.text == "terminal.reply_truncated"]
        assert events   # the joint overflow is announced, not silent (R2-N3)
        await driver.close()
    asyncio.run(scenario())


def test_unwatched_drain_loss_quarantines():
    async def scenario():
        # Poller KEEPS running (no quiesce stop): expiry must come from its loop alone.
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        record(driver)
        assert await connect(driver, clock)
        await until(lambda: driver._sm.state == mp.IDLE and driver._pending is None, "seed done")
        fake.begin_firmware_wait()
        await until(lambda: driver.terminal_waiting, "firmware wait shown")
        fake.drop_second_ok()
        release = await driver.send_terminal("M108", command_id="fwlost")
        assert release.outcome == "ok"
        await until(lambda: driver._sm.state == mp.DRAIN, "unwatched drain")
        await advance_both(fake, clock, 15.0)   # poll loop alone expires the drain (R2-N5)
        await until(lambda: driver.terminal_quarantined, "poll-loop drain loss quarantine")
        assert driver._faulted and not driver._connected
        reply = await driver.send_terminal("M105", command_id="after-lost")
        assert (reply.outcome, reply.error) == ("busy", "terminal.quarantined")
        await driver.close()
    asyncio.run(scenario())


def test_resend_triple_bench_shape_single_closing_ok():
    # Bench (DECISIONS-T, Marlin 1.0 capital-N): Error, Resend: 1, ONE closing ok.
    # Owing a further ok would turn every genuine Resend error into a false lost
    # reply; the two-ok Resend shape is M999's and already drains via expect_extra_ok.
    sm = mp.ReplyStateMachine()
    sm.begin("M118 TEST", now=0.0)
    # (The bench line-number Error: itself is fatal-classified upstream and would
    # halt in _fatal_halt; the Resend exchange proper is the benign shape below.)
    sm.feed('echo:Unknown command: "M118"', now=1.0)
    sm.feed("Resend: 1", now=1.0)
    done = sm.feed("ok", now=1.0)
    assert done.outcome == "completed" and sm.state == mp.IDLE
    sm.begin("M105", now=2.0)
    assert sm.feed("ok T:25.0 /0.0", now=2.0).completed_command == "M105"   # owns its own ok


def test_lost_drain_ok_times_out_despite_autoreports():
    async def scenario():
        driver, fake, clock = await _connected()
        oks_before = sum(1 for e in driver.terminal_sink.recent(200)
                         if e.direction == "received" and e.text.startswith("ok"))
        fake.write_line("M155 S1")
        # Its own ok must be consumed as IDLE noise first, not arm the drop early.
        await until(lambda: sum(1 for e in driver.terminal_sink.recent(200)
                                if e.direction == "received" and e.text.startswith("ok")) > oks_before,
                    "M155 ok consumed")
        fake.drop_second_ok()
        task = asyncio.create_task(driver.send_terminal("M999", command_id="m999lost"))
        # M999 answers "Resend: 1" and an ok; the drain then waits for the second ok, which is lost.
        await advance_past_lost_reply(fake, clock, task, lambda: driver._sm.state == mp.DRAIN,
                                      "M999 answered, its second ok owed")
        reply = await task
        assert (reply.outcome, reply.error) == ("timeout", "terminal.timeout")
        assert driver.terminal_quarantined
        await driver.close()
    asyncio.run(scenario())



def test_driver_writes_nothing_after_m999_until_both_oks_drained():
    async def scenario():
        driver, fake, clock = await _connected()
        # The board side stays silent and the test feeds M999's answer line by line: a fast fake sent all of it
        # before a 10 ms poll could see the drain between the two oks, and the test timed out on fast hosts
        orig_write = _swallow_write(fake, b"M999")
        task = asyncio.create_task(driver.send_terminal("M999", command_id="flush"))
        await until(lambda: driver._pending is not None, "M999 pending")
        driver._handle_line("Resend: 1")
        driver._handle_line("ok")
        assert driver._sm.state == mp.DRAIN and not task.done()
        # Between M999 and its second ok the driver wrote nothing else.
        assert fake.received[-1] == "M999"
        busy = await driver.send_terminal("M105", command_id="during-flush")
        assert busy.outcome == "busy" and fake.received[-1] == "M999"
        driver._handle_line("ok")
        await until(lambda: task.done(), "M999 done")
        assert (await task).outcome == "ok" and driver._sm.state == mp.IDLE
        fake.write = orig_write
        follow = await driver.send_terminal("M105", command_id="after-flush")
        assert follow.outcome == "ok" and fake.received[-1] == "M105"
        await driver.close()
    asyncio.run(scenario())


def test_unprefixed_stopped_line_during_g1_halts_and_recovers():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        fake._old_stopped = True   # board already stopped; AMPI saw no greeting block
        assert not driver.terminal_stopped
        task = asyncio.create_task(driver.send_terminal("G1 X10 F1000", command_id="move"))
        await until(lambda: task.done(), "G1 halted")
        reply = await task
        assert reply.outcome == "halted" and driver.terminal_stopped
        read = await driver.send_terminal("M105", command_id="read-after")
        # The G1's own ok follows the refusal line; the stopped drain takes it, so M105 gets its own report.
        assert read.outcome == "ok" and any("T:" in line for line in read.lines), read.lines
        rec = asyncio.create_task(driver.send_terminal("M999", command_id="rec-unprefixed"))
        await advance_both(fake, clock, 3.0)
        assert (await rec).outcome == "ok"
        await until(lambda: not driver.terminal_stopped, "stopped cleared by M999")
        await driver.close()
    asyncio.run(scenario())


def test_stopped_phrase_inside_echo_or_listing_does_not_halt():
    async def scenario():
        driver, fake, clock = await _connected()
        task = asyncio.create_task(driver.send_terminal("G4 P60000", command_id="dwell-phrase"))
        await until(lambda: driver._pending is not None, "G4 pending")
        fake._emit("echo:Printer stopped due to errors happened")
        fake._emit("SOMEFILE.GCO Printer stopped due to errors")
        await until(lambda: any(e.text.startswith("SOMEFILE.GCO")
                                for e in driver.terminal_sink.recent(50)), "phrase lines seen")
        assert not task.done() and not driver.terminal_stopped
        await advance_both(fake, clock, 65.0)
        assert (await task).outcome == "ok" and not driver.terminal_stopped
        await driver.close()
    asyncio.run(scenario())


def test_classify_stopped_line_is_start_anchored():
    bare = "Printer stopped due to errors. Fix the error and use M999 to restart."
    assert mp.classify_line(bare).kind == mp.HALT
    assert mp.classify_line("Error:" + bare).kind == mp.HALT
    assert mp.classify_line("echo:" + bare).kind == mp.ECHO
    assert mp.classify_line("SOMEFILE.GCO " + bare).kind != mp.HALT
    assert mp.is_stopped_line(bare) and mp.is_stopped_line("Error: " + bare)
    assert not mp.is_stopped_line("echo:" + bare)


def test_m0_timeout_ok_clears_shown_prompt_without_prompt_end():
    async def scenario():
        driver, fake, clock = await _connected()
        task = asyncio.create_task(driver.send_terminal("M0 S3", command_id="m0timeout"))
        await until(lambda: driver.terminal_waiting, "prompt shown")
        await advance_both(fake, clock, 4.0)   # time-out ok arrives, no prompt_end (bench)
        assert (await task).outcome == "ok"
        await until(lambda: not driver.terminal_waiting, "shown prompt cleared by ok")
        follow = await driver.send_terminal("M105", command_id="after-m0")
        assert follow.outcome == "ok" and any("T:" in ln for ln in follow.lines)
        await driver.close()
    asyncio.run(scenario())


def test_comment_only_lines_never_reach_the_board():
    async def scenario():
        driver, fake, clock = await _connected()
        before = list(fake.received)
        for line in (";", "   ; note", ";note"):
            reply = await driver.send_terminal(line, command_id="comment")
            assert (reply.outcome, reply.error) == ("error", "terminal.invalid_line"), line
        assert fake.received[len(before):] == []
        # A real command with a trailing comment still goes out normally.
        reply = await driver.send_terminal("M105 ; room temp", command_id="realcomment")
        assert reply.outcome == "ok"
        await driver.close()
    asyncio.run(scenario())


def test_stopped_drain_expiry_without_ok_faults_and_quarantines():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        task = asyncio.create_task(driver.send_terminal("G4 P60000", command_id="dwell-expire"))
        await until(lambda: driver._pending is not None, "G4 pending")
        fake.trigger_old_mintemp_block()
        await until(lambda: driver._pending is None and driver._sm.state == mp.DRAIN,
                    "pending resolved halted, drain owns the late ok")
        assert driver.terminal_stopped   # halt reported at once (D1)
        fake.drop_next_ok()              # the G4's end ok never arrives
        await advance_both(fake, clock, 95.0)   # past the command's own 90 s row
        reply = await task
        assert (reply.outcome, reply.error) == ("timeout", "terminal.timeout")
        assert driver._faulted and not driver._connected and driver.terminal_quarantined
        again = await driver.send_terminal("M105", command_id="after-expiry")
        assert (again.outcome, again.error) == ("busy", "terminal.quarantined")
        await driver.close()
    asyncio.run(scenario())


def test_stopped_drain_normal_path_recovers_with_port_open():
    async def scenario():
        fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
        clock = FakeClock()
        driver, fake, clock = await _connected(fake, clock)
        task = asyncio.create_task(driver.send_terminal("G4 P3000", command_id="dwell-normal"))
        await until(lambda: driver._pending is not None, "G4 pending")
        fake.trigger_old_mintemp_block()
        await until(lambda: driver._pending is None and driver._sm.state == mp.DRAIN,
                    "halt reported, slot owned by the drain")
        assert driver.terminal_stopped and driver._connected and driver._port is not None
        await advance_both(fake, clock, 4.0)   # G4's ok at its normal end drains
        assert (await task).outcome == "halted"
        assert driver._connected and driver._port is not None   # port stays open (D1/D2)
        read = await driver.send_terminal("M105", command_id="read-normal")
        assert read.outcome == "ok"
        rec = asyncio.create_task(driver.send_terminal("M999", command_id="rec-normal"))
        await advance_both(fake, clock, 3.0)
        assert (await rec).outcome == "ok"
        await until(lambda: not driver.terminal_stopped, "M999 cleared stopped")
        await driver.close()
    asyncio.run(scenario())
