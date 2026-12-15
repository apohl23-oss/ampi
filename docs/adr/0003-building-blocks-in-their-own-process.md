# ADR 0003: Building blocks in their own process (stage 2)

- Status: accepted, deferred – built when the first building block from outside AMPI exists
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

## Consequences

- Building blocks keep one contract; an author tests in process and ships the same code for process mode.
- Every call to a process block costs a round trip (well under a millisecond on stdin/stdout); state snapshots of a
  printer arrive about once per second, as `publish()` does today.
- AMPI's frozen builds gain one subcommand and keep working without a separate Python.
- The settings page shows per block where it runs and how far it is contained.
- Without level B, stage 2 does not protect AMPI's secrets from a hostile block. Docs and the settings page must say
  so instead of calling a process block "safe".
