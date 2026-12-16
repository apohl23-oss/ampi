"""Printer drivers in their own process (stage 2, docs/adr/0003): the state stream, commands, the helpers the hub
awaits, files in pieces, a crash and a search that makes the driver anew.

These tests start real host processes, like tests/test_plugin_process.py, whose fixtures they use.
"""

import asyncio
import os
import sys
import time

import pytest

from ampi import plugin_process, plugins
from ampi.hub import Hub
from ampi.i18n import tr
from ampi.plugin_process import protocol
from ampi.plugin_process.kinds import printer as printer_kind
from ampi.printers import NotSupported, PrinterError, create_driver
from tests.test_plugin_process import registry, use, write_block  # noqa: F401 (registry is a fixture)

DRIVER = '''
import asyncio
import math
import os

from ampi.model import Filament, Heater
from ampi.printers.base import NotSupported, PrinterDriver, PrinterError, check_target

BIG = bytes(range(256)) * 9000                  # 2.3 MB: more than one piece of the wire format


class Werk(PrinterDriver):
    kind = "werk"
    remaps_gcode = True
    detects_spools = True

    def __init__(self, cfg, on_update):
        super().__init__(cfg, on_update)
        self.files = {}
        self.state.can_upload = True
        self.state.can_manage_storage = True
        self.state.heaters = [Heater(id="extruder", label="Düse", kind="nozzle", actual=20.0, target=0.0,
                                     max_temp=300.0)]
        self.state.filaments = [Filament(slot="1", label="Fach 1", material="PLA", color="#FF0000")]
        self.state.message = "|".join([str(cfg.get("farbe")), ",".join(sorted(cfg)), str(os.getpid())])

    async def run(self):
        self.state.online = True
        self.state.status = "standby"
        self.state.progress = math.nan          # a sensor that reads nothing
        self.state.plate_clear = True           # the hub's, never the block's
        self.publish()
        while True:
            await asyncio.sleep(3600)

    async def pause(self):
        raise PrinterError("Nichts zu pausieren.")

    async def resume(self):
        pass

    async def cancel(self):
        os._exit(3)                             # a block that crashes

    async def set_temperature(self, heater_id, target):
        heater, target = check_target(self.state, heater_id, target)
        heater.target = target
        self.publish()

    async def set_fan(self, fan_id, speed):
        raise NotSupported("Kein Lüfter.")

    async def heaters_off(self):
        pass

    async def upload(self, filename, data):
        self.files[filename] = bytes(data)

    def upload_path(self, filename):
        return "/cache/" + filename

    async def download(self, filename):
        return BIG if filename == "gross.gcode" else self.files[filename]

    async def snapshot(self):
        self.stale_image_time = 1797000000.0
        return b"\\xff\\xd8bild", "image/jpeg"

    def tool_slots(self):
        return {0: "1", 1: "2"}

    def slot_options(self):
        return {"materials": ["PLA", "PETG"]}

    def cache_folder(self):
        return "/cache"

    def storage_folders(self):
        return [("/cache", "Cache")]

    def slot_proposal(self, tools):
        return {str(tool["index"]): "1" for tool in tools}

    async def filament_mapping(self, tools, chosen):        # a helper as a coroutine function (plugin API 1.1)
        return [[int(k), int(v)] for k, v in sorted((chosen or {}).items())], ["Filament 1 → Fach 1"]

    def mapped_heads(self, mappings):
        return {0: 1}

    def check_slot(self, slot, material, color):
        if material not in ("PLA", "PETG"):
            raise PrinterError("Material passt nicht.")
        return "Fach " + slot, material, color, "Rot"

    async def read_storage(self, path):
        yield len(BIG)
        yield BIG[:1000]
        yield BIG[1000:]
'''

FIELDS = [{"key": "farbe", "label": "Farbe", "type": "text"}]


def add_block(tmp_path):
    folder = tmp_path / "plugins"
    write_block(folder, "druckwerk", DRIVER, id="printer.druckwerk", kind="printer", key="werk",
                entry="proc_druckwerk:Werk", fields=FIELDS)
    return folder


async def until(check, seconds: float = 15.0) -> None:
    end = time.monotonic() + seconds
    while not check():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        await asyncio.sleep(0.05)


def cfg(**changes) -> dict:
    return {"id": "w1", "name": "Werk 1", "type": "werk", "enabled": True, "host": "192.168.1.50",
            "camera_url": "", "farbe": "rot", "access_code": "nicht-fuer-den-baustein", **changes}


