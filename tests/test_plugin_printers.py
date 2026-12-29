"""Printers and their building blocks: the drivers that come with AMPI, a driver from the plugin folder, and a
printer whose building block is missing staying in the list with the reason instead of disappearing.
"""

import asyncio
import json
import logging
import sys
from pathlib import Path

import pytest

from ampi import __version__, plugins, printers
from ampi.config import Config, normalize_plugins, normalize_printer
from ampi.hub import Hub
from ampi.printers import create_driver
from ampi.printers.bambu import BambuPrinter
from ampi.printers.base import NotSupported
from ampi.printers.demo import DemoPrinter
from ampi.printers.flashforge import FlashForgePrinter
from ampi.printers.marlin import MarlinPrinter
from ampi.printers.moonraker import MoonrakerPrinter
from ampi.printers.octoprint import OctoPrintPrinter
from ampi.printers.prusalink import PrusaLinkPrinter
from ampi.printers.reprap import RepRapPrinter
from ampi.printers.unavailable import UnavailablePrinter

# The drivers that come with AMPI, in the order they register themselves
BUILT_INS = (("moonraker", MoonrakerPrinter), ("bambu", BambuPrinter), ("flashforge", FlashForgePrinter),
             ("reprap", RepRapPrinter), ("octoprint", OctoPrintPrinter), ("prusalink", PrusaLinkPrinter),
             ("marlin", MarlinPrinter), ("demo", DemoPrinter))
DRIVER_MODULES = tuple(f"ampi.printers.{key}" for key, _type in BUILT_INS)


@pytest.fixture
def registry(monkeypatch):
    """Every test works on a registry of its own holding only the built-ins: hub and drivers look the
    registry up by name, so what a test discovers or switches there cannot leak into the next one."""
    fresh = plugins.Registry()
    monkeypatch.setattr(plugins, "REGISTRY", fresh)
    printers.register_builtins()
    yield fresh


