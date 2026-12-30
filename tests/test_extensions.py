"""Extensions (ADR 0011): a test extension in a tmp plugin folder, switched on and off at run time.

Covers the host transaction (routes appear and answer 404 after switch-off, files, tasks cancelled,
driver hooks in order, every stop step after an error, a start error as the block's problem), the
dispatcher answers (403/404/405/204, path traversal), ensure_schema refusals, the extension list
message and the monitoring exclusion, assistant tools and cards, backups with and without secrets,
and that nothing imports the terminal while it is switched off.
"""

import asyncio
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import backup, plugins
from ampi.extensions.host import ExtensionContext, compile_route_path
from ampi.hub import Hub
from ampi.web import create_app

FULL = {"Authorization": "Bearer full-token"}
READ = {"Authorization": "Bearer read-token"}
API = ">=1.0,<2"

MODULE = '''
import asyncio
from ampi.extensions.host import AssistantTool, Page, Route

events = []
calls = 0
spawned = []
FAIL_REMOVED = False

async def ping(request):
    return {"pong": True}

async def item(request, name):
    return {"name": name}

async def touch(request, name):
    return {"touched": name}

async def info(args):
    global calls
    calls += 1
    return {"value": 42, "card": {"kind": "info", "text": "hi"}}

class TestExt:
    def __init__(self, ctx):
        self.ctx = ctx
        events.append("init")

    async def _loop(self):
        events.append("task-started")
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            events.append("task-cancelled")
            spawned.append(self.ctx.create_task(self._cleanup()))   # a task born from cancellation cleanup
            raise

    async def _cleanup(self):
        events.append("cleanup-started")
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            events.append("cleanup-cancelled")
            raise

    async def start(self):
        events.append("start")
        self.ctx.data_dir.mkdir(parents=True, exist_ok=True)
        self.ctx.db.ensure_schema("CREATE TABLE IF NOT EXISTS ext_testext_notes (id INTEGER)")
        self.ctx.create_task(self._loop())

    async def stop(self):
        events.append("stop")

    async def driver_added(self, printer_id, driver):
        events.append(f"added:{printer_id}")

    async def driver_removed(self, printer_id, driver):
        events.append(f"removed:{printer_id}")
        if FAIL_REMOVED:
            raise RuntimeError("removed-boom")

    def routes(self):
        return [Route("GET", "/ping", ping), Route("GET", "/items/{name}", item, read_only=True),
                Route("POST", "/items/{name}/touch", touch)]

    def page(self):
        return Page(tab_id="testext", label="TestExt", icon="tool",
                    scripts=("test.js", "linked.js"), styles=("test.css",))

    def assistant_tools(self):
        return [AssistantTool("testext_info", "Test info.", {}, info)]
'''


FAIL_MODULE = '''
events = []

class FailExt:
    def __init__(self, ctx):
        self.ctx = ctx

    async def start(self):
        events.append("start")
        raise RuntimeError("start-boom")
'''

BADTOOL_MODULE = '''
from ampi.extensions.host import AssistantTool

events = []

async def handler(args):
    return {}

class BadExt:
    def __init__(self, ctx):
        self.ctx = ctx

    async def start(self):
        events.append("start")

    def assistant_tools(self):
        return [AssistantTool("wrong_name", "Nope.", {}, handler)]
'''


CLASS_NAMES = {"testext": "TestExt", "failext": "FailExt", "badext": "BadExt"}


def write_plugin(data: Path, key: str, code: str, plugin_id: str = "") -> Path:
    sys.modules.pop(f"{key}_ext", None)      # each scenario imports its own copy of the test module
    folder = data / "plugins" / key
    (folder / "web").mkdir(parents=True, exist_ok=True)
    manifest = {"id": plugin_id or f"ext.{key}", "kind": "extension", "key": key,
                "name": key.title(), "version": "1.0", "api": API,
                "entry": f"{key}_ext:{CLASS_NAMES[key]}",
                "runtime": ["inprocess"]}
    (folder / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / f"{key}_ext.py").write_text(code, encoding="utf-8")
    return folder


