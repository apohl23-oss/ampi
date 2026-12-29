"""B15: a Marlin print stays one job through pause, resume and cancel although the driver shows
"unknown" while each command waits for its confirming M27; the poll names an adopted print first."""

import asyncio

import pytest

from ampi import i18n, usb
from ampi.records import RESULTS
from tests.test_marlin_adopted import CurrentFileFake, _hub_with_fake
from tests.test_marlin_driver import FakeClock, connect, make_driver, quiesce, settle


@pytest.fixture(autouse=True)
def free_port_holder(monkeypatch):
    """The fake port "FAKE" has no owner Linux could look up; the ownership check has its own tests."""
    monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "free")


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


def test_pause_resume_cancel_is_one_job_with_result_cancelled(tmp_path, monkeypatch):
    async def scenario():
        fake = CurrentFileFake(files=[("SMALL.GCO", 30000)])
        clock = FakeClock()
        hub, driver = await _hub_with_fake(tmp_path, monkeypatch, fake, clock)
        await quiesce(driver)
        await driver.start_print("SMALL.GCO")
        await settle(10)
        job = hub.jobs.current("m1")
        assert job is not None and job["file"] == "SMALL.GCO"
        uid = job["uid"]
        fake.advance(2.0)
        await driver.pause()
        await settle(10)
        assert driver.state.status == "paused" and hub.jobs.current("m1")["uid"] == uid
        fake.advance(1.0)
        await driver.resume()
        await settle(10)
        assert driver.state.status == "printing" and hub.jobs.current("m1")["uid"] == uid
        await driver.cancel()
        await settle(10)
        assert driver.state.status == "cancelled"
        assert hub.jobs.current("m1") is None
        records = hub.jobs.recent(10)
        assert len(records) == 1
        assert records[0]["result"] == RESULTS["print_cancelled"] and records[0]["file"] == "SMALL.GCO"
        await hub.stop()
    asyncio.run(scenario())


def test_poll_that_finds_an_adopted_print_publishes_it_with_its_name():
    async def scenario():
        fake = CurrentFileFake(files=[("AMPITEST.GCO", 20000, "a long file name.gcode")])
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        published = []
        driver.on_update = lambda state: published.append((state.status, state.filename))
        fake.start_print_at_board("AMPITEST.GCO")
        await driver._poll_m27(driver._generation)
        for _ in range(100):
            await settle(2)
            if driver._adopt_name_task is None:
                break
        printing = [p for p in published if p[0] == "printing"]
        assert printing and printing[0][1] == "a long file name.gcode"
        await driver.close()
    asyncio.run(scenario())


def test_halt_during_a_print_ends_the_job_as_error_with_the_reason(tmp_path, monkeypatch):
    """B16: the halt block drops the link; the job still ends as an error, at once."""
    async def scenario():
        fake = CurrentFileFake(files=[("SMALL.GCO", 30000)])
        clock = FakeClock()
        hub, driver = await _hub_with_fake(tmp_path, monkeypatch, fake, clock)
        await quiesce(driver)
        await driver.start_print("SMALL.GCO")
        await settle(10)
        assert hub.jobs.current("m1") is not None
        for line in ("Error:Heating failed, system stopped! Heater_ID: E0", "echo:E0 HEATING FAILED",
                     "Error:Printer halted. kill() called!", "//action:kill"):
            driver._handle_line(line)
        await settle(10)
        assert driver.state.status == "error" and not driver.state.online
        assert hub.jobs.current("m1") is None
        record = hub.jobs.recent(1)[0]
        assert record["result"] == RESULTS["print_error"] and record["file"] == "SMALL.GCO"
        await hub.stop()
    asyncio.run(scenario())
