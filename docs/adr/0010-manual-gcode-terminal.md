# ADR 0010: A manual G-code terminal for Marlin, Klipper and RepRapFirmware

- Status: accepted (owner decision of 2026-12-30); built step by step for 0.16.0 as AMPI's first extension
  ([ADR 0011](0011-extensions.md)): switched off until the user switches it on. RepRapFirmware is designed here but
  postponed until a bench board runs RepRapFirmware.
- Date: 2026-12-30

## Context

Owners of Marlin, Klipper and RepRapFirmware printers regularly need a G-code console: read and change settings
(`M503`, `M500`, `M501`, `M502`), level the bed (`G29`, `M420`), set up a probe (`M851`, `M48`, `M280`, `G30`),
change fans, feed rate and flow, or send any other firmware command. Today they leave AMPI for a separate tool to do
this. AMPI 0.16.0 gets a **Terminal** page for

- **Marlin over USB** (the driver of ADR 0007),
- **Klipper through Moonraker**,
- **RepRapFirmware**, first in SBC mode (DuetSoftwareFramework), the standalone HTTP mode only after a bench test.

Bambu Lab and FlashForge printers get no terminal: they have no reply channel per command. OctoPrint and PrusaLink
get none in 0.16.0.

A console that sends arbitrary text to a printer is the most dangerous page AMPI can have: one wrong line moves an
axis into a print, heats an empty nozzle, overwrites the stored settings or, on Klipper, runs a shell command. The
design therefore puts one safety classifier and one chokepoint in front of every line, and it is honest about what
the firmware confirmed and what it did not.

### Facts from the bench

Recorded on two Marlin boards (2.1 and 1.0) before this decision:

- Marlin answers each ordinary command with one **untagged** `ok`; AMPI keeps at most one command outstanding
  (ADR 0007).
- Marlin 1.0 sends no `Cap:` lines and no busy keep-alive, so a long `G28` or `G4` is silent until its `ok`. It
  treats **any capital `N`** in a line as a line number, also inside the text of `M117`/`M118`.
- On Marlin 1.0, `M112` only answers `ok` and does not halt. `M108` does not exist there either: it is answered
  `ok` and does nothing, so an `M0` without a time-out ends only by the click on the printer's display or a reset,
  and every later line waits behind it. On Marlin 2.1, `M0` followed by `M108` produces two `ok`s; an `M0` that
  ends by its own time-out sends its `ok` without `prompt_end`.
- `M999` on Marlin 1.0 answers `Resend: 1` and two `ok`s, and it empties the receive buffer: a line that arrives
  before those answers is lost or cut short.
- The old-form MINTEMP halt of Marlin 1.0 (`Error:0`, `: Extruder switched off. MINTEMP triggered !`,
  `Error:Printer stopped due to errors…`) keeps answering reads until `M999`. It refuses `G0`–`G3` with the same
  stop text without the `Error:` prefix, plus `ok`. Other commands keep running: a command that runs when the halt
  fires still sends its `ok` at its normal end (bench test of 2026-12-31).
- `M501` without stored settings silently resets the RAM settings to the firmware defaults. `G29` on 2.1 stores the
  mesh by itself.

From the firmware documentation:

- Klipper's `gcode/script` returns when the script has finished. Its output arrives untagged as
  `notify_gcode_response`. `SAVE_CONFIG` and `FIRMWARE_RESTART` abort a running print.
- RepRapFirmware standalone (`rr_gcode`) only queues the command; the reply has to be fetched with `rr_reply`. In SBC
  mode `/machine/code` returns the reply.

### Owner decisions (2026-12-30)

- While printing or paused only reads, live tuning (fans, feed rate, flow, display text, Z babysteps up to 1 mm),
  `M108`/`M876` to continue a job that waits for the user, and an exact `M112` line are allowed. SD-card commands
  `M20` to `M30` are refused then, the bare `M20` listing included; `G4` counts as motion and `M116` as heating.
- RAM settings (`ram_write`, for example `M211 S0`, software endstops off) are refused while paused as well, not
  only while printing.
- `RUN_SHELL_COMMAND`, RepRapFirmware `M587` (Wi-Fi credentials) and `M28` (writing a file to the card through the
  console) are refused in every state.
