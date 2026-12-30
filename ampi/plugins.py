"""The plugin registry: building blocks AMPI grows with – printer drivers, AI providers, notification formats,
speech output and recognition, and image checks.

A building block comes built in, from a folder in the data directory or from an installed Python package, and
describes itself in a manifest (plugin.json). Discovery reads manifests only: no code of a building block runs before
the user switches it on, because a building block in AMPI's process runs with AMPI's rights.

Where a switched-on block runs is its runtime: "inprocess" (imported into AMPI, stage 1) or "process" (its own
process, stage 2, see ampi/plugin_process and docs/adr/0003). Built-ins always run in AMPI's process; a block from
outside runs in its own process whenever its manifest allows it, unless the user chose otherwise.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import inspect
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .i18n import tr, tr_marked

log = logging.getLogger(__name__)

API_VERSION = (1, 1)
API_VERSION_TEXT = "1.1"
KINDS = ("printer", "ai", "notify", "tts", "stt", "vision", "extension")
RUNTIMES = ("inprocess", "process")
# The families ampi/discovery.py names a found device by (its PRIORITY order). A printer block lists the ones it
# can drive in its manifest's "devices" so the printer search can point at it while it is still switched off.
DEVICE_FAMILIES = ("moonraker", "bambu", "flashforge", "reprap", "prusalink", "octoprint", "creality", "elegoo",
                   "snapmaker2")
PLUGIN_FILE = "plugin.json"
ENTRY_POINT_GROUP = "ampi.plugins"
ID_PATTERN = r"^[a-z0-9][a-z0-9._-]{1,63}$"
KEY_PATTERN = r"^[a-z][a-z0-9_-]{1,31}$"
FIELD_KEY_PATTERN = r"^[a-z_][a-z0-9_]{0,39}$"
GENERIC_PRINTER_KEYS = ("id", "name", "type", "enabled", "host", "camera_url")
# A network camera's sign-in (camera_url rtsp://… or rtsps://…): AMPI's own settings, so no field may take these keys,
# but a block never gets them either: the host captures the stream itself (local_camera.attach).
CAMERA_LOGIN_KEYS = ("camera_user", "camera_password")
RESERVED_FIELD_KEYS: dict[str, tuple[str, ...]] = {
    "printer": (*GENERIC_PRINTER_KEYS, *CAMERA_LOGIN_KEYS),
    "ai": ("id", "name", "kind", "enabled"),
    "notify": ("id", "name", "url", "enabled", "format", "events", "secret"),
    "tts": (),
    "stt": (),
    "vision": (),
    "extension": (),
}
# Keys a building block may not take, per kind: tts, stt and vision keep a block's settings under its key in their
# own section (tts.<key>), next to the section's own settings, so a block named like one of those would overwrite it.
RESERVED_KEYS: dict[str, tuple[str, ...]] = {
    "tts": ("provider", "spell_numbers", "browser_voice"),
    "stt": ("provider", "language"),
    "vision": ("enabled", "backend", "interval_s", "obico_url", "obico_token", "frame_url", "sensitivity", "action"),
}
# A printer block's key becomes its driver's kind, and this is the kind of the stand-in for a printer without a
# usable block: AMPI tells the two apart by it and never contacts the stand-in's printer.
STAND_IN_KIND = "unavailable"
SECRET_FIELD_KEYS = ("access_code", "api_key", "password", "secret")
FIELD_TYPES = ("text", "num", "secret", "bool", "select")
PERMISSION_PATTERN = r"^[a-z][a-z0-9_-]{0,31}$"
MAX_PERMISSIONS = 10
MAX_FIELDS = 20
MAX_NAME = 60
MAX_DESCRIPTION = 500
SOURCE_ORDER = {"builtin": 0, "folder": 1, "package": 2}

_ID_RE = re.compile(ID_PATTERN)
_KEY_RE = re.compile(KEY_PATTERN)
_FIELD_KEY_RE = re.compile(FIELD_KEY_PATTERN)
_PERMISSION_RE = re.compile(PERMISSION_PATTERN)
_API_CLAUSE_RE = re.compile(r"(>=|<=|==|>|<)\s*(\d+)(?:\.(\d+))?")
_MODULE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class PluginError(Exception):
    """A manifest is invalid, or a building block cannot be loaded."""


async def settle(value: Any) -> Any:
    """What a building block answered. Since plugin API 1.1 an answer may be an awaitable (a coroutine function, or
    a block in its own process), so a caller that may get one awaits this."""
    if inspect.isawaitable(value):
        return await value
    return value


@dataclass(frozen=True)
class Field:
    """One extra setting a building block shows in its form, e.g. an access code or a choice of model."""

    key: str
    label: str
    type: str = "text"
    hint: str = ""
    options: tuple[tuple[str, str], ...] = ()
    default: str | int | float | bool | None = None

    def to_dict(self) -> dict[str, Any]:
        """Plain JSON types, the same keys as the field in plugin.json."""
        return {
            "key": self.key,
            "label": self.label,
            "type": self.type,
            "hint": self.hint,
            "options": [[value, label] for value, label in self.options],
            "default": self.default,
        }


def _required_text(data: dict, name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise PluginError(f"field {name!r} is required and must be a non-empty string")
    return value.strip()


def _optional_text(data: dict, name: str) -> str:
    value = data.get(name, "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PluginError(f"field {name!r} must be a string")
    return value.strip()


def _check_entry(entry: str) -> None:
    """A manifest names its code as "module.path:Attr", never a file or a path."""
    module, separator, attribute = entry.partition(":")
    if not separator or ":" in attribute:
        raise PluginError("field 'entry' must be 'module.path:Attr' with exactly one ':'")
    if not _MODULE_RE.fullmatch(module) or not _IDENTIFIER_RE.fullmatch(attribute):
        raise PluginError("field 'entry' must be a dotted module path and an identifier, like 'pkg.driver:Driver'")


def _field_from_dict(data: Any, kind: str) -> Field:
    """One entry of a plugin's "fields", checked against the rules the shared form relies on."""
    if not isinstance(data, dict):
        raise PluginError("field 'fields' entries must be JSON objects")
    key = _required_text(data, "key")
    if not _FIELD_KEY_RE.fullmatch(key):
        raise PluginError(f"field 'key' must match {FIELD_KEY_PATTERN}")
    if key in RESERVED_FIELD_KEYS.get(kind, ()):
        raise PluginError(f"field 'key' must not use the key {key!r}, which AMPI manages for kind {kind!r}")
    label = _required_text(data, "label")
    field_type = data.get("type", "text")
    if not isinstance(field_type, str) or field_type not in FIELD_TYPES:
        raise PluginError(f"field 'type' must be one of {', '.join(FIELD_TYPES)}")
    hint = data.get("hint", "")
    if hint is None:
        hint = ""
    if not isinstance(hint, str):
        raise PluginError("field 'hint' must be a string")
    raw_options = data.get("options", ())
    if raw_options is None:
        raw_options = ()
    if not isinstance(raw_options, (list, tuple)):
        raise PluginError("field 'options' must be a list of [value, label] pairs")
    options: list[tuple[str, str]] = []
    for option in raw_options:
        if (not isinstance(option, (list, tuple)) or len(option) != 2
                or not all(isinstance(part, str) and part.strip() for part in option)):
            raise PluginError("field 'options' entries must be [value, label] with two non-empty strings")
        options.append((option[0].strip(), option[1].strip()))
    if field_type == "select" and not options:
        raise PluginError("field 'options' is required for type 'select'")
    if field_type != "select" and options:
        raise PluginError("field 'options' is only allowed for type 'select'")
    default = data.get("default")
    if default is not None and not isinstance(default, (str, int, float, bool)):
        raise PluginError("field 'default' must be a string, a number, a boolean or null")
    if field_type == "secret" and key not in SECRET_FIELD_KEYS:
        raise PluginError(f"field 'key' of a secret must be one of {', '.join(SECRET_FIELD_KEYS)}")
    return Field(key=key, label=label, type=field_type, hint=hint.strip(),
                 options=tuple(options), default=default)


