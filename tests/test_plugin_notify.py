"""Notification formats as building blocks of kind ``notify``.

The four formats that come with AMPI keep their exact bytes, a format from a folder building block is used instead,
and a missing, switched-off or broken one says why in the webhook's status without killing a dispatch task.
"""

import asyncio
import hashlib
import hmac
import json
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import __version__, plugins, webhooks
from ampi.config import normalize_webhook
from ampi.hub import Hub
from ampi.web import create_app

RECORD = {"printer_id": "u1", "printer_name": "U1", "kind": "print_finished", "severity": "info",
          "text": "U1: Druck fertig – Würfel.", "action": "none", "ts": 1797000000.0, "image": ""}
STATE = {"status": "complete", "filename": "Würfel.gcode", "progress": 1.0, "remaining_s": 0, "elapsed_s": 42}
BUILT_INS = (("json", "build_json"), ("ntfy", "build_ntfy"), ("discord", "build_discord"),
             ("slack", "build_slack"))


def build_now(hook, record, state=None):
    """webhooks.build is a coroutine since plugin API 1.1 (a format may answer with an awaitable)."""
    return asyncio.run(webhooks.build(hook, record, state))


@pytest.fixture
def registry(monkeypatch):
    """A registry of its own with only the notify built-ins, so tests cannot leak into one another."""
    fresh = plugins.Registry()
    monkeypatch.setattr(plugins, "REGISTRY", fresh)
    webhooks.register_builtins()
    yield fresh


