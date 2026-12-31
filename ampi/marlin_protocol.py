"""Pure Marlin host protocol (stage 1, ADR 0007): line classification, the reply-matching state machine, error
classification and the M20/M27/M114/M105 parsers. No serial port, thread or event loop lives here: the driver feeds
lines in and acts on the results. Everything here is deterministic and testable without hardware.

Marlin acknowledgements are untagged, so at most one ordinary command is outstanding and every state has exactly
one owner for the next ``ok`` (or none). The state machine below is the only place a pending command is resolved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

INACTIVITY_TIMEOUT_S = 10.0     # only echo:busy: (and a pending command's W: report) resets this
ABSOLUTE_DEADLINE_S = 60.0      # applies when no keep-alive was ever seen for the pending command
LONG_COMMAND_CAP_S = 1200.0     # hard cap while keep-alives keep coming (stage A, D2)
CONTROL_DEADLINE_S = 15.0       # caller budget for pause/resume/cancel (stage B: no state-machine deadline)
RESYNC_MAX_MARKERS = 5          # M118 markers written while resynchronising after an EP M524
RESYNC_QUIET_S = 3.0            # quiet time (no keep-alive, no marker) before the next resync marker

DONE_PRINTING_LINE = "Done printing file"   # STR_FILE_PRINTED, no trailing period (VERIFY 5)

# Line kinds returned by classify_line().
OK = "ok"
BUSY = "busy"
ECHO = "echo"
ERROR = "error"
ACTION = "action"
PROMPT = "prompt"
TEMPERATURE = "temperature"
HALT = "halt"
MARKER = "marker"
OTHER = "other"

# Error kinds returned by classify_error().
ERR_UNKNOWN_COMMAND = "unknown_command"
ERR_THERMAL = "thermal"
ERR_HALT = "halt"
ERR_FATAL = "fatal"
ERR_WARNING = "warning"

_THERMAL_WORDS = ("heating failed", "thermal runaway", "maxtemp", "mintemp")
_HALT_PHRASE = "printer halted. kill() called!"
_STOPPED_PHRASE = "printer stopped due to errors"
# Marlin's kill-screen line names one heater and the reason as the whole line ("echo:E0 HEATING FAILED").
_KILL_SCREEN_ECHO = re.compile(r"^echo:\s*\S{1,12}\s+(?:err:\s*)?(?:heating failed|thermal runaway|maxtemp|mintemp)\b"
                               r"[\s!.]*$")
# Marlin's fan tachometer check: when idle it only switches that hotend's heater off and carries on; while
# printing hot it calls kill(), which sends the halt line (fancheck.cpp report_speed_error).
_WARNING_PREFIXES = ("error:fan speed",)


def _may_name_a_thermal_stop(low: str) -> bool:
    """Only error-shaped lines can report a thermal stop: an Error: line, Marlin 1.0's ": Extruder switched off.
    MINTEMP triggered !" continuation and the kill-screen echo. Data lines never do: M360's Config:...MaxTemp,
    a file named MAXTEMP~1.GCO in M20, M117/M118 text or an M503 report."""
    return low.startswith("error:") or low.startswith(":") or bool(_KILL_SCREEN_ECHO.match(low))


def is_stopped_line(line: str) -> bool:
    """True only when Marlin 1.0's stopped sentence starts the line, optionally after "Error:". A stopped board
    answers G0-G3 with the sentence and no prefix, then ok (bench 2026-12-31). Anchored like the thermal words:
    the sentence inside an echo: text, an M117/M118 message or an M20 file name must never halt."""
    low = (line or "").strip().lower()
    if low.startswith("error:"):
        low = low[len("error:"):].lstrip()
    return low.startswith(_STOPPED_PHRASE)


_TEMP_TOKEN = re.compile(r"\b(T\d*|B):\s*(-?\d+(?:\.\d+)?)\s*(?:/\s*(-?\d+(?:\.\d+)?))?")
_OK_COUNTS = re.compile(r"\bP(\d+)\b.*\bB(\d+)\b")
_M27_BYTES = re.compile(r"SD printing byte\s+(\d+)\s*/\s*(\d+)")
_M114_TOKEN = re.compile(r"\b([XYZE]):\s*(-?\d+(?:\.\d+)?)")
_M114_TOKEN_LOOSE = re.compile(r"\b([XYZE]):\s*(\S*)")
_WAIT_TOKEN = re.compile(r"\bW:\s*(\?|-?\d+(?:\.\d+)?)")
_SHORT_NAME = re.compile(r"^([^\s;*/\\.]{1,8})\.([^\s;*/\\.]{1,3})$")
_MARKER = re.compile(r"^(?:echo:)?(AMPI-MARK-\d+-\d+)$")


@dataclass(frozen=True)
class Temperatures:
    """One M105 report. A missing target stays None; only the first hotend (T/T0) is stage 1's hotend."""

    hotend: float | None = None
    hotend_target: float | None = None
    bed: float | None = None
    bed_target: float | None = None
    heat_wait: str | None = None    # raw W: value ("?" or a number as text); None without a W: token


