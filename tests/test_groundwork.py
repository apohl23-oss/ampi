"""The shared groundwork for more building block kinds (ADR 0002): the kinds, reserved field keys, resolve(), the
config helpers, and the hub following a switch or a rescan."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

from ampi import config, plugins, printers
from ampi.config import keep_plugin_fields, plugin_key, printer_type
from ampi.hub import Hub
from ampi.plugins import (KINDS, RESERVED_FIELD_KEYS, SECRET_FIELD_KEYS, Manifest, PluginError, Registry)


def manifest_data(**changes) -> dict:
    """A valid manifest; a value None removes the key, anything else replaces it."""
    data = {
        "id": "printer.beispiel",
        "kind": "printer",
        "key": "beispiel",
        "name": "Beispiel",
        "version": "1.0.0",
        "api": ">=1.0,<2",
        "entry": "beispiel_driver:Beispiel",
    }
    for name, value in changes.items():
        if value is None:
            data.pop(name, None)
        else:
            data[name] = value
    return data


@pytest.fixture
def imported_plugins(monkeypatch):
    """A plugin import stays inside the test: the sys.path entry and the module are gone afterwards."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    known = set(sys.modules)
    yield
    for module_name in set(sys.modules) - known:
        sys.modules.pop(module_name, None)


def make_plugin(folder: Path, name: str, kind: str, key: str | None = None) -> Path:
    """A plugin folder whose module writes a marker file as soon as it is imported."""
    directory = folder / name
    directory.mkdir(parents=True)
    module_name = f"{name.replace('-', '_')}_driver"
    marker = directory / "imported"
    (directory / f"{module_name}.py").write_text(
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('importiert', encoding='utf-8')\n"
        "\n"
        "class Beispiel:\n"
        "    pass\n",
        encoding="utf-8",
    )
    data = manifest_data(id=f"{kind}.{name}", kind=kind, key=key or name, entry=f"{module_name}:Beispiel")
    (directory / plugins.PLUGIN_FILE).write_text(json.dumps(data), encoding="utf-8")
    return directory


def test_the_kinds_are_the_contract():
    assert KINDS == ("printer", "ai", "notify", "tts", "stt", "vision", "extension")


def test_the_reserved_keys_are_the_contract():
    assert plugins.CAMERA_LOGIN_KEYS == ("camera_user", "camera_password")
    assert RESERVED_FIELD_KEYS == {
        "printer": (*plugins.GENERIC_PRINTER_KEYS, "camera_user", "camera_password"),
        "ai": ("id", "name", "kind", "enabled"),
        "notify": ("id", "name", "url", "enabled", "format", "events", "secret"),
        "tts": (),
        "stt": (),
        "vision": (),
        "extension": (),
    }
    assert SECRET_FIELD_KEYS == ("access_code", "api_key", "password", "secret")
    assert set(SECRET_FIELD_KEYS) <= config.SECRET_KEYS


def test_the_reserved_building_block_keys_are_the_contract():
    # tts, stt and vision keep a block's settings under its key in their own section, next to their own settings
    assert plugins.RESERVED_KEYS == {
        "tts": ("provider", "spell_numbers", "browser_voice"),
        "stt": ("provider", "language"),
        "vision": ("enabled", "backend", "interval_s", "obico_url", "obico_token", "frame_url", "sensitivity",
                   "action"),
    }
    for kind, keys in plugins.RESERVED_KEYS.items():
        section = config.DEFAULTS[kind]
        assert set(keys) == {key for key, value in section.items() if not isinstance(value, dict)}, kind


@pytest.mark.parametrize("kind, reserved", [
    ("printer", "host"),
    ("printer", "camera_url"),
    ("ai", "id"),
    ("ai", "name"),
    ("ai", "kind"),
    ("ai", "enabled"),
    ("notify", "url"),
    ("notify", "format"),
    ("notify", "events"),
])
def test_a_field_may_not_use_a_reserved_key_of_its_kind(kind, reserved):
    key = "ai" if kind == "printer" else "beispiel"
    data = manifest_data(id=f"{kind}.beispiel", kind=kind, key=key,
                         fields=[{"key": reserved, "label": "Reserviert"}])
    with pytest.raises(PluginError) as error:
        Manifest.from_dict(data)
    assert reserved in str(error.value)          # the message names the key
    assert "AMPI manages" in str(error.value)


def test_fields_are_allowed_for_every_kind():
    for kind in KINDS:
        key = "ai" if kind == "printer" else "beispiel"
        data = manifest_data(id=f"{kind}.beispiel", kind=kind, key=key,
                             fields=[{"key": "model", "label": "Modell"},
                                     {"key": "nozzle_mm", "label": "Düse", "type": "num", "default": 0.4}])
        if kind == "extension":        # an extension has no fields in this stage (ADR 0011)
            with pytest.raises(PluginError):
                Manifest.from_dict(data)
            continue
        manifest = Manifest.from_dict(data)
        assert manifest.kind == kind
        assert [item.key for item in manifest.fields] == ["model", "nozzle_mm"]


