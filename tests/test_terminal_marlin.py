"""Marlin terminal (ADR 0010 steps 6-7): marlin_terminal logic and marlin.py wiring,
against the bench-faithful fake. D1/D2/D4/D5/D17/D21/X14/X22/X27/X38."""

import asyncio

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


# --- timeout table (D4) and validate (X14/X27) --------------------------------


def test_timeout_table_rows():
    assert mterm.deadline_overrides("M105") == {
        "inactivity_timeout_s": 10.0, "absolute_deadline_s": 60.0, "long_cap_s": 1200.0}
    assert mterm.deadline_overrides("G28", keepalive=True)["absolute_deadline_s"] == 60.0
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
        await settle(6)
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
        await advance_both(fake, clock, 4.0)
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
        await settle(4)
        assert driver._sm.state == mp.IDLE
        follow = await driver.send_terminal("M105", command_id="after")
        assert follow.outcome == "ok" and any("T:" in line for line in follow.lines)
        await driver.close()
    asyncio.run(scenario())


def test_m0_wait_then_priority_m108_two_ok():
    async def scenario():
        driver, fake, clock = await _connected()
        task = asyncio.create_task(driver.send_terminal("M0 Continue?", command_id="wait"))
        await settle(8)
        assert driver.terminal_waiting
        assert fake.waiting
        release = await driver.send_terminal("M108", command_id="rel")
        assert release.outcome == "ok" and release.lines == []
        await advance_both(fake, clock, 2.0)
        await settle(4)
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
        await advance_both(fake, clock, 15.0)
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
        await settle(8)
        assert fake.received[-1] == "M105"     # written (queued at the board), not yet answered
        assert not task.done()                  # display state would be queued, not running-ok
        fake.advance(21.0)                      # dwell ends; the queued M105 answers at the board
        await settle(10)
        await clock.advance(2.0)
        await settle(4)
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
        await settle(8)
        assert driver.terminal_stopped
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
        await settle(4)
        assert not driver.terminal_stopped            # cleared only by the drained M999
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
        await settle(6)
        assert driver.terminal_stopped
        task = asyncio.create_task(driver.send_terminal("M999", command_id="rec2"))
        await advance_both(fake, clock, 3.0)
        assert (await task).outcome == "ok"
        await settle(8)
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

