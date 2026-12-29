# ADR 0009: Split the hub, the web routes and the browser script by area

- Status: accepted, carried out for 0.15.0
- Date: 2026-12-29

## Context

Three files carried most of AMPI, each one flat file: `ampi/hub.py` (2,475 lines, one class `Hub` with 123
methods), `ampi/web.py` (1,929 lines, 155 functions and 121 route registrations in `create_app()`) and
`ampi/web/app.js` (8,555 lines, one classic script). Every change touched one of them, so changes conflicted
with each other, and a review of ten lines meant reading a file of thousands. New functions went into the same
files because there was no other place for them.

The building blocks of ADR 0001–0003 already keep printer drivers, AI and voice providers and webhook formats
apart. This ADR does the same for the code around them: one module per area, and new functions in a module of
their own instead of these three files.

## Decision

Split by area, in steps that only move code. Each step is one commit, changes no behaviour and keeps every name
that other code or a test imports.

### The hub: a package of mixins

`ampi/hub.py` became the package `ampi/hub/`. `ampi/hub/__init__.py` keeps `Hub`, its start and stop, the
reloading of printers, the ticker, the state callback and the few methods tests patch through the package
(emergency stop and queue timing read constants there). The rest are mixins, one per area:

| Module | Area |
|---|---|
| `common.py` | constants, helpers and the logger `ampi.hub` shared by the mixins |
| `queue.py` | the print queue |
| `printcosts.py` | print costs |
| `files.py` | files, AMS and tool slots, the G-code check |
| `events.py` | events, job records, reports and announcements |
| `blocks.py` | building blocks (plugins) |
| `chatgpt.py` | the sign-in with ChatGPT |
| `clients.py` | the conversation and the browser clients |
| `printerstorage.py` | the printers' own storage |
| `actions.py` | locks, proposals, confirmations and carrying out actions |

`class Hub(_QueueMixin, _PrintCostsMixin, …)` lists them; the method resolution order is the same for every
method that existed before.

### The web routes: modules with `add_*_routes(app)`

The handlers moved into `ampi/httproutes/<area>.py` (22 modules: access and auth, the page, state, settings,
printers, queue, files, cameras, filament, AI, phone and push, screen sign-in, backups, light show, records,
integrations, updates, print costs and others). Each contiguous run of route registrations in `create_app()` became one
function of its module, called at exactly the place the run stood, so aiohttp sees every route in the same
order. `ampi/web.py` (about 150 lines) re-exports every moved name as the same object, so `ampi.web.X` still
works for code and tests, and only wires the modules together. The cost routes and the catalogue update
followed in 0.15.1 (`printcosts.py`, `filament.py`): the cost test now replaces `ClientSession` in
`ampi.httproutes.printcosts`, where `costs_rates` reads it, and the catalogue update reads
`aiohttp.ClientSession`, so that replacement reaches every reader.

### The browser script: classic scripts per area

`app.js` became 18 classic scripts (`core-helpers.js`, `connection-auth.js`, `printer-control.js`,
`settings.js`, `filament-spools.js`, `setup-assistant.js`, …) and `boot.js`, the start of the page, which
`index.html` loads last. They stay classic scripts without a build step and share the global scope as before:
the order of the `<script>` tags is the order the code had in `app.js`, so every statement that runs while the
page loads runs in the same order.

## Rules for later changes

- A new function goes into the module of its area, or into a new one; `hub/__init__.py`, `web.py` and `boot.js`
  only wire modules together.
- No `ampi/web/__init__.py`: `ampi/web/` is the folder of the static files.
- A module must not take the name of a global of its package facade (`ampi.hub.plugins` is the plugin register,
  so the mixin is `blocks.py`).
- Moved web code logs as `ampi.web`, moved hub code as `ampi.hub`, so log filters keep working.

## Safety nets

The tests that make a move safe were written before the first move (`0401112`, `f520f0d`):

- `test_module_surface.py`, `test_class_surface.py`: every name `ampi.hub`, `ampi.web` and `Hub` offered before
  still exists, as the same object.
- `test_route_order.py`: method, path and handler of every route, in order.
- `test_undefined_globals.py`, `test_relative_imports.py`, `test_logger_names.py`: no name lost in a move, no
  import that breaks one level deeper, no logger renamed.
- `test_web_syntax.py`, `test_script_tags.py`, `test_js_load.py`: every script parses, `index.html` loads each
  once and in order, and loading the page in Node records the same trace of load-time calls as before
  (`tests/data/js_load_trace.json`).

Every step ran the whole suite on its own commit; the result ran on Windows, macOS and Linux with Python 3.11
and 3.13, and with the Python 3.12 of the Docker image.

## Consequences

- A change in one area touches one module of a few hundred lines. In 0.15.1 `settings.js` gave its fields
  (`settings-fields.js`), its table of contents and search (`settings-nav.js`), backup and restore
  (`backup-restore.js`) and the model choice (`settings-models.js`) their own scripts, loaded right after it:
  they only declare, so the load trace stayed the same. The largest left are `printer-control.js` (about 1,250
  lines) and `settings.js` (about 1,240), most of which is `renderSettings`, one function of about 1,000 lines.
- The updater of a source-folder install copied new and changed files but left removed ones in place until 0.15.0,
  so an old `ampi/hub.py` stayed beside the package and an old `ampi/web/app.js` in the static folder. Neither was
  used: Python imports the package, and `index.html` no longer loads `app.js`. Since 0.15.1 the updater removes the
  files git removed (GitHub's comparison names them), and the first start of a source folder removes the files of
  earlier releases (`LEFTOVERS` in `updater.py`). Installs by pip, pipx, Docker and the installers replace the
  files completely.
- Splitting `printer-control.js` further is possible with the same rules. `renderSettings` cannot be split by
  moving: it needs its sections turned into functions of their own, a change of code with tests of its own.
