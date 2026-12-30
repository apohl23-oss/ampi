# ADR 0011: Extensions – optional features as building blocks

- Status: accepted (owner decision of 2026-12-30: a new building block kind; the terminal is the first extension and
  starts switched off; one switch for all of AMPI)
- Date: 2026-12-30
- Builds on: [ADR 0001](0001-building-blocks.md) (registry, manifests, sources, switching on),
  [ADR 0003](0003-building-blocks-in-their-own-process.md) (trust of in-process code),
  [ADR 0009](0009-split-by-area.md) (one module per area)

## Context

AMPI's building blocks so far are *implementations* of a part AMPI already has: a printer driver, an AI provider, a
notification format, a voice, an image check. Some features are different: they add a part of their own, with a page,
API routes, background work and data, and many users never need them. The manual G-code terminal (ADR 0010) is the
first. It is meant mostly for older printers, and it is the most dangerous page AMPI can have. A user with only Bambu
printers should neither see it nor run its code.

The owner's rules (2026-12-28 and 2026-12-30):
- no monolithic files;
- AMPI stays built from building blocks;
- a feature like the terminal must be switchable;
- ideally it is an add-on that can be hooked into AMPI separately.

Wiring the terminal into the facades (`ampi/web.py`, `ampi/hub/__init__.py`, `index.html`, `connection-auth.js`)
would make it neither.

Facts that shape the design:
- aiohttp freezes an application's routes when it starts, so a feature switched on later cannot add routes then.
- The page is classic scripts in a fixed order with one global scope (ADR 0009); its tabs are fixed in `index.html`
  and in `TABS`.
- A monitoring (read-only) token may make every GET request except a fixed deny list (`httproutes/access.py`).
- `hello` and `client` messages go to monitoring pages too.
- Backups and restores run without the hub, from the command line and before AMPI starts (`ampi/__main__.py`).
- Code that runs in AMPI's process has AMPI's rights and cannot be unloaded (ADR 0001, ADR 0003).

## Decision

1. **A new kind `extension`** joins `KINDS` in `ampi/plugins.py`. An extension is a building block like the others:
   - a manifest;
   - one of the three sources: built in, plugin folder, Python package;
   - it is listed in Settings → Building blocks with its switch.
2. **Every extension starts switched off, built-in ones included.** This also applies after an update. A built-in
   extension without a stored choice counts as off in `PluginRegistry.configure()`. Switching on needs the full access
   token, as for every building block.
3. **What "off" means:**
   - An extension that was not switched on since AMPI started is never imported: discovery reads manifests only
     (ADR 0001).
   - Switching one off removes its routes, files, tab, AI tools, hooks and driver sinks before anything else happens,
     and cancels the tasks it started through its context. Its module stays loaded until AMPI restarts.
   - Extensions are trusted code, as in-process building blocks are today. Switching off is not a sandbox against an
     extension that does not cooperate.
4. **Extensions run in AMPI's process in this stage.** The manifest's `runtime` must be exactly `["inprocess"]`. An
   extension with its own process needs a narrow RPC surface for pages, routes and hooks, and is out of scope here.
5. **Switching takes effect at once, without a restart.** Routes, files, tabs and tools follow the switch.
6. **Extensions are for full access only.**
   - Their routes and files require the full access token, GET included, unless a route declares itself read-only.
   - Monitoring pages never learn that an extension runs.

## Contract

### Manifest

The manifest is the one of ADR 0001 with `kind: "extension"`. `Manifest.from_dict()` rejects an extension manifest
that has:
- `fields` (an extension has no generated settings form in this stage);
- `devices`;
- a `runtime` other than `["inprocess"]`.

`set_plugin()` refuses a runtime choice for an extension, and the settings page shows no runtime choice for this kind.

A built-in extension registers its manifest at import time without importing its module, like the other built-ins.
`ampi/extensions/__init__.py` does this; `ampi/hub/__init__.py` imports `ampi.extensions` (a wiring line). It also
names the built-in keys in a constant, `BUILTIN_KEYS`, which the backup reads without discovery. The terminal's entry
is `ampi.extensions.terminal:TerminalExtension`.