def _broken_manifest(plugin_id: str, data: dict) -> Manifest:
    """What is readable from an invalid manifest, so the settings page can still name it."""
    kind = data.get("kind") if data.get("kind") in KINDS else KINDS[0]
    key = data.get("key")
    key = key.strip() if isinstance(key, str) and _KEY_RE.fullmatch(key.strip()) else ""
    name = data.get("name")
    name = name.strip()[:MAX_NAME] if isinstance(name, str) and name.strip() else plugin_id
    version = data.get("version")
    version = version.strip() if isinstance(version, str) else ""
    return Manifest(id=plugin_id, kind=kind, key=key, name=name, version=version, api="", entry="")


@dataclass(frozen=True)
class Manifest:
    """What a building block says about itself in plugin.json: enough to list it, judge it and nothing to run."""

    id: str
    kind: str
    key: str
    name: str
    version: str
    api: str
    entry: str
    description: str = ""
    author: str = ""
    homepage: str = ""
    permissions: tuple[str, ...] = ()
    fields: tuple[Field, ...] = ()
    devices: tuple[str, ...] = ()
    builtin: bool = False
    runtime: tuple[str, ...] = ("inprocess",)

    @classmethod
    def from_dict(cls, data: dict, builtin: bool = False) -> Manifest:
        """A checked manifest from the plain JSON of plugin.json. PluginError names the field at fault."""
        if not isinstance(data, dict):
            raise PluginError("plugin.json must hold a JSON object")
        plugin_id = _required_text(data, "id")
        if not _ID_RE.fullmatch(plugin_id):
            raise PluginError(f"field 'id' must match {ID_PATTERN}")
        kind = _required_text(data, "kind")
        if kind not in KINDS:
            raise PluginError(f"field 'kind' must be one of {', '.join(KINDS)}")
        key = _required_text(data, "key")
        if not _KEY_RE.fullmatch(key):
            raise PluginError(f"field 'key' must match {KEY_PATTERN}")
        if key in RESERVED_KEYS.get(kind, ()):
            raise PluginError(f"field 'key' must not be {key!r}, a setting of AMPI's own {kind!r} section")
        if kind == "printer" and key == STAND_IN_KIND:
            raise PluginError(f"field 'key' must not be {key!r}, the kind of AMPI's stand-in for unusable printers")
        name = _required_text(data, "name")
        if len(name) > MAX_NAME:
            raise PluginError(f"field 'name' must be at most {MAX_NAME} characters")
        version = _required_text(data, "version")
        api = _required_text(data, "api")
        try:
            parse_api(api)
        except PluginError as exc:
            raise PluginError(f"field 'api': {exc}") from exc
        entry = _required_text(data, "entry")
        _check_entry(entry)
        description = _optional_text(data, "description")
        if len(description) > MAX_DESCRIPTION:
            raise PluginError(f"field 'description' must be at most {MAX_DESCRIPTION} characters")
        author = _optional_text(data, "author")
        homepage = _optional_text(data, "homepage")
        raw_permissions = data.get("permissions", ())
        if raw_permissions is None:
            raw_permissions = ()
        if not isinstance(raw_permissions, (list, tuple)):
            raise PluginError("field 'permissions' must be a list of short names")
        if len(raw_permissions) > MAX_PERMISSIONS:
            raise PluginError(f"field 'permissions' may list at most {MAX_PERMISSIONS} entries")
        permissions: list[str] = []
        for permission in raw_permissions:
            if not isinstance(permission, str) or not _PERMISSION_RE.fullmatch(permission):
                raise PluginError(f"field 'permissions' entries must match {PERMISSION_PATTERN}")
            permissions.append(permission)
        raw_fields = data.get("fields", ())
        if raw_fields is None:
            raw_fields = ()
        if not isinstance(raw_fields, (list, tuple)):
            raise PluginError("field 'fields' must be a list")
        if len(raw_fields) > MAX_FIELDS:
            raise PluginError(f"field 'fields' may list at most {MAX_FIELDS} entries")
        fields: list[Field] = []
        seen: set[str] = set()
        for item in raw_fields:
            current = _field_from_dict(item, kind)
            if current.key in seen:
                raise PluginError(f"field 'fields' lists the key {current.key!r} twice")
            seen.add(current.key)
            fields.append(current)
        raw_devices = data.get("devices", ())
        if raw_devices is None:
            raw_devices = ()
        if not isinstance(raw_devices, (list, tuple)) or not all(
                isinstance(item, str) and item in DEVICE_FAMILIES for item in raw_devices):
            raise PluginError(f"field 'devices' must list discovery families: {', '.join(DEVICE_FAMILIES)}")
        if len(set(raw_devices)) != len(raw_devices):
            raise PluginError("field 'devices' must list each family once")
        if raw_devices and kind != "printer":
            raise PluginError("field 'devices' is only for printer building blocks")
        if kind == "extension" and fields:
            raise PluginError("field 'fields' is not allowed for an extension")
        if kind == "extension" and raw_devices:
            raise PluginError("field 'devices' is not allowed for an extension")
        raw_runtime = data.get("runtime", ["inprocess"])
        if raw_runtime is None:
            raw_runtime = ["inprocess"]
        if (not isinstance(raw_runtime, (list, tuple)) or not raw_runtime
                or not all(isinstance(item, str) and item in RUNTIMES for item in raw_runtime)
                or len(set(raw_runtime)) != len(raw_runtime)):
            raise PluginError(f"field 'runtime' must list {' and/or '.join(repr(r) for r in RUNTIMES)}, each once")
        if kind == "extension" and tuple(raw_runtime) != ("inprocess",):
            raise PluginError("field 'runtime' of an extension must be ['inprocess']")
        return cls(id=plugin_id, kind=kind, key=key, name=name, version=version, api=api, entry=entry,
                   description=description, author=author, homepage=homepage,
                   permissions=tuple(permissions), fields=tuple(fields), builtin=builtin,
                   runtime=tuple(raw_runtime), devices=tuple(raw_devices))

    def to_dict(self) -> dict[str, Any]:
        """Plain JSON types, the same keys as plugin.json."""
        return {
            "id": self.id,
            "kind": self.kind,
            "key": self.key,
            "name": self.name,
            "version": self.version,
            "api": self.api,
            "entry": self.entry,
            "description": self.description,
            "author": self.author,
            "homepage": self.homepage,
            "permissions": list(self.permissions),
            "fields": [item.to_dict() for item in self.fields],
            "devices": list(self.devices),
            "builtin": self.builtin,
            "runtime": list(self.runtime),
        }


