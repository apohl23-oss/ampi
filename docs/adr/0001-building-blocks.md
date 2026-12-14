# ADR 0001: Building blocks (plugin registry), stage 1

- Status: accepted, being implemented
- Date: 2026-12-14

## Context

AMPI knows its printer types in six places: the `if` chain in `ampi/printers/__init__.py`, the allowed types and their
fields in `ampi/config.py`, a list in `ampi/__main__.py`, ports in `ampi/printers/probe.py`, the reports in
`ampi/diagnose.py` and the forms in `ampi/web/app.js`. Adding a printer family means a release of the whole app.

Users want AMPI to grow in parts – a driver, a notification channel, an AI provider – without a new release, on a
Raspberry Pi as well as on Windows. A rewrite in another language was considered and rejected: AMPI uses 82 MB and
0.4 % CPU with four printers, the ecosystem it talks to is protocol based (MQTT, Moonraker JSON-RPC, HTTP, FTPS), and
the Python hosts it resembles (OctoPrint, Home Assistant, Moonraker) all extend in Python.

## Decision

AMPI gets a registry of **building blocks**. Stage 1 covers printer drivers; AI providers, notification channels,
voice and image checks follow with the same registry. Stage 2 adds out-of-process building blocks over JSON-RPC for
code AMPI does not trust; stage 1 building blocks run inside AMPI and are meant for trusted code.

1. Every building block has a **manifest**: id, kind, key, name, version, the AMPI plugin API range it was written
   for, the entry point of its code, declared permissions and, for printers, the extra settings fields.