### The extension object

`entry` names a class. The host creates **a new instance on every start** and drops it on stop; it never keeps an
instance on the registry's cached plugin object. Every method is optional and every hook is awaited:

```python
class Extension:
    def __init__(self, ctx: ExtensionContext) -> None: ...
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def routes(self) -> list[Route]: ...          # Route(method, path, handler, read_only=False)
    def page(self) -> Page | None: ...            # Page(tab_id, label, icon, scripts, styles)
    async def driver_added(self, printer_id: str, driver) -> None: ...
    async def driver_removed(self, printer_id: str, driver) -> None: ...
    def assistant_tools(self) -> list[AssistantTool]: ...
```

`ExtensionContext`:
- `hub`, the trusted in-process hub, and `key`.
- `data_dir`, the extension's own folder `<data>/extensions/<key>/`, created on first use. Everything an extension
  keeps on disk goes there.
- `db`, AMPI's database, with `ensure_schema(sql)`. It accepts only `CREATE TABLE IF NOT EXISTS` and
  `CREATE INDEX IF NOT EXISTS` statements for names that start with `ext_<key>_`. The tables stay when the extension
  is switched off. `ctx.db` itself is the full database: in-process code is trusted, and the name rule prevents
  collisions, not abuse.
- `create_task(coro)` starts a task the host tracks. On stop the host cancels every tracked task and waits for them
  at most 5 s.
- `broadcast(data)` sends `{"type": "ext", "key": <key>, "data": data}` to the browsers. The host writes `type` and
  `key` itself; `data` cannot change them. `ext` is not a monitor message (`hub/common.py`), so monitoring pages never
  get it; a test pins this.

There is no config section in this stage: the terminal needs only its switch. A later extension that needs settings
adds `extensions` to the config defaults and to `OWN_ROUTE_SECTIONS`, with its secret keys declared, in its own ADR.

### Host (`ampi/extensions/host.py`)

`ExtensionHost` is created in `Hub.__init__` as the instance attribute `hub.extensions`.

**One serialised transaction.** A switch, a rescan, a reload of the settings and the hub's start all run one sequence
under the hub's `_reload_lock`:

1. configure the registry from the new config;
2. stop the extensions that were switched off, vanished or changed;
3. reload the drivers;
4. start the extensions that are switched on and not running;
5. send the extension list.

`set_plugin()` does not call the locking `reload_printers()` while it holds the lock.

**Stopping** is ordered:
1. mark the extension stopping and take it out of route, file, tool and list lookups, before any `await`;
2. call `driver_removed` for every driver;
3. cancel and wait for its tracked tasks;
4. call `stop()`.

Every step runs even when an earlier one raised; errors are logged per step.

**Starting** is the reverse order:
1. create the instance and call `start()`;
2. call `driver_added` for every running driver;
3. only then add it to the lookups and to the extension list.

An exception while starting stops the extension again and leaves the error visible as the building block's problem in
the settings. The host does not retry until the next switch or rescan.

**Drivers.** In `_reload_printers()`:
- `driver_removed` runs before each old driver's `stop()`;
- `driver_added` runs after each new driver's successful `start()`.

`Hub.stop()` calls `await self.extensions.stop_all()` before cameras and drivers stop. It takes
`_reload_lock` too, but waits for a reload in progress at most 10 s: a reload that hangs must not keep AMPI
from stopping or from restarting after an update. A flag set first keeps that reload from starting anything
new.

Driver state that outlives an extension instance, such as a quarantined terminal command, stays in the
driver. A new instance reads it there; it does not assume a driver is idle.

**Routes.** `ampi/web.py` registers, with one line (`extensions.add_routes(app)`), two handlers:
- `extension_dispatch` for `/api/ext/{key}/{tail:.*}` and every method;
- `extension_file` for `GET /ext/{key}/{name}`.