def stocked(tmp_path: Path) -> Hub:
    folder = write_plugin(tmp_path, "testext", MODULE)
    (folder / "web" / "test.js").write_text("console.log(1);", encoding="utf-8")
    (folder / "web" / "test.css").write_text("body{}", encoding="utf-8")
    (folder / "web" / "secret.js").write_text("secret", encoding="utf-8")
    try:
        (folder / "web" / "linked.js").symlink_to(folder / "web" / "test.js")
    except OSError:
        pass
    hub = Hub(tmp_path)
    hub.config.data["server"].update(access_token="full-token", read_token="read-token")
    hub.config.data["printers"] = [{"id": "u1", "name": "U1", "type": "demo", "enabled": True}]
    return hub


def module_events(name: str) -> list:
    module = sys.modules.get(name)
    return list(getattr(module, "events", [])) if module is not None else []


def test_extension_switches_on_and_off_at_run_time(tmp_path):
    async def scenario():
        hub = stocked(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.get("/api/ext/testext/ping", headers=FULL)
            assert resp.status == 404 and "error" in await resp.json()      # off: never imported, no route
            resp = await client.get("/api/ext/testext", headers=FULL)
            assert resp.status == 404 and "error" in await resp.json()      # no trailing slash: JSON too
            assert "testext_ext" not in sys.modules
            await hub.set_plugin("ext.testext", enabled=True)
            assert (await client.get("/api/ext/testext/ping", headers=FULL)).status == 200
            assert await (await client.get("/api/ext/testext/ping", headers=FULL)).json() == {"pong": True}
            events = module_events("testext_ext")
            assert events[:2] == ["init", "start"] and "added:u1" in events
            assert events.index("added:u1") > events.index("start")     # driver_added after start()
            assert (tmp_path / "extensions" / "testext").is_dir()
            # dispatcher answers; a monitoring token cannot tell running from stopped or absent --
            # neither by status nor by the error body (round-3 N1)
            resp = await client.get("/api/ext/testext/ping", headers=READ)
            assert resp.status == 404
            read_body_running = await resp.json()
            resp = await client.get("/api/ext/nope/ping", headers=READ)
            assert resp.status == 404 and await resp.json() == read_body_running
            resp = await client.get("/api/ext/testext/nope", headers=READ)
            assert resp.status == 404 and await resp.json() == read_body_running
            assert (await client.get("/ext/testext/anything.js", headers=READ)).status == 403
            resp = await client.get("/api/ext/testext/items/abc", headers=READ)
            assert resp.status == 200 and await resp.json() == {"name": "abc"}
            resp = await client.get("/api/ext/testext/items/a%252Fb", headers=FULL)
            assert resp.status == 200 and await resp.json() == {"name": "a%2Fb"}   # decoded once, not twice
            resp = await client.post("/api/ext/testext/items/abc/touch", headers=FULL)
            assert resp.status == 200 and await resp.json() == {"touched": "abc"}
            assert (await client.post("/api/ext/testext/ping", headers=FULL)).status == 405
            assert (await client.head("/api/ext/testext/ping", headers=FULL)).status == 405
            resp = await client.options("/api/ext/testext/ping", headers=FULL)
            assert resp.status == 204 and "access-control-allow-origin" not in resp.headers
            assert (await client.get("/api/ext/testext/nope", headers=FULL)).status == 404
            assert (await client.get("/api/ext/other/ping", headers=FULL)).status == 404
            # files
            resp = await client.get("/ext/testext/test.js", headers=FULL)
            assert resp.status == 200 and resp.content_type == "text/javascript"
            assert resp.headers.get("Cache-Control") == "no-cache"
            assert (await client.get("/ext/testext/test.js", headers=READ)).status == 403
            assert (await client.get("/ext/testext/secret.js", headers=FULL)).status == 404
            assert (await client.get("/ext/testext/%2e%2e", headers=FULL)).status == 404
            # the extension list and monitoring exclusion
            message = hub.extensions.list_message()
            assert message["type"] == "extensions"
            entry = message["extensions"][0]
            assert entry["key"] == "testext" and entry["tab"] == {"id": "ext-testext", "label": "TestExt",
                                                                    "icon": "tool"}
            assert entry["scripts"] == ["/ext/testext/test.js", "/ext/testext/linked.js"]
            linked = tmp_path / "plugins" / "testext" / "web" / "linked.js"
            resp = await client.get("/ext/testext/linked.js", headers=FULL)
            if linked.is_symlink():
                assert resp.status == 404                    # a symlink is refused
            elif linked.exists():
                assert resp.status == 200                    # no symlink could be made here: a real file
            hello_full = hub.hello("full")
            assert hello_full["extensions"][0]["key"] == "testext"
            assert "extensions" not in hub.hello("read")
            assert not Hub.visible({"type": "extensions"}, "read")
            assert not Hub.visible({"type": "ext", "key": "testext"}, "read")
            # assistant tool snapshot and card; after switch-off the handler is not called
            hub.assistant._ext_tools = hub.extensions.snapshot()
            hub.assistant._cards = []
            result = await hub.assistant.run_tool("testext_info", {})
            assert result == {"value": 42}
            assert hub.assistant._cards == [{"key": "testext", "card": {"kind": "info", "text": "hi"}}]
            module = sys.modules["testext_ext"]
            calls = module.calls
            # switch off: routes, files, tasks and hooks go, in order
            await hub.set_plugin("ext.testext", enabled=False)
            assert (await client.get("/api/ext/testext/ping", headers=FULL)).status == 404
            assert (await client.get("/ext/testext/test.js", headers=FULL)).status == 404
            assert (await client.get("/ext/testext/test.js", headers=READ)).status == 403   # same as when running
            resp = await client.get("/api/ext/testext/ping", headers=READ)
            assert resp.status == 404 and await resp.json() == read_body_running   # stopped reads the same
            events = module_events("testext_ext")
            assert "task-cancelled" in events and "stop" in events
            assert events.index("removed:u1") < events.index("task-cancelled") < events.index("stop")
            assert module.spawned and all(task.done() for task in module.spawned)   # cleanup task ended before stop
            result = await hub.assistant.run_tool("testext_info", {})
            assert "error" in result and module.calls == calls

    asyncio.run(scenario())


def test_stop_steps_all_run_after_a_driver_removed_error(tmp_path):
    async def scenario():
        hub = stocked(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            await hub.set_plugin("ext.testext", enabled=True)
            await asyncio.sleep(0)      # let the extension's task run its first step before stopping it
            await asyncio.sleep(0)
            module = sys.modules["testext_ext"]
            module.FAIL_REMOVED = True
            await hub.set_plugin("ext.testext", enabled=False)
            events = module.events
            assert "removed:u1" in events and "task-cancelled" in events and "stop" in events
            assert events.index("removed:u1") + 1 == events.index("task-cancelled")
            assert (await client.get("/api/ext/testext/ping", headers=FULL)).status == 404

    asyncio.run(scenario())


def test_a_start_error_is_the_blocks_problem_and_is_not_retried(tmp_path):
    async def scenario():
        write_plugin(tmp_path, "failext", FAIL_MODULE)
        hub = Hub(tmp_path)
        hub.config.data["server"].update(access_token="full-token", read_token="read-token")
        async with TestClient(TestServer(create_app(hub))) as client:
            await hub.set_plugin("ext.failext", enabled=True)
            plugin = plugins.REGISTRY.get("ext.failext")
            assert "start-boom" in plugin.problem
            assert (await client.get("/api/ext/failext/ping", headers=FULL)).status == 404
            await hub.set_plugin("ext.failext", enabled=True)       # no retry until switched off and on
            assert module_events("failext_ext") == ["start"]
            assert "start-boom" in plugins.REGISTRY.get("ext.failext").problem   # still visible
            await hub.rescan_plugins()                              # a rescan may retry (ADR 0011)
            assert module_events("failext_ext") == ["start", "start"]
            await hub.set_plugin("ext.failext", enabled=False)
            await hub.set_plugin("ext.failext", enabled=True)
            assert module_events("failext_ext") == ["start", "start", "start"]

    asyncio.run(scenario())


def test_a_tool_with_a_wrong_name_fails_the_start(tmp_path):
    async def scenario():
        write_plugin(tmp_path, "badext", BADTOOL_MODULE)
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))):
            await hub.set_plugin("ext.badext", enabled=True)
            plugin = plugins.REGISTRY.get("ext.badext")
            assert "badext_" in plugin.problem
            assert hub.extensions.get("badext") is None

    asyncio.run(scenario())


