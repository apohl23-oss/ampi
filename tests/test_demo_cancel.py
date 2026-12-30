"""Cancelling a print on a demo printer ends its job as cancelled, as on the real printers: Klipper keeps print_stats
"cancelled", a Bambu printer reports FAILED with its cancel code 0300_400C, the Marlin and OctoPrint drivers report
"cancelled". Before, every demo printer went straight to standby, and the job ended as "unknown" (since 0.14)."""

import asyncio
import json

import pytest

from ampi.config import normalize_printer
from ampi.hub import Hub
from ampi.printers import create_driver
from ampi.printers.demo import DEMO_FILES, DEMO_PRINTERS


async def settle():
    await asyncio.sleep(0.05)              # lets the background tasks (job bookkeeping, events) run


def attach(hub, cfg):
    driver = create_driver(json.loads(json.dumps(cfg)), hub._on_state)
    hub.drivers[driver.state.id], hub.states[driver.state.id] = driver, driver.state
    return driver


def demo_cfg(printer_id):
    return next(p for p in DEMO_PRINTERS if p["id"] == printer_id)


def last_result(hub, printer_id):
    return next(j["result"] for j in hub.db.recent_jobs() if j["printer_id"] == printer_id)


@pytest.mark.parametrize("printer_id", ["demo-u1", "demo-voron", "demo-mmu", "demo-x1c", "demo-a1mini",
                                        "demo-a1mini-2"])
def test_a_cancelled_demo_print_ends_its_job_as_cancelled(tmp_path, printer_id):
    async def scenario():
        hub = Hub(tmp_path)
        driver = attach(hub, demo_cfg(printer_id))
        if driver.active:
            await driver.cancel()          # the demo's own print: the monitor first sees the printer idle
        else:
            driver.refresh()
            driver.publish()
        await settle()
        await driver.start_print(next(iter(DEMO_FILES)))
        driver.refresh()
        driver.publish()                   # what the demo's loop does every few seconds
        await settle()
        assert hub.jobs.current(printer_id) is not None
        await driver.cancel()
        await settle()
        assert driver.state.status == "cancelled"
        assert hub.jobs.current(printer_id) is None
        assert last_result(hub, printer_id) == "abgebrochen"
        assert not driver.state.alerts                      # a cancel is no fault: no runout, no print error
        driver.refresh()                   # later reports keep the end, like the real printers
        assert driver.state.status == "cancelled"
        await driver.start_print(next(iter(DEMO_FILES)))
        driver.refresh()
        assert driver.state.status == "printing"            # the next print starts from it
    asyncio.run(scenario())


def test_a_cancelled_print_on_the_demo_marlin_printer_ends_as_cancelled(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = attach(hub, demo_cfg("demo-marlin"))
        await driver.reconnect()           # Connect in the Control tab: idle
        await settle()
        await driver.start_print(driver.SD_FILES[0])
        await settle()
        assert hub.jobs.current(driver.state.id) is not None
        await driver.cancel()
        await settle()
        assert driver.state.status == "cancelled" and driver.state.progress is None
        assert hub.jobs.current(driver.state.id) is None
        assert last_result(hub, driver.state.id) == "abgebrochen"
    asyncio.run(scenario())


def test_a_cancelled_print_on_the_demo_octoprint_printer_ends_as_cancelled(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = attach(hub, normalize_printer({"id": "octo", "name": "OctoPi", "type": "octoprint",
                                                "host": "192.0.2.52", "demo": True}, set()))
        task = asyncio.create_task(driver.run())
        await settle()
        await driver.upload("part.gcode", b"G28\n")
        await driver.start_print("part.gcode")
        await settle()
        assert hub.jobs.current("octo") is not None
        await driver.cancel()
        await settle()
        assert driver.state.status == "cancelled" and driver.state.progress is None
        assert hub.jobs.current("octo") is None
        assert last_result(hub, "octo") == "abgebrochen"
        driver._stopping = True
        task.cancel()
    asyncio.run(scenario())
