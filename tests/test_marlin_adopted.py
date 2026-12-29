"""Stage C B12: a print found after Connect (adopted print) gets its file name via M27 C and
ends as finished after 'Done printing file'."""

import asyncio

import pytest

from ampi import i18n, usb
from ampi.hub import Hub
from ampi.printers import marlin as marlin_mod
from ampi.printers.marlin_reports import parse_m27_c
from ampi.records import RESULTS
from tests.fake_marlin import FakeMarlin
from tests.test_marlin_driver import FakeClock, advance_both, connect, make_driver, opened, quiesce, settle


@pytest.fixture(autouse=True)
def free_port_holder(monkeypatch):
    """The fake port "FAKE" has no owner Linux could look up; the ownership check has its own tests."""
    monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "free")


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


class CurrentFileFake(FakeMarlin):
    """Answers M27 C with the selected file's 8.3 name and long name (bench reply forms)."""

    def _execute_m(self, code, params, rest, body):
        if code == 27 and "C" in str(body).upper().split():
            if self._selected is None or not self._sd_present:
                self._emit("Current file: (no file)")
            else:
                entry = next((f for f in self.files if f[0] == self._selected[0]), None)
                long_name = entry[2] if entry and entry[2] else entry[0] if entry else self._selected[0]
                self._emit(f"Current file: {self._selected[0]} {long_name}")
            self._emit(self._ok())
            return
        super()._execute_m(code, params, rest, body)


class OldFirmwareFake(CurrentFileFake):
    """Marlin 1.x identity (old FIRMWARE_NAME, long-name caps off) -- M27 C must never be asked."""

    def _m115_lines(self):
        lines = list(super()._m115_lines())
        lines[0] = ("FIRMWARE_NAME:Marlin V1; Sprinter/grbl mashup for gen6 PROTOCOL_VERSION:1.0 "
                    "MACHINE_TYPE:3D Printer EXTRUDER_COUNT:1")
        return lines


def test_parse_m27_c_forms():
    assert parse_m27_c("Current file: (no file)") is None
    assert parse_m27_c("Current file: AMPITEST.GCO a long file name.gcode") == "a long file name.gcode"
    assert parse_m27_c("Current file: AMPITEST.GCO") == "AMPITEST.GCO"
    assert parse_m27_c("SD printing byte 1/2") is None


def test_adopted_print_gets_long_name_from_m27_c():
    async def scenario():
        fake = CurrentFileFake(files=[("AMPITEST.GCO", 20000, "a long file name.gcode")])
        fake.start_print_at_board("AMPITEST.GCO")
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver)
        assert driver.state.status == "printing"
        assert driver.state.filename == "a long file name.gcode"
        assert "M27 C" in fake.received
        await driver.close()
    asyncio.run(scenario())


def test_old_firmware_is_never_asked_m27_c():
    async def scenario():
        fake = OldFirmwareFake(files=[("AMPITEST.GCO", 20000, "a long file name.gcode")],
                               caps={"LONG_FILENAME": False, "EXTENDED_M20": False})
        fake.start_print_at_board("AMPITEST.GCO")
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver)
        assert driver.state.status == "printing"
        assert driver.state.filename == ""
        assert "M27 C" not in fake.received
        await driver.close()
    asyncio.run(scenario())


def test_adopted_print_ends_finished_after_done_printing_file():
    async def scenario():
        fake = CurrentFileFake(files=[("AMPITEST.GCO", 20000, "a long file name.gcode")])
        fake.start_print_at_board("AMPITEST.GCO")      # half printed (10000 of 20000 bytes)
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver)
        assert driver.state.status == "printing" and driver.state.filename == "a long file name.gcode"
        fake.advance(11.0)                              # EOF: 'Done printing file' from the board
        for _ in range(40):
            await advance_both(fake, clock, 1.0)
            await settle(2)
            if driver.state.status == "complete":
                break
        assert driver.state.status == "complete"        # finished, not unknown/standby
        assert driver.state.filename == "a long file name.gcode"
        await driver.close()
    asyncio.run(scenario())