@pytest.mark.parametrize("kind", ["tts", "stt", "vision"])
def test_a_kind_without_reserved_keys_may_use_any_field_key(kind):
    data = manifest_data(id=f"{kind}.beispiel", kind=kind, key="beispiel",
                         fields=[{"key": "id", "label": "Kennung"}, {"key": "name", "label": "Name"}])
    manifest = Manifest.from_dict(data)
    assert [item.key for item in manifest.fields] == ["id", "name"]


def test_a_secret_field_may_use_every_secret_key():
    for key in SECRET_FIELD_KEYS:
        data = manifest_data(fields=[{"key": key, "label": "Geheim", "type": "secret"}])
        assert Manifest.from_dict(data).fields[0].key == key


def test_resolve_without_an_owner_raises_the_given_message():
    registry = Registry()
    with pytest.raises(PluginError) as error:
        registry.resolve("printer", "niemand", "Kein Baustein für „niemand“.")
    assert str(error.value) == "Kein Baustein für „niemand“."


def test_resolve_returns_the_loaded_entry_object(tmp_path, imported_plugins):
    folder = tmp_path / "plugins"
    make_plugin(folder, "beispiel", "printer")
    registry = Registry()
    registry.discover(folder, packages=False)
    registry.configure({"printer.beispiel": {"enabled": True}})
    driver = registry.resolve("printer", "beispiel", "fehlt")
    assert driver.__name__ == "Beispiel"
    assert registry.resolve("printer", "beispiel", "fehlt") is driver       # imported once


def test_resolve_passes_the_error_of_a_switched_off_plugin_through(tmp_path, imported_plugins):
    folder = tmp_path / "plugins"
    make_plugin(folder, "beispiel", "printer")
    registry = Registry()
    registry.discover(folder, packages=False)
    registry.configure({})
    with pytest.raises(PluginError) as error:
        registry.resolve("printer", "beispiel", "wird nicht verwendet")
    assert "ausgeschaltet" in str(error.value)


def test_resolve_finds_the_owner_in_the_right_kind(tmp_path, imported_plugins):
    folder = tmp_path / "plugins"
    make_plugin(folder, "beispiel", "printer")
    make_plugin(folder, "beispiel-ai", "ai", key="beispiel")
    registry = Registry()
    registry.discover(folder, packages=False)
    registry.configure({"printer.beispiel": {"enabled": True}, "ai.beispiel-ai": {"enabled": True}})
    ai = registry.resolve("ai", "beispiel", "fehlt")
    with pytest.raises(PluginError, match="Kein AI-Baustein"):
        registry.resolve("notify", "beispiel", "Kein AI-Baustein")
    assert ai.__name__ == "Beispiel"


def test_a_failed_import_is_not_tried_again_until_the_next_search(tmp_path, imported_plugins):
    # Parts of AMPI ask often (the printer card for its image check): a broken module must not run every time
    folder = tmp_path / "plugins"
    directory = make_plugin(folder, "kaputt", "vision")
    (directory / "kaputt_driver.py").write_text(
        "from pathlib import Path\n"
        f"tries = Path({str(directory / 'tries')!r})\n"
        "tries.write_text(tries.read_text() + 'x' if tries.exists() else 'x')\n"
        "raise RuntimeError('kaputt')\n", encoding="utf-8")
    registry = Registry()
    registry.discover(folder, packages=False)
    registry.configure({"vision.kaputt": {"enabled": True}})
    for _ in range(3):
        with pytest.raises(PluginError, match="konnte nicht geladen werden: kaputt"):
            registry.resolve("vision", "kaputt", "fehlt")
    assert (directory / "tries").read_text() == "x"
    registry.configure({"vision.kaputt": {"enabled": False}})
    with pytest.raises(PluginError, match="ausgeschaltet"):         # switching off still says so
        registry.resolve("vision", "kaputt", "fehlt")
    registry.discover(folder, packages=False)                       # a new search tries again
    registry.configure({"vision.kaputt": {"enabled": True}})
    with pytest.raises(PluginError):
        registry.resolve("vision", "kaputt", "fehlt")
    assert (directory / "tries").read_text() == "xx"


@pytest.mark.parametrize("value, fallback", [
    ("moonraker", "moonraker"),
    ("bambu", "bambu"),
    ("flashforge", "flashforge"),
    ("beispiel-drucker", "beispiel-drucker"),
    ("a", "moonraker"),                      # one character is no key
    ("Beispiel", "moonraker"),
    ("beispiel key", "moonraker"),
    ("hotend!", "moonraker"),
    ("", "moonraker"),
    (None, "moonraker"),
    (7, "moonraker"),
    ({"a": 1}, "moonraker"),
])
def test_plugin_key_keeps_built_ins_and_valid_keys(value, fallback):
    assert plugin_key(value, config.BUILT_IN_TYPES, "moonraker") == fallback


