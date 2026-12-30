"""The demo setup stays a demo: a paired OctoPrint printer is simulated, and a USB board AMPI already drives is
shown as set up instead of being opened again."""

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import setup_api, usb
from ampi.config import normalize_printer
from ampi.printers import _driver_type, create_driver
from ampi.printers.base import NotSupported, PrinterError
from ampi.printers.demo import DEMO_PRINTERS, DemoOctoPrintPrinter
from ampi.web import create_app
from tests.test_setup import FULL, demo_hub


async def _pair_found_octopi(client) -> dict:
    """Pairs the OctoPi of the demo search the way the setup page does and returns the add result."""
    found = (await (await client.post("/api/setup/discover", headers=FULL)).json())["printers"]
    octopi = next(f for f in found if f["type"] == "octoprint")
    started = await (await client.post("/api/setup/octoprint/pair-start", headers=FULL,
                                       json={"host": octopi["host"], "port": octopi["port"], "path": ""})).json()
    for _ in range(3):
        polled = await (await client.post("/api/setup/octoprint/pair-poll", headers=FULL,
                                          json={"token": started["token"]})).json()
        if polled["state"] == "granted":
            break
    resp = await client.post("/api/setup/printer", headers=FULL,
                             json={**octopi, "path": "", "pairing_token": started["token"]})
    return await resp.json()


def test_a_paired_demo_octopi_is_simulated_and_the_demo_stays_a_demo(tmp_path, monkeypatch):
    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            result = await _pair_found_octopi(client)
            assert result["ok"] and result["added"], result
            saved = hub.config.get("printers")[-1]
            assert saved["type"] == "octoprint" and saved["demo"] is True
            assert setup_api.demo(hub)                       # the next search, USB list and check stay simulated
            assert _driver_type(saved)[0] is DemoOctoPrintPrinter
            report = await (await client.get("/api/setup/check", headers=FULL)).json()
            assert report["demo"]
        hub.db.close()
    asyncio.run(scenario())


def test_an_octoprint_entry_outside_the_demo_stays_real(tmp_path, monkeypatch):
    # A real OctoPrint printer typed in by hand never becomes the simulated one, even with the field set
    entry = setup_api.printer_entry({"type": "octoprint", "host": "192.0.2.60", "port": 80, "api_key": "k",
                                     "demo_model": "octoprint"}, False)
    assert "demo" not in entry
    assert _driver_type(normalize_printer(entry, set()))[0] is not DemoOctoPrintPrinter


def test_the_demo_octoprint_driver_prints_g_code_and_leaves_the_heaters_alone():
    async def scenario():
        driver = create_driver(normalize_printer({"id": "octo", "name": "OctoPi", "type": "octoprint",
                                                  "host": "192.0.2.52", "demo": True}, set()), lambda state: None)
        assert isinstance(driver, DemoOctoPrintPrinter)
        task = asyncio.create_task(driver.run())
        await asyncio.sleep(0)
        assert driver.state.online and driver.state.status == "standby" and driver.state.can_upload
        assert not any(h.settable for h in driver.state.heaters)
        with pytest.raises(PrinterError):
            await driver.upload("part.3mf", b"")                      # OctoPrint prints G-code only
        with pytest.raises(PrinterError):
            await driver.start_print("missing.gcode")
        await driver.upload("part.gcode", b"G28\n")
        await driver.start_print("part.gcode")
        assert driver.state.status == "printing" and driver.state.filename == "part.gcode"
        with pytest.raises(PrinterError):
            await driver.start_print("part.gcode")                    # already printing
        await driver.pause()
        assert driver.state.status == "paused"
        await driver.resume()
        assert driver.state.status == "printing"
        await driver.cancel()
        assert driver.state.status == "cancelled" and driver.state.progress is None
        for call in (driver.set_temperature("tool0", 200), driver.set_fan("fan", 1.0), driver.heaters_off()):
            with pytest.raises(NotSupported):
                await call
        driver._stopping = True
        task.cancel()
    asyncio.run(scenario())


def test_the_demo_usb_board_is_not_the_seeded_demo_marlin_printer():
    seeded = next(p for p in DEMO_PRINTERS if p["type"] == "marlin")
    assert setup_api.DEMO_USB["serial"][0]["port"] != seeded["port"]


def test_a_demo_usb_board_set_up_already_shows_as_set_up(tmp_path, monkeypatch):
    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            found = await (await client.post("/api/setup/discover", headers=FULL)).json()
            board = found["usb"]["serial"][0]
            checked = await (await client.post("/api/setup/usb-check", json={"key": board["key"]},
                                               headers=FULL)).json()
            assert checked["ok"] and checked["family"] == "marlin" and not checked.get("exists")
            port = setup_api.DEMO_USB["serial"][0]["port"]
            added = await (await client.post("/api/setup/printer", headers=FULL,
                                             json={"type": "marlin", "port": port, "baud": checked["baud"],
                                                   "name": "Ender-3 V2"})).json()
            assert added["ok"] and added["added"], added
            again = await (await client.post("/api/setup/printer", headers=FULL,
                                             json={"type": "marlin", "port": port, "baud": checked["baud"]})).json()
            assert again == {"ok": False, "exists": True, "added": False, "message": again["message"]}
            checked = await (await client.post("/api/setup/usb-check", json={"key": board["key"]},
                                               headers=FULL)).json()
            assert checked["exists"] and not checked["ok"]
        hub.db.close()
    asyncio.run(scenario())


def test_the_usb_check_never_opens_the_port_of_a_printer_ampi_drives(tmp_path, monkeypatch):
    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        hub.config.update({"printers": [{"id": "ender", "name": "Ender", "type": "marlin",
                                         "port": "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"}]})
        assert not setup_api.demo(hub)
        ports = [{"device": "/dev/ttyUSB0", "key": "key0000000000001",
                  "port": "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0", "kind": "adapter"},
                 {"device": "/dev/ttyUSB1", "key": "key0000000000002", "port": "/dev/ttyUSB1", "kind": "adapter"}]
        opened = []
        monkeypatch.setattr(usb, "serial_ports", lambda: ports)
        monkeypatch.setattr(usb, "check_port", lambda key, found=None: opened.append(key) or {"ok": True})
        async with TestClient(TestServer(create_app(hub))) as client:
            for key in ("key0000000000001", "/dev/ttyUSB0"):          # by its key and by the name the system uses
                checked = await (await client.post("/api/setup/usb-check", json={"key": key}, headers=FULL)).json()
                assert checked["exists"] and not checked["ok"]
            assert opened == []
            checked = await (await client.post("/api/setup/usb-check", json={"key": "key0000000000002"},
                                               headers=FULL)).json()
            assert checked == {"ok": True} and opened == ["key0000000000002"]
        hub.db.close()
    asyncio.run(scenario())