@dataclass(frozen=True)
class ErrorInfo:
    """Classification of one error-shaped line. ``fatal`` lines halt (ADR: thermal/halt/unmatched Error:)."""

    kind: str
    message: str
    fatal: bool


@dataclass(frozen=True)
class ParsedLine:
    """One received line, classified. Fields that do not apply stay None/empty."""

    kind: str
    raw: str
    temps: Temperatures | None = None
    planner: int | None = None        # ok P15 B3: parsed for display only, never enlarges a window
    buffer: int | None = None
    action: str | None = None         # verb after //action:
    prompt: str | None = None         # prompt line text (without any //action: prefix)
    busy_kind: str | None = None      # "processing" / "paused" / "" after echo:busy:
    echo_text: str | None = None
    marker: str | None = None         # AMPI-MARK-<digits>-<digits> (M118 reply, bare or echo:)
    error: ErrorInfo | None = None


def parse_temperatures(text: str) -> Temperatures | None:
    """``T:210.0 /200.0 B:60.0 /60.0`` (also inside an ``ok T:...`` line); None without any T/B token."""
    hotend = hotend_target = bed = bed_target = None
    seen = False
    for axis, cur, target in _TEMP_TOKEN.findall(text or ""):
        seen = True
        if axis == "B":
            if bed is None:
                bed, bed_target = float(cur), (float(target) if target else None)
        elif axis in ("T", "T0") and hotend is None:
            hotend, hotend_target = float(cur), (float(target) if target else None)
    wait = _WAIT_TOKEN.search(text or "")
    return Temperatures(hotend, hotend_target, bed, bed_target,
                        wait.group(1) if wait else None) if seen else None


def parse_m105(line: str) -> Temperatures | None:
    """Alias-free M105 entry point: parse a (possibly ok-prefixed) temperature report line."""
    return parse_temperatures(line)


def classify_error(line: str) -> ErrorInfo | None:
    """Classify an error-shaped line, or None for a line that is no error.

    Benign per-line: ``Unknown command`` (as ``Error:`` or ``echo:``). A warning, which never halts and never fails
    the pending command: ``Error:Fan speed E<n>``. Fatal: the halt line, the thermal lines (heating failed / thermal
    runaway / MAXTEMP / MINTEMP, only in error-shaped lines) and every other unmatched ``Error:``.
    """
    text = (line or "").strip()
    low = text.lower()
    if _HALT_PHRASE in low:
        return ErrorInfo(ERR_HALT, text, True)
    if "unknown command" in low and (low.startswith("error:") or low.startswith("echo:")):
        return ErrorInfo(ERR_UNKNOWN_COMMAND, text, False)
    if low.startswith(_WARNING_PREFIXES):
        return ErrorInfo(ERR_WARNING, text, False)
    if _may_name_a_thermal_stop(low) and any(word in low for word in _THERMAL_WORDS):
        return ErrorInfo(ERR_THERMAL, text, True)
    if low.startswith("error:"):
        return ErrorInfo(ERR_FATAL, text, True)
    return None