def _version_pair(version: tuple[int, ...]) -> tuple[int, int]:
    """A version as (major, minor); a bare major counts as x.0."""
    major = int(version[0]) if version else 0
    minor = int(version[1]) if len(version) > 1 else 0
    return major, minor


def parse_api(spec: str) -> list[tuple[str, tuple[int, int]]]:
    """The clauses of an API range: ">=1.0,<2" -> [(">=", (1, 0)), ("<", (2, 0))]."""
    if not isinstance(spec, str) or not spec.strip():
        raise PluginError("API range is empty")
    clauses: list[tuple[str, tuple[int, int]]] = []
    for part in spec.split(","):
        clause = part.strip()
        match = _API_CLAUSE_RE.fullmatch(clause)
        if match is None:
            raise PluginError(f"API range clause {clause!r} is not valid")
        operator, major, minor = match.groups()
        clauses.append((operator, (int(major), int(minor or 0))))
    return clauses


def api_compatible(spec: str, version: tuple[int, ...] = API_VERSION) -> bool:
    """Whether every clause of a range holds for this AMPI. A broken range fits no AMPI."""
    try:
        clauses = parse_api(spec)
    except PluginError:
        return False
    current = _version_pair(version)
    for operator, wanted in clauses:
        if operator == ">=":
            fits = current >= wanted
        elif operator == ">":
            fits = current > wanted
        elif operator == "<=":
            fits = current <= wanted
        elif operator == "<":
            fits = current < wanted
        else:
            fits = current == wanted
        if not fits:
            return False
    return True


