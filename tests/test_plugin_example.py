"""The example building block end to end: copy it into the plugin folder, find it, switch it on, drive a printer.

The test uses the shipped ``contrib/plugins/example-printer`` itself (not a stand-in), so the example plugin
authors copy stays a working driver: manifest, entry point, package layout and driver contract are all covered.
"""

import asyncio
import io
import os
import shutil
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from ampi import llm, plugin_process, plugins, printers, voice, webhooks
from ampi.config import normalize_printer
from ampi.hub import Hub
from ampi.printers import create_driver
from ampi.printers.base import NotSupported
from ampi.vision import Vision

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


async def drive_the_example(driver, updates) -> None:
    """What the example printer does, wherever it runs: online, two heaters, its greeting, two refusals."""
    await driver.start()
    state = driver.state
    for _ in range(100):              # the driver publishes at once and then about once per second
        if state.online and len(state.heaters) == 2:
            break
        await asyncio.sleep(0.1)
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
    await driver.set_temperature("nozzle", 80)
    for _ in range(50):
        if state.find_heater("nozzle").target == 80.0:
            break
        await asyncio.sleep(0.1)
    assert state.find_heater("nozzle").target == 80.0

    await driver.stop()
    assert state.online is False


def test_the_example_building_block_end_to_end(tmp_path, registry, plugin_imports, hosts):
    install_example(tmp_path)
    updates = []

    async def scenario():
        hub = Hub(tmp_path)
        hosts.configure(data_dir=tmp_path, hub=hub)
        overview = await hub.rescan_plugins()

        listed = {entry["id"]: entry for entry in overview["plugins"]}
        entry = listed[PLUGIN_ID]
        assert entry["source"] == "folder" and entry["location"] == str(tmp_path / "plugins" / "example-printer")
        assert entry["kind"] == "printer" and entry["key"] == "example-virtual"
        assert entry["enabled"] is False and entry["usable"] is False and entry["problem"] == ""
        assert DRIVER_MODULE not in sys.modules                  # discovery read plugin.json, nothing else

        entry = await hub.set_plugin_enabled(PLUGIN_ID, True)
        assert entry["enabled"] is True and entry["usable"] is True and entry["mode"] == "process"
        assert hub.config.get("plugins") == {PLUGIN_ID: {"enabled": True}}

        cfg = normalize_printer({"id": "v1", "name": "V1", "type": "example-virtual",
                                 "nozzle_target": 60, "greeting": "Hello from a building block"}, set())
        # In a process of its own, the default for a block that allows it: the same driver, behind the proxy
        driver = create_driver(cfg, updates.append)
        assert type(driver).__name__ == "ExampleVirtualProcessPrinter" and driver.kind == "example-virtual"
        await drive_the_example(driver, updates)
        assert DRIVER_MODULE not in sys.modules and hosts.status(PLUGIN_ID)["state"] == "running"

        # Inside AMPI, as chosen under Settings → Building blocks: the process stops, the class is imported
        entry = await hub.set_plugin(PLUGIN_ID, runtime="inprocess")
        assert entry["mode"] == "inprocess" and hosts.status(PLUGIN_ID) is None
        driver = create_driver(cfg, updates.append)
        assert type(driver).__name__ == "VirtualPrinter" and driver.kind == "example-virtual"
        await drive_the_example(driver, updates)
        await hub.stop()

    asyncio.run(scenario())


# --- The example notification format: a building block in its own process ------------------------------------------

NOTIFY_EXAMPLE = Path(__file__).resolve().parents[1] / "contrib" / "plugins" / "example-notify"
NOTIFY_ID = "example.plain-text"
NOTIFY_MODULE = "ampi_example_notify.text"


@pytest.fixture
def hosts(monkeypatch):
    """A process manager of its own, so no process of this test outlives it or meets another test's."""
    manager = plugin_process.ProcessManager()
    monkeypatch.setattr(plugin_process, "HOSTS", manager)
    yield manager
    for current in list(manager._processes.values()) + manager._retired:
        current._abandon()


