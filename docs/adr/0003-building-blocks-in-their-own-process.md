# ADR 0003: Building blocks in their own process (stage 2)

- Status: accepted; built in full on 2026-12-16, every kind (see "Decided on 2026-12-16")
- Date: 2026-12-15

## Context

ADR 0001 split building blocks into two stages. Stage 1 (AMPI 0.5.0, ADR 0001 and 0002) loads a switched-on building
block into the AMPI process: printer drivers, AI providers, webhook formats, speech output and recognition, and image
checks. Such a block runs with AMPI's rights – it can read every setting and token, open any connection and write
any file – which is why blocks from outside AMPI start switched off and switching one on asks first. ADR 0001 left
"code AMPI does not trust" to stage 2: building blocks in their own process, talking to AMPI over a narrow JSON-RPC
API through `hub.perform()`.

Facts that shape stage 2:

- Every kind reaches its code through one place: `Plugin.load()` (directly in `ampi/printers/__init__.py`, through
  `REGISTRY.resolve()` in `ampi/llm`, `ampi/vision.py`, `ampi/voice.py` and `ampi/webhooks.py`).
- Two contracts do not cross a process boundary as they are:
  - `notify`: `build(hook, record, state)` is synchronous and is called inside `Webhooks.send()`. A synchronous call
    to another process would block the event loop.
  - `vision`: the block is created as `cls(vision)` and may use `vision.hub` – all of AMPI (assistant, drivers,
    states, image store). That cannot be handed to another process, and it is exactly what an untrusted block must
    not get.
- The printer contract is wide: `PrinterDriver` has 44 methods, most with a default that raises `NotSupported`;
  `run()` is long-running and pushes state through `publish()`; `upload()`, `download()` and `snapshot()` move bytes
  (G-code files of tens of MB, camera images).
- AI providers call back into AMPI: `run_tool(name, args)` runs one of the assistant's tools.
- AMPI ships as frozen builds (PyInstaller: `ampi.exe`/`ampiw.exe`, macOS app, Linux bundle). They cannot start a
  separate Python, but they can start themselves with a subcommand, as `ampi mcp` already does for stdio.
- **A separate process is not a sandbox.** A child running as the same user can still read `config.json` (access
  codes, tokens) from disk, reach every host on the network and write into the data folder. Process separation alone
  gives crash isolation, time and memory limits and a narrow API – not containment. Containment needs an operating
  system layer on top, and that layer differs per system: Landlock or bubblewrap/seccomp on Linux, AppContainer or a
  restricted token on Windows, nothing current on macOS (`sandbox-exec` is deprecated), a separate container for
  Docker.
- No third-party building block exists yet.

## Decision

1. **Same contract, other side of a pipe.** A building block's code does not change between stage 1 and stage 2. The
   child process imports the block with AMPI's own base classes (`PrinterDriver`, the kind contracts) and runs it; on
   AMPI's side `Plugin.load()` returns a **proxy** that has the same contract and forwards every call. Call sites in
   the hub, the assistant, webhooks, voice and vision stay as they are.
