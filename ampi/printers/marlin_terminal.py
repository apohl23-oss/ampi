"""Manual G-code terminal for Marlin over USB (ADR 0010 section 3, steps 6-7).

The logic lives here, marlin.py only wires it: the shared timeout table, the last-defence
validation, the atomic single-flight gate, the exact-line M112/M108 escapes and the mapping
of CommandOutcome onto TerminalReply. Sends go through the one ordinary slot
(driver._send_ordinary); this module never writes the port itself except for the M108
priority escape, which uses the driver's existing _priority_write. Drivers and the hub put
keys, never prose, into TerminalReply.error; every terminal.* key is listed in
TERMINAL_KEYS for step 13 to translate.
"""

from __future__ import annotations

import re
import time

from .. import marlin_protocol as mp
from .base import TerminalReply

# Every terminal.* error key this module can return (step 13 translates them; no tr() here).
TERMINAL_KEYS = (
    "terminal.busy",
    "terminal.quarantined",
    "terminal.timeout",
    "terminal.disconnected",
    "terminal.stopped_state",
    "terminal.reply_truncated",
    "terminal.invalid_line",
    "terminal.command_error",
    "terminal.halted",
    "terminal.emergency_not_sent",   # exact M112 refused while the slot was busy: nothing written
)

_TOKEN = re.compile(r"^([GM])(\d+(?:\.\d+)?)\b(.*)$", re.IGNORECASE)
_PARAM = re.compile(r"([A-Za-z])\s*(-?\d+(?:\.\d+)?)")
_LINE_NUMBER = re.compile(r"^[Nn]\d+\b")
_W_PARAM = re.compile(r"(?<![A-Za-z])W(?![A-Za-z0-9])", re.IGNORECASE)

# Shared timeout table (ADR 0010 section 3, D4): (inactivity, absolute when never kept
# alive, long cap while kept alive). The default row is the state machine's own 10/60/1200.
DEFAULT_ROW = (10.0, 60.0, 1200.0)
# Silent row when keepalive is unknown (caps-less 1.x-style boards send no busy lines):
# a long command must not look like a lost reply after 10 s of silence.
SILENT_LONG_ROW = (600.0, 900.0, 900.0)
LONG_TOKENS = {"G28", "G29", "G30", "G32", "M48", "M600"}
HEAT_WAIT_TOKENS = {"M109", "M190", "M191"}
WAITING_CAP_S = 3600.0


def _parse(line: str) -> tuple[str, dict[str, float], str]:
    text = (line or "").strip()
    match = _TOKEN.match(text)
    if not match:
        return "", {}, text
    letter, number, rest = match.group(1).upper(), float(match.group(2)), match.group(3)
    token = f"{letter}{int(number)}" if number == int(number) else f"{letter}{number:g}"
    return token, {k.upper(): float(v) for k, v in _PARAM.findall(rest)}, rest


def command_token(line: str) -> str:
    return _parse(line)[0]


def is_waiting_token(line: str) -> bool:
    token, _params, rest = _parse(line)
    if token in ("M0", "M1"):
        return True
    return token == "M43" and bool(_W_PARAM.search(rest))


def is_read_line(line: str) -> bool:
    token, params, _rest = _parse(line)
    if token in ("M105", "M114", "M115", "M119", "M503", "M27", "M31"):
        return True
    if token == "M211" and not params:
        return True
    return False


def expect_extra_ok(line: str) -> bool:
    return command_token(line) == "M999"
