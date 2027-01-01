"""Manual G-code terminal for Klipper via Moonraker (ADR 0010 section 3, PLAN step 8).

One shared ownership lock serialises every AMPI caller of the printer's gcode
script endpoint: terminal sends, the U1 flow calibration and the internal
``gcode()`` callers in ``moonraker.py`` alike. Attribution of the untagged
``notify_gcode_response`` lines is exactly that serialised window: a line that
arrives while a manual command owns the window belongs to it, a line that
arrives while another AMPI caller owns it belongs to that caller, and a line
that arrives with no owner is ``unattributed`` -- never silently guessed.

After a lost connection the reply is recovered from Moonraker's gcode store
by the position captured before sending: only responses after that one
command entry are taken, and only when the boundary is unambiguous (the
captured prefix still aligns with the refetched window -- by suffix overlap,
so a full 500-entry store sliding forward still aligns, F5 -- and the sent
line appears exactly once after it). An identical repeated command or a
store that does not align reports the recovery uncertain and merges nothing.

The driver never produces user-facing prose here: ``TerminalReply.error`` and
system log entries carry ``terminal.*`` keys (see TERMINAL_KEYS, translated by
the API layer in PLAN step 13).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from dataclasses import dataclass, field

import aiohttp

from .base import TerminalInfo, TerminalReply

log = logging.getLogger("ampi.printers.moonraker")   # part of the moonraker driver: keep its logger name

#: Every ``terminal.*`` key this module can put into a reply error or a system
#: log entry (step 13 translates them; no catalog edits in this step).
TERMINAL_KEYS = (
    "terminal.busy",
    "terminal.quarantined",
    "terminal.timeout",
    "terminal.disconnected",
    "terminal.command_error",
    "terminal.reply_truncated",
    "terminal.recovery_uncertain",
    "terminal.macros_unavailable",
)

MAX_REPLY_LINES = 200
MAX_REPLY_BYTES = 32768
STORE_COUNT = 500
MACRO_REFRESH_S = 60.0

#: Per-command timeouts (ADR section 3): default 60 s, homing 300 s,
#: levelling/probing 600 s, heat waits 1200 s, PID tuning 1800 s.
_TIMEOUTS = (
    (frozenset({"PID_CALIBRATE"}), 1800.0),
    (frozenset({"M109", "M190", "M191", "TEMPERATURE_WAIT"}), 1200.0),
    (frozenset({"G28"}), 300.0),
    (frozenset({"G29", "G30", "BED_MESH_CALIBRATE", "BED_MESH_PROFILE",
                "PROBE", "PROBE_ACCURACY", "DELTA_CALIBRATE", "QUAD_GANTRY_LEVEL",
                "Z_TILT_ADJUST", "SCREWS_TILT_CALCULATE", "G32", "QGL", "MANUAL_STEPPER"}), 600.0),
)
_COMMAND = re.compile(r"^\s*([A-Za-z]+)(\d*)")
_EMERGENCY = ("M112", "EMERGENCY_STOP")


def command_timeout(line: str, timeout: float | None = None) -> float:
    """The send timeout for one normalised line: the caller's or the ADR table."""
    if timeout is not None:
        return float(timeout)
    token = re.split(r"[\s;]", (line or "").strip(), maxsplit=1)[0].upper()
    names = [token]
    match = _COMMAND.match(token)
    if match:
        names.append(match.group(1).upper() + match.group(2))
    for known, seconds in _TIMEOUTS:
        if any(name in known for name in names):
            return seconds
    return 60.0


@dataclass(frozen=True)
class StorePosition:
    """Where the gcode store was before a send: its length and the entries seen,
    so a later fetch can align the captured window (F5) and prove the boundary."""

    index: int
    prefix: tuple[tuple[str, str], ...]


def _entry_parts(entry: dict) -> tuple[str, str]:
    return (str(entry.get("type") or ""), str(entry.get("message") or ""))


