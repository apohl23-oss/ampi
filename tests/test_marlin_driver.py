"""Marlin USB driver (ampi/printers/marlin.py, ADR 0007 stage 1): connection and reading.

Every test runs against tests/fake_marlin.py with a fake clock and an injected port. No serial port, no network and
no real time is used for the protocol; small real yields let the reader thread hand lines to the event loop.
"""

import asyncio
import logging
import threading
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import i18n, marlin_protocol as mp
from ampi import policy, usb
from ampi.config import normalize_printer
from ampi.hub import CheckBlocked, Hub
from ampi.printers import create_driver
from ampi.printers.base import (EmergencyStopResult, NotSupported, PrinterDriver, PrinterError, UnsafeFilename)
from ampi.web import create_app
from ampi.printers import marlin as marlin_mod
from ampi.printers.marlin import MarlinPrinter, geometry_area, thermal_warning_text
from tests.fake_marlin import BlockingFakeMarlin, FakeMarlin, RaisingFakeMarlin, SerialException
from tests.web_scripts import browser_js


class FakeClock:
    """Manual monotonic clock: sleeps wake on advance()."""

    def __init__(self):
        self.t = 0.0
        self._version = 0
        self._cond = asyncio.Condition()

    def now(self):
        return self.t

    async def sleep(self, seconds):
        version = self._version
        async with self._cond:
            await self._cond.wait_for(lambda: self._version != version)

    async def advance(self, seconds):
        self.t += float(seconds)
        async with self._cond:
            self._version += 1
            self._cond.notify_all()
        await asyncio.sleep(0)


async def settle(rounds=4):
    for _ in range(rounds):
        await asyncio.sleep(0.01)


def make_driver(fake, *, cfg=None, clock=None, opener=None, port=None):
    base = {"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE", "baud": 115200}
    base.update(cfg or {})
    if opener is None and port is None:
        def opener(port_name, baud, exclusive=False):
            fake.opened_with = (port_name, baud, exclusive)
            return fake
    return MarlinPrinter(base, lambda state: None, port=port, clock=clock or FakeClock(), opener=opener)


async def opened(driver, task):
    """Wait in real time until the driver's new connection has its port open. The port is opened on a thread of its
    own (usb.call_bounded), so a fixed settle() could let the fake clock move before the greeting window starts."""
    # The task has not run yet. Right after a successful open the driver makes a new line queue (and never drops it),
    # before its greeting window starts: a reader thread would not do, one whose first read fails is gone at once.
    before = driver._queue
    for _ in range(500):
        if task.done() or driver._queue is not before:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the driver never opened the port")


async def connect(driver, clock, seconds=3.2):
    task = asyncio.create_task(driver.reconnect())
    await opened(driver, task)
    await clock.advance(seconds)
    await settle(6)
    return await task


async def advance_both(fake, clock, seconds, step=1.0):
    """Advance fake and driver clocks together in small steps (stage-A long-command tests)."""
    elapsed = 0.0
    while elapsed < seconds:
        amount = min(step, seconds - elapsed)
        fake.advance(amount)
        await clock.advance(amount)
        await settle(2)
        elapsed += amount


async def quiesce(driver, *, stop_poller=False):
    """Wait until no ordinary command is in flight and the reader has handed over every line, then (optional) stop
    the poller at its sleep on the fake clock. Keeps a stale poll reply from arriving inside a test command."""
    for _outer in range(20):
        for _ in range(200):
            seed = getattr(driver, "_seed_task", None)
            seed_done = seed is None or seed.done()
            if (driver._poller_task is None or driver._poller_task.done()
                    or (driver._pending is None and driver._sm.state == mp.IDLE
                        and not driver._ordinary_lock.locked())):
                if (seed_done and driver._pending is None and driver._sm.state == mp.IDLE
                        and not driver._ordinary_lock.locked()):
                    break
            await asyncio.sleep(0.005)
        await settle(3)
        # Re-check after settling: the seed task finishes before the poller task it started has run
        # its first pass, and that first poll can still grab the slot inside a caller's busy check.
        seed = getattr(driver, "_seed_task", None)
        if ((seed is None or seed.done()) and driver._pending is None and driver._sm.state == mp.IDLE
                and not driver._ordinary_lock.locked()):
            break
    if stop_poller and driver._poller_task is not None:
        task, driver._poller_task = driver._poller_task, None
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    await settle(3)


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


@pytest.fixture(autouse=True)
def free_port_holder(monkeypatch):
    """The port ownership check is tested on its own; every other test starts from a free port (platform-independent)."""
    monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "free")


# -- test 1: deadlines close the port, mark offline and resolve not confirmed -------------------------------------

def test_deadline_lost_reply_closes_port_and_marks_offline(monkeypatch):
    async def scenario():
        for command, control in (("M105", False), ("M20", False), ("M23 A.GCO", False), ("M24", False), ("M25", True)):
            fake = FakeMarlin()
            clock = FakeClock()
            written = []
            orig_write = fake.write

            def write(data, _orig=orig_write):
                written.append(data.decode() if isinstance(data, bytes) else data)
                return _orig(data)

            fake.write = write
            driver = make_driver(fake, clock=clock)
            assert await connect(driver, clock)
            await quiesce(driver, stop_poller=True)
            before = len(written)
            fake.drop_next_ok()
            task = asyncio.create_task(driver._send_ordinary(command, control=control))
            await settle(4)
            await clock.advance(mp.ABSOLUTE_DEADLINE_S + 1.0)
            outcome = await task
            await settle(6)
            assert outcome.outcome == "not_confirmed" and "not confirmed" in outcome.error
            assert not driver.state.online and driver.state.status == "offline"
            assert "lost reply" in driver.state.message.lower()
            assert fake.is_open is False              # port closed
            # No probe/resync bytes: only the command itself was written after the drain.
            assert len(written) - before == 1 and command in written[-1]
            # No automatic reopen and no late-ok resync: the generation stays closed until an explicit Connect.
            await clock.advance(30)
            await settle(4)
            assert fake.is_open is False and len(written) - before == 1
            assert not driver.state.online
            # The explicit Connect opens a fresh generation and resets the state machine.
            assert await connect(driver, clock)
            assert driver.state.online and driver.connected
            await driver.close()
            fake.set_read_error(None)

    asyncio.run(scenario())


# -- test 2: hub start opens no port; explicit Connect owns one generation; close ends it -------------------------

def test_hub_start_opens_no_port_and_loss_schedules_nothing(tmp_path, monkeypatch):
    async def scenario():
        opens = []
        fake = FakeMarlin()
        monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "free")
        monkeypatch.setattr(marlin_mod, "open_serial", lambda port, baud, exclusive=False: opens.append((port, baud)) or fake)
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE",
                                        "baud": 115200}]})
        await hub.reload_printers()
        driver = hub.drivers["m1"]
        assert isinstance(driver, MarlinPrinter)
        assert opens == [] and driver._task is None and driver._reader_thread is None
        assert not driver.state.online and driver.state.status == "offline"
        # Explicit Connect creates exactly one generation-owned reader/poller.
        clock = FakeClock()
        driver._clock = clock
        task = asyncio.create_task(driver.reconnect())
        await opened(driver, task)
        await clock.advance(3.2)
        await settle(6)
        assert await task and opens == [("FAKE", 115200)]
        assert driver._reader_thread is not None
        assert await wait_until(lambda: driver._poller_task is not None)  # seed task starts it (stage A)
        # Link loss: offline at once, nothing scheduled for reopen, no automatic second open.
        fake.fail_reads(SerialException("device disconnected"))
        await settle(6)
        assert not driver.state.online and opens == [("FAKE", 115200)]
        await driver.stop()
        assert driver._reader_thread is None and fake.is_open is False
        await hub.stop()

    asyncio.run(scenario())


# -- test 7: M112 contract: sent/failed, offline, cut power, no M524 ---------------------------------------------

def test_m112_returns_sent_or_failed_failed_offline_cut_power_no_m524():
    async def scenario():
        # sent: write succeeds, halt unconfirmed, ok=None, no M999/M524.
        fake = FakeMarlin()
        clock = FakeClock()
        written = []
        orig = fake.write

        def rec(data):
            written.append(data.decode() if isinstance(data, bytes) else data)
            return orig(data)

        fake.write = rec
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        result = await driver.emergency_stop()
        assert isinstance(result, EmergencyStopResult) and result.outcome == "sent" and result.ok is None
        assert "unconfirmed" in driver.state.message.lower()
        assert "off and on" in driver.state.message.lower() and "connect" in driver.state.message.lower()
        await settle(3)
        assert "M112" in "".join(written)
        assert "M999" not in "".join(written) and "M524" not in "".join(written)
        # After M112 no firmware restart is offered and no further ordinary command is written.
        with pytest.raises(NotSupported):
            await driver.firmware_restart()
        before = len(written)
        beyond = await driver._send_ordinary("M105")
        assert beyond.outcome == "disconnected" and len(written) == before
        await driver.close()

        # failed by lock timeout: lock held beyond 200 ms
        fake2 = FakeMarlin()
        clock2 = FakeClock()
        driver2 = make_driver(fake2, clock=clock2)
        assert await connect(driver2, clock2)
        driver2._write_lock.acquire()
        try:
            res = await driver2.emergency_stop()
        finally:
            driver2._write_lock.release()
        await settle(3)
        assert res.outcome == "failed" and res.ok is None and "power switch" in driver2.state.message.lower()
        assert not driver2.state.online

        # failed by write exception
        fake3 = FakeMarlin()
        clock3 = FakeClock()
        driver3 = make_driver(fake3, clock=clock3)
        assert await connect(driver3, clock3)
        written3 = []
        fake3.write = lambda data: (written3.append(data), (_ for _ in ()).throw(SerialException("unplugged")))[0]
        res3 = await driver3.emergency_stop()
        await settle(3)
        assert res3.outcome == "failed" and res3.ok is None and "power switch" in driver3.state.message.lower()
        assert not driver3.state.online and not any("M524" in str(b) for b in written3)

        # no emergency parser: failed without writing
        fake4 = FakeMarlin(caps={"EMERGENCY_PARSER": False})
        clock4 = FakeClock()
        driver4 = make_driver(fake4, clock=clock4)
        assert await connect(driver4, clock4)
        assert not driver4.state.can_emergency_stop
        res4 = await driver4.emergency_stop()
        assert res4.outcome == "failed" and res4.ok is None

    asyncio.run(scenario())


# -- test 8: logs carry only firmware family and version, never UUID/raw M115 -------------------------------------

def test_logs_have_only_firmware_family_and_version_in_halted_and_reader_faults(caplog):
    async def scenario():
        caplog.set_level(logging.DEBUG)
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        # Trigger a fatal halt, then send a late raw M115 line through the state machine (HALTED drains it).
        fake._emit = fake._emit
        driver._handle_line("Error:Printer halted. kill() called!")
        driver._handle_line("FIRMWARE_NAME:Marlin 2.1 UUID:00000000-0000-4000-8000-000000000001")
        await settle(2)
        fake2 = RaisingFakeMarlin(read_error=SerialException("device disconnected"))
        clock2 = FakeClock()
        driver2 = make_driver(fake2, clock=clock2)
        # connect may fail because reads raise; either way no raw line appears in the log
        with pytest.raises(PrinterError):
            await connect(driver2, clock2)
        await driver.close()
        await driver2.close()
        text = "\n".join(rec.getMessage() for rec in caplog.records)
        assert "00000000-0000-4000-8000-000000000001" not in text
        assert "UUID" not in text and "FIRMWARE_NAME:" not in text
        assert "Marlin" in text

    asyncio.run(scenario())


# -- test 12: read error marks offline at once, fails pending immediately, pollers stop, no reopen ---------------

def test_reader_read_error_offline_and_fails_pending_immediately():
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        # Swallow the reply so the command stays pending (without waiting for a deadline). The fake answers inside
        # write(), so the drop must be set before M20 is written: set after it, a fast reader thread has already
        # taken the ok (the test failed that way on most CI hosts).
        await quiesce(driver)
        fake.drop_next_ok()
        task = asyncio.create_task(driver._send_ordinary("M20"))
        await settle(3)
        # Something already waiting: drop all output and pull the cable.
        fake._tx.clear()
        fake.fail_reads(SerialException("device disconnected"))
        outcome = await asyncio.wait_for(task, timeout=1.0)
        assert outcome.outcome == "disconnected"
        assert not driver.state.online and driver.state.status == "offline"
        await settle(4)
        assert fake.is_open is False
        assert driver._poller_task is None or driver._poller_task.done()
        # No automatic reopen.
        await clock.advance(30)
        await settle(3)
        assert not driver.state.online and fake.is_open is False
        await driver.close()

    asyncio.run(scenario())


# -- test 13: geometry maps to existing fields, no new state fields, M114 discards E ------------------------------