def test_the_example_notification_format_runs_in_its_own_process(tmp_path, registry, plugin_imports, hosts):
    target = tmp_path / "plugins" / "example-notify"
    shutil.copytree(NOTIFY_EXAMPLE, target, ignore=shutil.ignore_patterns("__pycache__"))
    hook = {"id": "w1", "name": "Werkstatt", "url": "https://hooks.example/token", "format": "example-text",
            "events": "all", "secret": "", "enabled": True, "prefix": "Werkstatt", "with_progress": True}
    record = {"printer_id": "x1", "printer_name": "X1C", "kind": "progress", "severity": "info",
              "text": "Druck läuft", "ts": 0}
    state = {"status": "printing", "filename": "teil.3mf", "progress": 0.42, "remaining_s": 600, "elapsed_s": 60}

    async def scenario():
        hub = Hub(tmp_path)
        hosts.configure(data_dir=tmp_path, hub=hub)
        listed = {entry["id"]: entry for entry in (await hub.rescan_plugins())["plugins"]}
        entry = listed[NOTIFY_ID]
        assert entry["kind"] == "notify" and entry["key"] == "example-text" and entry["source"] == "folder"
        assert entry["runtime"] == ["process", "inprocess"] and entry["enabled"] is False

        entry = await hub.set_plugin_enabled(NOTIFY_ID, True)
        assert entry["usable"] is True and entry["mode"] == "process"
        body, headers = await webhooks.build(hook, record, state)
        assert body == "Werkstatt X1C: Druck läuft (42 %)".encode("utf-8")
        assert headers == {"Content-Type": "text/plain; charset=utf-8"}
        assert NOTIFY_MODULE not in sys.modules                  # it ran in its own process, not in AMPI's
        status = hosts.status(NOTIFY_ID)
        assert status["state"] == "running" and status["pid"] not in (None, os.getpid())

        body, _ = await webhooks.build({**hook, "prefix": "", "with_progress": False}, record, state)
        assert body == "X1C: Druck läuft".encode("utf-8")

        entry = await hub.set_plugin(NOTIFY_ID, runtime="inprocess")
        assert entry["mode"] == "inprocess" and hosts.status(NOTIFY_ID) is None
        body, _ = await webhooks.build(hook, record, state)
        assert body == "Werkstatt X1C: Druck läuft (42 %)".encode("utf-8")
        assert NOTIFY_MODULE in sys.modules
        await hosts.stop_all()

    asyncio.run(scenario())


# --- The example speech output: bytes out of a process of its own ---------------------------------------------------

CHIME_EXAMPLE = Path(__file__).resolve().parents[1] / "contrib" / "plugins" / "example-chime"


def test_the_example_chime_speaks_from_its_own_process(tmp_path, registry, plugin_imports, hosts):
    shutil.copytree(CHIME_EXAMPLE, tmp_path / "plugins" / "example-chime", ignore=shutil.ignore_patterns("__pycache__"))

    async def scenario():
        hub = Hub(tmp_path)
        hosts.configure(data_dir=tmp_path, hub=hub)
        await hub.rescan_plugins()
        entry = await hub.set_plugin_enabled("example.chime", True)
        assert entry["usable"] is True and entry["mode"] == "process"
        audio = await voice.synthesize({"provider": "example-chime", "example-chime": {"pitch": 660}}, "Druck fertig")
        status = hosts.status("example.chime")
        await hosts.stop_all()
        return audio, status

    (data, media), status = asyncio.run(scenario())
    assert media == "audio/wav" and status["state"] == "running"
    with wave.open(io.BytesIO(data)) as sound:
        assert (sound.getnchannels(), sound.getsampwidth(), sound.getframerate()) == (1, 2, 22050)
        assert 0.85 < sound.getnframes() / sound.getframerate() < 0.95
    assert "ampi_example_chime.voice" not in sys.modules


