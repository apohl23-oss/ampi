"""Printers whose building block is switched off: neither a report, a connection test nor the CLI may contact
them, and every action answers with the unavailable reason instead of a misleading follow-up error.
"""

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import diagnose, discovery, plugins, printers
from ampi.__main__ import main
from ampi.config import normalize_printer
from ampi.hub import CheckBlocked, Hub, no_upload
from ampi.printers import create_driver, probe
from ampi.printers.base import NotSupported, PrinterError
from ampi.printers.unavailable import UnavailablePrinter
from ampi.web import create_app
from tests.test_plugin_web import write_plugin

BAMBU = {"name": "X1C", "type": "bambu", "host": "192.168.1.50", "serial": "00M00A000000000",
         "access_code": "12345678"}


@pytest.fixture
def registry(monkeypatch):
    """Every test works on a registry of its own holding only the built-ins (like test_plugin_printers.py)."""
    fresh = plugins.Registry()
    monkeypatch.setattr(plugins, "REGISTRY", fresh)
    printers.register_builtins()
    yield fresh


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def settle() -> None:
    """Lets the short timers of the hub run: state reports are queued with 0.4 s delay."""
    await asyncio.sleep(0.5)


@pytest.mark.parametrize("kind", ["bambu", "moonraker", "reprap", "flashforge"])
def test_report_for_an_unavailable_driver_raises_its_reason(registry, monkeypatch, kind):
    async def capture(cfg, *args):
        raise AssertionError("an unavailable printer must not be contacted")

    for name in ("capture_bambu", "capture_moonraker", "capture_reprap", "capture_flashforge"):
        monkeypatch.setattr(diagnose, name, capture)
    registry.configure({f"printer.{kind}": {"enabled": False}})
    cfg = normalize_printer(BAMBU if kind == "bambu" else {"name": "P", "type": kind, "host": "192.168.1.50"}, set())
    driver = create_driver(cfg, lambda state: None)
    assert isinstance(driver, UnavailablePrinter) and driver.kind == "unavailable"
    with pytest.raises(NotSupported) as refused:
        asyncio.run(diagnose.report_for(cfg, driver))
    assert str(refused.value) == driver.reason


def test_report_route_for_a_switched_off_bambu_never_contacts_it(tmp_path, registry, monkeypatch):
    calls = []

    async def capture_bambu(cfg):
        calls.append(cfg)
        raise AssertionError("capture_bambu must not be called for an unavailable printer")

    monkeypatch.setattr(diagnose, "capture_bambu", capture_bambu)

    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["server"] = {"access_token": "full-token", "read_token": "watch-token"}
        hub.config.update({"printers": [{"name": "X1C", "type": "bambu", "host": "192.168.1.50",
                                         "serial": "00M00A000000000", "access_code": "12345678"}]})
        await hub.set_plugin_enabled("printer.bambu", False)
        (pid,) = hub.drivers
        driver = hub.drivers[pid]
        assert isinstance(driver, UnavailablePrinter)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.get(f"/api/printers/{pid}/report", headers=auth("watch-token"))
            assert resp.status == 400
            data = await resp.json()
            assert driver.reason in data["error"]
        await hub.stop()

    asyncio.run(scenario())
    assert calls == []


def test_report_route_for_a_switched_off_moonraker_never_contacts_it(tmp_path, registry, monkeypatch):
    calls = []

    async def capture_moonraker(cfg):
        calls.append(cfg)
        raise AssertionError("capture_moonraker must not be called for an unavailable printer")

    monkeypatch.setattr(diagnose, "capture_moonraker", capture_moonraker)

    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["server"] = {"access_token": "full-token", "read_token": "watch-token"}
        hub.config.update({"printers": [{"name": "Ender", "type": "moonraker", "host": "192.168.1.50"}]})
        await hub.set_plugin_enabled("printer.moonraker", False)
        (pid,) = hub.drivers
        driver = hub.drivers[pid]
        assert isinstance(driver, UnavailablePrinter)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.get(f"/api/printers/{pid}/report", headers=auth("watch-token"))
            assert resp.status == 400
            data = await resp.json()
            assert driver.reason in data["error"]
        await hub.stop()

    asyncio.run(scenario())
    assert calls == []


def test_actions_on_a_switched_off_printer_name_its_reason(tmp_path, registry):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"name": "Demo", "type": "demo", "scenario": "idle"}]})
        await hub.start()
        (pid,) = hub.drivers
        await hub.set_plugin_enabled("printer.demo", False)
        driver = hub.drivers[pid]
        assert isinstance(driver, UnavailablePrinter)
        for action, params in (("start_print", {"file": "x.gcode"}),
                               ("start_print", {"file": "x.gcode", "force": True}),
                               ("pause", {}), ("preheat", {"material": "PLA"})):
            with pytest.raises(PrinterError) as refused:
                await hub.perform(pid, action, params)
            assert driver.reason in str(refused.value), action
            assert not isinstance(refused.value, CheckBlocked), action      # no "print anyway" offer

        # Switched back on, the real driver gets the command again.
        await hub.set_plugin_enabled("printer.demo", True)
        real = hub.drivers[pid]
        assert not isinstance(real, UnavailablePrinter)
        reached = []

        async def pause():
            reached.append(True)

        real.pause = pause
        await hub.perform(pid, "pause", {})
        assert reached == [True]
        await settle()
        await hub.stop()

    asyncio.run(scenario())