def test_geometry_maps_to_existing_fields_no_new_state_fields():
    from dataclasses import fields
    from ampi.model import PrinterState
    names = {f.name for f in fields(PrinterState)}
    for forbidden in ("thermal_risk_accepted", "caps", "area", "job_state_unknown", "sd_listing"):
        assert forbidden not in names
    assert geometry_area({"min": {"x": 0, "y": 0, "z": 0},
                          "max": {"x": 220, "y": 220, "z": 250}}) == [220.0, 220.0, 250.0]
    assert geometry_area({"min": {"x": 0, "y": 0, "z": 0}}) is None
    assert geometry_area({"min": {"x": 10, "y": 0, "z": 0}, "max": {"x": 10, "y": 1, "z": 1}}) is None

    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        assert driver.state.build_volume == [200.0, 200.0, 200.0]
        pos = mp.parse_m114("X:10.0 Y:20.0 Z:0.20 E:99.0 Count X:800 Y:1600 Z:16")
        assert (pos.x, pos.y, pos.z, pos.extruder_valid) == (10.0, 20.0, 0.2, True)
        driver._apply_position("X:10.0 Y:20.0 Z:0.20 E:99.0 Count X:12345 Y:1 Z:1")
        assert driver.state.position == [10.0, 20.0, 0.2]
        assert not hasattr(driver.state, "extruder")
        await driver.close()

    asyncio.run(scenario())


# -- M115, polling, alerts, thermal warning, port check, config and registry -------------------------------------

def test_connect_m115_caps_build_volume_and_polls_temperatures_and_position():
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        assert driver.firmware["family"] == "marlin"
        assert driver.caps.get("SDCARD") is True and driver.caps.get("AUTOREPORT_TEMP") is True
        assert driver.state.build_volume == [200.0, 200.0, 200.0]
        assert driver.state.can_emergency_stop is True
        # Stage A: with Cap:AUTOREPORT_TEMP the seed sends M155 S2 and temps arrive as
        # autoreports (no M105 poll); M114 is still polled while idle.
        # Both waits are for what is checked, not a fixed settle: the driver reads the fake port in a thread of
        # its own, and on a loaded Windows runner the autoreport was not parsed after 60 ms.
        assert await wait_until(lambda: driver._temp_autoreport_on and "M155 S2" in fake.received)
        assert "M105" not in fake.received
        fake.advance(2.0)                       # one M155 interval on the fake clock
        nozzle = lambda: next((h for h in driver.state.heaters if h.kind == "nozzle"), None)
        assert await wait_until(lambda: nozzle() is not None and nozzle().actual == pytest.approx(25.0))
        # The idle M114 poll (5 s on the driver clock) owns running it; give it turns.
        for _ in range(10):
            if driver.state.position is not None:
                break
            await clock.advance(5.0)
            await wait_until(lambda: driver.state.position is not None, seconds=1.0)
        assert driver.state.position == [0.0, 0.0, 0.0]
        await driver.close()

    asyncio.run(scenario())


def test_action_and_prompt_are_display_only_alerts_and_never_consume_ok():
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        written = []
        orig_write = fake.write

        def rec(data):
            written.append(data.decode() if isinstance(data, bytes) else data)
            return orig_write(data)

        fake.write = rec
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        driver._handle_line("//action:paused")
        assert not any(a.key == "action:paused" for a in driver.state.alerts)  # status actions raise no alert (B11)
        assert driver.action_evidence == ["paused"]
        # Prompt lines are alert-only: state.prompt stays None and no M876 answer is sent.
        driver._handle_line("//action:prompt_text:Filament loaded?")
        driver._handle_line("prompt_begin")
        assert driver.state.prompt is None
        assert any(a.key == "prompt" for a in driver.state.alerts)
        # Neither action nor prompt consumed an ok: a command still completes with its own ok.
        outcome = await driver._send_ordinary("M105", generation=driver._generation)
        assert outcome.ok
        assert driver.state.prompt is None
        assert not any("M876" in w for w in written)
        await driver.close()

    asyncio.run(scenario())


def test_thermal_warning_explicit_false_vs_missing_and_acceptance():
    assert thermal_warning_text({"THERMAL_PROTECTION": True}) == ""
    off = thermal_warning_text({"THERMAL_PROTECTION": False})
    missing = thermal_warning_text({})
    assert off and missing and off != missing and "THERMAL_PROTECTION:0" in off

    async def scenario():
        for caps, expected_key in (({"THERMAL_PROTECTION": None}, "missing"),
                                   ({"THERMAL_PROTECTION": False}, "off")):
            fake = FakeMarlin(caps=caps)
            clock = FakeClock()
            driver = make_driver(fake, clock=clock)
            assert await connect(driver, clock)
            assert driver.thermal_warning
            assert any(a.key == "thermal_warning" for a in driver.state.alerts)
            assert driver.thermal_risk_accepted is False
            driver.set_thermal_risk_accepted(True)
            assert not any(a.key == "thermal_warning" for a in driver.state.alerts)
            await driver.close()

    asyncio.run(scenario())


def test_marlin_registered_and_config_normalisation_and_validate_upload_name():
    cfg = normalize_printer({"id": "m1", "name": "Marlin", "type": "marlin", "port": " COM3 ",
                             "baud": "250000", "allow_unverified_port": True,
                             "thermal_risk_accepted": True}, set())
    assert (cfg["type"], cfg["port"], cfg["baud"]) == ("marlin", "COM3", 250000)
    assert cfg["allow_unverified_port"] is True and cfg["thermal_risk_accepted"] is True
    cfg2 = normalize_printer({"id": "m1", "name": "Marlin", "type": "marlin", "baud": "bad"}, set())
    assert cfg2["baud"] == 115200 and cfg2["allow_unverified_port"] is False
    driver = MarlinPrinter({"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE"},
                           lambda s: None)
    assert driver.kind == "marlin" and driver.start_check_mode("A.GCO") == "unchecked"
    assert driver.validate_upload_name("ABC.GCO") == "ABC.GCO"
    for bad in ("ABCDEFGH9.GCO", "A;.G", "A B.G", "A/G.G"):
        with pytest.raises(UnsafeFilename):
            driver.validate_upload_name(bad)
    assert create_driver({"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE"}, lambda s: None).kind == "marlin"


def test_port_holder_check_fails_closed_and_allow_unverified_requests_exclusive(monkeypatch):
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        seen = {}

        def opener(port, baud, exclusive=False):
            seen.update(port=port, baud=baud, exclusive=exclusive)
            return fake

        driver = make_driver(fake, clock=clock, opener=opener)
        monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "held")
        with pytest.raises(PrinterError, match="in use"):
            await driver.reconnect()
        assert seen == {} and not driver.state.online
        monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "unknown")
        with pytest.raises(PrinterError):
            await driver.reconnect()
        assert seen == {}
        driver.allow_unverified_port = True
        task = asyncio.create_task(driver.reconnect())
        await opened(driver, task)
        await clock.advance(3.2)
        await settle(5)
        assert await task
        assert seen == {"port": "FAKE", "baud": 115200, "exclusive": True}
        await driver.close()

    asyncio.run(scenario())


def test_heaters_off_and_unrelated_commands_stay_not_supported():
    async def scenario():
        driver = MarlinPrinter({"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE"},
                               lambda s: None)
        for call in (driver.heaters_off, lambda: driver.set_temperature("hotend", 200),
                     lambda: driver.set_fan("fan", 0.5), lambda: driver.upload("A.GCO", b"G1")):
            with pytest.raises(NotSupported):
                await call()
        with pytest.raises(NotSupported) as refused:
            await driver.heaters_off()
        assert "display" in str(refused.value).lower() and "power switch" in str(refused.value).lower()

    asyncio.run(scenario())


def test_reader_join_timeout_wedges_port_and_reaper_closes_after_exit(monkeypatch):
    async def scenario():
        monkeypatch.setattr(marlin_mod, "JOIN_TIMEOUT_S", 0.05)
        fake = BlockingFakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        for _ in range(200):                        # wait until the blocking readline holds the reader
            if not fake._tx:
                break
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.06)
        # A blocked readline stays in the serial driver; closing must not close the port under the reader.
        fake.set_block_readline(True)
        await driver.close()
        assert driver.wedged and driver.lifecycle_error == "ReaderStuck"
        assert fake.is_open is True                 # port left open until the reader exits
        with pytest.raises(PrinterError):
            await driver.reconnect()               # refused while port is held
        fake.release_readline()
        fake.set_block_readline(False)
        for _ in range(100):
            await asyncio.sleep(0.01)
            if not driver.wedged:
                break
        assert not driver.wedged and fake.is_open is False

    asyncio.run(scenario())

def test_connect_uses_only_the_stored_baud_and_m115_lost_reply_reports_no_answer(monkeypatch):
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        seen = []

        def opener(port, baud, exclusive=False):
            seen.append((port, baud, exclusive))
            return fake

        driver = make_driver(fake, clock=clock, cfg={"baud": 250000}, opener=opener)
        fake.drop_next_ok()                         # M115 gets no reply at all
        task = asyncio.create_task(driver.reconnect())
        await opened(driver, task)
        await clock.advance(3.2)
        await settle(6)
        await clock.advance(mp.ABSOLUTE_DEADLINE_S + 1.0)
        with pytest.raises(PrinterError) as caught:
            await task
        await settle(5)
        assert seen == [("FAKE", 250000, False)]
        assert "250000 baud" in str(caught.value) and "baud" in driver.state.message.lower()
        assert driver.state.status == "offline" and not driver.state.online and fake.is_open is False
        await driver.close()

    asyncio.run(scenario())


def test_queue_overflow_in_reader_marks_offline_and_closes(monkeypatch):
    async def scenario():
        monkeypatch.setattr(marlin_mod, "QUEUE_MAX", 1)
        monkeypatch.setattr(marlin_mod, "QUEUE_PUT_S", 0.05)
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        task, driver._line_task = driver._line_task, None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        fake._emit("echo:first")
        fake._emit("echo:second")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if driver.lifecycle_error == "QueueOverflow" and not fake.is_open:
                break
        assert driver.lifecycle_error == "QueueOverflow"
        assert not driver.state.online and driver.state.status == "offline"
        assert fake.is_open is False
        await driver.close()

    asyncio.run(scenario())


def test_m27_poll_reads_progress_and_not_sd_printing_clears_the_job():
    async def scenario():
        # Caps off: this test keeps exercising the polled-M27 path (SPEC 7.4).
        fake = FakeMarlin(caps={"AUTOREPORT_TEMP": False, "AUTOREPORT_SD_STATUS": False})
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        assert (await driver._send_ordinary("M23 EXAMPLE1.GCO")).ok
        assert (await driver._send_ordinary("M24")).ok
        fake.advance(2.0)                           # 2000 of 12345 bytes printed
        driver._sd_print_active = True
        await driver._poll_m27(driver._generation)
        assert driver.state.status == "printing"
        assert driver.state.progress == pytest.approx(2000 / 12345, rel=1e-3)
        fake.advance(20.0)                          # the file ends; M27 says Not SD printing
        await driver._poll_m27(driver._generation)
        assert driver.state.progress is None and driver.state.filename == ""
        assert driver.state.status == "standby" and not driver._sd_print_active
        await driver.close()

    asyncio.run(scenario())


# -- test 3: Hub-supplied send guard reads lock, stop epoch, generation and user force at call time ----------------

def test_hub_guard_callback_reads_current_state_before_m23_and_m24(tmp_path, monkeypatch):
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 100)])
        clock = FakeClock()
        opens = []
        monkeypatch.setattr(marlin_mod, "open_serial", lambda port, baud, exclusive=False: opens.append(port) or fake)
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE",
                                        "baud": 115200}]})
        await hub.reload_printers()
        driver = hub.drivers["m1"]
        driver._clock = clock
        task = asyncio.create_task(hub.perform("m1", "reconnect", {}))
        await opened(driver, task)
        await clock.advance(3.2)
        await settle(6)
        await task
        await quiesce(driver, stop_poller=True)
        written = []
        orig_write = fake.write
        fake.write = lambda data: (written.append(data.decode() if isinstance(data, bytes) else data),
                                   orig_write(data))[1]

        # Guard before M23: a lock injected before the call stops both M23 and M24.
        hub.config.data["locks"] = {"m1": {"reason": "hands off", "since": time.time()}}
        with pytest.raises(PrinterError) as early:
            await driver.start_print("TEST.GCO", guard=hub._guard_for("m1", driver, "start_print", "user",
                                                                       {"file": "TEST.GCO", "force": True}))
        assert "not started" in str(early.value).lower()
        assert not any("M23" in w for w in written) and not any("M24" in w for w in written)
        hub.config.data["locks"] = {}

        for kind in ("lock", "stop", "generation", "non_user_force"):
            written.clear()
            original = driver._send_ordinary

            async def hooked(command, *a, _kind=kind, _orig=original, **kw):
                out = await _orig(command, *a, **kw)
                if command.startswith("M23 "):
                    if _kind == "lock":
                        hub.config.data["locks"] = {"m1": {"reason": "now locked", "since": time.time()}}
                    elif _kind == "stop":
                        hub._stop_epoch += 1
                    elif _kind == "generation":
                        driver._generation += 1
                    # non_user_force is refused by the guard created below
                return out
            driver._send_ordinary = hooked
            try:
                source = "ai" if kind == "non_user_force" else "user"
                payload = {"file": "TEST.GCO"}
                if kind != "non_user_force":
                    payload["force"] = True
                guard = hub._guard_for("m1", driver, "start_print", source, payload)
                with pytest.raises(PrinterError) as caught:
                    await driver.start_print("TEST.GCO", guard=guard)
                text = str(caught.value).lower()
                assert ("selected but not started" in text or "not started" in text), text
                assert any("M23 TEST.GCO" in w for w in written), written
                assert not any("M24" in w for w in written), written
            finally:
                driver._send_ordinary = original
                hub.config.data["locks"] = {}
            if kind == "generation":
                driver._generation -= 1
            if kind == "stop":
                break
        await driver.close()
        await hub.stop()

    asyncio.run(scenario())


