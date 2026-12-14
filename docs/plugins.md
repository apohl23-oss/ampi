# Building blocks: writing a plugin

AMPI can grow in parts. A **building block** (German: *Baustein*) is a piece of AMPI that comes from outside the
app: a printer driver today, later AI providers, notification channels, voice and image checks. This page is for
people who write one. It describes stage 1 of the plugin API, which covers printer drivers and runs the plugin's
code inside AMPI.

If you only want to install a building block, read [Bausteine](bausteine.md) (German) or the "Building blocks"
section of the README.

## Where building blocks come from

AMPI looks for building blocks in three places:

1. **Built in** – the drivers AMPI ships (Klipper/Moonraker, Bambu Lab, FlashForge, RepRapFirmware, Demo). They are
   registered by AMPI itself and are always enabled unless the user switches one off. Their ids start with
   `printer.`.
2. **The plugin folder** – `<data folder>/plugins/<folder>/plugin.json`, next to the folder's own Python package.
   The settings page shows the exact path. This source also works in the frozen Windows, macOS and Linux builds,
   which cannot install Python packages. This is what the example in `contrib/plugins/example-printer` uses.
3. **A Python package** – an installed distribution that declares an entry point in the group `ampi.plugins` and
   ships a `plugin.json` inside the package. AMPI reads the manifest from the distribution's files (it never
   imports the package to find it). The package's location is shown as `<distribution> <version>`.

A folder plugin brings its own Python package. When AMPI loads it, it appends the plugin folder (the one holding
`plugin.json`) to the end of `sys.path`, so the package name must be unique and must never be the name of an AMPI
or Python module. A package plugin's manifest sits inside the installed package.

The settings page lists every building block it found with its source, switch state and – if something is wrong –
the reason.

## The manifest: `plugin.json`

The manifest is the only thing AMPI reads before the user switches a building block on. It is a JSON object:

```json
{
  "id": "example.virtual-printer",
  "kind": "printer",
  "key": "example-virtual",
  "name": "Example: virtual printer",
  "version": "0.1.0",
  "api": ">=1.0,<2",
  "entry": "ampi_example_printer.driver:VirtualPrinter",
  "description": "A printer that exists only in AMPI.",
  "author": "AMPI contributors",
  "homepage": "",
  "permissions": [],
  "fields": [
    {"key": "nozzle_target", "label": "Nozzle temperature (°C)", "type": "num", "default": 0},
    {"key": "greeting", "label": "Status message", "type": "text", "default": "Hello from a building block"}
  ]
}
```

### Fields and their rules

| Field | Required | Rule |
|---|---|---|
| `id` | yes | Unique across all sources: `^[a-z0-9][a-z0-9._-]{1,63}$`, e.g. `example.virtual-printer`. |
| `kind` | yes | What the building block is. Stage 1 knows `printer`. |
| `key` | yes | The printer `type` AMPI stores, e.g. `example-virtual`: `^[a-z][a-z0-9_-]{1,31}$`. Unique per kind. |
| `name` | yes | Shown in Settings, at most 60 characters. |
| `version` | yes | The plugin's own version, a non-empty string, e.g. `0.1.0`. |
| `api` | yes | The plugin API range it was written for (see below). |
| `entry` | yes | Where the code is: `module.path:Attr`, exactly one `:`, a dotted module path and an identifier. |
| `description` | no | At most 500 characters; shown in Settings. |
| `author` | no | A string. |
| `homepage` | no | A string. |
| `permissions` | no | A list of at most 10 short names matching `^[a-z][a-z0-9_-]{0,31}$` (e.g. `network`). |
| `fields` | no | Only for kind `printer`: at most 20 extra settings for the printer form (see below). |

An invalid manifest stays listed when AMPI can read its id, with the reason, and is never loaded. A manifest whose
`key` is already used by an earlier building block of the same kind (built-ins come first, then folders, then
packages) is listed with that reason and never loaded either.