def recover_store_lines(entries: list[dict], position: StorePosition | None, line: str) -> list[str] | None:
    """The response lines after our one command in a fetched store, or None when
    the boundary is ambiguous (no position, store does not align, our line absent
    or repeated) -- the caller then reports the recovery uncertain.

    F5: alignment is by suffix overlap, not absolute index. A fetch returns the
    last STORE_COUNT entries, so on a long-running Moonraker the window slides
    forward between the two fetches; the old end of the captured prefix then sits
    at the head of the refetched list, shifted by the new entries. The largest
    such overlap is the boundary -- but only when it covers more than half of
    the smaller window (self-review round 1): between two fetches seconds apart
    the shift is our command plus its responses, while a 1-entry seam match on
    a generic entry ("ok") could fake a boundary in a replaced store. No
    credible overlap means the store was replaced/truncated beyond alignment
    and nothing is merged (fail-safe: recovery uncertain, quarantine).

    F8 residual (accepted, documented): entries carry only type/message -- no
    authorship and no timestamp in the shape used here -- so an external client
    sending the identical line after our position is indistinguishable from ours
    by the store alone. The exactly-one-command check bounds that window; it
    cannot prove authorship, and no merge happens when the boundary is ambiguous."""
    if position is None:
        return None
    parts = [_entry_parts(e) for e in entries]
    prefix = list(position.prefix)
    if not prefix:
        boundary = 0
    else:
        boundary = None
        credible = min(len(prefix), len(parts)) // 2      # overlap must exceed half the smaller window
        for overlap in range(min(len(prefix), len(parts)), credible, -1):
            if parts[:overlap] == prefix[len(prefix) - overlap:]:
                boundary = overlap       # the captured window ends this far into the new window
                break
        if boundary is None:
            return None                  # the store was truncated or replaced: boundary unproven
    tail = entries[boundary:]
    starts = [i for i, entry in enumerate(tail)
              if _entry_parts(entry)[0] == "command" and _entry_parts(entry)[1].strip() == line.strip()]
    if len(starts) != 1:
        return None                      # absent (never proven sent) or an identical repeat: ambiguous
    lines = []
    for entry in tail[starts[0] + 1:]:
        kind, message = _entry_parts(entry)
        if kind == "command":
            break                        # the next sender's lines are not ours
        lines.append(message)
    return lines
 

@dataclass
class _Window:
    """The caller currently owning the shared lock and its attribution window."""

    kind: str                      # "manual" | "flow" | "internal"
    command_id: str = ""
    lines: list[str] = field(default_factory=list)
    nbytes: int = 0
    truncated: bool = False
    written: bool = False          # the script POST was dispatched (R4: only then can a late reply arrive)