# -- test 4: start sequence with fresh M20; stale listing dropped ----------------------------------------------

def test_start_sequence_fresh_m20_and_stale_listing_dropped():
    async def scenario():
        fake = FakeMarlin(files=[("SHORT.GCO", 321, "a long display name")])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        written = []
        orig_write = fake.write
        fake.write = lambda data: (written.append(data.decode() if isinstance(data, bytes) else data),
                                   orig_write(data))[1]

        entries = await driver.list_files()
        assert [(e["name"], e["size"], e["long_name"], e["valid"]) for e in entries] == [
            ("SHORT.GCO", 321, "a long display name", True)]
        assert driver._current_listing()[0]["name"] == "SHORT.GCO"

        # A selection from the listing on card A is never sent after card B without that name.
        fake.files = [("OTHER.GCO", 50, None)]
        written.clear()
        with pytest.raises(PrinterError, match="not started"):
            await driver.start_print("SHORT.GCO")
        commands = [w.strip() for w in written]
        assert any(c == "M21" for c in commands)
        assert any(c == "M20" for c in commands)
        assert not any(c.startswith("M23") for c in commands)
        assert not any(c == "M24" for c in commands)

        # Fresh listing + exact match: M21, M20, M23 <short only>, M24 in one uninterrupted sequence.
        fake.files = [("SHORT.GCO", 321, "a long display name")]
        written.clear()
        await driver.start_print("SHORT.GCO")
        commands = [w.strip() for w in written if w.strip().startswith("M2")]
        assert commands == ["M21", "M20", "M23 SHORT.GCO", "M24"]
        assert not any("long display" in w for w in written)
        assert driver.state.filename == "SHORT.GCO" and driver.state.status == "printing"

        # Listing dropped on mount, card error, reconnect and generation change.
        fake.files = [("SHORT.GCO", 321, None)]
        await driver.list_files()
        assert driver._current_listing()
        fake.remove_card()
        with pytest.raises(PrinterError):
            await driver.list_files()
        assert driver._current_listing() == []
        fake.insert_card()
        await driver.list_files()
        assert driver._current_listing()
        driver._generation += 1
        assert driver._current_listing() == []
        driver._generation -= 1
        await driver.list_files()
        assert driver._current_listing()
        await driver.close()
        assert await connect(driver, clock)
        assert driver._current_listing() == []

        # Card removed in the middle of the listing: plain error, no retry loop.
        calls = []
        fake2 = FakeMarlin(files=[("A.GCO", 1), ("B.GCO", 2)])
        fake2.m20_hook = lambda f, i: (calls.append(i), f.remove_card())
        clock2 = FakeClock()
        driver2 = make_driver(fake2, clock=clock2)
        assert await connect(driver2, clock2)
        await quiesce(driver2, stop_poller=True)
        with pytest.raises(PrinterError):
            await driver2.list_files()
        assert calls == [0] and driver2._current_listing() == []
        await driver2.close()
        await driver.close()

    asyncio.run(scenario())


# -- test 5: after M112 no firmware restart, no M999, power-cycle and Connect text ------------------------------

def test_after_m112_no_firmware_restart_and_power_cycle_text(tmp_path):
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        result = await driver.emergency_stop()
        assert result.outcome == "sent" and result.ok is None
        message = driver.state.message.lower()
        assert "switch the printer off and on" in message and "connect" in message
        assert "motors and heaters off" not in message
        with pytest.raises(NotSupported):
            await driver.firmware_restart()
        hub = Hub(tmp_path)
        hub.drivers["m1"], hub.states["m1"] = driver, driver.state
        hub.config.update({"printers": [{"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE"}]})
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/printers/m1/action", json={"action": "firmware_restart"})
            assert resp.status == 400
        js = browser_js()
        assert 's.kind !== "marlin"' in js and 'id: "ctl-connect"' in js
        assert "Opening the port may reset the printer" in js
        await driver.close()

    asyncio.run(scenario())


# -- test 6: heaters_off NotSupported handled by panel, global stop, reactions and hard-stop fallback ------------

def test_heaters_off_not_supported_in_panel_global_stop_reactions_and_fallback(tmp_path):
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        with pytest.raises(NotSupported) as refused:
            await driver.heaters_off()
        assert "display" in str(refused.value).lower() and "power switch" in str(refused.value).lower()
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE"}]})
        hub.drivers["m1"], hub.states["m1"] = driver, driver.state
        # Device-panel button through Hub.perform: refused with the display/power-switch text, no heater-off claim
        # (B2: the hub refuses heaters_off for a printer whose heaters are not settable, before the driver is asked).
        with pytest.raises((NotSupported, PrinterError)) as panel:
            await hub.perform("m1", "heaters_off", {})
        assert "display" in str(panel.value).lower() and "power switch" in str(panel.value).lower()
        # Automatic reaction rules handle NotSupported.
        text = await hub._auto_action(type("E", (), {"printer_id": "m1", "action": "heaters_off", "job": ""})())
        assert "display" in text.lower() and "power switch" in text.lower()
        assert "The heaters are switched off." not in text
        # Soft global stop: no heater-off claim, says where to switch them off.
        driver.state.online, driver.state.status = True, "standby"
        result = await hub.emergency_stop()
        p = result["printers"][0]
        assert p["ok"] is False and "display" in p["text"].lower() and "power switch" in p["text"].lower()
        assert "heaters off." not in p["text"].lower()
        await driver.close()

        # Failed hard-stop fallback with a driver whose emergency_stop raises and heaters_off is NotSupported.
        class Legacy(PrinterDriver):
            kind = "test"
            def __init__(self, cfg, on_update):
                super().__init__(cfg, on_update)
                self.calls = []
                self.state.online, self.state.status, self.state.can_emergency_stop = True, "printing", True
            async def run(self): ...
            async def pause(self): ...
            async def resume(self): ...
            async def cancel(self): self.calls.append("cancel")
            async def set_temperature(self, h, t): ...
            async def set_fan(self, f, s): ...
            async def heaters_off(self):
                self.calls.append("heaters_off")
                raise NotSupported("switch the heaters off at the printer's display or at the power switch.")
            async def emergency_stop(self):
                raise OSError("write failed")
        legacy = Legacy({"id": "l1", "name": "Old", "type": "test"}, hub._on_state)
        hub.drivers["l1"], hub.states["l1"] = legacy, legacy.state
        res = await hub._stop_printer(legacy, hard=True)
        assert res[1].lower().find("display") >= 0 and "power switch" in res[1].lower()
        assert "heaters off." not in res[1].lower()
        await hub.stop()

    asyncio.run(scenario())


# -- test 9: thermal acknowledgement in Start and Resume per printer until given; user only ---------------------

def test_thermal_acknowledgement_in_start_and_resume_dialogs_per_printer_until_given(tmp_path, monkeypatch):
    async def scenario():
        fake = FakeMarlin(caps={"THERMAL_PROTECTION": None}, files=[("TEST.GCO", 1000)])
        clock = FakeClock()
        monkeypatch.setattr(marlin_mod, "open_serial", lambda port, baud, exclusive=False: fake)
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE",
                                        "baud": 115200}]})
        await hub.reload_printers()
        driver = hub.drivers["m1"]
        driver._clock = clock
        task = asyncio.create_task(hub.perform("m1", "reconnect", {}))
        for _ in range(100):
            if driver._port is not None:
                break
            await settle(1)
        await clock.advance(3.2)
        await settle(6)
        await task
        await quiesce(driver, stop_poller=True)
        driver.set_thermal_risk_accepted(False)
        assert driver.thermal_warning and not hub.config.printer("m1")["thermal_risk_accepted"]
        # Start: blocked for every source until accepted.
        with pytest.raises(CheckBlocked) as blocked:
            await hub.perform("m1", "start_print", {"file": "TEST.GCO", "force": True}, source="user")
        assert blocked.value.code == "thermal_warning"
        # AI / MCP / queue can never set the acceptance flag.
        for src in ("ai", "mcp", "queue", "confirmed"):
            with pytest.raises(PrinterError):
                await hub.perform("m1", "start_print", {"file": "TEST.GCO", "force": True}, source=src,
                                  accept_thermal_risk=True)
        # User accepts at the HTTP route: top-level boolean body field forwarded, persisted, action continues.
        async with TestClient(TestServer(create_app(hub))) as client:
            live = hub.drivers["m1"]
            live._clock = clock
            bad = await client.post("/api/printers/m1/action", json={
                "action": "start_print", "params": {"file": "TEST.GCO", "force": True},
                "accept_thermal_risk": "yes"})
            assert bad.status == 400
            resp = await client.post("/api/printers/m1/action", json={
                "action": "start_print", "params": {"file": "TEST.GCO", "force": True},
                "accept_thermal_risk": True})
            assert resp.status == 200
            assert hub.config.printer("m1")["thermal_risk_accepted"] is True
            # Resume asks too, per printer, until accepted.
            hub.config.update({"printers": [dict(hub.config.printer("m1"), thermal_risk_accepted=False)]})
            live.set_thermal_risk_accepted(False)
            live.state.status = "paused"
            fake._selected = ("TEST.GCO", 1000)
            fake._printing, fake._print_pos = False, 500.0
            with pytest.raises(CheckBlocked) as blocked2:
                await hub.perform("m1", "resume", {}, source="user")
            assert blocked2.value.code == "thermal_warning"
            resp = await client.post("/api/printers/m1/action", json={
                "action": "resume", "params": {}, "accept_thermal_risk": True})
            assert resp.status == 200
            assert hub.config.printer("m1")["thermal_risk_accepted"] is True
            # AI/MCP/queue cannot start an unchecked file even with force in params.
            hub.config.update({"printers": [dict(hub.config.printer("m1"), thermal_risk_accepted=True)]})
            live.state.status = "standby"
            with pytest.raises(CheckBlocked) as unchecked:
                await hub.perform("m1", "start_print", {"file": "OTHER.GCO", "force": True}, source="ai")
            assert unchecked.value.code == "unchecked"

    asyncio.run(scenario())


# -- test 10: M27 every 5 s while printing and confirming right after pause/resume/stop; unknown until answer ----

def test_m27_poll_5s_and_confirm_after_pause_resume_stop_shows_unknown():
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        written = []
        orig_write = fake.write
        fake.write = lambda data: (written.append(data.decode() if isinstance(data, bytes) else data),
                                   orig_write(data))[1]

        await driver.start_print("TEST.GCO")
        # Poller: M27 only due after 5 s while an SD print runs.
        written.clear()
        driver._poller_task = asyncio.create_task(driver._poll_loop(driver._generation))
        for _ in range(4):
            await clock.advance(0.8)
            await settle(5)
        assert not any(w.strip().startswith("M27") for w in written)
        for _ in range(8):
            await clock.advance(0.6)
            await settle(5)
            if any(w.strip().startswith("M27") for w in written):
                break
        assert any(w.strip().startswith("M27") for w in written)
        task, driver._poller_task = driver._poller_task, None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await quiesce(driver, stop_poller=True)

        fake.advance(2.0)
        seen = []
        orig = driver._send_ordinary

        async def hooked(command, *a, **kw):
            if command == "M27":
                seen.append(driver.state.status)
            return await orig(command, *a, **kw)
        driver._send_ordinary = hooked

        written.clear()
        await driver.pause()
        assert seen[-1] == "unknown" and driver.state.status == "paused"
        assert [w.strip() for w in written if w.strip().startswith(("M25", "M27"))] == ["M25", "M27"]
        fake.advance(1.0)
        written.clear()
        await driver.resume()
        assert seen[-1] == "unknown" and driver.state.status == "printing"
        assert [w.strip() for w in written if w.strip().startswith(("M24", "M27"))] == ["M24", "M27"]
        written.clear()
        await driver.cancel()
        assert seen[-1] == "unknown" and driver.state.status == "cancelled"
        assert [w.strip() for w in written if w.strip().startswith(("M524", "M27"))] == ["M524", "M27"]
        assert not driver._sd_print_active and driver.state.filename == ""
        # M27 cannot distinguish paused from printing: SD printing byte after acknowledged M25 or //action:paused.
        driver._handle_action(mp.classify_line("//action:paused") and type(
            "P", (), {"action": "paused", "prompt": None})())
        driver._application_m27("SD printing byte 100/1000")
        assert driver.state.status == "paused" and driver._sd_print_active
        driver._application_m27("Not SD printing")
        assert driver.state.status == "standby" and not driver._sd_print_active
        await driver.close()

        # Older firmware: M524 unknown command is reported honestly; never claims the print stopped.
        # Older firmware without M524 also has no EP M524 path: the ordinary cancel gets the unknown-command reply.
        fake2 = FakeMarlin(files=[("TEST.GCO", 10000)], m524_supported=False, caps={"EMERGENCY_PARSER": False})
        clock2 = FakeClock()
        driver2 = make_driver(fake2, clock=clock2)
        assert await connect(driver2, clock2)
        await quiesce(driver2, stop_poller=True)
        await driver2.start_print("TEST.GCO")
        with pytest.raises(PrinterError) as old:
            await driver2.cancel()
        text = str(old.value).lower()
        assert "not stopped" in text and "m25" in text and "display" in text and "power switch" in text
        assert fake2._printing is True
        await driver2.close()

    asyncio.run(scenario())