In stage 1 `permissions` is a declaration shown to the user, not a sandbox: a switched-on building block can do
more than it lists. Say honestly what your plugin needs, so the person switching it on can judge it.

### `fields`: extra settings for a printer

Each entry describes one input in the printer form of that type. Allowed keys:

| Field key | Required | Rule |
|---|---|---|
| `key` | yes | `^[a-z_][a-z0-9_]{0,39}$`, unique, and not one of the generic printer keys `id`, `name`, `type`, `enabled`, `host`, `camera_url`. |
| `label` | yes | The label in the form. |
| `type` | no | One of `text`, `num`, `secret`, `bool`, `select`; default `text`. |
| `hint` | no | A short help text under the input. |
| `options` | for `select` | A list of `[value, label]` pairs with two non-empty strings; required for `select`, not allowed otherwise. |
| `default` | no | A string, number, boolean or `null`. |

A field of type `secret` must use the key `access_code`, `api_key` or `password`, so AMPI masks its value the same
way it masks its own secrets. AMPI stores the values the user enters next to the printer's generic settings, and a
driver reads them from `cfg` in its constructor.

## The plugin API and version ranges

AMPI's plugin API has a version: `API_VERSION = (1, 0)`, shown as `1.0`. Stage 1 is API 1.0.

`api` is a comma-separated range. Every clause must hold; a clause is an operator (`>=`, `>`, `<=`, `<`, `==`)
followed by `MAJOR` or `MAJOR.MINOR`, where `2` means `(2, 0)`:

```json
"api": ">=1.0,<2"
```

That is the usual choice: it works with API 1.0 and later 1.x releases, but not with a future API 2.0. An empty or
unparsable range fits no AMPI. A building block whose range does not include this AMPI's API stays listed with the
reason and is never loaded.

Changes follow semantic versioning: a new optional method raises the minor version, a breaking change the major
version, and a deprecation names the version that removes it.

## The printer driver contract

The manifest's `entry` names a class. It must subclass `ampi.printers.base.PrinterDriver`:

```python
from ampi.printers.base import NotSupported, PrinterDriver

class VirtualPrinter(PrinterDriver):
    kind = "example-virtual"          # must equal the manifest's "key"

    async def run(self) -> None: ...
```

`PrinterDriver.__init__(cfg, on_update)` builds `self.state` (a `ampi.model.PrinterState`) from the printer
configuration `cfg`. Your constructor may call `super().__init__(...)` first and then read your own fields from
`cfg`, and it may fill in static parts of `self.state` (for example `state.can_list_files = False`).

### Methods you must implement

`PrinterDriver` is an abstract class. These methods are required:

| Method | What it does |
|---|---|
| `async run(self)` | Connects to the printer and keeps `self.state` up to date. Fill in the state and call `self.publish()` about once per second. Return only when the connection is lost; raising an exception counts as "connection lost" and AMPI retries with a growing delay. Being cancelled means AMPI stops the driver. |
| `async pause(self)` | Pauses the running print. |
| `async resume(self)` | Resumes a paused print. |
| `async cancel(self)` | Cancels the running print. |
| `async set_temperature(self, heater_id, target)` | Sets the target of one heater. Look it up in `self.state` and check the value; `ampi.printers.base.check_target(self.state, heater_id, target)` does both and raises `PrinterError` for an unknown heater or a value out of range. |
| `async set_fan(self, fan_id, speed)` | Sets a fan, `speed` from 0 to 1. |
| `async heaters_off(self)` | Sets every heater's target to 0. |

`async close(self)` is optional and runs when AMPI stops the driver; close sessions there. Everything else (jog,
homing, extruding, files, camera, storage, object skipping …) has a default that raises `NotSupported`.

### The state you fill in

`self.state` is the vendor-independent model every part of AMPI uses. Important members:

- `online`, `status` (one of `offline`, `standby`, `busy`, `printing`, `paused`, `complete`, `cancelled`,
  `error`), `message`, `error`;
- `heaters` (`ampi.model.Heater`: id, label, kind `nozzle`/`bed`/`chamber`, actual, target, settable, max_temp);
- `fans`, `filaments`, `progress`, `filename`, and the capability flags such as `can_list_files`, `can_control`
  and `can_upload`.

`self.publish()` copies the state to AMPI (it stamps `updated`) and triggers the web interface. Call it whenever
something changed, and at least about once per second while `run()` is active – AMPI's cards, events and
automation rely on fresh state.

### Commands and errors

Raise `NotSupported` with a short English sentence for anything this printer cannot do; AMPI shows the text to the
user. Use `PrinterError` for a command that failed. Do not block the event loop: use `asyncio` for waiting, and
keep the driver's I/O in `run()` and the command methods. Validate values before sending them to the printer: the
helpers in `ampi.printers.base` (`check_target`, `check_jog`, `check_speed` …) do the checks AMPI's own drivers
use.

### Minimal skeleton

```python
import asyncio

from ampi.printers.base import NotSupported, PrinterDriver


class MyPrinter(PrinterDriver):
    kind = "my-printer"              # the manifest's "key"

    async def run(self) -> None:
        self.state.online = True
        self.state.status = "standby"
        self.publish()
        while True:
            await asyncio.sleep(1.0)
            # ... read the printer and update self.state ...
            self.publish()

    async def pause(self) -> None:
        raise NotSupported("This printer cannot pause.")

    async def resume(self) -> None:
        raise NotSupported("This printer cannot resume.")

    async def cancel(self) -> None:
        raise NotSupported("This printer cannot cancel.")

    async def set_temperature(self, heater_id: str, target: float) -> None:
        raise NotSupported("This printer has no settable heaters.")

    async def set_fan(self, fan_id: str, speed: float) -> None:
        raise NotSupported("This printer has no fan.")

    async def heaters_off(self) -> None:
        raise NotSupported("This printer has no settable heaters.")
```

`contrib/plugins/example-printer` is a complete, commented version of this skeleton, with a simulated nozzle and
bed. Copy it as the starting point for your own driver.

## No code runs before the user switches it on

Discovery reads `plugin.json` only. AMPI does not import a plugin module, run its code or put its folder on
`sys.path` before the user switches the building block on in **Settings → Building blocks**. Building blocks that
are not built in start switched off, and switching one on needs the full access token.

## Switched-on building blocks run with AMPI's rights

Stage 1 building blocks run **inside** the AMPI process. A switched-on plugin can do anything AMPI can do: read
the settings and its tokens, open network connections, write files. There is no sandbox. That is acceptable for
drivers a user installs on purpose – and it is why they start switched off and why AMPI asks before switching one
on. Only install and switch on building blocks you trust; code you do not trust has to wait for stage 2, where
building blocks run in their own process and talk to AMPI over a narrow JSON-RPC API.

## Test a plugin locally

1. Copy your plugin folder into `<data folder>/plugins/`. The settings page shows the exact path under
   **Settings → Building blocks**. If the `plugins` folder does not exist yet, create it.
2. In AMPI, open **Settings → Building blocks** and press **Search again**. Your building block appears, switched
   off, with its version, source and description. `ampi serve --demo` is not needed for this.
3. Switch it on, then add a printer of its type under **Settings → Printers**. The fields from `plugin.json`
   appear in the printer form.
4. To try a changed version, replace the folder, press **Search again** and restart AMPI: Python imports a module
   only once per process, so changed code is not picked up while AMPI is running. Switching a building block off
   and on again re-checks the manifest and the switch, not the module.

A small automated test is a good idea too: `tests/test_plugin_example.py` copies the example into a temporary
data folder, discovers it, switches it on and runs a driver against it. The same pattern works for your plugin.
