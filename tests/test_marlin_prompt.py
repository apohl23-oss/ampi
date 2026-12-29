"""B14: Marlin host prompts (prompt_end / prompt_begin / prompt_button / prompt_show) become one
alert, information-only prompts raise none, and the alert goes once the print moved on."""

import asyncio

import pytest

from ampi import i18n, usb
from tests.fake_marlin import FakeMarlin
from tests.test_marlin_driver import FakeClock, connect, make_driver, quiesce

# Lines as the bench board (Marlin 2.1, HOST_PROMPT_SUPPORT) sent them after M24 and for a question.
RESUMING_SD = ["//action:prompt_end", "//action:prompt_begin Resuming SD", "//action:prompt_button Dismiss",
               "//action:prompt_show"]
RUNOUT = ["//action:prompt_end", "//action:prompt_begin FilamentRunout T0", "//action:prompt_button PurgeMore",
          "//action:prompt_button Continue", "//action:prompt_show"]


@pytest.fixture(autouse=True)
def free_port_holder(monkeypatch):
    """The fake port "FAKE" has no owner Linux could look up; the ownership check has its own tests."""
    monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "free")


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


def prompt_alert(driver):
    return next((a for a in driver.state.alerts if a.key == "prompt"), None)


def run(body):
    async def scenario():
        fake = FakeMarlin()
        clock = FakeClock()
        driver = make_driver(fake, clock=clock)
        assert await connect(driver, clock)
        await quiesce(driver, stop_poller=True)
        written = []
        orig_write = fake.write

        def rec(data):
            written.append(data.decode() if isinstance(data, bytes) else data)
            return orig_write(data)

        fake.write = rec
        await body(driver, written)
        assert not any("M876" in w for w in written)        # AMPI never answers a prompt
        await driver.close()
    asyncio.run(scenario())


def feed(driver, lines):
    for line in lines:
        driver._handle_line(line)


def test_information_prompt_after_m24_raises_no_alert():
    async def body(driver, written):
        feed(driver, RESUMING_SD)
        assert prompt_alert(driver) is None
        assert driver.state.prompt is None
    run(body)


def test_question_prompt_is_one_alert_with_its_text_and_buttons():
    async def body(driver, written):
        feed(driver, RUNOUT)
        alert = prompt_alert(driver)
        assert alert is not None and alert.level == "warn"
        assert "FilamentRunout T0 [PurgeMore / Continue]" in alert.text
        assert "prompt_show" not in alert.text
    run(body)


def test_prompt_end_clears_the_alert():
    async def body(driver, written):
        feed(driver, RUNOUT)
        driver._handle_line("//action:prompt_end")
        assert prompt_alert(driver) is None
    run(body)


def test_alert_goes_when_the_sd_print_moves_past_the_prompt():
    async def body(driver, written):
        driver._sd_print_active = True
        feed(driver, ["//action:prompt_begin Pause SD", "//action:prompt_button Resume", "//action:prompt_show"])
        assert prompt_alert(driver) is not None
        driver._prompt_after_report(type("R", (), {"printing": True, "current_bytes": 500})())  # baseline
        driver._prompt_after_report(type("R", (), {"printing": True, "current_bytes": 500})())
        assert prompt_alert(driver) is not None                # still blocked at the same position
        driver._prompt_after_report(type("R", (), {"printing": True, "current_bytes": 580})())
        assert prompt_alert(driver) is None                    # answered at the display or resumed
    run(body)


def test_alert_of_a_print_prompt_goes_when_the_print_ends():
    async def body(driver, written):
        driver._sd_print_active = True
        feed(driver, RUNOUT)
        driver._prompt_after_report(type("R", (), {"printing": False, "current_bytes": None})())
        assert prompt_alert(driver) is None
    run(body)


def test_prompt_caused_by_ampis_own_pause_raises_no_alert():
    async def body(driver, written):
        driver._control_waiting = True                         # a pause/resume/cancel is queued or running
        feed(driver, ["//action:prompt_end", "//action:prompt_begin Pause SD", "//action:prompt_button Resume",
                      "//action:prompt_show"])
        driver._control_waiting = False
        assert prompt_alert(driver) is None
    run(body)


def test_new_connection_drops_an_old_prompt_alert():
    async def body(driver, written):
        feed(driver, RUNOUT)
        driver._reset_connection_state()
        assert prompt_alert(driver) is None
    run(body)