@dataclass
class Plugin:
    """A building block the registry knows: what it says about itself, where it came from and how it is set."""

    manifest: Manifest
    source: str
    location: str = ""
    enabled: bool = False
    problem: str = ""
    runtime: str = "inprocess"
    _object: Any = field(default=None, init=False, repr=False, compare=False)
    _loaded: bool = field(default=False, init=False, repr=False, compare=False)
    _failure: str = field(default="", init=False, repr=False, compare=False)
    _proxy: Any = field(default=None, init=False, repr=False, compare=False)

    @property
    def usable(self) -> bool:
        """Switched on and nothing in the way. Only a usable plugin's code is ever imported."""
        return bool(self.enabled and not self.problem)

    @property
    def failure(self) -> str:
        """Why the last import of the plugin's module failed ("" when it did not fail, or was not tried yet)."""
        return self._failure

    def refusal(self) -> str:
        """Why the plugin may not be used now – blocked or switched off – or "". load() refuses with this text;
        a simulated stand-in (the demo printers) asks it too, so the switch works there as well."""
        name = _display_name(self)
        if self.problem:
            return tr("The building block “{name}” cannot be used: {problem}", name=name, problem=self.problem)
        if not self.enabled:
            return tr("The building block “{name}” is switched off.", name=name)
        return ""

    def load(self) -> object:
        """The plugin's entry point object, imported once. PluginError while it is off, blocked or broken – also
        after an earlier load, so switching a building block off always takes effect. A failed import is not tried
        again until the next search (a rescan makes new Plugin objects): parts of AMPI ask often, e.g. the printer
        card for its image check, and a broken module's code must not run on every question.

        A block that runs in its own process is never imported here: the answer is a proxy with the same contract,
        which starts the process on its first call."""
        refusal = self.refusal()
        if refusal:
            raise PluginError(refusal)
        name = _display_name(self)
        if self.runtime == "process":
            if self._proxy is None:
                from .plugin_process import make_proxy
                self._proxy = make_proxy(self)
            return self._proxy
        if self._loaded:
            return self._object
        if self._failure:
            raise PluginError(self._failure)
        try:
            # A folder plugin brings its own package. At the end of sys.path, once per folder (a rescan makes new
            # Plugin objects): a module the folder happens to hold never hides one of AMPI's or Python's own.
            if self.source == "folder" and self.location and self.location not in sys.path:
                sys.path.append(self.location)
            module_name, _, attribute = self.manifest.entry.partition(":")
            target: Any = importlib.import_module(module_name)
            for part in attribute.split("."):
                target = getattr(target, part)
        except Exception as exc:
            self._failure = tr("The building block “{name}” could not be loaded: {error}", name=name, error=exc)
            raise PluginError(self._failure) from exc
        self._object = target
        self._loaded = True
        return target