@pytest.fixture
def plugin_imports(monkeypatch):
    """A plugin module that was loaded and the folder put into sys.path are gone again after the test."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    known = set(sys.modules)
    yield
    for module in set(sys.modules) - known:
        sys.modules.pop(module, None)


def printer_cfg(name: str, printer_type: str) -> dict:
    """A printer as the settings page would store it, so the drivers get every field of their type."""
    return normalize_printer({"name": name, "type": printer_type, "host": "192.168.1.50"}, set())


def write_plugin(folder: Path, name: str = "beispiel", **changes) -> Path:
    """A folder building block: plugin.json plus a small module with a real PrinterDriver subclass."""
    folder.mkdir(parents=True, exist_ok=True)
    module = f"{name}_driver"
    manifest = {"id": f"printer.{name}", "kind": "printer", "key": name, "name": "Beispiel-Drucker",
                "version": "1.2.0", "api": ">=1.0,<2", "entry": f"{module}:BeispielPrinter",
                "description": "Ein Drucker aus dem Plugin-Ordner.", "permissions": ["network"],
                "fields": [{"key": "access_code", "label": "Zugangscode", "type": "secret"}]}
    manifest.update(changes)
    (folder / plugins.PLUGIN_FILE).write_text(json.dumps(manifest), encoding="utf-8")
    lines = [
        "import asyncio",
        "",
        "from ampi.printers.base import PrinterDriver",
        "",
        "",
        "class BeispielPrinter(PrinterDriver):",
        '    """A printer from this folder building block."""',
        "",
        '    kind = "beispiel"',
        "",
        "    async def run(self) -> None:",
        "        self.publish()",
        "        await asyncio.Event().wait()",
    ]
    for command in ("pause", "resume", "cancel", "set_temperature", "set_fan", "heaters_off"):
        lines.append(f"    async def {command}(self) -> None: ...")
    (folder / f"{module}.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


# --- The drivers that come with AMPI ------------------------------------------
@pytest.mark.parametrize("printer_type, driver_type", BUILT_INS)
def test_every_builtin_type_still_gets_its_driver(registry, printer_type, driver_type):
    driver = create_driver(printer_cfg("Drucker", printer_type), lambda state: None)
    assert isinstance(driver, driver_type) and driver.state.kind == printer_type


def test_a_printer_without_a_type_is_a_moonraker(registry):
    driver = create_driver({"id": "u1", "name": "U1", "host": "192.168.1.50"}, lambda state: None)
    assert isinstance(driver, MoonrakerPrinter) and driver.kind == "moonraker"


def test_the_eight_built_ins_are_registered_as_building_blocks(registry):
    described, classes = registry.describe(), dict(BUILT_INS)
    assert [entry["id"] for entry in described] == [f"printer.{key}" for key, _type in BUILT_INS]
    assert [entry["key"] for entry in described] == [key for key, _type in BUILT_INS]
    assert [entry["name"] for entry in described] == ["Klipper / Moonraker", "Bambu Lab (LAN)",
                                                       "FlashForge Creator 5 (LAN)", "RepRapFirmware (Duet)",
                                                       "OctoPrint", "PrusaLink (Prusa)", "Marlin (USB)",
                                                       "Demo (simuliert)"]      # as Settings names them
    for entry in described:
        key = entry["key"]
        assert entry["source"] == "builtin" and entry["builtin"] is True and entry["location"] == ""
        assert entry["enabled"] is True and entry["usable"] is True and entry["problem"] == ""
        assert entry["version"] == __version__ and entry["api"] == ">=1.0,<2"
        assert entry["entry"] == f"ampi.printers.{key}:{classes[key].__name__}"


def test_registering_the_built_ins_imports_no_driver_module():
    # A fresh interpreter: this test file has imported every driver already, so only there can the check fail.
    import subprocess
    code = ("import sys, ampi.printers as p; p.register_builtins(); "
            f"print(sorted(m for m in {list(DRIVER_MODULES)!r} if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=Path(__file__).resolve().parents[1])
    assert out.stdout.strip() == "[]", out.stdout


def test_a_switched_off_builtin_leaves_its_printers_unavailable(registry):
    registry.configure({"printer.bambu": {"enabled": False}})
    driver = create_driver(printer_cfg("X1C", "bambu"), lambda state: None)
    assert isinstance(driver, UnavailablePrinter) and driver.state.kind == "bambu"
    assert "Bambu Lab (LAN)" in driver.state.message and "ausgeschaltet" in driver.state.message


# --- A printer whose building block is missing ---------------------------------
def test_an_unknown_type_becomes_an_unavailable_printer_that_says_why(registry, caplog):
    with caplog.at_level(logging.WARNING, logger="ampi.printers"):
        driver = create_driver(printer_cfg("Beispiel", "beispiel"), lambda state: None)
    assert isinstance(driver, UnavailablePrinter) and driver.kind == "unavailable"
    state = driver.state
    assert state.kind == "beispiel"        # the interface still shows which printer this printer was meant to be
    assert state.online is False and state.status == "offline" and state.can_control is False
    assert state.can_list_files is False
    assert state.message == state.control_note == driver.reason
    assert "beispiel" in state.message and "keinen Baustein" in state.message
    assert "keinen Baustein" in caplog.text             # create_driver says in the log what it returned
    for command in (driver.pause, driver.resume, driver.cancel, driver.heaters_off, driver.list_files,
                    driver.list_storage):
        with pytest.raises(NotSupported) as refused:
            asyncio.run(command())
        assert str(refused.value) == driver.reason
    with pytest.raises(NotSupported):
        asyncio.run(driver.set_temperature("nozzle", 200.0))
    with pytest.raises(NotSupported):
        asyncio.run(driver.jog("x", 10.0))


def test_an_unavailable_driver_reports_once_and_waits(registry):
    reported = []
    driver = create_driver(printer_cfg("Beispiel", "beispiel"), lambda state: reported.append(state.status))

    async def scenario():
        await driver.start()
        await asyncio.sleep(0.05)
        assert driver._task is not None and not driver._task.done()     # waits, does not try to reconnect
        await driver.stop()
        assert driver._task.done()

    asyncio.run(scenario())
    assert reported == ["offline"]                                     # the reason is published exactly once


# --- The hub and a building block from the plugin folder -----------------------
async def settle() -> None:
    """Lets the short timers of the hub run: state reports are queued with 0.4 s delay."""
    await asyncio.sleep(0.5)


def test_plugins_overview_lists_the_eight_built_ins(tmp_path, registry):
    overview = Hub(tmp_path).plugins_overview()
    assert overview["api"] == plugins.API_VERSION_TEXT and overview["folder"] == str(tmp_path / "plugins")
    assert [entry["id"] for entry in overview["plugins"]] == [f"printer.{key}" for key, _type in BUILT_INS]
    assert json.loads(json.dumps(overview)) == overview             # straight for the browser


def test_a_plugin_printer_stays_off_until_it_is_turned_on(tmp_path, registry, plugin_imports):
    write_plugin(tmp_path / "plugins" / "beispiel")

    async def scenario():
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50"}]})
        assert hub.config.get("printers")[0]["type"] == "beispiel"   # the type of a building block is kept
        await hub.start()
        assert isinstance(hub.drivers["beispiel"], UnavailablePrinter) and "beispiel_driver" not in sys.modules
        state = hub.states["beispiel"]
        assert state.kind == "beispiel" and "Beispiel-Drucker" in state.message
        assert "ausgeschaltet" in state.message and hub.config.get("plugins") == {}

        entry = await hub.set_plugin_enabled("printer.beispiel", True)
        assert entry["source"] == "folder" and entry["enabled"] is True and entry["usable"] is True
        assert type(hub.drivers["beispiel"]).__name__ == "BeispielPrinter"
        assert "beispiel_driver" in sys.modules                   # now, and not a moment earlier, code runs
        assert hub.config.get("plugins") == {"printer.beispiel": {"enabled": True}}

        entry = await hub.set_plugin_enabled("printer.beispiel", False)
        assert entry["enabled"] is False and entry["usable"] is False
        assert isinstance(hub.drivers["beispiel"], UnavailablePrinter)
        assert "ausgeschaltet" in hub.states["beispiel"].message and hub.states["beispiel"].kind == "beispiel"
        await settle()
        await hub.stop()

    asyncio.run(scenario())
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["plugins"] == {
        "printer.beispiel": {"enabled": False}}


def test_rescan_finds_a_building_block_copied_in_later(tmp_path, registry, plugin_imports):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50"}]})
        await hub.start()
        assert isinstance(hub.drivers["beispiel"], UnavailablePrinter)
        assert "keinen Baustein" in hub.states["beispiel"].message     # nobody knows this type yet
        write_plugin(tmp_path / "plugins" / "beispiel")
        overview = await hub.rescan_plugins()
        listed = {entry["id"]: entry for entry in overview["plugins"]}
        assert listed["printer.beispiel"]["source"] == "folder"
        assert listed["printer.beispiel"]["enabled"] is False and listed["printer.beispiel"]["usable"] is False
        assert isinstance(hub.drivers["beispiel"], UnavailablePrinter)
        assert "ausgeschaltet" in hub.states["beispiel"].message       # found, but still switched off
        await hub.set_plugin_enabled("printer.beispiel", True)
        assert type(hub.drivers["beispiel"]).__name__ == "BeispielPrinter"
        await settle()
        await hub.stop()

    asyncio.run(scenario())


def test_switching_a_builtin_off_makes_its_printers_unavailable(tmp_path, registry):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"name": "Demo", "type": "demo", "scenario": "idle"}]})
        await hub.start()
        assert isinstance(hub.drivers["demo"], DemoPrinter)
        entry = await hub.set_plugin_enabled("printer.demo", False)
        assert entry["enabled"] is False and entry["builtin"] is True
        assert isinstance(hub.drivers["demo"], UnavailablePrinter)
        assert "Demo" in hub.states["demo"].message and "ausgeschaltet" in hub.states["demo"].message
        await hub.set_plugin_enabled("printer.demo", True)
        assert isinstance(hub.drivers["demo"], DemoPrinter)
        await settle()
        await hub.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("entry, block", [
    ({"id": "demo-marlin", "name": "Marlin USB (Demo)", "type": "marlin", "port": "/dev/ttyUSB0", "baud": 115200,
      "demo": True}, "printer.marlin"),
    ({"id": "demo-octopi", "name": "OctoPi (Demo)", "type": "octoprint", "host": "192.168.1.50", "demo": True},
     "printer.octoprint"),
])
def test_switching_a_builtin_off_takes_its_simulated_printers_offline_too(tmp_path, registry, entry, block):
    """The demo Marlin and OctoPrint printers are simulated, yet their building block decides as for a real printer
    (plugin test report of 2026-12-29, B1: switched off, the demo Marlin printer stayed online)."""
    from ampi.printers.demo import DemoMarlinPrinter, DemoOctoPrintPrinter
    simulated = DemoMarlinPrinter if entry["type"] == "marlin" else DemoOctoPrintPrinter

    async def scenario():
        hub = Hub(tmp_path)
        hub.config.update({"printers": [entry]})
        await hub.start()
        assert isinstance(hub.drivers[entry["id"]], simulated)
        await hub.set_plugin_enabled(block, False)
        assert isinstance(hub.drivers[entry["id"]], UnavailablePrinter)
        assert "ausgeschaltet" in hub.states[entry["id"]].message
        await hub.set_plugin_enabled(block, True)
        assert isinstance(hub.drivers[entry["id"]], simulated)
        await settle()
        await hub.stop()

    asyncio.run(scenario())


def test_set_plugin_enabled_refuses_an_unknown_id(tmp_path, registry):
    async def scenario():
        hub = Hub(tmp_path)
        with pytest.raises(ValueError, match="Unbekannter Baustein"):
            await hub.set_plugin_enabled("printer.gibt_es_nicht", True)
        assert hub.config.get("plugins") == {}

    asyncio.run(scenario())


# --- What the settings file keeps for a printer of a building block ------------
def test_a_plugin_printer_keeps_its_own_settings():
    stored = normalize_printer({"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50",
                               "access_code": "12345678", "model": "a1", "nozzle_mm": 0.4, "heads": 2,
                               "enclosed": True, "hotend": "hardened steel"}, set())
    assert stored["type"] == "beispiel" and stored["host"] == "192.168.1.50"
    assert stored["access_code"] == "12345678" and stored["model"] == "a1"
    assert stored["nozzle_mm"] == 0.4 and stored["heads"] == 2 and stored["enclosed"] is True
    assert stored["hotend"] == "hardened steel"
    assert "api_key" not in stored and "port" not in stored       # fields of the built-ins are not added


def test_a_plugin_printer_drops_what_does_not_belong_in_the_settings():
    stored = normalize_printer({"name": "Beispiel", "type": "beispiel", "nested": {"a": 1}, "list": [1, 2],
                                "nothing": None, "Bad Key": "text", "hotend!": "text", "3d": "text",
                                "lang": "x" * 501}, set())
    assert [key for key in stored if key not in plugins.GENERIC_PRINTER_KEYS] == []
    assert normalize_printer({"type": "beispiel", "lang": "x" * 500}, set())["lang"] == "x" * 500
    kept = normalize_printer({"type": "beispiel", **{f"feld_{i}": i for i in range(40)}}, set())
    assert len(kept) == len(plugins.GENERIC_PRINTER_KEYS) + 30           # at most 30 of them


def test_a_type_that_is_no_key_becomes_a_moonraker():
    for wrong in ("Beispiel", "", "x", "beispiel key", "hotend!", None, 7, {"a": 1}):
        assert normalize_printer({"name": "P", "type": wrong}, set())["type"] == "moonraker"
    assert normalize_printer({"name": "P"}, set())["type"] == "moonraker"
    assert normalize_printer({"name": "P", "type": "beispiel-drucker"}, set())["type"] == "beispiel-drucker"


def test_the_plugins_section_is_normalized(tmp_path):
    assert normalize_plugins(None) == {} and normalize_plugins([]) == {}
    assert normalize_plugins({"printer.a": {"enabled": True}, "Kein-Id": {"enabled": True},
                              "": {"enabled": True}, "printer.b": {}, "printer.c": {"enabled": 1},
                              "printer.d": True}) == {"printer.a": {"enabled": True}}


def test_the_plugins_section_survives_saving_other_sections(tmp_path):
    config = Config(tmp_path / "config.json")
    assert config.data["plugins"] == {}
    config.update({"plugins": {"printer.beispiel": {"enabled": True}, "Kein-Id": {"enabled": True},
                               "printer.andere": {"enabled": "ja"}, "printer.vierte": {"enabled": False}}})
    kept = {"printer.beispiel": {"enabled": True}, "printer.vierte": {"enabled": False}}
    assert config.data["plugins"] == kept
    config.update({"general": {"language": "de"},
                   "printers": [{"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50"}]})
    assert config.data["plugins"] == kept
    assert config.printer("beispiel")["type"] == "beispiel"
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["plugins"] == kept
    assert Config(tmp_path / "config.json").data["plugins"] == kept      # also after an AMPI restart


# --- Found in review: start errors, overlapping reloads, language, removal, kept settings ----------
def test_a_plugin_driver_that_fails_to_start_leaves_its_printer_unavailable(tmp_path, registry, plugin_imports):
    folder = write_plugin(tmp_path / "plugins" / "beispiel")
    module = folder / "beispiel_driver.py"
    module.write_text(module.read_text(encoding="utf-8")
                      + "    def __init__(self, cfg, on_update):\n        raise ValueError('port must be a number')\n",
                      encoding="utf-8")
    registry.discover(tmp_path / "plugins", packages=False)
    registry.configure({"printer.beispiel": {"enabled": True}})
    driver = create_driver(printer_cfg("Beispiel", "beispiel"), lambda state: None)
    assert isinstance(driver, UnavailablePrinter) and driver.state.kind == "beispiel"
    assert "Beispiel-Drucker" in driver.reason and "konnte nicht geladen werden" in driver.reason
    assert "port must be a number" in driver.state.message


def test_overlapping_reloads_run_one_after_the_other(tmp_path, registry):
    async def scenario():
        hub = Hub(tmp_path)
        demos = [{"name": f"Demo {i}", "type": "demo", "scenario": "idle"} for i in range(4)]
        hub.config.update({"printers": demos})
        await hub.start()
        hub.config.update({"printers": [{**demo, "scenario": "printing"} for demo in demos]})
        await asyncio.gather(hub.reload_printers(), hub.reload_printers(), hub.set_plugin_enabled("printer.demo", False),
                             hub.rescan_plugins())
        assert set(hub.drivers) == {p["id"] for p in hub.config.get("printers")} == set(hub.states)
        assert all(isinstance(driver, UnavailablePrinter) for driver in hub.drivers.values())
        await settle()
        await hub.stop()

    asyncio.run(scenario())


def test_the_reason_follows_a_language_switch(registry):
    from ampi import i18n
    reported = []
    driver = create_driver(printer_cfg("Beispiel", "beispiel"), lambda state: reported.append(state.message))
    assert "keinen Baustein" in driver.state.message
    i18n.set_language("en")
    driver.refresh()
    assert driver.state.message == driver.state.control_note == driver.reason
    assert driver.reason == "No building block for the printer type “beispiel”."
    assert reported == [driver.reason]                                   # the new text reaches the interface


def test_downloading_from_an_unavailable_printer_fails_like_the_drivers(registry):
    driver = create_driver(printer_cfg("Beispiel", "beispiel"), lambda state: None)

    async def first_block():
        return await driver.read_storage("model.3mf").__anext__()

    with pytest.raises(NotSupported, match="keinen Baustein"):
        asyncio.run(first_block())


def test_rescan_after_a_building_block_was_removed_leaves_its_printer_unavailable(tmp_path, registry, plugin_imports):
    import shutil
    folder = write_plugin(tmp_path / "plugins" / "beispiel")

    async def scenario():
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50"}]})
        await hub.start()
        await hub.set_plugin_enabled("printer.beispiel", True)
        assert type(hub.drivers["beispiel"]).__name__ == "BeispielPrinter"
        shutil.rmtree(folder)
        overview = await hub.rescan_plugins()
        assert "printer.beispiel" not in {entry["id"] for entry in overview["plugins"]}
        assert isinstance(hub.drivers["beispiel"], UnavailablePrinter)
        assert "keinen Baustein" in hub.states["beispiel"].message
        assert hub.config.printer("beispiel")["type"] == "beispiel"     # the printer itself stays configured
        await settle()
        await hub.stop()

    asyncio.run(scenario())


def test_switching_a_building_block_keeps_the_settings_of_its_printers(tmp_path, registry, plugin_imports):
    write_plugin(tmp_path / "plugins" / "beispiel")

    async def scenario():
        hub = Hub(tmp_path)
        hub.config.update({"printers": [{"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50",
                                         "access_code": "12345678", "nozzle_mm": 0.4}]})
        await hub.start()
        for enabled in (True, False, True):
            await hub.set_plugin_enabled("printer.beispiel", enabled)
            stored = hub.config.printer("beispiel")
            assert stored["access_code"] == "12345678" and stored["nozzle_mm"] == 0.4
            assert hub.drivers["beispiel"].cfg["access_code"] == "12345678"
        await settle()
        await hub.stop()

    asyncio.run(scenario())
