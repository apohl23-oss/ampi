"""Lifetime print hours: a Moonraker printer shows the totals of Moonraker's job history (/server/history/totals) as
its own counters, read when AMPI connects and again after a print ends; a printer without such a counter (Bambu,
RepRapFirmware) keeps the hours entered in the settings, and the hub adds the hours AMPI recorded to them. The
maintenance counters stay as they are."""

import asyncio
import math

import pytest

from ampi import config
from ampi.hub import Hub
from ampi.model import PrinterState
from ampi.printers import moonraker
from ampi.printers.base import PrinterError
from ampi.printers.demo import DEMO_PRINTERS, DemoPrinter
from ampi.printers.moonraker import MoonrakerPrinter

# What Moonraker answers (job_totals as in moonraker/components/history.py): seconds and millimetres
TOTALS = {"result": {"job_totals": {"total_jobs": 67, "total_time": 692755.0, "total_print_time": 626667.5,
                                    "total_filament_used": 1396619.0, "longest_job": 51234.0,
                                    "longest_print": 49876.0},
                     "auxiliary_totals": []}}


def printer(answers) -> MoonrakerPrinter:
    """A Moonraker printer whose requests are answered from answers (path -> dict or exception)."""
    driver = MoonrakerPrinter({"id": "k1", "name": "Klipper", "host": "localhost"}, lambda s: None)
    driver.paths = []

    async def request(method, path, **kwargs):
        driver.paths.append(path)
        answer = answers.get(path)
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            raise AssertionError(path)
        return answer

    driver._request = request
    return driver


# --- Moonraker: the history totals ---------------------------------------------------------------------------
def test_the_history_totals_become_the_printers_counters():
    driver = printer({"/server/history/totals": TOTALS})
    asyncio.run(driver._load_totals())
    assert driver.state.totals == {"filament_m": 1396.6, "print_h": 174.1}


def test_they_stay_when_the_status_is_applied_again():
    driver = printer({"/server/history/totals": TOTALS})

    async def scenario():
        await driver._load_totals()
        driver._status = {"print_stats": {"state": "standby", "filename": ""}}
        driver.refresh()

    asyncio.run(scenario())
    assert driver.state.totals == {"filament_m": 1396.6, "print_h": 174.1}


@pytest.mark.parametrize("answer", [
    PrinterError("Printer reported error 404: Not Found"),     # [history] not loaded
    {"result": {}},
    {"result": {"job_totals": {"total_print_time": None, "total_filament_used": 10.0}}},
    {"result": {"job_totals": {"total_print_time": -5.0, "total_filament_used": 10.0}}},
    {"result": {"job_totals": {"total_print_time": math.inf, "total_filament_used": 10.0}}},
    {"result": {"job_totals": {"total_print_time": "x", "total_filament_used": 10.0}}},
])
def test_without_usable_totals_nothing_is_shown(answer):
    driver = printer({"/server/history/totals": answer})
    asyncio.run(driver._load_totals())
    assert driver.state.totals is None


def test_the_totals_are_read_again_after_a_print_ends(monkeypatch):
    monkeypatch.setattr(moonraker, "TOTALS_DELAY_S", 0)
    later = {"result": {"job_totals": {"total_print_time": 630267.5, "total_filament_used": 1406619.0}}}
    answers = {"/server/history/totals": TOTALS}
    driver = printer(answers)

    async def scenario():
        await driver._load_totals()
        driver._status = {"print_stats": {"state": "printing", "filename": ""}}
        driver.refresh()
        assert driver._totals_task is None                  # nothing while it prints
        answers["/server/history/totals"] = later
        driver._status["print_stats"]["state"] = "complete"
        driver.refresh()
        await driver._totals_task
        driver.refresh()                                     # the next report starts no second read
        assert driver._totals_task.done()

    asyncio.run(scenario())
    assert driver.state.totals == {"filament_m": 1406.6, "print_h": 175.1}
    assert driver.paths.count("/server/history/totals") == 2


def test_a_print_that_never_ran_does_not_read_them_again():
    driver = printer({"/server/history/totals": TOTALS})

    async def scenario():
        driver._status = {"print_stats": {"state": "standby", "filename": ""}}
        driver.refresh()
        driver._status["print_stats"]["state"] = "complete"     # e.g. the first report after a restart
        driver.refresh()

    asyncio.run(scenario())
    assert driver._totals_task is None and driver.paths == []


# --- Hours entered for a printer without a counter -----------------------------------------------------------
@pytest.mark.parametrize("value, kept", [
    (2500, 2500.0), ("2500", 2500.0), ("2500,5", 2500.5), (12.34, 12.3),
    (None, None), ("", None), (0, None), (-3, None), ("viel", None), (2_000_000, None), (float("nan"), None),
])
def test_the_entered_hours_are_kept_for_bambu(value, kept):
    stored = config.normalize_printer({"name": "X1C", "type": "bambu", "host": "192.168.1.50",
                                       "print_hours_before": value}, set())
    assert stored.get("print_hours_before") == kept


