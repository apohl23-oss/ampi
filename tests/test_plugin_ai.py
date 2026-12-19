"""AI providers as building blocks (ADR 0002): the built-ins AMPI ships, a provider from the plugin folder, and a
provider whose building block is missing, switched off or broken reaching the caller as a readable error.
"""

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from ampi import plugins
from ampi import llm
from ampi import printers
from ampi.assistant import AIError
from ampi.config import PROVIDER_KINDS, normalize_provider
from ampi.hub import Hub
from ampi.llm import ProviderError, create_provider
from ampi.llm.anthropic_api import AnthropicProvider
from ampi.llm.openai_compat import OpenAICompatProvider

# The providers that come with AMPI, in the order they register themselves
BUILT_INS = (("openai", OpenAICompatProvider), ("anthropic", AnthropicProvider))


@pytest.fixture
def registry(monkeypatch):
    """Every test works on a registry of its own holding the built-ins: create_provider looks the registry up by
    name, so what a test discovers or switches there cannot leak into the next one."""
    fresh = plugins.Registry()
    monkeypatch.setattr(plugins, "REGISTRY", fresh)
    llm.register_builtins()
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


def write_plugin(folder: Path, name: str = "beispiel", entry: str | None = None, **changes) -> Path:
    """A folder building block: plugin.json plus a small module with a usable AI provider class."""
    folder = folder / name
    folder.mkdir(parents=True, exist_ok=True)
    module = f"{name}_provider"
    manifest = {"id": f"ai.{name}", "kind": "ai", "key": name, "name": "Beispiel-KI",
                "version": "1.2.0", "api": ">=1.0,<2", "entry": entry or f"{module}:BeispielProvider",
                "description": "Ein KI-Anbieter aus dem Plugin-Ordner.", "permissions": ["network"],
                "fields": [{"key": "base_url", "label": "Basis-URL"}, {"key": "model", "label": "Modell"}]}
    manifest.update(changes)
    (folder / plugins.PLUGIN_FILE).write_text(json.dumps(manifest), encoding="utf-8")
    lines = [
        "from ampi.llm import ProviderError",
        "",
        "",
        "class BeispielProvider:",
        '    """An AI provider from this folder building block."""',
        "",
        "    def __init__(self, cfg, settings):",
        "        self.cfg = cfg",
        "        self.settings = settings",
        "",
        "    async def chat(self, system, history, user_text, tools, run_tool, images=None):",
        '        return "Antwort von Beispiel"',
        "",
        "    async def list_models(self):",
        '        return [{"id": self.cfg.get("model") or "beispiel", "name": "Beispiel"}]',
        "",
        "    async def resolve_model(self):",
        '        return self.cfg.get("model") or "beispiel"',
    ]
    (folder / f"{module}.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


def discover(registry, tmp_path: Path) -> Path:
    """Put the test's building blocks into the plugin folder and switch them on."""
    folder = tmp_path / "plugins"
    registry.discover(folder, packages=False)
    return folder


# --- The providers that come with AMPI ----------------------------------------
@pytest.mark.parametrize("kind, provider_type", BUILT_INS)
def test_every_builtin_kind_still_gets_its_provider(registry, kind, provider_type):
    provider = create_provider({"kind": kind, "model": "test"}, {"timeout_s": 5})
    assert isinstance(provider, provider_type)
    assert [plugin.manifest.id for plugin in registry.plugins("ai")] == ["ai.openai", "ai.anthropic", "ai.chatgpt_plan"]
    assert all(plugin.usable for plugin in registry.plugins("ai"))


def test_a_missing_kind_still_means_openai(registry):
    assert isinstance(create_provider({}, {}), OpenAICompatProvider)
    assert isinstance(create_provider({"kind": ""}, {}), OpenAICompatProvider)


def test_normalize_provider_keeps_builtin_kinds_as_before():
    openai = normalize_provider({"kind": "openai", "name": "Lokal", "base_url": "http://localhost:11434/v1",
                                 "effort": "none"}, set())
    assert openai["kind"] == "openai" and openai["effort"] == "none"
    claude = normalize_provider({"kind": "anthropic", "effort": "none"}, set())
    assert claude["kind"] == "anthropic" and claude["name"] == "Claude" and claude["effort"] == ""
    assert normalize_provider({"kind": "anthropic"}, set())["effort"] == "low"


def test_normalize_provider_keeps_a_plugin_kind_and_its_fields():
    provider = normalize_provider({"kind": "mein_ki", "name": "Eigene KI", "enabled": True,
                                   "base_url": "http://localhost:8000/v1", "model": "gross",
                                   "extra": "bleibt", "number": 3, "flag": True}, set())
    assert provider["kind"] == "mein_ki"
    assert provider["base_url"] == "http://localhost:8000/v1" and provider["model"] == "gross"
    assert provider["extra"] == "bleibt" and provider["number"] == 3 and provider["flag"] is True


def test_normalize_provider_leaves_the_fields_of_a_plugin_kind_their_own_type():
    # model, base_url and effort are ordinary fields of a building block: a number must not crash every save, and
    # an effort outside the built-in list is the block's own value
    provider = normalize_provider({"kind": "mein_ki", "model": 7, "base_url": True, "effort": "turbo"}, set())
    assert provider["model"] == 7 and provider["base_url"] is True and provider["effort"] == "turbo"
    assert "send_temperature" not in provider and "api_key" not in provider


def test_registering_the_built_ins_imports_no_provider_module():
    code = ("import sys, ampi.llm, ampi.plugins as p; "
            "print(p.REGISTRY.find('ai', 'openai') is not None, p.REGISTRY.find('ai', 'anthropic') is not None, "
            "'ampi.llm.openai_compat' in sys.modules, 'ampi.llm.anthropic_api' in sys.modules)")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                            cwd=Path(__file__).resolve().parent.parent)
    assert result.stdout.split() == ["True", "True", "False", "False"], result.stderr