The dispatcher:
- answers `404` as JSON (`{"error": …}`) for an extension that is not running, and for a tail no route matches;
- answers `405` as JSON for a wrong method; `HEAD` reaches a GET route only if it declares it, `OPTIONS` gets `204`
  without CORS headers;
- answers `403` as JSON unless the request has full access, or the route is `read_only` and the request has at least
  read access;
- leaves the existing middlewares in place (sign-in, the origin check for writes, error JSON for exceptions).

Route patterns use `{name}` and `{name:regex}` and are compiled at start. Matched values are URL-decoded and
untrusted: a handler that turns one into a path must check it. Funnel requests cannot reach extensions (the
middleware answers `404` to everything but `/mcp`). The request body limit is the application's.

**Files.** `extension_file` serves only names that the running extension's `page()` lists:
- plain file names (no separators, no `.` or `..`, no backslash), from its `web/` folder;
- resolved inside that folder; symlinks and non-regular files are refused;
- typed `text/javascript` or `text/css`;
- sent with `Cache-Control: no-cache` and the security headers;
- full access only.

**Extension list.** A new message type `extensions` carries one entry per running extension with a page: `key`,
`tab` (`id` = `ext-<key>`, `label`, `icon`), `scripts`, `styles` (URLs below `/ext/<key>/`). It is sent:
- in `hello` to pages with full access;
- as a broadcast after each transaction.

It is not a monitor message, so monitoring pages get neither. `client_config()` stays unchanged.

**Assistant tools.**
- In this stage they are read-only. A tool returns data for the model and, optionally, a `card` for the chat; it
  never changes a printer or a setting. Whatever must act goes through the existing `hub.propose()` and
  `hub.perform()` path with AMPI's own actions and its confirmation.
- A tool's name must start with `<key>_`; the host rejects others and duplicates.
- The assistant takes a snapshot of the tools when a turn starts, so an extension switched off mid-turn has no
  handler called.
- Results pass the same size cap as AMPI's own tools.
- Cards reach the chat through three wiring lines:
  1. `Assistant.ask()` collects them into the answer's `cards`;
  2. `Hub.chat()` forwards `cards`;
  3. `chat-assistant.js` hands each card to its extension's renderer, if that extension is active.

**Backups.** `"extensions"` joins `FOLDERS` in `ampi/backup.py`, so `<data>/extensions/` is packed and restored as one
folder: from the command line, by a pending restore and across systems, without discovering any extension. Extension
keys match `KEY_PATTERN` and are portable folder names. Files an extension creates follow the backup's existing rules
(`portable()`): a non-portable file is left out with a warning.

A backup without secrets contains only the folders of built-in extensions (`BUILTIN_KEYS`). These are reviewed to
hold no secrets. The folders of folder and package extensions go only into backups with secrets. A restore from a
backup without secrets keeps the folders of those extensions that are on the system, as it keeps `SECRET_FOLDERS`.

The same rule holds for the database: an extension's tables live in AMPI's database, and a folder or package
extension may keep a secret there.
- A backup without secrets drops every `ext_<key>_*` table and index whose key is not in `BUILTIN_KEYS` from its
  copy of the database.
- If that copy cannot be cleaned, the backup fails and writes no archive. It never falls back to the uncleaned
  database.
- A restore from a backup without secrets keeps the system's own tables of those extensions.
- A backup with secrets carries every table.

**Packaging.** The PyInstaller spec and the package data include `ampi/extensions/*/web/*`. Entry modules of built-in
extensions are hidden imports (`tests/test_packaging.py` checks this).

### The page (`ampi/web/extensions.js`)

A new classic script with the `"use strict";` prologue. It is tagged in `index.html` after `connection-auth.js` and
before `boot.js`, so it exists before the WebSocket opens.