def classify_line(line: str) -> ParsedLine:
    """Classify one received line (ADR bullet 'Reply matching state machine'). Never raises."""
    raw = (line or "").strip()
    low = raw.lower()
    # Action and prompt lines are display-only data: their text is never an error or a halt.
    if low.startswith("//action:"):
        verb = raw[len("//action:"):].strip()
        if verb.lower().startswith("prompt"):
            return ParsedLine(PROMPT, raw, action=verb, prompt=verb)
        return ParsedLine(ACTION, raw, action=verb)
    if low.startswith("prompt_") or low.startswith("prompt:") or low.startswith("echo:prompt"):
        return ParsedLine(PROMPT, raw, prompt=raw)
    if is_stopped_line(raw):
        # Old-form stopped line (prefixed block line or the bare G0-G3 refusal). The driver
        # intercepts it into the stopped state while connected; reached here (e.g.
        # during greeting) it is the fatal-halt shape like the rest of the block.
        return ParsedLine(HALT, raw, error=ErrorInfo(ERR_HALT, raw, True))
    error = classify_error(raw)
    if _HALT_PHRASE in low:
        return ParsedLine(HALT, raw, error=error)
    if low == "ok" or low.startswith("ok "):
        counts = _OK_COUNTS.search(raw)
        return ParsedLine(OK, raw, temps=parse_temperatures(raw),
                          planner=int(counts.group(1)) if counts else None,
                          buffer=int(counts.group(2)) if counts else None, error=error)
    marker_match = _MARKER.match(raw)
    if marker_match:
        return ParsedLine(MARKER, raw, echo_text=marker_match.group(1), marker=marker_match.group(1))
    if low.startswith("echo:busy:"):
        return ParsedLine(BUSY, raw, busy_kind=raw[len("echo:busy:"):].strip(), echo_text=raw[5:])
    if low.startswith("error:"):
        return ParsedLine(ERROR, raw, error=error)
    if low.startswith("echo:"):
        return ParsedLine(ECHO, raw, echo_text=raw[5:], error=error)
    temps = parse_temperatures(raw) if (raw.startswith("T") or " T:" in raw or " B:" in raw) else None
    if temps is not None and _TEMP_TOKEN.search(raw):
        return ParsedLine(TEMPERATURE, raw, temps=temps)
    return ParsedLine(OTHER, raw, error=error)


# -- reply-matching state machine ------------------------------------------------------------------------------------

IDLE = "IDLE"
WAIT_OK = "WAIT_OK"
ERROR_SEEN = "ERROR_SEEN"
HALTED = "HALTED"
SYNC_WAIT = "SYNC_WAIT"           # after an EP M524: expected M118 marker not seen yet
SYNC_GOT = "SYNC_GOT"             # expected marker seen, waiting for its ok
DRAIN = "DRAIN"                   # command done, but extra oks (M999/M108/Resend) are still owed to nobody


@dataclass(frozen=True)
class FeedResult:
    """Outcome of feeding one line (or checking a deadline). A pending command is resolved at most once: only a
    result with ``completed_command`` set carries its resolution."""

    outcome: str                     # completed/error_seen/halted/deadline/aborted/noise_ok/ignored/drained
    state: str
    completed_command: str | None = None
    error: str | None = None         # recorded per-line error, fatal error, or deadline reason
    resets_inactivity: bool = False
    line: ParsedLine | None = None