2. **Who decides the runtime.** The manifest may declare `"runtime": ["process"]`, `["inprocess"]` or both (default:
   `["inprocess"]`, today's behaviour). The user's setting decides per block, next to `enabled`:
   `{"<id>": {"enabled": true, "runtime": "process"}}`. Built-ins always run in process. A block from outside AMPI
   runs in its own process by default whenever its manifest allows it; otherwise in process, as today.
3. **Plugin host.** `ampi plugin-host --id <id>` (in frozen builds `ampiw.exe plugin-host …`, without a console
   window) runs one building block: it gets the block's location and its own settings on stdin, imports the block,
   and serves JSON-RPC 2.0 on stdin/stdout, one JSON object per line; stderr goes to AMPI's log with the block's id
   as prefix. One process per building block; several objects of the same block (two printers of one type) are
   handles in that process.
4. **Messages.**
   - AMPI → block (requests): `init`, `create` (kind, settings → handle), `call` (handle, method, arguments),
     `close` (handle), `shutdown`.
   - Block → AMPI (notifications): `publish` (handle, state snapshot), `log`.
   - Block → AMPI (requests, the narrow API): `run_tool` (only during an AI provider's `chat`, through the assistant's
     tool runner and therefore through `hub.perform()` and its approvals), `vision.ask_image` (image and prompt, only
     for `vision` blocks with the permission `ai`). Nothing else: no settings, no tokens, no other printers.
   - Bytes travel as base64. A message is at most 8 MiB; `upload` and `download` move files in chunks of 1 MiB.
5. **Lifecycle.** AMPI starts the process on first use and stops it when the block is switched off, on a rescan and
   when AMPI stops (`shutdown`, then kill after 5 s). A crashed process fails its open calls with `PluginError`
   ("The building block “{name}” stopped: …") and is started again on the next use with a growing delay (1 s, doubling,
   at most 60 s). Every call has a time limit (printer commands 30 s, notify 10 s, tts/stt 60 s, vision 60 s as
   today, ai the provider's `timeout_s`).
6. **Process limits on every system (level A).** Minimal environment (no AMPI variables, `cwd` = the block's
   folder), only the block's own settings (its fields and, for webhooks, the webhook's `secret`), a memory cap and
   kill-on-exit (Windows Job Object, POSIX `setrlimit` and a process group).
7. **Operating system containment (level B), where available.** On Linux with Landlock: read-only access to the
   block's folder and Python's own files, no access to the data folder, network only with the permission `network`.
   Elsewhere AMPI says plainly that the block runs in its own process but is not contained. Docker installs use
   level B like every Linux; AMPI's container never gets the Docker socket.
8. **Contract changes, plugin API 1.1** (minor: existing blocks keep working in process):
   - `notify`: `build` may also be a coroutine function; `Webhooks.send()` awaits an awaitable result. The proxy is
     one.
   - `vision`: a block that declares `"runtime"` with `process` gets a narrow context instead of the hub:
     `ctx.cfg` (the vision section without secrets) and `await ctx.ask_image(prompt, data, mime)` (needs the
     permission `ai`). In process the hub stays available for compatibility.
   - Permissions stop being only declarative for process blocks: `network`, `ai` and `tools` are enforced (level B
     for `network`; `ai` and `tools` by the host API).
9. **Order of kinds**, each its own step with tests and a demo block in `contrib/plugins/`: `notify` (a pure
   function, smallest), `tts`/`stt` (bytes in, bytes out), `vision` (narrow context), `ai` (`run_tool` back into
   AMPI), `printer` (long-running `run()`, state stream, 44 methods, chunked files).

## Decided on 2026-12-15

1. **When.** Stage 2 is built once the first building block from outside AMPI exists – none exists today, and the
   operating system layer (level B) is the part that makes stage 2 worth its cost. It is then built in full: level A
   on every system and level B on Linux (Raspberry Pi, home server and Docker installs); the settings page names the
   level per system. Until then the docs keep saying that switched-on building blocks run with AMPI's rights.
2. **Default runtime.** A block from outside AMPI runs in its own process whenever its manifest allows it (Decision
   2). Rejected: in process by default with process on request (keeps the weaker default), and process always (shuts
   out blocks that need in-process access).
3. **Docker.** No container per building block: it would need the Docker socket inside AMPI's container, a larger
   risk than the block itself. Docker installs use level B like every Linux.

## Decided on 2026-12-16

1. **Built now, in full.** The maintainer lifted the deferral of 2026-12-15 (decision 1 above): stage 2 is built
   before a block from outside exists – level A on every system, level B on Linux – so the first one finds it ready.
2. **Foundation first, kinds after it.** `ampi/plugin_process/` holds the protocol, the host (`ampi plugin-host`),
   the process handling and both levels; `notify` is the first kind and the pattern for the others, which follow in
   the order of decision 9.
3. **Details settled while building the foundation:**
   - The block gets its own settings only. For `notify` that is its fields and the webhook's id, name, format,
     events and secret – never the URL, because the URLs of Discord and Slack webhooks carry their token.
   - On Windows the host joins its Job Object itself (by a random name AMPI passes in `init`): the process AMPI
     starts may be a launcher (a venv's `python.exe` starts the real one), which an assignment by AMPI would miss.
   - Level B rules leave out every folder that holds the data folder (the repository of an editable install does)
     and every other block's folder; the block's own folder may lie inside the data folder.
   - A block that cannot be imported stays failed until it is switched off and on or searched again, as a broken
     block in AMPI's process does; a crash waits 1 s, doubling to 60 s, and starts from 1 s again after 60 s of
     running. A block that misses its time limit is stopped, since it is stuck.
   - On POSIX, stopping a host also kills its process group, so what the block started does not outlive it.
   - Requests back into AMPI (`vision.ask_image`, `run_tool`) are offered only while a call that needs them runs;
     `run_tool` carries a token of its chat, so a block can reach only the tool runner of its own chat.
   - A block that allows its own process gets the narrow `vision` context inside AMPI too, so its code does not
     depend on where it runs. In its own process its `ready()` cannot be asked (vision asks it without waiting);
     there it counts as ready, one with the permission `ai` while the assistant is.
   - `ai`: the time limit of `chat` is four times `timeout_s`, since a chat is a tool loop of several requests that
     the provider limits one by one; `list_models` and `resolve_model` keep `timeout_s`. Errors keep their meaning
     for the fallback chain: a `ProviderError` of the block arrives with its status, and a process that cannot
     serve raises `ProviderError` too.
   - `printer`, the last kind: AMPI's side is a `PrinterDriver` subclass per block. Its `run()` makes the block's
     driver in the host and waits until the process ends; the host runs the driver's own `run()` loop and sends each
     `publish()` as a notification. The proxy chooses a `ref` before `create`, and the first state is sent after the
     answer, so a state can never get lost or overtake the answer that names its handle. A driver made while its
     printer was stopped is closed when its first state arrives, so it does not stay connected next to its
     successor.
   - What the hub asks a driver without waiting (`tool_slots`, `slot_options`, `cache_folder`, `storage_folders`,
     the class attributes) travels with the state when it changed. The six helpers whose answer depends on their
     arguments may return an awaitable for every driver (plugin API 1.1); the hub awaits them, so `describe`,
     `propose` and `slot_choices` became coroutines. Rejected: blocking a synchronous call on an answer from the
     process, which would stop the event loop that reads it.
   - A command the block's class does not override never crosses: the proxy answers as `PrinterDriver` does, in
     AMPI's language. Files travel in pieces of 1 MiB (`$put`, `$take`, `$next`), up to 512 MiB.
   - A block found anew or moved between processes gets a new proxy class, so AMPI also compares the driver's class
     before keeping a driver across a reload; otherwise the old proxy would start the retired process again.

## Consequences

- Building blocks keep one contract; an author tests in process and ships the same code for process mode.
- Every call to a process block costs a round trip (well under a millisecond on stdin/stdout); state snapshots of a
  printer arrive about once per second, as `publish()` does today.
- AMPI's frozen builds gain one subcommand and keep working without a separate Python.
- The settings page shows per block where it runs and how far it is contained.
- Without level B, stage 2 does not protect AMPI's secrets from a hostile block. Docs and the settings page must say
  so instead of calling a process block "safe".