# -- test 11 (driver side): only validated short names from a fresh listing reach M23 ----------------------------

def test_m20_parser_and_short_name_validator_only_short_names_in_m23():
    async def scenario():
        fake = FakeMarlin(files=[("GOOD.GCO", 100, "very long file name.gcode"),
                                 ("TOOLONG12.GCO", 200, None),
                                 ("BAD;NAME.G", 50, None)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        entries = await driver.list_files()
        by_name = {e["name"]: e for e in entries}
        assert by_name["GOOD.GCO"]["valid"] is True and by_name["GOOD.GCO"]["long_name"] == "very long file name.gcode"
        assert by_name["TOOLONG12.GCO"]["valid"] is False and by_name["TOOLONG12.GCO"]["startable"] is False
        assert by_name["BAD;NAME.G"]["valid"] is False
        written = []
        orig_write = fake.write
        fake.write = lambda data: (written.append(data.decode() if isinstance(data, bytes) else data),
                                   orig_write(data))[1]
        with pytest.raises(UnsafeFilename):
            await driver.start_print("very long file name.gcode")
        with pytest.raises(UnsafeFilename):
            await driver.start_print("BAD;NAME.G")
        written.clear()
        await driver.start_print("GOOD.GCO")
        commands = [w.strip() for w in written]
        assert "M23 GOOD.GCO" in commands
        assert not any("very long" in w for w in written)
        await driver.close()

    asyncio.run(scenario())


# -- policy LINK and web/HTTP reconnect -------------------------------------------------------------------------

def test_policy_link_and_reconnect_through_hub_and_http(tmp_path, monkeypatch):
    from ampi.model import PrinterState
    now = time.time()
    offline_old = PrinterState("m1", "Marlin", "marlin", online=False, status="offline", updated=now - 3600)
    assert policy.risk("reconnect") == policy.LINK
    assert policy.refusal(offline_old, "reconnect", {}, lock=None, now=now) == ""
    stale_online = PrinterState("m1", "Marlin", "marlin", online=True, status="standby", updated=now - 3600)
    assert policy.refusal(stale_online, "reconnect", {}, lock=None, now=now) == ""
    assert "locked" in policy.refusal(offline_old, "reconnect", {}, lock={"reason": "x", "since": now}, now=now)
    no_control = PrinterState("m1", "Marlin", "marlin", can_control=False, control_note="watch only")
    assert policy.refusal(no_control, "reconnect", {}, lock=None, now=now) == "watch only"

    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        opens = []
        monkeypatch.setattr(marlin_mod, "open_serial", lambda port, baud, exclusive=False: opens.append((port, baud)) or fake)
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE",
                                        "baud": 115200}]})
        await hub.reload_printers()
        driver = hub.drivers["m1"]
        driver._clock = clock
        assert opens == []
        async with TestClient(TestServer(create_app(hub))) as client:
            live = hub.drivers["m1"]
            live._clock = clock
            # reconnect is in the web allowlist and creates one generation-owned connection.
            task = asyncio.create_task(client.post("/api/printers/m1/action", json={"action": "reconnect"}))
            for _ in range(100):
                if live._port is not None:
                    break
                await settle(1)
            await clock.advance(3.2)
            await settle(6)
            resp = await task
            assert resp.status == 200
            assert opens == [("FAKE", 115200)] and live.connected and live._reader_thread is not None
            # Non-user callers can never trigger Connect.
            with pytest.raises(PrinterError):
                await hub.perform("m1", "reconnect", {}, source="ai")
            assert any(e["kind"] == "action" and "port" in e["text"].lower() for e in hub.events)

    asyncio.run(scenario())


def test_sd_capability_gating_and_software_flow_control_refusal():
    async def scenario():
        for caps, needle in (({"SDCARD": False}, "sdcard"),
                             ({"SDCARD": None}, "sdcard"),
                             ({"SDCARD": True, "SERIAL_XON_XOFF": True}, "flow control")):
            fake = FakeMarlin(caps=caps)
            clock = FakeClock()
            driver = make_driver(fake, clock=clock)
            assert await connect(driver, clock)
            await quiesce(driver, stop_poller=True)
            assert driver.state.can_list_files is False
            assert needle in driver.state.control_note.lower()
            for call in (driver.list_files, lambda: driver.start_print("EXAMPLE1.GCO"),
                         driver.pause, driver.resume, driver.cancel):
                with pytest.raises(NotSupported) as refused:
                    await call()
                assert needle in str(refused.value).lower()
            # Read-only status stays available: temperatures still arrive.
            driver._handle_line("T:25.0 /0.0 B:25.0 /0.0")
            assert any(h.actual == 25.0 for h in driver.state.heaters)
            await driver.close()

    asyncio.run(scenario())

# -- phase 8b fix round: driver findings --------------------------------------------------------------------------

class ScriptedM27Fake(FakeMarlin):
    """Fake whose M27 answer is scripted (None = ok with no report) for confirmation tests."""

    def __init__(self, *args, m27_reply=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.m27_reply = m27_reply

    def _execute_m(self, code, params, rest, body):
        if code == 27:
            if self.m27_reply is not None:
                self._emit(self.m27_reply)
            self._emit(self._ok())
            return
        super()._execute_m(code, params, rest, body)


class NoCardM27Fake(FakeMarlin):
    """Fake that answers M27 on a removed card with the synthetic card-error shape and counts the polls."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.m27_calls = 0

    def _execute_m(self, code, params, rest, body):
        if code == 27 and not self._sd_present:
            self.m27_calls += 1
            self._emit("echo:SD open failed")
            self._emit(self._ok())
            return
        super()._execute_m(code, params, rest, body)


class HeldSeedFake(FakeMarlin):
    """Holds the seed commands (M155, M27) unanswered until release_seed() (stage-A order test)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seed_released = False
        self._held: list[str] = []

    def _execute_m(self, code, params, rest, body):
        if not self.seed_released and code in (155, 27):
            self._held.append(body)
            return                       # no ok yet: the seed step stays pending
        super()._execute_m(code, params, rest, body)

    def release_seed(self):
        self.seed_released = True
        held, self._held = self._held, []
        for body in held:
            self._process(body)


class SilentEndFake(FakeMarlin):
    """Drops the Done-printing line (stale-fallback print-end test)."""

    def _emit(self, line):
        if line == "Done printing file":
            return
        super()._emit(line)


class StallingM27Fake(FakeMarlin):
    """Fake that never answers a plain M27 once `stall_m27` is set (for the 15 s control deadline
    of the confirming poll). Stage A's seed M27/M27 S3 run before the test sets the flag."""

    stall_m27 = False

    def _execute_m(self, code, params, rest, body):
        if code == 27 and "S" not in params and self.stall_m27:
            return
        super()._execute_m(code, params, rest, body)


def test_confirm_m27_missing_or_contradictory_report_is_not_confirmed():
    async def scenario():
        cases = [(action, None, "no usable") for action in ("pause", "resume", "cancel")]
        cases += [("pause", "Not SD printing", "contradicts"),
                  ("resume", "Not SD printing", "contradicts"),
                  ("cancel", "SD printing byte 100/1000", "contradicts")]
        for action, reply, needle in cases:
            if True:
                fake = ScriptedM27Fake(files=[("TEST.GCO", 10000)], m27_reply=reply)
                clock = FakeClock()
                driver = make_driver(fake, clock=clock)
                assert await connect(driver, clock)
                await quiesce(driver, stop_poller=True)
                await driver.start_print("TEST.GCO")
                call = {"pause": driver.pause, "resume": driver.resume, "cancel": driver.cancel}[action]
                with pytest.raises(PrinterError) as caught:
                    await call()
                assert needle in str(caught.value).lower()
                if action == "cancel":
                    assert driver.state.status != "printing"
                await driver.close()

    asyncio.run(scenario())


def test_hub_reports_contradictory_confirm_m27_as_failure_not_done(tmp_path, monkeypatch):
    async def scenario():
        for action, reply, status in (("pause", "Not SD printing", "printing"),
                                      ("resume", "Not SD printing", "paused"),
                                      ("cancel", "SD printing byte 100/1000", "printing")):
            fake = ScriptedM27Fake(files=[("TEST.GCO", 10000)], m27_reply=reply)
            clock = FakeClock()
            monkeypatch.setattr(marlin_mod, "open_serial", lambda port, baud, exclusive=False, _f=fake: _f)
            hub = Hub(tmp_path / action)
            hub.config.update({"printers": [{"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE",
                                            "baud": 115200}]})
            await hub.reload_printers()
            driver = hub.drivers["m1"]
            driver._clock = clock
            task = asyncio.create_task(hub.perform("m1", "reconnect", {}))
            await opened(driver, task)
            await clock.advance(3.2)
            await settle(6)
            await task
            await quiesce(driver, stop_poller=True)
            await driver.start_print("TEST.GCO")
            driver.state.status = status
            with pytest.raises(PrinterError):
                await hub.perform("m1", action, {})
            assert not any(e["kind"] == "action" and action in e["text"].lower() for e in hub.events)
            if action == "cancel":
                assert driver.state.status != "printing"
            await hub.stop()

    asyncio.run(scenario())


def test_poll_m27_lost_reply_is_no_card_error():
    # A lost M27 reply during an SD print is a link fault: the deadline path reports it honestly; the poller must not
    # add a second, wrong "card_error" alert carrying the lost-reply text (third review of the fix round)
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        assert driver._sd_print_active
        fake.drop_next_ok()
        task = asyncio.create_task(driver._poll_m27(driver._generation))
        await settle(4)
        await clock.advance(mp.ABSOLUTE_DEADLINE_S + 1.0)
        await task
        await settle(6)
        assert not any(a.key == "card_error" for a in driver.state.alerts)
        assert not driver.state.online and "lost reply" in driver.state.message.lower()
        assert not driver._sd_print_active and driver.state.filename == "" and driver.state.progress is None
        await driver.close()

    asyncio.run(scenario())


def test_poll_m27_card_removal_fails_once_and_stops_polling():
    async def scenario():
        fake = NoCardM27Fake(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        driver._listing = [{"name": "TEST.GCO", "valid": True, "startable": True}]
        driver._listing_generation = driver._generation
        fake.remove_card()
        driver._poller_task = asyncio.create_task(driver._poll_loop(driver._generation))
        await settle(3)
        for _ in range(30):
            await clock.advance(1.0)
            await settle(4)
            if fake.m27_calls:
                break
        await settle(10)
        assert fake.m27_calls == 1
        assert driver.state.status != "printing" and not driver._sd_print_active
        assert driver.state.filename == "" and driver.state.progress is None
        assert any(a.key == "card_error" for a in driver.state.alerts)
        assert "sd card" in (driver.state.error or "").lower()
        assert driver._current_listing() == []
        for _ in range(20):
            await clock.advance(1.0)
            await settle(3)
        assert fake.m27_calls == 1
        task, driver._poller_task = driver._poller_task, None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await driver.close()

    asyncio.run(scenario())


def test_connect_refuses_non_marlin_firmware_family():
    async def scenario():
        identities = {
            "reprap": "FIRMWARE_NAME:RepRapFirmware 3.5 (synthetic) PROTOCOL_VERSION:1.0",
            "prusa": "FIRMWARE_NAME:Prusa-Firmware 3.13 (synthetic) PROTOCOL_VERSION:1.0",
            "other": "FIRMWARE_NAME:Example Firmware 1.0 (synthetic) PROTOCOL_VERSION:1.0",
        }
        for family, line in identities.items():
            fake = FakeMarlin()
            fake._m115_lines = lambda _line=line: [_line]
            written = []
            orig = fake.write

            def rec(data, _orig=orig):
                written.append(data.decode() if isinstance(data, bytes) else data)
                return _orig(data)

            fake.write = rec
            clock = FakeClock()
            driver = make_driver(fake, clock=clock)
            with pytest.raises(PrinterError) as caught:
                await connect(driver, clock)
            assert family in str(caught.value).lower() or "not a marlin" in str(caught.value).lower()
            assert not driver.state.online and driver.state.status == "offline"
            assert not driver.connected and driver._poller_task is None
            assert fake.is_open is False
            assert any("M115" in w for w in written)
            assert not any(w.strip().startswith(("M105", "M114", "M27")) for w in written)
            await driver.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("fatal", ["Error:Printer halted. kill() called!", "Error:thermal runaway"])
def test_fatal_line_in_greeting_aborts_connect_before_m115(fatal):
    async def scenario():
        fake = FakeMarlin()
        written = []
        orig = fake.write

        def rec(data):
            written.append(data.decode() if isinstance(data, bytes) else data)
            return orig(data)

        fake.write = rec
        fake._emit(fatal)                           # arrives as the board's greeting before Connect's M115
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        task = asyncio.create_task(driver.reconnect())
        # The reader thread hands the line over in real time (it polls the port every 10 ms). Wait for it
        # before the fake clock moves: a fixed settle() let the greeting window close first on a loaded
        # machine, and the line then arrived during M115 (seen on Windows with Python 3.11).
        for _ in range(500):
            queue = getattr(driver, "_queue", None)
            if task.done() or driver._faulted or (queue is not None and not queue.empty()):
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("the reader thread never handed the greeting line over")
        await clock.advance(3.2)
        await settle(6)
        with pytest.raises(PrinterError) as caught:
            await task
        assert any(w in str(caught.value).lower() for w in ("fatal", "halt", "stopped", "thermal"))
        assert not driver.state.online and driver.state.status in ("offline", "error")
        assert fake.is_open is False
        assert not any(w.strip().startswith("M115") for w in written)
        assert not any("M105" in w or "M114" in w for w in written)
        await driver.close()

    asyncio.run(scenario())


def test_hub_disconnect_closes_port_and_publishes_offline(tmp_path, monkeypatch):
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        monkeypatch.setattr(marlin_mod, "open_serial", lambda port, baud, exclusive=False: fake)
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE",
                                        "baud": 115200}]})
        await hub.reload_printers()
        driver = hub.drivers["m1"]
        driver._clock = clock
        task = asyncio.create_task(hub.perform("m1", "reconnect", {}))
        await opened(driver, task)
        await clock.advance(3.2)
        await settle(6)
        await task
        assert driver.state.online and driver.connected and fake.is_open
        await hub.perform("m1", "disconnect", {})
        await settle(3)
        assert fake.is_open is False and not driver.connected
        assert not driver.state.online and driver.state.status == "offline"
        assert driver.state.message
        await hub.stop()

    asyncio.run(scenario())