class ReplyStateMachine:
    """Who owns the next ``ok`` (ADR table). IDLE: nobody. WAIT_OK: the pending command. ERROR_SEEN: the command
    that raised the per-line error (its closing ok completes it once with that error). HALTED: nobody, every line
    is drained until reconnect. busy:/T:/echo://action:/prompt lines never complete a command in any state; only
    exact ``echo:busy:`` kinds (and, while pending, a ``T:`` line carrying ``W:``) reset inactivity and count as
    keep-alives. Keep-alives carry an ordinary command past the 60 s deadline up to ``LONG_COMMAND_CAP_S``;
    control commands follow the same rule (stage B: 15 s is only the caller's budget) and
    ``allow_long=False`` (Connect's M115) keeps the 60 s rule."""

    def __init__(self, inactivity_timeout_s: float = INACTIVITY_TIMEOUT_S, absolute_deadline_s: float = ABSOLUTE_DEADLINE_S,
                 control_deadline_s: float = CONTROL_DEADLINE_S, long_command_cap_s: float = LONG_COMMAND_CAP_S):
        self.inactivity_timeout_s = inactivity_timeout_s
        self.absolute_deadline_s = absolute_deadline_s
        self.control_deadline_s = control_deadline_s
        self.long_command_cap_s = long_command_cap_s
        self._state = IDLE
        self._pending: str | None = None
        self._error: str | None = None
        self._started: float | None = None
        self._last_activity: float | None = None
        self._control: bool = False
        self._last_busy: float | None = None
        self._allow_long: bool = True
        self._expected_marker: str | None = None
        # Per-pending terminal overrides (step 5): None means "use the machine default"
        # for this pending command only; they never leak into the next begin().
        self._eff_inactivity: float | None = None
        self._eff_absolute: float | None = None
        self._eff_long_cap: float | None = None
        self._extra_oks_after: int = 0      # extra oks still owed after the pending command completes
        self._drain_oks_left: int = 0

    @property
    def state(self) -> str:
        return self._state

    @property
    def pending(self) -> str | None:
        return self._pending

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def last_busy_at(self) -> float | None:
        return self._last_busy

    @property
    def expected_marker(self) -> str | None:
        return self._expected_marker

    @property
    def draining(self) -> bool:
        """True while extra oks are still owed (DRAIN) or a marker resync is running: no writer may start."""
        return self._state in (DRAIN, SYNC_WAIT, SYNC_GOT)

    @property
    def drain_oks_left(self) -> int:
        return self._drain_oks_left

    def _clear_overrides(self) -> None:
        self._eff_inactivity = self._eff_absolute = self._eff_long_cap = None
        self._extra_oks_after = 0
        self._drain_oks_left = 0

    def busy_recent(self, now: float) -> bool:
        return (self._pending is not None and self._last_busy is not None
                and now - self._last_busy <= self.inactivity_timeout_s)

    def begin(self, command: str, now: float = 0.0, control: bool = False, allow_long: bool = True,
              inactivity_timeout_s: float | None = None, absolute_deadline_s: float | None = None,
              long_cap_s: float | None = None, expect_extra_ok: bool | int = False) -> None:
        """Take the single ordinary slot. Raises RuntimeError unless IDLE: one command at a time, no pipelining.
        A new command never inherits the previous one's keep-alive (DECISIONS-A correction 2).
        The optional overrides apply to THIS pending command only (terminal long/silent rows,
        ADR 0010 step 5): None keeps the machine default. ``expect_extra_ok`` (bool or count)
        says the firmware will send that many further oks after this command's own ok
        (M999 double-ok, a Resend triple); the machine then drains in DRAIN instead of IDLE
        so a late duplicate can never complete the next command (D1/X38)."""
        if self._state != IDLE or self._pending is not None:
            raise RuntimeError(f"ordinary slot is busy in state {self._state}")
        self._state, self._pending, self._error = WAIT_OK, command, None
        self._started = self._last_activity = now
        self._control = control
        self._last_busy = None
        self._allow_long = allow_long
        self._eff_inactivity = float(inactivity_timeout_s) if inactivity_timeout_s is not None else None
        self._eff_absolute = float(absolute_deadline_s) if absolute_deadline_s is not None else None
        self._eff_long_cap = float(long_cap_s) if long_cap_s is not None else None
        self._extra_oks_after = int(expect_extra_ok) if expect_extra_ok else 0
        self._drain_oks_left = 0

    def queue_extra_ok(self, count: int = 1, now: float = 0.0) -> None:
        """Owe ``count`` more oks after the pending command (the M108-while-waiting case: the
        M0's ok comes first, M108's own ok second). In DRAIN it simply extends the drain."""
        if count <= 0:
            return
        if self._state == DRAIN:
            self._drain_oks_left += count
            self._last_activity = now
        elif self._pending is not None:
            self._extra_oks_after += count
        elif self._state == IDLE:
            # No pending command owns the next ok (M108 breaking a firmware-side wait,
            # e.g. an SD prompt): enter DRAIN directly so the coming oks are accounted
            # for instead of completing whatever command starts next.
            self._state = DRAIN
            self._drain_oks_left = count
            self._started = self._last_activity = now

    def enter_stopped_drain(self, now: float = 0.0) -> FeedResult:
        """Resolve a WRITTEN pending command halted by the old-form stopped block and
        keep ownership of its possibly-late ok: enter DRAIN owing that ok PLUS every
        extra ok already queued for this command (an M999's second ok, an owned
        M0's M108 ok) instead of the pre-write abort (which assumes nothing was
        written). The pending's own deadline overrides keep bounding the drain."""
        owed = 1 + self._extra_oks_after
        if self._state == DRAIN:
            owed += self._drain_oks_left
        result = self._resolve("halted", "stopped by old-form halt block", DRAIN, keep_deadline_from=now)
        self._drain_oks_left = owed
        self._extra_oks_after = 0
        return result

    def abort_pending(self, now: float = 0.0) -> FeedResult:
        """Drop the pending command unresolved-by-the-firmware (a pre-write recheck refused it):
        back to IDLE, nothing was written, so no ok is owed. Resolves once as aborted."""
        result = self._resolve("aborted", "aborted before write", IDLE)
        self._clear_overrides()
        return result

    def _resolve(self, outcome: str, error: str | None, state: str, line: ParsedLine | None = None,
                 resets: bool = False, keep_deadline_from: float | None = None) -> FeedResult:
        done, self._pending, self._error = self._pending, None, None
        self._started = keep_deadline_from
        self._last_activity = keep_deadline_from
        self._state = state
        return FeedResult(outcome, state, done, error, resets, line)

    def _complete(self, error: str | None, line: ParsedLine, now: float) -> FeedResult:
        """Resolve the pending command on its ok; if extra oks are owed, enter DRAIN (keeping
        this pending's deadlines for the drain window) instead of plain IDLE."""
        if self._extra_oks_after > 0:
            self._drain_oks_left, self._extra_oks_after = self._extra_oks_after, 0
            return self._resolve("completed", error, DRAIN, line, keep_deadline_from=now)
        self._clear_overrides()
        return self._resolve("completed", error, IDLE, line)

    def enter_sync(self, now: float = 0.0) -> FeedResult:
        """Enter the resync barrier after an emergency-parser M524 was written. A pending ordinary command is
        resolved once as superseded; later oks are discarded until the expected marker and its ok arrive.
        Refuses in HALTED (RuntimeError)."""
        if self._state == HALTED:
            raise RuntimeError("cannot enter sync in HALTED")
        result = self._resolve("superseded", None, SYNC_WAIT)
        self._clear_overrides()
        self._started = self._last_activity = now
        self._last_busy = None
        self._expected_marker = None
        return result

    def expect_marker(self, marker: str, now: float = 0.0) -> None:
        """Name the marker whose bare (or echo:) reply ends SYNC_WAIT. Only in SYNC_WAIT; restarts the
        inactivity window (the driver writes the M118 line right after calling this)."""
        if self._state != SYNC_WAIT:
            raise RuntimeError(f"expect_marker only in SYNC_WAIT, not {self._state}")
        self._expected_marker = marker
        self._pending = f"M118 {marker}"
        self._last_activity = now

    def feed(self, line: str, now: float = 0.0) -> FeedResult:
        parsed = classify_line(line)
        if self._state == HALTED:
            return FeedResult("drained", HALTED, line=parsed)
        if parsed.kind == HALT or (parsed.error is not None and parsed.error.fatal):
            self._clear_overrides()
            return self._resolve("halted", parsed.error.message if parsed.error else parsed.raw, HALTED, parsed)
        if parsed.kind == BUSY:
            # ADR 0007: only the exact "processing" and "paused for user" keep-alives reset inactivity.
            resets = parsed.busy_kind in ("processing", "paused for user")
            if self._pending is not None and resets:
                self._last_activity = now
                self._last_busy = now
            return FeedResult("ignored", self._state, None, None, resets and self._pending is not None, parsed)
        if (parsed.kind == TEMPERATURE and parsed.temps is not None
                and parsed.temps.heat_wait is not None and self._pending is not None):
            # Heat-wait W: report (any value, incl. W:?) counts exactly like a busy keep-alive
            # only while a command is pending; a plain T: line never does (DECISIONS-A 1).
            self._last_activity = now
            self._last_busy = now
            return FeedResult("ignored", self._state, None, None, True, parsed)
        if parsed.kind == MARKER:
            if self._state == SYNC_WAIT and parsed.marker == self._expected_marker:
                self._state = SYNC_GOT
                return FeedResult("sync_marker_seen", SYNC_GOT, line=parsed)
            return FeedResult("ignored", self._state, line=parsed)
        if parsed.kind == OK:
            if self._state == DRAIN:
                self._drain_oks_left -= 1
                self._last_activity = now
                if self._drain_oks_left > 0:
                    return FeedResult("drained", DRAIN, line=parsed)
                self._clear_overrides()
                self._started = self._last_activity = None
                self._state = IDLE
                return FeedResult("drained", IDLE, line=parsed)
            if self._state == SYNC_WAIT:
                return FeedResult("sync_discard_ok", SYNC_WAIT, line=parsed)
            if self._state == SYNC_GOT:
                self._expected_marker = None
                self._clear_overrides()
                return self._resolve("synced", None, IDLE, parsed)
            if self._state == IDLE:
                return FeedResult("noise_ok", IDLE, line=parsed)
            error = self._error if self._state == ERROR_SEEN else None
            return self._complete(error, parsed, now)
        if self._state == DRAIN:
            # Unrelated traffic (T:/echo:/OTHER) must NOT refresh the drain clock:
            # only the owed ok may (above). Otherwise a lost duplicate ok would
            # never time out while autoreports keep arriving (D1/X38, review a#2/b#1).
            return FeedResult("drained", DRAIN, line=parsed)
        if self._state in (SYNC_WAIT, SYNC_GOT):
            # Error lines here belong to commands dropped by the abort's queue clear; never ERROR_SEEN.
            return FeedResult("ignored", self._state, None,
                              parsed.error.message if parsed.error else None, False, parsed)
        if parsed.error is not None and parsed.error.kind == ERR_WARNING:
            # Unsolicited (fan tachometer): it belongs to no command, so the pending one keeps its own result.
            return FeedResult("ignored", self._state, None, parsed.error.message, False, parsed)
        if parsed.error is not None:                       # benign per-line error (Unknown command)
            if self._pending is not None:
                self._state, self._error = ERROR_SEEN, parsed.error.message
                return FeedResult("error_seen", ERROR_SEEN, None, parsed.error.message, False, parsed)
            return FeedResult("ignored", self._state, None, parsed.error.message, False, parsed)
        return FeedResult("ignored", self._state, line=parsed)

    def feed_lines(self, lines, now: float = 0.0) -> list[FeedResult]:
        return [self.feed(line, now) for line in lines]

    def check_deadline(self, now: float) -> FeedResult | None:
        """None while in time. On expiry the pending command resolves once as not confirmed and the machine halts
        (the driver closes the port and marks offline; a late ok then owns nothing). Per-pending terminal
        overrides replace the machine defaults for this command only. In DRAIN the effective inactivity
        window bounds the wait for the owed oks: where no marker/ok proves the count, the caller
        prefers close/reconnect over guessing (D1)."""
        if self._started is None:
            return None
        inactivity = self._eff_inactivity if self._eff_inactivity is not None else self.inactivity_timeout_s
        absolute = self._eff_absolute if self._eff_absolute is not None else self.absolute_deadline_s
        long_cap = self._eff_long_cap if self._eff_long_cap is not None else self.long_command_cap_s
        if self._state == DRAIN:
            if self._last_activity is not None and now - self._last_activity > inactivity:
                self._clear_overrides()
                return self._resolve("deadline", "drain timed out (lost reply)", HALTED)
            return None
        if self._pending is None and self._state not in (SYNC_WAIT, SYNC_GOT):
            return None
        reasons = []
        if self._last_activity is not None and now - self._last_activity > inactivity:
            reasons.append("inactivity timeout (lost reply)")
        # Stage B: control commands have no 15 s state-machine deadline any more (the 15 s is the
        # caller's budget in the driver); they follow the ordinary rule.
        if self._state in (SYNC_WAIT, SYNC_GOT):
            deadline = self._started + long_cap
        elif self._allow_long and self._last_busy is not None and self._state == WAIT_OK:
            deadline = self._started + long_cap
        else:
            deadline = self._started + absolute
        if now > deadline:
            reasons.append("deadline exceeded (lost reply)")
        if not reasons:
            return None
        self._clear_overrides()
        return self._resolve("deadline", reasons[0], HALTED)

    def emergency_halt(self) -> FeedResult:
        """M112 was written: atomically halt, aborting any pending command (never 'confirmed')."""
        self._clear_overrides()
        return self._resolve("aborted", "aborted by emergency stop", HALTED)

    def halt(self, reason: str) -> FeedResult:
        self._clear_overrides()
        return self._resolve("halted", reason, HALTED)

    def reset(self) -> None:
        """Back to IDLE after an explicit Connect (new connection generation)."""
        self.__init__(self.inactivity_timeout_s, self.absolute_deadline_s, self.control_deadline_s,
                      self.long_command_cap_s)