def test_normalize_provider_keeps_the_chatgpt_plan_exactly():
    # Sign in with ChatGPT: a saved account (profile id) and a model slug, nothing of an API server
    plan = normalize_provider({"kind": "chatgpt_plan", "name": "  My plan  ", "profile": " p12ab34cd ",
                               "model": " gpt-5 ", "api_key": "sk-must-not-stay", "base_url": "http://localhost/v1",
                               "extra": "weg", "effort": "high"}, set())
    assert plan == {"id": "my-plan", "name": "My plan", "kind": "chatgpt_plan", "enabled": True,
                    "profile": "p12ab34cd", "model": "gpt-5"}
    assert set(plan) == {"id", "name", "kind", "enabled", "profile", "model"}
    blank = normalize_provider({"kind": "chatgpt_plan"}, set())
    assert blank["name"] == "ChatGPT" and blank["profile"] == "" and blank["model"] == ""
    assert normalize_provider({"kind": "chatgpt_plan", "id": "ki"}, {"ki"})["id"] == "ki-2"
    assert "chatgpt_plan" in PROVIDER_KINDS


def test_normalize_provider_turns_junk_into_the_fallback():
    provider = normalize_provider({"kind": "Not Valid!", "name": "Kaputt", "extra": "weg"}, set())
    assert provider["kind"] == "openai"
    assert "extra" not in provider
    assert normalize_provider({"kind": 42}, set())["kind"] == "openai"


# --- A provider from the plugin folder ----------------------------------------
def test_a_usable_folder_building_block_is_used(registry, plugin_imports, tmp_path):
    write_plugin(tmp_path / "plugins")
    discover(registry, tmp_path)
    registry.configure({"ai.beispiel": {"enabled": True}})
    settings = {"timeout_s": 5, "max_tokens": 100}
    provider = create_provider({"kind": "beispiel", "model": "gross"}, settings)
    assert provider.cfg["model"] == "gross" and provider.settings == settings
    assert asyncio.run(provider.chat("System", [], "Hallo", None, None)) == "Antwort von Beispiel"
    assert asyncio.run(provider.resolve_model()) == "gross"


def test_a_missing_building_block_names_the_kind(registry, tmp_path):
    discover(registry, tmp_path)
    with pytest.raises(ProviderError) as error:
        create_provider({"kind": "gibtsnicht"}, {})
    assert str(error.value) == "Für die KI-Art „gibtsnicht“ gibt es keinen Baustein."


def test_a_switched_off_building_block_says_so(registry, plugin_imports, tmp_path):
    write_plugin(tmp_path / "plugins")
    discover(registry, tmp_path)
    registry.configure({"ai.beispiel": {"enabled": False}})
    with pytest.raises(ProviderError) as error:
        create_provider({"kind": "beispiel"}, {})
    assert str(error.value) == "Der Baustein „Beispiel-KI“ ist ausgeschaltet."


def test_an_entry_that_is_no_provider_class_is_unusable(registry, plugin_imports, tmp_path):
    folder = write_plugin(tmp_path / "plugins", entry="kaputt_modul:nicht_klasse")
    (folder / "kaputt_modul.py").write_text("nicht_klasse = 'kein Anbieter'\n", encoding="utf-8")
    discover(registry, tmp_path)
    registry.configure({"ai.beispiel": {"enabled": True}})
    with pytest.raises(ProviderError) as error:
        create_provider({"kind": "beispiel"}, {})
    assert str(error.value) == "Der Baustein „Beispiel-KI“ stellt keinen KI-Anbieter bereit."


def test_code_that_raises_while_loading_becomes_a_provider_error(registry, plugin_imports, tmp_path):
    folder = write_plugin(tmp_path / "plugins", entry="kaputt_modul:Provider")
    (folder / "kaputt_modul.py").write_text("raise RuntimeError('Modul kaputt')\n", encoding="utf-8")
    discover(registry, tmp_path)
    registry.configure({"ai.beispiel": {"enabled": True}})
    with pytest.raises(ProviderError) as error:
        create_provider({"kind": "beispiel"}, {})
    assert "Modul kaputt" in str(error.value)