def test_a_printer_driver_runs_in_its_own_process(registry, tmp_path):
    use(add_block(tmp_path), "printer.druckwerk")
    updates = []

    async def scenario():
        driver = create_driver(cfg(), updates.append)
        assert type(driver).__name__ == "WerkProcessPrinter" and driver.kind == "werk"
        with pytest.raises(PrinterError, match=tr("The printer is not connected.")):
            await driver.pause()                                # nothing is connected before start
        await driver.start()
        state = driver.state
        await until(lambda: state.online)
        farbe, keys, pid = state.message.split("|")
        assert farbe == "rot" and int(pid) != os.getpid()
        assert keys.split(",") == ["camera_url", "enabled", "farbe", "host", "id", "name", "type"]
        assert (state.id, state.name, state.kind, state.status) == ("w1", "Werk 1", "werk", "standby")
        assert state.progress is None and state.plate_clear is False and updates[-1] is state
        assert state.filaments[0].label == "Fach 1" and state.heaters[0].max_temp == 300.0

        # What the hub asks without waiting came along with the state
        assert driver.remaps_gcode and driver.detects_spools and not driver.start_needs_mapping
        assert driver.tool_slots() == {0: "1", 1: "2"} and driver.slot_options() == {"materials": ["PLA", "PETG"]}
        assert driver.cache_folder() == "/cache" and driver.storage_folders() == [("/cache", "Cache")]
        assert driver.provides("upload") and not driver.provides("start_print")

        await driver.set_temperature("extruder", 210)
        await until(lambda: state.heaters[0].target == 210.0)
        with pytest.raises(PrinterError, match="Nichts zu pausieren."):
            await driver.pause()
        with pytest.raises(NotSupported, match="Kein Lüfter."):
            await driver.set_fan("teil", 0.5)
        with pytest.raises(NotSupported, match=tr("This printer cannot be moved from AMPI.")):
            await driver.jog("x", 10)                           # not in the block: PrinterDriver answers in AMPI
        assert await driver.print_usage("a.gcode") is None

        # The helpers that depend on their arguments: the hub awaits them
        assert await plugins.settle(driver.upload_path("a.gcode")) == "/cache/a.gcode"
        assert await plugins.settle(driver.slot_proposal([{"index": 0}])) == {"0": "1"}
        assert await plugins.settle(driver.filament_mapping([], {"0": "1"})) == ([[0, 1]], ["Filament 1 → Fach 1"])
        assert await plugins.settle(driver.mapped_heads([[0, 1]])) == {0: 1}
        assert await plugins.settle(driver.check_slot("1", "PETG", "#00FF00")) == ("Fach 1", "PETG", "#00FF00", "Rot")
        with pytest.raises(PrinterError, match="Material passt nicht."):
            await plugins.settle(driver.check_slot("1", "Holz", "#00FF00"))

        # Files larger than one piece of the wire format, both ways
        data = os.urandom(3 * protocol.CHUNK + 5)
        await driver.upload("teil.gcode", data)
        assert await driver.download("teil.gcode") == data
        big = await driver.download("gross.gcode")
        assert len(big) == 256 * 9000 and big[:3] == b"\x00\x01\x02"
        stream = driver.read_storage("/cache/gross.gcode")
        size = await stream.__anext__()
        parts = [part async for part in stream]
        assert size == len(big) and b"".join(parts) == big and max(len(part) for part in parts) <= protocol.CHUNK
        assert await driver.snapshot() == (b"\xff\xd8bild", "image/jpeg")
        assert driver.stale_image_time == 1797000000.0

        status = plugin_process.HOSTS.status("printer.druckwerk")
        await driver.stop()
        assert plugin_process.HOSTS.status("printer.druckwerk")["state"] == "running"     # other printers may use it
        await plugin_process.HOSTS.stop_all()
        return status

    status = asyncio.run(scenario())
    assert status["state"] == "running" and status["crashes"] == 0
    assert "proc_druckwerk" not in sys.modules


def test_a_printer_comes_back_after_its_block_crashed(registry, tmp_path):
    use(add_block(tmp_path), "printer.druckwerk")

    async def scenario():
        driver = create_driver(cfg(), lambda _state: None)
        await driver.start()
        await until(lambda: driver.state.online)
        first = driver.state.message.split("|")[2]
        with pytest.raises(PrinterError):
            await driver.cancel()                           # the block ends its process
        await until(lambda: not driver.state.online)
        offline = driver.state.message
        await until(lambda: driver.state.online, 20)        # started again, the driver made anew
        second = driver.state.message.split("|")[2]
        status = plugin_process.HOSTS.status("printer.druckwerk")
        await driver.stop()
        await plugin_process.HOSTS.stop_all()
        return first, second, offline, status

    first, second, offline, status = asyncio.run(scenario())
    assert first != second and status["crashes"] == 1
    assert offline.startswith(tr("The building block “{name}” stopped: {error}", name="Prozess druckwerk",
                                 error="")[:20])