class MoonrakerTerminal:
    """The terminal half of MoonrakerPrinter; moonraker.py delegates to this."""

    def __init__(self, driver):
        self.driver = driver
        self._lock = asyncio.Lock()
        self._owner: _Window | None = None
        self._manual: _Window | None = None       # set before any await of a send (immediate busy, D5)
        self._quarantined = False
        self._macros: frozenset[str] | None = None
        self._macros_at = 0.0

    def info(self) -> TerminalInfo:
        return TerminalInfo(family="klipper", transport="moonraker", keepalive=False,
                            emergency_parser=None, marlin_1x_line_number=None, multi_line=False,
                            max_line_length=512, max_reply_lines=MAX_REPLY_LINES)

    @property
    def quarantined(self) -> bool:
        return self._quarantined

    def quarantine(self) -> None:
        """Marks the lost-reply quarantine (F3/F7): a script may still run server-side, so
        nothing new may be attributed until the quarantine clears (module docstring, D7)."""
        self._quarantined = True

    def clear_quarantine(self) -> None:
        """A new Klippy generation (shutdown/disconnected -> ready): an old lost reply can
        no longer arrive (D7). A mere WebSocket reconnect to the same Klippy must not
        call this (F4) -- _wait_klippy_ready decides."""
        self._quarantined = False

    @property
    def manual_running(self) -> bool:
        return self._manual is not None

    def commands(self) -> frozenset[str] | None:
        loaded = self.driver._machine.get("commands")
        if loaded is None:
            return None
        return frozenset(str(name).upper() for name in loaded)

    def set_macros_from_objects(self, objects) -> None:
        """The gcode_macro names of an objects list, as fetched at connect (S1)."""
        names = []
        for obj in objects or []:
            parts = str(obj).split(None, 1)
            if len(parts) == 2 and parts[0] == "gcode_macro":
                names.append(parts[1].strip().upper())
        self._macros = frozenset(names)
        self._macros_at = time.monotonic()

    async def macros(self, max_age_s: float = MACRO_REFRESH_S) -> frozenset[str] | None:
        """Cached macro names, refetched when older than max_age_s; a failed fetch keeps the last list."""
        if self._macros is not None and time.monotonic() - self._macros_at <= max_age_s:
            return self._macros
        try:
            data = await self.driver._request("GET", "/printer/objects/list")
            objects = data["result"]["objects"]
        except asyncio.CancelledError:
            raise                        # F7: a cancelled caller must never be served a stale list
        except Exception as exc:
            log.debug("%s: macro list not readable: %s", self.driver.cfg.get("name", "?"), exc)
            self.driver._terminal_emit("system", "terminal.macros_unavailable", "system")
            return self._macros
        self.set_macros_from_objects(objects)
        return self._macros

    @contextlib.asynccontextmanager
    async def owned(self, kind: str, command_id: str = ""):
        """Holds the shared lock with this caller as the attributed window owner."""
        async with self._lock:
            previous, self._owner = self._owner, _Window(kind, command_id)
            try:
                yield self._owner
            finally:
                self._owner = previous

    def on_gcode_response(self, lines) -> None:
        """One notify_gcode_response: attributed to the window owner, else unattributed."""
        texts = [str(line) for line in lines or []]
        owner = self._owner
        if owner is not None and owner.kind == "manual":
            for text in texts:
                self._collect(owner, text)
            return
        # F2: attribution follows the window owner, never the mere presence of a
        # pending _flow_run (UI state): only a flow-owned window feeds the flow
        # result, an internal window is ampi-poll, no owner is unattributed.
        if owner is not None and owner.kind == "flow":
            run = getattr(self.driver, "_flow_run", None)
            if run is not None:
                collected = run["lines"]
                collected.extend(texts)
                if len(collected) > 200:      # FLOW_LINES in moonraker.py
                    del collected[:-200]
        if owner is not None:
            for text in texts:
                self.driver._terminal_emit("received", text, "ampi-poll")
            return
        for text in texts:
            self.driver._terminal_emit("received", text, "unattributed")

    def _collect(self, window: _Window, text: str) -> bool:
        """Adds one reply line under the line/byte caps; True when kept."""
        size = len(text.encode("utf-8", "replace"))
        remaining = MAX_REPLY_BYTES - window.nbytes
        if len(window.lines) >= MAX_REPLY_LINES or remaining <= 0:
            if not window.truncated:
                window.truncated = True
                self.driver._terminal_emit("system", "terminal.reply_truncated", "system", window.command_id)
            return False
        if size > remaining:               # one partial line: keep what fits, then say so (D15)
            text = text.encode("utf-8", "replace")[:remaining].decode("utf-8", "ignore")
            size = len(text.encode("utf-8", "replace"))
            window.truncated = True
            self.driver._terminal_emit("system", "terminal.reply_truncated", "system", window.command_id)
        window.lines.append(text)
        window.nbytes += size
        self.driver._terminal_emit("received", text, "manual", window.command_id)
        return True

    async def _store(self) -> list[dict] | None:
        try:
            data = await self.driver._request("GET", f"/server/gcode_store?count={STORE_COUNT}")
            entries = data["result"]["gcode_store"]
        except asyncio.CancelledError:
            raise                        # F7: never swallow a cancellation and let the send write
        except Exception as exc:
            log.debug("%s: gcode store not readable: %s", self.driver.cfg.get("name", "?"), exc)
            return None
        return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else None

    async def _recover(self, window: _Window, line: str, position: StorePosition | None) -> bool:
        """Merges unambiguous store responses not already seen; False when uncertain."""
        entries = await self._store()
        recovered = recover_store_lines(entries or [], position, line)
        if recovered is None:
            self.driver._terminal_emit("system", "terminal.recovery_uncertain", "system", window.command_id)
            return False
        if recovered[:len(window.lines)] != window.lines:
            # what arrived over the socket does not match the store: merging would duplicate lines
            self.driver._terminal_emit("system", "terminal.recovery_uncertain", "system", window.command_id)
            return False
        for text in recovered[len(window.lines):]:
            self._collect(window, text)
        return True

    async def send(self, line: str, *, command_id: str, timeout: float | None = None, recheck=None) -> TerminalReply:
        """One normalised line: busy at once while any window is owned, otherwise the
        serialised window under the shared lock, never resent after a timeout/drop.
        The one exception: an exact M112/EMERGENCY_STOP line stops at once (F1)."""
        started = time.monotonic()
        text = str(line).strip()
        if text.upper() in _EMERGENCY:
            # F1: the exact escape never queues behind a running manual command (or the
            # quarantine): it calls the driver's emergency stop directly, with no lock and
            # no script endpoint. Checked before the _manual busy gate on purpose.
            return await self._emergency(text, command_id, started)
        if self._manual is not None:
            return TerminalReply("busy", error="terminal.busy", elapsed_s=time.monotonic() - started)
        window = _Window("manual", command_id)
        self._manual = window                      # before the first await: a concurrent call is busy at once
        try:
            return await self._send(window, line, timeout, recheck, started)
        except asyncio.CancelledError:
            if window.written:                     # F7/R4: only a dispatched script can still arrive
                self._quarantined = True
            raise
        finally:
            if self._manual is window:
                self._manual = None

    async def _emergency(self, text: str, command_id: str, started: float) -> TerminalReply:
        """An exact M112/EMERGENCY_STOP line: the driver's stop at once, never the script endpoint."""
        try:
            await self.driver.emergency_stop()
        except asyncio.CancelledError:
            self._quarantined = True               # the stop may still land server-side (F7)
            raise
        except Exception as exc:
            log.debug("%s: emergency stop not sent: %s", self.driver.cfg.get("name", "?"), exc)
            return TerminalReply("disconnected", [], "terminal.disconnected", time.monotonic() - started)
        # Logged as sent only once the stop request went out; the same key as the Marlin
        # escape, so the page shows one honest "sent, not confirmed" note for every family.
        self.driver._terminal_emit("sent", text, "manual", command_id)
        return TerminalReply("not_confirmed", [], "safety.emergency_unconfirmed", time.monotonic() - started)

    async def _send(self, window: _Window, line: str, timeout, recheck, started: float) -> TerminalReply:
        driver = self.driver
        text = str(line).strip()
        if self._quarantined:
            return TerminalReply("busy", error="terminal.quarantined", elapsed_s=time.monotonic() - started)
        if (self._owner is not None and self._owner is not window) or \
                getattr(driver, "_flow_run", None) is not None:
            return TerminalReply("busy", error="terminal.busy", elapsed_s=time.monotonic() - started)
        await self.macros()                        # >60 s old at send time: refetch (keeps the last list on failure)
        # F6 + R1: an internal caller may have owned the window during the macros() await
        # -- and timed out there, setting the quarantine (F3). Owner, flow and quarantine
        # are all rechecked here; the documented answer is busy at once, never a queue.
        if self._quarantined:
            return TerminalReply("busy", error="terminal.quarantined", elapsed_s=time.monotonic() - started)
        if (self._owner is not None and self._owner is not window) or \
                getattr(driver, "_flow_run", None) is not None:
            return TerminalReply("busy", error="terminal.busy", elapsed_s=time.monotonic() - started)
        effective = command_timeout(text, timeout)
        async with self._lock:
            previous, self._owner = self._owner, window
            try:
                if self._quarantined:    # R1: last recheck inside the lock, before any fetch/write
                    return TerminalReply("busy", error="terminal.quarantined",
                                         elapsed_s=time.monotonic() - started)
                entries = await self._store()
                position = (StorePosition(len(entries), tuple(_entry_parts(e) for e in entries))
                            if entries is not None else None)
                if recheck is not None:      # last check before the write (shared rule b)
                    key = recheck()
                    if key:
                        return TerminalReply("aborted", error=str(key), elapsed_s=time.monotonic() - started)
                driver._terminal_emit("sent", text, "manual", window.command_id)
                window.written = True              # R4: from here on a cancellation must quarantine
                try:
                    await asyncio.wait_for(
                        driver._request("POST", "/printer/gcode/script", params={"script": text},
                                        timeout=aiohttp.ClientTimeout(total=effective)), effective)
                except asyncio.CancelledError:
                    if window.written:
                        self._quarantined = True   # F7: never swallowed as a command error
                    raise
                except (asyncio.TimeoutError, TimeoutError):
                    self._quarantined = True
                    return TerminalReply("timeout", window.lines, "terminal.timeout",
                                         time.monotonic() - started)
                except Exception as exc:
                    if isinstance(exc, aiohttp.ClientError) or isinstance(exc, (ConnectionError, OSError)):
                        if await self._recover(window, text, position):
                            return TerminalReply("ok", window.lines, "", time.monotonic() - started)
                        self._quarantined = True
                        return TerminalReply("disconnected", window.lines, "terminal.disconnected",
                                             time.monotonic() - started)
                    return TerminalReply("error", window.lines, "terminal.command_error",
                                         time.monotonic() - started)
                return TerminalReply("ok", window.lines, "", time.monotonic() - started)
            finally:
                self._owner = previous