- **An `extensions` message** compares the list with the active set:
  - For each new extension: add a tab button and a `<section id="tab-ext-<key>">`, and load its styles and scripts
    one after another (each `<script>` with `async = false`, the next only after the previous loaded).
  - If a file fails to load: the section says so, the extension stays inactive, and the next `extensions` message
    tries again.
  - For each extension no longer listed: mark it inactive first, call its `dispose()`, then remove its button and
    section, and switch to the overview if that tab was open.
- **Registration.** `AMPI_EXT.register(key, {show, message, card, dispose})` is called once by an extension's script.
  Calls for an inactive key do nothing.
- **Wiring in `connection-auth.js`**, a few lines:
  - `TABS` accepts `ext-<key>` for an active extension;
  - `switchTab()` calls its `show(section)`;
  - `handle()` passes `extensions` messages to `extensions.js`, and `ext` messages to the extension's `message(data)`
    if its key is active.
- **Code that already runs cannot be unloaded.** After the switch-off message no new callback reaches the extension,
  and `dispose()` is where it stops its timers.
- **Translations.** Built-in extensions use AMPI's catalogs with literal `tr()` and `t()` calls.
  - `tests/test_i18n.py` already scans every Python file under `ampi/`.
  - `tests/test_web_i18n.py` is extended to the `web/` folders of built-in extensions, and so is the prologue check.
  - Catalogs shipped by folder or package extensions are a later stage.

### The terminal as the first extension

ADR 0010 stays the design of the terminal. Its parts sit in two places:

| Part | Where |
|---|---|
| Driver capability: types and defaults, the `_terminal_emit()` hook | `ampi/printers/base.py` (core) |
| Command tables shared by driver time-outs and the classifier | `ampi/printers/terminal_common.py` (core) |
| Family modules | `ampi/printers/marlin_terminal.py`, `moonraker_terminal.py` (core) |
| Extension object, chokepoint | `ampi/extensions/terminal/__init__.py`, `service.py` |
| Safety classifier, quick buttons, ring log | `safety.py`, `quick.py`, `log.py` in the extension |
| HTTP routes below `/api/ext/terminal/` | `routes.py` |
| Sent history, table `ext_terminal_sents` | `history.py` |
| Page | `web/terminal.js`, `web/terminal.css` |
| AI suggestion tool and its card | `assistant_tools()` and the page script |
| Settings texts | `<data>/extensions/terminal/settings/` |

A printer that can be talked to directly is a driver capability, so the family modules stay in the core. The
extension imports from the core, never the other way round. A driver keeps no terminal log of its own:
- `_terminal_emit()` returns at once while no sink is installed;
- with a sink it hands the raw line (direction, text, source, command id, time) to the extension;
- the extension keeps one ring log per printer, which survives a driver replacement.

When the extension starts it writes a system entry that the log starts here, so the page knows that earlier traffic
was not recorded.

The terminal's obligations do not change by becoming an extension, and ADR 0011 repeats them so no future send path
skips them:
- every line passes the service's chokepoint;
- every line is classified again right before the driver writes it, through `recheck()`;
- the mapping to `ampi/policy.py` applies;
- the rate limit is 10 sends per minute per client;
- WebSocket batches are bounded;
- every terminal route is full access only, GET included;
- the settings download accepts only its file-name pattern inside its folder.

## Consequences

- The terminal can be switched on and off at run time. An AMPI where it was never switched on imports none of its
  code; drivers only check for a missing sink.
- The same contract carries later features. It also carries extensions from the plugin folder or a Python package,
  which run in AMPI's process with its rights. As ADR 0001 states, such blocks are trusted code; that is why they start
  switched off.
- The facades gain wiring once (one host, two handlers, one browser module, three chat lines), not once per feature.
  `routes.json` gains the two handlers once; the class surface does not change (an instance attribute).
- A page that had an extension open keeps its already loaded scripts until it reloads. They receive nothing after
  the switch-off, and their routes answer `404`.

## Out of scope

- Extensions in their own process.
- A config section and settings form for extensions.
- Translations shipped by folder or package extensions.
- AI tools of extensions that act.
- Dependencies between extensions.
- Extensions that change AMPI's own tabs.
