"""Stage C B11: //action lines are display/status text, not warnings (marlin_actions + driver)."""

import asyncio
import json
import logging
from pathlib import Path

import pytest

from ampi import i18n, usb
from ampi.printers.marlin_actions import DISPLAY, IMPORTANT, OTHER, STATUS, classify_action
from tests.fake_marlin import FakeMarlin
from tests.test_marlin_driver import FakeClock, connect, make_driver, quiesce, settle


@pytest.fixture(autouse=True)
def free_port_holder(monkeypatch):
    """The fake port "FAKE" has no owner Linux could look up; the ownership check has its own tests."""
    monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "free")


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


def test_classify_action_categories():
    assert classify_action("notification Sleep...") == (DISPLAY, "Sleep...")
    assert classify_action("notification") == (DISPLAY, "")
    for verb in ("start", "pause", "paused", "resume", "resumed", "cancel", "stop", "stopped",
                 "ready", "not_ready", "kill", "prompt_begin x"):
        assert classify_action(verb)[0] == STATUS, verb
    assert classify_action("out_of_filament")[0] == IMPORTANT
    assert classify_action("filament_runout detected")[0] == IMPORTANT
    assert classify_action("probe_failed")[0] == IMPORTANT
    assert classify_action("disconnect")[0] == IMPORTANT
    assert classify_action("some_new_verb") == (OTHER, "some_new_verb")


async def _connected_driver():
    fake = FakeMarlin(files=[("TEST.GCO", 100000)])
    clock = FakeClock()
    driver = make_driver(fake, clock=clock)
    assert await connect(driver, clock)
    await quiesce(driver, stop_poller=True)
    return fake, clock, driver


def test_notification_shows_as_display_text_and_never_overwrites_errors():
    async def scenario():
        fake, clock, driver = await _connected_driver()
        await driver.start_print("TEST.GCO")
        driver.state.message = ""
        driver._handle_line("//action:notification Hello display")
        await settle(3)
        assert driver.state.message == "Hello display"
        assert not [a for a in driver.state.alerts if a.key.startswith("action:")]
        driver._handle_line("//action:notification Later text")
        await settle(3)
        assert driver.state.message == "Later text"          # a later display text replaces it
        driver._handle_line("//action:resume")               # status action sets no message...
        driver._handle_line("//action:notification After resume")
        await settle(3)
        assert driver.state.message == "After resume"        # ...so the next display text still shows
        driver.state.message = "a real error message"          # a real message replaces the display text
        driver._handle_line("//action:notification Should not show")
        await settle(3)
        assert driver.state.message == "a real error message"
        await driver.close()
    asyncio.run(scenario())


def test_repeated_sleep_notifications_log_at_most_once(caplog):
    async def scenario():
        fake, clock, driver = await _connected_driver()
        with caplog.at_level(logging.DEBUG, logger="ampi.printers.marlin"):
            for _ in range(100):
                driver._handle_line("//action:notification Sleep...")
            await settle(3)
        records = [r for r in caplog.records if "Sleep" in r.getMessage()]
        assert len(records) == 1 and records[0].levelno == logging.DEBUG
        assert driver.state.message == "Sleep..."
        assert not [a for a in driver.state.alerts if a.key.startswith("action:")]
        await driver.close()
    asyncio.run(scenario())


def test_resume_and_runout_and_unknown_verbs():
    async def scenario():
        fake, clock, driver = await _connected_driver()
        driver.state.message = ""
        driver._handle_line("//action:resume")
        await settle(3)
        assert not [a for a in driver.state.alerts if a.key.startswith("action:")]
        driver._handle_line("//action:out_of_filament")
        await settle(3)
        alerts = [a for a in driver.state.alerts if a.key.startswith("action:")]
        assert len(alerts) == 1 and alerts[0].level == "warn"
        assert alerts[0].text == "The printer reports a filament runout."
        catalog = json.loads((Path(__file__).resolve().parents[1] / "ampi" / "locales" / "de.json")
                             .read_text(encoding="utf-8"))
        assert catalog["The printer reports a filament runout."] == \
            "Der Drucker meldet, dass das Filament ausgegangen ist."
        driver._handle_line("//action:some_new_verb")
        driver._handle_line("//action:some_new_verb")
        await settle(3)
        unknown = [a for a in driver.state.alerts if a.key == "action:some_new_verb"]
        assert len(unknown) == 1 and unknown[0].level == "info"
        assert "some_new_verb" in unknown[0].text
        await driver.close()
    asyncio.run(scenario())