def test_sending_to_a_switched_off_printer_names_its_reason(tmp_path, registry):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.update({"printers": [dict(BAMBU)]})
        await hub.set_plugin_enabled("printer.bambu", False)
        (pid,) = hub.drivers
        driver = hub.drivers[pid]
        assert driver.state.upload_note == driver.reason
        assert driver.reason in str(no_upload(driver.state))
        with pytest.raises(PrinterError) as refused:
            await hub.send_file(pid, "x.gcode", b"G28\n", start=False)
        assert driver.reason in str(refused.value)
        driver.refresh()                                 # a language change keeps the note in step
        assert driver.state.upload_note == driver.reason
        await hub.stop()

    asyncio.run(scenario())


def test_connection_test_of_a_switched_off_printer_makes_no_connection(registry, monkeypatch):
    calls = []

    async def family_hint(cfg):
        calls.append(cfg)
        return "guessed"

    monkeypatch.setattr(probe, "family_hint", family_hint)
    registry.configure({"printer.reprap": {"enabled": False}})
    cfg = normalize_printer({"name": "Duet", "type": "reprap", "host": "192.168.1.50"}, set())
    result = asyncio.run(probe.check_connection(cfg))
    assert result["ok"] is False and result["hint"] == "" and calls == []
    assert result["message"] == printers.unavailable_reason(cfg)


def test_cli_report_skips_a_printer_whose_building_block_is_off(tmp_path, registry, monkeypatch, capsys):
    async def capture_bambu(cfg):
        raise AssertionError("the CLI must not contact a switched-off printer")

    monkeypatch.setattr(diagnose, "capture_bambu", capture_bambu)
    monkeypatch.setenv("AMPI_DATA", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"printers": [dict(BAMBU, id="x1c")],
                                                      "plugins": {"printer.bambu": {"enabled": False}}}),
                                          encoding="utf-8")
    with pytest.raises(SystemExit) as ended:
        main(["diagnose", "--data", str(tmp_path), "--out", str(tmp_path / "out")])
    assert ended.value.code == 1
    assert "X1C: skipped" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


def test_cli_report_still_reads_the_printers_that_are_on(tmp_path, registry, monkeypatch, capsys):
    asked = []

    async def run_cli(configs, out):
        asked.extend(cfg["name"] for cfg in configs)
        return [(cfg["name"], "written") for cfg in configs]

    monkeypatch.setattr(diagnose, "run_cli", run_cli)
    monkeypatch.setenv("AMPI_DATA", str(tmp_path))
    printers_ = [dict(BAMBU, id="x1c"), {"id": "ender", "name": "Ender", "type": "moonraker", "host": "192.168.1.50"}]
    (tmp_path / "config.json").write_text(json.dumps({"printers": printers_,
                                                      "plugins": {"printer.bambu": {"enabled": False}}}),
                                          encoding="utf-8")
    with pytest.raises(SystemExit) as ended:
        main(["diagnose", "--data", str(tmp_path), "--out", str(tmp_path / "out")])
    assert ended.value.code == 0 and asked == ["Ender"]
    assert "X1C: skipped" in capsys.readouterr().out


def test_the_network_search_skips_printer_types_that_are_off(registry, monkeypatch):
    searched = []

    async def find_bambu():
        searched.append("bambu")
        return []

    async def find_moonraker(nets):
        searched.append("moonraker")
        return []

    async def find_mdns(interfaces, want, skip=frozenset()):
        searched.append(("mdns", want["bambu"], want["moonraker"]))
        return []

    async def find_broadcast(nets, interfaces, want):
        searched.append(("broadcast", want["flashforge"]))
        return []

    monkeypatch.setattr(discovery, "find_bambu", find_bambu)
    monkeypatch.setattr(discovery, "find_moonraker", find_moonraker)
    monkeypatch.setattr(discovery, "find_mdns", find_mdns)
    monkeypatch.setattr(discovery, "find_broadcast", find_broadcast)
    registry.configure({"printer.bambu": {"enabled": False}})
    assert asyncio.run(discovery.discover([], container=True))["printers"] == []
    assert sorted(searched, key=str) == sorted(["moonraker", ("mdns", False, True), ("broadcast", True)], key=str)


def test_a_printer_building_block_cannot_be_called_unavailable(tmp_path, registry):
    # "unavailable" is the kind of the stand-in that is never contacted: a real driver may not share it
    write_plugin(tmp_path / "plugins" / "unavailable", name="unavailable")
    registry.discover(tmp_path / "plugins", packages=False)
    entry = next(e for e in registry.describe() if e["id"] == "printer.unavailable")
    assert entry["usable"] is False and "'unavailable'" in entry["problem"]
