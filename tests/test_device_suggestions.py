"""A found device family meets a switched-off block: the manifest `devices` field and the search suggestion."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ampi import discovery, setup_api
from ampi.plugins import DEVICE_FAMILIES, Manifest, PluginError, Registry
from tests.test_plugins import imported_plugins, manifest_data, write_manifest  # noqa: F401  (fixture + helpers)


def test_devices_round_trip():
    manifest = Manifest.from_dict(manifest_data(devices=["octoprint", "creality"]))
    assert manifest.devices == ("octoprint", "creality")
    plain = manifest.to_dict()
    assert plain["devices"] == ["octoprint", "creality"]
    assert Manifest.from_dict(plain).to_dict() == plain
    assert Manifest.from_dict(manifest_data()).devices == ()


@pytest.mark.parametrize("devices", ["octoprint", ["OctoPrint"], ["octoprint", "octoprint"], [3], {"octoprint": True}],
                         ids=["not-list", "case", "twice", "not-text", "object"])
def test_devices_rejected(devices):
    with pytest.raises(PluginError, match="devices"):
        Manifest.from_dict(manifest_data(devices=devices))


@pytest.mark.parametrize("kind", ["ai", "notify", "vision"])
def test_devices_only_for_printer_blocks(kind):
    with pytest.raises(PluginError, match="only for printer"):
        Manifest.from_dict(manifest_data(kind=kind, id=f"{kind}.beispiel", devices=["octoprint"]))
    # empty (the default) stays fine for every kind
    assert Manifest.from_dict(manifest_data(kind=kind, id=f"{kind}.beispiel")).devices == ()


def test_every_discovery_family_is_known():
    assert set(discovery.PRIORITY) == set(DEVICE_FAMILIES)


def block_registry(tmp_path, *, enabled=False, devices=("creality",), api=">=1.0,<2"):
    folder = tmp_path / "plugins" / "octodriver"
    folder.mkdir(parents=True)
    (folder / "octodriver.py").write_text("raise RuntimeError('must not be imported')\n", encoding="utf-8")
    write_manifest(folder, manifest_data(id="printer.octodriver", key="octodriver", name="OctoDriver",
                                         entry="octodriver:Driver", devices=list(devices), api=api))
    registry = Registry()
    registry.discover(tmp_path / "plugins", packages=False)
    registry.configure({"printer.octodriver": {"enabled": True}} if enabled else None)
    return registry


def found(family="creality"):
    # an unsupported family: octoprint/prusalink have built-in drivers now, so they can no longer
    # serve as the example of a printer AMPI cannot drive yet
    return {"type": family, "host": "192.0.2.52", "port": 80, "name": "Creality Printer", "product": "Creality"}


def test_suggestion_for_a_disabled_block(tmp_path):
    registry = block_registry(tmp_path)
    merged = discovery.merge([found()], registry.disabled_device_blocks())
    assert merged[0]["supported"] is False
    assert merged[0]["suggestion"] == {"id": "printer.octodriver", "name": "OctoDriver"}


def test_no_suggestion_for_an_enabled_block(tmp_path):
    registry = block_registry(tmp_path, enabled=True)
    merged = discovery.merge([found()], registry.disabled_device_blocks())
    assert registry.disabled_device_blocks() == []
    assert "suggestion" not in merged[0]


def test_no_suggestion_for_an_unknown_family(tmp_path):
    registry = block_registry(tmp_path)
    merged = discovery.merge([found("elegoo")], registry.disabled_device_blocks())
    assert "suggestion" not in merged[0]
    # a supported entry never carries one either
    merged = discovery.merge([{"type": "moonraker", "host": "192.0.2.51"}],
                             [{"id": "printer.x", "name": "X", "devices": ["moonraker"]}])
    assert "suggestion" not in merged[0]


def test_the_suggestion_imports_no_block_code(tmp_path, imported_plugins):
    registry = block_registry(tmp_path)
    blocks = registry.disabled_device_blocks()
    merged = discovery.merge([found()], blocks)
    assert merged[0]["suggestion"]["id"] == "printer.octodriver"
    assert "octodriver" not in sys.modules


def test_no_suggestion_for_a_block_with_a_problem(tmp_path):
    # an incompatible API version: the block could never run, so it is never suggested either
    registry = block_registry(tmp_path, api=">=99,<100")
    (plugin,) = registry.plugins("printer")
    assert plugin.problem
    assert registry.disabled_device_blocks() == []
    merged = discovery.merge([found()], registry.disabled_device_blocks())
    assert "suggestion" not in merged[0]


def test_a_non_printer_block_is_never_suggested(tmp_path):
    folder = tmp_path / "plugins" / "octonotify"
    folder.mkdir(parents=True)
    (folder / "octonotify.py").write_text("raise RuntimeError('must not be imported')\n", encoding="utf-8")
    write_manifest(folder, manifest_data(kind="notify", id="notify.octonotify", key="octonotify", name="OctoNotify",
                                         entry="octonotify:Notify", devices=["octoprint"]))
    registry = Registry()
    registry.discover(tmp_path / "plugins", packages=False)
    assert registry.disabled_device_blocks() == []
    merged = discovery.merge([found()], registry.disabled_device_blocks())
    assert "suggestion" not in merged[0]


def test_search_attaches_the_suggestion(monkeypatch):
    async def fake_discover(printers, container=False):
        return {"printers": discovery.merge([found()]), "networks": [], "container": False}

    monkeypatch.setattr(discovery, "discover", fake_discover)
    monkeypatch.setattr(setup_api, "disabled_device_blocks",
                        lambda: [{"id": "printer.octodriver", "name": "OctoDriver", "devices": ["creality"]}])
    monkeypatch.setattr(setup_api, "usb_scan", lambda: {"serial": [], "cameras": []})
    hub = SimpleNamespace(config={"printers": [{"type": "moonraker", "host": "192.0.2.1"}]})
    result = asyncio.run(setup_api.search(hub))
    assert result["printers"][0]["suggestion"] == {"id": "printer.octodriver", "name": "OctoDriver"}


def test_search_uses_the_real_registry(tmp_path, monkeypatch):
    """The wiring itself: search() reads REGISTRY.disabled_device_blocks(), no stub replacing the function."""
    import ampi.plugins as plugins_module

    async def fake_discover(printers, container=False):
        return {"printers": discovery.merge([found()]), "networks": [], "container": False}

    monkeypatch.setattr(plugins_module, "REGISTRY", block_registry(tmp_path))
    monkeypatch.setattr(discovery, "discover", fake_discover)
    monkeypatch.setattr(setup_api, "usb_scan", lambda: {"serial": [], "cameras": []})
    hub = SimpleNamespace(config={"printers": [{"type": "moonraker", "host": "192.0.2.1"}]})
    result = asyncio.run(setup_api.search(hub))
    assert result["printers"][0]["suggestion"] == {"id": "printer.octodriver", "name": "OctoDriver"}


def test_the_demo_search_attaches_the_suggestion(monkeypatch):
    monkeypatch.setattr(setup_api, "disabled_device_blocks",
                        lambda: [{"id": "printer.octodriver", "name": "OctoDriver", "devices": ["elegoo"]}])
    hub = SimpleNamespace(config={"printers": [{"type": "demo", "host": ""}]})
    result = asyncio.run(setup_api.search(hub))
    by_host = {p["host"]: p for p in result["printers"]}
    assert by_host["192.0.2.53"]["suggestion"] == {"id": "printer.octodriver", "name": "OctoDriver"}
    assert "suggestion" not in by_host["192.168.1.50"]