def test_reprap_keeps_them_and_moonraker_does_not():
    duet = config.normalize_printer({"type": "reprap", "host": "192.168.1.50", "print_hours_before": 900}, set())
    klipper = config.normalize_printer({"type": "moonraker", "host": "192.168.1.50", "print_hours_before": 900},
                                       set())
    assert duet["print_hours_before"] == 900.0
    assert "print_hours_before" not in klipper          # it has its own counter


def test_the_hub_adds_the_hours_ampi_recorded(tmp_path):
    hub = Hub(tmp_path)
    hub.config.data["printers"] = [{"id": "x1c", "name": "X1C", "type": "bambu", "print_hours_before": 2500.0},
                                   {"id": "a1", "name": "A1 mini", "type": "bambu"}]
    hub.maintenance.add_hours("x1c", 1.25)
    hub.maintenance.add_hours("x1c", 2.5)
    assert hub.print_hours("x1c") == {"entered_h": 2500.0, "recorded_h": 3.8}
    assert hub.print_hours("a1") is None                 # nothing entered: no line
    assert hub.print_hours("unknown") is None
    assert hub.maintenance.status("x1c")["print_hours"] == 3.8      # the maintenance counter as it was


def test_the_browser_gets_them_with_the_state(tmp_path):
    hub = Hub(tmp_path)
    hub.config.data["printers"] = [{"id": "x1c", "name": "X1C", "type": "bambu", "print_hours_before": 2500.0}]
    hub.maintenance.add_hours("x1c", 4.0)
    sent = []

    async def broadcast(message):
        sent.append(message)

    hub.broadcast = broadcast

    async def scenario():
        hub.states["x1c"] = PrinterState("x1c", "X1C", "bambu")
        hub._flush_state("x1c")
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert sent[-1]["printer"]["print_hours"] == {"entered_h": 2500.0, "recorded_h": 4.0}


# --- The demo printers show both -------------------------------------------------------------------------------
def test_the_demo_shows_a_counter_and_entered_hours():
    x1c = config.normalize_printer(next(p for p in DEMO_PRINTERS if p["id"] == "demo-x1c"), set())
    assert x1c["print_hours_before"] == 2500.0
    u1 = DemoPrinter(next(p for p in DEMO_PRINTERS if p["id"] == "demo-u1"), lambda s: None)
    bambu = DemoPrinter(x1c, lambda s: None)
    assert u1.state.totals["print_h"] > 0 and bambu.state.totals is None


# --- Bambu: the usage hours of newer firmware ----------------------------------------------------------------
@pytest.mark.parametrize("printer_block, expected", [
    ({"print_time": 1525}, {"print_h": 1525.0}),               # X1C 01.12.01.00: the same as on its screen
    ({"print_time": 138, "info": "0"}, {"print_h": 138.0}),    # A1 mini 01.09.00.00
    (None, None),                                               # A1 mini 01.08.01.00 sends no printer block
    ({"info": "0"}, None),
    ({"print_time": -1}, None),
    ({"print_time": "x"}, None),
])
def test_newer_bambu_firmware_reports_its_usage_hours(printer_block, expected):
    from ampi.printers.bambu import map_report, merge_report

    store: dict = {}
    message = {"print": {"gcode_state": "IDLE", **({"printer": printer_block} if printer_block is not None else {})}}
    merge_report(store, message)
    merge_report(store, {"print": {"nozzle_temper": 25.0}})        # a later partial report keeps it
    state = PrinterState("x1c", "X1C", "bambu")
    map_report(state, store, "x1")
    assert state.totals == expected


def test_a_printers_own_counter_wins_over_entered_hours(tmp_path):
    hub = Hub(tmp_path)
    hub.config.data["printers"] = [{"id": "x1c", "name": "X1C", "type": "bambu", "print_hours_before": 2500.0}]
    sent = []

    async def broadcast(message):
        sent.append(message)

    hub.broadcast = broadcast

    async def scenario():
        state = PrinterState("x1c", "X1C", "bambu")
        state.totals = {"print_h": 1525.0}
        hub.states["x1c"] = state
        hub._flush_state("x1c")
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert sent[-1]["printer"]["totals"] == {"print_h": 1525.0} and sent[-1]["printer"]["print_hours"] is None


def test_the_demo_a1_mini_reports_its_hours():
    a1 = DemoPrinter(next(p for p in DEMO_PRINTERS if p["id"] == "demo-a1mini"), lambda s: None)
    a1.refresh()
    assert a1.state.totals == {"print_h": 412.0}
