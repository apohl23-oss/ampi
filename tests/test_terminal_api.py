"""Terminal HTTP API (ADR 0010 section 4) through the real app and extension host."""

import ast
import asyncio
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import plugins
import ampi.extensions.terminal.routes as routes_mod
from ampi.extensions.terminal.safety import (CARD_WRITE_STREAM, CREDENTIALS_REFUSED, MAX_BLOB_CHARS,
                                            REASON_KEYS, SHELL_REFUSED, Verdict)
from ampi.extensions.terminal.texts import REASON_TEXTS, reason_text
from ampi.hub import Hub
from ampi.printers.base import TerminalReply
from ampi.web import create_app
from tests.test_terminal_service import Fake

FULL = {"Authorization": "Bearer full-token"}
READ = {"Authorization": "Bearer read-token"}
BASE = "/api/ext/terminal/printers/p1/terminal"
PACKAGE = Path(__file__).resolve().parents[1] / "ampi"


class BackupFake(Fake):
    """Fake Marlin driver whose M503 reply carries settings lines."""

    async def send_terminal(self, line, *, command_id, timeout=None, recheck=None):
        if line.strip().upper() == "M503":
            if recheck is not None:
                key = recheck()
                if key:
                    return TerminalReply("aborted", error=key)
            self.sent.append(line)
            self._terminal_emit("sent", line, "manual", command_id)
            lines = ["echo: M92 X80", "ok"]
            for item in lines:
                self._terminal_emit("received", item, "manual", command_id)
            return TerminalReply("ok", lines=lines)
        return await super().send_terminal(line, command_id=command_id, timeout=timeout, recheck=recheck)


def _hub(tmp_path, driver=None):
    hub = Hub(tmp_path)
    hub.config.data["server"].update(access_token="full-token", read_token="read-token")
    driver = driver or Fake({"id": "p1", "name": "Fake"}, lambda state: None)
    driver.state.id = "p1"
    driver.state.name = "Fake Printer"
    hub.drivers["p1"] = driver
    hub.states["p1"] = driver.state
    return hub, driver


async def _activate(hub, driver):
    """Enable and start the extension after the app startup ran (a startup reload would
    otherwise stop an extension started beforehand), then register the fake driver."""
    plugins.REGISTRY.configure({"extension.terminal": {"enabled": True}})
    plugin = plugins.REGISTRY.get("extension.terminal")
    assert plugin is not None
    if hub.extensions.get("terminal") is None:
        await hub.extensions._start(plugin)
    hub.drivers["p1"] = driver
    hub.states["p1"] = driver.state
    await hub.extensions.get("terminal").instance.driver_added("p1", driver)


async def _poll_done(client, cid, pid="p1"):
    for _ in range(200):
        resp = await client.get(f"/api/ext/terminal/printers/{pid}/terminal/commands/{cid}", headers=FULL)
        assert resp.status == 200
        body = await resp.json()
        if body["state"] == "done":
            return body
        await asyncio.sleep(0.02)
    raise AssertionError("command never finished")


def test_descriptor_send_poll_entries_and_history(tmp_path):
    async def scenario():
        hub, driver = _hub(tmp_path)
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                resp = await client.get(BASE + "/descriptor", headers=FULL)
                assert resp.status == 200
                desc = await resp.json()
                assert desc["available"] is True and desc["family"] == "marlin"
                assert desc["settings_backup"] is True and desc["quick_buttons"]

                resp = await client.post(BASE + "/classify", json={"line": "M105"}, headers=FULL)
                assert resp.status == 200
                verdict = await resp.json()
                assert verdict["level"] == "allow" and verdict["normalised_lines"] == ["M105"]
                assert verdict["reason"]

                resp = await client.post(BASE, json={"line": "M105"}, headers=FULL)
                assert resp.status == 202
                body = await resp.json()
                assert body["command_id"] and body["command_ids"] == [body["command_id"]]
                done = await _poll_done(client, body["command_id"])
                assert done["outcome"] == "ok" and done["lines"] == ["ok"]

                resp = await client.post(BASE, json={"line": "; only a comment"}, headers=FULL)
                assert resp.status == 200 and (await resp.json())["status"] == "done"

                resp = await client.get(BASE + "?since_seq=0&limit=10", headers=FULL)
                assert resp.status == 200
                entries = (await resp.json())["entries"]
                assert entries[0]["text"] == "terminal.not_recorded"
                assert entries[0]["reason"] and entries[0]["reason"] != entries[0]["text"]
                last_seq = entries[-1]["seq"]

                resp = await client.get(f"{BASE}?since_seq={last_seq}", headers=FULL)
                assert (await resp.json())["entries"] == []

                resp = await client.get(BASE + "/history", headers=FULL)
                assert resp.status == 200
                assert (await resp.json())["lines"] == ["M105"]

                for query in ("since_seq=-1", "since_seq=abc", "limit=abc", "include_ampi=maybe"):
                    resp = await client.get(f"{BASE}?{query}", headers=FULL)
                    assert resp.status == 400, query
        finally:
            await hub.extensions._stop("terminal")

    asyncio.run(scenario())


