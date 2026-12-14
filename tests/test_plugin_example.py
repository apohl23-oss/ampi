"""The example building block end to end: copy it into the plugin folder, find it, switch it on, drive a printer.

The test uses the shipped ``contrib/plugins/example-printer`` itself (not a stand-in), so the example plugin
authors copy stays a working driver: manifest, entry point, package layout and driver contract are all covered.
"""

import asyncio
import shutil
import sys
from pathlib import Path

import pytest

from ampi import plugins, printers
from ampi.config import normalize_printer
from ampi.hub import Hub
from ampi.printers import create_driver
from ampi.printers.base import NotSupported

EXAMPLE = Path(__file__).resolve().parents[1] / "contrib" / "plugins" / "example-printer"
PLUGIN_ID = "example.virtual-printer"
DRIVER_MODULE = "ampi_example_printer.driver"


@pytest.fixture
def registry(monkeypatch):
    """A registry of its own holding only the built-ins, so this test cannot leak into others (and back)."""
    fresh = plugins.Registry()
    monkeypatch.setattr(plugins, "REGISTRY", fresh)
    printers.register_builtins()
    yield fresh


@pytest.fixture
def plugin_imports(monkeypatch):
    """The plugin folder added to sys.path and the imported plugin modules are gone again after the test."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    known = set(sys.modules)
    yield
    for module in set(sys.modules) - known:
        sys.modules.pop(module, None)


def install_example(tmp_path: Path) -> Path:
    """Copies the example into the plugin folder the way a user would (without any __pycache__)."""
    target = tmp_path / "plugins" / "example-printer"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("__pycache__"))
    return target


def test_the_example_building_block_end_to_end(tmp_path, registry, plugin_imports):
    install_example(tmp_path)
    updates = []

    async def scenario():
        hub = Hub(tmp_path)
        overview = await hub.rescan_plugins()

        listed = {entry["id"]: entry for entry in overview["plugins"]}
        entry = listed[PLUGIN_ID]
        assert entry["source"] == "folder" and entry["location"] == str(tmp_path / "plugins" / "example-printer")
        assert entry["kind"] == "printer" and entry["key"] == "example-virtual"
        assert entry["enabled"] is False and entry["usable"] is False and entry["problem"] == ""
        assert DRIVER_MODULE not in sys.modules                  # discovery read plugin.json, nothing else

        entry = await hub.set_plugin_enabled(PLUGIN_ID, True)
        assert entry["enabled"] is True and entry["usable"] is True
        assert hub.config.get("plugins") == {PLUGIN_ID: {"enabled": True}}

        cfg = normalize_printer({"id": "v1", "name": "V1", "type": "example-virtual",
                                 "nozzle_target": 60, "greeting": "Hello from a building block"}, set())
        driver = create_driver(cfg, updates.append)
        assert type(driver).__name__ == "VirtualPrinter" and driver.kind == "example-virtual"

        await driver.start()
        await asyncio.sleep(1.2)          # the driver publishes at once and then about once per second
        state = driver.state
        assert state.online is True and state.status == "standby"
        assert len(state.heaters) == 2 and {heater.kind for heater in state.heaters} == {"nozzle", "bed"}
        nozzle = state.find_heater("nozzle")
        assert nozzle is not None and nozzle.target == 60.0
        assert state.message == "Hello from a building block"
        assert updates and updates[-1] is state

        with pytest.raises(NotSupported, match="nothing to pause"):
            await driver.pause()
        with pytest.raises(NotSupported, match="no fan"):
            await driver.set_fan("part", 0.5)

        await driver.stop()
        assert state.online is False

    asyncio.run(scenario())