# --- The example image check: your own question, asked through AMPI -------------------------------------------------

QUESTION_EXAMPLE = Path(__file__).resolve().parents[1] / "contrib" / "plugins" / "example-question"


class AnsweringAssistant:
    ready = True

    def __init__(self, answer: str):
        self.answer = answer
        self.prompts: list[str] = []

    async def ask_image(self, prompt, question, image, parse, max_tokens=400):
        self.prompts.append(prompt)
        return parse(self.answer), "Attrappe"


def test_the_example_image_check_asks_your_question_from_its_own_process(tmp_path, registry, plugin_imports, hosts):
    shutil.copytree(QUESTION_EXAMPLE, tmp_path / "plugins" / "example-question",
                    ignore=shutil.ignore_patterns("__pycache__"))
    plugins.REGISTRY.discover(tmp_path / "plugins", packages=False)
    plugins.REGISTRY.configure({"example.question": {"enabled": True}})
    hosts.configure(data_dir=tmp_path)
    cfg = {"enabled": True, "backend": "example-question",
           "example-question": {"question": "Löst sich die erste Schicht?"}}

    async def check(answer: str) -> dict:
        assistant = AnsweringAssistant(answer)
        vision = Vision(SimpleNamespace(config={"vision": cfg}, assistant=assistant))
        result = await vision._engine("example-question")(vision).check(b"\xff\xd8bild", "image/jpeg")
        return result, assistant.prompts

    async def scenario():
        results = [await check("FAILURE: Die Ecke hebt sich."), await check("OK. Alles haftet.")]
        await hosts.stop_all()
        return results

    (failed, prompts), (fine, _) = asyncio.run(scenario())
    assert failed == {"visible": True, "failure": True, "confidence": 0.8, "reason": "Die Ecke hebt sich"}
    assert fine["failure"] is False and fine["reason"] == "Alles haftet"
    assert "Question: Löst sich die erste Schicht?" in prompts[0] and "in German" in prompts[0]
    assert "ampi_example_question.check" not in sys.modules


# --- The example AI provider: AMPI's tools from a process of its own -----------------------------------------------

OFFLINE_EXAMPLE = Path(__file__).resolve().parents[1] / "contrib" / "plugins" / "example-offline"


def test_the_example_offline_provider_answers_through_ampis_tools(tmp_path, registry, plugin_imports, hosts):
    shutil.copytree(OFFLINE_EXAMPLE, tmp_path / "plugins" / "example-offline",
                    ignore=shutil.ignore_patterns("__pycache__"))
    plugins.REGISTRY.discover(tmp_path / "plugins", packages=False)
    plugins.REGISTRY.configure({"example.offline-status": {"enabled": True}})
    hosts.configure(data_dir=tmp_path)
    asked = []

    async def run_tool(name, args):
        asked.append(args["printer"])
        if args["printer"].lower() == "u1":
            return {"id": "u1", "name": "U1", "status": "druckt", "file": "teil.gcode", "progress_percent": 42}
        return {"error": "Drucker nicht gefunden. Vorhanden: U1, X1C"}

    async def scenario():
        provider = llm.create_provider({"id": "o1", "name": "Offline", "kind": "example-offline", "enabled": True},
                                       {"timeout_s": 30})
        found = await provider.chat("s", [], "Wie geht es dem U1?", [{"name": "get_printer_status"}], run_tool)
        missing = await provider.chat("s", [], "Und der Voron?", [{"name": "get_printer_status"}], run_tool)
        model = await provider.resolve_model()
        await hosts.stop_all()
        return found, missing, model

    found, missing, model = asyncio.run(scenario())
    assert found == "U1: druckt, teil.gcode, 42 %." and asked[:4] == ["Wie", "geht", "es", "dem"]
    assert missing == "Drucker nicht gefunden. Vorhanden: U1, X1C" and model == "offline"
    assert "ampi_example_offline.provider" not in sys.modules
