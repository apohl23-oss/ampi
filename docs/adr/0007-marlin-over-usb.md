# ADR 0007: AMPI as print host – reading and SD-card printing on Marlin printers over USB

- Status: accepted (stage 1); stage 2 designed in outline, not accepted
- Date: 2026-12-28

## Context

AMPI controls printers over the network (Moonraker, Marlin-like RepRapFirmware, Bambu, FlashForge and, from phase
8a, OctoPrint and PrusaLink via their HTTP APIs). Many older printers have no network board: an 8-bit or 32-bit
mainboard with Marlin firmware and a USB serial port. Today `ampi/usb.py` can find such a board, ask it for `M115`
and say "AMPI cannot control printers over USB yet". Marlin's documented host protocol is small enough to drive a
printer directly over USB serial.

Marlin acknowledgements are **untagged**: `ok` (or `ok P… B…` / `ok T:…`) carries no command or line number. The
protocol therefore never tries to attribute an `ok` to one of several outstanding commands: at most one ordinary
command is outstanding, and every state has an explicit owner for the next `ok` (or none).

### Scope of stage 1 (owner decision of 2026-12-28)

Stage 1 reads the printer and controls an SD-card print already on the card:

- temperatures, position, SD print progress, firmware identity and capabilities from `M115`;
- list files already on the SD card (`M21`, `M20`);
- start, pause, resume and stop an SD print (`M23`, `M24`, `M25`, `M524`, `M27`);
- emergency stop `M112`.

**Nothing else is in stage 1:** no upload to the SD card, no streaming of G-code from AMPI, no opening the port at
startup, no automatic reconnect (the user connects with an explicit Connect), and no recovery after `M112` through
AMPI (after an emergency stop the user power-cycles the printer and connects again). Upload, streaming and
automatic reconnect are designed in outline for stage 2, which requires a bench test on a real Marlin board first.

## Decision

AMPI gets a new built-in driver `ampi/printers/marlin.py` for printers whose `M115` reports the family `marlin`.
The pure protocol work (line parser, reply state machine, error classification, filename validation, `M115`
capability parsing, `M20`/`M27`/`M114` parsing) lives in `ampi/marlin_protocol.py`, testable without a driver,
event loop or serial port. Stage 1 sends **only unnumbered request/response commands**; no line numbers, no
checksums and no resend transaction exist in stage 1.

### Shared serial layer: one port, one writer, explicit lifecycle

- **Reader thread.** pyserial reads in one dedicated daemon thread (`readline()` with a 0.2 s timeout). Only the
  reader thread calls `port.read`. Each completed line is handed to the asyncio loop with
  `asyncio.run_coroutine_threadsafe(queue.put(line), loop)` and the returned future is awaited in the reader thread
  with a bounded timeout (1 s). If the bounded queue (256 lines) is full or the timeout expires, the reader thread
  records a link fault (`QueueOverflow`) and asks the control actor to stop the connection; no line is dropped
  silently. `RuntimeError` from a closed loop ends the reader quietly. **Read error.** Any exception from
  `port.readline()` (USB unplugged, `SerialException`, `OSError`) ends the reader thread and is reported out of
  band with `loop.call_soon_threadsafe` and a disconnect sentinel (not through the bounded line queue, which may
  be full): the printer is marked offline at once and every pending command future fails at once, without waiting
  for its deadline; pollers stop and the port is closed only after the reader thread has exited. There is no late
  confirmation and no automatic reopen.
- **One serialised write lock.** A `threading.Lock` in the serial layer covers each complete line written to
  `port.write`. Only two paths call `port.write`: the ordinary single-command writer and the emergency path
  (`M112` only). Lines are written whole under the lock.
- **One ordinary command at a time.** At most one ordinary command is in flight; its single `ok` is the only
  release. `ok P… B…` is parsed only as a plain `ok`; `P`/`B` never enlarge a window. There is no pipelining.
