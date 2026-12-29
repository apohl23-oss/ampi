# Building blocks: writing a plugin

AMPI can grow in parts. A **building block** (German: *Baustein*) is a piece of AMPI that can also come from
outside the app: a printer driver, an AI provider, a notification format, speech output or recognition, or an image
check. This page is for people who write one. It describes plugin API 1.1: a building block runs inside AMPI or,
where its kind and its manifest allow it, in a process of its own (see
[A building block in its own process](#a-building-block-in-its-own-process)).

If you only want to install a building block, read [Bausteine](bausteine.md) (German) or the "Building blocks"
section of the README.

## Where building blocks come from

AMPI looks for building blocks in three places:

1. **Built in** – what AMPI ships: the printer drivers (Klipper/Moonraker, Bambu Lab, FlashForge, RepRapFirmware,
   Demo), the AI providers, the notification formats, the voice providers and the image checks. They are registered
   by AMPI itself and are always enabled unless the user switches one off. Their ids start with their kind, e.g.
   `printer.bambu` or `notify.ntfy`.
2. **The plugin folder** – `<data folder>/plugins/<folder>/plugin.json`, next to the folder's own Python package.
   The settings page shows the exact path. This source also works in the frozen Windows, macOS and Linux builds,
   which cannot install Python packages. This is what the examples in `contrib/plugins/` use: `example-printer`,
   `example-notify`, `example-chime`, `example-question` and `example-offline`.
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
  "api": ">=1.1,<2",
  "entry": "ampi_example_printer.driver:VirtualPrinter",
  "runtime": ["process", "inprocess"],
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
| `kind` | yes | What the building block is: `printer`, `ai`, `notify`, `tts`, `stt` or `vision`. |
| `key` | yes | The value AMPI stores in the setting that chooses it (see the table below), e.g. the printer `type` `example-virtual`: `^[a-z][a-z0-9_-]{1,31}$`. Unique per kind; for `tts`, `stt` and `vision` not a setting of that section (see below); for `printer` not `unavailable`, the kind of the stand-in AMPI shows for a printer without a usable block. |
| `name` | yes | Shown in Settings, at most 60 characters. |
| `version` | yes | The plugin's own version, a non-empty string, e.g. `0.1.0`. |
| `api` | yes | The plugin API range it was written for (see below). |
| `entry` | yes | Where the code is: `module.path:Attr`, exactly one `:`, a dotted module path and an identifier. |
| `description` | no | At most 500 characters; shown in Settings. |
| `author` | no | A string. |
| `homepage` | no | A string. |
| `permissions` | no | A list of at most 10 short names matching `^[a-z][a-z0-9_-]{0,31}$` (e.g. `network`). |
| `fields` | no | At most 20 extra settings for the form of the building block (see below). |
| `runtime` | no | Where it may run: a non-empty list of `"process"` and `"inprocess"`, no value twice. Default `["inprocess"]`. Needs API 1.1 (see [A building block in its own process](#a-building-block-in-its-own-process)). |
| `devices` | no | Printer blocks only: discovery families the block can drive, as `ampi/discovery.py` names them: `moonraker`, `bambu`, `flashforge`, `reprap`, `prusalink`, `octoprint`, `creality`, `elegoo` or `snapmaker2`, each once. Default none; a non-empty value on another kind is rejected. See [Finding a driver locally](#finding-a-driver-locally). |

An invalid manifest stays listed when AMPI can read its id, with the reason, and is never loaded. A manifest whose
`key` is already used by an earlier building block of the same kind (built-ins come first, then folders, then
packages) is listed with that reason and never loaded either.

Inside AMPI `permissions` is a declaration shown to the user, not a sandbox: a switched-on building block can do
more than it lists. In its own process under Landlock `network` is enforced: without it the block opens no TCP
connections. Say honestly what your plugin needs, so the person switching it on can judge it.

### Finding a driver locally

A printer block may list in `devices` (printer blocks only; other kinds must leave it empty) the discovery families (the `type` names of `ampi/discovery.py`) of the
devices it can drive. When the printer search finds a device AMPI has no driver for yet and an installed but
switched-off block lists that family, the search result names the block and the setup page offers to switch it on.
Only the manifest is read for this: no code of the block is loaded or imported before the user enables it. The
search still lists the device as not supported afterwards: the user adds the printer under Settings > Printers
with the block.

### Which setting chooses a building block

| Kind | The setting that names it | Where the values of its `fields` are stored | Built-in keys |
|---|---|---|---|
| `printer` | `printers[].type` | next to the printer's own settings | `moonraker`, `bambu`, `flashforge`, `reprap`, `demo` |
| `ai` | `ai.providers[].kind` | next to the provider's own settings | `openai`, `anthropic` |
| `notify` | `webhooks[].format` | next to the webhook's own settings | `json`, `ntfy`, `discord`, `slack` |
| `tts` | `tts.provider` | in the section `tts.<key>` | `browser`, `openai`, `ssh` |
| `stt` | `stt.provider` | in the section `stt.<key>` | `browser`, `openai`, `ssh` |
| `vision` | `vision.backend` | in the section `vision.<key>` | `ai`, `obico` |

A setting that names a building block which is missing or switched off is never changed: AMPI keeps the value and
says where the user looks why it cannot work (the printer card, the AI's error, the webhook's status, the voice
error, the image check's card).

For `tts`, `stt` and `vision` the key also names the section's dict of your values, next to the section's own
settings. So it may not be one of them: `provider`, `spell_numbers`, `browser_voice` for `tts`; `provider`,
`language` for `stt`; `enabled`, `backend`, `interval_s`, `obico_url`, `obico_token`, `frame_url`, `sensitivity`,
`action` for `vision`. A manifest with such a key is listed with the reason and never loaded.

### `fields`: extra settings

Each entry describes one input in the form of the building block: the printer form of that type, the AI provider,
the webhook, or the voice or image check section. Allowed keys:

| Field key | Required | Rule |
|---|---|---|
| `key` | yes | `^[a-z_][a-z0-9_]{0,39}$`, unique, and not one of the keys AMPI manages for that kind (see below). |
| `label` | yes | The label in the form. |
| `type` | no | One of `text`, `num`, `secret`, `bool`, `select`; default `text`. |
| `hint` | no | A short help text under the input. |
| `options` | for `select` | A list of `[value, label]` pairs with two non-empty strings; required for `select`, not allowed otherwise. |
| `default` | no | A string, number, boolean or `null`. The form starts a field that was never set at this value. |

Keys AMPI manages itself and a field may not use:

| Kind | Reserved keys |
|---|---|
| `printer` | `id`, `name`, `type`, `enabled`, `host`, `camera_url` |
| `ai` | `id`, `name`, `kind`, `enabled` |
| `notify` | `id`, `name`, `url`, `enabled`, `format`, `events`, `secret` (the signature secret) |
| `tts`, `stt`, `vision` | none (the values live in a section of their own) |

A field of type `secret` must use the key `access_code`, `api_key`, `password` or `secret`, so AMPI masks its value
the same way it masks its own secrets. AMPI keeps only plain values (text up to 500 characters, numbers, booleans)
and at most 30 of them; the building block reads them as the section for its kind below describes.

## The plugin API and version ranges

AMPI's plugin API has a version: `API_VERSION = (1, 1)`, shown as `1.1`. API 1.1 added the manifest field
`runtime` and lets a notification format's `build` be a coroutine function; everything written for 1.0 still works.

`api` is a comma-separated range. Every clause must hold; a clause is an operator (`>=`, `>`, `<=`, `<`, `==`)
followed by `MAJOR` or `MAJOR.MINOR`, where `2` means `(2, 0)`:

```json
"api": ">=1.0,<2"
```

That is the usual choice: it works with API 1.0 and later 1.x releases, but not with a future API 2.0. A block
with `runtime` asks for `">=1.1,<2"`: an AMPI with API 1.0 does not know the field and would load it into its own
process. An empty or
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

### Helpers that may wait (API 1.1)

The helpers whose answer depends on their arguments – `mapped_heads`, `slot_proposal`, `filament_mapping`,
`slot_suggestion`, `check_slot` and `upload_path` – may be coroutine functions: AMPI awaits their answer. The other
helpers (`tool_slots`, `slot_options`, `cache_folder`, `storage_folders`) and the class attributes `remaps_gcode`,
`start_needs_mapping` and `detects_spools` must answer at once.

### In its own process

The driver is the same class. The host makes it with the printer's settings and calls its `start()`; from then on it
runs its own `run()` loop as it would inside AMPI, and AMPI's side mirrors it:

- **The state.** Every `publish()` reaches AMPI; several in one turn of the event loop arrive as one. AMPI keeps
  `id` and `name` from the settings and the fields it sets itself (`plate_clear`, `queued`, `preheat`, `job`,
  `watch`, the `spool` of a slot). A field whose value does not fit its type keeps its last value, and AMPI logs that
  once; texts are cut at 4,000 characters, lists at 2,000 entries, and `NaN` or `Infinity` arrives as `None`.
- **What AMPI asks at once** – `tool_slots`, `slot_options`, `cache_folder`, `storage_folders` and the three class
  attributes – the host reads after every `publish()` and sends along when it changed. Their values, like every
  answer, must be JSON values (tuples become lists; the whole-number keys of `tool_slots` and `mapped_heads` are
  fine).
- **The helpers that may wait** are asked in the block's process; the first value of `filament_mapping` returns to
  `start_print` as JSON.
- **Commands your class does not have** never leave AMPI: it answers them as `PrinterDriver` does, in the user's
  language. `NotSupported` from your driver stays `NotSupported`; any other exception reaches AMPI as a
  `PrinterError` with its text.
- **Files** – `upload`, `download`, `snapshot`, `thumbnail` and `read_storage` – move in pieces of 1 MiB, up to
  512 MiB per file. `stale_image_time` comes along with each camera image.
- **A new language** calls `refresh()` in the block's process.
- **A crash or a hang** takes the printer offline with the reason on its card. When the process is back, AMPI makes
  the driver anew – constructor, `start()`, `run()` – so keep nothing you need across that in memory alone.
- **Under Landlock** the driver reaches the printer only with the permission `network`, and it cannot write files.

## The AI provider contract

An `ai` building block supplies the model behind one entry of `ai.providers`. The entry object is a class; AMPI
creates it as `cls(cfg, settings)`, where `cfg` is the provider entry and `settings` the whole `ai` section (so a
provider may also read shared values such as `timeout_s` or `max_tokens`). It must have three coroutines:

```python
async def chat(self, system, history, user_text, tools, run_tool, images=None) -> str
async def list_models(self) -> list[dict]       # [{"id": ..., "name": ...}], optionally "running"
async def resolve_model(self) -> str            # the model a chat would use, not empty
```

- `history` holds `{"role": "user" | "assistant", "content": str}` entries, `tools` is a list of
  `{"name", "description", "parameters"}` or `None`, `await run_tool(name, args)` returns a dict whose `"error"` key
  marks a failed call, and `images` is a list of `(bytes, media_type)` pairs. The provider runs the tool loop itself
  and returns the final text.
- Raise `ampi.llm.ProviderError(message, status=None)` when the provider cannot answer: the fallback chain then asks
  the next active provider, and the final error names every provider with its reason. Any other exception from
  `chat` ends the chain for that question and reaches the user as it is.
- An exception from the constructor counts as a `ProviderError`, so a bad setting does not take the other providers
  down.

AMPI keeps `id`, `name`, `kind` and `enabled` of the entry; every other value belongs to the building block and is
kept as it is (plain values only, see `fields`). `model`, `base_url` or `effort` are ordinary fields of yours: the
rules AMPI applies to them for its own providers do not apply to a building block. The settings page offers the
block in the provider's kind select and with an **Add <name>** button of its own.

In its own process the contract stays the same, with three differences:

- `settings` is the `ai` section without `providers`: a block never sees the other providers and their keys.
- Tools need the permission `tools`. With it `run_tool` reaches AMPI's tool runner during a `chat` – a tool that
  would change something only prepares the action, and the user confirms it. Without it `tools` is `None` and
  `run_tool` returns `{"error": …}`.
- AMPI makes a new object for every call. A `ProviderError` (one from the constructor included) arrives as a
  `ProviderError` with its status, and so does every reason the process cannot serve – it cannot start, stopped,
  did not answer in time – so the fallback chain asks the next provider. Any other exception reaches the user with
  its text.

`contrib/plugins/example-offline` is a complete example: a provider without a language model that answers status
questions through `run_tool`.

## The notification format contract

A `notify` building block builds the request one webhook sends. The entry object is a callable:

```python
def build(hook: dict, record: dict, state: dict | None = None) -> tuple[bytes, dict]
```

Since API 1.1 `build` may also be an `async def`; AMPI waits for it at most 12 seconds.

- `hook` is the webhook entry, with your fields and the webhook's `secret`. In its own process the block gets only
  the webhook's `id`, `name`, `format`, `events`, `enabled` and `secret` and its own fields – never the `url`,
  because the addresses of Discord and Slack webhooks carry their token.
- `record` is the event: `printer_id`, `printer_name`, `kind`, `severity`, `text`, `action`, `ts`, `image`, and
  `job` and `queue` when the event belongs to a print or a queue entry.
- `state` is a short snapshot of the printer (`status`, `filename`, `progress`, `remaining_s`, `elapsed_s`) or
  `None`.
- Return the body as UTF-8 `bytes` and a header dict with at least `Content-Type`. AMPI makes the POST to the
  webhook's `url`.

A format that cannot be used is not sent. The webhook's status and the answer of **Send test** say why: no
building block for the format, switched off, its loading or runtime error, or – when the object is not callable or
returns something else than `(bytes, dict)` – that it does not provide a notification format.

## The speech output and recognition contract

`tts` and `stt` are two kinds: a key may exist in both. The entry object is a class that AMPI creates without
arguments:

```python
async def synthesize(self, cfg: dict, text: str) -> tuple[bytes, str] | None    # kind tts
async def hear(self, cfg: dict, wav: bytes, language: str) -> str               # kind stt
```

- `cfg` is your section, `tts.<key>` or `stt.<key>`.
- `synthesize` gets the text after AMPI's number spelling and returns the audio and its media type (`audio/wav`,
  `audio/ogg`, `audio/flac`, `audio/mpeg`), or `None` to let the browser speak.
- `hear` gets a WAV recording (16 kHz, mono, 16 bit) that AMPI has already checked, and the configured language or
  AMPI's own. It returns the recognised text.
- Raise `ampi.voice.VoiceError` with a message for the user. Any other exception becomes a `VoiceError` with its
  text. `ssh_argv`, `run_ssh`, `audio_type` and the HTTP helpers `_auth` and `_base` stay importable from
  `ampi.voice`; `ampi/voice_providers.py` shows how the built-ins use them.

The **Speech output** and **Speech recognition** settings and the endpoints `/api/tts` and `/api/stt` answer with
the error. Announcements still fall
back to the browser's voice, so none is lost.

## The image check contract

A `vision` building block looks at the camera image of a running print. The entry object is a class; AMPI creates
it as `cls(vision)` for every check, where `vision.cfg` is the `vision` section and `vision.hub` the rest of AMPI
(assistant, printers, states):

```python
async def check(self, data: bytes, mime: str) -> dict
def ready(self) -> bool          # optional, default True
```

`check` returns one of two result shapes; extra keys are allowed:

```python
{"visible": bool, "failure": bool, "confidence": float, "reason": str}   # judged like the AI check
{"score": float, "boxes": int}                                          # judged like Obico
```

- The AI shape warns when `visible` and `failure` are true and `confidence × sensitivity` is at least 0.7, twice in
  a row after the five-minute warm-up. The score shape is smoothed and alarms above 0.78, again only after falling
  below 0.38.
- An answer in neither shape is a failed check, not "no failure". So is an exception (its text is shown) and a check
  that takes longer than 60 seconds.
- `ready()` returning False pauses the checks without a message, as the AI check does while the assistant is off.
  AMPI creates an object for every check and every `ready()` question: keep `__init__` and `ready` cheap.

The printer card shows every failed check. When the chosen check cannot run at all – no building block, switched
off, broken – the card of a printing printer says so, and **Check now** gives the same reason.

### The narrow context (API 1.1)

A block whose `runtime` lists `"process"` is created as `cls(ctx)` instead of `cls(vision)` – in its own process and
inside AMPI alike, so its code does not depend on where it runs. `ctx` holds only:

- `ctx.cfg` – the general settings of the image check (`enabled`, `backend`, `interval_s`, `sensitivity`, `action`)
  and the block's own section under its key. Never the Obico token or another block's fields.
- `ctx.language` – AMPI's language, e.g. `"de"`.
- `await ctx.ask_image(prompt, data, mime)` – one question about one image to AMPI's active AI providers, in their
  order (with image input, at most 400 tokens); it returns the answer's text. It needs the permission `ai`;
  without it AMPI refuses, and the check fails with that reason. AMPI makes the image smaller first, as for its own
  AI check.

There is no `ctx.hub`. Inside AMPI such a block's `ready()` is asked as before. In its own process it cannot be,
because AMPI asks it every few seconds without waiting: there the block counts as ready – one with the permission
`ai` while the assistant is, like the built-in AI check. `contrib/plugins/example-question` is a complete example.

## No code runs before the user switches it on

Discovery reads `plugin.json` only. AMPI does not import a plugin module, run its code or put its folder on
`sys.path` before the user switches the building block on in **Settings → Building blocks**. Building blocks that
are not built in start switched off, and switching one on needs the full access token.

## A building block in its own process

Inside AMPI a switched-on building block can do anything AMPI can do: read the settings and their access codes,
open network connections, write files. That is acceptable for blocks a user installs on purpose – and it is why
they start switched off and why AMPI asks before switching one on.

In its own process the block runs as a separate program, `ampi plugin-host --id <id>`, and talks to AMPI over a
narrow JSON-RPC API. A crash, a hang or a memory leak then ends that process, not AMPI. On Linux with Landlock the
process is also kept away from AMPI's data folder, which holds the settings, access codes and tokens.

### Which kinds can run in their own process

Every kind: `printer`, `ai`, `notify`, `tts`, `stt` and `vision`
([ADR 0003](adr/0003-building-blocks-in-their-own-process.md)).

### Where a building block runs

- Built-in building blocks always run inside AMPI.
- A building block from outside runs in its own process when its `runtime` lists `"process"` and its kind can run
  there, otherwise inside AMPI.
- When `runtime` lists both, the user chooses under **Settings → Building blocks**. AMPI stores the choice next to
  the switch: `"plugins": {"<id>": {"enabled": true, "runtime": "process"}}`.
- A manifest without `runtime` means `["inprocess"]`. Inside AMPI a block's module is imported once per AMPI
  process: a change to its code takes effect only after AMPI restarts, and a module that crashes Python or calls
  `sys.exit()` while it is imported ends AMPI itself.

**Recommended:** list `"process"` in `runtime` (it needs API 1.1), above all while you develop a block. In its own
process a changed module takes effect after **Search again**, the next time the block is used, and a crash, a hang
or an exit while it is imported ends only that process.

Under its name the settings page says where a block runs, whether it is contained, its process id and memory
limit while it runs, and why it stopped when it did.

### What the block gets

- **Its own settings only.** For `printer` that is the printer's `id`, `name`, `type`, `enabled`, `host` and
  `camera_url` and the block's own fields; for `notify` the webhook's `id`, `name`, `format`, `events`, `enabled`
  and `secret` and the block's own fields, never the `url`; for `tts` and `stt` its section `tts.<key>` or
  `stt.<key>`; for `vision` the narrow context described in [the image check contract](#the-image-check-contract);
  for `ai` its provider entry and the shared `ai` settings without the provider list, which holds the other
  providers' keys.
- **A minimal environment:** `PATH`, the temporary folder, the language and on Windows the system variables. None
  of AMPI's own variables, and no `HOME`.
- **Its own folder** as the working folder, put on `sys.path` like inside AMPI.
- **Its output goes to AMPI's log.** Records of the `logging` module and lines on stderr appear under the logger
  `ampi.plugin.<id>`; `print()` goes there too and cannot disturb the protocol.
- **Values as JSON, plus bytes.** Arguments and answers are JSON values; `bytes` travel too. A message is at most
  8 MiB: a call whose arguments or answer would be larger fails.

### Limits

- **Time.** Each call has a limit for its kind: 10 seconds for `notify`, 60 seconds for `tts`, `stt` and
  `vision`, 30 seconds for a printer command and to make a printer driver, 10 minutes for a printer's file (each
  piece of it) or file list; for `ai` the shared `timeout_s` for `list_models` and `resolve_model` and four times that for `chat`,
  which is a tool loop of several requests. A block that misses it is stuck and is stopped; the next use starts it
  again.
- **Memory.** On Windows the process may commit at most 2 GiB (a Job Object); on Linux and macOS its address space
  is limited to 4 GiB (macOS does not always enforce it).
- **Crashes.** After a crash AMPI waits 1 second before the next start, doubling up to 60 seconds; after 60 seconds
  of running the wait starts at 1 second again. A block that cannot be loaded at all (its module fails to import,
  or the entry is not what its kind needs) stays stopped until it is switched off and on or found again with
  **Search again**.
- **It ends with AMPI.** On Windows the Job Object ends the process when AMPI ends, even when AMPI is killed; on
  Linux the kernel does; everywhere a block ends when its input from AMPI closes. When AMPI stops a block on Linux
  or macOS, it also ends what the block started.

### Containment: level A and level B

| | Level A: Windows, macOS, Linux without Landlock | Level B: Linux with Landlock (kernel 5.13 or newer) |
|---|---|---|
| A crash, a hang, a memory leak | hits only the block's process | hits only the block's process |
| AMPI's data folder (settings, access codes, tokens) | **readable** | not readable |
| Other files | like any program of the same user | read: its own folder, Python and the system libraries; write: nothing |
| Network | open | TCP only with the permission `network` (kernel 6.7 or newer); otherwise open |
| The settings page says | "not contained" | "contained (Landlock)" |

Level A is no sandbox: a block that wants to read AMPI's access codes can, like any program of the same user. Only
level B keeps them from it. So whatever the level, only switch on building blocks you trust.

Under level B a block cannot write files, not even temporary ones; keep what you need in memory. Everything it
needs to know comes with its settings and its calls.

### The protocol

You never write it yourself: the host imports your module and turns AMPI's calls into calls of your object. For
debugging: `ampi plugin-host --id <id>` reads JSON-RPC 2.0 messages, one per line, on stdin and answers on stdout.
AMPI sends `init` (id, kind, entry, location, permissions and the limits), then `create`, `call` and `close` for the objects
of its kind, and `shutdown` at the end; the block sends `log`. Bytes travel as `{"$b64": "…"}`. The protocol is
internal and may change with the API's minor version.

## Test a plugin locally

1. Copy your plugin folder into `<data folder>/plugins/`. The settings page shows the exact path under
   **Settings → Building blocks**. If the `plugins` folder does not exist yet, create it.
2. In AMPI, open **Settings → Building blocks** and press **Search again**. Your building block appears, switched
   off, with its version, source and description. `ampi serve --demo` is not needed for this.
3. Switch it on, then choose it where its kind is set up: a printer of its type under **Settings → Printers**, an
   AI provider, a webhook format, a voice provider or the image check engine. The fields from `plugin.json` appear
   in that form.
4. To try a changed version, replace the folder and press **Search again**. A block in its own process then starts
   a new process with the new code the next time it is used; switching it off and on does the same. Inside AMPI a
   changed module needs a restart of AMPI: Python imports a module only once per process, and switching off and on
   re-checks the manifest and the switch, not the module. A module that failed to load is tried again after
   **Search again**. The list under **Settings → Building blocks** says both: under a block inside AMPI that a
   change needs a restart, and under a block whose module could not be loaded why it could not.

A small automated test is a good idea too: `tests/test_plugin_example.py` copies the examples into a temporary
data folder, discovers them, switches them on and runs a driver, a notification, an announcement, an image check
and a chat against them – the format in its own process and inside AMPI. The same pattern works for your plugin.