@pytest.fixture
def plugin_imports(monkeypatch):
    """A plugin module loaded into sys.path and sys.modules is gone again after the test."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    known = set(sys.modules)
    yield
    for module in set(sys.modules) - known:
        sys.modules.pop(module, None)


def write_notify_plugin(folder: Path, name: str, body: str, **changes) -> Path:
    """A folder building block of kind notify: plugin.json plus a module with the given source."""
    target = folder / name
    target.mkdir(parents=True, exist_ok=True)
    module = f"notify_{name}"
    manifest = {"id": f"notify.{name}", "kind": "notify", "key": name, "name": f"Testformat {name}",
                "version": "1.2.0", "api": ">=1.0,<2", "entry": f"{module}:build",
                "description": "Ein Benachrichtigungsformat aus dem Plugin-Ordner.",
                "fields": [{"key": "kanal", "label": "Kanal", "type": "text"}]}
    manifest.update(changes)
    (folder / name).mkdir(parents=True, exist_ok=True)
    (target / plugins.PLUGIN_FILE).write_text(json.dumps(manifest), encoding="utf-8")
    (target / f"{module}.py").write_text(body, encoding="utf-8")
    return target


def discover(folder: Path, settings: dict) -> None:
    plugins.REGISTRY.discover(folder, packages=False)
    plugins.REGISTRY.configure(settings)


def test_the_four_built_ins_are_registered(registry):
    described = registry.describe()
    assert [entry["id"] for entry in described] == [f"notify.{key}" for key, _function in BUILT_INS]
    assert [entry["key"] for entry in described] == [key for key, _function in BUILT_INS]
    assert [entry["name"] for entry in described] == ["JSON (Home Assistant, eigene Skripte)", "ntfy", "Discord",
                                                       "Slack"]
    for entry, (_key, function) in zip(described, BUILT_INS):
        assert entry["builtin"] is True and entry["source"] == "builtin" and entry["usable"] is True
        assert entry["version"] == __version__ and entry["api"] == ">=1.0,<2"
        assert entry["entry"] == f"ampi.notify_formats:{function}"


def test_importing_webhooks_registers_the_built_ins_but_imports_no_format_module():
    # Only the module-level register_builtins() puts the formats into the registry: without it no webhook sends
    import subprocess
    code = ("import sys, ampi.webhooks as w, ampi.plugins as p; "
            "print(all(p.REGISTRY.find('notify', key) is not None for key in ('json', 'ntfy', 'discord', 'slack')), "
            "'ampi.notify_formats' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=Path(__file__).resolve().parents[1])
    assert out.stdout.split() == ["True", "False"]


def test_a_field_named_secret_is_refused_because_the_signature_uses_it(registry, tmp_path):
    # webhooks.<i>.secret is the signature secret: a second input bound to it would overwrite it on every save
    write_notify_plugin(tmp_path / "plugins", "mitgeheim", "def build(hook, record, state):\n    return b'', {}\n",
                        fields=[{"key": "secret", "label": "Zugang", "type": "secret"}])
    registry.discover(tmp_path / "plugins", packages=False)
    entry = next(e for e in registry.describe() if e["id"] == "notify.mitgeheim")
    assert entry["usable"] is False and "'secret'" in entry["problem"]


def test_the_json_format_keeps_its_exact_body_and_signature(registry):
    hook = {"format": "json", "secret": "geheim"}
    body, headers = build_now(hook, RECORD, STATE)
    expected = ('{"source": "ampi", "version": "' + __version__ + '", "event": "print_finished", '
                '"severity": "info", "printer_id": "u1", "printer": "U1", "text": "U1: Druck fertig – Würfel.", '
                '"time": "2026-12-11T14:40:00+00:00", "ts": 1797000000.0, '
                '"state": {"status": "complete", "filename": "Würfel.gcode", "progress": 1.0, "remaining_s": 0, '
                '"elapsed_s": 42}}')
    assert body.decode("utf-8") == expected
    digest = hmac.new(b"geheim", body, hashlib.sha256).hexdigest()
    assert headers == {"Content-Type": "application/json", "User-Agent": f"AMPI/{__version__}",
                       "X-AMPI-Signature": f"sha256={digest}"}


def test_job_and_queue_reach_the_json_body(registry):
    queued = {"entry": 3, "file": "clip.3mf", "reference": "Order 17", "copy": 2, "copies": 5, "status": "waiting"}
    payload = json.loads(build_now({"format": "json"}, {**RECORD, "job": "4f2a9c", "queue": queued})[0])
    assert payload["job"] == "4f2a9c" and payload["queue"] == queued


def test_the_other_three_formats_keep_their_exact_bytes(registry):
    hook = {"format": "ntfy"}
    body, headers = build_now(hook, {**RECORD, "severity": "critical"})
    assert body == b"U1: Druck fertig \xe2\x80\x93 W\xc3\xbcrfel."
    assert headers == {"Content-Type": "text/plain; charset=utf-8", "Title": "AMPI – U1", "Priority": "urgent",
                       "Tags": "printer"}
    body, headers = build_now({"format": "discord"}, RECORD)
    assert body == '{"content": "U1: Druck fertig – Würfel."}'.encode("utf-8")
    assert headers == {"Content-Type": "application/json"}
    body, headers = build_now({"format": "slack"}, RECORD)
    assert body == '{"text": "U1: Druck fertig – Würfel."}'.encode("utf-8")
    assert headers == {"Content-Type": "application/json"}


def test_an_empty_format_still_means_json(registry):
    assert json.loads(build_now({}, RECORD)[0])["event"] == "print_finished"
    assert json.loads(build_now({"format": ""}, RECORD)[0])["event"] == "print_finished"


def test_a_folder_building_block_is_used_as_the_format(registry, plugin_imports, tmp_path):
    write_notify_plugin(tmp_path / "plugins", "beispiel", (
        "def build(hook, record, state=None):\n"
        "    body = ('kanal=' + str(hook.get('kanal')) + ';' + str(record.get('text'))).encode('utf-8')\n"
        "    return body, {'Content-Type': 'text/plain'}\n"))
    discover(tmp_path / "plugins", {"notify.beispiel": {"enabled": True}})
    body, headers = build_now({"format": "beispiel", "kanal": "werkstatt"}, RECORD)
    assert body == "kanal=werkstatt;U1: Druck fertig – Würfel.".encode("utf-8")
    assert headers == {"Content-Type": "text/plain"}


def test_a_missing_format_is_reported_without_a_request(registry):
    hook = {"id": "x", "name": "X", "url": "http://localhost/hook", "format": "gibtsnicht", "enabled": True}
    service = webhooks.Webhooks(None)
    assert asyncio.run(service.send(hook, RECORD)) is False
    assert service.status["x"]["ok"] is False
    assert service.status["x"]["error"] == "Für das Benachrichtigungsformat „gibtsnicht“ gibt es keinen Baustein."
    with pytest.raises(plugins.PluginError, match="gibtsnicht"):
        build_now(hook, RECORD)


def test_a_switched_off_format_is_reported_without_a_request(registry, plugin_imports, tmp_path):
    write_notify_plugin(tmp_path / "plugins", "aus", (
        "def build(hook, record, state=None):\n"
        "    return b'{}', {'Content-Type': 'application/json'}\n"))
    discover(tmp_path / "plugins", {"notify.aus": {"enabled": False}})
    hook = {"id": "aus", "name": "Aus", "url": "http://localhost/hook", "format": "aus", "enabled": True}
    service = webhooks.Webhooks(None)
    assert asyncio.run(service.send(hook, RECORD)) is False
    assert "ausgeschaltet" in service.status["aus"]["error"]


def test_a_format_without_a_callable_is_reported(registry, plugin_imports, tmp_path):
    folder = tmp_path / "plugins"
    write_notify_plugin(folder, "falsch", "build = 42\n")
    write_notify_plugin(folder, "kaputt", (
        "def build(hook, record, state=None):\n"
        "    raise RuntimeError('absichtlich kaputt')\n"))
    discover(folder, {"notify.falsch": {"enabled": True}, "notify.kaputt": {"enabled": True}})
    for key, fragment in (("falsch", "stellt kein Benachrichtigungsformat bereit"),
                          ("kaputt", "absichtlich kaputt")):
        service = webhooks.Webhooks(None)
        hook = {"id": key, "name": key, "url": "http://localhost/hook", "format": key, "enabled": True}
        assert asyncio.run(service.send(hook, RECORD)) is False
        assert fragment in service.status[key]["error"]


def test_a_format_returns_the_wrong_shape(registry, plugin_imports, tmp_path):
    write_notify_plugin(tmp_path / "plugins", "form", (
        "def build(hook, record, state=None):\n"
        "    return 'kein Tupel'\n"))
    discover(tmp_path / "plugins", {"notify.form": {"enabled": True}})
    hook = {"id": "form", "name": "Form", "url": "http://localhost/hook", "format": "form", "enabled": True}
    service = webhooks.Webhooks(None)
    assert asyncio.run(service.send(hook, RECORD)) is False
    assert "stellt kein Benachrichtigungsformat bereit" in service.status["form"]["error"]


def test_normalisation_keeps_a_plugin_key_and_its_fields(registry):
    out = normalize_webhook({"name": "Kanal", "url": "http://localhost/hook", "format": "meins",
                             "kanal": "werkstatt", "nummer": 3, "secret": "s"}, set())
    assert out["format"] == "meins" and out["kanal"] == "werkstatt" and out["nummer"] == 3
    assert out["secret"] == "s"


def test_normalisation_turns_junk_into_json(registry):
    out = normalize_webhook({"name": "Junk", "format": "kein Format!", "kanal": "werkstatt",
                             "url": "http://localhost/hook", "a" * 600: "zu lang"}, set())
    assert out["format"] == "json"
    assert "kanal" not in out and "a" * 600 not in out


def test_the_test_endpoint_answers_the_reason(registry, tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["webhooks"] = [{"id": "x", "name": "X", "url": "http://localhost/hook",
                                        "format": "gibtsnicht", "events": "all", "secret": "", "enabled": True}]
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/webhooks/x/test")
            return resp.status, await resp.json()

    status, answer = asyncio.run(scenario())
    assert status == 200 and answer["ok"] is False
    assert answer["error"] == "Für das Benachrichtigungsformat „gibtsnicht“ gibt es keinen Baustein."