def deadline_overrides(line: str, keepalive: bool | None = None,
                       timeout: float | None = None) -> dict[str, float]:
    # Caller timeout (hub clamps to [5, 3600]) wins outright; inactivity follows it so a
    # caller-chosen long wait is not killed early by silence.
    if timeout is not None:
        value = float(timeout)
        return {"inactivity_timeout_s": value, "absolute_deadline_s": value, "long_cap_s": value}
    token, params, rest = _parse(line)
    if is_waiting_token(line):
        return {"inactivity_timeout_s": WAITING_CAP_S, "absolute_deadline_s": WAITING_CAP_S,
                "long_cap_s": WAITING_CAP_S}
    if token == "G4":
        dwell = params.get("P", 0.0) / 1000.0 if "P" in params else params.get("S", 0.0)
        row = max(60.0, dwell + 30.0)
        return {"inactivity_timeout_s": row, "absolute_deadline_s": row, "long_cap_s": row}
    if token in HEAT_WAIT_TOKENS or token == "M303":
        # Silent-heat row (review a#7/b#9): a heat wait can be silent for >10 s on a
        # caps-less 1.x board, so unless busy/W: keep-alive is proven the inactivity
        # window must be the generous silent one, bounded by the 1800 s caps.
        inactivity = DEFAULT_ROW[0] if keepalive is True else 1800.0
        return {"inactivity_timeout_s": inactivity, "absolute_deadline_s": 1800.0,
                "long_cap_s": 1800.0}
    if token in LONG_TOKENS:
        row = (10.0, 600.0, 1200.0) if keepalive is True else SILENT_LONG_ROW
        return {"inactivity_timeout_s": row[0], "absolute_deadline_s": row[1], "long_cap_s": row[2]}
    return {"inactivity_timeout_s": DEFAULT_ROW[0], "absolute_deadline_s": DEFAULT_ROW[1],
            "long_cap_s": DEFAULT_ROW[2]}


def _info_field(info, name, default=None):
    if info is None:
        return default
    if isinstance(info, dict):
        return info.get(name, default)
    return getattr(info, name, default)


def validate(line: str, info=None) -> str:
    # Last defence (ADR section 3): whatever the hub classified, a line that cannot go on
    # this wire is refused here. Returns "" or a terminal.* key. info is a TerminalInfo
    # (or dict); marlin_1x_line_number None means unknown, treated as 1.x (S4).
    text = line or ""
    if not text.strip() or "\n" in text or "\r" in text:
        return "terminal.invalid_line"
    if not text.split(";", 1)[0].strip():
        # Pure comment: Marlin sends no ok for it (bench catalogue), so a line that
        # is empty after comment stripping must never be written expecting one.
        return "terminal.invalid_line"
    if any(ord(c) < 0x20 or ord(c) > 0x7E for c in text):
        return "terminal.invalid_line"
    if _LINE_NUMBER.match(text.strip()):
        return "terminal.invalid_line"
    if "*" in text:
        return "terminal.invalid_line"
    one_x = _info_field(info, "marlin_1x_line_number", None)
    if one_x is None or one_x is True:
        if "N" in text:
            return "terminal.invalid_line"
    cap = _info_field(info, "max_line_length", 255) or 255
    if len(text) > int(cap):
        return "terminal.invalid_line"
    return ""
async def send_terminal(driver, line: str, *, command_id: str, timeout: float | None = None,
                        recheck=None) -> TerminalReply:
    started = time.monotonic()
    text = (line or "").strip()
    # Atomic gate BEFORE any await (D5): a concurrent call is busy at once, never queued.
    # The only escapes while busy are exact M108 (waiting board) and exact M112.
    if getattr(driver, "_terminal_busy", False):
        if text == "M112":
            return await _emergency(driver, command_id, started)
        if text == "M108" and driver.terminal_waiting:
            return _priority_m108(driver, command_id, recheck, started)
        return TerminalReply("busy", [], "terminal.busy", time.monotonic() - started)
    driver._terminal_busy = True
    try:
        return await _send_gated(driver, text, command_id, timeout, recheck, started)
    finally:
        driver._terminal_busy = False