def test_code_that_raises_while_instantiating_becomes_a_provider_error(registry, plugin_imports, tmp_path):
    folder = write_plugin(tmp_path / "plugins", entry="kaputt_modul:Provider")
    (folder / "kaputt_modul.py").write_text(
        "class Provider:\n"
        "    def __init__(self, cfg, settings):\n"
        "        raise ValueError('Einstellungen kaputt')\n"
        "    async def chat(self, *args, **kwargs): ...\n"
        "    async def list_models(self): ...\n"
        "    async def resolve_model(self): ...\n", encoding="utf-8")
    discover(registry, tmp_path)
    registry.configure({"ai.beispiel": {"enabled": True}})
    with pytest.raises(ProviderError) as error:
        create_provider({"kind": "beispiel"}, {})
    assert str(error.value) == "Einstellungen kaputt"


# --- A provider whose building block is unusable in the fallback chain --------
def test_the_fallback_chain_skips_an_unusable_provider(registry, monkeypatch, tmp_path):
    async def fake_post(self, path, payload):
        return {"choices": [{"message": {"content": "Antwort vom Ersatz"}}]}

    monkeypatch.setattr(OpenAICompatProvider, "_post", fake_post)

    async def scenario():
        hub = Hub(tmp_path)
        ai = hub.config.data["ai"]
        ai["providers"] = [
            {"id": "fehlt", "name": "Fehlt", "kind": "gibtsnicht", "enabled": True},
            {"id": "lokal", "name": "Lokal", "kind": "openai", "base_url": "http://localhost:11434/v1",
             "model": "qwen", "enabled": True},
        ]
        hub.config.update({"ai": ai})
        hub.assistant.reset()
        return await hub.chat("Wie geht's?", speak=False)

    answer = asyncio.run(scenario())
    assert answer["ok"] is True and answer["text"] == "Antwort vom Ersatz"
    assert answer["provider"] == "Lokal"


def test_the_final_error_names_every_provider_with_its_reason(registry, tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        ai = hub.config.data["ai"]
        ai["providers"] = [
            {"id": "eins", "name": "Erster", "kind": "gibtsnicht", "enabled": True},
            {"id": "zwei", "name": "Zweiter", "kind": "auchweg", "enabled": True},
        ]
        hub.config.update({"ai": ai})
        hub.assistant.reset()
        return await hub.chat("Wie geht's?", speak=False)

    answer = asyncio.run(scenario())
    assert answer["ok"] is False
    assert "Erster: Für die KI-Art „gibtsnicht“ gibt es keinen Baustein." in answer["text"]
    assert "Zweiter: Für die KI-Art „auchweg“ gibt es keinen Baustein." in answer["text"]


def test_the_test_button_and_the_print_report_name_a_missing_building_block(registry, tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        ai = hub.config.data["ai"]
        ai["providers"] = [{"id": "fehlt", "name": "Fehlt", "kind": "gibtsnicht", "enabled": True}]
        hub.config.update({"ai": ai})
        hub.assistant.reset()
        errors = []
        for call in (hub.assistant.test("fehlt"), hub.assistant.analyze("Prüfe", "Bericht")):
            with pytest.raises(AIError) as error:
                await call
            errors.append(str(error.value))
        return errors

    tested, analyzed = asyncio.run(scenario())
    assert "„gibtsnicht“ gibt es keinen Baustein" in tested           # POST /api/ai/test answers 502, not 500
    assert analyzed == "Fehlt: Für die KI-Art „gibtsnicht“ gibt es keinen Baustein."


def test_a_switched_off_builtin_kind_says_so_and_the_chain_goes_on(registry, monkeypatch, tmp_path):
    async def fake_post(self, path, payload):
        return {"choices": [{"message": {"content": "Antwort vom Ersatz"}}]}

    monkeypatch.setattr(OpenAICompatProvider, "_post", fake_post)
    registry.configure({"ai.anthropic": {"enabled": False}})
    with pytest.raises(ProviderError, match="ausgeschaltet"):
        create_provider({"kind": "anthropic", "name": "Claude"}, {})

    async def scenario():
        hub = Hub(tmp_path)
        ai = hub.config.data["ai"]
        ai["providers"] = [
            {"id": "claude", "name": "Claude", "kind": "anthropic", "enabled": True},
            {"id": "lokal", "name": "Lokal", "kind": "openai", "base_url": "http://localhost:11434/v1",
             "model": "qwen", "enabled": True},
        ]
        hub.config.update({"ai": ai})
        hub.assistant.reset()
        return await hub.chat("Wie geht's?", speak=False), hub.config.get("ai")["providers"][0]["kind"]

    answer, kind = asyncio.run(scenario())
    assert answer["ok"] is True and answer["provider"] == "Lokal"
    assert kind == "anthropic"                                       # the setting is never rewritten