def _display_name(plugin: Plugin) -> str:
    """The name a person sees: a built-in's name is a marked source string and translated when shown."""
    return tr_marked(plugin.manifest.name) if plugin.source == "builtin" else plugin.manifest.name


def _choose_runtime(plugin: Plugin, choice: Any) -> tuple[str, str]:
    """Where a block runs, and a problem when it cannot run anywhere. Built-ins run in AMPI's process. A block from
    outside runs where the user chose, if its manifest allows that; otherwise in its own process whenever the manifest
    allows it (docs/adr/0003). A kind that cannot run in its own process yet leaves only AMPI's process."""
    if plugin.source == "builtin":
        return "inprocess", ""
    from .plugin_process.kinds import SUPPORTED

    possible = [runtime for runtime in plugin.manifest.runtime
                if runtime != "process" or plugin.manifest.kind in SUPPORTED]
    wanted = choice.get("runtime") if isinstance(choice, dict) else None
    if wanted in possible:
        return wanted, ""
    for runtime in ("process", "inprocess"):
        if runtime in possible:
            return runtime, ""
    return "process", tr("The building block “{name}” cannot run in its own process yet.",
                         name=_display_name(plugin))


def _declares_plugins(distribution: Any) -> bool:
    """Whether a distribution asks to be looked at: an entry point in AMPI's plugin group."""
    entry_points = getattr(distribution, "entry_points", ())
    if isinstance(entry_points, dict):
        return ENTRY_POINT_GROUP in entry_points
    return any(getattr(entry_point, "group", None) == ENTRY_POINT_GROUP for entry_point in entry_points)


def _distribution_name(distribution: Any) -> str:
    metadata = getattr(distribution, "metadata", None)
    name = metadata.get("Name") if hasattr(metadata, "get") else None
    return str(name or getattr(distribution, "name", "") or "")