class _Refused(Exception):
    """Pre-write recheck/stopped refusal raised inside the priority mid callback."""
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _priority_m108(driver, command_id: str, recheck, started: float) -> TerminalReply:
    # Owed oks: an AMPI-owned M0/M1/M43 W owns the first ok, M108 owes the second.
    # With no pending owner (firmware-side prompt) BOTH oks are unowned: owe two.
    pending = getattr(driver, "_pending", None)
    owned = pending is not None and is_waiting_token(pending.command)
    owed = 1 if owned else 2
    queued = False
    def _mid() -> None:
        # Runs under the write lock, immediately before the write (contract rule b):
        # hub recheck and the stopped-state defence are fresh HERE, not before the lock.
        nonlocal queued
        if recheck is not None:
            key = recheck()
            if key:
                raise _Refused(key)
        if getattr(driver, "terminal_stopped", False):
            raise _Refused("terminal.stopped_state")
        driver._sm.queue_extra_ok(owed, driver._clock.now())
        queued = True
    try:
        status = driver._priority_write(b"M108\r\n", mid=_mid)
    except _Refused as refused:
        return TerminalReply("aborted", [], refused.key, time.monotonic() - started)
    except Exception as exc:
        if queued:
            # Uncertain emission: the oks may still come. Fault the link instead of
            # retracting ownership and letting a poll own the second ok (b-N2).
            driver._uncertain_priority_write(exc)
        return TerminalReply("disconnected", [], "terminal.disconnected", time.monotonic() - started)
    if status != "ok":
        return TerminalReply("disconnected", [], "terminal.disconnected", time.monotonic() - started)
    driver._terminal_emit("sent", "M108", "manual", command_id)
    if hasattr(driver, "_prompt_shown"):
        driver._prompt_shown = False   # the shown wait was answered by this M108 (b#3)
    return TerminalReply("ok", [], "", time.monotonic() - started)


async def _emergency(driver, command_id: str, started: float) -> TerminalReply:
    # Exact M112 goes to driver.emergency_stop() (ADR section 3 escape). Its result is a
    # write, never a confirmed halt: map to not_confirmed, never ok (X22/D19).
    caps = getattr(driver, "caps", {}) or {}
    if caps.get("EMERGENCY_PARSER") is True:
        # Only the Marlin driver uses this module, and its emergency_stop accepts the
        # emit parameters; no fallback call (a retry could write M112 twice).
        result = await driver.emergency_stop(source="manual", command_id=command_id)
        if result.outcome == "sent":
            return TerminalReply("not_confirmed", [], "safety.emergency_unconfirmed",
                                 time.monotonic() - started)
        driver._terminal_quarantined = True
        return TerminalReply("disconnected", [], "terminal.disconnected", time.monotonic() - started)
    # No emergency parser (1.x): the typed line still goes out as an ordinary command and
    # its ok proves nothing about a halt. But if the slot is busy it must answer at once,
    # never queue behind the very command it should pre-empt (X22 escape).
    lock = getattr(driver, "_ordinary_lock", None)
    control_live = getattr(driver, "_control_waiting", False) or (
        getattr(driver, "_control_task", None) is not None and not driver._control_task.done())
    sm_busy = getattr(driver, "_sm", None) is not None and driver._sm.state != mp.IDLE
    if control_live or sm_busy or getattr(driver, "_pending", None) is not None \
            or (lock is not None and lock.locked()):
        # Nothing was written: say so honestly instead of claiming unconfirmed-sent.
        return TerminalReply("busy", [], "terminal.emergency_not_sent",
                             time.monotonic() - started)
    outcome = await driver._send_ordinary("M112", source="manual", command_id=command_id)
    if outcome.outcome == "ok":
        return TerminalReply("not_confirmed", list(outcome.lines), "safety.emergency_unconfirmed",
                             time.monotonic() - started)
    return _map_outcome(driver, outcome, started)
