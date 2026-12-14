"""Speech output and recognition as building blocks: the providers that come with AMPI, a provider from the
plugin folder, and a misconfigured one staying in the settings with the reason where a user reads it.
"""

import asyncio
import json
import sys
from types import SimpleNamespace
from pathlib import Path

import pytest

from ampi import __version__, plugins, voice
from ampi import web as web_module
from ampi.config import Config
from ampi.hub import Hub
from ampi.voice import VoiceError, transcribe, synthesize

WAV = b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 128


@pytest.fixture
def registry(monkeypatch):
    """Every test works on a registry of its own holding only the voice built-ins."""
    fresh = plugins.Registry()
    monkeypatch.setattr(plugins, "REGISTRY", fresh)
    voice.register_builtins()
    yield fresh


@pytest.fixture
def plugin_imports(monkeypatch):
    """A plugin module that was loaded and the folder put into sys.path are gone again after the test."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    known = set(sys.modules)
    yield
    for module in set(sys.modules) - known:
        sys.modules.pop(module, None)


def write_voice_plugin(folder: Path, name: str = "meins", kind: str = "tts", body: str | None = None) -> Path:
    """A folder building block: plugin.json plus a small module with an entry class of the voice interface."""
    folder.mkdir(parents=True, exist_ok=True)
    module = f"{name}_voice"
    manifest = {"id": f"{kind}.{name}", "kind": kind, "key": name, "name": "Sprach-Baustein",
                "version": "1.2.0", "api": ">=1.0,<2", "entry": f"{module}:Provider",
                "fields": [{"key": "endpoint", "label": "Adresse"}]}
    (folder / plugins.PLUGIN_FILE).write_text(json.dumps(manifest), encoding="utf-8")
    if body is None:
        method = "synthesize" if kind == "tts" else "hear"
        signature = "self, cfg, text" if kind == "tts" else "self, cfg, wav, language"
        if kind == "tts":
            body = (f'    async def {method}({signature}):\n'
                    '        return b"plugin:" + text.encode(), "audio/wav"\n')
        else:
            body = (f'    async def {method}({signature}):\n'
                    '        return f"plugin:{language}:{len(wav)}"\n')
    (folder / f"{module}.py").write_text(
        "class Provider:\n"
        '    """A speech provider from this folder building block."""\n'
        "\n"
        f"{body}", encoding="utf-8")
    return folder


def discover(registry, folder: Path, plugin_id: str, enabled: bool = True) -> None:
    registry.discover(folder, packages=False)
    registry.configure({plugin_id: {"enabled": enabled}})


def fake_http(monkeypatch, payload: bytes, text: str = "") -> list[tuple[str, dict]]:
    """Replaces aiohttp in the provider module: the OpenAI-compatible requests answer with fixed bytes. Returns the
    list the requests land in, as (url, keyword arguments of post)."""
    import ampi.voice_providers as providers

    calls: list[tuple[str, dict]] = []

    class Response:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def read(self):
            return payload

        async def text(self):
            return text

    class Session:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return Response()

    monkeypatch.setattr(providers.aiohttp, "ClientSession", Session)
    return calls


# --- The providers that come with AMPI ----------------------------------------
def test_the_six_built_ins_are_registered_as_building_blocks(registry):
    described = registry.describe()
    assert [entry["id"] for entry in described] == ["tts.browser", "tts.openai", "tts.ssh",
                                                    "stt.browser", "stt.openai", "stt.ssh"]
    assert [entry["key"] for entry in described] == ["browser", "openai", "ssh", "browser", "openai", "ssh"]
    assert [entry["name"] for entry in described] == ["Browser (Stimme des Geräts)", "OpenAI-kompatibler Server",
                                                      "SSH-Befehl (z. B. Mac mini)", "Browser (Chrome/Edge/Safari)",
                                                      "OpenAI-kompatibler Server", "SSH-Befehl (z. B. Mac mini)"]
    for entry in described:
        assert entry["source"] == "builtin" and entry["builtin"] is True
        assert entry["enabled"] is True and entry["usable"] is True and entry["problem"] == ""
        assert entry["version"] == __version__ and entry["api"] == ">=1.0,<2"
        assert entry["entry"].startswith("ampi.voice_providers:")


def test_registering_the_built_ins_imports_no_provider_module():
    import subprocess
    code = ("import sys, ampi.voice as v; v.register_builtins(); "
            "print('ampi.voice_providers' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=Path(__file__).resolve().parents[1])
    assert out.stdout.strip() == "False", out.stdout


def test_browser_tts_returns_none_and_browser_stt_says_where_it_runs(registry):
    assert asyncio.run(synthesize({"provider": "browser", "spell_numbers": True}, "Hallo 42")) is None
    with pytest.raises(VoiceError, match="Die Spracherkennung läuft im Browser."):
        asyncio.run(transcribe({"provider": "browser"}, WAV))


def test_openai_tts_and_stt_work_as_before(registry, monkeypatch):
    server = {"base_url": "http://localhost:8880/v1/", "api_key": "sk-test"}
    calls = fake_http(monkeypatch, b"ID3audio")
    result = asyncio.run(synthesize({"provider": "openai", "openai": {**server, "extra": {"speed": 1.2}}}, "Hallo"))
    assert result == (b"ID3audio", "audio/mpeg")
    url, kwargs = calls[0]
    assert url == "http://localhost:8880/v1/audio/speech"
    assert kwargs["headers"] == {"Authorization": "Bearer sk-test"}
    assert kwargs["json"] == {"model": "tts-1", "input": "Hallo", "voice": "alloy", "response_format": "mp3",
                              "speed": 1.2}
    calls = fake_http(monkeypatch, b"", text=json.dumps({"text": " Hallo "}))
    assert asyncio.run(transcribe({"provider": "openai", "language": "de", "openai": server}, WAV)) == "Hallo"
    url, kwargs = calls[0]
    assert url == "http://localhost:8880/v1/audio/transcriptions"
    assert kwargs["headers"] == {"Authorization": "Bearer sk-test"}


def test_ssh_tts_and_stt_work_as_before(registry, monkeypatch):
    import ampi.voice_providers as providers
    calls: list[tuple] = []

    async def fake_ssh(cfg, command, data, timeout):
        calls.append((command, data, timeout))
        return WAV if command == "say" else b" Text "

    monkeypatch.setattr(providers, "run_ssh", fake_ssh)
    tts = {"provider": "ssh", "ssh": {"host": "user@localhost", "stdin": "text", "remote_command": "say"}}
    result = asyncio.run(synthesize(tts, "Hallo"))
    assert result == (WAV, "audio/wav") and calls[-1][0] == "say" and calls[-1][1] == b"Hallo"
    stt = {"provider": "ssh", "language": "de", "ssh": {"host": "user@localhost",
                                                         "remote_command": "stt {lang}"}}
    assert asyncio.run(transcribe(stt, WAV)) == "Text" and calls[-1][0] == "stt de"


# --- A provider from the plugin folder ----------------------------------------
def test_a_usable_folder_provider_is_used(registry, tmp_path, plugin_imports):
    write_voice_plugin(tmp_path / "plugins" / "meins", name="meins", kind="tts")
    discover(registry, tmp_path / "plugins", "tts.meins")
    assert asyncio.run(synthesize({"provider": "meins", "meins": {"endpoint": "localhost"}}, "Hallo")) == (
        b"plugin:Hallo", "audio/wav")

    write_voice_plugin(tmp_path / "plugins" / "meinestt", name="meinestt", kind="stt")
    discover(registry, tmp_path / "plugins", "stt.meinestt")
    heard = asyncio.run(transcribe({"provider": "meinestt", "language": "de", "meinestt": {}}, WAV))
    assert heard.startswith("plugin:de:")


def test_a_missing_provider_names_what_has_no_building_block(registry):
    with pytest.raises(VoiceError, match="Für die Sprachausgabe „fehlt“ gibt es keinen Baustein."):
        asyncio.run(synthesize({"provider": "fehlt"}, "Hallo"))
    with pytest.raises(VoiceError, match="Für die Spracherkennung „fehlt“ gibt es keinen Baustein."):
        asyncio.run(transcribe({"provider": "fehlt"}, WAV))


def test_a_switched_off_provider_says_that_it_is_off(registry, tmp_path, plugin_imports):
    write_voice_plugin(tmp_path / "plugins" / "meins", name="meins", kind="tts")
    discover(registry, tmp_path / "plugins", "tts.meins", enabled=False)
    with pytest.raises(VoiceError, match="ausgeschaltet"):
        asyncio.run(synthesize({"provider": "meins"}, "Hallo"))


def test_a_wrong_entry_object_is_a_reason_not_a_crash(registry, tmp_path, plugin_imports):
    folder = write_voice_plugin(tmp_path / "plugins" / "meins", name="meins", kind="tts")
    (folder / "meins_voice.py").write_text("Provider = object()\n", encoding="utf-8")
    discover(registry, tmp_path / "plugins", "tts.meins")
    with pytest.raises(VoiceError, match="stellt keine Sprachausgabe bereit"):
        asyncio.run(synthesize({"provider": "meins"}, "Hallo"))

    folder = write_voice_plugin(tmp_path / "plugins" / "meinestt", name="meinestt", kind="stt")
    (folder / "meinestt_voice.py").write_text("Provider = object()\n", encoding="utf-8")
    discover(registry, tmp_path / "plugins", "stt.meinestt")
    with pytest.raises(VoiceError, match="stellt keine Spracherkennung bereit"):
        asyncio.run(transcribe({"provider": "meinestt"}, WAV))


def test_a_raising_provider_becomes_a_voice_error_with_its_text(registry, tmp_path, plugin_imports):
    folder = write_voice_plugin(tmp_path / "plugins" / "meins", name="meins", kind="tts")
    (folder / "meins_voice.py").write_text(
        "class Provider:\n"
        "    async def synthesize(self, cfg, text):\n"
        '        raise RuntimeError("kaputt")\n', encoding="utf-8")
    discover(registry, tmp_path / "plugins", "tts.meins")
    with pytest.raises(VoiceError, match="kaputt"):
        asyncio.run(synthesize({"provider": "meins"}, "Hallo"))


def test_an_error_without_text_still_says_what_happened(registry, tmp_path, plugin_imports):
    # asyncio.TimeoutError and some network errors have no text: the user must not read an empty error
    folder = write_voice_plugin(tmp_path / "plugins" / "meins", name="meins", kind="stt")
    (folder / "meins_voice.py").write_text(
        "import asyncio\n"
        "class Provider:\n"
        "    async def hear(self, cfg, wav, language):\n"
        "        raise asyncio.TimeoutError()\n", encoding="utf-8")
    discover(registry, tmp_path / "plugins", "stt.meins")
    with pytest.raises(VoiceError) as error:
        asyncio.run(transcribe({"provider": "meins"}, WAV))
    assert str(error.value) == "TimeoutError"


# --- Normalisation of the tts and stt sections --------------------------------
def test_normalisation_keeps_a_plugin_key_and_its_fields(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"tts": {"provider": "meins", "meins": {
        "endpoint": "http://192.168.1.50", "timeout_s": 30, "nested": {"a": 1},
        "junk key": 1, "big": "x" * 501}}, "stt": {"provider": "meinestt", "meinestt": {
            "endpoint": "localhost", "secret": "abc"}}}), encoding="utf-8")
    data = Config(path).data
    assert data["tts"]["provider"] == "meins"
    assert data["tts"]["meins"] == {"endpoint": "http://192.168.1.50", "timeout_s": 30}
    assert data["stt"]["provider"] == "meinestt"
    assert data["stt"]["meinestt"] == {"endpoint": "localhost", "secret": "abc"}


def test_normalisation_turns_a_junk_provider_into_the_fallback(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"tts": {"provider": "Meins!"}, "stt": {"provider": 42}}), encoding="utf-8")
    data = Config(path).data
    assert data["tts"]["provider"] == "browser"
    assert data["stt"]["provider"] == "browser"


@pytest.mark.parametrize("kind, key", [("tts", "provider"), ("tts", "spell_numbers"), ("stt", "provider"),
                                       ("stt", "language")])
def test_a_key_of_the_section_cannot_name_a_building_block(registry, tmp_path, kind, key):
    # tts.<key> holds a block's settings: a block named "provider" would replace the provider with its settings
    folder = write_voice_plugin(tmp_path / "plugins" / "eigen", name="eigen", kind=kind)
    data = json.loads((folder / plugins.PLUGIN_FILE).read_text(encoding="utf-8"))
    (folder / plugins.PLUGIN_FILE).write_text(json.dumps({**data, "key": key}), encoding="utf-8")
    registry.discover(tmp_path / "plugins", packages=False)
    entry = next(e for e in registry.describe() if e["id"] == f"{kind}.eigen")
    assert entry["usable"] is False and f"'{key}'" in entry["problem"]
    path = tmp_path / "config.json"                    # hand-edited: the provider falls back, nothing is overwritten
    path.write_text(json.dumps({kind: {"provider": key, "language": "en", "spell_numbers": False}}), encoding="utf-8")
    section = Config(path).data[kind]
    assert section["provider"] == "browser" and section["language"] == "en" and section["spell_numbers"] is False


def test_normalisation_leaves_a_builtin_section_alone(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"tts": {"provider": "openai", "openai": {
        "base_url": "http://localhost:8880/v1", "my_custom": "stays"}}, "stt": {
            "provider": "ssh", "ssh": {"host": "user@localhost", "my_custom": "stays"}}}), encoding="utf-8")
    data = Config(path).data
    assert data["tts"]["provider"] == "openai" and data["tts"]["openai"]["my_custom"] == "stays"
    assert data["stt"]["provider"] == "ssh" and data["stt"]["ssh"]["my_custom"] == "stays"


# --- The callers keep their behaviour -----------------------------------------
class FakeRequest:
    def __init__(self, hub, body: dict | None = None):
        self.app = {web_module.HUB: hub}
        self._body = body or {}

    async def read(self) -> bytes:
        return WAV

    async def json(self) -> dict:
        return self._body


def test_the_http_routes_still_answer_as_before(registry, tmp_path, plugin_imports):
    write_voice_plugin(tmp_path / "plugins" / "meinestt", name="meinestt", kind="stt")
    discover(registry, tmp_path / "plugins", "stt.meinestt")
    cfg = Config(tmp_path / "config.json")
    cfg.update({"tts": {**cfg.get("tts"), "provider": "browser"},
                "stt": {**cfg.get("stt"), "provider": "meinestt", "meinestt": {}}})
    request = FakeRequest(SimpleNamespace(config=cfg), {"text": "Hallo"})
    response = asyncio.run(web_module.tts_test(request))
    assert response.status == 200 and json.loads(response.body)["browser"] is True
    response = asyncio.run(web_module.stt(request))
    assert json.loads(response.body)["text"].startswith("plugin:de:")


def test_hub_say_falls_back_to_the_browser_on_a_missing_provider(registry, tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        sent: list[dict] = []

        async def broadcast(message: dict) -> None:
            sent.append(message)

        hub.broadcast = broadcast
        hub.config.update({"tts": {**hub.config.get("tts"), "provider": "fehlt"}})
        await hub.say("Hallo")
        assert sent == [{"type": "say", "text": "Hallo", "display": "Hallo", "audio": None,
                         "severity": "info", "kind": "announce"}]
        await hub.stop()

    asyncio.run(scenario())