def test_stale_generation_close_never_tears_down_new_connect():
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        old = driver._generation
        task = asyncio.create_task(driver.reconnect())
        await opened(driver, task)
        await clock.advance(3.2)
        await settle(6)
        assert await task
        assert driver.generation > old and driver.connected and fake.is_open
        await driver._close_generation(old)
        await settle(2)
        assert driver.connected and driver.state.online and fake.is_open
        assert driver._line_task is not None and not driver._line_task.done()
        await driver.close()

    asyncio.run(scenario())


def test_reconnect_resets_control_intent_and_job_state():
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        driver._control_intent = "pause"
        driver._actions_since_m27.append("paused")
        driver._job_state_unknown = True
        driver._sd_print_active = True
        task = asyncio.create_task(driver.reconnect())
        await opened(driver, task)
        await clock.advance(3.2)
        await settle(6)
        assert await task
        assert driver._control_intent == "" and not driver._job_state_unknown and not driver._sd_print_active
        assert driver._actions_since_m27 == [] and driver.state.filename == "" and driver.state.progress is None
        driver._application_m27("SD printing byte 100/1000")
        assert driver.state.status == "printing"
        await driver.close()

    asyncio.run(scenario())


def test_two_wedges_while_reaper_runs_do_not_lock_out_the_port(monkeypatch):
    async def scenario():
        monkeypatch.setattr(marlin_mod, "JOIN_TIMEOUT_S", 0.05)
        fake = BlockingFakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        for _ in range(200):
            if not fake._tx:
                break
            await asyncio.sleep(0.005)
        fake.set_block_readline(True)
        await driver.close()
        assert driver.wedged
        await driver.stop()                         # increments the generation while the first reaper is alive
        fake.release_readline()
        fake.set_block_readline(False)
        for _ in range(200):
            await asyncio.sleep(0.01)
            if not driver.wedged:
                break
        assert not driver.wedged and fake.is_open is False

    asyncio.run(scenario())


def test_confirming_m27_uses_the_15s_caller_budget_not_a_state_machine_deadline():
    # Stage B: the 15 s is only the caller's budget. A stalled confirming M27 with busy keep-alives
    # keeps the control task (and the link) alive; the caller gets the sent result instead.
    async def scenario():
        fake = StallingM27Fake(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        fake.stall_m27 = True                       # the confirming M27 never answers
        task = asyncio.create_task(driver.pause())
        for _ in range(100):
            await asyncio.sleep(0.005)
            if driver._pending is not None and driver._pending.command == "M27":
                break
        assert driver._pending is not None and driver._pending.command == "M27"
        for _ in range(4):
            await clock.advance(3.0)
            driver._handle_line("echo:busy: processing")
            await settle(3)
            assert not task.done()                  # 12 s: still inside the caller budget
        await clock.advance(3.0)
        driver._handle_line("echo:busy: processing")
        await settle(4)
        result = await task                         # 15 s budget spent: sent, not an exception
        assert result.outcome == "sent" and result.ok is None and "pause sent" in result.message
        assert driver._control_task is not None and not driver._control_task.done()   # background continues
        assert driver.state.online and driver.connected     # no lost-reply close at 15 s any more
        await driver.close()

    asyncio.run(scenario())


# --- stage A: autoreports, long commands, print before Connect (DECISIONS-A) ------------------------------------


def test_no_lost_reply_during_a_75s_sd_command_with_keepalives():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_dwell(75)
        await advance_both(fake, clock, 20)
        fake.ambient = 31.5
        await advance_both(fake, clock, 55)
        assert driver.state.online and driver.connected and fake.is_open
        assert driver.state.status == "printing" and driver._sd_print_active
        hot = next(h for h in driver.state.heaters if h.kind == "nozzle")
        assert hot.actual == pytest.approx(31.5)      # M155 autoreports kept temps fresh
        assert fake.received.count("M105") == 0       # autoreport on: no M105 polls at all
        await driver.close()
    asyncio.run(scenario())


def test_no_lost_reply_during_a_75s_sd_heat_wait_without_busy_lines():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0, heat_busy=False)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_heat_wait(75)
        await advance_both(fake, clock, 30)
        fake.ambient = 33.0
        await advance_both(fake, clock, 45)
        assert driver.state.online and driver.connected and fake.is_open
        assert driver.state.status == "printing"
        hot = next(h for h in driver.state.heaters if h.kind == "nozzle")
        assert hot.actual == pytest.approx(33.0)      # from the wait-loop W: lines
        await driver.close()
    asyncio.run(scenario())


def test_twenty_minute_cap_and_ten_second_inactivity_still_close_a_dead_link():
    async def scenario():
        # (a) keep-alives forever: the pending poll survives to just under 1200 s, then the cap closes.
        fake = FakeMarlin(files=[("BIG.GCO", 100_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_dwell(1500)
        task = asyncio.create_task(driver._poll_m27(driver._generation))
        for _ in range(100):
            await asyncio.sleep(0.005)
            if driver._pending is not None:
                break
        assert driver._pending is not None and driver._pending.command == "M27"
        started = clock.now()

        async def carry(seconds):
            # Advance in 4 s steps, less than half the 10 s inactivity window, waiting each step until
            # the reader has fed a keep-alive of the last step. The reader may feed a step's lines
            # before or after the clock moves, so a keep-alive of the step before can satisfy the
            # wait once; the silence the driver sees then stays at two steps (8 s), never 10 s.
            step = 4.0
            remaining = seconds
            while remaining > 0 and driver.state.online:
                fake.advance(step)
                await clock.advance(step)
                for _ in range(300):
                    await settle(1)
                    if (driver._sm.last_busy_at or 0.0) >= clock.now() - step:
                        break
                remaining -= step

        await carry(1152)
        assert driver.state.online and fake.is_open, (          # still carried at ~1150 s
            clock.now() - started, driver.state.message, driver.lifecycle_error,
            driver._sm.last_busy_at, driver._sm.state, driver._pending and driver._pending.command)
        await carry(128)
        await settle(6)
        assert clock.now() - started > mp.LONG_COMMAND_CAP_S
        assert not driver.state.online and not fake.is_open      # cap: link closed as lost reply
        await asyncio.gather(task, return_exceptions=True)
        # (b) silence: a dropped ok with no keep-alives dies at inactivity (10 s).
        fake2 = FakeMarlin(caps={"AUTOREPORT_TEMP": False, "AUTOREPORT_SD_STATUS": False})
        clock2 = FakeClock()
        driver2 = make_driver(fake2, clock=clock2)
        assert await connect(driver2, clock2)
        await quiesce(driver2, stop_poller=True)
        fake2.drop_next_ok()
        task2 = asyncio.create_task(driver2._poll_m27(driver2._generation))
        for _ in range(100):
            await asyncio.sleep(0.005)
            if driver2._pending is not None:
                break
        await clock2.advance(11.0)
        await settle(8)
        assert not driver2.state.online and not fake2.is_open
        await asyncio.gather(task2, return_exceptions=True)
        await driver2.close()
    asyncio.run(scenario())


def test_print_running_before_connect_shows_as_printing():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 100000)])
        fake.write_line("M23 BIG.GCO")
        fake.write_line("M24")
        fake.advance(2.0)                            # 2000 bytes printed before Connect
        fake.read_available()                        # the old host already read the M23/M24 replies
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        for _ in range(100):
            await settle(3)
            if driver.state.status == "printing" and driver.state.progress:
                break
        assert driver.state.status == "printing" and driver._sd_print_active
        assert driver.state.progress == pytest.approx(2000 / 100000, rel=0.02)
        await driver.close()
    asyncio.run(scenario())


def test_connect_sends_m155_m27s3_m27_in_order_and_returns_before_they_are_answered():
    async def scenario():
        fake = HeldSeedFake(files=[("BIG.GCO", 100000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)          # returns although the seed is unanswered
        # The seed runs in a task of its own that connect() only starts: wait until its first command arrived
        # (asserting at once lost a race on a slow macOS runner, the fake had only seen M115 by then).
        assert await wait_until(lambda: "M155 S2" in fake.received)
        assert fake._held == ["M155 S2"]
        assert "M27 S3" not in fake.received and "M27" not in fake.received[2:]
        fake.release_seed()
        for _ in range(100):
            await settle(3)
            seed = driver._seed_task
            if seed is not None and seed.done() and driver._poller_task is not None:
                break
        order = [r for r in fake.received if r in ("M155 S2", "M27 S3", "M27")]
        assert order == ["M155 S2", "M27 S3", "M27"]
        assert driver._temp_autoreport_on and driver._sd_autoreport_on
        await driver.close()
        assert not any(r.endswith(" S0") for r in fake.received)   # close() sends no S0
    asyncio.run(scenario())


def test_seed_failure_still_starts_the_poll_loop():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 100000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        real_apply = driver._application_m27

        def exploding_apply(line):
            raise RuntimeError("synthetic seed failure")

        driver._application_m27 = exploding_apply     # the seed M27 step blows up
        assert await connect(driver, clock)
        assert await wait_until(lambda: driver._poller_task is not None
                                and not driver._poller_task.done())
        driver._application_m27 = real_apply
        await driver.close()
    asyncio.run(scenario())


def test_caps_off_polls_m105_and_m27_every_5s_and_no_m114_while_printing():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)],
                          caps={"AUTOREPORT_TEMP": False, "AUTOREPORT_SD_STATUS": False})
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        writes: list[tuple[float, str]] = []
        orig_write = fake.write

        def rec(data):
            text = data.decode() if isinstance(data, bytes) else data
            cmd = text.strip()
            if cmd in ("M105", "M27"):
                writes.append((clock.now(), cmd))
            return orig_write(data)

        fake.write = rec
        assert await connect(driver, clock)
        await quiesce(driver)
        await driver.start_print("BIG.GCO")
        mark = len(fake.received)
        start_t = clock.now()
        writes.clear()
        for _ in range(20):
            fake.advance(1.0)
            await clock.advance(1.0)
            await settle(6)
        sent = fake.received[mark:]
        assert "M114" not in sent
        for cmd in ("M105", "M27"):
            times = [t for t, c in writes if c == cmd]
            assert len(times) >= 3, (cmd, times)
            assert times[0] <= start_t + 10.0          # only the initial phase may differ
            diffs = [b - a for a, b in zip(times, times[1:])]
            # One poll per 5 s interval: never a burst (< 5 s) and never a skipped interval. Under load a
            # poll may land one 1 s clock step late, because the reader thread is not driven by the fake clock.
            assert all(5.0 - 1e-6 <= d <= 6.0 + 1e-6 for d in diffs), (cmd, times)
        assert not driver._temp_autoreport_on and not driver._sd_autoreport_on
        await driver.close()
    asyncio.run(scenario())


