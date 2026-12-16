"""The plugin registry: manifest checks, API ranges, discovery without imports, switch state and problems."""

import json
import logging
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ampi import plugins
from ampi.plugins import (API_VERSION, FIELD_KEY_PATTERN, ID_PATTERN, KEY_PATTERN, Manifest, PluginError, Registry,
                          api_compatible, parse_api)


def manifest_data(**changes) -> dict:
    """A valid printer manifest; a change with None drops that key, anything else replaces it."""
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


def write_manifest(directory: Path, data: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / plugins.PLUGIN_FILE
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def make_plugin(folder: Path, name: str = "beispiel", **changes) -> tuple[Path, Path]:
    """A plugin folder whose module writes a marker file as soon as it is imported."""
    directory = folder / name
    directory.mkdir(parents=True)
    module_name = f"{name.replace('-', '_')}_driver"
    changes.setdefault("id", f"printer.{name}")
    changes.setdefault("key", name)
    changes.setdefault("entry", f"{module_name}:Beispiel")
    marker = directory / "imported"
    (directory / f"{module_name}.py").write_text(
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('imported', encoding='utf-8')\n"
        "\n"
        "class Beispiel:\n"
        "    pass\n",
        encoding="utf-8",
    )
    write_manifest(directory, manifest_data(**changes))
    return directory, marker


@pytest.fixture
def imported_plugins(monkeypatch):
    """Keep a plugin import inside its test: the added sys.path entry and the module go away afterwards."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    known = set(sys.modules)
    yield
    for module_name in set(sys.modules) - known:
        sys.modules.pop(module_name, None)


def test_valid_manifest_and_round_trip():
    data = manifest_data(
        description="Ein Beispiel für einen Druckertreiber.",
        author="Beispiel GmbH",
        homepage="https://example.org/ampi/beispiel",
        permissions=["network", "files"],
        fields=[
            {"key": "serial", "label": "Seriennummer", "hint": "Steht auf dem Typenschild."},
            {"key": "model", "label": "Modell", "type": "select",
             "options": [["a1", "A1"], ["p1", "P1"]], "default": "a1"},
            {"key": "access_code", "label": "Zugangscode", "type": "secret"},
            {"key": "nozzle_mm", "label": "Düse", "type": "num", "default": 0.4},
            {"key": "enclosed", "label": "Gehäuse", "type": "bool", "default": True},
        ],
    )
    manifest = Manifest.from_dict(data)
    assert manifest.id == "printer.beispiel" and manifest.kind == "printer" and manifest.key == "beispiel"
    assert manifest.api == ">=1.0,<2" and manifest.entry == "beispiel_driver:Beispiel"
    assert manifest.permissions == ("network", "files") and not manifest.builtin
    assert [item.key for item in manifest.fields] == ["serial", "model", "access_code", "nozzle_mm", "enclosed"]
    assert manifest.fields[1].options == (("a1", "A1"), ("p1", "P1"))
    assert manifest.fields[3].default == 0.4 and manifest.fields[4].default is True
    plain = manifest.to_dict()
    assert plain["fields"][1]["options"] == [["a1", "A1"], ["p1", "P1"]]      # JSON lists, not tuples
    assert json.loads(json.dumps(plain)) == plain
    assert Manifest.from_dict(plain).to_dict() == plain
    assert Manifest.from_dict(data, builtin=True).builtin


@pytest.mark.parametrize("changes, needle", [
    ({"id": None}, "id"),
    ({"id": ""}, "id"),
    ({"id": "Printer.Beispiel"}, "id"),
    ({"kind": "camera"}, "kind"),
    ({"key": None}, "key"),
    ({"key": "Beispiel"}, "key"),
    ({"name": ""}, "name"),
    ({"name": "x" * 61}, "name"),
    ({"version": None}, "version"),
    ({"api": None}, "api"),
    ({"api": "1.0"}, "api"),
    ({"entry": "beispiel_driver"}, "entry"),
    ({"entry": "a:b:c"}, "entry"),
    ({"entry": "1beispiel:Beispiel"}, "entry"),
    ({"entry": "beispiel:kein-bezeichner"}, "entry"),
    ({"description": "x" * 501}, "description"),
    ({"author": 42}, "author"),
], ids=["no-id", "empty-id", "bad-id", "bad-kind", "no-key", "bad-key", "empty-name", "long-name",
        "no-version", "no-api", "bad-api", "entry-no-colon", "entry-two-colons", "entry-bad-module",
        "entry-bad-attribute", "long-description", "bad-author"])
def test_manifest_rejects_bad_fields(changes, needle):
    with pytest.raises(PluginError) as error:
        Manifest.from_dict(manifest_data(**changes))
    assert needle in str(error.value)


@pytest.mark.parametrize("changes, needle", [
    ({"permissions": "admin"}, "permissions"),
    ({"permissions": ["Admin"]}, "permissions"),
    ({"permissions": [f"p{i}" for i in range(11)]}, "permissions"),
    ({"permissions": ["ok", 3]}, "permissions"),
    ({"fields": {}}, "fields"),
    ({"fields": [{"key": f"feld_{i}", "label": f"Feld {i}"} for i in range(21)]}, "fields"),
    ({"fields": ["serial"]}, "fields"),
    ({"fields": [{"key": "Serial", "label": "Seriennummer"}]}, "key"),
    ({"fields": [{"key": "host", "label": "Host"}]}, "host"),
    ({"fields": [{"key": "serial"}]}, "label"),
    ({"fields": [{"key": "serial", "label": "Seriennummer", "type": "date"}]}, "type"),
    ({"fields": [{"key": "model", "label": "Modell", "type": "select"}]}, "options"),
    ({"fields": [{"key": "serial", "label": "Seriennummer", "options": [["a", "A"]]}]}, "options"),
    ({"fields": [{"key": "model", "label": "Modell", "type": "select", "options": ["a"]}]}, "options"),
    ({"fields": [{"key": "serial", "label": "Seriennummer", "default": []}]}, "default"),
    ({"fields": [{"key": "serial", "label": "Seriennummer", "hint": 3}]}, "hint"),
    ({"fields": [{"key": "token", "label": "Token", "type": "secret"}]}, "key"),
    ({"fields": [{"key": "serial", "label": "Seriennummer"}, {"key": "serial", "label": "Nochmal"}]}, "serial"),
], ids=["permissions-not-list", "permission-uppercase", "too-many-permissions", "permission-not-text",
        "fields-not-list", "too-many-fields", "field-not-object", "field-key-uppercase", "field-key-generic",
        "field-label-missing", "field-type-unknown", "select-without-options", "options-on-text",
        "broken-option", "default-not-json", "hint-not-text", "secret-with-other-key", "duplicate-field-key"])
def test_manifest_rejects_bad_fields_and_entries(changes, needle):
    with pytest.raises(PluginError) as error:
        Manifest.from_dict(manifest_data(**changes))
    assert needle in str(error.value)


def test_manifest_rejects_a_non_object():
    with pytest.raises(PluginError, match="plugin.json"):
        Manifest.from_dict([])


def test_api_ranges():
    assert parse_api(">=1.0,<2") == [(">=", (1, 0)), ("<", (2, 0))]
    assert parse_api(" == 2 ") == [("==", (2, 0))]
    assert api_compatible(">=1.0,<2") and api_compatible("==1.1") and api_compatible(">1.0")
    assert api_compatible("<=1.1") and not api_compatible("==1.0") and not api_compatible("<=1")  # 1.1 > 1.0
    assert not api_compatible(">=2") and not api_compatible(">1.1") and not api_compatible("garbage")
    assert not api_compatible("") and not api_compatible(">=1.0,")
    assert api_compatible(">=1.0", (1, 3)) and not api_compatible(">=1.3", (1, 1))
    for bad in ("", "garbage", "1.0", ">=1.0.2", ">=1.0,", "~1.0", ">=x"):
        with pytest.raises(PluginError):
            parse_api(bad)


def test_patterns_are_the_contract():
    assert re.fullmatch(ID_PATTERN, "printer.moonraker") and not re.fullmatch(ID_PATTERN, "Printer.Moonraker")
    assert re.fullmatch(KEY_PATTERN, "moonraker") and not re.fullmatch(KEY_PATTERN, "Moonraker")
    assert re.fullmatch(FIELD_KEY_PATTERN, "access_code") and not re.fullmatch(FIELD_KEY_PATTERN, "Access-Code")
    assert API_VERSION == (1, 1)


def builtin_manifest(**changes) -> Manifest:
    changes.setdefault("id", "printer.builtin")
    changes.setdefault("key", "builtin")
    changes.setdefault("name", "Mondrakete")
    return Manifest.from_dict(manifest_data(**changes), builtin=True)


def test_discovery_reads_manifests_without_importing_code(tmp_path, imported_plugins):
    folder = tmp_path / "plugins"
    directory, marker = make_plugin(folder)
    registry = Registry()
    registry.discover(folder, packages=False)
    registry.configure(None)
    plugin = registry.get("printer.beispiel")
    assert plugin is not None and plugin.source == "folder" and plugin.location == str(directory)
    assert plugin.enabled is False and plugin.problem == "" and plugin.usable is False
    assert not marker.exists()
    registry.configure({"printer.beispiel": {"enabled": True}})
    assert not marker.exists()                 # switching on alone still runs no code
    driver = plugin.load()
    assert marker.exists() and driver.__name__ == "Beispiel"
    assert plugin.load() is driver             # imported once


def test_load_refuses_a_switched_off_plugin(tmp_path, imported_plugins):
    folder = tmp_path / "plugins"
    _, marker = make_plugin(folder)
    registry = Registry()
    registry.discover(folder, packages=False)
    registry.configure(None)
    with pytest.raises(PluginError, match="ist ausgeschaltet"):
        registry.get("printer.beispiel").load()
    assert not marker.exists()


def test_load_reports_a_broken_entry(tmp_path, imported_plugins):
    folder = tmp_path / "plugins"
    write_manifest(folder / "kaputt", manifest_data(id="printer.kaputt", key="kaputt", name="Kaputt",
                                                    entry="gibt_es_nicht:Treiber"))
    registry = Registry()
    registry.discover(folder, packages=False)
    registry.configure({"printer.kaputt": {"enabled": True}})
    plugin = registry.get("printer.kaputt")
    assert plugin.usable is True                # the manifest is fine, only the code is missing
    with pytest.raises(PluginError) as error:
        plugin.load()
    assert "konnte nicht geladen werden" in str(error.value)
    assert "Kaputt" in str(error.value) and "gibt_es_nicht" in str(error.value)



def test_plugins_from_outside_start_switched_off(tmp_path, imported_plugins):
    folder = tmp_path / "plugins"
    make_plugin(folder)
    registry = Registry()
    registry.discover(folder, packages=False)
    registry.configure({})
    plugin = registry.get("printer.beispiel")
    assert plugin.enabled is False and plugin.usable is False and plugin.problem == ""
    registry.configure({"printer.beispiel": {"enabled": True}})
    assert plugin.enabled is True and plugin.usable is True
    registry.configure({"unbekannt": {"enabled": True}, "printer.beispiel": {"enabled": "ja"}})
    assert plugin.enabled is False              # only a real boolean switches a plugin


def test_builtins_start_enabled_and_can_be_switched_off():
    registry = Registry()
    registry.register_builtin(builtin_manifest())
    registry.configure(None)
    plugin = registry.get("printer.builtin")
    assert plugin.source == "builtin" and plugin.enabled is True and plugin.usable is True
    assert plugin.problem == "" and plugin.location == ""
    registry.configure({"printer.builtin": {"enabled": False}})
    assert plugin.enabled is False and plugin.usable is False and plugin.problem == ""


def test_incompatible_api_range_is_a_problem_and_blocks_load(tmp_path, imported_plugins):
    folder = tmp_path / "plugins"
    _, marker = make_plugin(folder, api=">=2")
    registry = Registry()
    registry.discover(folder, packages=False)
    registry.configure({"printer.beispiel": {"enabled": True}})
    plugin = registry.get("printer.beispiel")
    assert plugin.problem == "Geschrieben für die AMPI-Plugin-API >=2; dieses AMPI hat 1.1."
    assert plugin.usable is False
    with pytest.raises(PluginError, match="kann nicht verwendet werden"):
        plugin.load()
    assert not marker.exists()


def test_key_conflict_with_a_builtin(tmp_path):
    folder = tmp_path / "plugins"
    make_plugin(folder, key="beispiel")
    registry = Registry()
    registry.register_builtin(builtin_manifest(key="beispiel"))
    registry.discover(folder, packages=False)
    registry.configure({"printer.beispiel": {"enabled": True}})
    later = registry.get("printer.beispiel")
    assert later.problem == "Der Schlüssel „beispiel“ wird bereits von Mondrakete verwendet."
    assert later.usable is False
    assert registry.find("printer", "beispiel") is registry.get("printer.builtin")
    assert registry.find("printer", "unbekannt") is None
    described = {entry["id"]: entry for entry in registry.describe()}
    assert described["printer.beispiel"]["problem"] == later.problem


def test_invalid_manifest_with_an_id_stays_listed(tmp_path, caplog):
    folder = tmp_path / "plugins"
    write_manifest(folder / "kaputt", {"id": "printer.kaputt", "kind": "printer", "key": "kaputt"})
    write_manifest(folder / "ohne-id", {"kind": "printer", "key": "ohne"})
    (folder / "kein-json").mkdir()
    (folder / "kein-json" / plugins.PLUGIN_FILE).write_text("{", encoding="utf-8")
    registry = Registry()
    with caplog.at_level(logging.WARNING, logger="ampi.plugins"):
        registry.discover(folder, packages=False)
    broken = registry.get("printer.kaputt")
    assert broken is not None and broken.source == "folder"
    assert broken.manifest.id == "printer.kaputt" and broken.manifest.name == "printer.kaputt"
    assert "name" in broken.problem and broken.enabled is False and broken.usable is False
    assert len(registry.plugins()) == 1
    assert "skipped a plugin" in caplog.text
    problem = broken.problem
    registry.configure({"printer.kaputt": {"enabled": True}})
    assert broken.problem == problem and broken.usable is False


def test_discovery_forgets_a_plugin_that_is_gone(tmp_path):
    folder = tmp_path / "plugins"
    make_plugin(folder)
    registry = Registry()
    registry.register_builtin(builtin_manifest())
    registry.discover(folder, packages=False)
    registry.configure(None)
    assert registry.get("printer.beispiel") is not None
    (folder / "beispiel" / plugins.PLUGIN_FILE).unlink()
    registry.discover(folder, packages=False)
    registry.configure(None)
    assert registry.get("printer.beispiel") is None
    assert registry.get("printer.builtin").enabled is True


def test_plugins_come_builtins_first_then_folders_by_name(tmp_path):
    folder = tmp_path / "plugins"
    make_plugin(folder, "zweit")
    make_plugin(folder, "erst")
    registry = Registry()
    registry.register_builtin(builtin_manifest())
    registry.discover(folder, packages=False)
    assert [plugin.manifest.id for plugin in registry.plugins()] == [
        "printer.builtin", "printer.erst", "printer.zweit"]
    assert [plugin.manifest.key for plugin in registry.plugins("printer")] == [
        "builtin", "erst", "zweit"]
    assert registry.plugins("kalibrierung") == []
    assert registry.get("printer.nichts") is None


class FakePackageFile:
    """A file of a distribution: discovery needs only its name and its text, never a real install."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def __str__(self) -> str:
        return str(self.path)

    def read_text(self, encoding: str = "utf-8") -> str:
        return self.path.read_text(encoding=encoding)


class FakeDistribution:
    """A distribution as importlib.metadata describes it, without installing anything."""

    def __init__(self, distribution_name: str, version: str, entry_points=(), files=()) -> None:
        self.metadata = {"Name": distribution_name}
        self.version = version
        self.entry_points = [SimpleNamespace(group=group, name=entry, value="beispiel:Beispiel")
                             for group, entry in entry_points]
        self.files = list(files)


def test_package_discovery_reads_plugin_json_from_the_distribution(tmp_path, monkeypatch):
    directory = tmp_path / "site-packages" / "beispiel"
    write_manifest(directory, manifest_data(id="printer.paket", key="paket", name="Paket"))
    other_directory = tmp_path / "site-packages" / "anderes"
    write_manifest(other_directory, manifest_data(id="printer.anderes", key="anderes"))
    package = FakeDistribution("ampi-beispiel", "1.2.3", [("ampi.plugins", "beispiel")],
                               [FakePackageFile(directory / plugins.PLUGIN_FILE)])
    unrelated = FakeDistribution("ampi-anderes", "0.1.0", [("anderer.group", "anderes")],
                                 [FakePackageFile(other_directory / plugins.PLUGIN_FILE)])
    without_manifest = FakeDistribution("ampi-leer", "2.0", [("ampi.plugins", "leer")], [])
    monkeypatch.setattr(plugins.importlib.metadata, "distributions",
                        lambda: [unrelated, without_manifest, package])
    registry = Registry()
    registry.discover(None)
    plugin = registry.get("printer.paket")
    assert plugin is not None and plugin.source == "package" and plugin.location == "ampi-beispiel 1.2.3"
    assert plugin.enabled is False and plugin.usable is False
    assert registry.get("printer.anderes") is None
    registry.configure({"printer.paket": {"enabled": True}})
    assert plugin.usable is True


def test_package_discovery_can_be_left_out(tmp_path, monkeypatch):
    directory = tmp_path / "site-packages" / "beispiel"
    write_manifest(directory, manifest_data(id="printer.paket", key="paket"))
    package = FakeDistribution("ampi-beispiel", "1.2.3", [("ampi.plugins", "beispiel")],
                               [FakePackageFile(directory / plugins.PLUGIN_FILE)])
    monkeypatch.setattr(plugins.importlib.metadata, "distributions", lambda: [package])
    registry = Registry()
    registry.discover(None, packages=False)
    assert registry.plugins() == []


def test_describe_is_json_ready_and_says_where_each_plugin_comes_from(tmp_path, monkeypatch, imported_plugins):
    folder = tmp_path / "plugins"
    directory, _ = make_plugin(folder, description="Ein Beispiel.", permissions=["network"],
                               fields=[{"key": "model", "label": "Modell", "type": "select",
                                        "options": [["a1", "A1"]], "default": "a1"}])
    registry = Registry()
    registry.register_builtin(builtin_manifest())
    registry.discover(folder, packages=False)
    registry.configure({"printer.beispiel": {"enabled": True}})
    monkeypatch.setattr(plugins, "tr_marked", lambda text, **params: f"[{text}]")
    described = registry.describe()
    assert json.loads(json.dumps(described)) == described
    assert [entry["id"] for entry in described] == ["printer.builtin", "printer.beispiel"]
    builtin, folder_entry = described
    assert builtin["source"] == "builtin" and builtin["location"] == "" and builtin["enabled"] is True
    assert builtin["usable"] is True and builtin["problem"] == "" and builtin["name"] == "[Mondrakete]"
    assert folder_entry["source"] == "folder" and folder_entry["location"] == str(directory)
    assert folder_entry["enabled"] is True and folder_entry["usable"] is True
    assert folder_entry["problem"] == "" and folder_entry["permissions"] == ["network"]
    assert folder_entry["fields"][0]["options"] == [["a1", "A1"]]
    assert {"source", "location", "enabled", "usable", "problem"} <= set(folder_entry)


# --- Findings of the review of part A ------------------------------------------------------------------------------
def test_a_broken_manifest_never_takes_a_working_plugins_type(tmp_path, imported_plugins):
    folder = tmp_path / "plugins"
    write_manifest(folder / "a-alt", {"id": "printer.alt", "kind": "printer", "key": "mytype"})
    make_plugin(folder, "b-neu", id="printer.neu", key="mytype")
    registry = Registry()
    registry.discover(folder, packages=False)
    assert registry.find("printer", "mytype").manifest.id == "printer.neu"        # also before configure()
    registry.configure({"printer.neu": {"enabled": True}})
    owner = registry.find("printer", "mytype")
    assert owner.manifest.id == "printer.neu" and owner.usable
    assert registry.get("printer.alt").problem.startswith("Das Manifest ist ungültig: ")


def test_find_names_the_owner_whether_switched_on_or_not(tmp_path):
    folder = tmp_path / "plugins"
    make_plugin(folder, "eins")
    registry = Registry()
    registry.discover(folder, packages=False)
    registry.configure({})
    owner = registry.find("printer", "eins")
    assert owner is not None and owner.manifest.id == "printer.eins" and owner.enabled is False
    assert registry.find("printer", "niemand") is None and registry.find("printer", "") is None


def test_a_loaded_plugin_switched_off_again_refuses_to_load(tmp_path, imported_plugins):
    folder = tmp_path / "plugins"
    make_plugin(folder, "eins")
    registry = Registry()
    registry.discover(folder, packages=False)
    registry.configure({"printer.eins": {"enabled": True}})
    assert registry.get("printer.eins").load().__name__ == "Beispiel"
    registry.configure({"printer.eins": {"enabled": False}})
    with pytest.raises(PluginError, match="ausgeschaltet"):
        registry.get("printer.eins").load()


def test_a_plugin_folder_joins_sys_path_once_and_at_the_end(tmp_path, imported_plugins):
    folder = tmp_path / "plugins"
    directory, _ = make_plugin(folder, "eins")
    registry = Registry()
    for _ in range(2):                                   # "search again" makes new Plugin objects
        registry.discover(folder, packages=False)
        registry.configure({"printer.eins": {"enabled": True}})
        registry.get("printer.eins").load()
    assert sys.path.count(str(directory)) == 1 and sys.path[-1] == str(directory)


def test_a_folder_owns_a_key_before_a_package_and_a_taken_id_is_skipped(tmp_path, monkeypatch, caplog):
    folder = tmp_path / "plugins"
    make_plugin(folder, "eins", key="gemeinsam")
    shared = tmp_path / "site-packages" / "paket"
    write_manifest(shared, manifest_data(id="printer.paket", key="gemeinsam"))
    taken = tmp_path / "site-packages" / "doppelt"
    write_manifest(taken, manifest_data(id="printer.eins", key="doppelt"))
    package = FakeDistribution("ampi-paket", "1.0", [("ampi.plugins", "paket")],
                               [FakePackageFile(shared / plugins.PLUGIN_FILE), FakePackageFile(taken / plugins.PLUGIN_FILE)])
    monkeypatch.setattr(plugins.importlib.metadata, "distributions", lambda: [package])
    registry = Registry()
    with caplog.at_level(logging.WARNING, logger="ampi.plugins"):
        registry.discover(folder)
    registry.configure({})
    assert registry.find("printer", "gemeinsam").manifest.id == "printer.eins"
    assert "bereits" in registry.get("printer.paket").problem
    assert registry.get("printer.eins").source == "folder" and "already taken" in caplog.text


def test_a_broken_installed_package_is_skipped_not_fatal(tmp_path, monkeypatch, caplog):
    class BrokenDistribution(FakeDistribution):
        @property
        def files(self):
            raise ValueError("invalid literal for int() with base 10: 'kein'")    # a damaged RECORD

        @files.setter
        def files(self, value):
            pass

    good = tmp_path / "site-packages" / "gut"
    write_manifest(good, manifest_data(id="printer.gut", key="gut"))
    broken = BrokenDistribution("kaputt", "1.0", [("ampi.plugins", "kaputt")])
    without_version = FakeDistribution("ampi-gut", None, [("ampi.plugins", "gut")],
                                       [FakePackageFile(good / plugins.PLUGIN_FILE)])
    monkeypatch.setattr(plugins.importlib.metadata, "distributions", lambda: [broken, without_version])
    registry = Registry()
    with caplog.at_level(logging.WARNING, logger="ampi.plugins"):
        registry.discover(None)
    assert registry.get("printer.gut").location == "ampi-gut"                    # not "ampi-gut None"
    assert "cannot inspect the Python package kaputt 1.0" in caplog.text


def test_a_package_plugin_loads_without_touching_sys_path(tmp_path, monkeypatch, imported_plugins):
    site = tmp_path / "site"
    site.mkdir()
    (site / "paket_treiber.py").write_text("class Treiber:\n    pass\n", encoding="utf-8")
    sys.path.append(str(site))                           # as for an installed package
    write_manifest(site / "paket_treiber_meta", manifest_data(id="printer.paket", key="paket",
                                                              entry="paket_treiber:Treiber"))
    package = FakeDistribution("ampi-paket", "1.0", [("ampi.plugins", "paket")],
                               [FakePackageFile(site / "paket_treiber_meta" / plugins.PLUGIN_FILE)])
    monkeypatch.setattr(plugins.importlib.metadata, "distributions", lambda: [package])
    registry = Registry()
    registry.discover(None)
    registry.configure({"printer.paket": {"enabled": True}})
    before = list(sys.path)
    assert registry.get("printer.paket").load().__name__ == "Treiber" and sys.path == before