- A capital `N` on Marlin 1.x (or when the version is unknown) is refused with a suggested fix, never sent "anyway".
- The AI assistant may suggest a command, but it never sends one.
- The settings backup (`M503` saved as text) is in 0.16.0; replaying it is not.
- The terminal is an extension that starts switched off, with one switch for all of AMPI (ADR 0011). It is meant
  mostly for older printers.
- Demo printers follow the same rules and confirmations as real ones; only their replies are simulated (2027-01-01,
  after the demo walk-through showed `G28` accepted on a printing demo printer while the badge said "refused").

## Decision

The terminal is built from new modules, one per area (ADR 0009). What a driver needs to talk to its firmware
directly is a driver capability and lives in the core; everything else is the extension `terminal`
(`ampi/extensions/terminal/`), hooked in through the extension host of ADR 0011. Neither the facades nor the page's
fixed tabs learn about the terminal.

| Area | Module | Where |
|---|---|---|
| Driver capability: types, defaults, `_terminal_emit()` | `ampi/printers/base.py` | core |
| Command tables shared by driver time-outs and the classifier | `ampi/printers/terminal_common.py` | core |
| Family logic | `ampi/printers/marlin_terminal.py`, `moonraker_terminal.py`, `reprap_terminal.py`, demo helper (wiring in `marlin.py`, `moonraker.py`, `reprap.py`, `demo.py`) | core |
| Extension object | `ampi/extensions/terminal/__init__.py` | extension |
| Chokepoint | `service.py` | extension |
| Safety classifier (pure) | `safety.py` | extension |
| Quick buttons (pure data) | `quick.py` | extension |
| Ring log per printer | `log.py` | extension |
| HTTP routes below `/api/ext/terminal/` | `routes.py` | extension |
| Sent history (table `ext_terminal_sents`) | `history.py` | extension |
| Page | `web/terminal.js`, `web/terminal.css` | extension |
| AI suggestion | the extension's `assistant_tools()` and its page script | extension |
| Settings texts | `<data>/extensions/terminal/settings/` | extension data |

### 1. The capability on `PrinterDriver`

`ampi/printers/base.py` gains three types:

- `TerminalInfo` (frozen) describes a terminal: `family` (`marlin`, `klipper`, `reprap`), `transport` (`usb`,
  `moonraker`, `rrf-http`, `rrf-sbc`, `demo`), `keepalive`, `emergency_parser` and `marlin_1x_line_number` (each
  `True`, `False` or `None` for unknown; never inferred from a merely non-empty capability list), `multi_line`,
  `max_line_length`, `max_reply_lines` and `simulated`.
- `TerminalReply` is the outcome of one line: `ok`, `error`, `timeout`, `not_confirmed`, `disconnected`, `busy`,
  `halted`, `aborted` or `superseded`, with every reply line in wire order, an error key and the elapsed time.
  "Queued" is a display state only, never an outcome.