# -- M27 / M114 ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class M27Report:
    printing: bool                   # False for 'Not SD printing'
    current_bytes: int | None = None
    total_bytes: int | None = None
    percent: float | None = None


def parse_m27(line: str) -> M27Report | None:
    """``SD printing byte <a>/<b>`` (percent from a/b; active or paused, M27 cannot tell) or
    ``Not SD printing`` (clears the job). None for any other line."""
    text = (line or "").strip()
    m = _M27_BYTES.search(text)
    if m:
        cur, total = int(m.group(1)), int(m.group(2))
        return M27Report(True, cur, total, (100.0 * cur / total) if total else None)
    if text == "Not SD printing":
        return M27Report(False)
    return None


@dataclass(frozen=True)
class Position:
    """M114, XYZ only. A present E: is validated and discarded (no extruder value is kept);
    ``extruder_valid`` is False when an E: token was present but malformed, so the driver can log it."""

    x: float | None = None
    y: float | None = None
    z: float | None = None
    extruder_valid: bool = True


def parse_m114(line: str) -> Position | None:
    """Parse ``X:.. Y:.. Z:.. E:..`` (also after an ok prefix). Missing fields stay None; None when no
    X/Y/Z/E token is present at all."""
    text = line or ""
    loose: dict[str, str] = {}
    for axis, value in _M114_TOKEN_LOOSE.findall(text):
        loose.setdefault(axis, value)
    if not loose or not any(k in loose for k in "XYZE"):
        return None
    values: dict[str, float] = {}
    for axis, value in _M114_TOKEN.findall(text):
        values.setdefault(axis.lower(), float(value))
    extruder_valid = "E" not in loose or "e" in values
    return Position(values.get("x"), values.get("y"), values.get("z"), extruder_valid)