def test_plugin_key_uses_its_own_fallback_and_returns_a_str():
    assert plugin_key("openai", ("openai", "anthropic"), "openai") == "openai"
    assert plugin_key("anthropic", ("openai", "anthropic"), "openai") == "anthropic"
    assert plugin_key("meins", ("openai", "anthropic"), "openai") == "meins"
    assert plugin_key("Meins", ("openai", "anthropic"), "openai") == "openai"
    assert plugin_key(42, ("openai", "anthropic"), "openai") == "openai"


def test_printer_type_is_plugin_key_with_the_printer_defaults():
    for value in ("moonraker", "bambu", "beispiel", "Beispiel", None, 7, {"a": 1}):
        assert printer_type(value) == plugin_key(value, config.BUILT_IN_TYPES, "moonraker")


def test_keep_plugin_fields_copies_plain_values_only():
    out = {"id": "eins", "name": "Beispiel"}
    raw = {
        "id": "zwei",                          # already in out: out wins
        "host": "192.168.1.50",               # not reserved here, so it is copied
        "model": "a1",
        "nozzle_mm": 0.4,
        "heads": 2,
        "enclosed": True,
        "hotend": "hardened steel",
        "nested": {"a": 1},
        "list": [1, 2],
        "nothing": None,
        "Bad Key": "text",
        "hotend!": "text",
        "3d": "text",
        "lang": "x" * 501,
    }
    returned = keep_plugin_fields(raw, out)
    assert returned is out
    assert out["id"] == "eins" and out["name"] == "Beispiel"
    assert out["host"] == "192.168.1.50"
    assert out["model"] == "a1" and out["nozzle_mm"] == 0.4 and out["heads"] == 2
    assert out["enclosed"] is True and out["hotend"] == "hardened steel"
    assert not {"nested", "list", "nothing", "Bad Key", "hotend!", "3d", "lang"} & set(out)
    assert keep_plugin_fields({"lang": "x" * 500}, {})["lang"] == "x" * 500


def test_keep_plugin_fields_skips_reserved_and_stops_at_thirty():
    out = keep_plugin_fields({"secret": "x", "api_key": "y", "model": "a1"}, {},
                             reserved=("secret", "api_key"))
    assert out == {"model": "a1"}
    kept = keep_plugin_fields({f"feld_{i}": i for i in range(40)}, {})
    assert len(kept) == config.MAX_PLUGIN_FIELDS == 30
    assert list(kept) == [f"feld_{i}" for i in range(30)]


def test_normalize_printer_keeps_the_plugin_fields_as_before():
    stored = config.normalize_printer({"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50",
                                       "access_code": "12345678", "model": "a1", "nozzle_mm": 0.4,
                                       "heads": 2, "enclosed": True, "hotend": "hardened steel"}, set())
    assert stored["type"] == "beispiel" and stored["host"] == "192.168.1.50"
    assert stored["access_code"] == "12345678" and stored["model"] == "a1"
    assert stored["nozzle_mm"] == 0.4 and stored["heads"] == 2 and stored["enclosed"] is True
    assert stored["hotend"] == "hardened steel"
    kept = config.normalize_printer({"type": "beispiel", **{f"feld_{i}": i for i in range(40)}}, set())
    assert len(kept) == len(plugins.GENERIC_PRINTER_KEYS) + 30


# --- The hub follows a switch or a rescan ----------------------------------------
@pytest.fixture
def registry(monkeypatch):
    """A registry of the test's own holding only the built-in printers, as in test_plugin_printers.py."""
    fresh = Registry()
    monkeypatch.setattr(plugins, "REGISTRY", fresh)
    printers.register_builtins()
    return fresh


def watch_hub(hub: Hub) -> tuple[list, list]:
    """Records what the hub sends to the browsers and every AI check it starts, without a browser or a network."""
    sent: list[dict] = []
    probes: list[bool] = []

    async def broadcast(message: dict) -> None:
        sent.append(message)

    async def probe_ai() -> None:
        probes.append(True)

    hub.broadcast = broadcast
    hub.probe_ai = probe_ai
    return sent, probes


@pytest.mark.parametrize("change", ["switch", "rescan"])
def test_a_switch_or_a_rescan_resets_the_ai_and_tells_the_browsers(tmp_path, registry, change):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.update({"tts": {**hub.config.get("tts"), "provider": "openai"}})
        sent, probes = watch_hub(hub)
        hub.assistant._providers = {"alt": object()}         # built before the change
        if change == "switch":
            await hub.set_plugin_enabled("printer.demo", False)
        else:
            await hub.rescan_plugins()
        await asyncio.sleep(0)                                # the AI check runs as a task of its own
        assert hub.assistant._providers == {}
        assert [message["type"] for message in sent] == ["printers", "extensions", "client"]
        assert sent[1] == {"type": "extensions", "extensions": []}   # after the printers, before the client
        assert sent[2] == {"type": "client", "client": hub.client_config()}
        assert sent[2]["client"]["tts_provider"] == "openai"
        assert probes == [True]
        await hub.stop()

    asyncio.run(scenario())
