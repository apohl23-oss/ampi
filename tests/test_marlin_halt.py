"""Stage C B10: halt-reason classification (marlin_halt) and the driver hooks that store it."""

import asyncio
import logging

import pytest

from ampi import i18n, usb
from ampi.printers.base import PrinterError
from ampi.printers.marlin_halt import HaltReason, classify, message
from tests.fake_marlin import FakeMarlin
from tests.test_marlin_driver import FakeClock, connect, make_driver, quiesce, settle

OLD_BLOCK = (
    "Error:0",
    ": Extruder switched off. MINTEMP triggered !",
    "Error:Printer stopped due to errors. Fix the error and use M999 to restart. "
    "(Temperature is reset. Set it after restarting)",
)
NEW_BLOCK = (
    "Error:Heating failed, system stopped! Heater_ID: E0",
    "echo:E0 HEATING FAILED",
    "Error:Printer halted. kill() called!",
    "//action:kill",
)


@pytest.fixture(autouse=True)
def free_port_holder(monkeypatch):
    """The fake port "FAKE" has no owner Linux could look up; the ownership check has its own tests."""
    monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "free")


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


# --- classify: every wire form -------------------------------------------------


def test_classify_21_heating_failed_nozzle_and_bed():
    reason = classify(NEW_BLOCK)
    assert (reason.kind, reason.heater, reason.old_firmware_stop) == ("heating_failed", "nozzle", False)
    assert reason.raw.startswith("Error:Heating failed")
    bed = classify(["Error:Heating failed, system stopped! Heater_ID: bed", "Error:Printer halted. kill() called!"])
    assert (bed.kind, bed.heater) == ("heating_failed", "bed")


def test_classify_21_runaway_malfunction_maxtemp_mintemp():
    assert classify(["Error:Thermal Runaway, system stopped! Heater_ID: E1"]).heater == "nozzle 2"
    assert classify(["Error:Thermal Runaway, system stopped! Heater_ID: E1"]).kind == "thermal_runaway"
    assert classify(["Error:Thermal Malfunction, system stopped! Heater_ID: chamber"]).kind == "thermal_malfunction"
    assert classify(["Error:Thermal Malfunction, system stopped! Heater_ID: chamber"]).heater == "chamber"
    assert classify(["Error:MAXTEMP triggered, system stopped! Heater_ID: E0"]).kind == "maxtemp"
    assert classify(["Error:MINTEMP triggered, system stopped! Heater_ID: -1"]).heater == "bed"
    assert classify(["Error:MINTEMP triggered, system stopped! Heater_ID: -1"]).kind == "mintemp"
    # redundant prefix and other heater ids
    other = classify(["Error:Heating failed, system stopped! redundant Heater_ID: probe"])
    assert other.heater == "other"


def test_classify_redundant_sensor_mismatch():
    reason = classify(["Error:Heater switched off. Temperature difference between temp sensors is too high !"])
    assert reason.kind == "sensor_mismatch"
    assert "disagree too much" in message(reason)


def test_classify_kill_only_and_unknown():
    killed = classify(["Error:Printer halted. kill() called!"])
    assert killed.kind == "killed" and killed.raw.startswith("Error:Printer halted")
    unknown = classify(["Error:Something odd happened"])
    assert unknown.kind == "unknown" and unknown.raw == "Error:Something odd happened"
    assert classify([]).kind == "unknown" and classify([]).raw == ""


def test_classify_old_10_block_with_and_without_stopped_line():
    reason = classify(OLD_BLOCK)
    assert (reason.kind, reason.heater, reason.old_firmware_stop) == ("mintemp", "nozzle", True)
    assert "MINTEMP" in reason.raw
    bare = classify(OLD_BLOCK[:2])
    assert (bare.kind, bare.heater, bare.old_firmware_stop) == ("mintemp", "nozzle", False)
    bed = classify(["Error:-1", "Temperature heated bed switched off. MAXTEMP triggered !!"])
    assert (bed.kind, bed.heater) == ("maxtemp", "bed")


def test_classify_is_case_and_space_tolerant_and_specific_wins_over_kill():
    reason = classify(["error:  heating FAILED, system stopped!  Heater_ID:   e0",
                       "Error:Printer halted. kill() called!"])
    assert reason.kind == "heating_failed" and reason.heater == "nozzle"


# --- message --------------------------------------------------------------------


def test_message_kill_recovery_and_old_stop_recovery():
    kill = message(classify(NEW_BLOCK))
    assert "Heating failed, affected: Nozzle" in kill
    assert kill.endswith("Switch it off at the power switch, then connect again.")
    old = message(classify(OLD_BLOCK))
    assert "MINTEMP, affected: Nozzle" in old
    assert old.endswith("Fix the cause first, then restart the printer (switch it off and on) and connect again.")
    generic = message(HaltReason())
    assert generic == ("The printer stopped with a fatal error. "
                       "Switch it off at the power switch, then connect again.")