# -- M20 and the one short-name validator ---------------------------------------------------------------------------


def is_valid_short_name(name: str) -> bool:
    """The one 8.3 short-name validator: exactly NAME.EXT, 1-8 chars before one dot and 1-3 after it,
    printable ASCII 0x20-0x7E, no control char (CR/LF/TAB/DEL), no ';', '*', '/' or '\\', no space.
    Applied to the raw name before any normalisation; an invalid name is never sanitised into a valid one."""
    if not isinstance(name, str) or not _SHORT_NAME.fullmatch(name):
        return False
    return all(0x20 <= ord(c) <= 0x7E and c not in " ;*/\\" for c in name)


# The stage-1 name for the same single validator (PrinterDriver.validate_upload_name delegates here later).
validate_short_name = is_valid_short_name


@dataclass(frozen=True)
class FileEntry:
    short_name: str
    size: int
    long_name: str | None = None
    valid: bool = True               # False: shown as not startable, never sent to M23


_ENTRY = re.compile(r"^(\S+)\s+(\d+)(?:\s*/(.*))?$")


def parse_m20(lines) -> list[FileEntry]:
    """Plain M20: lines between ``Begin file list`` and ``End file list``, each ``<short> <size>[ /<long>]``.
    The long name (may contain spaces) is display only. Directory entries (a name ending '/' without a size)
    and malformed lines are ignored. Every short name is checked with is_valid_short_name on its raw form."""
    if isinstance(lines, str):
        lines = lines.splitlines()
    entries: list[FileEntry] = []
    inside = False
    for raw in lines or []:
        line = (raw or "").strip()
        if line == "Begin file list":
            inside = True
            continue
        if line == "End file list":
            inside = False
            continue
        if not inside:
            continue
        m = _ENTRY.match(line)
        if not m:
            continue                     # directory or malformed: ignored, never guessed
        short = m.group(1)
        long_name = m.group(3).strip() if m.group(3) is not None else None
        entries.append(FileEntry(short, int(m.group(2)), long_name or None, is_valid_short_name(short)))
    return entries