def _manifest(**over):
    data = {"id": "ext.demo", "kind": "extension", "key": "demoext", "name": "Demo",
            "version": "1.0", "api": API, "entry": "demo_ext:DemoExt", "runtime": ["inprocess"]}
    data.update(over)
    return data


def test_the_manifest_of_an_extension_is_checked():
    assert plugins.Manifest.from_dict(_manifest()).kind == "extension"
    for over in ({"fields": [{"key": "x", "label": "X"}]}, {"devices": ["moonraker"]},
                 {"runtime": ["process"]}, {"runtime": ["inprocess", "process"]}, {"runtime": []}):
        with pytest.raises(plugins.PluginError):
            plugins.Manifest.from_dict(_manifest(**over))
    assert "extension" in plugins.KINDS


def test_a_built_in_extension_without_a_stored_choice_is_off():
    plugins.REGISTRY.configure({})
    terminal = plugins.REGISTRY.get("extension.terminal")
    assert terminal is not None and terminal.manifest.key == "terminal"
    assert terminal.manifest.entry == "ampi.extensions.terminal:TerminalExtension"
    assert terminal.enabled is False
    plugins.REGISTRY.configure({"extension.terminal": {"enabled": True}})
    assert terminal.enabled is True
    plugins.REGISTRY.configure({})