async def _send_gated(driver, text: str, command_id: str, timeout, recheck, started: float) -> TerminalReply:
    info = driver.terminal_info() if hasattr(driver, "terminal_info") else None
    bad = validate(text, info)
    if bad:
        return TerminalReply("error", [], bad, time.monotonic() - started)
    if text == "M112":
        # Exact emergency line is always attempted (ADR 0010), quarantined or not.
        return await _emergency(driver, command_id, started)
    if getattr(driver, "terminal_quarantined", False):
        return TerminalReply("busy", [], "terminal.quarantined", time.monotonic() - started)
    if text == "M108" and driver.terminal_waiting:
        return _priority_m108(driver, command_id, recheck, started)
    if driver._sm.state != mp.IDLE or driver._pending is not None:
        return TerminalReply("busy", [], "terminal.busy", time.monotonic() - started)
    # A waiting/live control sequence owns the slot (D5): refuse at once instead of
    # queueing unboundedly on the ordinary lock past the caller's timeout.
    control_task = getattr(driver, "_control_task", None)
    if getattr(driver, "_control_waiting", False) or (control_task is not None and not control_task.done()):
        return TerminalReply("busy", [], "terminal.busy", time.monotonic() - started)
    lock = getattr(driver, "_ordinary_lock", None)
    if lock is not None and lock.locked():
        return TerminalReply("busy", [], "terminal.busy", time.monotonic() - started)
    stopped_now = lambda: bool(getattr(driver, "terminal_stopped", False))  # noqa: E731
    def _before_write() -> str:
        # Called by the driver after it holds the slot, right before writing (rule b):
        # the hub recheck and the stopped-state defence both run here.
        task = getattr(driver, "_control_task", None)
        if getattr(driver, "_control_waiting", False) or (task is not None and not task.done()):
            return "terminal.busy"  # a control queued while we waited for the slot goes first
        if recheck is not None:
            key = recheck()
            if key:
                return key
        if stopped_now() and not (is_read_line(text) or command_token(text) == "M999"):
            return "terminal.stopped_state"
        return ""
    if stopped_now() and not (is_read_line(text) or command_token(text) == "M999"):
        return TerminalReply("aborted", [], "terminal.stopped_state", time.monotonic() - started)
    if getattr(driver, "_faulted", False) or not getattr(driver, "_connected", True):
        # Nothing was (or could be) written: disconnected, and no quarantine for a
        # command that never reached the wire.
        return TerminalReply("disconnected", [], "terminal.disconnected", time.monotonic() - started)
    keepalive = _info_field(info, "keepalive", None)
    outcome = await driver._send_ordinary(
        text, source="manual", command_id=command_id,
        deadline_overrides=deadline_overrides(text, keepalive, timeout),
        expect_extra_ok=expect_extra_ok(text), before_write=_before_write)
    reply = _map_outcome(driver, outcome, started)
    if reply.outcome == "ok" and command_token(text) == "M27":
        apply = getattr(driver, "_apply_manual_m27", None)
        if apply is not None:
            apply(reply.lines)
    return reply


def _map_outcome(driver, outcome, started: float) -> TerminalReply:
    elapsed = time.monotonic() - started
    lines = list(getattr(outcome, "lines", []) or [])
    name = getattr(outcome, "outcome", "")
    # A Resend:+ok exchange that completed the command still owes its second ok to the
    # drain when the command itself was M999; the state machine already entered DRAIN
    # via expect_extra_ok, and _send_ordinary waits the drain out before returning.
    if name == "ok":
        return TerminalReply("ok", lines, "", elapsed)
    if name == "error":
        return TerminalReply("error", lines, "terminal.command_error", elapsed)
    if name == "not_confirmed":
        # Lost reply stays ADR 0007 (port close, offline, no resend); the terminal
        # quarantines until fresh evidence or a reconnect (rule c).
        driver._terminal_quarantined = True
        return TerminalReply("timeout", lines, "terminal.timeout", elapsed)
    if name == "halted":
        key = "terminal.stopped_state" if getattr(driver, "terminal_stopped", False) else "terminal.halted"
        return TerminalReply("halted", lines, key, elapsed)
    if name == "aborted":
        key = outcome.error if outcome.error and (outcome.error.startswith("terminal.")
                                                  or outcome.error.startswith("safety.")) else "terminal.busy"
        return TerminalReply("aborted", lines, key, elapsed)
    if name == "disconnected":
        driver._terminal_quarantined = True
        return TerminalReply("disconnected", lines, "terminal.disconnected", elapsed)
    return TerminalReply("busy", lines, "terminal.busy", elapsed)