def test_busy_and_needs_confirm(tmp_path):
    async def scenario():
        hub, driver = _hub(tmp_path)
        driver.hold = asyncio.Event()
        driver.started = asyncio.Event()
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                resp = await client.post(BASE, json={"line": "M105"}, headers=FULL)
                assert resp.status == 202
                first_id = (await resp.json())["command_id"]
                await asyncio.wait_for(driver.started.wait(), timeout=5)
                resp = await client.post(BASE, json={"line": "M106 S255"}, headers=FULL)
                assert resp.status == 409
                body = await resp.json()
                assert body["error"] == "terminal.busy" and body["verdict"]["reason"]
                driver.hold.set()
                assert (await _poll_done(client, first_id))["outcome"] == "ok"

                resp = await client.post(BASE, json={"line": "M500"}, headers=FULL)
                assert resp.status == 409
                body = await resp.json()
                assert body["status"] == "needs_confirm" and body["verdict"]["level"] == "confirm"
                resp = await client.post(BASE, json={"line": "M500", "confirm": True}, headers=FULL)
                assert resp.status == 202
                await _poll_done(client, (await resp.json())["command_id"])
        finally:
            driver.hold.set() if driver.hold else None
            await hub.extensions._stop("terminal")

    asyncio.run(scenario())



def test_refused_printing_and_no_credential_echo(tmp_path):
    async def scenario():
        hub, driver = _hub(tmp_path)
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                driver.state.status = "printing"
                resp = await client.post(BASE, json={"line": "G28"}, headers=FULL)
                assert resp.status == 403
                body = await resp.json()
                assert body["error"] and body["verdict"]["level"] == "refuse" and body["verdict"]["reason"]
                driver.state.status = "standby"
                secret = "M587 S\"ssid\" P\"hunter2-secret\""
                resp = await client.post(BASE, json={"line": secret}, headers=FULL)
                assert resp.status == 403
                text = await resp.text()
                assert "hunter2-secret" not in text
                assert (await resp.json())["verdict"]["normalised_lines"] == []
                resp = await client.post(BASE + "/classify", json={"line": secret}, headers=FULL)
                assert resp.status == 200
                assert secret not in await resp.text()
                assert driver.sent == []
                # the blob cap boundary comes from safety.MAX_BLOB_CHARS alone: exactly at
                # the cap of comment text classifies, one character over is paste_too_large
                at_cap = (";" * 99 + "\n") * (MAX_BLOB_CHARS // 100) + ";" * (MAX_BLOB_CHARS % 100)
                assert len(at_cap) == MAX_BLOB_CHARS
                resp = await client.post(BASE + "/classify", json={"line": at_cap}, headers=FULL)
                assert resp.status == 200 and (await resp.json())["level"] == "allow"
                resp = await client.post(BASE + "/classify", json={"line": at_cap + ";"}, headers=FULL)
                verdict = await resp.json()
                assert verdict["level"] == "refuse" and verdict["reason_key"] == "safety.paste_too_large"
                assert routes_mod._MAX_BLOB_CHARS == MAX_BLOB_CHARS
        finally:
            await hub.extensions._stop("terminal")

    asyncio.run(scenario())


def test_bad_bodies_and_rate_limit(tmp_path):
    async def scenario():
        hub, driver = _hub(tmp_path)
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                resp = await client.post(BASE, data=b"not json",
                                         headers={**FULL, "Content-Type": "application/json"})
                assert resp.status == 400
                nested = b"[" * 10000 + b"]" * 10000
                resp = await client.post(BASE, data=nested,
                                         headers={**FULL, "Content-Type": "application/json"})
                assert resp.status == 400
                for payload in ([1, 2], {}, {"line": 42}, {"lines": [42]}, {"line": "M105", "confirm": "yes"}):
                    resp = await client.post(BASE, json=payload, headers=FULL)
                    assert resp.status == 400, payload
                big = {"line": "M105\n" + (";x" * 120000)}
                resp = await client.post(BASE, json=big, headers=FULL)
                assert resp.status == 400
                # streamed (chunked, no Content-Length) over the cap and over aiohttp's own
                # payload limit: still our 400, not a buffer-everything read or a 413
                async def big_gen():
                    yield b'{"line": "'
                    yield b"x" * 2_000_000
                    yield b'"}'
                resp = await client.post(BASE, data=big_gen(), headers=FULL)
                assert resp.status == 400

                for _ in range(10):
                    resp = await client.post(BASE, json={"line": "M105"}, headers=FULL)
                    assert resp.status == 202
                    await _poll_done(client, (await resp.json())["command_id"])
                resp = await client.post(BASE, json={"line": "M105"}, headers=FULL)
                assert resp.status == 429
                body = await resp.json()
                assert body["error"] == "terminal.rate_limited"
                assert body["reason"] == "Zu viele Terminalbefehle in der letzten Minute; bitte einen Moment warten."
                # the session cookie of the same access resolves to the same client:
                # rotating the credential presentation must not shed the limit
                cookie = hashlib.sha256(b"ampi:full-token").hexdigest()
                resp = await client.post(BASE, json={"line": "M105"},
                                         headers={"Cookie": f"ampi_session={cookie}"})
                assert resp.status == 429
        finally:
            await hub.extensions._stop("terminal")

    asyncio.run(scenario())


def test_read_token_gets_nothing_and_stopped_extension_404(tmp_path):
    routes = [
        ("GET", BASE + "/descriptor", None),
        ("POST", BASE + "/classify", {"line": "M105"}),
        ("POST", BASE, {"line": "M105"}),
        ("GET", BASE + "/commands/some-id", None),
        ("GET", BASE, None),
        ("GET", BASE + "/history", None),
        ("POST", BASE + "/settings-backup", None),
        ("GET", BASE + "/settings-backup/marlin-settings-20260101-120000.txt", None),
    ]

    async def scenario_stopped():
        hub, _driver = _hub(tmp_path / "stopped")
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.get(BASE + "/descriptor", headers=FULL)
            assert resp.status == 404

    async def scenario():
        hub, driver = _hub(tmp_path)
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                for method, url, payload in routes:
                    resp = await client.request(method, url, json=payload, headers=READ)
                    # exact stack answers: the auth middleware refuses a read token's POST with 403
                    # before dispatch; its GETs reach the dispatcher, which answers 404 for these
                    # non-read-only routes (indistinguishable from absent)
                    assert resp.status == (403 if method == "POST" else 404), (method, url, resp.status)
                    text = await resp.text()
                    assert "M105" not in text and driver.sent == []
                # no credential at all: the auth middleware answers 401 before any handler runs
                resp = await client.post(BASE, json={"line": "M105"})
                assert resp.status == 401 and driver.sent == []
        finally:
            await hub.extensions._stop("terminal")

    asyncio.run(scenario_stopped())
    asyncio.run(scenario())


def test_unknown_command_and_other_printer_404(tmp_path):
    async def scenario():
        hub, driver = _hub(tmp_path)
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                resp = await client.get(BASE + "/commands/nope", headers=FULL)
                assert resp.status == 404
                resp = await client.post(BASE, json={"line": "M105"}, headers=FULL)
                cid = (await resp.json())["command_id"]
                await _poll_done(client, cid)
                resp = await client.get(f"/api/ext/terminal/printers/p2/terminal/commands/{cid}", headers=FULL)
                assert resp.status == 404
                assert driver.sent == ["M105"]
        finally:
            await hub.extensions._stop("terminal")

    asyncio.run(scenario())


def test_settings_backup_write_download_and_guards(tmp_path):
    async def scenario():
        hub, driver = _hub(tmp_path, driver=BackupFake({"id": "p1", "name": "Fake"}, lambda s: None))
        driver.state.name = "Fake\n; evil-injected-line"
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                resp = await client.post(BASE + "/settings-backup", headers=FULL)
                assert resp.status == 201
                name = (await resp.json())["file"]
                assert re.fullmatch(r"marlin-settings-[0-9]{8}-[0-9]{6}\.txt", name)
                ctx = hub.extensions.get("terminal").ctx
                path = ctx.data_dir / "settings" / "p1" / name
                text = path.read_text(encoding="utf-8")
                header_lines = text.splitlines()
                assert header_lines[0] == "; AMPI terminal settings backup for Fake ; evil-injected-line (p1)"
                assert header_lines[1].startswith("; Saved: ")
                assert header_lines[2] == "; Firmware family: marlin"
                assert header_lines[3] == "; Transport: usb"
                assert header_lines[4] == "; Max line length: 255"
                assert header_lines[5] == "echo: M92 X80"
                assert "\n; evil-injected-line" not in text

                resp = await client.get(BASE + f"/settings-backup/{name}", headers=FULL)
                assert resp.status == 200
                assert resp.content_type == "text/plain"
                assert "attachment" in resp.headers["Content-Disposition"]
                assert "echo: M92 X80" in await resp.text()

                for bad in ("../p1/" + name, "..%2F..%2Fsecrets.txt", "other.txt",
                            "marlin-settings-2026.txt", "marlin-settings-20260101-120000.txt%00.png",
                            "marlin-settings-\u0662\u0660\u0662\u0666\u0660\u0661\u0660\u0661-120000.txt"):
                    resp = await client.get(BASE + "/settings-backup/" + bad, headers=FULL)
                    assert resp.status == 404, bad

                resp = await client.get(BASE + "/settings-backup/marlin-settings-20260101-120000.txt",
                                        headers=FULL)
                assert resp.status == 404
                # an empty reserved file (a write that never landed) is not a backup
                empty = ctx.data_dir / "settings" / "p1" / "marlin-settings-20200101-000000.txt"
                empty.write_text("", encoding="utf-8")
                resp = await client.get(BASE + "/settings-backup/marlin-settings-20200101-000000.txt", headers=FULL)
                assert resp.status == 404
        finally:
            await hub.extensions._stop("terminal")

    asyncio.run(scenario())


def test_settings_backup_non_marlin_409(tmp_path):
    async def scenario():
        hub, driver = _hub(tmp_path)
        driver.state.kind = "klipper"
        driver._info = driver._info.__class__(
            family="klipper", transport="moonraker", keepalive=True, emergency_parser=True,
            marlin_1x_line_number=None, multi_line=True, max_line_length=512,
            max_reply_lines=100, simulated=False)
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                resp = await client.post(BASE + "/settings-backup", headers=FULL)
                assert resp.status == 409
                body = await resp.json()
                assert body["error"] == "terminal.settings_backup_unsupported" and body["reason"]
                assert driver.sent == []
        finally:
            await hub.extensions._stop("terminal")

    asyncio.run(scenario())


KEY_RE = re.compile(r"(?:safety|terminal)\.[a-z][a-z0-9_.]*")


def _literal_keys(path, skip_docstrings=False):
    """safety.*/terminal.* keys in string constants of one file; docstrings optionally skipped."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    if skip_docstrings:
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                body = getattr(node, "body", [])
                if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                    docstrings.add(id(body[0].value))
    keys = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            keys.update(found.rstrip(".") for found in KEY_RE.findall(node.value))
    return {k for k in keys if not k.endswith((".py", ".js", ".css")) and k not in ("safety.py", "terminal.py")}


def _produced_keys():
    """Keys the producers can emit: the safety registry, the TERMINAL_KEYS tuples of
    service and drivers, and non-docstring literals in producer code (safety, service,
    the printer drivers, and routes.py for the error keys it itself produces). Consumer
    docstrings never count as production."""
    produced = set(REASON_KEYS)
    for module_name in ("ampi.extensions.terminal.service", "ampi.printers.marlin_terminal",
                        "ampi.printers.moonraker_terminal", "ampi.printers.demo_terminal"):
        module = __import__(module_name, fromlist=["TERMINAL_KEYS"])
        produced |= set(getattr(module, "TERMINAL_KEYS", ()))
    terminal = PACKAGE / "extensions" / "terminal"
    for path in (terminal / "safety.py", terminal / "service.py", terminal / "routes.py"):
        produced |= _literal_keys(path, skip_docstrings=True)
    for path in sorted((PACKAGE / "printers").glob("*.py")):
        produced |= _literal_keys(path, skip_docstrings=True)
    return produced


def _assert_texts_complete(texts):
    """Both directions: every literal (web-only quick/class keys excluded) and every
    generated REASON_KEYS entry has a text, and every mapped key is produced."""
    literals = set()
    for folder in (PACKAGE / "extensions" / "terminal", PACKAGE / "printers"):
        for path in sorted(folder.glob("*.py")):
            if path.name != "texts.py":
                literals |= _literal_keys(path)
    literals = {k for k in literals if not k.startswith(("terminal.quick.", "terminal.class."))}
    missing = (literals | set(REASON_KEYS)) - set(texts)
    assert not missing, f"keys without a text: {sorted(missing)}"
    extra = set(texts) - _produced_keys()
    assert not extra, f"mapped keys nothing produces: {sorted(extra)}"


def test_reason_texts_complete_both_ways():
    assert set(REASON_KEYS) - set(REASON_TEXTS) == set()   # generated keys (f-string in safety.py) included
    _assert_texts_complete(REASON_TEXTS)
    broken = dict(REASON_TEXTS)
    del broken["safety.heat_printing"]       # a generated key with no literal anywhere
    with pytest.raises(AssertionError):
        _assert_texts_complete(broken)
    bogus = dict(REASON_TEXTS)
    bogus["terminal.no_such_key"] = "Nope."
    with pytest.raises(AssertionError):
        _assert_texts_complete(bogus)
    assert reason_text("terminal.busy")
    assert reason_text("key.without.text") == "key.without.text"


def test_bound_handlers_reject_non_full_before_touching_service(monkeypatch):
    """Every handler re-checks access itself: with a read or empty level it answers 403
    and never touches the service (the double fails the test on any access)."""
    class Boom:
        def __getattr__(self, name):
            raise AssertionError(f"service accessed: {name}")

    class Ext:
        service = Boom()
        ctx = None

    class Req:
        headers = {}
        query = {}
        cookies = {}
        remote = "127.0.0.1"

    handler = routes_mod.TerminalRoutes(Ext())
    calls = [
        lambda: handler.descriptor(Req(), pid="p1"),
        lambda: handler.classify(Req(), pid="p1"),
        lambda: handler.send(Req(), pid="p1"),
        lambda: handler.command(Req(), pid="p1", command_id="x"),
        lambda: handler.entries(Req(), pid="p1"),
        lambda: handler.history(Req(), pid="p1"),
        lambda: handler.settings_backup(Req(), pid="p1"),
        lambda: handler.settings_download(Req(), pid="p1", file_name="marlin-settings-20260101-120000.txt"),
    ]
    for level in ("read", ""):
        monkeypatch.setattr(routes_mod, "access_level", lambda req, _level=level: _level)
        for call in calls:
            assert asyncio.run(call()).status == 403

    class CmdSvc:
        def terminal_command(self, pid, command_id):
            return {"state": "done", "outcome": "error", "lines": [], "error": "terminal.busy"}

    class Ext2:
        service = CmdSvc()
        ctx = None

    monkeypatch.setattr(routes_mod, "access_level", lambda req: "full")
    resp = asyncio.run(routes_mod.TerminalRoutes(Ext2()).command(Req(), pid="p1", command_id="x"))
    assert resp.status == 200
    body = json.loads(resp.text)
    assert body["reason"] == "Der Drucker ist mit einem anderen Terminalbefehl beschäftigt."


def test_verdict_json_suppresses_refused_echo_even_when_carried():
    for key in (CREDENTIALS_REFUSED, SHELL_REFUSED, CARD_WRITE_STREAM):
        verdict = Verdict("refuse", "sd_file", key, (("a", "b"),), ("SECRET-LINE",), ("SUGGESTED",), frozenset())
        out = routes_mod._verdict_json(verdict)
        assert out["normalised_lines"] == [] and out["suggested_lines"] == []
        assert "SECRET-LINE" not in str(out) and "SUGGESTED" not in str(out)
        assert out["reason"]


def test_slug_reserved_names_after_truncation():
    assert routes_mod._slug("con") == "printer-con"
    assert routes_mod._slug("COM1") == "printer-com1"
    assert routes_mod._slug("nul.txt") == "nul-txt"
    assert routes_mod._slug("con" + "-" * 77 + "x") == "printer-con"


def test_write_backup_failure_leaves_no_file(tmp_path, monkeypatch):
    folder = tmp_path / "p1"
    folder.mkdir()

    def boom(fd):
        raise OSError("fsync failed")
    monkeypatch.setattr(routes_mod.os, "fsync", boom)
    with pytest.raises(OSError):
        routes_mod._write_backup_sync(folder, datetime(2026, 1, 1, 12, 0, 0), "; x\n")
    assert list(folder.glob("marlin-settings-*.txt")) == []
    assert list(folder.glob("*.part")) == []


def test_write_backup_guard_flip_and_planted_temp_symlink(tmp_path):
    folder = tmp_path / "p1"
    folder.mkdir()
    stamp = datetime(2026, 1, 1, 12, 0, 0)
    calls = []

    def flipping_guard():
        calls.append(1)
        return len(calls) > 1        # safe before mkdir, unsafe at the temp open
    with pytest.raises(routes_mod.SettingsUnavailableError):
        routes_mod._write_backup_sync(folder, stamp, "; x\n", flipping_guard)
    assert list(folder.glob("marlin-settings-*.txt")) == []
    assert list(folder.glob("*.part")) == []
    # a symlink planted at the formerly predictable temp name is never followed
    victim = tmp_path / "victim.txt"
    victim.write_text("untouched", encoding="utf-8")
    try:
        (folder / ".marlin-settings-20260101-120000.txt.part").symlink_to(victim)
    except OSError:
        pytest.skip("creating a symlink is not allowed here")
    name = routes_mod._write_backup_sync(folder, stamp, "; x\n")
    assert (folder / name).read_text(encoding="utf-8") == "; x\n"
    assert victim.read_text(encoding="utf-8") == "untouched"


def test_paste_too_large_text_number_matches_blob_cap():
    numbers = re.findall(r"\d+", routes_mod.REASON_TEXTS["safety.paste_too_large"])
    assert str(MAX_BLOB_CHARS) in numbers
    german = json.loads((PACKAGE / "locales" / "de.json").read_text(encoding="utf-8"))
    german_numbers = re.findall(r"\d+", german[routes_mod.REASON_TEXTS["safety.paste_too_large"]])
    assert str(MAX_BLOB_CHARS) in german_numbers


def test_send_answers_404_when_extension_stops_during_body_read(monkeypatch):
    class Ext:
        service = object()

    ext = Ext()
    handler = routes_mod.TerminalRoutes(ext)
    monkeypatch.setattr(routes_mod, "access_level", lambda req: "full")

    class Content:
        async def iter_chunked(self, size):
            ext.service = None       # the extension stops while the body arrives
            yield b'{"line": "M105"}'

    class Req:
        headers = {}
        content = Content()

    resp = asyncio.run(handler.send(Req(), pid="p1"))
    assert resp.status == 404


def test_settings_backup_busy_timeout_non_ok_and_rate_limited(tmp_path, monkeypatch):
    async def busy_scenario():
        hub, driver = _hub(tmp_path / "busy", driver=BackupFake({"id": "p1", "name": "F"}, lambda s: None))
        driver.hold = asyncio.Event()
        driver.started = asyncio.Event()
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                resp = await client.post(BASE, json={"line": "M105"}, headers=FULL)
                cid = (await resp.json())["command_id"]
                await asyncio.wait_for(driver.started.wait(), timeout=5)
                resp = await client.post(BASE + "/settings-backup", headers=FULL)
                assert resp.status == 409
                body = await resp.json()
                assert body["error"] == "terminal.busy" and body["status"] == "busy"
                assert body["reason"] == "Der Drucker ist mit einem anderen Terminalbefehl beschäftigt."
                driver.hold.set()
                await _poll_done(client, cid)
        finally:
            if driver.hold:
                driver.hold.set()
            await hub.extensions._stop("terminal")

    async def timeout_scenario():
        monkeypatch.setattr(routes_mod, "_BACKUP_WAIT_S", 0.3)
        hub, driver = _hub(tmp_path / "timeout", driver=BackupFake({"id": "p1", "name": "F"}, lambda s: None))
        driver.hold = asyncio.Event()      # never set before the backup: hold applies to plain sends only,
        # so hold the M503 driver path instead by blocking inside BackupFake via a stuck send
        async def stuck(line, *, command_id, timeout=None, recheck=None):
            await driver.hold.wait()
            return TerminalReply("ok", lines=["ok"])
        driver.send_terminal = stuck
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                resp = await client.post(BASE + "/settings-backup", headers=FULL)
                assert resp.status == 409
                body = await resp.json()
                assert body["status"] == "timeout" and body["error"] == "terminal.timeout"
                assert body["reason"] == "Die Firmware hat nicht rechtzeitig geantwortet."
        finally:
            driver.hold.set()
            await hub.extensions._stop("terminal")

    async def non_ok_scenario():
        hub, driver = _hub(tmp_path / "nonok", driver=BackupFake({"id": "p1", "name": "F"}, lambda s: None))

        async def failing(line, *, command_id, timeout=None, recheck=None):
            driver._terminal_emit("sent", line, "manual", command_id)
            return TerminalReply("error", lines=[], error="terminal.command_error")
        driver.send_terminal = failing
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                resp = await client.post(BASE + "/settings-backup", headers=FULL)
                assert resp.status == 409
                body = await resp.json()
                assert body["status"] == "failed" and body["error"] == "terminal.command_error"
                assert body["reason"] == "Die Firmware meldete einen Fehler für diesen Befehl."
        finally:
            await hub.extensions._stop("terminal")

    async def rate_scenario():
        hub, driver = _hub(tmp_path / "rate", driver=BackupFake({"id": "p1", "name": "F"}, lambda s: None))
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                for _ in range(10):
                    resp = await client.post(BASE + "/settings-backup", headers=FULL)
                    assert resp.status == 201
                resp = await client.post(BASE + "/settings-backup", headers=FULL)
                assert resp.status == 429
                body = await resp.json()
                assert body["error"] == "terminal.rate_limited"
                assert body["reason"] == "Zu viele Terminalbefehle in der letzten Minute; bitte einen Moment warten."
        finally:
            await hub.extensions._stop("terminal")

    asyncio.run(busy_scenario())
    asyncio.run(timeout_scenario())
    asyncio.run(non_ok_scenario())
    asyncio.run(rate_scenario())


def test_settings_symlinks_refused_both_directions(tmp_path):
    async def scenario():
        hub, driver = _hub(tmp_path, driver=BackupFake({"id": "p1", "name": "F"}, lambda s: None))
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                ctx = hub.extensions.get("terminal").ctx
                settings = ctx.data_dir / "settings"
                settings.mkdir(parents=True, exist_ok=True)
                outside = tmp_path / "outside"
                outside.mkdir()
                (outside / "marlin-settings-20260101-120000.txt").write_text("secret", encoding="utf-8")
                try:
                    (settings / "p1").symlink_to(outside, target_is_directory=True)
                except OSError:
                    pytest.skip("creating a directory symlink is not allowed here")
                resp = await client.get(BASE + "/settings-backup/marlin-settings-20260101-120000.txt", headers=FULL)
                assert resp.status == 404
                resp = await client.post(BASE + "/settings-backup", headers=FULL)
                assert resp.status == 409
                body = await resp.json()
                assert body["error"] == "terminal.settings_unavailable" and body["reason"]
                assert driver.sent == []
                (settings / "p1").unlink()
                folder = settings / "p1"
                folder.mkdir()
                try:
                    (folder / "marlin-settings-20260101-120000.txt").symlink_to(
                        outside / "marlin-settings-20260101-120000.txt")
                except OSError:
                    pytest.skip("creating a file symlink is not allowed here")
                resp = await client.get(BASE + "/settings-backup/marlin-settings-20260101-120000.txt", headers=FULL)
                assert resp.status == 404
        finally:
            await hub.extensions._stop("terminal")

    asyncio.run(scenario())


def test_settings_backup_refused_when_path_swaps_after_route_check(tmp_path, monkeypatch):
    async def scenario():
        hub, driver = _hub(tmp_path, driver=BackupFake({"id": "p1", "name": "F"}, lambda s: None))
        real = routes_mod.TerminalRoutes._unsafe_settings_path
        calls = []

        def flipping(self, pid, file_name=""):
            calls.append(1)
            return real(self, pid, file_name) if len(calls) == 1 else True
        monkeypatch.setattr(routes_mod.TerminalRoutes, "_unsafe_settings_path", flipping)
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                await _activate(hub, driver)
                resp = await client.post(BASE + "/settings-backup", headers=FULL)
                assert resp.status == 409
                body = await resp.json()
                assert body["error"] == "terminal.settings_unavailable" and body["reason"]
        finally:
            await hub.extensions._stop("terminal")

    asyncio.run(scenario())