def test_unsolicited_report_revealing_a_print_learns_the_name_via_m27_c():
    async def scenario():
        fake = CurrentFileFake(files=[("AMPITEST.GCO", 20000, "a long file name.gcode")])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        fake.start_print_at_board("AMPITEST.GCO")
        driver._handle_line("SD printing byte 10000/20000")   # unsolicited report reveals the print
        for _ in range(100):
            await settle(2)
            if driver.state.filename:
                break
        assert driver.state.status == "printing"
        assert driver.state.filename == "a long file name.gcode"
        assert "M27 C" in fake.received
        await driver.close()
    asyncio.run(scenario())


async def _hub_with_fake(tmp_path, monkeypatch, fake, clock):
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
    return hub, driver


async def _run_to_finish(fake, clock, driver):
    fake.advance(11.0)
    for _ in range(60):
        await advance_both(fake, clock, 1.0)
        await settle(3)
        if driver.state.status == "complete":
            break
    await settle(10)                       # let the hub's event tasks run


def test_hub_adopted_print_starts_and_finishes_with_the_long_name(tmp_path, monkeypatch):
    async def scenario():
        fake = CurrentFileFake(files=[("AMPITEST.GCO", 20000, "a long file name.gcode")])
        fake.start_print_at_board("AMPITEST.GCO")
        clock = FakeClock()
        hub, driver = await _hub_with_fake(tmp_path, monkeypatch, fake, clock)
        await quiesce(driver)
        await settle(10)
        job = hub.jobs.current("m1")
        assert job is not None and job["file"] == "a long file name.gcode"
        await _run_to_finish(fake, clock, driver)
        assert driver.state.status == "complete"
        assert hub.jobs.current("m1") is None
        record = hub.jobs.recent(1)[0]
        assert record["result"] == RESULTS["print_finished"] and record["file"] == "a long file name.gcode"
        await hub.stop()
    asyncio.run(scenario())


def test_hub_ampi_started_print_finishes_finished_not_unknown(tmp_path, monkeypatch):
    async def scenario():
        fake = CurrentFileFake(files=[("SMALL.GCO", 3000)])
        clock = FakeClock()
        hub, driver = await _hub_with_fake(tmp_path, monkeypatch, fake, clock)
        await quiesce(driver)
        await driver.start_print("SMALL.GCO")
        await settle(10)
        job = hub.jobs.current("m1")
        assert job is not None and job["file"] == "SMALL.GCO"
        fake._print_pos = 2500.0
        await _run_to_finish(fake, clock, driver)
        assert driver.state.status == "complete"
        record = hub.jobs.recent(1)[0]
        assert record["result"] == RESULTS["print_finished"] and record["file"] == "SMALL.GCO"
        await hub.stop()
    asyncio.run(scenario())


def test_adopt_name_failure_does_not_stick_the_publish_gate():
    async def scenario():
        fake = CurrentFileFake(files=[("AMPITEST.GCO", 20000, "a long file name.gcode")])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        published = []
        driver.on_update = lambda state: published.append(state.status)

        async def exploding_fetch(generation):
            raise RuntimeError("synthetic M27 C failure")

        driver._fetch_current_file = exploding_fetch
        fake.start_print_at_board("AMPITEST.GCO")
        driver._handle_line("SD printing byte 10000/20000")   # schedules the adopt task
        for _ in range(100):
            await settle(2)
            if driver._adopt_name_task is None and not driver._name_pending:
                break
        assert driver._name_pending is False
        driver.publish()
        assert published and published[-1] == "printing"      # gate open again after the failure
        await driver.close()
    asyncio.run(scenario())


def test_m27_c_waits_for_a_queued_or_running_control_command():
    """Stage B + C merge: the name query never slips ahead of a queued pause/resume/cancel."""
    async def scenario():
        fake = CurrentFileFake(files=[("AMPITEST.GCO", 20000, "a long file name.gcode")])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        fake.start_print_at_board("AMPITEST.GCO")
        driver._control_waiting = True                     # what _start_control sets before its task runs
        assert await driver._fetch_current_file(driver._generation) == ""
        assert "M27 C" not in fake.received
        driver._control_waiting = False
        assert await driver._fetch_current_file(driver._generation) == "a long file name.gcode"
        assert "M27 C" in fake.received
        await driver.close()
    asyncio.run(scenario())