2. Building blocks come from three sources: **built in** (AMPI's own drivers), a **plugin folder** in the data
   directory (`<data>/plugins/<folder>/plugin.json`; works in the frozen Windows/macOS/Linux builds, which cannot
   install Python packages) and **Python packages** that declare the entry point group `ampi.plugins`.
3. **No code of a building block runs before the user switches it on.** Discovery reads `plugin.json` only. Building
   blocks that are not built in start switched off; switching on needs the full access token.
4. A building block whose API range does not include this AMPI's `API_VERSION`, whose manifest is invalid or whose key
   is taken stays listed with the reason and is never loaded.
5. A printer whose type has no usable building block is not dropped: its settings stay, and it appears as an
   unavailable printer that says why.

## Contract (stage 1)

### `ampi/plugins.py`

- `API_VERSION = (1, 0)` – the plugin API of this AMPI. `API_VERSION_TEXT = "1.0"`.
- `KINDS = ("printer",)` – kinds known in stage 1.
- `PLUGIN_FILE = "plugin.json"`, `ENTRY_POINT_GROUP = "ampi.plugins"`.
- `ID_PATTERN = r"^[a-z0-9][a-z0-9._-]{1,63}$"`, `KEY_PATTERN = r"^[a-z][a-z0-9_-]{1,31}$"`,
  `FIELD_KEY_PATTERN = r"^[a-z_][a-z0-9_]{0,39}$"`.
- `GENERIC_PRINTER_KEYS = ("id", "name", "type", "enabled", "host", "camera_url")` – a field may not use these keys.
- `SECRET_FIELD_KEYS = ("access_code", "api_key", "password")` – a field of type `secret` must use one of these keys,
  so AMPI masks it like its own secrets.
- `class PluginError(Exception)`.
- `@dataclass(frozen=True) class Field`: `key: str`, `label: str`, `type: str = "text"` (one of `text`, `num`,
  `secret`, `bool`, `select`), `hint: str = ""`, `options: tuple[tuple[str, str], ...] = ()` (value, label; only for
  `select`, required there), `default: str | int | float | bool | None = None`. `to_dict()` returns plain JSON types
  (options as a list of two-item lists).
- `@dataclass(frozen=True) class Manifest`: `id`, `kind`, `key`, `name`, `version`, `api`, `entry` (`"module.path:Attr"`),
  `description: str = ""`, `author: str = ""`, `homepage: str = ""`, `permissions: tuple[str, ...] = ()`,
  `fields: tuple[Field, ...] = ()`, `builtin: bool = False`.
  - `Manifest.from_dict(data: dict, builtin: bool = False) -> Manifest` validates and raises `PluginError` with a
    readable English message naming the bad field: required strings present and non-empty; id, key and field keys
    match their patterns; kind in `KINDS`; entry has exactly one `:` with a dotted module path and an identifier;
    api parses (see below); permissions is a list of short strings (`^[a-z][a-z0-9_-]{0,31}$`, at most 10); fields only
    for kind `printer`, at most 20, unique keys, rules above; name at most 60 and description at most 500 characters.
  - `to_dict()` – plain JSON types, the same keys as `plugin.json`.
- `parse_api(spec: str) -> list[tuple[str, tuple[int, int]]]` and `api_compatible(spec: str, version=API_VERSION) -> bool`:
  comma-separated clauses, each an operator (`>=`, `>`, `<=`, `<`, `==`) and a version `MAJOR` or `MAJOR.MINOR`
  (`"2"` means `(2, 0)`); all clauses must hold. An empty or unparsable spec raises `PluginError` in `parse_api` and
  makes `api_compatible` return False.
- `@dataclass class Plugin`: `manifest: Manifest`, `source: str` (`"builtin"`, `"folder"` or `"package"`),
  `location: str = ""` (folder path or `"<distribution> <version>"`), `enabled: bool`, `problem: str = ""`.
  - `usable` property: enabled and no problem.
  - `load() -> object`: imports `manifest.entry` once and caches the object; raises `PluginError` when the plugin is
    not usable – also after an earlier successful load – or the import fails (the message names the plugin and the
    error). For folder plugins the folder is appended to `sys.path` once per folder before the import: the folder
    holds the plugin's own package, which needs a unique name, and never hides a module of AMPI or Python.
- `class Registry`:
  - `register_builtin(manifest: Manifest) -> None` – built-ins are always enabled unless configured off.
  - `discover(folder: Path | None, packages: bool = True) -> None` – forgets all non-built-in plugins, then reads
    `<folder>/*/plugin.json` (sorted by folder name) and, with `packages`, every `plugin.json` among the files of
    distributions that declare entry points in `ENTRY_POINT_GROUP` (`importlib.metadata`; read with
    `PackagePath.read_text()`, never by importing). Invalid manifests become plugins with a problem only when an id can
    be read (else they are logged and skipped). Never imports plugin code.
  - `configure(settings: dict | None) -> None` – `{"<id>": {"enabled": bool}}`; built-ins default to enabled, all
    others to disabled. Then sets each plugin's `problem` (translated with `tr`, empty when fine): incompatible API
    range (`"Written for AMPI plugin API {api}; this AMPI has {version}."`), key already used by an earlier plugin of
    the same kind (`"The key “{key}” is already used by {other}."`; built-ins come first, then folders, then packages),
    a manifest error (`"The manifest is invalid: {reason}"`, the reason in English). A disabled plugin has no problem
    text just for being disabled. A plugin with an invalid manifest never owns a key.
  - `plugins(kind: str | None = None) -> list[Plugin]` – built-ins first, then folders, then packages.
  - `get(plugin_id: str) -> Plugin | None`, `find(kind: str, key: str) -> Plugin | None` (the owner of that kind and
    key as `configure()` worked it out, whether enabled or not; never a plugin with a key conflict or an invalid
    manifest). Discovery logs and skips a Python package whose metadata cannot be read; it never fails.
  - `describe() -> list[dict]` – for the web API: `manifest.to_dict()` plus `source`, `location`, `enabled`, `usable`,
    `problem`. Built-in names are translated (`tr_marked`).
- `REGISTRY = Registry()` – the process-wide registry.

### Printers

- `ampi/printers/__init__.py` registers the five built-in drivers at import time with ids `printer.moonraker`,
  `printer.bambu`, `printer.flashforge`, `printer.reprap`, `printer.demo`, keys equal to today's `type` values, version
  `ampi.__version__`, api `">=1.0,<2"`, entries `ampi.printers.<module>:<Class>`, names marked with `N_`.
- `create_driver(cfg, on_update)`: looks the type up with `REGISTRY.find("printer", type)`; a usable plugin whose loaded
  object is a subclass of `PrinterDriver` is instantiated with `(cfg, on_update)`. Otherwise it returns an
  `UnavailablePrinter` (new, in `ampi/printers/unavailable.py`): never connects, `state.online = False`,
  `state.status = "offline"`, `state.can_control = False`, `state.can_list_files = False`, `state.message` and
  `state.control_note` say why (`"The building block “{name}” is switched off."`, `"No building block for the printer
  type “{type}”."`, `"The building block “{name}” cannot be used: {problem}"`, or the load error).
- A missing type still means `moonraker`.
- `config.normalize_printer`: built-in types unchanged. Another `type` matching `KEY_PATTERN` is kept with the generic
  keys plus every other key that matches `FIELD_KEY_PATTERN` and whose value is a str (at most 500 characters), int,
  float or bool – at most 30 such keys. A type that matches nothing becomes `moonraker` as before.
- `config.DEFAULTS["plugins"] = {}`; normalized to `{id: {"enabled": bool}}` for ids matching `ID_PATTERN`, everything
  else dropped. The settings page never changes it (like `storage`): only `PUT /api/plugins/{id}` does.
- Hub: on start and in `reload_printers` it calls `REGISTRY.discover(data_dir / "plugins")` (on start only) and
  `REGISTRY.configure(config["plugins"])`. New methods:
  - `plugins_overview() -> dict`: `{"api": API_VERSION_TEXT, "folder": str(data_dir / "plugins"), "plugins": REGISTRY.describe()}`.
  - `async set_plugin_enabled(plugin_id: str, enabled: bool) -> dict`: unknown id → `ValueError`; stores the setting,
    reconfigures, reloads the printers (a running driver of that type is stopped or started), returns the plugin's
    `describe()` entry.
  - `async rescan_plugins() -> dict`: discover again, configure, reload printers, return `plugins_overview()`.

### Web API and settings page

- `GET /api/plugins` → `hub.plugins_overview()` (the monitoring token may read it).
- `PUT /api/plugins/{id}` with `{"enabled": bool}` → `hub.set_plugin_enabled`; `POST /api/plugins/rescan` →
  `hub.rescan_plugins()`. Both need full access (as every non-GET).
- `PUT /api/config` ignores `plugins` (the page may hold old values).
- Settings: a section "Building blocks" lists every plugin with name, version, source, description, permissions and
  problem, a switch for enabling (disabled for the monitoring token), the plugin folder path, a "Search again" button
  and the hint that new building blocks start switched off and run with AMPI's rights.
- Printer form: the type list offers the built-in types plus every usable printer plugin; a printer of a plugin type
  shows the manifest's fields; an "Add <name>" button per usable printer plugin.

## Consequences

- One place decides which printer types exist; tests and reports use it.
- Stage 1 building blocks run with AMPI's rights. That is acceptable for drivers the user installs on purpose, and it
  is why they start switched off. Untrusted code waits for stage 2 (separate processes, narrow JSON-RPC API through
  `hub.perform()`).
- Plugin API changes follow semantic versioning: a new optional method raises the minor version, a breaking change the
  major version; deprecations are announced with the version that removes them.