def test_the_hub_makes_the_driver_anew_when_its_block_is_found_again(registry, tmp_path):
    add_block(tmp_path)

    async def scenario():
        hub = Hub(tmp_path)
        plugin_process.HOSTS.configure(data_dir=tmp_path, hub=hub)
        hub.config.update({"printers": [cfg()]})
        await hub.rescan_plugins()
        await hub.set_plugin_enabled("printer.druckwerk", True)
        driver = hub.drivers["w1"]
        await until(lambda: driver.state.online)
        first = driver.state.message.split("|")[2]

        text = await hub.describe("w1", "set_slot", {"slot": "1", "material": "PLA", "color": "#FF0000"})
        with pytest.raises(PrinterError, match="Material passt nicht."):
            await hub.describe("w1", "set_slot", {"slot": "1", "material": "Holz", "color": "#FF0000"})
        report = await hub.analyze_gcode(b"G28\nG1 X10 E1\n", "teil.gcode", "w1")

        await hub.rescan_plugins()              # new Plugin objects: the old process stops, the driver is made anew
        renewed = hub.drivers["w1"]
        await until(lambda: renewed.state.online)
        second = renewed.state.message.split("|")[2]

        await hub.set_plugin_enabled("printer.druckwerk", False)
        off = hub.drivers["w1"]
        status = plugin_process.HOSTS.status("printer.druckwerk")
        await hub.stop()
        return driver, renewed, off, first, second, text, report, status

    driver, renewed, off, first, second, text, report, status = asyncio.run(scenario())
    assert renewed is not driver and type(renewed) is not type(driver) and first != second
    assert "Fach 1" in text and "Rot" in text
    assert report["slot_proposal"] == {str(tool["index"]): "1" for tool in report.get("tools") or []}
    assert type(off).__name__ == "UnavailablePrinter"
    assert status is None or status["state"] == "stopped"


def test_the_state_from_a_block_is_checked_field_by_field():
    from ampi.model import PrinterState

    state = PrinterState(id="w1", name="Werk 1", kind="werk")
    state.job, state.queued = "job-1", 2
    refused = printer_kind.apply_state(state, {
        "online": True, "status": "printing", "progress": 0.5, "layer": 3.0, "message": "x" * 5000,
        "heaters": [{"id": "e", "label": "Düse", "kind": "nozzle", "actual": 200}],
        "filaments": [{"slot": "1", "label": "Fach 1", "spool": {"id": 7}}],
        "fans": [{"label": "ohne id"}],                       # a fan without its id: refused, the old list stays
        "position": [1, 2, "drei"], "detection": {"spaghetti": True},
        "id": "fremd", "name": "fremd", "job": "fremd", "queued": 99, "unknown": 1})
    assert sorted(refused) == ["fans", "position"]
    assert (state.online, state.status, state.progress, state.layer) == (True, "printing", 0.5, 3)
    assert len(state.message) == printer_kind.MAX_TEXT
    assert state.heaters[0].actual == 200.0 and state.filaments[0].spool is None
    assert (state.id, state.name, state.job, state.queued) == ("w1", "Werk 1", "job-1", 2)
    assert state.detection == {"spaghetti": True} and state.fans == []


def test_a_printer_block_without_a_driver_class_says_so(registry, tmp_path):
    folder = tmp_path / "plugins"
    write_block(folder, "leer", "def Werk(cfg, on_update):\n    return None\n", id="printer.leer", kind="printer",
                key="leer", entry="proc_leer:Werk")
    use(folder, "printer.leer")

    async def scenario():
        driver = create_driver(cfg(type="leer"), lambda _state: None)
        await driver.start()
        await until(lambda: driver.state.message != "")
        message = driver.state.message
        await driver.stop()
        await plugin_process.HOSTS.stop_all()
        return message

    assert asyncio.run(scenario()) == printer_kind.not_provided("Prozess leer")


class FakeProcess:
    """A process whose block answers create only after it has sent the driver's first state – the order the pipe
    allows when AMPI reads the answer and the state in one go."""

    name = "Prozess druckwerk"
    generation = 1
    running = True
    error = ""

    def __init__(self):
        self.listeners, self.closed, self.ended = {}, [], asyncio.Event()

    async def ask(self, method, params, timeout):
        assert method == "create" and params["cfg"]["farbe"] == "rot" and "access_code" not in params["cfg"]
        self.listeners["publish"]({"ref": params["ref"], "handle": 1, "state": {"online": True, "status": "standby"},
                                   "traits": {"provides": ["upload"], "cache_folder": "/cache"}})
        return {"handle": 1}

    async def ask_running(self, method, params, timeout):
        self.closed.append(params["handle"])

    async def wait_ended(self, generation=None):
        await self.ended.wait()


def test_the_first_state_may_come_before_the_answer_to_create(registry, tmp_path, monkeypatch):
    use(add_block(tmp_path), "printer.druckwerk")
    fake = FakeProcess()
    monkeypatch.setattr(plugin_process, "HOSTS", type("Hosts", (), {"process": lambda self, plugin: fake})())

    async def scenario():
        driver = create_driver(cfg(), lambda _state: None)
        await driver.start()
        await until(lambda: driver.state.online)
        traits = (driver.cache_folder(), driver.provides("upload"))
        # A state of a driver nobody waits for (its printer was stopped while it was made): AMPI closes it, once
        printer_kind._publish(fake, {"ref": -1, "handle": 7, "state": {}})
        printer_kind._publish(fake, {"ref": -1, "handle": 7, "state": {}})
        await asyncio.sleep(0.05)
        await driver.stop()
        return driver.state.status, traits, fake.closed

    status, traits, closed = asyncio.run(scenario())
    assert status == "standby" and traits == ("/cache", True)
    assert closed == [7, 1]                 # the orphan once, then the driver's own handle on stop
