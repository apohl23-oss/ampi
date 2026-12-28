"""Phase 8b part 4: setup entry for a found Marlin board, the demo Marlin printer and the hub actions
behind the Connect / Disconnect / emergency-stop buttons. No serial port is opened anywhere here."""

import asyncio
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi.hub import Hub
from ampi.printers import create_driver
from ampi.printers.base import NotSupported, PrinterError
from ampi.web import create_app
from ampi.printers.demo import DEMO_PRINTERS, DemoMarlinPrinter
from ampi.setup_api import printer_entry
from ampi.web import ACTIONS  # noqa: E402


def test_setup_entry_stores_the_port_and_baud_from_the_usb_check():
    entry = printer_entry({"type": "marlin", "port": "COM3", "baud": 250000, "name": "Ender-3"}, demo_mode=False)
    assert entry["type"] == "marlin" and entry["port"] == "COM3" and entry["baud"] == 250000
    assert entry["allow_unverified_port"] is False and entry["thermal_risk_accepted"] is False
    assert printer_entry({"type": "marlin", "port": "COM3", "baud": 9600}, demo_mode=False)["baud"] == 115200
    # REVIEW-1 #7: the thermal risk cannot be accepted at setup; only a user Start/Resume confirmation may.
    assert printer_entry({"type": "marlin", "port": "COM3", "thermal_risk_accepted": True},
                         demo_mode=False)["thermal_risk_accepted"] is False
    with pytest.raises(ValueError):
        printer_entry({"type": "marlin", "port": ""}, demo_mode=False)


def test_demo_entry_is_a_marlin_printer_of_type_marlin():
    cfg = next(p for p in DEMO_PRINTERS if p["type"] == "marlin")
    driver = create_driver({**cfg, "id": "demo-marlin"}, lambda state: None)
    assert isinstance(driver, DemoMarlinPrinter) and driver.state.kind == "marlin"
    assert driver.start_check_mode("BENCHY~1.GCO") == "unchecked"
    assert "disconnect" in ACTIONS and "emergency_stop" in ACTIONS and "reconnect" in ACTIONS


def test_demo_marlin_connect_sd_list_start_pause_disconnect():
    async def scenario():
        cfg = next(p for p in DEMO_PRINTERS if p["type"] == "marlin")
        driver = create_driver({**cfg, "id": "demo-marlin"}, lambda state: None)
        await driver.start()
        assert not driver.state.online and driver.state.status == "offline"
        from ampi.i18n import tr
        assert driver.state.message == tr("Not connected. Use Connect in the Control tab to open the port.")
        with pytest.raises(PrinterError):
            await driver.list_files()
        assert await driver.reconnect()
        assert driver.state.online and driver.state.can_emergency_stop
        files = await driver.list_files()
        assert [f["name"] for f in files] == list(DemoMarlinPrinter.SD_FILES)
        await driver.start_print(files[0]["name"])
        assert driver.state.status == "printing" and driver.state.filename == files[0]["name"]
        await driver.pause()
        assert driver.state.status == "paused"
        await driver.resume()
        assert driver.state.status == "printing"
        # REVIEW-1 #11: M112 is only "sent" and unconfirmed – offline (power-cycle, then Connect), never standby.
        driver.state.heaters[0].target = 200.0
        with pytest.raises(NotSupported):
            await driver.heaters_off()
        assert driver.state.heaters[0].target == 200.0
        result = await driver.emergency_stop()
        assert result.outcome == "sent" and not driver.state.online and driver.state.status == "offline"
        assert "unconfirmed" in driver.state.message.lower() or "bestätigt" in driver.state.message.lower()
        with pytest.raises(PrinterError):
            await driver.list_files()
        assert await driver.reconnect()          # the simulated power cycle + Connect
        assert driver.state.online and driver.state.status == "standby"
        await driver.close()
        assert not driver.state.online and driver.state.status == "offline"

    asyncio.run(scenario())


def test_demo_marlin_reports_temperatures_like_m105():
    # BEFUNDE B9 (0.14 video take): after Connect the demo showed "– °C", although a real Marlin answers M105 at
    # once; a print heats to its targets and keeps them while paused, and a closed port reports nothing.
    async def scenario():
        cfg = next(p for p in DEMO_PRINTERS if p["type"] == "marlin")
        driver = create_driver({**cfg, "id": "demo-marlin"}, lambda state: None)
        await driver.start()
        hotend, bed = driver.state.heaters
        assert hotend.actual is None and bed.actual is None
        await driver.reconnect()
        assert hotend.actual == 22.0 and bed.actual == 21.0 and hotend.target is None
        await driver.start_print(DemoMarlinPrinter.SD_FILES[0])
        assert (hotend.target, bed.target) == (210.0, 60.0) and hotend.actual > 22.0
        for _ in range(20):
            driver._set_temps()
        assert (hotend.actual, bed.actual) == (210.0, 60.0)
        await driver.pause()
        driver._set_temps()
        assert hotend.target == 210.0 and hotend.actual == 210.0
        await driver.cancel()
        assert hotend.target is None and 22.0 < hotend.actual < 210.0
        await driver.close()
        assert all(h.actual is None and h.target is None for h in driver.state.heaters)

    asyncio.run(scenario())