def test_set_plugin_refuses_a_runtime_choice_for_an_extension(tmp_path):
    async def scenario():
        hub = stocked(tmp_path)
        async with TestClient(TestServer(create_app(hub))):
            with pytest.raises(ValueError):
                await hub.set_plugin("ext.testext", runtime="process")

    asyncio.run(scenario())


def test_ensure_schema_only_takes_own_names(tmp_path):
    hub = Hub(tmp_path)
    ctx = ExtensionContext(hub, "testext", hub.extensions)
    ctx.db.ensure_schema("CREATE TABLE IF NOT EXISTS ext_testext_notes (id INTEGER);")
    ctx.db.ensure_schema("CREATE UNIQUE INDEX IF NOT EXISTS ext_testext_notes_id ON ext_testext_notes (id)")
    ctx.db.ensure_schema("create table if not exists ext_testext_more (id INTEGER)")
    for sql in ("DROP TABLE ext_testext_notes", "CREATE TABLE IF NOT EXISTS other (id INTEGER)",
                "CREATE TABLE IF NOT EXISTS ext_other_notes (id INTEGER)",
                "CREATE TABLE ext_testext_notes (id INTEGER)", "INSERT INTO ext_testext_notes VALUES (1)",
                "CREATE TABLE IF NOT EXISTS ext_testext_notes (id INTEGER); DROP TABLE events", ""):
        with pytest.raises(ValueError):
            ctx.db.ensure_schema(sql)
    assert ctx.data_dir == tmp_path / "extensions" / "testext" and ctx.data_dir.is_dir()
    names = {row[0] for row in hub.db.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "ext_testext_notes" in names


def test_route_patterns_compile_and_match_decoded_names():
    pattern = compile_route_path("/items/{name}/n/{num:[0-9]+}")
    assert pattern.fullmatch("/items/abc/n/12").groupdict() == {"name": "abc", "num": "12"}
    assert pattern.fullmatch("/items/a/b/n/12") is None
    counted = compile_route_path("/x/{n:[0-9]{2}}")
    assert counted.fullmatch("/x/42").groupdict() == {"n": "42"} and counted.fullmatch("/x/4") is None
    with pytest.raises(ValueError):
        compile_route_path("no-slash/{x}")
    with pytest.raises(ValueError):
        compile_route_path("/x/{a}/{a}")
    with pytest.raises(ValueError):
        compile_route_path("/x/{1bad}")          # a name the pattern cannot take must fail the start
    with pytest.raises(ValueError):
        compile_route_path("/x/{unclosed")


def test_backups_with_and_without_secrets():
    import tempfile
    with tempfile.TemporaryDirectory() as raw:
        folder = Path(raw) / "data"
        for relative, text in (("extensions/terminal/notes.txt", "builtin"),
                               ("extensions/testext/notes.txt", "own")):
            path = folder / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        (folder / "config.json").write_text("{}", encoding="utf-8")
        public = Path(raw) / "public.zip"
        backup.create(folder, public, secrets=False)
        with zipfile.ZipFile(public) as zf:
            names = set(zf.namelist())
        assert "data/extensions/terminal/notes.txt" in names
        assert "data/extensions/testext/notes.txt" not in names
        assert "extensions" in backup.FOLDERS
        full = Path(raw) / "full.zip"
        backup.create(folder, full, secrets=True)
        with zipfile.ZipFile(full) as zf:
            assert "data/extensions/testext/notes.txt" in set(zf.namelist())
        # restoring the public backup keeps the non-built-in extension folder on this system
        backup.restore(folder, public)
        assert (folder / "extensions" / "testext" / "notes.txt").read_text(encoding="utf-8") == "own"
        assert (folder / "extensions" / "terminal" / "notes.txt").read_text(encoding="utf-8") == "builtin"


def _database_with_extensions(path: Path, folder_secret: str, builtin_note: str) -> None:
    import sqlite3
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE ext_testext_secret (id INTEGER PRIMARY KEY AUTOINCREMENT, secret TEXT)")
    conn.execute("INSERT INTO ext_testext_secret (secret) VALUES (?)", (folder_secret,))
    conn.execute("CREATE INDEX ext_testext_secret_v ON ext_testext_secret (secret)")
    conn.execute("CREATE TABLE ext_terminal_notes (id INTEGER PRIMARY KEY, note TEXT)")
    conn.execute("INSERT INTO ext_terminal_notes (note) VALUES (?)", (builtin_note,))
    conn.commit()
    conn.close()


def _tables_and_rows(db_path: Path) -> dict:
    import sqlite3
    conn = sqlite3.connect(db_path)
    try:
        out = {}
        for name, in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'ext_%'"):
            out[name] = conn.execute(f"SELECT * FROM \"{name}\"").fetchall()
        return out
    finally:
        conn.close()


def test_a_backup_without_secrets_carries_no_non_builtin_extension_tables(tmp_path):
    source = tmp_path / "source"
    _database_with_extensions(source / "ampi.db", "folder-secret", "builtin-from-source")
    (source / "config.json").write_text("{}", encoding="utf-8")
    public = tmp_path / "public.zip"
    backup.create(source, public, secrets=False)
    with zipfile.ZipFile(public) as zf:
        raw = zf.read("data/ampi.db")
    assert b"folder-secret" not in raw                      # not even in free pages after the scrub
    extracted = tmp_path / "extracted.db"
    extracted.write_bytes(raw)
    tables = _tables_and_rows(extracted)
    assert "ext_testext_secret" not in tables and "ext_terminal_notes" in tables
    # a backup with secrets carries every extension table
    full = tmp_path / "full.zip"
    backup.create(source, full, secrets=True)
    with zipfile.ZipFile(full) as zf:
        assert b"folder-secret" in zf.read("data/ampi.db")
    # restoring the public backup on another system keeps that system's own folder-extension tables
    target = tmp_path / "target"
    _database_with_extensions(target / "ampi.db", "local-secret", "builtin-old")
    (target / "config.json").write_text("{}", encoding="utf-8")
    backup.restore(target, public)
    restored = _tables_and_rows(target / "ampi.db")
    assert restored["ext_testext_secret"] == [(1, "local-secret")]      # the system's own table survives
    assert restored["ext_terminal_notes"] == [(1, "builtin-from-source")]   # built-in comes from the backup


def test_importing_ampi_and_the_hub_imports_no_terminal():
    code = ("import sys; import ampi; from ampi.hub import Hub; "
            "assert 'ampi.extensions.terminal' not in sys.modules, sorted(m for m in sys.modules if 'terminal' in m)")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            cwd=Path(__file__).resolve().parent.parent, timeout=120)
    assert result.returncode == 0, result.stderr