- `TerminalEntry` (frozen, in the extension's `log.py`) is one line of the ring log: `seq`, `time`, `direction`
  (`sent`, `received`, `system`), `text`, `source` (`manual`, `ampi-poll`, `autoreport`, `firmware-event`, `system`,
  `unattributed`) and `command_id`.

Every driver gets the defaults "no terminal": `terminal_info()` returns `None` and `send_terminal()` raises
`NotSupported`. A terminal-capable driver implements:

- `send_terminal(line, *, command_id, timeout=None, recheck=None)` sends **one** line that the service took from a
  verdict's normalised lines, never a blob.
  - A second call while one runs returns `busy` at once, checked before any `await`.
  - `recheck()` is called after the driver holds its slot or lock and right before it writes. A non-empty result
    means: write nothing, return `aborted` with that key.
  - After a timeout or a lost reply the driver never resends. The command goes into quarantine:
    `terminal_quarantined` stays true, and new lines get `busy`, until fresh evidence or a reconnect proves the old
    command finished.
- `terminal_stopped` reports the Marlin 1.0 old-form stopped state.
- `terminal_commands()` returns the command names the firmware reported (Klipper).
- `terminal_macros(max_age_s)` returns the user macros that run instead of a built-in command of the same name
  (Klipper `gcode_macro` objects), fetched again when the cached list is older than `max_age_s`.

Every line a terminal-capable driver sends or receives goes through `_terminal_emit(direction, text, source,
command_id)`, AMPI's own polls included (source `ampi-poll`). While the extension runs, it has installed
`terminal_sink` and gets each line with its time; it keeps one ring log per printer, which survives a driver
replacement. While no sink is installed, `_terminal_emit()` returns at once and nothing is kept. Drivers and the
extension write **keys, never prose**, into error fields and system entries (`safety.…` from the classifier,
`terminal.…` for driver and service conditions); the route module and the page translate them.

Demo drivers offer a simulated terminal: canned replies, no change of the demo state, a descriptor marked simulated.
They are classified like every other printer (owner decision of 2027-01-01): the same refusals and confirmations, so
the demo shows what a real printer would get. The printing Klipper demos show the refusals; the demo Marlin printer is
idle after Connect and shows motion, settings and their confirmations. Only the two built-in demo classes count as
demo drivers for the family lookup; a plugin driver that merely claims to be simulated gets nothing from the claim.
Plugin drivers are always classified by the family their `kind` maps to, whatever their descriptor says.

Across the plugin-process boundary (ADR 0003) the terminal is one more command plus a trait: the descriptor is
fetched by RPC when the page asks for it, a block without a terminal still publishes as before, and a long command
uses an accepted-command call (the host answers at once and reports the final reply later), so an expected wait of
minutes never trips the process time-out.

### 2. The safety classifier (`ampi/extensions/terminal/safety.py`)

A pure module: no I/O, no clock, no translations. `classify(blob, family, state, caps, *, stale, locked)` returns a
`Verdict` with `level` (`allow`, `warn`, `confirm`, `refuse`), `klass`, `reason_key`, `normalised_lines` (the
**only** lines ever sent), `suggested_lines` (fixes that must be classified again before use) and flags
(`long_running`, `expect_extra_ok`, `had_checksum`, `missing_value`, `paste`, `continues_waiting_job`). The
strictest result wins across all lines and rules. `family_of(kind)` is the only mapping from a printer kind to a
family; anything else is refused.

**Classes.** Every command falls into one of eleven classes: `read`, `live_tune`, `heat`, `ram_write`,
`persistent_write`, `motion`, `probe_level`, `sd_file`, `firmware_restart`, `emergency`, `unknown`. Shell commands
and credentials have their own refuse-always classes.

**States.** The service maps the printer to `idle`, `printing`, `paused`, `halted` (firmware shutdown or error),
`stopped` (Marlin 1.0 old-form halt) or `offline`; an unknown or busy status counts as `printing`. The levels per
class and state:

| Class | idle | printing | paused | halted | stopped | offline |
|---|---|---|---|---|---|---|
| read | allow | allow | allow | allow | allow | refuse |
| live_tune | allow | allow | allow | warn | refuse | refuse |
| heat | warn | refuse | refuse | warn | refuse | refuse |
| ram_write | warn | refuse | refuse | warn | refuse | refuse |
| persistent_write | confirm | refuse | refuse | confirm | refuse | refuse |
| motion | allow | refuse | refuse | warn | refuse | refuse |
| probe_level | warn | refuse | refuse | warn | refuse | refuse |
| sd_file | warn | refuse | refuse | refuse | refuse | refuse |
| firmware_restart | confirm | refuse | refuse | warn | refuse | refuse |
| emergency | allow | allow | allow | allow | allow | allow |
| unknown | confirm | refuse | refuse | refuse | refuse | refuse |

In `stopped` the exact recovery line `M999` is the one write that passes (with a warning). In `halted` the firmware
itself refuses motion and heating until it is restarted; the warning says so. Offline, only an emergency stop is
attempted, and its outcome is reported as unconfirmed.

**Unknown commands** are refused while printing, paused, halted, stopped or offline and need a confirmation when
idle ("AMPI does not know what this line does"). A name in the Klipper macro list (or an RRF macro name) counts as
unknown even when it matches a built-in command, because the firmware runs the macro body.

**Refused in every state**, after the line is brought into canonical form so that lower case, glued or
zero-padded variants cannot slip through: `RUN_SHELL_COMMAND`, RepRapFirmware `M587`, any `M28` in any line of a
blob (the whole blob is refused). A refused line is never stored as typed: the ring log, the sent history and backups
keep only its reason key.

**Normalisation.** In this order:

1. A raw line longer than the transport's limit (Marlin 255, Moonraker 512, RepRapFirmware 255 characters) is
   refused before anything else, never cut silently.
2. The blob is split at CR, LF or CRLF. Non-ASCII, control and zero-width characters are refused. A blob has at most
   200 lines and 16 384 characters.
3. Whitespace is trimmed; empty and comment-only lines add nothing. A blob of nothing but comments is allowed and
   sends nothing.
4. `;` comments are removed in every family. RepRapFirmware `( … )` is a comment only at a token boundary; any other
   form is an unparsed parameter.
5. A second command in one line is detected before anything is split, case-insensitively and in glued forms
   (`M104S200`, `S200G28`, `M106 S255 SAVE_CONFIG`). While printing or paused such a line is refused; when idle it
   is split and the strictest part wins. The text of `M117`/`M118` and `RESPOND MSG="…"` is text, not commands.
6. Checksums: exactly one trailing `*<digits>` with a correct XOR is accepted and removed; every other `*` anywhere
   in a line is refused.
7. A leading line number (`N42`, `n42`) is refused. On Marlin 1.x, or when the version is unknown, any remaining
   capital `N` is refused with a suggestion (lower-case `n` in `M117`/`M118` text).
8. The command word is brought into canonical form (`g28`, `G028` → `G28`; `G38.2` keeps its suffix). A spaced form
   such as `G 28` is refused.
9. Parameters: a parameter letter triggers its class with or without a value, so `M211 S` or `M851 Z` is a write,
   not a read. Numbers must be plain decimals: exponents, hex, `nan` or two dots are refused in every state.
   Unparsed junk in parameters is a warning when idle; `M20` with any parameter is refused everywhere.

**More than one line while printing or paused is refused**, even when every single line would be allowed. When idle,
the service sends the lines one by one and classifies **each again right before it is sent**; the blob verdict is never
reused for later lines.

**Firmware traps**: `M501` always needs a confirmation (it replaces the RAM settings, and resets them to defaults
when nothing is stored); `M112` is always allowed as an emergency, and its note depends on whether the firmware has
an emergency parser; `M999` expects an extra `ok`; the long-running commands (`G28`, `G29`, `G30`, `G32`, `G4`,
`M48`, `M109`, `M190`, `M303`, `M600`) come from one table that the drivers' time-outs share.

### 3. The families

Rules for every family:

- One command at a time per printer, enforced by a gate checked before any `await`. The only exceptions are an exact
  single-line `M112` (the driver's emergency stop) and `M108` while Marlin waits in `M0`/`M43 W`.
- After the driver holds its slot or lock it calls `recheck()`: the service reads the printer state again and classifies
  the line again with that fresh state. Any change of state, of the driver object or a stricter verdict aborts the
  write. A classification the page asked for earlier is only a badge.
- Time-out, disconnect or a replaced driver put the command into quarantine; a timed-out command never licenses the
  next line.
- Reply buffers have a line and a byte limit; what is cut is announced by a system entry.
- One race stays and is stated on the page, not hidden: a print started from outside between the last check and the
  moment the firmware executes the line.

The page shows a line as *queued* while it is written but the firmware has not answered, and *running* from the first
reply or busy line on.

**Marlin over USB** (`ampi/printers/marlin_terminal.py`):

- The terminal uses the driver's one ordinary command slot and never writes the port itself. Polls skip their turn
  while a manual command runs.
- The reply state machine takes a time-out per command. The defaults are 10 s of silence, 60 s overall and a 20-minute
  ceiling. Homing, levelling, probing and `M600` have long rows, and heat waits and `M303` up to 30 minutes. Without
  a known busy keep-alive, the long commands get silent rows of 10 to 15 minutes.
- Where the firmware sends an extra `ok` (after `M999`, after `M108` ends a wait), the slot drains it. The `ok` that
  follows `Resend:` closes the rejected line itself. Every writer waits until the expected acknowledgements are
  consumed, polls and control sequences included. There is no timer for this: a late duplicate `ok` must never
  complete the next command.
- The Marlin 1.0 old-form halt sets `terminal_stopped`. The port stays open, reads and the `M999` recovery remain
  possible, and the flag clears only after a drained `M999` or a reconnect. A command that was running when the halt
  fired is reported as halted at once, but the slot stays owned until its `ok` arrives, bounded by that command's
  own time-out row; reads and `M999` work once it has ended. If that row expires, the reply is lost like any other.
  The generic link halt of ADR 0007 is unchanged.
- A lost reply stays ADR 0007: the port is closed, the printer goes offline, nothing is resent.
- A manual `M27` applies its report the way the poll does.

**Klipper through Moonraker** (`ampi/printers/moonraker_terminal.py`):

- One ownership lock is shared by terminal sends, calibration flows and every internal `gcode()` call, in both
  start orders.
- Response lines belong to the manual command only inside its window under that lock; others are marked
  `unattributed`.
- After a dropped connection the reply is recovered from `gcode_store`, starting at the position recorded before
  sending. An identical repeated command or a truncated store makes the recovery "uncertain" rather than merging lines.
- Time-outs: 60 s by default, 300 s for `G28`, 600 s for levelling and probing, 1200 s for heat waits, 1800 s for
  `PID_CALIBRATE`. A time-out leads to quarantine.
- An exact `M112` or `EMERGENCY_STOP` uses the driver's emergency stop and reports "sent, not confirmed".
- The macro list comes from `/printer/objects/list` at connect. It is fetched again when it is older than 60 s at send
  time, so a macro defined after connecting is still classified as unknown. An exact `M112` never waits for this
  refresh: it uses the emergency stop, which no macro can replace.

**RepRapFirmware** (`ampi/printers/reprap_terminal.py`, postponed):

- SBC mode returns the reply with the request, so attribution is exact.
- Standalone HTTP stays unavailable until a bench test proves two things: that `rr_reply` returns and clears exactly
  the reply, and a completion boundary. Silence alone never counts as `ok`.
- Every `rr_gcode` sender in AMPI then takes the same lock.
- Until RepRapFirmware is built, its printers report no terminal.

### 4. Log, history and API

- **Ring log** (`log.py`): the last 2000 lines per printer with a sequence number that keeps counting, so a page
  that missed messages fetches them with `since(seq)`. Text is cleaned and cut at 500 characters. When the extension
  starts, the log begins with a system entry saying so: traffic while it was off was not recorded.
- **Service** (`service.py`, created on each start of the extension): installs the sink in `driver_added`, removes it
  in `driver_removed`, cancels running commands of a removed driver and records them as disconnected; sends its
  WebSocket messages (`ext` messages of the key `terminal`, not visible to monitoring pages) every 100 ms with a
  bounded batch (AMPI polls are dropped first, then a system entry says so). Its `send_terminal` is the **single
  chokepoint**:
  1. Resolve the family and the descriptor, the state (stopped and quarantine first), staleness, the lock and the
     classifier capabilities (macro list, stored settings, line limit).
  2. Classify the blob. Map the class to the matching action of `ampi/policy.py` (heating, moving or homing,
     calibrating, starting a print, running a macro), and refuse on any refusal there.
  3. Apply the rate limit of 10 sends per minute per client; an exact `M112` is exempt.
  4. Send the normalised lines one by one, each classified again right before its write.

  There is no bypass: demo printers go through the same four steps.
- **Sent history** (`history.py`): SQLite table `ext_terminal_sents` (time, printer, command id, line, outcome),
  created through the extension context, 500 rows per printer, written when a line finished. Refused lines are never
  written. Replies and polls are not stored.
- **API** (`routes.py`, below `/api/ext/terminal/`): the extension host already requires full access for every
  extension route, GET included (ADR 0011), and every terminal handler checks it again itself; a read-only token gets
  nothing from the terminal.

| Route | Method | Purpose |
|---|---|---|
| `/api/ext/terminal/printers/{pid}/terminal/descriptor` | GET | what the terminal can do, quick buttons, notes |
| `/api/ext/terminal/printers/{pid}/terminal/classify` | POST | verdict for the badge (advisory) |
| `/api/ext/terminal/printers/{pid}/terminal` | POST | send: `202` with the command id; `409` busy or needs a confirmation, `403` refused, `400`, `429` |
| `/api/ext/terminal/printers/{pid}/terminal/commands/{id}` | GET | state and outcome of one command (fallback to the WebSocket) |
| `/api/ext/terminal/printers/{pid}/terminal` | GET | log entries since a sequence number, for the page's backfill |
| `/api/ext/terminal/printers/{pid}/terminal/history` | GET | sent lines for the input's history list |
| `/api/ext/terminal/printers/{pid}/terminal/settings-backup` | POST | runs `M503` on the server and stores the text |
| `/api/ext/terminal/printers/{pid}/terminal/settings-backup/{file}` | GET | download of one stored settings text |

- **Settings backup** (Marlin): the server runs `M503` through the chokepoint and writes the text with a `;` header
  (printer name, firmware lines, time) to `<data>/extensions/terminal/settings/<slug>/marlin-settings-<date>-<time>.txt`.
  The folder name is the slug of the printer id, so it survives a move to another system; AMPI's backups include it
  with the extensions folder (ADR 0011). Downloads accept only that file-name pattern inside that folder.

### 5. The page

A **Terminal** tab, shown only while the extension runs and only to pages with full access (`web/terminal.js`,
`web/terminal.css` of the extension, loaded and registered through `ampi/web/extensions.js`, ADR 0011):

- A printer picker; printers without a terminal are disabled and show why.
- A state chip that shows queued, running, stale and quarantine.
- An **emergency stop button that is always visible**. It follows the existing per-printer emergency stop action and
  its rules, never a global stop. Next to it is an honest note on what `M112` does on this firmware.
- The output log. Colour is never the only signal, the page never steals the scroll position, and a badge counts new
  lines while the user scrolls back.
- Quick buttons in four groups: status, settings, levelling and probe, fans/feed/flow.
- Marlin: **Save settings as text** with a download link.
- A text input with a history: Enter sends, Shift+Enter adds a line.
- One checkbox hides AMPI's own polls.

Before sending, a badge shows the class word and colours it by level. The verdict at send time is the one that
counts. A refusal keeps the text in the input; for the capital-`N` case it offers a one-click replacement that is
classified again and never sent by itself. Confirmations use the page's existing confirmation box. The page fills its
log from the GET route when it opens, and live lines arrive through the WebSocket.

### 6. The AI suggestion

While the extension runs, the assistant gets one read-only tool from it, `terminal_suggest_command` (ADR 0011:
extension tools are read-only and carry their key as prefix). Its handler refuses for a printer without a terminal.
It stores a single line (at most 200 characters, no line breaks, no shell, credential or card-write command) and a
short explanation, and the chat shows them as a card with **Insert into terminal** and **Copy**. The tool has no way to
send. A suggestion reaches the printer only when the user presses Send, and then every rule above applies to it like
to typed text.

## Consequences

- About ten new modules, most of them in the extension. The drivers get wiring lines plus these hooks:
  - the Marlin drain and stopped state;
  - one shared `gcode()` lock each for Moonraker and RepRapFirmware;
  - the plugin accepted-command call.
- The facades get no terminal wiring; the golden files change only with the extension host of ADR 0011.
- Switched off, the terminal has no tab, no routes, no AI tool and no log; drivers only check for a missing sink.
- Every manual line passes one chokepoint and is classified again right before it is written. Only normalised lines
  reach a driver, so a hand-written POST, a pasted blob and an inserted AI suggestion get the same verdict.
- New firmware commands are unknown until the table knows them: refused while printing, confirmed when idle. The
  table needs care as the firmwares grow.
- Stated residual risks:
  - a print started from outside between the last check and the firmware's execution;
  - Klipper output outside AMPI's lock stays unattributed;
  - a Klipper macro AMPI failed to list can still redefine a name;
  - RepRapFirmware standalone may stay unavailable in 0.16.0.

## Out of scope for 0.16.0

- Terminals for Bambu Lab, FlashForge, OctoPrint and PrusaLink.
- Replaying a settings text.
- Any send path for the AI, MCP or the queue.
- Streaming a print from AMPI (ADR 0007 stage 2).
- Line numbers or checksums on the wire, and resending from the terminal.
- RepRapFirmware standalone if its bench test fails.