def test_print_end_detected_by_done_printing_line():
    async def scenario():
        fake = FakeMarlin(files=[("SMALL.GCO", 3000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver)
        await driver.start_print("SMALL.GCO")
        fake.advance(3.0)                            # EOF: 'Done printing file', then silence
        await settle(6)
        assert driver._job_state_unknown and driver._m27_due_now   # fallback M27 forced
        assert driver.state.status == "printing"     # kept while the confirming M27 is pending (B12)
        for _ in range(10):
            await clock.advance(5.0)
            await settle(3)
            if driver.state.status == "complete" and not driver._sd_print_active:
                break
        assert driver.state.status == "complete" and not driver._sd_print_active
        assert driver.state.progress is None and driver.state.filename == "SMALL.GCO"
        await driver.close()
    asyncio.run(scenario())


def test_print_end_detected_by_unsolicited_not_sd_printing():
    async def scenario():
        fake = FakeMarlin(files=[("SMALL.GCO", 3000)], sd_report_idle=True)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver)
        await driver.start_print("SMALL.GCO")
        fake.advance(3.0)
        await settle(6)
        fake.advance(3.0)                            # one idle SD tick: Not SD printing
        await settle(6)
        assert not driver._sd_print_active and driver.state.status == "complete"
        assert driver.state.progress is None
        await driver.close()
    asyncio.run(scenario())


def test_print_end_detected_by_stale_fallback_on_a_silent_build():
    async def scenario():
        fake = SilentEndFake(files=[("SMALL.GCO", 5000)])   # no Done line, no idle reports
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver)
        await driver.start_print("SMALL.GCO")
        fake.advance(3.0)                            # one SD report (3000/5000) stamps the clock
        await settle(6)
        fake.advance(2.0)                            # EOF silently: SD reports just stop
        await settle(6)
        assert driver._sd_print_active               # not yet known to have ended
        assert driver._last_sd_report_at is not None
        mark = len(fake.received)
        await advance_both(fake, clock, 7.0)         # < 8 s stale threshold: no fallback yet
        assert fake.received[mark:].count("M27") == 0
        assert driver._sd_print_active
        await advance_both(fake, clock, 6.0)         # past 8 s: exactly one stale-fallback M27
        assert fake.received[mark:].count("M27") == 1
        assert await wait_until(lambda: driver.state.status == "standby" and not driver._sd_print_active)
        await driver.close()
    asyncio.run(scenario())


def test_polled_m27_does_not_reapply_lines_after_fresher_unsolicited_report():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10000)],
                          caps={"AUTOREPORT_TEMP": False, "AUTOREPORT_SD_STATUS": False})
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        fake.advance(2.0)
        await driver._poll_m27(driver._generation)
        assert driver.state.status == "printing" and driver.state.progress

        async def stale_send(command="", **kwargs):
            # A fresher unsolicited report lands after this M27 was sent but is applied
            # before the (stale) poll answer is applied (review F1 window).
            driver._handle_line("Not SD printing")
            return marlin_mod.CommandOutcome("ok", command, ["SD printing byte 900/1000"], "")

        driver._send_ordinary = stale_send
        await driver._poll_m27(driver._generation)
        assert driver.state.status == "standby" and driver.state.progress is None
        assert not driver._sd_print_active          # stale poll lines were not re-applied
        await driver.close()
    asyncio.run(scenario())


def test_poll_loop_refreshes_flags_before_position_decision():
    async def scenario():
        fake = FakeMarlin(caps={"AUTOREPORT_TEMP": False})   # SD autoreport stays on
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver)
        assert await wait_until(lambda: "M105" in fake.received and "M114" in fake.received)
        mark = len(fake.received)
        fake.begin_sd_dwell(20)                      # the next M105 queues behind the dwell
        await clock.advance(5.0)
        for _ in range(100):
            await settle(2)
            if "M105" in fake.received[mark:]:
                break
        assert "M105" in fake.received[mark:]
        driver._handle_line("SD printing byte 100/1000")   # print becomes known mid-iteration
        assert driver._sd_print_active
        fake.advance(20.0)                           # dwell ends; the M105 reply arrives
        await settle(8)
        await clock.advance(2.0)
        await settle(4)
        assert "M114" not in fake.received[mark:]    # refreshed flags forbade it
        await driver.close()
    asyncio.run(scenario())


def test_temp_autoreport_stale_falls_back_to_m105_and_recovers():
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver)
        assert driver._temp_autoreport_on
        mark = len(fake.received)
        await clock.advance(9.0)                     # no T: line for >8 s (fake clock frozen)
        await settle(6)
        assert "M105" in fake.received[mark:]        # fallback polls resumed
        mark2 = len(fake.received)
        fake.advance(2.0)                            # the M155 autoreport line arrives again
        await settle(6)
        await clock.advance(5.0)
        await settle(6)
        assert "M105" not in fake.received[mark2:]   # fresh again: M105 polls stop
        assert driver._temp_autoreport_on            # flag never cleared, no M155 S0 sent
        assert "M155 S0" not in fake.received
        await driver.close()
    asyncio.run(scenario())


def test_seed_retry_unknown_waits_for_stale_fallback_not_5s_tick():
    async def scenario():
        fake = ScriptedM27Fake(m27_reply=None)       # every M27 answers ok with no SD line
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        assert await wait_until(lambda: driver._poller_task is not None)
        await settle(4)
        assert driver._job_state_unknown and driver._sd_autoreport_on
        mark = len(fake.received)
        await clock.advance(5.0)                     # first poll tick: only ~5 s since the stamp
        await settle(4)
        assert fake.received[mark:].count("M27") == 0   # correction 7 wins: no 5 s retry
        await advance_both(fake, clock, 6.0)         # past the 8 s stale threshold
        assert fake.received[mark:].count("M27") == 1   # exactly one stale-fallback M27
        await driver.close()
    asyncio.run(scenario())


def test_unsolicited_not_sd_printing_decides_a_seed_retry_unknown():
    async def scenario():
        fake = FakeMarlin(sd_report_idle=True)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        driver._job_state_unknown = True            # as after a seed M27 with no usable line
        driver._control_intent = ""
        driver._handle_line("Not SD printing")      # unsolicited, outside a control sequence
        assert not driver._job_state_unknown        # the report decided (DECISIONS-A 8)
        assert driver.state.status == "standby" and not driver._sd_print_active
        await driver.close()
    asyncio.run(scenario())


def test_unsolicited_sd_report_during_pending_m25_does_not_clear_control_intent():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_dwell(10)
        task = asyncio.create_task(driver.pause())     # M25 queues behind the dwell
        for _ in range(100):
            await asyncio.sleep(0.005)
            if driver._pending is not None and driver._pending.command == "M25":
                break
        assert driver._pending is not None and driver._pending.command == "M25"
        fake.advance(4.0)                              # SD autoreports arrive during the wait
        await settle(6)
        assert driver._control_intent == "pause"       # not cleared by an unsolicited report
        assert driver.state.status == "unknown"
        fake.advance(10.0)                             # dwell ends: M25 ok, confirming M27
        await asyncio.wait_for(task, timeout=5.0)
        assert driver.state.status == "paused" and driver._sd_print_active
        assert driver._control_intent == "" and not driver._job_state_unknown
        await driver.close()
    asyncio.run(scenario())


def test_driver_writes_only_stage1_unnumbered_allowed_commands():
    import re as _re

    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        written = []
        orig = fake.write

        def rec(data):
            written.append(data.decode() if isinstance(data, bytes) else data)
            return orig(data)

        fake.write = rec
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await settle(5)                             # reading polls: M105/M114/M27
        await quiesce(driver, stop_poller=True)
        await driver.list_files()
        await driver.start_print("TEST.GCO")
        fake.advance(1.0)
        await driver.pause()
        await driver.resume()
        await driver.cancel()
        await driver.emergency_stop()
        await settle(3)
        allowed = {"M115", "M105", "M114", "M27", "M21", "M20", "M23", "M24", "M25", "M524", "M112", "M155", "M118"}
        forbidden = {"M108", "M410", "M109", "M190"}   # M155 S2 is allowed since stage A (DECISIONS-A 12)
        assert written
        for raw in written:
            for line in raw.replace("\r", "").split("\n"):
                line = line.strip()
                if not line:
                    continue
                assert not _re.match(r"^N\d+", line), f"numbered line written: {line!r}"
                assert "*" not in line, f"checksummed line written: {line!r}"
                code = line.split()[0]
                assert code not in forbidden, f"forbidden stage-2 command written: {line!r}"
                assert _re.match(r"^M\d+$", code), f"non-M command written: {line!r}"
                assert code in allowed, f"command not allowed in stage 1: {line!r}"
        codes = {raw.strip().split()[0] for raw in written if raw.strip()}
        for required in ("M115", "M155", "M114", "M27", "M20", "M23", "M24", "M25", "M524", "M112"):
            assert required in codes, f"{required} was not recorded"

    asyncio.run(scenario())

# --- A board that stopped holds the open or the close (board test of 2026-12-29) --------------------------------
async def wait_until(condition, seconds=3.0):
    for _ in range(int(seconds / 0.01)):
        if condition():
            return True
        await asyncio.sleep(0.01)
    return False


def test_an_open_that_does_not_come_back_leaves_the_loop_free_and_holds_the_port(monkeypatch):
    """After M112 a Fly Super8 Pro (Marlin) served no USB until it restarted, and Windows waited without limit in the
    open of its port. The open ran on the event loop and froze all of AMPI. Now it runs on a thread of its own within
    usb.OPEN_TIMEOUT_S, and the port counts as held until the open comes back."""
    monkeypatch.setattr(usb, "OPEN_TIMEOUT_S", 0.3)
    fake = FakeMarlin()
    release = threading.Event()
    calls = []

    def opener(port_name, baud, exclusive=False):
        calls.append(port_name)
        if len(calls) == 1:
            release.wait(10)                       # the stopped board: the open waits until it restarts
        return fake

    async def scenario():
        clock = FakeClock()
        driver = make_driver(fake, clock=clock, opener=opener)
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0.02)
        beat = asyncio.create_task(ticker())
        started = time.monotonic()
        with pytest.raises(PrinterError) as stuck:
            await driver.reconnect()
        assert time.monotonic() - started < 3
        assert ticks >= 5                          # the event loop went on while the open hung
        assert "M112" in str(stuck.value) and driver.lifecycle_error == "OpenStuck"
        assert driver.wedged and not driver.state.online and driver.state.message == str(stuck.value)
        assert any(a.key == "port_stuck" for a in driver.state.alerts)
        with pytest.raises(PrinterError):          # held: no second open on top of the first
            await driver.reconnect()
        assert len(calls) == 1
        release.set()                              # the board restarts: the late open comes back
        assert await wait_until(lambda: not driver.wedged)
        assert fake.is_open is False               # the port that opened too late was closed again
        assert await connect(driver, clock)        # and Connect works once more
        assert not any(a.key == "port_stuck" for a in driver.state.alerts)
        await driver.close()
        beat.cancel()

    asyncio.run(scenario())


def test_a_close_that_does_not_come_back_holds_the_port_until_it_does(monkeypatch):
    monkeypatch.setattr(usb, "CLOSE_TIMEOUT_S", 0.3)
    fake = FakeMarlin()

    async def scenario():
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        release = threading.Event()
        real_close = fake.close

        def stuck_close():
            release.wait(10)
            real_close()
        fake.close = stuck_close
        started = time.monotonic()
        await driver.close()
        assert time.monotonic() - started < 3
        assert driver.wedged and driver.lifecycle_error == "CloseStuck" and not driver.state.online
        assert any(a.key == "reader_stuck" for a in driver.state.alerts)
        with pytest.raises(PrinterError):          # held: Connect waits for the old close
            await driver.reconnect()
        release.set()
        assert await wait_until(lambda: not driver.wedged)
        assert fake.is_open is False
        fake.close = real_close
        assert await connect(driver, clock)
        await driver.close()

    asyncio.run(scenario())


# -- B7: a file M23 only selected is no print (bench capture, Marlin 2.1) ---------------------------------------------