- **Sequence ownership.** A multi-command sequence (the start sequence `M21` … `M24`; pause, resume and stop
  together with their confirming `M27`; Connect's `M115`) holds the ordinary writer for its whole length, not
  per command. A poll that falls due meanwhile skips its turn and runs at its next interval; no other ordinary
  command is written inside a sequence. Only the emergency path (`M112`) may write while a sequence holds the
  writer.
- **Reply matching state machine (never needs a tagged `ok`).** In each state every received line has exactly
  one owner:

  | State | Pending ordinary command | Who owns the next `ok` |
  |---|---|---|
  | `IDLE` | none | nobody: an unexpected `ok` is protocol noise and releases nothing |
  | `WAIT_OK` | exactly one command | that command (completes its future and releases the slot) |
  | `ERROR_SEEN` | the one command that raised a per-line error | that command: the error is recorded, the slot stays held, the command's closing `ok` (or the deadline) completes it once with that error |
  | `HALTED` | none (after `M112`, fatal error, deadline or close) | nobody: every incoming line is drained until reconnect; no command is sent. Log lines carry only firmware family and version, never the raw `M115` line |

  `busy:` keep-alives, `T:` reports, `echo:`, `//action:` and prompt lines never complete a command and never
  release a slot in any state. A state transition is the only place a future is resolved. Informational `echo:`
  differs from error-shaped `echo:Unknown command` / `Error:Unknown command`: those enter `ERROR_SEEN`, then the
  closing `ok` completes the command with the recorded error (`Unknown command` is benign per-line, never a
  disconnect). A fatal error (`Printer halted. kill() called!`, heating/thermal faults such as "heating failed",
  "thermal runaway", "MAXTEMP", "MINTEMP", or any unmatched `Error:`) stops at once, clears the queue, alerts and
  enters `HALTED`. The thermal words count only in error-shaped lines (`Error:`, Marlin 1.0's `: Extruder switched
  off. MINTEMP triggered !`, the kill-screen `echo:E0 HEATING FAILED`), never in data such as M360's
  `Config:Extr.1:MaxTemp:275` or a file named `MAXTEMP~1.GCO`. `Error:Fan speed E<n>` is a warning: idle, Marlin
  only switches that heater off and carries on; printing hot, it calls kill() and the halt line follows. Marlin 1.0
  in the old-form stopped state refuses G0-G3 with the stopped sentence WITHOUT the `Error:` prefix (bench
  2026-12-31); it counts as the old-form halt only at the start of the line (optionally after `Error:`), never
  inside `echo:`/M117/M20 data. In stage 1
  `ok` is the only way an ordinary command completes normally; there is no automatic resend.
- **Deadlines: a lost reply is a disconnect.** Every in-flight ordinary command has an inactivity timeout (10 s)
  and an absolute deadline (60 s). Only `echo:busy: processing` / `echo:busy: paused for user` reset inactivity
  (`T:` reports carrying a heat-wait `W:` field do so too, only while a command is pending, with any `W:`
  value including `W:?`; a plain `T:` line never does). While such keep-alives keep coming, an ordinary
  pending command also passes the 60 s absolute deadline, up to a hard cap `LONG_COMMAND_CAP_S` (20 min);
  without keep-alives the 60 s rule holds unchanged. Connect's `M115` always keeps the 60 s rule
  (`allow_long=False`). A control
  request (`pause`, `resume`, `cancel`) runs as one driver-owned task (`_control_run`): the **caller** waits
  at most a 15 s budget (`CONTROL_DEADLINE_S`) and then gets a `ControlResult("sent", …)` — "queued" while
  the command was not written yet, "sent" once written — with `ok=None`; the task itself is never cancelled
  by the caller and the state machine applies **no** 15 s deadline to control commands (they follow the
  ordinary rule above). A second control request while one runs is refused at once ("not sent" texts; a
  second cancel gets "a cancel is already in progress"); an emergency-parser cancel is the one exception: it
  supersedes a running pause/resume (their callers get "replaced by the cancel", nothing is published by
  them). While a control task waits (`_control_waiting`, set synchronously before it starts) the reading
  pollers start nothing new. If a detached (already answered) control later fails unconfirmed, a critical
  `control_unconfirmed` alert with the honest text is published; a later confirmed control and Connect clear it. `M112` expects no `ok` and has no delivery deadline: its only bound is the 200 ms
  lock acquisition of the emergency path. **When any command's deadline expires — control commands and
  ordinary commands, polls included — AMPI treats the link as out of step:** it completes that command's future
  once as "not confirmed", marks the
  printer offline with a reason (lost reply), closes the port through `close()`, and the user connects again
  explicitly. The one exception is forced by the operating system: when the reader thread does not leave the
  serial driver (join-timeout branch of `close()`), the port cannot be closed under it; the printer is offline
  at once all the same, no command is sent, and Connect is refused with the reason until the port is free. There is no
  probe command and no attempt to match a late `ok`: with the port closed a late `ok` cannot
  reach a later command. No further command is sent until an explicit Connect. **One resync exception:**
  after an emergency-parser `M524` (below) the link is deliberately re-synchronised with `M118` markers
  (`SYNC_WAIT`/`SYNC_GOT` discard every `ok` until the expected marker and its `ok`); only if that resync
  fails (deadline, reader fault, disconnect) does the lost-reply close apply, with the text that the print
  was probably cancelled — never "the action did not happen" once `M524` was written. A non-emergency-parser
  `M524` that loses its reply closes the port with the "print may have been cancelled" text as well.
- **Emergency path (`M112`, and EP `M524`) are the only priority writes.** With `Cap:EMERGENCY_PARSER:1`,
  a cancel of a started SD print is the second priority write: `M524` is written at once under the write
  lock (no slot wait when the print is known; the pending ordinary command is resolved once as
  "superseded" and every later caller of it ends without a state change), the abort clears Marlin's queue
  (the `M524` line and any early `M118` are usually dropped without an ok), and the driver resynchronises
  by writing `M118 AMPI-MARK-<generation>-<n>` markers (n = 1..5, next one after 3 s without a keep-alive
  or the marker), accepting only the last written marker; the confirming `M27` then decides. `M524` is
  never sent without a started SD print (Marlin runs the abort G-code even on an idle printer). `M112` (only with `Cap:EMERGENCY_PARSER:1`) is
  unnumbered, expects no `ok`, and bypasses the ordinary queue. A successful write atomically moves the state
  machine to `HALTED`, completes any pending command as "aborted by emergency stop" (never "confirmed"), clears
  the queue and drains all later lines. **`M112` has no documented acknowledgement**: a successful write is not
  proof that the halt happened. **One contract:** `PrinterDriver.emergency_stop()` returns
  `EmergencyStopResult(outcome="sent"|"failed", error=…)` (never raises for a failed write). On `sent` the command
  was written and the halt is unconfirmed; `sent` maps to `ok=None` (never `ok=True`) in the per-printer result and
  in the top-level `emergency_stop()` result, together with the explicit `outcome` field. On `failed` (port closed,
  write error, lock not obtained within 200 ms) the printer is marked offline, pending work is cleared, the result
  carries `outcome="failed"` with `error` and `ok=None`, and the user is told to cut the power. **There is no
  `M524` fallback after a failed `M112`.** The hub never reports motors or heaters off from the write alone: the
  text says the stop command was written, the halt is unconfirmed, and the user must switch the printer off at the
  power switch if it is still moving or heating. A halt line or disconnect after the write is additional
  evidence, never a precondition. **After `M112`:** AMPI offers no firmware restart and no `M999`; the UI says:
  switch the printer off and on, then Connect. The user power-cycles the printer and uses an explicit Connect.
- **Lifecycle: no task and no port before Connect.** The Marlin driver overrides `start()`: at AMPI startup no
  task runs and no port is opened; the printer is listed offline. The explicit Connect creates one
  generation-owned reader thread, writer and poller. Link loss leaves the printer offline and schedules nothing.
  The driver overrides `stop()`: it cancels the current generation and calls `close()`. `close()` is idempotent and
  in this order: mark closing, stop the writer from accepting new lines, cancel the writer task and pending
  futures, signal the reader and join it with a bounded wait (read timeout 0.2 s, join at most 1 s).
  **Join-timeout branch:** if
  the reader is still alive after 1 s, `close()` does **not** close the port. It marks the connection `wedged`,
  records a lifecycle error (`ReaderStuck`), sets the printer offline with the reason "the system still holds the
  port – unplug the printer's USB cable or restart AMPI", refuses any new open (Connect) for that port, and leaves the port open until the reader exits. A daemon
  reaper joins the reader without a bound and closes the port once the thread has actually exited; only then is
  the port considered free. No path closes a port underneath a live reader.
- **Explicit Connect only; no automatic open or reconnect.** `open_at_startup` and `auto_reconnect` are **not
  part of stage 1**. After an AMPI start/restart the board's job state is unknown, and opening the port pulls DTR
  and resets many boards, which can kill a print started at the display. AMPI therefore lists the printer as
  offline and opens the port only on an explicit user **Connect** action (`reconnect`). Connect runs through
  `Hub.perform()` with a `LINK` policy class, a confirmation warning ("Opening the port may reset the printer and
  end a running print. Connect?"), the port-free check, connection-generation increment, event logging and German
  catalog entries. `LINK` is accepted while offline and **also bypasses `policy.refusal()`'s stale check**
  (`STALE_S`), while still enforcing the lock and `state.can_control`; it is not `SAFE` because it can reset a
  board. `web.py.ACTIONS` gains `reconnect` (the HTTP route rejects unknown actions before `Hub.perform()`), the
  route forwards only `source == "user"` as a user Connect (AI/MCP/queue cannot trigger it), and `Hub.describe()`
  and `app.js` show the Connect button. A direct driver call bypassing `Hub.perform()` is not offered.
- **Port ownership check (fail closed).** `ampi/usb.py` `_held_elsewhere()` becomes tri-state `"free"`, `"held"`,
  `"unknown"`. Linux: `"held"` when a readable `/proc/<pid>/fd` link matches the port; `"unknown"` when `/proc` is
  unavailable or another process's fd directory could not be read. macOS: `"held"` when `lsof` lists the port or
  its `/dev/cu.`/`/dev/tty.` twin; `"unknown"` when `lsof` is missing, fails or times out. Windows returns `"free"`
  and relies on the exclusive open. `"held"` refuses with the existing message; `"unknown"` fails closed by default
  with a message that AMPI cannot verify the port is free; only after reading that warning can the user enable the
  per-printer setting `allow_unverified_port`, after which AMPI requests `exclusive=True` and documents the
  residual risk (pyserial's `flock` is advisory). The check runs before every open, including setup and Connect.

### Stage 1 – reading and SD-card printing

- **Opening the port.** The baud rate is a per-printer setting. It is found once, when the user adds the printer:
  the existing USB search of `ampi/usb.py` tries `usb.BAUD_RATES` (115200 first, then 250000) as part of that
  explicit setup action and stores the rate that answered `M115`; the user can change it in the printer settings
  or run the search again. A Connect uses only the stored rate: port-free check (above), open, wait for the boot
  greeting and quiet (up to 2.5 s greeting, 0.6 s quiet, so a board that does not reset on open is not mistaken
  for a dead one), then **one** `M115` as an ordinary command with the normal deadline. No second `M115`, no other
  baud rate: if `M115` gets no reply, the lost-reply rule applies (port closed, offline with the reason "no answer
  at <rate> baud – check the cable or the baud rate in the printer settings", explicit Connect).
- **`M115` and capabilities.** `usb.parse_m115()` is extended (still clean of the UUID): it returns `name`,
  `version`, `machine`, `family`, `caps` (every valid `Cap:<NAME>:0|1` as a boolean, explicit `:0` retained) and
  `area` (numeric fields only, unknown keys dropped). The existing `capabilities` list stays for current callers;
  discovery and setup move to `caps`. A missing cap means off, never "probably on". **Geometry:** reported values
  map to existing `PrinterState` fields or are left out; **no new state fields are added in stage 1**. Complete
  `area` maps to the existing float list `state.build_volume = [max.x-min.x, max.y-min.y, max.z-min.z]`; an
  incomplete or invalid area is left out (`None`). Relevant stage 1 caps: `SDCARD`, `EMERGENCY_PARSER`,
  `LONG_FILENAME`, `SERIAL_XON_XOFF`, `THERMAL_PROTECTION`, and `HOST_ACTION_COMMANDS` / `PROMPT_SUPPORT` for
  display-only alerts (`//action:` lines are kept as evidence for the next `M27` answer). Caps for moved features
  (`SD_WRITE`, `CHAMBER_TEMPERATURE`, `EXTENDED_M20`) are parsed and retained but do not enable
  stage 1 behaviour. (`AUTOREPORT_TEMP` and `AUTOREPORT_SD_STATUS` do enable the autoreports below.)
- **Temperatures.** With `Cap:AUTOREPORT_TEMP:1` the driver enables `M155 S2` after Connect (one ordinary
  command in a background seed task; never switched off by AMPI — Marlin drops the lines to a closed port,
  and an `S0` `ok` on a later connection could complete the wrong command; if that seed `M155` is not
  confirmed the flag stays off and `M105` polls continue) and then sends no `M105` polls;
  unsolicited `T:` lines are applied as status data and never as an `ok`. Without the cap, `M105` is polled
  every 2 s (every 5 s while an SD print runs or its state is unknown) and `T:<cur> /<target> B:<cur> /<target>`
  (also `ok T:…` lines) is parsed into hotend and bed temperatures.
- **Position.** Poll `M114` every 5 s while idle only — never while an SD print is known or its state is
  unknown — as an ordinary request, so it never overtakes a control command. Parse `X:`, `Y:`, `Z:` into the existing XYZ `state.position` and homed axes
  where reported; `E:` is validated and discarded (there is no existing extruder field and no new state field in
  stage 1). Missing or malformed fields leave the value `None` and are logged; a missing reply is a deadline and
  follows the lost-reply disconnect rule above. Jogging and homing stay out of stage 1.
- **SD card, capability gating and presence.** SD list and control (list, start, pause, resume, cancel, progress)
  are offered only with `Cap:SDCARD:1`; otherwise the panel is disabled with the reason. When
  `Cap:SERIAL_XON_XOFF:1`, SD control and listing are refused with a clear message ("the printer asks for software
  flow control, which AMPI does not support"); read-only status stays available. Before listing or starting, AMPI
  sends `M21` to mount and treats an `M20`/`M23` error or a "no SD card" line as no card. Card removal during
  list, start or progress closes the list/operation with a plain error and does not retry in a loop. Plain `M20`
  lists the files; an extended listing (`M20 L`) is not used in stage 1. Every mount, card error, reconnect or
  connection-generation change drops the current listing. **File names:** stage 1 identifies files by the 8.3
  short name from plain `M20`; `M23` uses that short name. Long names (a trailing `/long name` in plain `M20`, or
  `M20 L`) are display only, if offered at all, and are never sent to `M23`.
- **Start, pause, resume, cancel.** `M23 <name>` selects the file, then `M24` starts it; `M25` pauses; `M24`
  resumes a paused SD print; `M524` aborts an SD print; `M27` reports progress (`SD printing byte <a>/<b>` parsed
  into percent, `Not SD printing` clears the job state). `SD printing byte` means an SD job is active or paused
  (`M27` cannot distinguish them). With `Cap:AUTOREPORT_SD_STATUS:1` the driver enables `M27 S3` after Connect
  (never switched off by AMPI, as with `M155`) and applies unsolicited `SD printing byte` lines like polled
  ones, with two exceptions: a byte-0 report (a merely selected file) only stamps the report time and never
  activates a print, and during a control sequence (pause/resume/cancel deciding) an unsolicited report
  updates only progress and the stamp, never the decided state; an `M27` poll then runs only as a fallback when no SD report came for 8 s (`2×3 s + 2 s`) or right
  after a `Done printing file` line (no trailing period). Default builds also send unsolicited
  `Not SD printing` reports when no print runs (applied like a polled one, ending a known print); builds
  with `QUIETER_AUTO_REPORT_SD_STATUS` stay silent instead, which the stale fallback covers. Without the cap,
  `M27` is polled every 5 s while an SD print runs or its state is unknown. Once right after Connect the driver
  asks `M27` once, so a print already running (started at the display, past byte 0) shows as printing; if
  that seed gets no usable SD line, the state stays unknown and the poll retries every 5 s. `M27` is still
  asked once right after pause, resume or stop to confirm. Pause, resume and (non-EP) cancel wait for the
  ordinary slot in their control task and confirm through that same `M27`; the caller may already have
  been answered "sent"/"queued" (hub shows that text, `ControlResult.ok` is `None`, never "Done:").
  After `M25`, `M24` (resume) or `M524` the job state is shown as "unknown" until that confirming
  `M27` answers, never as confirmed: the command's `ok` and any `//action:` line in between are evidence only.
  When `M27` answers, the state is published from the answer together with that evidence: `Not SD printing` after
  `M524` = stopped; `SD printing byte` after an acknowledged `M25` (or `//action:paused`) = paused; `SD printing
  byte` after `M24` = printing. `resume` stays under the
  existing `START` policy check; `pause` and `cancel` are `SAFE`. `M25` and the resuming `M24` are sent only for a
  started SD print: one the driver saw start, or one whose `M27` answer, asked first, is past byte 0 (a print
  started at the display). Marlin reports a file that `M23` only selected as `SD printing byte 0/<size>`, like a
  paused print, and an `M24` would start it unchecked (bench capture, 0.15.2). If `M524` is answered with `Unknown command`
  (older firmware, see table), AMPI reports honestly that the firmware did not stop the print and offers `M25`
  pause plus stopping at the display or power switch; it never claims the print stopped.
- **The `M20` line format and one short-name validator; only listed short names are started.** The plain `M20`
  parser reads lines from `Begin file list` to `End file list`. An entry line has the form
  `<short name> <size>` optionally followed by `<space>/<long name>`, where `<short name>` is the 8.3 short name,
  `<size>` is decimal bytes and `/long name` (which may contain spaces) is display only; directory entries (a name
  ending `/` without a size) are ignored. The driver parses the first token as the short name. Every short name
  shown from `M20` and sent to `M23` passes one validator that accepts exactly the 8.3 short-name form `NAME.EXT`
  (1–8 characters before one dot and 1–3 after it, printable ASCII `0x20`–`0x7E`, no control character (CR, LF,
  TAB, DEL), no `;`, no `*`, no `/` or `\`, no space, no leading/trailing space). `PrinterDriver` gains
  `validate_upload_name(name) -> str | raises UnsafeFilename`; in stage 1 the driver calls it on the **raw** short
  name returned by `M20` before any normalisation/truncation, and `M23` receives only the exact validated short
  name from the fresh `M20` listing chosen by the user. A user cannot type an arbitrary `M23` name in stage 1; an
  invalid or overlong listing entry is shown as not startable, not sanitised.
- **Checks before starting an SD file, and the unchecked case.** `PrinterDriver.start_check_mode(filename)` returns
  `"contents"` (default) or `"unchecked"`; Marlin returns `"unchecked"` for SD files because Marlin has no standard
  read-file command. In `_check_before_print()`, `"unchecked"` skips `download()` and raises
  `CheckBlocked(code="unchecked")` with an honest text that AMPI cannot read the file from the card, so the G-code
  check did not run. Only a user (`source == "user"`) may override with `force: true` and a **distinct** dialog text
  in `app.js` (`e.code === "unchecked"`: "AMPI could not check this file. Print it anyway?", German entry in
  `ampi/web/i18n/de.json`); AI, MCP and print queue can never force it.
- **Start sequence and listing freshness.** One sequence without interruption: `M21`, a fresh `M20`, exact match
  of the selected short name against that fresh listing, guard, `M23`, guard, `M24`. Every mount, card error,
  reconnect or connection-generation change drops the listing; a stale selection is never sent. If any step before
  `M23` fails (`M21`, the fresh `M20`, the exact short-name match or the guard before `M23`), neither `M23` nor `M24`
  is sent and AMPI reports that the file was not started. If `M23` was acknowledged but the guard before `M24`
  fails, no `M24` is sent and AMPI reports that the file was selected but not started; the user may start again or
  cancel.
- **Send guard callback.** The Hub passes a guard into the driver: `start_print(file, guard)` and the same for
  `resume`. The driver calls it **immediately before `M23` and immediately before `M24`**. It reads the current
  lock, the `_stop_epoch`, the connection generation and the user-only force flag from the Hub at call time;
  nothing is cached. It also applies the existing policy and busy checks at that boundary
  (`policy.check(state, "start_print", lock=…, now=time.time())`, `state.status in ACTIVE or state.status ==
  "busy"`). If the guard fails between `M23` and `M24`, no `M24` is sent and AMPI reports that the file was
  selected but not started.
- **Emergency stop.** Offered only with `Cap:EMERGENCY_PARSER:1` (`state.can_emergency_stop = True`) and sent as
  unnumbered `M112` on the emergency path with the `sent`/`failed` outcome contract above; the UI text never says
  "motors and heaters off", only that `M112` was written and the user must check the printer and use the power
  switch. On `failed` the printer is marked offline and the user is told to cut the power; there is no `M524`
  fallback. Without the cap the button is absent and cancel with its "why" text is the fallback. After `M112`
  AMPI offers no firmware restart and no `M999`: the UI says switch the printer off and on, then Connect; the
  user power-cycles the printer, waits for it to boot and uses Connect again.
- **`heaters_off()` is not offered in stage 1.** The driver's `heaters_off()` raises `NotSupported`. The existing
  UI and safety paths that call it are the device-panel "Heaters off" button, the global emergency dialog and soft
  global stop, automatic reaction rules, and the failed-hard-stop fallback. Each of these paths already handles
  `NotSupported` (or must be changed to, covered by a named test): for Marlin stage 1 the action is refused with
  the text that heaters must be switched off at the printer's display or power switch; no heater-off is claimed.
- **`//action:` lines and prompts (display-only in stage 1).** With `Cap:HOST_ACTION_COMMANDS:1`, `//action:<verb>`
  lines raise an alert and are kept as evidence for the next `M27` answer; they never change the job state by
  themselves, and are never answered or counted as `ok`. With `Cap:PROMPT_SUPPORT:1`, prompt lines are shown as an alert only; `state.prompt`
  stays `None`, no prompt answer (`M876`) is sent, and there is no prompt state that suspends command deadlines:
  if the firmware waits at a prompt, the pending ordinary command times out honestly and AMPI tells the user to
  act at the printer's display. Unknown verbs are logged, never guessed.
- **Thermal protection warning and its user-only acceptance.** Marlin's thermal runaway and maximum temperature
  protection is the firmware's safety layer; AMPI does not reimplement or disable it. `caps` keeps explicit
  `THERMAL_PROTECTION:0` separate from missing. When `caps.get("THERMAL_PROTECTION") is not True`, the setup dialog
  and state show the warning (different wording for explicit false vs missing) and the per-printer setting
  `thermal_risk_accepted` is `False`. Starting a new SD job or resuming from any source (UI, AI, MCP, print queue)
  is refused with `CheckBlocked(code="thermal_warning")` in `Hub.perform()` (`start_print`/`resume`) while the
  setting is false. **The thermal acknowledgement is asked in the Start and in the Resume confirmation dialog, per
  printer, until given.** **Acceptance API:** `Hub.perform(..., accept_thermal_risk: bool = False)` accepts the flag
  only with `source == "user"` and only together with `start_print`/`resume`; when true it persists
  `thermal_risk_accepted=True` for that printer, then continues the action. The existing HTTP action route forwards
  `accept_thermal_risk` from the user's confirmation (validated boolean, request body), and `app.js` shows the
  distinct warning/confirmation dialog for both Start and Resume with German entries; AI, MCP and queue can never
  set the flag. A standalone acceptance action is not added. Any fatal `Error:`
  reporting heating failure or thermal runaway also sets the printer alert and enters `HALTED`; the host does not
  clear it.

### Stage 1 G-codes (documented behaviour on marlinfw.org; no source code used)

Versions and options are the documented requirements. Where a firmware does not report a capability or answers
`Unknown command`, AMPI reports it honestly and does not assume the feature.

| G-code | Purpose in stage 1 | Documented Marlin / configuration requirement |
|---|---|---|
| `M115` | Firmware identity, capabilities (`Cap:…`), optional geometry | All Marlin versions for the identity fields; `Cap:` report requires a Marlin 2.x build with extended capability reporting. Missing caps are treated as off; explicit `:0` is kept separate. |
| `M105` | Poll hotend/bed temperatures every 2 s | All Marlin versions, no option. Not sent while the `M155` autoreport is on; every 5 s while an SD print runs (or its state is unknown) without the cap. |
| `M114` | Poll position | All Marlin versions, no option. `X:`, `Y:`, `Z:` are parsed; `E:` is validated and discarded; absent fields stay `None`. |
| `M21` | Mount/initialise the SD card | Requires `SDSUPPORT` (Marlin 1.1.x and 2.x). |
| `M20` | List SD card files | Requires `SDSUPPORT`. Plain `M20` only in stage 1, parsed as `Begin file list` / `<short name> <size>[ /<long name>]` / `End file list`; the short name identifies a file, the long name is display only. Extended `M20 L` is not used. |
| `M23` | Select the SD file by its listed 8.3 short name | Requires `SDSUPPORT`. `M23` uses exactly the validated 8.3 short name from the fresh plain `M20` listing; long names are display only. |
| `M24` | Start, or resume, the selected SD print | Requires `SDSUPPORT`. |
| `M25` | Pause an SD print | Requires `SDSUPPORT` (Marlin 1.1.x and 2.x). |
| `M27` | SD print progress (`SD printing byte a/b`, `Not SD printing`) | Requires `SDSUPPORT`. `M27 S3` autoreport enabled after Connect with `Cap:AUTOREPORT_SD_STATUS:1` (never switched off); polled every 5 s without the cap, and as an 8 s-staleness / after-`Done printing file` fallback with it; asked once right after Connect and once after pause, resume or stop; job state is shown "unknown" until the confirming `M27` answers. `SD printing byte` means active or paused, not distinguishable; `Not SD printing` clears the job. |
| `M524` | Abort an SD print | Documented for Marlin 2.x with `SDSUPPORT`; not assumed on older firmware. An `Unknown command` answer is reported honestly (use `M25` and stop at the display/power switch). With `Cap:EMERGENCY_PARSER:1` it is the second priority write (see emergency path): no `ok` is expected, the print must be started, and the driver resynchronises with `M118` markers before the confirming `M27`. |
| `M112` | Emergency stop | Requires `EMERGENCY_PARSER`; gated on `Cap:EMERGENCY_PARSER:1`. Documented for Marlin 2.x and available in older builds only with that option. No `ok`; contract returns `sent` (written, halt unconfirmed) or `failed` (offline, tell user to cut power); no `M524` fallback. |
| `M155` | Temperature auto-report | **Used in stage 1 when `Cap:AUTOREPORT_TEMP:1`:** `M155 S2` after Connect, never switched off by AMPI. Documented with `AUTO_REPORT_TEMPERATURES`. |
| `M118` | Echo a marker text (`M118 <text>` replies bare `<text>`, `M118 E1 <text>` replies `echo:<text>`) | Status/echo only. Used in stage 1 solely as the resync marker after an emergency-parser `M524` (`AMPI-MARK-<generation>-<n>`, up to five, re-sent after 3 s of quiet); an ordinary line written while the state machine is in `SYNC_WAIT`, never a resend of a dropped command. |
| `M999` | Firmware restart after stop | **Not used in stage 1.** AMPI offers no firmware restart and no `M999`; the UI says switch the printer off and on, then Connect. |
| `M104`/`M140`/`M141` | Heaters off | **Not used in stage 1:** `heaters_off()` raises `NotSupported` (moved to stage 2). No priority-path heater command exists. |

### Safety

| Risk | What happens | What AMPI does |
|---|---|---|
| Lost `ok` / stall | Print waits with heaters on; host cannot tell a lost reply from a slow command | Inactivity + absolute deadlines; on any deadline close the port, mark offline with a lost-reply reason, honest "not confirmed", alert; no probe, no late `ok` matching, no automatic resend, no auto-resume; explicit Connect only. One exception: after an EP `M524`, `M118`-marker resync first (see emergency path); on resync failure the same close, with the "probably cancelled" text |
| Disconnect mid-print | Firmware may keep heaters on or halt | A reader read error marks offline at once and fails every pending command at once; alert, tell the user to check/switch off the printer; no late confirmation, no automatic reopen |
| Two programs on one port | Interleaved bytes, stolen replies | Tri-state holder check, fail closed; one `marlin` driver per port inside AMPI |
| Baud mismatch | Garbage or silence | Setup search tries 115200 then 250000 (`usb.BAUD_RATES`) and stores the rate; Connect uses only the stored rate and reports "no answer at <rate> baud" |
| Emergency stop not confirmed | `M112` has no acknowledgement; the board may not halt | Offer `M112` only with `EMERGENCY_PARSER`; `HALTED` drains all lines without logging raw `M115`; report `sent` ("written, halt unconfirmed") with `ok=None` and always name the power switch; `failed` marks offline, tells the user to cut the power and has no `M524` fallback; after `M112` UI says switch off and on, then Connect |
| Command stalled by `busy:`/wait | Control request must wait behind the pending command (a 75 s dwell or heat wait) | One driver-owned control task waits for the slot (pollers start nothing new while it waits); the caller gets "queued"/"sent" (`ok=None`) after the 15 s budget and the task still confirms in the background (no state-machine 15 s deadline); a second control is refused at once; an EP cancel supersedes a pause/resume; honest texts name the display; explicit Connect only after a link loss |
| Wrong or repeated file start | Arbitrary filename or stale selection | Start sequence `M21`, fresh `M20`, exact short-name match, guard, `M23`, guard, `M24`; listing dropped on every mount/card error/reconnect/generation change; short-name validator on the raw name; guard callback reads Hub state at call time |
| Heater-off offered but not in stage 1 | UI/safety paths call `heaters_off()` although Marlin stage 1 sends no heater-off | Driver raises `NotSupported`; every existing caller (panel button, global/soft stop, automatic reactions, failed-hard-stop fallback) handles it (or is fixed and tested) and says heaters must be switched off at the printer |
| Reset kills SD print on Connect | Opening the port pulls DTR | No open at startup, no automatic reconnect in stage 1; explicit Connect with reset warning and port check |
| Thermal protection off/missing | No firmware runaway protection | Warning state; user-only acknowledgement before any SD start/resume for all sources |

### Privacy, texts and data

- `M115` contains a UUID and sometimes serial-like machine names. `usb.parse_m115()` drops the UUID before any field
  is stored; the driver never logs or shows raw `M115` lines or serial numbers. **Logs:** `HALTED` and every other
  log line carry only firmware family and version, never the raw `M115` line; this includes the reader thread,
  reader faults, disconnect logging and lines drained in `HALTED`. `area` contains no identity.
- All new server texts go through `tr()` with entries in `ampi/locales/de.json`; web texts through `t()` with
  `ampi/web/i18n/de.json`; `tests/test_i18n.py` and `tests/test_web_i18n.py` stay green. This includes the
  unchecked dialog, emergency-stop `sent`/`failed` and cut-power texts, after-`M112` switch-off-and-on-then-Connect
  text, Connect confirmation, thermal warning and acceptance in Start and Resume, lost-reply offline reason,
  unknown job state, heater-off `NotSupported` refusal and policy `LINK` texts.
- No real host names, IP addresses, serial numbers, UUIDs, access codes or geometry of a real board in committed
  tests or docs; no real printer is contacted by tests. Examples use only 192.168.1.50, localhost or 192.0.2.x.
  Bench fixtures are sanitised or synthetic (UUID removed, identifiers replaced, geometry made up); the original
  capture stays a local, access-controlled file outside the repository and is never committed.

## Stage 2 – moved features (designed in outline, not enabled before stage 1 and a bench test)

Upload, streaming and automatic reconnect move to stage 2 and need a bench test on a real Marlin board before they
may be enabled. The following design points stay binding for stage 2, together with the review findings about them that were
moved there:

- **SD upload (8.3 only, checked).** Requires `SDCARD` + `SD_WRITE`. Raw-name validation before any normalisation;
  upload names must be exact 8.3; normal `.gcode` names need an explicit canonical naming rule (for example a
  user-visible rename to `.GCO`) that is shown in backend and UI. Numbered lines with checksum over the same
  single-command writer. `M110 N0` resets and confirms the line counter at the start of every numbered upload or
  stream; the resend ring (32 lines) is cleared there. After `M29` a fresh `M21` + `M20` authorises the actual
  listed name; `PrinterDriver.upload()` returns that name and `Hub.send_file()` uses it for `start_print()`, storage
  bookkeeping and events. `BINARY_FILE_TRANSFER`, meatpack and long-filename upload (`LFN_WRITE`) stay out.
- **Streaming from AMPI.** `Hub.send_file(..., mode="upload" | "stream")`, a validated `mode` field in
  `printer_send()` and `app.js`, `start_stream()` on the base driver, `state.can_stream`; `start=False` with
  `mode="stream"` is an error. Always exactly one numbered line in flight; no `ADVANCED_OK` window.
- **Numbered-line protocol.** Line format `N<line> <command>*<xor>`; `Error:checksum mismatch`/line-number errors
  enter an atomic `RESEND_TXN`; status lines (`T:`, `busy:`, `echo:`, `//action:`) are transport-transparent
  inside the transaction and never break the burst; a resend requires a parsed `Resend: m` with `m == n`, an
  `Error:`+`ok` without `Resend:` is an uncertain-execution stop, never a guessed resend. Resend of an
  already-acknowledged line (`m < n`) gets its own honest message ("firmware requested an already acknowledged
  line; AMPI did not resend it and stopped the job") and `m > n` and lost `ok` get the acknowledgement-lost message;
  "may have been executed twice" is reserved for a path where AMPI actually resends. Three resends or a second
  storm in 30 s is a link fault. No auto-resume.
- **Deadline classes for streamed commands.** Add a motion/long-command class with a conservative command-derived
  bound (distance/feed plus acceleration and margin) so a valid long move is not aborted at 60 s; keep dwell `G4`
  (parameter-derived), homing/probing (`G28`/`G29`) and heater-wait (`M109`/`M190`) classes; malformed parameters
  fall back to the normal class. `M155`/`M27 S3` autoreports are already enabled in stage 1 when the caps say
  so; stage 2 adds only the streaming interleaving rules.
- **`//action:` and prompts with streaming.** Printer-originated pause/cancel stops the sender after the in-flight
  `ok` and discards unsent lines; resume never restarts the sender. Prompt handling (if ever answered) needs
  explicit prompt suspension from the first prompt line until answer/`ok` or a bounded prompt deadline with
  hardware-switch advice; `M876`, `M108` and priority-path heater commands stay cut unless separately approved with
  bench evidence.
- **`heaters_off()`** sends ordinary `M104 S0`/`M140 S0` (and `M141 S0` only with `CHAMBER_TEMPERATURE:1`), never on
  a priority path; `M191` is never an off command.
- **Automatic reconnect (opt-in, stage 2 only).** Any automatic reopen is a separate path from interactive
  `reconnect`: shared port-free check, connection generation and event log, no confirmation dialog. It must not
  rely on a pre-loss `M27` idle poll as proof of idle at reopen time; either keep it fail closed (explicit Connect
  only, default) or document the destructive reset of a display-started SD print during the outage as an accepted
  residual risk of the explicit opt-in. `open_at_startup` likewise needs its own warning/evidence.
- **Marlin branch in `gcode_check.py`.** An explicit `kind == "marlin"` branch (foreign-firmware commands become
  errors, documented-Marlin-unknown commands warnings) is needed once AMPI sends its own G-code; until it and its
  tests exist the ADR claims no Marlin foreign-command check.

## Not in this stage

- **Upload to the SD card** including long-filename upload and binary transfer: stage 2, bench first.
- **Streaming G-code from AMPI**, including `ADVANCED_OK` pipelining, `M108` wait-abort injection, `M876` prompt
  answers, priority-path heater commands, park/end scripts: stage 2 or cut as stated there.
- **Automatic opening at startup and automatic reconnect:** explicitly excluded from stage 1 by the owner's
  decision; only the explicit Connect action exists.
- **Recovery after `M112` through AMPI** (`M999`/`firmware_restart`): excluded; power cycle and Connect.
- **`heaters_off()`:** stage 2. (`M155`/`M27 S3` autoreport is stage 1 when capped, above.)
- **More baud rates** than `usb.BAUD_RATES` (115200, 250000), automatic port selection by content, RTS/CTS boards.
- **SD card management** beyond list/start/pause/resume/cancel (no delete, upload, folders; non-ASCII or unusable
  names are not startable).
- **Bed mesh, PID tuning, firmware upload, jogging/homing and the printer's own display menu entry.**
- **Downloading a file from the SD card:** Marlin has no standard read-file command; SD starts stay explicitly
  unchecked with a user-only confirmation.
- **Host-side thermal plausibility checks** (planned alert only, never replacing firmware protection).

## Alternatives considered

- **OctoPrint bridge (phase 8a).** Works where OctoPrint runs, but requires a second print-host service, its API
  key and pairing for every plain USB printer. The OctoPrint driver stays optional; this ADR does not duplicate it
  (OctoPrint driver speaks REST, Marlin driver speaks G-code). Rejected for plain USB boards.
- **Klipper.** Needs flashing the board and a host computer, a firmware change far outside a printer assistant's
  job. Rejected.
- **Doing nothing.** The USB port check stays a dead end. Rejected.
- **A separate external host tool (Pronterface/Printrun) driven via command line.** Fragile text scraping, no clean
  protocol, GPL runtime dependency, contradicts the clean-room rule. Rejected.
- **Downloading SD files for checking.** No standard Marlin read-back command; firmware extensions only work on
  some boards. Rejected in favour of explicit unchecked confirmation.

## Consequences

- AMPI reads stock Marlin printers and controls SD-card prints over USB in stage 1; no file is uploaded or streamed
  yet. Upload, streaming and automatic reconnect are stage 2 after a bench test.
- `pyserial` becomes a required dependency (BSD-3-Clause, pure Python, already lazily imported by `ampi/usb.py`);
  `pyserial-asyncio` is not used. No second service.
- `usb.parse_m115()` changes shape (adds `caps` bool map and `area`, keeps `capabilities`); `_held_elsewhere()`
  becomes tri-state; USB setup messages change; German catalog entries are added for every new text.
- `PrinterDriver` gains `validate_upload_name()` (stage 1: 8.3 short-name form), `start_check_mode()`, the
  `EmergencyStopResult` outcome contract (`sent`/`failed`), and `start_print(file, guard)` / `resume(..., guard)`
  callbacks the Hub supplies; `Hub.perform()` gains `accept_thermal_risk` and the `reconnect` action; `policy.py`
  gains class `LINK` bypassing offline and stale checks; `web.py.ACTIONS` gains `reconnect`; heat-off callers handle
  `NotSupported`; the thermal risk acknowledgement is a per-printer setting (no new `PrinterState` field in stage 1).
  `Hub.send_file()` and `start_stream()` are not changed in stage 1.
- On boards that reset when the port opens, Connect can end a display-started SD print; AMPI warns on every
  Connect and never opens automatically.
- A lost `ok` or a stalled command makes AMPI close the port, mark the printer offline with a reason and report
  "not confirmed"; the user connects again explicitly. The printer may keep running until the user acts at the
  machine (no `M108` injection in stage 1), and this is never presented as success.
- Some reply shapes are not bench-captured yet (see Tests); those paths stay synthetically tested and are enabled
  only after separately approved bench evidence.

## Tests

- **Fake Marlin in Python** (`tests/fake_marlin.py`): serial-like object, fake clock, injected port, `M112`
  bypassing a waiting command; `ok P15 B3`, `Cap:` lines including explicit `:0`, `area:{…}`, `M115`, `ok T:…`,
  `echo:busy:` during a slow command, `M20` (with and without trailing `/long name`), `M21`/`M23`/`M24`/`M25`/
  `M27`/`M524`, `M114`, dummy sensors, a fake whose `readline()` blocks beyond the join bound or raises a read
  error, `Unknown command` for `M524`, and capability cases. `M155`/`M27 S3` autoreports also during a long
  SD command, an SD print executing a long command (SD dwell or heat wait) with host commands queued behind
  it (busy keep-alives, `W:` heat-wait lines every 1 s, M155 suppressed while heating), both silent and
  `Not SD printing` idle SD autoreports, `Done printing file` (no period) at end of file, EP `M524`
  (flag at receive, abort at the executing command's end dropping every queued host line; idle queue:
  abort at once then its `ok`; `sd_abort_gcode` lines) and `M118` bare/`E1` echo forms. No network,
  no serial port, no real time.
- **Protocol unit tests** (no driver): reply state machine (`IDLE`, `WAIT_OK`, `ERROR_SEEN`, `HALTED`);
  `Error:Unknown command`/`echo:Unknown command` followed by `ok` completes once with that error and never
  completes a later command early; informational `echo:` never completes anything; `ok` in `IDLE`/`HALTED` owns
  nothing; parse of `ok`, `ok T:`, `busy:`, `Error:` classes, `//action:`, prompt lines, `M27`, `M114`, `M20`;
  capability gating, explicit `:0` vs missing; `parse_m115()` caps/area/UUID omission; short-name validator (exact
  8.3 form and raw control chars, `;`, `*`, `/`, `\`, spaces); inactivity vs absolute deadlines; only `busy:`
  (and, while pending, a `W:` heat-wait report) resets inactivity, and keep-alives carry an ordinary command
  past 60 s up to the 20 min cap while `M115` (`allow_long=False`) keeps the 60 s rule and control commands
  follow the ordinary rule (no 15 s state-machine deadline); `SYNC_WAIT`/`SYNC_GOT` marker resync after an
  EP `M524` (discard oks until the expected marker and its `ok`, busy keeps it alive, fatal halts);
  any deadline closes the port and marks offline (no probe; the one EP-`M524` marker resync excepted);
  software-flow-control refusal.
- **Driver tests** against the fake: baud order 115200 then 250000 and "no answer"; resetting and non-resetting
  board; no open at startup and no automatic reopen (offline until explicit Connect); `reconnect` through
  `Hub.perform()` and the real HTTP action route with `LINK` policy (allowed offline and after `STALE_S`, blocked
  by lock, confirmation, event logged, port check, non-user callers refused; allowlist accepts `reconnect`);
  Stage 1 flow with `M105`, `M114`, `SDCARD`/`M21` presence and card removal, `M20` listing, `M23`→`M24`,
  `M25` pause, `M24` resume, `M524` cancel, `M524` `Unknown command` honest report, `M27` progress and
  `Not SD printing`; `//action:` alert without consuming `ok`; prompts alert-only with no `M876` and no deadline
  suspension; `SERIAL_XON_XOFF:1` refusal; `send_file`/`upload` not offered for Marlin in stage 1; guard failure
  between `M23` and `M24` sends no `M24`; busy-port `held`/`unknown`; `M112` returns `sent`/`failed`, no `M999`
  and no `firmware_restart`; thermal-risk gate for `start_print`/`resume` in `Hub.perform()` for all sources;
  policy `LINK`/`SAFE`/`START` checks; reader join timeout (`ReaderStuck`, no close under live reader, reaper closes
  after exit); queue overflow observed in reader; UUID never stored/logged; all new texts have German entries.
  Stage B: pause during short SD dwells confirmed; pause during a 75 s dwell returns "sent" within the
  15 s caller budget and confirms `paused` in the background; pause queued behind a poll returns "queued"
  and writes `M25` only after the poll's `ok`; dead link while a control waits gives an honest error;
  EP cancel during a dwell (priority `M524`, superseded poll, dropped first marker, later marker synced,
  confirming `M27` = `cancelled`, port open, no `lost_reply` alert) and on an idle queue; stray `ok` after
  `M524` completes nothing; resync failure and cable pull during resync give the "probably cancelled"
  text, offline and closed; no `M524` without a started print; non-EP cancel stays ordinary with the
  lost-reply "may have been cancelled" text; second-control/second-cancel refusals; EP cancel superseding
  a queued pause; Disconnect/M112 during a background control; `control_unconfirmed` cleared by a later
  confirmed control and by Connect; hub `perform()`/confirm returning the sent text (event carries it,
  `ok` is `None`).
- **Named tests** (each binding rule of stage 1 has at least one):
  1. `test_deadline_lost_reply_closes_port_and_marks_offline` — deadline of `M105`, `M20`, `M23`, `M24` and a
     control command closes the port, marks offline with a lost-reply reason, resolves the pending future "not
     confirmed", sends no probe/resync bytes, and never lets a late `ok` release a later command; explicit Connect
     required.
  2. `test_hub_start_opens_no_port_and_loss_schedules_nothing` — through the real Hub start: zero port opens at
     startup and after simulated link loss; explicit Connect creates one generation-owned reader/writer/poller;
     `stop()` cancels the generation and closes.
  3. `test_hub_guard_callback_reads_current_state_before_m23_and_m24` — the Hub-supplied guard reads current lock,
     stop epoch, connection generation and user-only force at call time; lock/stop/reconnect/non-user force
     injected between `M23` and `M24` sends no `M24` and reports "selected but not started".
  4. `test_start_sequence_fresh_m20_and_stale_listing_dropped` — `M21`, fresh `M20`, exact short-name match,
     guard, `M23`, guard, `M24` in one sequence; card-A/card-B same-name stale selection never sends `M24`;
     listing dropped on mount, card error, reconnect and generation change.
  5. `test_after_m112_no_firmware_restart_and_power_cycle_text` — no restart button/capability and HTTP refusal for
     `firmware_restart`; no `M999`; UI says switch the printer off and on, then Connect.
  6. `test_heaters_off_not_supported_in_panel_global_stop_reactions_and_fallback` — driver raises `NotSupported`;
     device-panel button, global/soft stop, automatic reactions and failed-hard-stop fallback handle it and say
     heaters must be switched off at the display/power switch, with no heater-off claim.
  7. `test_m112_returns_sent_or_failed_failed_offline_cut_power_no_m524` — lock timeout and write exception both
     return `failed`, mark offline and tell the user to cut power, with no `M524` bytes sent; successful write
     returns `sent`, `ok=None`, unconfirmed text; no fallback.
  8. `test_logs_have_only_firmware_family_and_version_in_halted_and_reader_faults` — a late raw `M115` in
     `HALTED`, reader fault or disconnect puts only firmware family and version in every log line; UUID and
     serial-like values appear nowhere.
  9. `test_thermal_acknowledgement_in_start_and_resume_dialogs_per_printer_until_given` — Start and Resume both
     ask per printer until accepted; user `accept_thermal_risk` retry persists and is forwarded at the HTTP body
     top level; AI/MCP/queue refused.
  10. `test_m27_poll_5s_and_confirm_after_pause_resume_stop_shows_unknown` — `M27` every 5 s while an SD print
     runs and once right after pause, resume or stop; job state shows "unknown" until that answer, never
     confirmed; `SD printing byte` means active or paused, `Not SD printing` clears.
  11. `test_m20_parser_and_short_name_validator_only_short_names_in_m23` — `Begin file list`/`End file list`,
     `<short> <size>[ /<long>]`, directory entries ignored; validator accepts exactly the 8.3 short form; assert
     exact `M23` bytes use only the short name; long name display only.
  12. `test_reader_read_error_offline_and_fails_pending_immediately` — read exception during an SD print is
     reported out of band, marks offline at once and fails every pending command at once without waiting for
     deadlines; pollers stop, no late confirmation, no automatic reopen.
  13. `test_geometry_maps_to_existing_fields_no_new_state_fields` — nested `area` becomes "[max.x-min.x,
     max.y-min.y, max.z-min.z]`, invalid/incomplete area stays `None`; `M114` publishes XYZ only and discards
     validated `E:`; no new `PrinterState` fields exist in stage 1.
- **Bench capture**: only reply shapes actually present are labelled bench-verified with sanitised fixtures: `ok`,
  `ok P15 B3` / `ok T:…`, `M115` with `Cap:`/`area`, `M20`, `M27` / `Not SD printing`, `M114`, `M21`, `M23`/`M24`,
  `M105`, `M112` halt behaviour. Shapes not in the capture stay explicitly synthetic/unverified until separately
  approved evidence: `M25`, `M524`, `SD printing byte`, `//action:`, prompt lines, `Unknown command`, thermal
  halt, disconnect. Committed fixtures use synthetic/sanitised identifiers and geometry, never the capture's UUID
  or real serial/geometry.
- **Bench board** (Marlin bugfix-2.1.x with dummy thermistors at 25 °C): only after fake tests pass, at the
  owner's bench with the owner present. Read-only checks (`M115`, `M105`, `M20`, `M27`, `M114`) first; control
  commands (`M23`/`M24`/`M25`/`M524`, `M112`) only after asking the user, one at a time, printer in a safe state,
  hand on the power switch. No automatic test suite opens a real port.
- New tests plus `tests/test_i18n.py`, `tests/test_web_i18n.py`, `tests/test_privacy.py` run before review.

## Answered questions (2026-12-28)

1. **Unchecked SD start.** A user may start an SD file AMPI could not check, after a distinct "unchecked" dialog;
   AI, MCP and the print queue never can.
2. **Port holder unknown.** AMPI fails closed; the per-printer setting `allow_unverified_port` lifts it after the
   warning.
3. **Baud order of the setup search.** Unchanged: 115200, then 250000. Connect uses only the stored rate.
4. **`pyserial`.** Stays a required dependency (it already is, for `ampi/usb.py`).
