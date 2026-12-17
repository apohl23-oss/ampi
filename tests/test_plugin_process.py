"""Building blocks in their own process (stage 2, docs/adr/0003): manifest and runtime choice, the host and its
protocol, crashes, time limits, stopping, the web API and the limits of levels A and B.

These tests start real host processes (``python -P -m ampi plugin-host``), a few hundred milliseconds each.
"""

import ast
import asyncio
import json
import os
import socket
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import llm, plugin_process, plugins, voice, webhooks
from ampi.vision import Vision
from ampi.hub import Hub
from ampi.plugin_process import containment, kinds, protocol
from ampi.plugin_process import process as process_module
from ampi.plugin_process.kinds import notify as notify_kind
from ampi.web import create_app

RECORD = {"printer_id": "u1", "printer_name": "U1", "kind": "print_finished", "severity": "info",
          "text": "U1: Druck fertig – Würfel.", "action": "none", "ts": 1797000000.0, "image": ""}
LINUX_LANDLOCK = containment.landlock_abi() > 0


@pytest.fixture
def registry(monkeypatch):
    """A registry and a process manager of their own: no test sees another's building blocks or processes."""
    fresh = plugins.Registry()
    monkeypatch.setattr(plugins, "REGISTRY", fresh)
    webhooks.register_builtins()
    hosts = plugin_process.ProcessManager()
    monkeypatch.setattr(plugin_process, "HOSTS", hosts)
    yield fresh
    for current in list(hosts._processes.values()) + hosts._retired:
        current._abandon()                       # anything a failing test left running


def write_block(folder: Path, name: str, body: str, **changes) -> Path:
    """A folder building block of kind notify that runs in its own process unless changes say otherwise."""
    target = folder / name
    target.mkdir(parents=True, exist_ok=True)
    module = f"proc_{name}"
    manifest = {"id": f"notify.{name}", "kind": "notify", "key": name, "name": f"Prozess {name}",
                "version": "1.0.0", "api": ">=1.1,<2", "entry": f"{module}:build", "runtime": ["process"],
                "fields": [{"key": "kanal", "label": "Kanal", "type": "text"}]}
    manifest.update(changes)
    (target / plugins.PLUGIN_FILE).write_text(json.dumps(manifest), encoding="utf-8")
    (target / f"{module}.py").write_text(body, encoding="utf-8")
    return target


def use(folder: Path, *ids: str, **extra) -> None:
    plugins.REGISTRY.discover(folder, packages=False)
    settings = {plugin_id: {"enabled": True} for plugin_id in ids}
    settings.update(extra)
    plugins.REGISTRY.configure(settings)


def hook(name: str, **values) -> dict:
    return {"id": name, "name": name, "url": "https://hooks.example/geheim-token", "format": name,
            "events": "all", "secret": "s", "enabled": True, **values}


def alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(0x1000, False, int(pid))         # query limited information
        if not handle:
            return False
        code = ctypes.c_ulong()
        k32.GetExitCodeProcess(handle, ctypes.byref(code))
        k32.CloseHandle(handle)
        return code.value == 259                                   # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():                                              # a zombie is gone, only not reaped yet
        try:
            return stat.read_text().split(")")[-1].split()[0] != "Z"
        except (FileNotFoundError, ProcessLookupError):            # reaped between exists() and read_text()
            return False
    return True