def test_connect_reports_what_was_done_not_the_question(tmp_path):
    # BEFUNDE B10: the toast after Connect read "Done: …: opening the port may reset … Connect?."
    async def scenario():
        hub = Hub(tmp_path)
        cfg = next(p for p in DEMO_PRINTERS if p["type"] == "marlin")
        hub.config.update({"printers": [{**cfg, "id": "demo-marlin"}]})
        await hub.reload_printers()
        text = await hub.perform("demo-marlin", "reconnect", {})
        assert hub.drivers["demo-marlin"].state.online
        assert "?" not in text and ("(Connect)" in text or "(Verbinden)" in text)
        await hub.stop()

    asyncio.run(scenario())


def test_marlin_emergency_texts_and_invalid_files_in_the_ui(tmp_path):
    # REVIEW-1 #2/#7, #7 and #9 (REVIEW-1 numbering): honest Marlin texts, no standalone thermal acceptance,
    # and no enabled Print button for an invalid M20 entry.
    async def scenario():
        hub = Hub(tmp_path)
        cfg = next(p for p in DEMO_PRINTERS if p["type"] == "marlin")
        hub.config.update({"printers": [{**cfg, "id": "demo-marlin"}]})
        await hub.reload_printers()
        driver = hub.drivers["demo-marlin"]
        await driver.reconnect()
        description = await hub.describe("demo-marlin", "emergency_stop", {})
        assert "motors and heaters off" not in description and "firmware restart" not in description.lower()
        assert "unconfirmed" in description.lower() or "bestätigt" in description.lower()
        assert "off and on" in description or "aus und wieder ein" in description
        # A general settings save may not pre-accept the thermal risk, nor clear an already accepted one.
        page = hub.config.public()
        page["printers"][0]["thermal_risk_accepted"] = True
        async with TestClient(TestServer(create_app(hub))) as client:
            assert (await client.put("/api/config", json=page)).status == 200
        assert hub.config.printer("demo-marlin")["thermal_risk_accepted"] is False
        hub.config.update({"printers": [dict(hub.config.printer("demo-marlin"), thermal_risk_accepted=True)]})
        page = hub.config.public()
        page["printers"][0]["thermal_risk_accepted"] = False
        async with TestClient(TestServer(create_app(hub))) as client:
            assert (await client.put("/api/config", json=page)).status == 200
        assert hub.config.printer("demo-marlin")["thermal_risk_accepted"] is True
        await hub.stop()

    asyncio.run(scenario())
    js = (Path(__file__).resolve().parent.parent / "ampi" / "web" / "app.js").read_text(encoding="utf-8")
    assert "printers.${i}.thermal_risk_accepted" not in js
    assert "f.startable === false || f.valid === false" in js and 't("Not startable")' in js
    assert "hardMarlin" in js and "hardOther.map" in js
    assert "only written" in js                                          # per-printer Marlin dialog


def test_a_local_ampi_config_save_cannot_accept_the_thermal_risk_either(tmp_path):
    # Phases 8b and 9 together: a local `ampi config` save (X-AMPI-Config-CLI) may set own-route sections, but the
    # thermal risk stays a Start/Resume decision (ADR 0007)
    async def scenario():
        hub = Hub(tmp_path)
        cfg = next(p for p in DEMO_PRINTERS if p["type"] == "marlin")
        hub.config.update({"printers": [{**cfg, "id": "demo-marlin"}]})
        printers = hub.config.public()["printers"]
        printers[0]["thermal_risk_accepted"] = True
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.put("/api/config", json={"printers": printers}, headers={"X-AMPI-Config-CLI": "1"})
            assert resp.status == 200, await resp.text()
        assert hub.config.printer("demo-marlin")["thermal_risk_accepted"] is False
        await hub.stop()

    asyncio.run(scenario())


def test_hub_disconnect_and_emergency_stop_are_user_only(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        cfg = next(p for p in DEMO_PRINTERS if p["type"] == "marlin")
        hub.config.update({"printers": [{**cfg, "id": "demo-marlin"}]})
        await hub.reload_printers()
        driver = hub.drivers["demo-marlin"]
        await driver.reconnect()
        # Disconnect refuses other callers, then closes the (simulated) port for the user.
        with pytest.raises(PrinterError):
            await hub.perform("demo-marlin", "disconnect", {}, source="ai")
        assert driver.state.online
        text = await hub.perform("demo-marlin", "disconnect", {})
        assert "Marlin USB (Demo)" in text and not driver.state.online
        # Emergency stop only where the firmware offers M112 (can_emergency_stop); the demo answers sent.
        driver.state.can_emergency_stop = False
        with pytest.raises(PrinterError):
            await hub.perform("demo-marlin", "emergency_stop", {})
        driver.state.can_emergency_stop = True
        await driver.reconnect()
        text = await hub.perform("demo-marlin", "emergency_stop", {})
        assert "halt is unconfirmed" in text or "nicht bestätigt" in text

    asyncio.run(scenario())