# --- driver hooks -----------------------------------------------------------------


class BootHaltFake(FakeMarlin):
    """Emits the old-firmware halt block as soon as the port opens (every boot, capture-creality-v1)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._open = False

    def open(self):
        super().open()
        self.emit_halt_block(OLD_BLOCK)


def test_driver_boot_halt_stores_mintemp_reason(caplog):
    async def scenario():
        clock = FakeClock()
        driver = make_driver(BootHaltFake(), clock=clock)
        with caplog.at_level(logging.INFO, logger="ampi.printers.marlin"):
            with pytest.raises(PrinterError):
                await connect(driver, clock)
            await settle(4)
        assert "MINTEMP" in driver.state.error
        assert "MINTEMP, affected: Nozzle" in driver.state.message
        assert "Fix the cause first" in driver.state.message
        fatal = [a for a in driver.state.alerts if a.key == "fatal"]
        assert len(fatal) == 1 and fatal[0].text == driver.state.message
        assert "Marlin halted: mintemp" in caplog.text and "MINTEMP" in caplog.text
        assert caplog.text.count("Marlin halted:") == 1      # once, after the greeting (item 4)
        await driver.close()
    asyncio.run(scenario())


def test_driver_mid_command_halt_stores_heating_failed_kill_recovery():
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        task = asyncio.create_task(driver._send_ordinary("G4 S100"))
        await settle(4)
        fake.emit_halt_block(NEW_BLOCK)
        await settle(8)
        outcome = await task
        assert outcome.outcome == "halted"
        assert "Heating failed" in driver.state.error
        assert "Heating failed, affected: Nozzle" in driver.state.message
        assert driver.state.message.endswith("Switch it off at the power switch, then connect again.")
        await driver.close()
    asyncio.run(scenario())


def test_driver_halt_line_after_the_window_does_not_change_the_message():
    async def scenario():
        clock = FakeClock()
        driver = make_driver(FakeMarlin(), clock=clock)
        driver._sm.halt("test")
        driver._fatal_halt("Error:Something odd happened")
        before = driver.state.message
        assert "Something odd happened" in before
        await clock.advance(3.0)
        # A more specific line inside the window would refine; after it, it must not.
        driver._handle_line("Error:MINTEMP triggered, system stopped! Heater_ID: E0")
        await settle(2)
        assert driver.state.message == before
        await driver.close()
    asyncio.run(scenario())


def test_classify_heater_id_heated_bed_words():
    reason = classify(["Error:Heating failed, system stopped! Heater_ID: heated bed"])
    assert (reason.kind, reason.heater) == ("heating_failed", "bed")


async def _halted_driver(first_line):
    fake = FakeMarlin()
    clock = FakeClock()
    driver = make_driver(fake, clock=clock)
    assert await connect(driver, clock)
    await quiesce(driver, stop_poller=True)
    driver._sm.halt("test")
    driver._fatal_halt(first_line)
    return fake, clock, driver


def test_driver_refines_within_window_after_connect():
    async def scenario():
        fake, clock, driver = await _halted_driver("Error:Something odd happened")
        assert "Something odd happened" in driver.state.message
        driver._handle_line("Error:MINTEMP triggered, system stopped! Heater_ID: E0")
        assert "MINTEMP, affected: Nozzle" in driver.state.message
        assert "MINTEMP" in driver.state.error
        await driver.close()
    asyncio.run(scenario())


def test_driver_unrelated_second_specific_line_keeps_first_reason():
    async def scenario():
        fake, clock, driver = await _halted_driver(
            "Error:Heating failed, system stopped! Heater_ID: E0")
        before = driver.state.message
        driver._handle_line("Error:Thermal Runaway, system stopped! Heater_ID: E1")
        assert driver.state.message == before
        await driver.close()
    asyncio.run(scenario())


def test_driver_same_kind_second_line_adds_the_heater():
    async def scenario():
        fake, clock, driver = await _halted_driver("Error:Heating failed, system stopped!")
        assert "affected: other heater" in driver.state.message
        driver._handle_line("echo:E0 HEATING FAILED")
        assert "affected: Nozzle" in driver.state.message
        await driver.close()
    asyncio.run(scenario())


def test_driver_stays_online_on_an_idle_fan_speed_error_and_a_maxtemp_data_line():
    """Bench catalogue 2026-12-31: idle, Marlin carries on after Error:Fan speed; M360 names MaxTemp as data only."""
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        for line in ("Error:Fan speed E0", "//action:notification Fan speed fault", "Config:Extr.1:MaxTemp:275"):
            driver._handle_line(line)
        assert driver._sm.state != "HALTED"
        assert driver.state.online and driver.state.status != "error"
        assert driver._display_text == "Fan speed fault"
        await driver.close()
    asyncio.run(scenario())