async def gone(pid: int, seconds: float = 6.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not alive(pid):
            return True
        await asyncio.sleep(0.1)
    return not alive(pid)


# --- Manifest, runtime choice ---------------------------------------------------------------------------------------

def manifest_data(**changes) -> dict:
    data = {"id": "notify.mm", "kind": "notify", "key": "mm", "name": "M", "version": "1", "api": ">=1.0,<2",
            "entry": "m:build"}
    data.update(changes)
    return data


def test_the_manifest_says_where_a_block_may_run():
    assert plugins.Manifest.from_dict(manifest_data()).runtime == ("inprocess",)
    both = plugins.Manifest.from_dict(manifest_data(runtime=["process", "inprocess"]))
    assert both.runtime == ("process", "inprocess") and both.to_dict()["runtime"] == ["process", "inprocess"]
    for bad in ([], ["sandbox"], ["process", "process"], "process", [1]):
        with pytest.raises(plugins.PluginError, match="runtime"):
            plugins.Manifest.from_dict(manifest_data(runtime=bad))


def test_where_a_block_runs(registry, tmp_path, monkeypatch):
    monkeypatch.setattr(kinds, "SUPPORTED", ("notify",))           # printers cannot run in a process here
    folder = tmp_path / "plugins"
    body = "def build(hook, record, state=None):\n    return b'', {}\n"
    write_block(folder, "beide", body, runtime=["inprocess", "process"])
    write_block(folder, "innen", body, runtime=["inprocess"])
    write_block(folder, "aussen", body)
    write_block(folder, "drucker", body, kind="printer", id="printer.drucker", runtime=["process"])
    write_block(folder, "drucker2", body, kind="printer", id="printer.drucker2", runtime=["process", "inprocess"])
    use(folder, "notify.beide", "notify.innen", "notify.aussen", "printer.drucker", "printer.drucker2")
    mode = {entry["id"]: entry["mode"] for entry in registry.describe()}
    assert mode["notify.json"] == "inprocess"                       # built-ins always run in AMPI
    assert mode["notify.beide"] == "process"                        # from outside: its own process by default
    assert mode["notify.innen"] == "inprocess" and mode["notify.aussen"] == "process"
    assert mode["printer.drucker2"] == "inprocess"
    assert registry.get("printer.drucker").problem == \
        "Der Baustein „Prozess drucker“ kann noch nicht in einem eigenen Prozess laufen."
    registry.configure({"notify.beide": {"enabled": True, "runtime": "inprocess"},
                        "notify.innen": {"enabled": True, "runtime": "process"}})
    assert registry.get("notify.beide").runtime == "inprocess"      # the user's choice, as the manifest allows
    assert registry.get("notify.innen").runtime == "inprocess"      # not allowed by its manifest: ignored


def test_a_block_in_its_own_process_is_never_imported_into_ampi(registry, tmp_path):
    write_block(tmp_path / "plugins", "fremd", "raise SystemExit('darf in AMPI nie laufen')\n")
    use(tmp_path / "plugins", "notify.fremd")
    proxy = registry.get("notify.fremd").load()
    assert callable(proxy) and "proc_fremd" not in sys.modules
    assert registry.get("notify.fremd").load() is proxy


# --- The host --------------------------------------------------------------------------------------------------------

BUILD_REPORT = (
    "import json, logging, os, sys\n"
    "print('print geht nach stderr')\n"
    "os.write(1, b'auch fd 1 bricht keine Nachricht\\n')\n"
    "logging.getLogger('beispiel').info('Baustein geladen')\n"
    "async def build(hook, record, state=None):\n"
    "    report = {'pid': os.getpid(), 'cwd': os.getcwd(), 'hook': sorted(hook), 'kanal': hook.get('kanal'),\n"
    "              'ampi_env': sorted(k for k in os.environ if k.startswith('AMPI')), 'home': 'HOME' in os.environ,\n"
    "              'text': record['text'], 'state': state}\n"
    "    return json.dumps(report).encode('utf-8') + b'\\x00\\xff', {'Content-Type': 'application/json'}\n")


def test_a_block_builds_in_its_own_process(registry, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("AMPI_DATA", str(tmp_path / "geheim"))
    caplog.set_level("INFO")
    folder = write_block(tmp_path / "plugins", "bericht", BUILD_REPORT)
    use(tmp_path / "plugins", "notify.bericht")

    async def scenario():
        body, headers = await webhooks.build(hook("bericht", kanal="werkstatt"), RECORD, {"status": "complete"})
        status = plugin_process.HOSTS.status("notify.bericht")
        await plugin_process.HOSTS.stop_all()
        return body, headers, status

    body, headers, status = asyncio.run(scenario())
    assert body.endswith(b"\x00\xff") and headers == {"Content-Type": "application/json"}
    report = json.loads(body[:-2])
    assert report["pid"] != os.getpid() and report["pid"] == status["containment"]["pid"]
    assert Path(report["cwd"]).resolve() == folder.resolve()
    assert report["hook"] == ["enabled", "events", "format", "id", "kanal", "name", "secret"]   # never the url
    assert report["kanal"] == "werkstatt" and report["text"] == RECORD["text"]
    assert report["state"] == {"status": "complete"}
    assert report["ampi_env"] == [] and report["home"] is False
    assert status["state"] == "running" and status["crashes"] == 0
    assert any(r.name == "ampi.plugin.notify.bericht" and "Baustein geladen" in r.getMessage() for r in caplog.records)
    assert any("print geht nach stderr" in r.getMessage() for r in caplog.records)


def test_a_block_that_cannot_load_says_why_and_is_not_started_again(registry, tmp_path, monkeypatch):
    starts = []
    original = process_module.host_command
    monkeypatch.setattr(process_module, "host_command", lambda plugin_id: starts.append(plugin_id) or original(plugin_id))
    write_block(tmp_path / "plugins", "kaputt", "raise ImportError('fehlt: beispiel_lib')\n")
    use(tmp_path / "plugins", "notify.kaputt")

    async def scenario():
        errors = []
        for _ in range(2):
            with pytest.raises(plugins.PluginError) as caught:
                await webhooks.build(hook("kaputt"), RECORD)
            errors.append(str(caught.value))
        return errors, plugin_process.HOSTS.status("notify.kaputt")

    errors, status = asyncio.run(scenario())
    assert errors[0] == errors[1] == \
        "Der Baustein „Prozess kaputt“ konnte nicht geladen werden: fehlt: beispiel_lib"
    assert len(starts) == 1 and status["state"] == "stopped" and status["crashes"] == 0
    assert status["error"] == errors[0]


def test_an_entry_that_is_no_format_is_reported_as_in_process(registry, tmp_path):
    write_block(tmp_path / "plugins", "falsch", "build = 42\n")
    use(tmp_path / "plugins", "notify.falsch")
    service = webhooks.Webhooks(None)
    assert asyncio.run(service.send(hook("falsch"), RECORD)) is False
    assert service.status["falsch"]["error"] == \
        "Der Baustein „Prozess falsch“ stellt kein Benachrichtigungsformat bereit."


CRASHY = ("import os\n"
          "def build(hook, record, state=None):\n"
          "    if record.get('text') == 'crash':\n"
          "        os._exit(3)\n"
          "    return str(os.getpid()).encode(), {}\n")


def test_a_crash_fails_the_call_and_the_block_starts_again_after_a_growing_delay(registry, tmp_path, monkeypatch):
    monkeypatch.setattr(process_module, "FIRST_DELAY_S", 0.3)
    write_block(tmp_path / "plugins", "wackel", CRASHY)
    use(tmp_path / "plugins", "notify.wackel")

    async def scenario():
        first = (await webhooks.build(hook("wackel"), RECORD))[0]
        with pytest.raises(plugins.PluginError) as crash:
            await webhooks.build(hook("wackel"), {**RECORD, "text": "crash"})
        with pytest.raises(plugins.PluginError) as waiting:
            await webhooks.build(hook("wackel"), RECORD)
        await asyncio.sleep(0.4)
        second = (await webhooks.build(hook("wackel"), RECORD))[0]
        with pytest.raises(plugins.PluginError):
            await webhooks.build(hook("wackel"), {**RECORD, "text": "crash"})
        status = plugin_process.HOSTS.status("notify.wackel")
        await plugin_process.HOSTS.stop_all()
        return first, second, str(crash.value), str(waiting.value), status

    first, second, crash, waiting, status = asyncio.run(scenario())
    assert crash.startswith("Der Baustein „Prozess wackel“ wurde beendet: Exit-Code 3")
    assert waiting.startswith("Der Baustein „Prozess wackel“ wurde beendet: Exit-Code 3")
    assert waiting.endswith("AMPI startet ihn in 1 s neu.")
    assert first != second                                          # a new process after the delay
    assert status["crashes"] == 2 and status["state"] == "waiting"
    assert 0.3 < status["retry_in_s"] <= 0.6                         # the second crash doubles the delay


def test_a_block_that_does_not_answer_is_stopped(registry, tmp_path, monkeypatch):
    monkeypatch.setattr(notify_kind, "TIMEOUT_S", 1.0)
    write_block(tmp_path / "plugins", "haengt", (
        "import os, time\n"
        "def build(hook, record, state=None):\n"
        "    if record.get('text') == 'pid':\n"
        "        return str(os.getpid()).encode(), {}\n"
        "    time.sleep(60)\n"))
    use(tmp_path / "plugins", "notify.haengt")

    async def scenario():
        pid = int((await webhooks.build(hook("haengt"), {**RECORD, "text": "pid"}))[0])
        started = time.monotonic()
        with pytest.raises(plugins.PluginError) as caught:
            await webhooks.build(hook("haengt"), RECORD)
        took = time.monotonic() - started
        return pid, str(caught.value), took, await gone(pid), plugin_process.HOSTS.status("notify.haengt")

    pid, error, took, was_stopped, status = asyncio.run(scenario())
    assert error == "Der Baustein „Prozess haengt“ hat nicht innerhalb von 1 s geantwortet."
    assert took < 8 and was_stopped and status["state"] == "waiting"


def test_messages_larger_than_8_mib_are_refused_both_ways(registry, tmp_path):
    write_block(tmp_path / "plugins", "gross", (
        "def build(hook, record, state=None):\n"
        "    size = 9 * 1024 * 1024 if record.get('text') == 'gross' else 3\n"
        "    return b'x' * size, {}\n"))
    use(tmp_path / "plugins", "notify.gross")

    async def scenario():
        with pytest.raises(plugins.PluginError) as answer:
            await webhooks.build(hook("gross"), {**RECORD, "text": "gross"})
        with pytest.raises(plugins.PluginError) as question:
            await webhooks.build(hook("gross"), {**RECORD, "text": "y" * (9 * 1024 * 1024)})
        small = await webhooks.build(hook("gross"), RECORD)
        status = plugin_process.HOSTS.status("notify.gross")
        await plugin_process.HOSTS.stop_all()
        return str(answer.value), str(question.value), small, status

    answer, question, small, status = asyncio.run(scenario())
    assert "the answer cannot be sent" in answer
    assert question.startswith("Der Baustein „Prozess gross“ kann das nicht annehmen:")
    assert small == (b"xxx", {}) and status["state"] == "running" and status["crashes"] == 0


def test_stopping_ends_the_host_and_what_it_started(registry, tmp_path):
    write_block(tmp_path / "plugins", "kinder", (
        "import json, os, subprocess, sys\n"
        "def build(hook, record, state=None):\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "    return json.dumps([os.getpid(), child.pid]).encode(), {}\n"))
    use(tmp_path / "plugins", "notify.kinder")

    async def scenario():
        host, child = json.loads((await webhooks.build(hook("kinder"), RECORD))[0])
        assert alive(host) and alive(child)
        await plugin_process.HOSTS.stop_all()
        return await gone(host), await gone(child)

    assert asyncio.run(scenario()) == (True, True)


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS does not enforce an address space limit")
def test_the_memory_cap_holds(registry, tmp_path, monkeypatch):
    monkeypatch.setattr(containment, "MEMORY_LIMIT_MB", 256)          # Windows: Job Object
    monkeypatch.setattr(containment, "ADDRESS_SPACE_LIMIT_MB", 1024)  # POSIX: address space
    write_block(tmp_path / "plugins", "gierig", (
        "def build(hook, record, state=None):\n"
        "    block = bytearray(1536 * 1024 * 1024)\n"
        "    return bytes(len(block) // 1024), {}\n"))
    use(tmp_path / "plugins", "notify.gierig")

    async def scenario():
        with pytest.raises(plugins.PluginError) as caught:
            await webhooks.build(hook("gierig"), RECORD)
        status = plugin_process.HOSTS.status("notify.gierig")
        await plugin_process.HOSTS.stop_all()
        return str(caught.value), status

    error, status = asyncio.run(scenario())
    assert "MemoryError" in error
    assert status["containment"]["memory_mb"] == (256 if os.name == "nt" else 1024)


@pytest.mark.skipif(os.name != "nt", reason="Job Objects exist on Windows only")
def test_a_host_started_suspended_is_in_its_job_before_it_runs():
    # A venv's python.exe is a launcher that starts the real interpreter at once. Put into the job only afterwards,
    # that interpreter stays outside, and when AMPI runs in a job itself (a terminal, a scheduler) it can join no
    # other later: the block ran without its memory cap. Started suspended, nothing runs before the assignment.
    import subprocess

    job = containment.WindowsJob(256)
    probe = ("import ctypes, sys\n"
             "from ctypes import wintypes\n"
             "k32 = ctypes.WinDLL('kernel32', use_last_error=True)\n"
             "k32.OpenJobObjectW.restype = wintypes.HANDLE\n"
             "k32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]\n"
             "k32.GetCurrentProcess.restype = wintypes.HANDLE\n"
             "k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]\n"
             "job = k32.OpenJobObjectW(0x0004, False, sys.argv[1])\n"
             "inside = wintypes.BOOL(False)\n"
             "k32.IsProcessInJob(k32.GetCurrentProcess(), job, ctypes.byref(inside))\n"
             "print('inside' if inside.value else 'outside')\n")
    try:
        proc = subprocess.Popen([sys.executable, "-c", probe, job.name], stdout=subprocess.PIPE, text=True,
                                **process_module._spawn_options(suspended=True))
        time.sleep(0.5)                                   # a launcher would have started the interpreter by now
        job.assign(proc.pid, resume=True)
        out, _ = proc.communicate(timeout=30)
    finally:
        job.close()
    assert out.strip() == "inside"


# --- AMPI's side: hub, settings, web API ----------------------------------------------------------------------------

def test_switching_off_and_searching_again_stop_the_process(registry, tmp_path):
    write_block(tmp_path / "plugins", "schalter", CRASHY)

    async def scenario():
        hub = Hub(tmp_path)
        await hub.start()
        entry = await hub.set_plugin("notify.schalter", enabled=True)
        assert entry["mode"] == "process" and entry["process"] is None          # nothing started yet
        first = int((await webhooks.build(hook("schalter"), RECORD))[0])
        assert plugins.REGISTRY.describe()[-1]["process"]["state"] == "running"
        entry = await hub.set_plugin("notify.schalter", enabled=False)
        assert entry["process"] is None and await gone(first)
        await hub.set_plugin("notify.schalter", enabled=True)
        second = int((await webhooks.build(hook("schalter"), RECORD))[0])
        await hub.rescan_plugins()                                               # new code may be there: restart
        assert await gone(second)
        third = int((await webhooks.build(hook("schalter"), RECORD))[0])
        await hub.stop()
        return first, second, third, await gone(third)

    first, second, third, stopped = asyncio.run(scenario())
    assert len({first, second, third}) == 3 and stopped


def test_the_web_api_chooses_where_a_block_runs(registry, tmp_path):
    write_block(tmp_path / "plugins", "wahl", CRASHY, runtime=["process", "inprocess"])

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            overview = await (await client.get("/api/plugins")).json()
            answers = []
            for body in ({"enabled": True}, {"runtime": "inprocess"}, {"runtime": "sandbox"}, {"enabled": "ja"},
                         {}, {"enabled": True, "runtime": "process"}):
                resp = await client.put("/api/plugins/notify.wahl", json=body)
                answers.append((resp.status, (await resp.json()).get("mode")))
            builtin = await client.put("/api/plugins/notify.json", json={"runtime": "process"})
            return overview, answers, builtin.status, hub.config.get("plugins")

    overview, answers, builtin, saved = asyncio.run(scenario())
    assert overview["api"] == "1.1" and overview["isolation"]["level"] in ("A", "B")
    assert overview["isolation"]["level"] == ("B" if LINUX_LANDLOCK else "A")
    assert answers[0] == (200, "process") and answers[1] == (200, "inprocess")
    assert [status for status, _mode in answers[2:5]] == [400, 400, 400]
    assert answers[5] == (200, "process") and builtin == 400
    assert saved["notify.wahl"] == {"enabled": True, "runtime": "process"}


# --- Protocol and containment, without a process --------------------------------------------------------------------

def test_the_wire_format():
    value = {"a": b"\x00\xff", "b": [b"", (1, "x")], "c": None}
    encoded = protocol.encode(value)
    assert encoded == {"a": {"$b64": "AP8="}, "b": [{"$b64": ""}, [1, "x"]], "c": None}
    assert protocol.decode(json.loads(json.dumps(encoded))) == {"a": b"\x00\xff", "b": [b"", [1, "x"]], "c": None}
    for bad in (object(), {1: "x"}, {"a": {1, 2}}):
        with pytest.raises(TypeError):
            protocol.encode(bad)
    with pytest.raises(protocol.ProtocolError):
        protocol.dumps(protocol.request(1, "call", {"x": "y" * protocol.MAX_MESSAGE}))
    for line in (b"kein json", b"[1, 2]", b'{"id": 1}'):
        with pytest.raises(protocol.ProtocolError):
            protocol.loads(line)
    assert protocol.loads(protocol.dumps(protocol.result(3, {"ok": True}))) == \
        {"jsonrpc": "2.0", "id": 3, "result": {"ok": True}}


def test_the_host_command():
    command = process_module.host_command("notify.x")
    assert command == [sys.executable, "-P", "-m", "ampi", "plugin-host", "--id", "notify.x"]


@pytest.mark.skipif(os.name != "nt", reason="ampiw.exe exists only on Windows")
def test_a_frozen_windows_build_starts_the_console_variant(tmp_path, monkeypatch):
    for name in ("ampi.exe", "ampiw.exe"):
        (tmp_path / name).write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "ampiw.exe"))
    assert process_module.host_command("notify.x") == [str(tmp_path / "ampi.exe"), "plugin-host", "--id", "notify.x"]


def test_the_host_gets_a_minimal_environment(monkeypatch):
    monkeypatch.setenv("AMPI_DATA", "/srv/geheim")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-geheim")
    env = containment.minimal_env()
    assert not any(name.startswith("AMPI") for name in env) and "OPENAI_API_KEY" not in env
    assert "HOME" not in env and "USERPROFILE" not in env and env["PYTHONUTF8"] == "1"


def test_landlock_rules_keep_the_data_folder_out(tmp_path, monkeypatch):
    repo = tmp_path / "repo"                       # an editable install: the data folder inside the repository
    data = repo / "data"
    block = data / "plugins" / "meins"
    other = data / "plugins" / "fremd"
    for folder in (block, other):
        folder.mkdir(parents=True)
    monkeypatch.setattr(sys, "path", [str(repo), str(other), *sys.path])
    rules = containment.landlock_rules(str(block), data, network=False)
    readable = {Path(path) for path in rules["read_dirs"]}
    assert block.resolve() in readable
    assert not readable & {repo.resolve(), data.resolve(), other.resolve(), (data / "plugins").resolve()}
    assert Path(containment.__file__).resolve().parents[1] in readable          # AMPI's own package
    assert rules["network"] is False


# --- Speech output and recognition (kinds tts and stt) --------------------------------------------------------------

SPEECH = (
    "import os\n"
    "from ampi.voice import VoiceError\n"
    "class Stimme:\n"
    "    async def synthesize(self, cfg, text):\n"
    "        if text == 'still':\n"
    "            return None\n"
    "        if text == 'kaputt':\n"
    "            raise VoiceError('Die Stimme ist heiser.')\n"
    "        return (b'RIFF' + bytes([0, 255]) + text.encode() + repr(sorted(cfg.items())).encode(), 'audio/wav')\n"
    "class Ohr:\n"
    "    def hear(self, cfg, wav, language):\n"
    "        return f'{language}|{len(wav)}|{wav[-2:].hex()}|{cfg.get(\"modell\")}|{os.getpid()}'\n")
WAV = b"RIFF" + bytes(4) + b"WAVE" + bytes(range(256)) * 400 + b"\x00\xff"


def test_speech_output_and_recognition_run_in_their_own_process(registry, tmp_path):
    folder = tmp_path / "plugins"
    write_block(folder, "stimme", SPEECH, kind="tts", key="eigen", entry="proc_stimme:Stimme")
    write_block(folder, "ohr", SPEECH, kind="stt", key="eigen", entry="proc_ohr:Ohr")
    use(folder, "notify.stimme", "notify.ohr")
    tts = {"provider": "eigen", "eigen": {"stimme": "klar"}, "spell_numbers": False}
    stt = {"provider": "eigen", "eigen": {"modell": "gross"}, "language": "de"}

    async def scenario():
        audio = await voice.synthesize(tts, "Hallo")
        silent = await voice.synthesize(tts, "still")
        with pytest.raises(voice.VoiceError, match="Die Stimme ist heiser."):
            await voice.synthesize(tts, "kaputt")
        heard = await voice.transcribe(stt, WAV)
        states = {name: plugin_process.HOSTS.status(f"notify.{name}") for name in ("stimme", "ohr")}
        await plugin_process.HOSTS.stop_all()
        return audio, silent, heard, states

    audio, silent, heard, states = asyncio.run(scenario())
    assert audio == (b"RIFF\x00\xffHallo" + repr([("stimme", "klar")]).encode(), "audio/wav")
    assert silent is None
    language, size, tail, model, pid = heard.split("|")
    assert (language, int(size), tail, model) == ("de", len(WAV), "00ff", "gross")
    assert int(pid) != os.getpid() and int(pid) == states["ohr"]["pid"]
    assert states["stimme"]["state"] == "running" and states["stimme"]["crashes"] == 0
    assert "proc_stimme" not in sys.modules and "proc_ohr" not in sys.modules


def test_a_speech_block_without_the_method_says_so(registry, tmp_path):
    folder = tmp_path / "plugins"
    write_block(folder, "stumm", "def Stimme():\n    return None\n", kind="tts", key="stumm", entry="proc_stumm:Stimme")
    use(folder, "notify.stumm")

    async def scenario():
        for _ in range(2):
            with pytest.raises(voice.VoiceError) as caught:
                await voice.synthesize({"provider": "stumm"}, "Hallo")
            assert str(caught.value) == "Der Baustein „Prozess stumm“ stellt keine Sprachausgabe bereit."
        status = plugin_process.HOSTS.status("notify.stumm")
        await plugin_process.HOSTS.stop_all()
        return status

    status = asyncio.run(scenario())
    assert status["state"] == "stopped" and status["crashes"] == 0       # a lasting load error, not a crash loop


# --- Image checks (kind vision): the narrow context -----------------------------------------------------------------

CHECK = (
    "import os\n"
    "class Pruefung:\n"
    "    def __init__(self, ctx):\n"
    "        self.ctx = ctx\n"
    "    def ready(self):\n"
    "        return self.ctx.cfg['eigen'].get('bereit', True)\n"
    "    async def check(self, data, mime):\n"
    "        answer = await self.ctx.ask_image('Siehst du Spaghetti?', data, mime)\n"
    "        return {'visible': True, 'failure': False, 'confidence': 0.9, 'reason': answer, 'cfg': self.ctx.cfg,\n"
    "                'language': self.ctx.language, 'pid': os.getpid(), 'hub': hasattr(self.ctx, 'hub')}\n")
VISION_CFG = {"enabled": True, "backend": "eigen", "interval_s": 120, "sensitivity": 1.0, "obico_token": "geheim",
              "obico_url": "http://localhost:3333", "eigen": {"bereit": True}, "fremd": {"api_key": "fremd-geheim"}}


class FakeAssistant:
    def __init__(self, ready: bool = True):
        self.ready = ready
        self.asked: list = []

    async def ask_image(self, prompt, question, image, parse, max_tokens=400):
        self.asked.append((prompt, question, image))
        return parse(f"Antwort auf {prompt} ({len(image[0])} Bytes, {image[1]})"), "Attrappe"


def vision_for(assistant: FakeAssistant, **changes) -> Vision:
    return Vision(SimpleNamespace(config={"vision": {**VISION_CFG, **changes}}, assistant=assistant))


def test_an_image_check_in_its_own_process_asks_the_ai_through_ampi(registry, tmp_path):
    folder = tmp_path / "plugins"
    write_block(folder, "pruef", CHECK, kind="vision", key="eigen", entry="proc_pruef:Pruefung", permissions=["ai"])
    use(folder, "notify.pruef")
    assistant = FakeAssistant()
    vision = vision_for(assistant)

    async def scenario():
        engine = vision._engine("eigen")
        check = engine(vision)
        ready = check.ready()
        result = await check.check(b"\xff\xd8bild", "image/jpeg")
        process = plugin_process.HOSTS.process(plugins.REGISTRY.get("notify.pruef"))
        offered = dict(process.handlers)
        await plugin_process.HOSTS.stop_all()
        return engine, ready, result, offered

    engine, ready, result, offered = asyncio.run(scenario())
    assert engine.__name__ == "VisionCheckProxy" and ready is True
    assert result["reason"] == "Antwort auf Siehst du Spaghetti? (6 Bytes, image/jpeg)"
    assert assistant.asked == [("Siehst du Spaghetti?", "Answer for this image.", (b"\xff\xd8bild", "image/jpeg"))]
    assert result["cfg"] == {"enabled": True, "backend": "eigen", "interval_s": 120, "sensitivity": 1.0,
                             "eigen": {"bereit": True}}            # no Obico token, no other block's fields
    assert result["language"] == "de" and result["hub"] is False and result["pid"] != os.getpid()
    assert offered == {}                                           # ask_image is offered during a check only
    waiting = vision_for(FakeAssistant(ready=False))
    assert waiting._engine("eigen")(waiting).ready() is False


def test_an_image_check_without_the_permission_ai_cannot_ask_it(registry, tmp_path):
    folder = tmp_path / "plugins"
    write_block(folder, "neugier", CHECK, kind="vision", key="eigen", entry="proc_neugier:Pruefung")
    use(folder, "notify.neugier")
    assistant = FakeAssistant(ready=False)
    vision = vision_for(assistant)

    async def scenario():
        check = vision._engine("eigen")(vision)
        assert check.ready() is True                   # without "ai" it does not wait for the assistant
        try:
            with pytest.raises(plugins.PluginError, match="darf die KI nicht fragen: Ihm fehlt die Berechtigung"):
                await check.check(b"bild", "image/png")
        finally:
            await plugin_process.HOSTS.stop_all()

    asyncio.run(scenario())
    assert assistant.asked == []


def test_an_image_check_that_allows_its_own_process_gets_the_narrow_context_inside_ampi(registry, tmp_path,
                                                                                         monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    folder = tmp_path / "plugins"
    write_block(folder, "lokal", CHECK, kind="vision", key="eigen", entry="proc_lokal:Pruefung", permissions=["ai"],
                runtime=["process", "inprocess"])
    use(folder, **{"notify.lokal": {"enabled": True, "runtime": "inprocess"}})
    assistant = FakeAssistant()

    async def scenario():
        vision = vision_for(assistant)
        check = vision._engine("eigen")(vision)
        result = await check.check(b"bild", "image/png")
        other = vision_for(assistant, eigen={"bereit": False})
        not_ready = other._engine("eigen")(other).ready()
        return check, result, not_ready

    try:
        check, result, not_ready = asyncio.run(scenario())
    finally:
        sys.modules.pop("proc_lokal", None)
    assert type(check).__name__ == "NarrowCheck" and plugin_process.HOSTS.status("notify.lokal") is None
    assert result["pid"] == os.getpid() and result["hub"] is False
    assert result["cfg"] == {"enabled": True, "backend": "eigen", "interval_s": 120, "sensitivity": 1.0,
                             "eigen": {"bereit": True}}
    assert result["reason"] == "Antwort auf Siehst du Spaghetti? (4 Bytes, image/png)"
    assert not_ready is False                                      # inside AMPI the block's own ready() counts


# --- AI providers (kind ai): run_tool back into AMPI ----------------------------------------------------------------

AI_BLOCK = (
    "import os\n"
    "from ampi.llm import ProviderError\n"
    "class Anbieter:\n"
    "    def __init__(self, cfg, settings):\n"
    "        if cfg.get('modell') == 'kaputt':\n"
    "            raise ValueError('Modell fehlt')\n"
    "        self.cfg, self.settings = cfg, settings\n"
    "    async def chat(self, system, history, user_text, tools, run_tool, images=None):\n"
    "        if user_text == 'überlastet':\n"
    "            raise ProviderError('zu viele Anfragen', 429)\n"
    "        if user_text == 'absturz':\n"
    "            raise RuntimeError('Hoppla')\n"
    "        result = await run_tool('get_printer_status', {'printer': 'u1'})\n"
    "        return repr({'system': system, 'history': history, 'tools': tools, 'result': result, 'images': images,\n"
    "                     'settings': sorted(self.settings), 'cfg': self.cfg, 'pid': os.getpid()})\n"
    "    async def list_models(self):\n"
    "        return [{'id': 'm1', 'name': 'Modell 1'}]\n"
    "    async def resolve_model(self):\n"
    "        return self.cfg.get('modell') or 'm1'\n")
AI_SETTINGS = {"timeout_s": 30, "max_tokens": 500,
               "providers": [{"id": "a", "kind": "openai", "api_key": "fremd-geheim"}]}
AI_CFG = {"id": "k1", "name": "Kopf", "kind": "eigen-ki", "enabled": True, "modell": "m2"}
TOOLS = [{"name": "get_printer_status", "description": "Status", "parameters": {}}]


def test_an_ai_provider_in_its_own_process_chats_and_uses_tools_through_ampi(registry, tmp_path):
    folder = tmp_path / "plugins"
    write_block(folder, "kopf", AI_BLOCK, kind="ai", key="eigen-ki", entry="proc_kopf:Anbieter", permissions=["tools"])
    use(folder, "notify.kopf")
    calls = []

    async def run_tool(name, args):
        calls.append((name, args))
        return {"status": "druckt"}

    async def scenario():
        provider = llm.create_provider(AI_CFG, AI_SETTINGS)
        reply = await provider.chat("Du bist AMPI.", [{"role": "user", "content": "Hallo"}], "Wie geht es?", TOOLS,
                                    run_tool, images=[(b"\xff\xd8", "image/jpeg")])
        models, model = await provider.list_models(), await provider.resolve_model()
        with pytest.raises(llm.ProviderError) as busy:
            await provider.chat("s", [], "überlastet", None, run_tool)
        with pytest.raises(plugins.PluginError) as crash:
            await provider.chat("s", [], "absturz", None, run_tool)
        with pytest.raises(llm.ProviderError, match="Modell fehlt"):
            await llm.create_provider({**AI_CFG, "modell": "kaputt"}, AI_SETTINGS).resolve_model()
        offered = dict(plugin_process.HOSTS.process(plugins.REGISTRY.get("notify.kopf")).handlers)
        await plugin_process.HOSTS.stop_all()
        return type(provider).__name__, ast.literal_eval(reply), models, model, busy.value, crash.value, offered

    name, reply, models, model, busy, crash, offered = asyncio.run(scenario())
    assert name == "AiProviderProxy"
    assert reply["result"] == {"status": "druckt"} and calls == [("get_printer_status", {"printer": "u1"})]
    assert reply["tools"] == TOOLS and reply["images"] == [(b"\xff\xd8", "image/jpeg")]
    assert reply["system"] == "Du bist AMPI." and reply["history"] == [{"role": "user", "content": "Hallo"}]
    assert reply["settings"] == ["max_tokens", "timeout_s"]            # never the other providers and their keys
    assert reply["cfg"] == AI_CFG and reply["pid"] != os.getpid()
    assert models == [{"id": "m1", "name": "Modell 1"}] and model == "m2"
    assert str(busy) == "zu viele Anfragen" and busy.status == 429
    assert str(crash) == "Hoppla" and not isinstance(crash, llm.ProviderError)
    assert offered == {}                                              # run_tool is offered during a chat only


def test_an_ai_provider_without_the_permission_tools_chats_without_them(registry, tmp_path):
    folder = tmp_path / "plugins"
    write_block(folder, "kopflos", AI_BLOCK, kind="ai", key="eigen-ki", entry="proc_kopflos:Anbieter")
    use(folder, "notify.kopflos")
    calls = []

    async def run_tool(name, args):
        calls.append(name)
        return {}

    async def scenario():
        try:
            return ast.literal_eval(await llm.create_provider(AI_CFG, AI_SETTINGS).chat("s", [], "Hallo", TOOLS,
                                                                                         run_tool))
        finally:
            await plugin_process.HOSTS.stop_all()

    reply = asyncio.run(scenario())
    assert reply["tools"] is None and calls == []
    assert reply["result"] == {"error": "Der Baustein „Prozess kopflos“ darf AMPIs Werkzeuge nicht verwenden: Ihm "
                                        "fehlt die Berechtigung „tools“."}


# --- Level B: Landlock (Linux) --------------------------------------------------------------------------------------

LANDLOCK_PROBE = (
    "import json, os, socket\n"
    "def build(hook, record, state=None):\n"
    "    result = {}\n"
    "    target = json.loads(record['text'])\n"
    "    for name, path in (('own', target['own']), ('config', target['config'])):\n"
    "        try:\n"
    "            open(path, encoding='utf-8').read()\n"
    "            result[name] = 'read'\n"
    "        except OSError as exc:\n"
    "            result[name] = type(exc).__name__\n"
    "    try:\n"
    "        open(os.path.join(os.path.dirname(__file__), 'neu.txt'), 'w').write('x')\n"
    "        result['write'] = 'written'\n"
    "    except OSError as exc:\n"
    "        result['write'] = type(exc).__name__\n"
    "    try:\n"
    "        socket.create_connection(('127.0.0.1', target['port']), timeout=3).close()\n"
    "        result['tcp'] = 'connected'\n"
    "    except OSError as exc:\n"
    "        result['tcp'] = type(exc).__name__\n"
    "    return json.dumps(result).encode(), {}\n")


@pytest.mark.skipif(not LINUX_LANDLOCK, reason="needs Linux with Landlock")
def test_landlock_keeps_a_block_away_from_the_data_folder(registry, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text('{"server": {"access_token": "geheim"}}', encoding="utf-8")
    folder = data / "plugins"
    for name, permissions in (("zu", []), ("netz", ["network"])):
        target = write_block(folder, name, LANDLOCK_PROBE, permissions=permissions)
        (target / "eigen.txt").write_text("meins", encoding="utf-8")
    use(folder, "notify.zu", "notify.netz")
    plugin_process.HOSTS.configure(data_dir=data)
    server = socket.create_server(("127.0.0.1", 0))

    async def scenario():
        results = {}
        for name in ("zu", "netz"):
            text = json.dumps({"own": str(folder / name / "eigen.txt"), "config": str(data / "config.json"),
                               "port": server.getsockname()[1]})
            results[name] = json.loads((await webhooks.build(hook(name), {**RECORD, "text": text}))[0])
            results[name]["containment"] = plugin_process.HOSTS.status(f"notify.{name}")["containment"]
        await plugin_process.HOSTS.stop_all()
        return results

    try:
        results = asyncio.run(scenario())
    finally:
        server.close()
    closed, open_net = results["zu"], results["netz"]
    assert closed["own"] == "read" and closed["config"] == "PermissionError"
    assert closed["write"] == "PermissionError" and closed["containment"]["landlock"] >= 1
    if containment.landlock_abi() >= 4:
        assert closed["tcp"] == "PermissionError" and closed["containment"]["network_limited"] is True
        assert open_net["tcp"] == "connected" and open_net["containment"]["network_limited"] is False
    assert open_net["config"] == "PermissionError"                  # the network permission opens no files