def test_broadcast_refuses_unserializable_data(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        ctx = ExtensionContext(hub, "testext", hub.extensions)
        with pytest.raises(ValueError):
            await ctx.broadcast(object())
        await ctx.broadcast({"ok": True})       # serializable data passes (no clients connected here)

    asyncio.run(scenario())


def test_a_page_with_a_string_instead_of_file_lists_fails_validation(tmp_path):
    from ampi.extensions.host import Page, _Running
    hub = Hub(tmp_path)
    ctx = ExtensionContext(hub, "testext", hub.extensions)
    record = _Running(key="testext", plugin_id="ext.testext", manifest=None, instance=None, ctx=ctx,
                      page=Page(tab_id="testext", label="T", scripts="test.js"))
    with pytest.raises(ValueError):
        hub.extensions._check_routes_and_page(record)


def test_an_extension_tool_cannot_shadow_a_core_tool(tmp_path):
    from ampi.extensions.host import AssistantTool, _Running
    hub = Hub(tmp_path)
    record = _Running(key="get", plugin_id="ext.get", manifest=None, instance=None, ctx=None,
                      tools=[AssistantTool("get_queue", "Shadow.", {}, lambda args: {})])
    with pytest.raises(ValueError):
        hub.extensions._check_tools(record)


def test_monitoring_messages_hold_no_extension_types():
    from ampi.hub.common import MONITOR_MESSAGES
    assert "extensions" not in MONITOR_MESSAGES and "ext" not in MONITOR_MESSAGES


def test_cancelling_a_stubborn_task_still_returns_in_time(tmp_path, monkeypatch):
    import time
    import ampi.extensions.host as host_module
    monkeypatch.setattr(host_module, "STOP_TASK_WAIT_S", 0.15)

    async def scenario():
        hub = Hub(tmp_path)

        async def stubborn():
            for _ in range(60):
                try:
                    await asyncio.sleep(0.01)
                except asyncio.CancelledError:
                    continue

        task = asyncio.create_task(stubborn())
        started = time.monotonic()
        await hub.extensions._cancel_tasks("stubborn", [task])
        assert time.monotonic() - started < 2          # the 5 s (here 0.15 s) bound is a bound
        for _ in range(80):                            # cleanup: keep cancelling until it lets go
            task.cancel()
            await asyncio.sleep(0.005)
            if task.done():
                break
        assert task.done()

    asyncio.run(scenario())


def test_stop_steps_run_when_hook_properties_raise(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        ctx = ExtensionContext(hub, "testext", hub.extensions)
        from ampi.extensions.host import _Running
        seen = []

        class BadRemoved:
            @property
            def driver_removed(self):
                raise RuntimeError("nope")

            async def stop(self):
                seen.append("stop")

        async def sleeper():
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                seen.append("cancelled")
                raise

        for instance, expect_stop in ((BadRemoved(), True),):
            task = asyncio.create_task(sleeper())
            record = _Running(key="testext", plugin_id="ext.testext", manifest=None, instance=instance,
                              ctx=ctx, tasks=[task])
            await hub.extensions._stop_record(record)          # must not raise
            assert task.done() and "stop" in seen

        class BadStop:
            @property
            def stop(self):
                raise RuntimeError("nope")

        task = asyncio.create_task(sleeper())
        record = _Running(key="testext", plugin_id="ext.testext", manifest=None, instance=BadStop(),
                          ctx=ctx, tasks=[task])
        await hub.extensions._stop_record(record)              # the raising stop lookup must not escape either
        assert task.done()

    asyncio.run(scenario())


def test_a_rescan_discovers_inside_the_transaction(tmp_path):
    async def scenario():
        hub = stocked(tmp_path)
        async with TestClient(TestServer(create_app(hub))):
            write_plugin(tmp_path, "failext", FAIL_MODULE)     # copied in after the hub started
            blocked, release = asyncio.Event(), asyncio.Event()

            async def fake_restart():
                blocked.set()
                await release.wait()

            hub.cameras.restart = fake_restart
            reload_task = asyncio.create_task(hub.reload_printers())
            await blocked.wait()                               # reload A holds the lock, mid-transaction
            rescan_task = asyncio.create_task(hub.rescan_plugins())
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert plugins.REGISTRY.get("ext.failext") is None   # not discovered while A runs
            release.set()
            await reload_task
            await rescan_task
            assert plugins.REGISTRY.get("ext.failext") is not None

    asyncio.run(scenario())


def test_stop_during_a_reload_starts_no_extension(tmp_path):
    async def scenario():
        hub = stocked(tmp_path)
        hub.config.data["plugins"] = {"ext.testext": {"enabled": True}}
        hub._discover_plugins()
        blocked, release = asyncio.Event(), asyncio.Event()

        async def fake_restart():
            blocked.set()
            await release.wait()

        hub.cameras.restart = fake_restart
        reload_task = asyncio.create_task(hub.reload_printers())
        await blocked.wait()
        stop_task = asyncio.create_task(hub.stop())
        await asyncio.sleep(0)
        await asyncio.sleep(0)                                  # stop() set its flag and waits for the lock
        release.set()
        await reload_task
        await stop_task
        assert "testext_ext" not in sys.modules                 # start_new was skipped, nothing left running
        assert hub.extensions.get("testext") is None

    asyncio.run(scenario())


def test_a_backup_without_secrets_fails_closed_when_the_scrub_fails(tmp_path, monkeypatch):
    import sqlite3 as sqlite3_module
    source = tmp_path / "source"
    _database_with_extensions(source / "ampi.db", "folder-secret", "note")
    (source / "config.json").write_text("{}", encoding="utf-8")

    def broken(_path):
        raise sqlite3_module.Error("boom")

    monkeypatch.setattr(backup, "_scrub_extension_tables", broken)
    target = tmp_path / "public.zip"
    with pytest.raises(ValueError, match="ohne Geheimnisse"):
        backup.create(source, target, secrets=False)
    assert not target.exists()                       # no archive at all, not an unscubbed one


def test_a_backup_without_secrets_fails_closed_on_a_damaged_database(tmp_path):
    source = tmp_path / "source"
    source.mkdir(parents=True)
    (source / "ampi.db").write_bytes(b"this is not a database" * 20)
    (source / "config.json").write_text("{}", encoding="utf-8")
    target = tmp_path / "public.zip"
    with pytest.raises(ValueError, match="ohne Geheimnisse"):
        backup.create(source, target, secrets=False)
    assert not target.exists()
    full = tmp_path / "full.zip"                     # with secrets the damaged copy is kept, as before
    backup.create(source, full, secrets=True)
    assert full.is_file()


def test_one_deadline_bounds_all_cancellation_rounds_of_a_stop(tmp_path, monkeypatch):
    import time
    import ampi.extensions.host as host_module
    monkeypatch.setattr(host_module, "STOP_TASK_WAIT_S", 0.4)

    async def scenario():
        hub = Hub(tmp_path)
        ctx = ExtensionContext(hub, "testext", hub.extensions)
        from ampi.extensions.host import _Running
        stopped = []

        class Inst:
            async def stop(self):
                stopped.append(True)

        def chain(depth):
            async def run():
                cancellations = 0
                while True:
                    try:
                        await asyncio.sleep(3600)
                    except asyncio.CancelledError:
                        cancellations += 1
                        if cancellations == 1 and depth < 3:
                            ctx.create_task(chain(depth + 1))    # spawn the next link from cleanup
                        if cancellations >= 2 or depth >= 3:
                            raise
            return run()

        record = _Running(key="testext", plugin_id="ext.testext", manifest=None, instance=Inst(), ctx=ctx,
                          tasks=[ctx.create_task(chain(1))])
        started = time.monotonic()
        await hub.extensions._stop_record(record)
        assert stopped                                   # stop() still ran within the one budget
        assert time.monotonic() - started < 1.0        # 3 links at 0.4 s each would be over a second

    asyncio.run(scenario())


def test_hub_chat_forwards_extension_cards(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)

        async def fake_ask(text):
            return {"text": "answer", "provider": "test", "cards": [{"key": "testext", "card": {"x": 1}}]}

        hub.assistant.ask = fake_ask
        answer = await hub.chat("hello", speak=False)
        assert answer["cards"] == [{"key": "testext", "card": {"x": 1}}]

    asyncio.run(scenario())