class Registry:
    """Every building block AMPI knows, from its own code, the plugin folder and installed packages."""

    def __init__(self) -> None:
        self._plugins: dict[str, Plugin] = {}
        self._manifest_errors: dict[str, str] = {}
        self._key_conflicts: set[str] = set()
        self._owners: dict[tuple[str, str], Plugin] | None = None    # set by configure(); None before

    def register_builtin(self, manifest: Manifest) -> None:
        """AMPI's own blocks: always listed and on unless the user turns one off -- except extensions,
        which start switched off even before the first configure() (ADR 0011)."""
        existing = self._plugins.get(manifest.id)
        if existing is not None and existing.source != "builtin":
            log.warning("built-in plugin %s replaces the %s plugin at %s", manifest.id, existing.source,
                        existing.location)
        self._plugins[manifest.id] = Plugin(manifest=manifest, source="builtin",
                                            enabled=manifest.kind != "extension")
        self._manifest_errors.pop(manifest.id, None)

    def plugins(self, kind: str | None = None) -> list[Plugin]:
        """Built-ins first, then folders, then packages – the order that decides who owns a key."""
        found = [plugin for plugin in self._plugins.values() if kind is None or plugin.manifest.kind == kind]
        return sorted(found, key=lambda plugin: SOURCE_ORDER.get(plugin.source, len(SOURCE_ORDER)))

    def get(self, plugin_id: str) -> Plugin | None:
        return self._plugins.get(plugin_id)

    def find(self, kind: str, key: str) -> Plugin | None:
        """The plugin that owns this key of its kind (e.g. a printer type), even while it is switched off or cannot
        be used. A plugin with an invalid manifest never owns a key, so a half-written plugin.json cannot take a
        working building block's key."""
        if not key:
            return None
        if self._owners is not None:
            return self._owners.get((kind, key))
        for plugin in self.plugins(kind):             # before configure(): the same rule, worked out on the spot
            if (plugin.manifest.key == key and plugin.manifest.id not in self._key_conflicts
                    and plugin.manifest.id not in self._manifest_errors):
                return plugin
        return None

    def resolve(self, kind: str, key: str, missing: str) -> object:
        """The loaded entry object of the owner of (kind, key). No owner raises PluginError(missing); a PluginError
        of load() (switched off, cannot be used, could not be loaded) passes through unchanged."""
        plugin = self.find(kind, key)
        if plugin is None:
            raise PluginError(missing)
        return plugin.load()

    def describe(self) -> list[dict]:
        """The web API's view: the manifest plus source, location, switch state, what blocks it, why its module
        could not be loaded ("failure", once something asked for it), where it runs ("mode") and, for one in its own
        process, how that process is doing."""
        described: list[dict] = []
        for plugin in self.plugins():
            entry = plugin.manifest.to_dict()
            entry.update(source=plugin.source, location=plugin.location, enabled=plugin.enabled,
                         usable=plugin.usable, problem=plugin.problem, failure=plugin.failure, mode=plugin.runtime,
                         process=None)
            if plugin.runtime == "process":
                from .plugin_process import HOSTS

                entry["process"] = HOSTS.status(plugin.manifest.id)
            if plugin.source == "builtin":
                entry["name"] = tr_marked(plugin.manifest.name)
            described.append(entry)
        return described

    def disabled_device_blocks(self) -> list[dict]:
        """Switched-off printer blocks that could drive a found device, as {"id", "name", "devices"} from their
        manifests alone. No block's code is loaded here: a suggestion must never import a block the user has not
        switched on. A block that cannot be used anyway (broken manifest, wrong API) is not suggested."""
        return [{"id": plugin.manifest.id, "name": _display_name(plugin), "devices": list(plugin.manifest.devices)}
                for plugin in self.plugins("printer")
                if not plugin.enabled and not plugin.problem and plugin.manifest.devices]

    def discover(self, folder: Path | None, packages: bool = True) -> None:
        """Read <folder>/*/plugin.json and the manifests of installed packages. Never imports plugin code."""
        self._plugins = {plugin_id: plugin for plugin_id, plugin in self._plugins.items()
                         if plugin.source == "builtin"}
        self._manifest_errors.clear()
        self._key_conflicts.clear()
        self._owners = None
        if folder is not None:
            self._discover_folder(Path(folder))
        if packages:
            self._discover_packages()

    def configure(self, settings: dict | None) -> None:
        """Apply {"<id>": {"enabled": bool, "runtime": "process" | "inprocess"}} and work out what blocks each
        plugin. Being switched off is no problem by itself."""
        settings = settings if isinstance(settings, dict) else {}
        owners: dict[tuple[str, str], Plugin] = {}
        self._key_conflicts = set()
        for plugin in self.plugins():
            manifest = plugin.manifest
            choice = settings.get(manifest.id)
            # Built-ins start on, except extensions: an extension without a stored choice counts as off (ADR 0011).
            enabled = plugin.source == "builtin" and manifest.kind != "extension"
            if isinstance(choice, dict) and isinstance(choice.get("enabled"), bool):
                enabled = choice["enabled"]
            plugin.enabled = enabled
            runtime, runtime_problem = _choose_runtime(plugin, choice)
            if runtime != plugin.runtime:
                plugin._proxy = None
            plugin.runtime = runtime
            broken = manifest.id in self._manifest_errors
            problem = (tr("The manifest is invalid: {reason}", reason=self._manifest_errors[manifest.id])
                       if broken else "")
            if not broken and not api_compatible(manifest.api):
                problem = tr("Written for AMPI plugin API {api}; this AMPI has {version}.",
                             api=manifest.api, version=API_VERSION_TEXT)
            if not problem:
                problem = runtime_problem
            if not broken and manifest.key:
                owner = owners.get((manifest.kind, manifest.key))
                if owner is None:
                    owners[(manifest.kind, manifest.key)] = plugin
                else:
                    self._key_conflicts.add(manifest.id)
                    if not problem:
                        problem = tr("The key “{key}” is already used by {other}.",
                                     key=manifest.key, other=_display_name(owner))
            plugin.problem = problem
        self._owners = owners

    def _discover_folder(self, folder: Path) -> None:
        try:
            entries = sorted(folder.iterdir(), key=lambda path: path.name)
        except OSError:
            return                          # no folder yet: the first plugin installed creates it
        for entry in entries:
            if entry.is_dir() and (entry / PLUGIN_FILE).is_file():
                self._add_file(entry / PLUGIN_FILE, "folder", str(entry))

    def _discover_packages(self) -> None:
        """Every installed distribution that declares AMPI's entry point group. Its metadata is parsed lazily and
        may be broken (a damaged RECORD, entry_points.txt …): such a package is logged and skipped, never fatal."""
        try:
            distributions = list(importlib.metadata.distributions())
        except Exception as exc:
            log.warning("cannot list the installed Python packages: %s", exc)
            return
        for distribution in distributions:
            location = "?"
            try:
                if not _declares_plugins(distribution):
                    continue
                location = f"{_distribution_name(distribution)} {getattr(distribution, 'version', '') or ''}".strip()
                for package_file in getattr(distribution, "files", None) or ():
                    if getattr(package_file, "name", None) != PLUGIN_FILE and Path(str(package_file)).name != PLUGIN_FILE:
                        continue
                    try:
                        data = json.loads(package_file.read_text(encoding="utf-8"))
                    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                        log.warning("cannot read %s of %s: %s", package_file, location, exc)
                        continue
                    self._add_data(data, "package", location)
            except Exception as exc:
                log.warning("cannot inspect the Python package %s: %s", location, exc)

    def _add_file(self, path: Path, source: str, location: str) -> None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            log.warning("cannot read %s: %s", path, exc)
            return
        self._add_data(data, source, location)

    def _add_data(self, data: Any, source: str, location: str) -> None:
        """A checked manifest, or a listable plugin with the reason when the manifest is invalid."""
        plugin_id = data.get("id") if isinstance(data, dict) else None
        try:
            manifest = Manifest.from_dict(data)
        except PluginError as exc:
            if not isinstance(plugin_id, str) or not _ID_RE.fullmatch(plugin_id.strip()):
                log.warning("skipped a plugin at %s: %s", location, exc)
                return
            manifest = _broken_manifest(plugin_id.strip(), data)
            error = str(exc)
        else:
            error = ""
        if manifest.id in self._plugins:
            log.warning("skipped the plugin %s at %s: the id is already taken", manifest.id, location)
            return
        self._plugins[manifest.id] = Plugin(manifest=manifest, source=source, location=location, enabled=False,
                                            problem=tr("The manifest is invalid: {reason}", reason=error)
                                            if error else "")
        if error:
            self._manifest_errors[manifest.id] = error


REGISTRY = Registry()