def test_pause_and_resume_send_nothing_for_a_file_that_was_only_selected():
    # Marlin answers M27 for a file that M23 only selected (another host, or a start whose guard failed after M23)
    # like for a paused print, at byte 0. Pausing it made AMPI show "paused", and Resume then sent M24, which started
    # the file without AMPI's check.
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        assert (await driver._send_ordinary("M23 TEST.GCO")).ok
        written = []
        orig_write = fake.write
        fake.write = lambda data: (written.append(data.decode() if isinstance(data, bytes) else data),
                                   orig_write(data))[1]
        for call, needle in ((driver.pause, "nothing was paused"), (driver.resume, "nothing was resumed")):
            with pytest.raises(PrinterError) as caught:
                await call()
            assert needle in str(caught.value)
        commands = [w.strip() for w in written]
        assert commands == ["M27", "M27"], commands
        assert driver.state.status == "standby" and not driver._sd_print_active
        await driver.close()

    asyncio.run(scenario())


def test_pause_still_reaches_a_print_that_started_before_ampi_saw_it():
    # A print started at the printer's display: the driver does not know it, the card does. Pausing is a safety
    # action, so it must still reach such a print, and Resume then continues it.
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        assert (await driver._send_ordinary("M23 TEST.GCO")).ok
        assert (await driver._send_ordinary("M24")).ok
        fake.advance(1.0)
        assert not driver._sd_print_active
        written = []
        orig_write = fake.write
        fake.write = lambda data: (written.append(data.decode() if isinstance(data, bytes) else data),
                                   orig_write(data))[1]
        await driver.pause()
        assert [w.strip() for w in written] == ["M27", "M25", "M27"]
        assert driver.state.status == "paused" and driver._sd_print_active
        written.clear()
        await driver.resume()
        assert [w.strip() for w in written] == ["M24", "M27"]
        assert driver.state.status == "printing"
        await driver.close()

    asyncio.run(scenario())


# --- stage B: control commands that wait, EP cancel with resync (DECISIONS-B) ---------------------------------------


async def _advance_slow(fake, clock, seconds):
    """advance_both with more real settle per fake second: the reader thread needs real time to hand
    busy/autoreport lines to the loop before the driver clock moves past the inactivity deadline."""
    elapsed = 0.0
    while elapsed < seconds:
        fake.advance(1.0)
        await clock.advance(1.0)
        await settle(6)
        elapsed += 1.0



def test_pause_during_short_sd_dwells_is_confirmed_not_refused():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        mark = len(fake.received)
        fake.begin_sd_dwell(4)                    # the bench file shape: short dwells only
        result_task = asyncio.create_task(driver.pause())
        await _advance_slow(fake, clock, 8)
        result = await result_task
        assert result.outcome == "confirmed" and result.ok is True
        assert driver.state.status == "paused" and driver._sd_print_active
        assert "M25" in fake.received[mark:]
        await driver.close()

    asyncio.run(scenario())


def test_pause_during_75s_dwell_returns_sent_within_15s_and_confirms_at_dwell_end():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_dwell(75)
        task = asyncio.create_task(driver.pause())
        await _advance_slow(fake, clock, 16)
        result = await task
        assert result.outcome == "sent" and result.ok is None
        assert "pause sent" in result.message and "paused for user" not in result.message
        assert driver._control_task is not None and not driver._control_task.done()
        assert driver.state.online and fake.is_open      # no lost-reply close while the dwell runs
        await _advance_slow(fake, clock, 65)
        for _ in range(100):
            if driver._control_task is None or driver._control_task.done():
                break
            await settle(2)
        assert driver.state.status == "paused" and driver._sd_print_active
        assert not any(a.key == "control_unconfirmed" for a in driver.state.alerts)
        await driver.close()

    asyncio.run(scenario())


def test_pause_queued_behind_a_poll_returns_q1_and_writes_m25_only_after_the_polls_ok():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0,
                          caps={"AUTOREPORT_TEMP": False, "AUTOREPORT_SD_STATUS": False})
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        mark = len(fake.received)
        fake.begin_sd_dwell(20)
        poll = asyncio.create_task(driver._poll_temp(driver._generation))   # holds the slot behind the dwell
        await settle(4)
        assert driver._pending is not None and driver._pending.command == "M105"
        task = asyncio.create_task(driver.pause())
        await _advance_slow(fake, clock, 16)
        result = await task
        assert result.outcome == "sent" and "pause queued" in result.message   # Q1
        assert "M25" not in fake.received[mark:] and not poll.done()
        await _advance_slow(fake, clock, 10)
        await poll
        for _ in range(100):
            if driver._control_task is None or driver._control_task.done():
                break
            await settle(2)
        assert driver.state.status == "paused"
        assert fake.received.index("M105", mark) < fake.received.index("M25", mark)
        await driver.close()

    asyncio.run(scenario())


def test_dead_link_while_a_control_waits_gives_an_honest_error_never_a_sent_text():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_dwell(75)
        poll = asyncio.create_task(driver._poll_temp(driver._generation))
        await settle(4)
        task = asyncio.create_task(driver.pause())
        await _advance_slow(fake, clock, 2)
        fake.set_read_error(SerialException("cable pulled"))
        await _advance_slow(fake, clock, 3)
        with pytest.raises(PrinterError) as err:
            await task
        assert "not connected" in str(err.value).lower()
        assert "queued" not in str(err.value) and "sent" not in str(err.value)
        assert not driver.state.online
        await poll
        await driver.close()

    asyncio.run(scenario())


def test_ep_cancel_during_75s_dwell_writes_m524_at_once_resyncs_and_confirms_cancelled():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        mark = len(fake.received)
        fake.begin_sd_dwell(75)
        poll = asyncio.create_task(driver._poll_temp(driver._generation))   # pending poll behind the dwell
        await settle(4)
        assert driver._pending is not None and driver._pending.command == "M105"
        task = asyncio.create_task(driver.cancel())
        await _advance_slow(fake, clock, 5)
        assert "M524" in fake.received[mark:]                # written at once, before the dwell ends
        await poll                                           # ends superseded...
        assert driver.state.filename == "BIG.GCO"             # ...without wiping the job state
        assert driver.state.status != "standby"
        await _advance_slow(fake, clock, 85)
        result = await task
        assert result.outcome == "sent" and "cancel sent" in result.message   # 15 s caller budget during the dwell
        assert await driver._control_task is not None
        assert driver.state.status == "cancelled" and not driver._sd_print_active
        assert driver.state.online and driver.connected and fake.is_open
        assert not any(a.key == "lost_reply" for a in driver.state.alerts)
        # First marker was dropped by the fake at the abort; a later marker was seen and its ok synced.
        markers = [line for line in fake.received[mark:] if line.startswith("M118 AMPI-MARK-")]
        assert len(markers) >= 2 and markers[0] != markers[-1]
        assert fake.received[mark:].index("M524") < fake.received[mark:].index(markers[0])
        await driver.close()

    asyncio.run(scenario())


def test_ep_cancel_on_idle_queue_confirms_within_15s_and_stray_ok_completes_nothing():
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        fake.advance(2)
        task = asyncio.create_task(driver.cancel())
        await _advance_slow(fake, clock, 5)
        result = await task                                  # well inside the 15 s caller budget
        assert result.outcome == "confirmed" and driver.state.status == "cancelled"
        assert driver.state.online and fake.is_open
        # The stray M524 ok (idle abort) was discarded by SYNC_WAIT: the confirming M27 owned the next ok.
        assert any(line.startswith("M118 AMPI-MARK-") for line in fake.received)
        assert fake.received[-1] == "M27"
        await driver.close()

    asyncio.run(scenario())


class _SilentM118Fake(FakeMarlin):
    """Never echoes M118 text (only its ok): resync can never sync."""

    def _execute_m(self, code, params, rest, body):
        if code == 118:
            self._emit(self._ok())
            return
        super()._execute_m(code, params, rest, body)


def test_resync_failure_fake_never_echoes_gives_l2_offline_and_closed():
    async def scenario():
        fake = _SilentM118Fake(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        task = asyncio.create_task(driver.cancel())
        await settle(4)
        background = driver._control_task
        await _advance_slow(fake, clock, 40)
        sent = await task
        assert sent.outcome == "sent" and "cancel sent" in sent.message        # caller budget first
        finished = await background                                            # background resync fails
        assert isinstance(finished, PrinterError)
        err = finished
        assert "could not resynchronise" in str(err) and "probably cancelled" in str(err)
        assert "did not happen" not in str(err)
        assert not driver.state.online
        await settle(10)
        assert fake.is_open is False
        await driver.close()

    asyncio.run(scenario())


def test_no_m524_without_a_started_print_idle_and_selected_only():
    async def scenario():
        for selected_only in (False, True):
            fake = FakeMarlin(files=[("TEST.GCO", 10000)])
            clock = FakeClock()
            driver = make_driver(fake, clock=clock)
            assert await connect(driver, clock)
            await quiesce(driver, stop_poller=True)
            if selected_only:
                assert (await driver._send_ordinary("M23 TEST.GCO")).ok
            mark = len(fake.received)
            with pytest.raises(PrinterError) as err:
                await driver.cancel()
            assert "nothing was cancelled" in str(err.value)       # C1
            assert not any(line.startswith("M524") for line in fake.received[mark:])
            await driver.close()

    asyncio.run(scenario())


def test_cancel_without_emergency_parser_stays_ordinary_and_gives_l1_on_lost_reply():
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)], caps={"EMERGENCY_PARSER": False})
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        mark = len(fake.received)
        fake.drop_next_ok()
        task = asyncio.create_task(driver.cancel())
        await settle(4)
        await _advance_slow(fake, clock, 12)
        with pytest.raises(PrinterError) as err:
            await task
        assert "probably cancelled" in str(err.value) and "could not resynchronise" in str(err.value)   # L2 (review ruling)
        assert "did not happen" not in str(err.value) and "probably cancelled" in driver.state.message
        assert "M524" in fake.received[mark:] and not any(l.startswith("M118") for l in fake.received[mark:])
        assert not driver.state.online
        await driver.close()

    asyncio.run(scenario())


def test_second_control_refused_r1_r2_r3_and_second_cancel_r4():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_dwell(75)
        task = asyncio.create_task(driver.pause())
        await settle(4)
        with pytest.raises(PrinterError) as err_r1:
            await driver.pause()
        assert "pause was not sent" in str(err_r1.value)
        with pytest.raises(PrinterError) as err_r2:
            await driver.resume()
        assert "resume was not sent" in str(err_r2.value)
        await driver.close()
        assert task.done()
        # R3: non-EP cancel while a pause runs. R4: second EP cancel while a cancel runs.
        fake2 = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0,
                           caps={"EMERGENCY_PARSER": False})
        clock2 = FakeClock()
        driver2 = make_driver(fake2, clock=clock2)
        assert await connect(driver2, clock2)
        await quiesce(driver2, stop_poller=True)
        await driver2.start_print("BIG.GCO")
        fake2.begin_sd_dwell(75)
        task2 = asyncio.create_task(driver2.pause())
        await settle(4)
        with pytest.raises(PrinterError) as err_r3:
            await driver2.cancel()
        assert "cancel was not sent" in str(err_r3.value)
        await driver2.close()
        fake3 = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock3 = FakeClock()
        driver3 = make_driver(fake3, clock=clock3)
        assert await connect(driver3, clock3)
        await quiesce(driver3, stop_poller=True)
        await driver3.start_print("BIG.GCO")
        fake3.begin_sd_dwell(75)
        task3 = asyncio.create_task(driver3.cancel())
        await settle(4)
        with pytest.raises(PrinterError) as err_r4:
            await driver3.cancel()
        assert "a cancel is already in progress" in str(err_r4.value)
        await driver3.close()

    asyncio.run(scenario())


def test_ep_cancel_supersedes_a_queued_pause_without_publishing_paused():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        seen = []
        driver = MarlinPrinter({"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE", "baud": 115200},
                               lambda state: seen.append(state.status), clock=clock,
                               opener=lambda port, baud, exclusive=False: fake)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_dwell(75)
        poll = asyncio.create_task(driver._poll_temp(driver._generation))   # slot held behind the dwell
        await settle(4)
        pause_task = asyncio.create_task(driver.pause())                     # queued behind the poll
        await settle(4)
        assert driver._control_stage == "queued"
        cancel_task = asyncio.create_task(driver.cancel())
        await _advance_slow(fake, clock, 90)
        with pytest.raises(PrinterError) as err:
            await pause_task
        assert "replaced by the cancel" in str(err.value)                     # SU1
        result = await cancel_task
        assert result.outcome == "sent"                                       # detached at the 15 s budget
        assert driver.state.status == "cancelled"
        assert "paused" not in seen
        await poll
        await driver.close()

    asyncio.run(scenario())


def test_disconnect_during_a_background_pause_publishes_nothing_and_caller_gets_printererror():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        seen = []
        driver = MarlinPrinter({"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE", "baud": 115200},
                               lambda state: seen.append(state.status), clock=clock,
                               opener=lambda port, baud, exclusive=False: fake)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_dwell(75)
        task = asyncio.create_task(driver.pause())
        await _advance_slow(fake, clock, 17)
        sent = await task                                   # caller already answered sent...
        assert sent.outcome == "sent" and "pause sent" in sent.message
        assert driver._control_task is not None and not driver._control_task.done()   # ...background pending
        mark = len(seen)
        await driver.close()
        await settle(6)
        assert "paused" not in seen[mark:] and "printing" not in seen[mark:]   # control published nothing after close
        assert driver.state.status == "offline"

    asyncio.run(scenario())

