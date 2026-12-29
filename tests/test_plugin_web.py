"""The building blocks web API: listing, switching, rescanning and the monitoring token's limits."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import plugins, printers
from ampi.hub import Hub
from ampi.printers.unavailable import UnavailablePrinter
from ampi.web import create_app

BUILT_INS = ("moonraker", "bambu", "flashforge", "reprap", "octoprint", "prusalink", "marlin", "demo")


@pytest.fixture
def registry(monkeypatch):
    """Every test works on a registry of its own holding only the built-ins (like test_plugin_printers.py)."""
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


def write_plugin(folder: Path, name: str = "beispiel") -> Path:
    """A folder building block: plugin.json plus a tiny module with a real PrinterDriver subclass."""
    folder.mkdir(parents=True, exist_ok=True)
    module = f"{name}_driver"
    manifest = {"id": f"printer.{name}", "kind": "printer", "key": name, "name": "Beispiel-Drucker",
                "version": "1.2.0", "api": ">=1.0,<2", "entry": f"{module}:BeispielPrinter",
                "description": "Ein Drucker aus dem Plugin-Ordner.", "permissions": ["network"]}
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


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_get_plugins_lists_the_eight_built_ins(tmp_path, registry):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.get("/api/plugins")
            assert resp.status == 200
            data = await resp.json()
            assert data["api"] == plugins.API_VERSION_TEXT
            assert data["folder"] == str(tmp_path / "plugins")
            builtins = [p for p in data["plugins"] if p["source"] == "builtin"]
            assert [p["id"] for p in builtins] == [f"printer.{key}" for key in BUILT_INS]
            assert all(p["builtin"] is True for p in builtins)

    asyncio.run(scenario())


def test_put_switches_a_folder_plugin_and_its_printer_driver(tmp_path, registry, plugin_imports):
    write_plugin(tmp_path / "plugins" / "beispiel")

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            hub.config.update({"printers": [{"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50"}]})
            await hub.reload_printers()
            assert isinstance(hub.drivers["beispiel"], UnavailablePrinter)

            resp = await client.put("/api/plugins/printer.beispiel", json={"enabled": True})
            assert resp.status == 200
            entry = await resp.json()
            assert entry["id"] == "printer.beispiel" and entry["source"] == "folder"
            assert entry["enabled"] is True and entry["usable"] is True
            assert type(hub.drivers["beispiel"]).__name__ == "BeispielPrinter"

            resp = await client.put("/api/plugins/printer.beispiel", json={"enabled": False})
            assert resp.status == 200
            entry = await resp.json()
            assert entry["enabled"] is False and entry["usable"] is False
            assert isinstance(hub.drivers["beispiel"], UnavailablePrinter)
            await asyncio.sleep(0.05)

    asyncio.run(scenario())


def test_put_with_a_bad_body_is_refused(tmp_path, registry):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            for body in ({}, {"enabled": "yes"}, {"enabled": 1}, {"enabled": True, "extra": 1}, []):
                resp = await client.put("/api/plugins/printer.demo", json=body)
                assert resp.status == 400, body
                error = (await resp.json())["error"]
                assert "Baustein" in error
            resp = await client.put("/api/plugins/printer.gibt_es_nicht", json={"enabled": True})
            assert resp.status == 400

    asyncio.run(scenario())


def test_the_monitoring_token_may_read_but_not_switch_or_rescan(tmp_path, registry):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["server"] = {"access_token": "full-token", "read_token": "watch-token"}
        async with TestClient(TestServer(create_app(hub))) as client:
            assert (await client.get("/api/plugins", headers=auth("watch-token"))).status == 200
            assert (await client.put("/api/plugins/printer.demo", json={"enabled": False},
                                     headers=auth("watch-token"))).status == 403
            assert (await client.post("/api/plugins/rescan", headers=auth("watch-token"))).status == 403
            assert (await client.put("/api/plugins/printer.demo", json={"enabled": False},
                                     headers=auth("full-token"))).status == 200

    asyncio.run(scenario())


def test_rescan_finds_a_plugin_folder_added_after_start(tmp_path, registry, plugin_imports):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            listed = await (await client.get("/api/plugins")).json()
            assert "printer.beispiel" not in {p["id"] for p in listed["plugins"]}
            write_plugin(tmp_path / "plugins" / "beispiel")
            resp = await client.post("/api/plugins/rescan")
            assert resp.status == 200
            found = {p["id"]: p for p in (await resp.json())["plugins"]}
            assert found["printer.beispiel"]["source"] == "folder"
            assert found["printer.beispiel"]["enabled"] is False
            assert found["printer.beispiel"]["usable"] is False

    asyncio.run(scenario())


def test_put_config_ignores_the_plugins_section(tmp_path, registry):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.put("/api/plugins/printer.demo", json={"enabled": False})
            assert resp.status == 200
            cfg = await (await client.get("/api/config")).json()
            assert cfg["plugins"] == {"printer.demo": {"enabled": False}}
            cfg["plugins"] = {"printer.demo": {"enabled": True}}
            resp = await client.put("/api/config", json=cfg)
            assert resp.status == 200
            saved = await resp.json()
            assert saved["plugins"] == {"printer.demo": {"enabled": False}}
            assert hub.config.get("plugins") == {"printer.demo": {"enabled": False}}
            assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["plugins"] == {
                "printer.demo": {"enabled": False}}

    asyncio.run(scenario())


def test_the_list_says_why_a_module_could_not_be_loaded_until_a_search_finds_it_fixed(tmp_path, registry,
                                                                                        plugin_imports):
    """Plugin test report of 2026-12-29, B2: a module that failed to import left its printer unavailable, while the
    list of building blocks showed the block as usable without a word. Now it carries the failure; Search again
    tries the module once more."""
    folder = write_plugin(tmp_path / "plugins" / "beispiel")
    module = folder / "beispiel_driver.py"
    working = module.read_text(encoding="utf-8")
    module.write_text('raise RuntimeError("kaputt beim Import")\n', encoding="utf-8")

    async def listed(client, resp=None) -> dict:
        resp = resp or await client.get("/api/plugins")
        return {p["id"]: p for p in (await resp.json())["plugins"]}

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            hub.config.update({"printers": [{"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50"}]})
            assert (await listed(client))["printer.beispiel"]["failure"] == ""     # nothing asked for it yet
            assert (await client.put("/api/plugins/printer.beispiel", json={"enabled": True})).status == 200
            await hub.reload_printers()
            assert isinstance(hub.drivers["beispiel"], UnavailablePrinter)
            entry = (await listed(client))["printer.beispiel"]
            assert entry["usable"] is True and entry["problem"] == ""
            assert "konnte nicht geladen werden" in entry["failure"] and "kaputt beim Import" in entry["failure"]
            module.write_text(working, encoding="utf-8")
            sys.modules.pop("beispiel_driver", None)
            found = await listed(client, await client.post("/api/plugins/rescan"))
            assert found["printer.beispiel"]["failure"] == ""
            await hub.reload_printers()
            assert not isinstance(hub.drivers["beispiel"], UnavailablePrinter)
            assert (await listed(client))["printer.beispiel"]["failure"] == ""
            await asyncio.sleep(0.05)

    asyncio.run(scenario())


def test_switching_on_an_unusable_plugin_never_loads_it(tmp_path, registry, plugin_imports):
    folder = write_plugin(tmp_path / "plugins" / "beispiel")
    manifest = json.loads((folder / plugins.PLUGIN_FILE).read_text(encoding="utf-8"))
    (folder / plugins.PLUGIN_FILE).write_text(json.dumps({**manifest, "api": ">=99"}), encoding="utf-8")

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            hub.config.update({"printers": [{"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50"}]})
            resp = await client.put("/api/plugins/printer.beispiel", json={"enabled": True})
            assert resp.status == 200
            entry = await resp.json()
            assert entry["enabled"] is True and entry["usable"] is False and "99" in entry["problem"]
            await hub.reload_printers()
            assert isinstance(hub.drivers["beispiel"], UnavailablePrinter)
            assert "beispiel_driver" not in sys.modules                # its code never ran
            await asyncio.sleep(0.05)

    asyncio.run(scenario())