def test_cable_pull_during_resync_gives_l2():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_dwell(75)
        task = asyncio.create_task(driver.cancel())
        await _advance_slow(fake, clock, 3)
        assert "M524" in fake.received
        background = driver._control_task
        fake.set_read_error(SerialException("cable pulled"))
        await _advance_slow(fake, clock, 4)
        with pytest.raises(PrinterError) as err:
            await task
        assert "could not resynchronise" in str(err.value)                    # L2 (M524 was written)
        finished = await background
        assert isinstance(finished, PrinterError) and "could not resynchronise" in str(finished)
        assert not driver.state.online
        await driver.close()

    asyncio.run(scenario())


def test_m112_during_a_background_control_leaves_no_restored_status_or_alert():
    async def scenario():
        fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        seen = []
        driver = MarlinPrinter({"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE", "baud": 115200},
                               lambda state: seen.append(state.status), clock=clock,
                               opener=lambda port, baud, exclusive=False: fake)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_dwell(75)
        task = asyncio.create_task(driver.pause())
        await _advance_slow(fake, clock, 17)
        sent = await task                                   # caller already answered sent, background pending
        assert sent.outcome == "sent" and "pause sent" in sent.message
        assert driver._control_task is not None and not driver._control_task.done()
        mark = len(seen)
        result = await driver.emergency_stop()
        assert result.outcome == "sent"
        await _advance_slow(fake, clock, 3)
        await settle(4)
        assert task.done()
        assert driver.state.status == "offline" and not driver.state.online
        assert "printing" not in seen[mark:] and "paused" not in seen[mark:]   # no restore on top of M112
        assert not any(a.key == "control_unconfirmed" for a in driver.state.alerts)
        await driver.close()

    asyncio.run(scenario())

def test_control_unconfirmed_alert_cleared_by_a_later_confirmed_control_and_by_connect():
    async def scenario():
        fake = StallingM27Fake(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        fake.stall_m27 = True                        # confirming M27 never answers on the wire
        task = asyncio.create_task(driver.pause())
        for _ in range(100):
            await asyncio.sleep(0.005)
            if driver._pending is not None and driver._pending.command == "M27":
                break
        for _ in range(6):
            await clock.advance(3.0)
            driver._handle_line("echo:busy: processing")
            await settle(3)
        sent = await task
        assert sent.outcome == "sent"
        # The stalled confirming M27 now answers contradictorily: detached failure -> F1 alert.
        driver._handle_line("Not SD printing")
        driver._handle_line("ok P15 B3")
        await settle(6)
        assert any(a.key == "control_unconfirmed" and "pause was sent but not confirmed" in a.text
                   for a in driver.state.alerts)
        fake.stall_m27 = False
        await driver.resume()                        # a later confirmed control clears the alert
        assert driver.state.status == "printing"
        assert not any(a.key == "control_unconfirmed" for a in driver.state.alerts)
        await driver.close()
        # And Connect clears it too: raise it again on a fresh driver, then reconnect.
        driver2 = make_driver(StallingM27Fake(files=[("TEST.GCO", 10000)]), clock=FakeClock())
        driver2._add_alert("control_unconfirmed", "critical", "sent but not confirmed")
        assert await connect(driver2, driver2._clock._clock)
        await quiesce(driver2, stop_poller=True)
        assert not any(a.key == "control_unconfirmed" for a in driver2.state.alerts)
        await driver2.close()

    asyncio.run(scenario())


def test_control_result_ok_contract():
    from ampi.printers.base import ControlResult
    assert ControlResult("confirmed").ok is True
    assert ControlResult("sent", "x").ok is None


def test_hub_perform_and_confirm_return_the_sent_text_not_done(tmp_path, monkeypatch):
    async def scenario():
        for via_confirm in (False, True):
            fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
            clock = FakeClock()
            monkeypatch.setattr(marlin_mod, "open_serial", lambda port, baud, exclusive=False: fake)
            hub = Hub(tmp_path)
            hub.config.update({"printers": [{"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE",
                                            "baud": 115200}]})
            await hub.reload_printers()
            driver = hub.drivers["m1"]
            driver._clock = clock
            task = asyncio.create_task(hub.perform("m1", "reconnect", {}))
            for _ in range(100):
                if driver._port is not None:
                    break
                await settle(1)
            await clock.advance(3.2)
            await settle(6)
            await task
            await quiesce(driver, stop_poller=True)
            await driver.start_print("BIG.GCO")
            fake.begin_sd_dwell(75)
            hub.events.clear()
            if via_confirm:
                pending = await hub.propose("m1", "pause", {}, source="ai")
                await settle(6)
                pending.job = hub._job_of("m1")   # same print job as at confirm time (no queue job here)
                call = asyncio.create_task(hub.confirm(pending.id))
            else:
                call = asyncio.create_task(hub.perform("m1", "pause", {}, source="user"))
            await _advance_slow(fake, clock, 17)
            text = await call
            assert "pause sent" in text and not text.startswith("Done:"), text
            assert "Executed" not in text
            events = [e for e in hub.events if e.get("kind") == "action"]
            assert events and events[-1].get("message") == text or text in str(events[-1]), events
            assert "Executed" not in str(events[-1].get("message", ""))
            await driver.close()
            hub.events.clear()

    asyncio.run(scenario())


# --- review round 1: stale confirmation, L2 after M524, W1, halt truth, detached failures, superseded callers --


def test_stale_pause_confirmation_publishes_nothing_when_cancel_lands_after_m27_resolves():
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        seen = []
        driver = MarlinPrinter({"id": "m1", "name": "Marlin", "type": "marlin", "port": "FAKE", "baud": 115200},
                               lambda state: seen.append(state.status), clock=clock,
                               opener=lambda port, baud, exclusive=False: fake)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        orig = driver._send_ordinary

        async def hooked(command, *a, **kw):
            outcome = await orig(command, *a, **kw)
            if command == "M27":
                driver._cancel_epoch += 1       # an EP cancel lands before the pause coroutine resumes
            return outcome

        driver._send_ordinary = hooked
        seen.clear()
        with pytest.raises(PrinterError) as err:
            await driver.pause()
        assert "replaced by the cancel" in str(err.value)
        assert "paused" not in seen and driver.state.status != "paused"
        await driver.close()

    asyncio.run(scenario())


def test_ep_confirm_lost_reply_gives_l2_in_message_alert_and_result():
    class DropConfirmFake(FakeMarlin):
        drop_confirm = False

        def _execute_m(self, code, params, rest, body):
            if code == 27 and "S" not in params and self.drop_confirm:
                return                              # confirming M27 never answers
            super()._execute_m(code, params, rest, body)

    async def scenario():
        fake = DropConfirmFake(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        fake.drop_confirm = True                    # arm: the EP confirm M27 will be lost
        task = asyncio.create_task(driver.cancel())
        await settle(4)
        background = driver._control_task
        await _advance_slow(fake, clock, 20)
        finished = await background
        assert isinstance(finished, PrinterError) and "could not resynchronise" in str(finished)
        assert "did not happen" not in str(finished) and "did not happen" not in driver.state.message
        assert "could not resynchronise" in driver.state.message
        assert any("could not resynchronise" in a.text for a in driver.state.alerts)
        await driver.close()

    asyncio.run(scenario())


def test_non_ep_confirm_lost_reply_after_m524_gives_l2():
    async def scenario():
        fake = StallingM27Fake(files=[("TEST.GCO", 10000)], caps={"EMERGENCY_PARSER": False})
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        fake.stall_m27 = True                       # confirming M27 never answers
        task = asyncio.create_task(driver.cancel())
        await settle(4)
        background = driver._control_task
        for _ in range(6):                          # keep the link alive past the caller budget
            driver._handle_line("echo:busy: processing")
            await clock.advance(3.0)
            await settle(3)
        sent = await task
        assert sent.outcome == "sent"
        await clock.advance(20)                     # silence: inactivity deadline on the confirming M27
        finished = await background
        assert isinstance(finished, PrinterError) and "could not resynchronise" in str(finished)
        assert "did not happen" not in str(finished) and "could not resynchronise" in driver.state.message
        await driver.close()

    asyncio.run(scenario())


def test_resume_guard_runs_without_holding_the_ordinary_slot():
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        release = asyncio.Event()

        async def blocking_guard():
            await release.wait()

        task = asyncio.create_task(driver.resume(guard=blocking_guard))
        await settle(6)
        assert not driver._ordinary_lock.locked() and driver._pending is None   # slot free during the guard
        release.set()
        await _advance_slow(fake, clock, 3)
        result = await task
        assert result.outcome == "confirmed" and driver.state.status == "printing"
        await driver.close()

    asyncio.run(scenario())


def test_w1_lock_timeout_leaves_the_job_state_unchanged():
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        assert driver._write_lock.acquire(timeout=1.0)      # hold the priority write lock
        try:
            with pytest.raises(PrinterError) as err:
                await driver.cancel()
        finally:
            driver._write_lock.release()
        assert "could not write to the printer in time" in str(err.value)          # W1
        assert driver.state.status == "printing" and driver._control_intent == ""
        assert not driver._job_state_unknown and driver._sd_print_active
        assert not any(r.startswith("M524") for r in fake.received)
        await driver.close()

    asyncio.run(scenario())


def test_halt_and_m112_during_resync_keep_their_truth_not_l2():
    async def scenario():
        for fatal in (True, False):
            fake = FakeMarlin(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
            clock = FakeClock()
            driver = make_driver(fake, clock=clock)
            assert await connect(driver, clock)
            await quiesce(driver, stop_poller=True)
            await driver.start_print("BIG.GCO")
            fake.begin_sd_dwell(75)
            task = asyncio.create_task(driver.cancel())
            await _advance_slow(fake, clock, 3)
            background = driver._control_task
            if fatal:
                driver._handle_line("Error:Printer halted. kill() called!")
            else:
                assert (await driver.emergency_stop()).outcome == "sent"
            await _advance_slow(fake, clock, 4)
            finished = await background
            assert isinstance(finished, PrinterError)
            assert "could not resynchronise" not in str(finished) and "did not happen" not in str(finished)
            assert str(finished) == driver.state.message          # the halt/emergency truth survives
            assert not any(a.key == "lost_reply" for a in driver.state.alerts)
            assert driver.state.status == ("error" if fatal else "offline")
            await settle(3)
            await asyncio.gather(task, return_exceptions=True)
            await driver.close()

    asyncio.run(scenario())


def test_detached_error_reply_to_m25_adds_control_unconfirmed():
    class ErrorM25Fake(FakeMarlin):
        def _execute_m(self, code, params, rest, body):
            if code == 25:
                self._emit('echo:Unknown command: "M25"')
                self._emit(self._ok())
                return
            super()._execute_m(code, params, rest, body)

    async def scenario():
        fake = ErrorM25Fake(files=[("BIG.GCO", 10_000_000)], busy_interval_s=2.0)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("BIG.GCO")
        fake.begin_sd_dwell(20)
        task = asyncio.create_task(driver.pause())
        await _advance_slow(fake, clock, 17)
        sent = await task
        assert sent.outcome == "sent"                     # detached before the error reply arrives
        await _advance_slow(fake, clock, 8)
        assert any(a.key == "control_unconfirmed" and "pause was sent but not confirmed" in a.text
                   for a in driver.state.alerts)
        assert driver.state.status == "printing"          # honest restore still applies
        await driver.close()

    asyncio.run(scenario())


def test_list_files_superseded_by_ep_cancel_unwinds_silently():
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)], busy_interval_s=2.0)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        await driver.start_print("TEST.GCO")
        listing = await driver.list_files()
        assert listing and driver._listing == listing
        fake.begin_sd_dwell(20)
        list_task = asyncio.create_task(driver.list_files())     # M21 held behind the dwell
        await settle(4)
        assert driver._pending is not None and driver._pending.command == "M21"
        cancel_task = asyncio.create_task(driver.cancel())
        await _advance_slow(fake, clock, 30)
        assert await list_task == listing                        # silent unwind: old listing, no error
        assert driver.state.status == "cancelled"
        await cancel_task
        await driver.close()

    asyncio.run(scenario())


def test_seed_send_superseded_ends_silently_without_starting_the_poller():
    async def scenario():
        fake = FakeMarlin(files=[("TEST.GCO", 10000)])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        orig = driver._send_ordinary

        async def superseded(command, *a, **kw):
            return marlin_mod.CommandOutcome("superseded", command, [], "")

        driver._send_ordinary = superseded
        await driver._after_connect(driver._generation)          # must not raise, log-as-error or poll
        assert driver._poller_task is None
        driver._send_ordinary = orig
        await driver.close()

    asyncio.run(scenario())
