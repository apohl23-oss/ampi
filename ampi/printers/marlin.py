"""Driver for Marlin printers over USB serial (ADR 0007, stage 1: connection, reading and SD printing).

The pure protocol layer lives in :mod:`ampi.marlin_protocol`. This module owns the serial port, the one reader
thread, the single write lock, the one ordinary command slot, the explicit Connect lifecycle, the reading polls
(``M115``, ``M105``, ``M114``, ``M27``), the SD card (``M21``, ``M20``; start ``M23``/``M24``, pause ``M25``, cancel
``M524``) and the emergency stop (``M112``). Heating, moving and uploads are not part of stage 1: those methods are
clean ``NotSupported`` refusals. The port is opened and closed off the event loop and within a time limit
(usb.call_bounded), because a board that stopped can hold either until it restarts.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import inspect
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field

from .. import marlin_protocol as mp
from .. import usb
from ..i18n import N_, tr
from ..model import Alert, Heater, PrinterState
from . import marlin_actions as ma
from . import marlin_control as mc
from . import marlin_halt as mh
from . import marlin_reports as mr
from . import marlin_terminal as mterm
from .base import (ControlResult, EmergencyStopResult, NotSupported, PrinterDriver, PrinterError, TerminalInfo,
                   TerminalReply, UnsafeFilename)

log = logging.getLogger(__name__)

BAUD_RATES = (115200, 250000)
BOOT_S = usb.BOOT_S                 # 2.5 s for a board that restarts when the port opens
QUIET_S = usb.QUIET_S               # 0.6 s without a line ends the greeting
READ_TIMEOUT_S = 0.2                # port.readline() timeout
JOIN_TIMEOUT_S = 1.0                # close() joins the reader at most this long
QUEUE_MAX = 256                     # bounded line queue
QUEUE_PUT_S = 1.0                   # reader waits at most this long for the loop to take a line
EMERGENCY_LOCK_S = 0.2              # the only bound of M112
TEMP_POLL_S = 2.0
POS_POLL_S = 5.0
M27_POLL_S = 5.0
TEMP_AUTOREPORT_S = 2
SD_AUTOREPORT_S = 3
SD_REPORT_STALE_S = mr.SD_REPORT_STALE_S
TEMP_REPORT_STALE_S = mr.TEMP_REPORT_STALE_S
TEMP_POLL_PRINTING_S = mr.TEMP_POLL_PRINTING_S
LOCK_CHUNK_S = 0.05
HALT_REASON_LINES = 6      # total block lines incl. the first fatal line (B10)
HALT_REASON_WINDOW_S = 2.0
MAX_REPLY_BYTES = 32768        # cumulative reply budget per pending command (D15, review b#11)
MAX_REPLY_LINE_BYTES = 1024    # per-line reply budget; longer lines are cut and flagged truncated

FAMILY = "marlin"


def _bounded_reply_text(line: str) -> str:
    """Largest prefix of `line` whose UTF-8 encoding fits the per-line reply budget
    (a multi-byte character split by the cut is dropped, never replacement-inflated)."""
    raw = line.encode("utf-8", "replace")
    if len(raw) <= MAX_REPLY_LINE_BYTES:
        return line
    return raw[:MAX_REPLY_LINE_BYTES].decode("utf-8", "ignore")


def _clean(text: object, limit: int = 200) -> str:
    value = " ".join(str(text or "").replace("\r", " ").replace("\n", " ").split())
    return value[:limit]


class _SystemClock:
    def now(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class _Clock:
    """The monotonic clock the driver uses for deadlines and poll intervals (injectable for tests)."""

    def __init__(self, clock=None):
        self._clock = clock

    def now(self) -> float:
        c = self._clock
        if c is None:
            return time.monotonic()
        if callable(c) and not hasattr(c, "now") and not hasattr(c, "monotonic"):
            return float(c())
        for name in ("now", "monotonic", "time"):
            fn = getattr(c, name, None)
            if callable(fn):
                return float(fn())
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        c = self._clock
        if c is None:
            await asyncio.sleep(seconds)
            return
        sleeper = getattr(c, "sleep", None)
        if sleeper is None:
            sleeper = getattr(c, "async_sleep", None)
        if sleeper is None:
            await asyncio.sleep(seconds)
            return
        try:
            result = sleeper(seconds)
        except TypeError:
            result = sleeper()
        if inspect.isawaitable(result):
            await result


def open_serial(port: str, baud: int, exclusive: bool = False):
    """Open one serial port with the stored baud rate (pyserial import is lazy)."""
    import serial

    kwargs = {"timeout": READ_TIMEOUT_S, "write_timeout": 1.0}
    if exclusive and os.name != "nt":
        kwargs["exclusive"] = True
    elif os.name != "nt":
        kwargs["exclusive"] = True
    return serial.Serial(port, baud, **kwargs)


@dataclass
class CommandOutcome:
    """The single resolution of one ordinary command (never resolved twice)."""

    outcome: str                    # ok | error | not_confirmed | aborted | halted | disconnected
    command: str = ""
    lines: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome == "ok" and not self.error


@dataclass
class _Pending:
    command: str
    future: asyncio.Future
    lines: list[str] = field(default_factory=list)
    control: bool = False
    timeout_reason: str = ""
    source: str = "ampi-poll"          # terminal log source: manual | ampi-poll (ADR 0010)
    command_id: str = ""               # hub terminal command id; "" for internal commands
    deadline_overrides: dict | None = None  # per-pending SM overrides (step 5/6)
    expect_extra_ok: bool = False      # M999-style second ok owed after this command's ok
    truncated: bool = False            # reply hit the line/byte cap (terminal.reply_truncated)
    reply_bytes: int = 0               # cumulative encoded reply bytes retained (D15)


class _StoppedRefusal(Exception):
    """Priority-prompt mid callback refused because the driver entered the stopped state."""


def geometry_area(area) -> list[float] | None:
    """Complete min/max area -> [dx, dy, dz]; anything incomplete or invalid -> None."""
    if not isinstance(area, dict):
        return None
    lo, hi = area.get("min"), area.get("max")
    if not isinstance(lo, dict) or not isinstance(hi, dict):
        return None
    try:
        span = [float(hi[k]) - float(lo[k]) for k in ("x", "y", "z")]
    except (KeyError, TypeError, ValueError):
        return None
    if any(v <= 0 for v in span):
        return None
    return span


def thermal_warning_text(caps: dict) -> str:
    """The warning for missing or explicitly disabled firmware thermal protection ("" when it is on)."""
    thermal = caps.get("THERMAL_PROTECTION") if isinstance(caps, dict) else None
    if thermal is True:
        return ""
    if thermal is False:
        return tr("Thermal protection is switched off in the printer firmware (THERMAL_PROTECTION:0). AMPI does not "
                  "start or resume an SD print until you acknowledge this risk.")
    return tr("The printer firmware does not report thermal runaway protection. AMPI does not start or resume an SD "
              "print until you acknowledge this risk.")


class _PortHold:
    """An open or a close of the port that did not come back in time: the port counts as held until it does."""

    __slots__ = ("done",)

    def __init__(self) -> None:
        self.done = False


class MarlinPrinter(PrinterDriver):
    """Marlin over USB serial, stage 1 (ADR 0007)."""

    kind = "marlin"

    def __init__(self, cfg: dict, on_update, *, port=None, clock=None, opener=None):
        super().__init__(cfg, on_update)
        self.port_name = str(cfg.get("port") or "").strip()
        try:
            self.baud = int(cfg.get("baud") or BAUD_RATES[0])
        except (TypeError, ValueError):
            self.baud = BAUD_RATES[0]
        self.allow_unverified_port = bool(cfg.get("allow_unverified_port", False))
        self.thermal_risk_accepted = bool(cfg.get("thermal_risk_accepted", False))
        self.caps: dict[str, bool] = {}
        self.firmware: dict = {}
        self.area: dict | None = None
        self.action_evidence: list[str] = []
        self.lifecycle_error = ""
        self._clock = _Clock(clock)
        self._injected_port = port
        self._injected_opener = opener
        self._sm = mp.ReplyStateMachine(
            inactivity_timeout_s=mp.INACTIVITY_TIMEOUT_S,
            absolute_deadline_s=mp.ABSOLUTE_DEADLINE_S,
            control_deadline_s=mp.CONTROL_DEADLINE_S,
        )
        self._write_lock = threading.Lock()
        self._ordinary_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._generation = 0
        self._closed_generation = 0
        self._port = None
        self._reader_thread: threading.Thread | None = None
        self._reaper_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._queue: asyncio.Queue | None = None
        self._line_task: asyncio.Task | None = None
        self._poller_task: asyncio.Task | None = None
        self._pending: _Pending | None = None
        self._connected = False
        self._closing = False
        self._accept_writes = False
        self._faulted = False
        self._wedged = False
        self._wedged_port = ""
        self._wedge_token = None
        self._wedge_lock = threading.Lock()   # a late open or close frees the port from its own thread
        self._sd_print_active = False
        self._job_state_unknown = False
        self._control_intent = ""
        self._temp_autoreport_on = False
        self._sd_autoreport_on = False
        self._last_sd_report_at: float | None = None
        self._last_temp_report_at: float | None = None
        self._m27_due_now = False
        self._unsolicited_sd_seq = 0
        self._seed_task: asyncio.Task | None = None
        self._control_task: asyncio.Task | None = None
        self._control_kind = ""
        self._control_stage = ""        # queued | sent | confirm while a control task runs
        self._control_waiting = False   # pollers start nothing new while True
        self._control_detached = False  # the caller already returned a sent/queued result
        self._cancel_epoch = 0          # bumped by an EP cancel; pause/resume tasks see it as superseded
        self._sync_future: asyncio.Future | None = None
        self._actions_since_m27: list[str] = []
        self._halt_block: list[str] = []
        self._halt_started_at: float | None = None
        self._halt_reason = None
        self._halt_logged = False
        self._halt_log_task = None
        self._greeting_active = False
        self._display_text = ""
        self._message_is_display = False
        self._seen_other_actions: set[str] = set()
        self._prompt_draft: tuple[str, list[str]] | None = None   # prompt_begin text and buttons so far
        self._prompt_shown = False     # a prompt_show with real buttons is waiting (b#3)
        self._prompt_pos: int | None = None     # SD position of the first report after a shown prompt
        self._prompt_in_print = False
        self._seen_prompts: set[str] = set()
        self._done_printing_seen = False
        self._adopted_print = False
        self._adopt_name_task = None
        self._name_pending = False
        self._terminal_busy = False    # atomic gate, set before any await (D5)
        self._terminal_quarantined = False
        self._terminal_stopped_flag = False  # Marlin 1.0 old-form stopped state (D2)
        self._old_block: list[str] = []
        self._old_block_bytes = 0      # reply-budget accounting for block candidates (b-N7)
        self._old_block_truncated = False
        self._drain_command = ""       # command whose extra-ok drain is running (M999 clears stopped)
        self._drain_success = False    # that drain's command completed without error (b#10)
        self._listing: list[dict] = []
        self._listing_generation = 0
        self._last_pos_poll = 0.0
        self._thermal_alert_text = ""
        self._init_heaters()
        message = thermal_warning_text({})
        self._thermal_alert_text = message
        self.state.message = tr("Not connected. Use Connect in the Control tab to open the port.")

    # --- public properties / reading helpers ---------------------------------------------------------

    @property
    def thermal_warning(self) -> str:
        """The current thermal-protection warning ("" when protection is reported on)."""
        return thermal_warning_text(self.caps) if self.caps else self._thermal_alert_text

    @property
    def wedged(self) -> bool:
        return self._wedged

    @property
    def terminal_quarantined(self) -> bool:
        return self._terminal_quarantined

    @property
    def terminal_stopped(self) -> bool:
        """Marlin 1.0 old-form stopped state (D2), distinct from the _fatal_halt link halt."""
        return self._terminal_stopped_flag

    @property
    def terminal_waiting(self) -> bool:
        """The board waits in M0/M1/M43 W (a pending such command, or a live prompt):
        the hub may then let an exact M108 through as a priority write."""
        if self._pending is not None and mterm.is_waiting_token(self._pending.command):
            return True
        return self._prompt_shown   # shown, not merely drafted: prompt_show clears the draft

    def terminal_info(self) -> TerminalInfo:
        # From the M115 caps: keepalive/emergency_parser/marlin_1x are None when unknown,
        # never inferred from a merely non-empty caps dict (D4/S4). A caps-less board
        # (Marlin 1.0) therefore reports keepalive=None and 1.x-line-number=None.
        caps = self.caps or {}
        known = bool(caps)
        # No Cap: line proves busy keep-alive, so it stays unknown (never inferred from a
        # non-empty caps dict) until bench/observed evidence proves it (D4).
        keepalive = None
        emergency = caps.get("EMERGENCY_PARSER") if known else None
        if known and emergency is None:
            emergency = False          # caps seen and EMERGENCY_PARSER absent: proven false
        return TerminalInfo(family="marlin", transport="usb", keepalive=keepalive,
                            emergency_parser=emergency, marlin_1x_line_number=None if not known else False,
                            multi_line=True, max_line_length=255, max_reply_lines=mp_max_lines())

    async def send_terminal(self, line: str, *, command_id: str, timeout=None, recheck=None) -> TerminalReply:
        return await mterm.send_terminal(self, line, command_id=command_id, timeout=timeout, recheck=recheck)

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def reader_alive(self) -> bool:
        return bool(self._reader_thread and self._reader_thread.is_alive())

    @property
    def generation(self) -> int:
        """The connection generation (incremented by every explicit Connect / close)."""
        return self._generation

    def _drop_listing(self) -> None:
        self._listing = []
        self._listing_generation = 0

    def publish(self) -> None:
        # While an adopted print's name is being learned (M27 C in flight), hold publishes that
        # would show the print without its name: the hub would start the job nameless (B12).
        if (self._name_pending and not self.state.filename
                and self.state.status in ("printing", "paused", "unknown")):
            return
        super().publish()

    def _reset_connection_state(self) -> None:
        """Clear everything that belonged to the previous connection (never carried into a new one)."""
        self._sd_print_active = False
        self._job_state_unknown = False
        self._control_intent = ""
        self._temp_autoreport_on = False
        self._sd_autoreport_on = False
        self._last_sd_report_at = None
        self._last_temp_report_at = None
        self._m27_due_now = False
        self._unsolicited_sd_seq = 0
        self._control_task = None
        self._control_kind = ""
        self._control_stage = ""
        self._control_waiting = False
        self._control_detached = False
        self._cancel_epoch = 0
        self._sync_future = None
        self._actions_since_m27.clear()
        self.action_evidence = []
        self._drop_listing()
        self._halt_block = []
        self._halt_started_at = None
        self._halt_reason = None
        self._halt_logged = False
        if self._halt_log_task is not None and not self._halt_log_task.done():
            self._halt_log_task.cancel()
        self._halt_log_task = None
        self._display_text = ""
        self._message_is_display = False
        self._seen_other_actions.clear()
        self._prompt_draft = None
        self._prompt_shown = False
        self._prompt_pos = None
        self._prompt_in_print = False
        self._seen_prompts.clear()
        self._drop_alert("prompt")
        self._done_printing_seen = False
        self._adopted_print = False
        if self._adopt_name_task is not None and not self._adopt_name_task.done():
            self._adopt_name_task.cancel()
        self._adopt_name_task = None
        self._name_pending = False
        self._terminal_stopped_flag = False   # a reconnect is fresh evidence (rule c)
        self._old_block = []
        self._old_block_bytes = 0
        self._old_block_truncated = False
        self._drain_command = ""
        self._drain_success = False
        self.state.filename = ""
        self.state.progress = None

    def _clear_control_state(self) -> None:
        self._job_state_unknown = False
        self._control_intent = ""
        self._m27_due_now = False
        self._actions_since_m27.clear()

    def _current_listing(self) -> list[dict]:
        if self._listing_generation != self._generation:
            self._drop_listing()
            return []
        return list(self._listing)

    def _sd_refusal(self) -> str:
        if self.caps.get("SERIAL_XON_XOFF") is True:
            return tr("The printer asks for software flow control, which AMPI does not support.")
        if self.caps.get("SDCARD") is not True:
            return tr("This printer does not report an SD card (Cap:SDCARD is not on).")
        return ""

    def _require_sd(self) -> None:
        reason = self._sd_refusal()
        if reason:
            raise NotSupported(reason)

    def _require_connected(self) -> None:
        if not self._connected or self._faulted or self._closing or not self._accept_writes:
            raise PrinterError(tr("The printer is not connected."))

    def set_thermal_risk_accepted(self, accepted: bool) -> None:
        self.thermal_risk_accepted = bool(accepted)
        if self.thermal_risk_accepted:
            self.state.alerts = [a for a in self.state.alerts if a.key != "thermal_warning"]
        elif self.thermal_warning:
            self._add_alert("thermal_warning", "critical", self.thermal_warning)
        self.publish()

    def _init_heaters(self) -> None:
        if not self.state.heaters:
            self.state.heaters = [
                Heater("hotend", tr("Nozzle"), "nozzle", settable=False),
                Heater("bed", tr("Bed"), "bed", settable=False),
            ]

    # --- base hooks ----------------------------------------------------------------------------------

    def validate_upload_name(self, name: str) -> str:
        if not mp.is_valid_short_name(name):
            raise UnsafeFilename(tr("This file name is not an 8.3 short name and cannot be used on the SD card: "
                                    "{name}", name=_clean(name, 60)))
        return name

    def start_check_mode(self, filename: str = "") -> str:
        return "unchecked"

    # --- lifecycle: no task and no port before explicit Connect --------------------------------------

    async def start(self) -> None:
        """At AMPI startup no task runs and no port is opened; the printer is listed offline."""
        self._stopping = False
        self._accept_writes = False
        self._connected = False
        self.state.online = False
        self.state.status = "offline"
        warning = thermal_warning_text({})
        self._thermal_alert_text = warning
        if warning and not self.thermal_risk_accepted:
            self._add_alert("thermal_warning", "critical", warning)
        message = warning or tr("Not connected. Use Connect in the Control tab to open the port.")
        if self.state.message != message:
            self.state.message = message
        self.publish()

    async def stop(self) -> None:
        self._stopping = True
        self._generation += 1                     # invalidate the current generation
        await self.close()

    async def run(self) -> None:
        """Marlin never opens the port in a background loop: only an explicit Connect opens it."""
        await asyncio.sleep(0)

    async def close(self) -> None:
        async with self._close_lock:
            gen = self._generation
            if self._closing:
                return
            self._closing = True
            self._accept_writes = False
            self._connected = False
            self._faulted = True
            tasks = [t for t in (self._poller_task, self._line_task, self._halt_log_task, self._adopt_name_task) if t is not None and not t.done()]
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._poller_task = None
            self._line_task = None
            self._fail_pending("disconnected", tr("The connection to the printer was closed."))
            # No M155 S0 / M27 S0 is ever sent (not here either): Marlin keeps autoreports on, lines
            # to a closed port are dropped, and a late S0 ok on a new connection could complete the
            # wrong command (DECISIONS-A 9). The seed task is cancelled only after the pending
            # future above was failed, so it can never wake and write to the closing port.
            if self._seed_task is not None and not self._seed_task.done():
                self._seed_task.cancel()
                await asyncio.gather(self._seed_task, return_exceptions=True)
            self._seed_task = None
            # Last resort only (DECISIONS-B B1): a control task is normally never cancelled; close()
            # is the one place that may, after the pending future above was failed.
            if self._control_task is not None and not self._control_task.done():
                self._control_task.cancel()
                await asyncio.gather(self._control_task, return_exceptions=True)
            self._control_task = None
            self._stop_event.set()
            if self._queue is not None:
                while True:                     # free a slot in case the reader waits on queue.put()
                    try:
                        self._queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
            reader, port = self._reader_thread, self._port
            if reader is not None and reader.is_alive():
                await asyncio.to_thread(reader.join, JOIN_TIMEOUT_S)
            if reader is not None and reader.is_alive():
                # Join-timeout branch: never close the port underneath a live reader.
                token = object()
                self._wedge_token = token
                self._wedged = True
                self._wedged_port = self.port_name
                self.lifecycle_error = "ReaderStuck"
                self.state.online = False
                self.state.status = "offline"
                self.state.message = tr("The system still holds the port – unplug the printer's USB cable or "
                                        "restart AMPI.")
                self._add_alert("reader_stuck", "critical", self.state.message)
                self.publish()
                self._start_reaper(reader, port, token)
            else:
                if port is not None and not await self._close_port(port):
                    # The close did not come back (a board that stopped): the port stays held until it does.
                    self.lifecycle_error = "CloseStuck"
                    self.state.online = False
                    self.state.status = "offline"
                    self.state.message = tr("The system still holds the port – unplug the printer's USB cable or "
                                            "restart AMPI.")
                    self._add_alert("reader_stuck", "critical", self.state.message)
                    self.publish()
                self._port = None
                self._reader_thread = None
            self._reset_connection_state()
            if self.state.online:
                self.set_offline(tr("Not connected. Use Connect in the Control tab to open the port."))
            self._closed_generation = gen
            self._closing = False

    def _schedule_close(self) -> None:
        """Close the generation the caller belongs to; a stale scheduled close never tears down a newer Connect."""
        generation = self._generation
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self._close_generation(generation))

    async def _close_generation(self, generation: int) -> None:
        if generation != self._generation:
            return
        await self.close()

    def _start_reaper(self, reader: threading.Thread, port, token: object) -> None:
        def reap():
            with contextlib.suppress(Exception):
                reader.join()
            if port is not None:
                with contextlib.suppress(Exception):
                    port.close()
            if self._wedge_token is token:
                self._wedged = False
                self._wedged_port = ""
                self._wedge_token = None

        self._reaper_thread = threading.Thread(target=reap, name=f"marlin-reaper-{self.cfg.get('id')}",
                                               daemon=True)
        self._reaper_thread.start()

    def _hold_port(self, hold: _PortHold) -> bool:
        """Marks the port as held by an open or a close that did not come back in time. False when it has come
        back meanwhile (the late hook ran first): then nothing holds the port."""
        with self._wedge_lock:
            if hold.done:
                return False
            self._wedge_token = hold
            self._wedged = True
            self._wedged_port = self.port_name
            return True

    def _release_port(self, hold: _PortHold):
        """The late hook for usb.call_bounded: closes a port that opened too late and frees the held port."""
        def release(port=None) -> None:
            if port is not None:
                with contextlib.suppress(Exception):
                    port.close()
            with self._wedge_lock:
                hold.done = True
                if self._wedge_token is hold:
                    self._wedged = False
                    self._wedged_port = ""
                    self._wedge_token = None
        return release

    async def _close_port(self, port) -> bool:
        """Closes the port off the event loop; False when the close did not come back in time."""
        hold = _PortHold()
        try:
            closed, _ = await asyncio.to_thread(usb.call_bounded, port.close, usb.CLOSE_TIMEOUT_S,
                                                f"marlin-close-{self.cfg.get('id')}", self._release_port(hold))
        except RuntimeError:                 # asyncio's thread pool is gone (AMPI is exiting): close it right here
            with contextlib.suppress(Exception):
                port.close()
            return True
        except Exception:                    # a close that failed has still let go of the port
            return True
        return closed or not self._hold_port(hold)

    def _add_alert(self, key: str, level: str, text: str, code: str = "") -> None:
        for alert in self.state.alerts:
            if alert.key == key:
                alert.level, alert.text, alert.code = level, text, code
                return
        self.state.alerts.append(Alert(key, level, text, code))

    def _drop_alert(self, key: str) -> bool:
        before = len(self.state.alerts)
        self.state.alerts = [a for a in self.state.alerts if a.key != key]
        return len(self.state.alerts) != before

    # --- explicit Connect ----------------------------------------------------------------------------

    async def reconnect(self) -> bool:
        """The explicit user Connect: port-free check, open at the stored baud, greeting, one M115."""
        if not self.port_name:
            text = tr("No serial port is set for this printer. Choose the port in the printer settings.")
            self.set_offline(text)
            raise PrinterError(text)
        if self._wedged and self._wedged_port == self.port_name:
            text = tr("The system still holds the port – unplug the printer's USB cable or restart AMPI.")
            self.set_offline(text)
            raise PrinterError(text)
        self._generation += 1                 # invalidate any deferred close from the previous connection
        if self._connected or self._reader_thread is not None:
            await self.close()
        if self._wedged and self._wedged_port == self.port_name:      # the old connection's close did not come back
            text = tr("The system still holds the port – unplug the printer's USB cable or restart AMPI.")
            self.set_offline(text)
            raise PrinterError(text)
        self.lifecycle_error = ""
        held = await asyncio.to_thread(usb._held_elsewhere, self.port_name)    # macOS asks lsof, up to 5 s
        if held == "held":
            text = usb._busy_text(self.port_name)
            self.set_offline(text)
            raise PrinterError(text)
        if held == "unknown" and not self.allow_unverified_port:
            text = usb._unverified_text(self.port_name)
            self.set_offline(text)
            raise PrinterError(text)
        exclusive = held == "unknown" and self.allow_unverified_port
        hold = _PortHold()
        try:
            # Off the event loop and bounded: Windows waits without limit for a board that stopped (Marlin after
            # M112 serves no USB until it restarts), and that wait froze all of AMPI (usb.call_bounded).
            opened, port = await asyncio.to_thread(usb.call_bounded, lambda: self._obtain_port(exclusive),
                                                   usb.OPEN_TIMEOUT_S, f"marlin-open-{self.cfg.get('id')}",
                                                   self._release_port(hold))
        except Exception as exc:
            text = usb._open_error(exc, self.port_name)
            self.set_offline(text)
            raise PrinterError(text) from None
        if not opened:
            self._hold_port(hold)
            self.lifecycle_error = "OpenStuck"
            text = tr("The printer's board does not answer when the port is opened. A board that stopped – for "
                      "example after an emergency stop (M112) – answers again only after it restarts: switch the "
                      "printer off and on again or unplug its USB cable and plug it in again, then Connect.")
            self.set_offline(text)
            self._add_alert("port_stuck", "critical", text)
            self.publish()
            raise PrinterError(text)
        generation = self._generation
        self._reset_connection_state()
        self._faulted = False
        self._closing = False
        self._accept_writes = True
        self._port = port
        self._stop_event = threading.Event()
        self._queue = asyncio.Queue(maxsize=QUEUE_MAX)
        self._sm.reset()
        self._pending = None
        self.action_evidence = []
        loop = asyncio.get_running_loop()
        reader = threading.Thread(target=self._reader_main,
                                  args=(port, loop, self._queue, self._stop_event, generation),
                                  name=f"marlin-reader-{self.cfg.get('id')}-{generation}", daemon=True)
        self._reader_thread = reader
        reader.start()
        self._line_task = None
        connected = False
        try:
            # The greeting is drained by _wait_greeting itself; the line loop starts once the board is quiet.
            await self._wait_greeting(self._queue, generation)
            if generation != self._generation:
                raise PrinterError(tr("The connection to the printer broke off while connecting."))
            if self._faulted:
                raise PrinterError(self.state.message or self.state.error
                                   or tr("The connection to the printer broke off while connecting."))
            self._line_task = asyncio.create_task(self._line_loop(self._queue, generation),
                                                  name=f"marlin-lines-{self.cfg.get('id')}-{generation}")
            outcome = await self._send_ordinary("M115", timeout_reason=self._no_answer_text(),
                                                generation=generation, allow_long=False)
            if outcome.outcome == "ok":
                info = usb.parse_m115(outcome.lines)
                if info is None:
                    text = tr("The printer answered M115, but the answer held no firmware identity.")
                    self.set_offline(text)
                    raise PrinterError(text)
                if info.get("family") != FAMILY:
                    text = tr("This printer is not a Marlin printer: M115 reports firmware family “{family}”. "
                              "AMPI only connects Marlin printers over USB.", family=_clean(info.get("family") or "other", 40))
                    self.set_offline(text)
                    raise PrinterError(text)
                self._apply_m115(info)
                self._connected = True
                self.state.online = True
                self.state.status = "standby"
                self.state.error = ""
                stale = {"fatal", "link_lost", "lost_reply", "reader_stuck", "port_stuck", "emergency_stop",
                         "emergency_stop_failed", "prompt", "control_unconfirmed"}
                self.state.alerts = [a for a in self.state.alerts
                                     if a.key not in stale and not a.key.startswith("action:")]
                if self._thermal_alert_text:
                    self.state.message = self._thermal_alert_text
                    if self.thermal_risk_accepted:
                        self.state.alerts = [a for a in self.state.alerts if a.key != "thermal_warning"]
                    else:
                        self._add_alert("thermal_warning", "critical", self._thermal_alert_text)
                else:
                    self.state.message = ""
                    self.state.alerts = [a for a in self.state.alerts if a.key != "thermal_warning"]
                self.publish()
                log.info("%s: connected to %s %s", self.cfg.get("name") or self.cfg.get("id"),
                         self.firmware.get("family") or FAMILY, self.firmware.get("version") or "")
                # One seed task enables the autoreports and asks M27 once (B8), then starts the
                # poll loop itself; Connect returns without waiting (DECISIONS-A 6).
                self._seed_task = asyncio.create_task(self._after_connect(generation),
                                                      name=f"marlin-seed-{self.cfg.get('id')}-{generation}")
                connected = True
            else:
                reason = outcome.error or self._no_answer_text()
                if outcome.outcome == "not_confirmed" and outcome.error:
                    reason = outcome.error
                self.set_offline(reason)
                if self._thermal_alert_text and not self.thermal_risk_accepted:
                    self._add_alert("thermal_warning", "critical", self._thermal_alert_text)
                await self.close()
                raise PrinterError(reason)
        except PrinterError:
            if not self._connected:
                await self.close()
            raise
        except Exception as exc:
            if not self._connected:
                text = tr("Connecting to the printer failed: {error}", error=_clean(exc, 160))
                self.set_offline(text)
                await self.close()
                raise PrinterError(text) from None
        return connected

    # Alias used by callers and tests: the explicit Connect action is reconnect().
    async def connect(self) -> bool:
        return await self.reconnect()

    def _seed_stale(self, generation: int) -> bool:
        return generation != self._generation or self._closing or self._faulted

    async def _after_connect(self, generation: int) -> None:
        """Seed after Connect (DECISIONS-A 6): enable autoreports where capped, ask M27 once so a
        print already running at the display shows as printing (B8), then start the poll loop.
        Each step is one ordinary command taking the ordinary lock itself. An SD print paused at
        the display also answers 'SD printing byte', so the seed shows it as printing."""
        try:
            if self.caps.get("AUTOREPORT_TEMP") is True and not self._seed_stale(generation):
                outcome = await self._send_ordinary(f"M155 S{TEMP_AUTOREPORT_S}", generation=generation)
                if outcome.outcome in ("not_confirmed", "disconnected", "halted", "aborted", "superseded"):
                    return
                if self._seed_stale(generation):
                    return
                if outcome.outcome == "ok":
                    self._temp_autoreport_on = True
                    self._last_temp_report_at = self._clock.now()
                else:
                    log.warning("%s: M155 S%s was not confirmed (%s); temperature polls continue",
                                self.cfg.get("name") or self.cfg.get("id"), TEMP_AUTOREPORT_S,
                                outcome.outcome)
            if (self.caps.get("AUTOREPORT_SD_STATUS") is True and self._sd_refusal() == ""
                    and not self._seed_stale(generation)):
                outcome = await self._send_ordinary(f"M27 S{SD_AUTOREPORT_S}", generation=generation)
                if outcome.outcome in ("not_confirmed", "disconnected", "halted", "aborted", "superseded"):
                    return
                if self._seed_stale(generation):
                    return
                if outcome.outcome == "ok":
                    self._sd_autoreport_on = True
                    self._last_sd_report_at = self._clock.now()
            if self._sd_refusal() == "" and not self._seed_stale(generation):
                sd_seq = self._unsolicited_sd_seq
                outcome = await self._send_ordinary("M27", generation=generation)
                if outcome.outcome in ("not_confirmed", "disconnected", "halted", "aborted", "superseded"):
                    return
                if self._seed_stale(generation):
                    return
                decided = False
                deferred_publish = False
                if outcome.outcome == "ok" and self._unsolicited_sd_seq != sd_seq:
                    decided = True      # a fresher unsolicited report already decided; never re-apply stale lines
                elif outcome.outcome == "ok":
                    for line in outcome.lines:
                        report = mp.parse_m27(line)
                        if report is None:
                            continue
                        decided = True
                        if report.printing and not report.current_bytes:
                            self._last_sd_report_at = self._clock.now()
                        else:
                            self._application_m27(line)
                            if (report.printing and not self.state.filename
                                    and self._m27_c_allowed()):
                                # First printing publish carries the M27 C name when learnable (B12):
                                # hold this one publish until the name attempt below has run.
                                deferred_publish = True
                                self._name_pending = True
                            else:
                                self.publish()
                        break
                if (self._sd_print_active and not self.state.filename
                        and self._m27_c_allowed() and not self._seed_stale(generation)):
                    found_name = await self._fetch_current_file(generation)
                    if found_name == "halted":
                        self._name_pending = False
                        return
                    if found_name:
                        self.state.filename = found_name
                    if deferred_publish:
                        self._name_pending = False
                        self.publish()
                elif deferred_publish:
                    self._name_pending = False
                    self.publish()
                if not decided:
                    # No usable SD line (or a failed seed without closing the link): the state stays
                    # unknown. With SD autoreport on, the next unsolicited report or the 8 s stale
                    # fallback decides (correction 7's table wins over a fixed 5 s retry); without
                    # it, the poll retries every 5 s.
                    self._job_state_unknown = True
            self._start_poller(generation)
        except asyncio.CancelledError:
            raise
        except Exception as exc:                       # seed failures are log-only, never user-visible
            log.warning("%s: seed after Connect failed: %s", self.cfg.get("name") or self.cfg.get("id"),
                        _clean(exc, 160))
            self._start_poller(generation)             # a broken seed step must not leave AMPI poll-less

    def _start_poller(self, generation: int) -> None:
        if (not self._seed_stale(generation) and self._connected
                and (self._poller_task is None or self._poller_task.done())):
            self._poller_task = asyncio.create_task(
                self._poll_loop(generation),
                name=f"marlin-poller-{self.cfg.get('id')}-{generation}")

    def _obtain_port(self, exclusive: bool):
        if self._injected_port is not None:
            port = self._injected_port
            if hasattr(port, "is_open") and not port.is_open and hasattr(port, "open"):
                port.open()
            return port
        opener = self._injected_opener or open_serial
        try:
            port = opener(self.port_name, self.baud, exclusive=exclusive)
        except TypeError:
            port = opener(self.port_name, self.baud)
        if port is not None and hasattr(port, "is_open") and not port.is_open and hasattr(port, "open"):
            port.open()
        return port

    def _no_answer_text(self) -> str:
        return tr("No answer at {rate} baud – check the cable or the baud rate in the printer settings.",
                  rate=self.baud)

    def _apply_m115(self, info: dict) -> None:
        self._terminal_quarantined = False   # a successful Connect is fresh evidence (rule c)
        self.firmware = {k: info.get(k) for k in ("name", "version", "machine", "family")}
        self.caps = dict(info.get("caps") or {})
        self.area = info.get("area")
        span = geometry_area(self.area)
        self.state.build_volume = span
        self.state.can_emergency_stop = self.caps.get("EMERGENCY_PARSER") is True
        refusal = self._sd_refusal()
        self.state.can_list_files = not refusal
        self.state.control_note = refusal
        self.state.kind = self.kind
        self._thermal_alert_text = thermal_warning_text(self.caps)

    async def _wait_greeting(self, queue: asyncio.Queue, generation: int) -> None:
        start = self._clock.now()
        last = None
        heard = False
        self._greeting_active = True
        halt_settled = False
        initial_settled = False
        while generation == self._generation and (not self._faulted or self._sm.state == mp.HALTED):
            now = self._clock.now()
            while True:
                try:
                    line = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                heard = True
                last = now
                self._handle_line(line)
                if self._faulted and self._sm.state != mp.HALTED:
                    break
            if self._faulted and self._sm.state != mp.HALTED:
                break
            if heard and last is not None and now - last >= QUIET_S:
                if self._sm.state == mp.HALTED and not halt_settled:
                    # The board sends a halt block in one burst, but the reader thread hands the
                    # lines over one by one: give it a moment, then drain what arrived (B10).
                    halt_settled = True
                    await asyncio.sleep(0.05)
                    continue
                break
            if now - start >= BOOT_S:
                if not heard and not initial_settled:
                    # Nothing delivered yet: the reader thread hands lines over asynchronously,
                    # so give it one brief real moment before ending the greeting window.
                    initial_settled = True
                    await asyncio.sleep(0.05)
                    continue
                if self._sm.state == mp.HALTED and not halt_settled:
                    halt_settled = True
                    await asyncio.sleep(0.05)
                    continue
                break
            await self._clock.sleep(LOCK_CHUNK_S)
        self._greeting_active = False
        if self._sm.state == mp.HALTED:
            self._flush_halt_log()

    # --- reader thread and line dispatch -------------------------------------------------------------

    def _reader_main(self, port, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue,
                     stop: threading.Event, generation: int) -> None:
        while not stop.is_set():
            try:
                data = port.readline()
            except Exception as exc:
                if stop.is_set():
                    return
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._on_reader_fault, generation, "read_error", str(exc) or type(exc).__name__)
                return
            if not data:
                stop.wait(0.01)
                continue
            if stop.is_set():
                return
            line = data.decode("utf-8", "replace").strip()
            if not line:
                continue
            fut = None
            try:
                if loop.is_closed():
                    return
                fut = asyncio.run_coroutine_threadsafe(queue.put(line), loop)
                fut.result(timeout=QUEUE_PUT_S)
            except RuntimeError:
                if fut is not None:
                    with contextlib.suppress(Exception):
                        fut.cancel()
                return                      # loop closed: quiet end
            except (concurrent.futures.TimeoutError, Exception):
                if stop.is_set():
                    return
                if fut is not None:
                    with contextlib.suppress(Exception):
                        fut.cancel()
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._on_reader_fault, generation, "QueueOverflow", "QueueOverflow")
                return

    def _on_reader_fault(self, generation: int, kind: str, detail: str) -> None:
        if generation != self._generation:
            return
        if self._closing:
            return
        self._faulted = True
        self._connected = False
        self._accept_writes = False
        if kind == "QueueOverflow":
            self.lifecycle_error = "QueueOverflow"
            reason = tr("The printer sent lines faster than AMPI could read them (queue overflow); the connection "
                        "was closed. Check the printer and connect again.")
        else:
            reason = tr("The connection to the printer broke off: check the cable, switch the printer off if it is "
                        "still moving or heating, and connect again.")
        self._fail_pending("disconnected", reason)
        self._sm.halt(reason)
        for task in (self._poller_task, self._seed_task):
            if task is not None and not task.done():
                task.cancel()
        self.state.online = False
        self.state.status = "offline"
        self.state.message = reason
        self._add_alert("link_lost", "critical", reason)
        self.publish()
        log.info("%s: Marlin connection lost (%s)", self.cfg.get("name") or self.cfg.get("id"),
                 "queue overflow" if kind == "QueueOverflow" else "read error")
        self._schedule_close()

    async def _line_loop(self, queue: asyncio.Queue, generation: int) -> None:
        try:
            while generation == self._generation and not self._closing:
                line = await queue.get()
                if generation != self._generation:
                    return
                self._handle_line(line)
        except asyncio.CancelledError:
            raise

    def _terminal_source_for(self, line: str, pending) -> str:
        if pending is not None:
            return pending.source
        parsed = mp.classify_line(line)
        if parsed.kind in (mp.TEMPERATURE,) or mp.parse_m27(line) is not None:
            return "autoreport"
        if parsed.kind in (mp.ERROR, mp.HALT, mp.ACTION, mp.PROMPT):
            return "firmware-event"
        return "unattributed"

    def _old_block_line(self, line: str) -> bool:
        # Only the bench Marlin 1.0 block (ADR D2): a bare Error:0, the switched-off
        # MINTEMP line, or the stopped line. Any other Error:<n> stays on the fatal
        # _fatal_halt path and must never be swallowed here.
        low = line.strip().lower()
        return bool(re.fullmatch(r"error:\s*0", low)
                    or "switched off. mintemp triggered" in low
                    or mp.is_stopped_line(line))   # anchored: bare G0-G3 refusal or the block line

    def _handle_line(self, line: str) -> None:
        pending = self._pending
        self._terminal_emit("received", line, self._terminal_source_for(line, pending),
                            pending.command_id if pending else "")
        if self._sm.state == mp.HALTED:
            self._feed_halt_refinement(line)  # drain only; never log raw lines
            return
        # Marlin 1.0 old-form stopped block (D2): distinct from _fatal_halt. While
        # connected the port stays open and reads/M999 keep working; during the
        # greeting the existing fatal-halt path below still applies (boot block).
        if self._old_block_line(line) and self._connected and not self._greeting_active:
            # Swallow candidate lines, but resolve nothing until the complete bench
            # block arrived: a lone Error:0 must not halt the pending command, and
            # on completion the SM pending is aborted too - resolving only the
            # driver pending left WAIT_OK stranded (no reads/M999 until reconnect).
            if re.fullmatch(r"error:\s*0", line.strip().lower()):
                self._old_block = []          # a fresh block starts; never accumulate stale lines
                self._old_block_bytes = 0
                self._old_block_truncated = False
            # Candidates go through the same reply budgets as ordinary replies (b-N7);
            # the raw line keeps being used for recognition below.
            cand_size = len(line.encode("utf-8", "replace"))
            if len(self._old_block) < mp_max_lines() and self._old_block_bytes + cand_size <= MAX_REPLY_BYTES:
                self._old_block.append(_bounded_reply_text(line))
                self._old_block_bytes += cand_size
                if cand_size > MAX_REPLY_LINE_BYTES:
                    self._old_block_truncated = True
            else:
                self._old_block_truncated = True
            if mp.is_stopped_line(line):
                self._terminal_stopped_flag = True
                reason = mh.classify(self._old_block)
                self.state.error = _clean(reason.raw or line, 200)
                self.state.message = mh.message(reason)
                self._message_is_display = False
                self.publish()
                if self._pending is not None:
                    pending_cmd = self._pending.command
                    # One joint line/byte budget for the concatenated reply: the
                    # pending lines and the block candidates were each capped
                    # separately, so bound their union here (review R2-N3).
                    p_lines: list[str] = []
                    joint_bytes = 0
                    for reply_line in list(self._pending.lines) + list(self._old_block):
                        size = len(reply_line.encode("utf-8", "replace"))
                        if len(p_lines) >= mp_max_lines() or joint_bytes + size > MAX_REPLY_BYTES:
                            self._old_block_truncated = True
                            continue
                        p_lines.append(reply_line)
                        joint_bytes += size
                    if self._pending.truncated or self._old_block_truncated:
                        self._terminal_emit("system", "terminal.reply_truncated", self._pending.source,
                                            self._pending.command_id)
                    self._resolve_pending(CommandOutcome("halted", pending_cmd, p_lines, line))
                    if self._sm.pending is not None:
                        # The command WAS written: its late ok must be drained, never
                        # left to complete the next command (review b-N1).
                        self._sm.enter_stopped_drain(self._clock.now())
                self._old_block = []
                self._old_block_bytes = 0
                self._old_block_truncated = False
            return
        now = self._clock.now()
        pending = self._pending
        if pending is not None:
            # Truncate only the retained copy: the raw line still feeds the SM and
            # unsolicited handling below, so a cap can never hide a fatal halt (b-N5).
            size = len(line.encode("utf-8", "replace"))
            if len(pending.lines) < mp_max_lines() and pending.reply_bytes + size <= MAX_REPLY_BYTES:
                if size > MAX_REPLY_LINE_BYTES:
                    pending.truncated = True
                pending.lines.append(_bounded_reply_text(line))
                pending.reply_bytes += size
            else:
                pending.truncated = True   # line-count or cumulative-byte budget hit (D15)
        result = self._sm.feed(line, now)
        parsed = result.line
        if parsed is not None:
            if parsed.temps is not None:
                self._last_temp_report_at = now
                self._apply_temperatures(parsed.temps)
            if parsed.kind == mp.ACTION:
                self._handle_action(parsed)
            elif parsed.kind == mp.PROMPT:
                self._handle_prompt(parsed)
        self._handle_unsolicited(line, now)
        if result.outcome == "drained" and result.state == mp.IDLE:
            # A successfully drained M999 is the only in-session way out of the stopped
            # state (D2): an error-completed M999 must not clear it (review b#10).
            if mterm.command_token(self._drain_command) == "M999" and self._drain_success:
                self._terminal_stopped_flag = False
            self._drain_command = ""
            self._drain_success = False
            self.publish()
            return
        if result.outcome in ("sync_discard_ok", "sync_marker_seen"):
            return
        if result.outcome == "synced":
            self._drain_command = ""   # an EP-cancel sync discarded any drain (review a#9)
            self._drain_success = False
            fut, self._sync_future = self._sync_future, None
            if fut is not None and not fut.done():
                fut.set_result("synced")
            self.publish()
            return
        if result.outcome == "error_seen":
            self.publish()
            return
        if result.outcome in ("completed", "halted"):
            if result.outcome == "completed" and pending is not None:
                if mterm.command_token(pending.command) in ("M0", "M1"):
                    # The wait that showed the prompt ended with this ok: a time-out
                    # M0 sends NO prompt_end (bench 2026-12-31), so clear it here.
                    self._prompt_shown = False
                if result.state == mp.DRAIN:
                    self._drain_command = pending.command
                    self._drain_success = not result.error
                if pending.truncated:
                    self._terminal_emit("system", "terminal.reply_truncated", pending.source,
                                        pending.command_id)
            if result.outcome == "completed":
                if result.error:
                    self._resolve_pending(CommandOutcome("error", result.completed_command,
                                                         list(pending.lines) if pending else [], result.error))
                else:
                    self._resolve_pending(CommandOutcome("ok", result.completed_command,
                                                         list(pending.lines) if pending else [], ""))
            else:
                if pending is not None and pending.truncated:
                    self._terminal_emit("system", "terminal.reply_truncated", pending.source,
                                        pending.command_id)
                error = result.error or tr("The printer stopped with a fatal error.")
                self._resolve_pending(CommandOutcome("halted", result.completed_command,
                                                     list(pending.lines) if pending else [], error))
                fut, self._sync_future = self._sync_future, None
                if fut is not None and not fut.done():
                    fut.set_result("halted")
                self._fatal_halt(error)
            self.publish()

    def _report_flags(self) -> mr.ReportFlags:
        return mr.ReportFlags(self._temp_autoreport_on, self._sd_autoreport_on,
                              self._sd_print_active, self._job_state_unknown)

    def _handle_unsolicited(self, line: str, now: float) -> None:
        """Unsolicited SD reports and the print-end line (SPEC 2.5, DECISIONS-A 8). A report belonging
        to our own pending M27 is applied by that command's caller, never here. Lines drained during
        the greeting (before Connect's M115 succeeded) never decide job state either."""
        if not self._connected:
            return
        pending = self._pending
        own_m27 = pending is not None and pending.command.startswith("M27")
        if own_m27:
            return
        report = mp.parse_m27(line)
        if report is not None:
            self._prompt_after_report(report)
            decision = mr.unsolicited_m27_decision(
                printing=report.printing, current_bytes=report.current_bytes,
                sd_print_active=self._sd_print_active, job_state_unknown=self._job_state_unknown,
                control_intent=self._control_intent)
            if decision == mr.IGNORE:
                return
            # Count every applied/stamped unsolicited report: a polled or seed M27 that was sent
            # before this report must not re-apply its older lines afterwards (review F1).
            self._unsolicited_sd_seq += 1
            if decision == mr.APPLY:
                self._application_m27(line)
                self._publish_or_name(self._generation)
            elif decision == mr.PROGRESS_ONLY:
                self._last_sd_report_at = now
                if report.printing and report.current_bytes and report.percent is not None:
                    self.state.progress = report.percent / 100.0
                self.publish()
            elif decision == mr.STAMP_ONLY:
                self._last_sd_report_at = now
            return
        if mr.is_done_printing(line) and not self._job_state_unknown:
            self._done_printing_seen = True
            self._job_state_unknown = True
            # Keep the active status while the confirming M27 is pending: publishing "unknown" here
            # would let the hub close the job as result-unknown before "complete" can arrive (B12).
            self._m27_due_now = True
            self.publish()

    def _application_m27(self, line: str):
        report = mp.parse_m27(line)
        if report is None:
            return None
        self._prompt_after_report(report)
        actions = [str(a).lower() for a in self._actions_since_m27]
        paused_ev = self._control_intent == "pause" or any(a.startswith("pause") for a in actions)
        resumed_ev = self._control_intent == "resume" or any(a.startswith("resume") for a in actions)
        stopped_ev = self._control_intent == "cancel" or any(
            a.startswith("cancel") or a in ("stopped", "stop") for a in actions)
        if report.printing:
            if not self.state.filename and self.state.status in ("standby", "unknown", "offline"):
                self._adopted_print = True
            self._done_printing_seen = False
            self._sd_print_active = True
            self.state.progress = report.percent / 100.0 if report.percent is not None else None
            if stopped_ev:
                # Contradictory confirmation after a cancel: never publish "printing" from it.
                self.state.status = "unknown"
            elif paused_ev:
                self.state.status = "paused"
            elif resumed_ev or self._job_state_unknown or self.state.status == "unknown":
                self.state.status = "printing"
            elif self.state.status not in ("paused",):
                self.state.status = "printing"
        else:
            finished = (self._done_printing_seen and not stopped_ev
                        and not self._control_intent
                        and self.state.status in ("printing", "paused", "unknown"))
            self._sd_print_active = False
            self.state.progress = None
            if not finished:
                self.state.filename = ""
            if stopped_ev:
                self.state.status = "cancelled"
            elif finished:
                self.state.status = "complete"
            elif self.state.status in ("printing", "paused", "unknown"):
                self.state.status = "standby"
            self._done_printing_seen = False
            self._adopted_print = False
        self._job_state_unknown = False
        self._control_intent = ""
        self._m27_due_now = False
        self._last_sd_report_at = self._clock.now() if report.printing else None
        self._actions_since_m27.clear()
        return report

    def _apply_temperatures(self, temps: mp.Temperatures) -> None:
        self._init_heaters()
        hotend = next((h for h in self.state.heaters if h.kind == "nozzle"), None)
        bed = next((h for h in self.state.heaters if h.kind == "bed"), None)
        if hotend is not None:
            if temps.hotend is not None:
                hotend.actual = temps.hotend
            if temps.hotend_target is not None:
                hotend.target = temps.hotend_target
        if bed is not None:
            if temps.bed is not None:
                bed.actual = temps.bed
            if temps.bed_target is not None:
                bed.target = temps.bed_target
        self.publish()

    def _apply_position(self, line: str) -> None:
        pos = mp.parse_m114(line)
        if pos is None:
            log.debug("%s: M114 answer could not be parsed", self.cfg.get("name") or self.cfg.get("id"))
            return
        if not pos.extruder_valid:
            log.debug("%s: M114 reported a malformed E value (discarded)",
                      self.cfg.get("name") or self.cfg.get("id"))
        self.state.position = [pos.x, pos.y, pos.z]
        self.publish()

    def _handle_action(self, parsed: mp.ParsedLine) -> None:
        if self.caps.get("HOST_ACTION_COMMANDS") is not True:
            return
        verb = _clean(parsed.action or "", 80)
        if not verb:
            return
        self.action_evidence.append(verb)
        del self.action_evidence[:-20]
        self._actions_since_m27.append(verb)
        del self._actions_since_m27[:-20]
        category, text = ma.classify_action(verb)
        name = self.cfg.get("name") or self.cfg.get("id")
        if category == ma.DISPLAY:
            shown = _clean(text, 80)
            if shown and shown != self._display_text:
                may_show = (not self.state.message
                            or (self._message_is_display and self.state.message == self._display_text))
                self._display_text = shown
                log.debug("%s: Marlin display %s", name, shown)
                if may_show:
                    self.state.message = shown
                    self._message_is_display = True
                self.publish()
            return
        if category == ma.STATUS:
            log.debug("%s: Marlin action %s", name, verb)
            return
        if category == ma.IMPORTANT:
            self._add_alert(f"action:{verb}", "warn", text)
            log.info("%s: Marlin action %s", name, verb)
            return
        self._add_alert(f"action:{verb}", "info",
                        tr("The printer sent an action: {action}", action=verb))
        if verb not in self._seen_other_actions:
            self._seen_other_actions.add(verb)
            log.info("%s: Marlin action %s", name, verb)

    def _handle_prompt(self, parsed: mp.ParsedLine) -> None:
        """Marlin host prompts (B14): prompt_end, prompt_begin <text>, prompt_button <label>...,
        prompt_show. Shown as one alert at prompt_show; AMPI never answers with M876. Marlin opens
        a new prompt only while none is pending, and an unanswered one is never ended by the
        firmware, so the alert also goes when the SD print moves on or ends (_prompt_after_report)."""
        if self.caps.get("PROMPT_SUPPORT") is not True:
            return
        self.state.prompt = None
        raw = (parsed.prompt or "").strip()
        if raw.lower().startswith("echo:"):
            raw = raw[len("echo:"):].strip()
        verb, _, rest = raw.partition(" ")
        verb, rest = verb.lower(), _clean(rest.strip(), 120)
        if verb == "prompt_end":
            self._prompt_draft = None
            self._prompt_shown = False
            if self._drop_alert("prompt"):
                self.publish()
            return
        if verb == "prompt_begin":
            self._prompt_draft = (rest, [])
            return
        if verb in ("prompt_button", "prompt_choice"):
            text, buttons = self._prompt_draft or ("", [])
            self._prompt_draft = (text, buttons + [rest] if rest else buttons)
            return
        name = self.cfg.get("name") or self.cfg.get("id")
        if verb == "prompt_show":
            text, buttons = self._prompt_draft or ("", [])
            self._prompt_draft = None
            own_control = self._control_waiting or (self._control_task is not None
                                                    and not self._control_task.done())
            info_only = len(buttons) <= 1 and all(b.lower() in ("dismiss", "close", "ok") for b in buttons)
            # A real question waits for M108/a button (b#3); AMPI's own control
            # prompts (pause/resume echoes) are not a firmware wait to answer and
            # must not clear an earlier unanswered wait either (review a-N1).
            if not info_only and not own_control:
                self._prompt_shown = True
            if info_only or own_control:
                # "Resuming SD" after M24, "Pause SD" after AMPI's own M25: nothing to act on.
                if text and text not in self._seen_prompts:
                    self._seen_prompts.add(text)
                    log.info("%s: Marlin prompt %r without alert", name, text)
                return
            shown = text or " / ".join(buttons)
            if text and buttons:
                shown = f"{text} [{' / '.join(buttons)}]"
        else:
            shown = _clean(raw, 120)          # another prompt form: show its text as it came
        self._add_alert("prompt", "warn", tr(
            "The printer asks at its display: {prompt}. Act at the printer's display; AMPI does not answer.",
            prompt=shown))
        self._prompt_pos = None
        self._prompt_in_print = self._sd_print_active
        if shown not in self._seen_prompts:
            self._seen_prompts.add(shown)
            log.info("%s: Marlin prompt %r shown as alert only", name, shown)
        self.publish()

    def _prompt_after_report(self, report) -> None:
        """Drop a shown prompt's alert once the SD print moved past it or ended: the question was
        answered at the display or by a resume. The first report after the prompt is the baseline
        (an older position could be from before the prompt)."""
        if not any(a.key == "prompt" for a in self.state.alerts):
            return
        if not report.printing:
            if self._prompt_in_print:
                self._drop_alert("prompt")
                self._prompt_pos = None
                self._prompt_shown = False   # report evidence resolved the wait (a-N1/b-N3)
            return
        if report.current_bytes is None:
            return
        if self._prompt_pos is None:
            self._prompt_pos = report.current_bytes
        elif report.current_bytes > self._prompt_pos:
            self._drop_alert("prompt")
            self._prompt_pos = None
            self._prompt_shown = False   # print moved past the prompt: wait is over

    async def _fetch_current_file(self, generation: int):
        """Ask M27 C once for the running print's file name (B12). Returns the name, "" for no
        name, or "halted" when the caller must stop like for the other seed steps."""
        if self._control_waiting or (self._control_task is not None and not self._control_task.done()):
            return ""       # a queued or running pause/resume/cancel goes first; the print stays unnamed
        outcome = await self._send_ordinary("M27 C", generation=generation)
        if outcome.outcome in ("not_confirmed", "disconnected", "halted", "aborted"):
            return "halted"
        if self._seed_stale(generation):
            return "halted"
        if outcome.outcome == "ok":
            for cline in outcome.lines:
                found_name = mr.parse_m27_c(cline)
                if found_name:
                    return found_name
        return ""

    def _publish_or_name(self, generation: int) -> None:
        """Publish an applied SD report, unless it revealed a print without a name that M27 C can
        name: then the name is asked first and the first printing publish carries it (B12, B15)."""
        if self._adopt_name_task is not None and not self._adopt_name_task.done():
            return                          # a name query runs; it publishes when it ends
        if self._sd_print_active and not self.state.filename and self._m27_c_allowed():
            with contextlib.suppress(RuntimeError):
                self._name_pending = True
                self._adopt_name_task = asyncio.create_task(
                    self._adopt_name_after_report(generation),
                    name=f"marlin-adopt-name-{self.cfg.get('id')}-{generation}")
                return
            self._name_pending = False
        self.publish()

    async def _adopt_name_after_report(self, generation: int) -> None:
        """Name a print an unsolicited SD report revealed (B12), then publish once: the first
        printing publish carries the name whenever M27 C is allowed and answers."""
        try:
            found_name = await self._fetch_current_file(generation)
            if found_name == "halted":
                self._name_pending = False
                return
            if generation != self._generation or self._faulted or self._closing:
                self._name_pending = False
                return
            if found_name and self._sd_print_active and not self.state.filename:
                self.state.filename = found_name
            self._name_pending = False
            self.publish()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            self._adopt_name_task = None
            self._name_pending = False       # never leave the publish gate stuck on (review round)

    def _m27_c_allowed(self) -> bool:
        """Whether M27 C may name an adopted print (stage C, B12): Marlin 2.x firmware by name, or
        the EXTENDED_M20 / LONG_FILENAME caps. Older firmware is never asked."""
        firmware_name = str((self.firmware or {}).get("name") or "")
        low = firmware_name.lower()
        if "marlin 2" in low or "bugfix-2" in low:
            return True
        return self.caps.get("EXTENDED_M20") is True or self.caps.get("LONG_FILENAME") is True

    def _feed_halt_refinement(self, line: str) -> None:
        """Feed one drained line after a halt to the reason refinement (B10): at most
        HALT_REASON_LINES lines within HALT_REASON_WINDOW_S; publish once per improvement."""
        if self._halt_started_at is None:
            return
        now = self._clock.now()
        # During the greeting (_wait_greeting) the queued boot lines are collected regardless of the
        # window: the board sent the whole block at once, before any command could be answered.
        if ((now - self._halt_started_at > HALT_REASON_WINDOW_S and not self._greeting_active)
                or len(self._halt_block) >= HALT_REASON_LINES):
            self._flush_halt_log()
            return
        self._halt_block.append(line)
        refined = mh.classify(self._halt_block)
        if self._halt_reason is None or mh.specificity(refined) > mh.specificity(self._halt_reason):
            self._halt_reason = refined
            self.state.error = _clean(refined.raw or self.state.error, 200)
            self.state.message = mh.message(refined)
            self._message_is_display = False
            self._add_alert("fatal", "critical", self.state.message)
            self.publish()

    def _flush_halt_log(self) -> None:
        if self._halt_reason is None or self._halt_logged:
            return
        self._halt_logged = True
        log.info("%s: Marlin halted: %s (%s)", self.cfg.get("name") or self.cfg.get("id"),
                 self._halt_reason.kind, self._halt_reason.raw)

    async def _halt_log_after_window(self) -> None:
        try:
            await self._clock.sleep(HALT_REASON_WINDOW_S)
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        if not self._greeting_active:      # during the greeting, _wait_greeting flushes once at its end
            self._flush_halt_log()

    def _fatal_halt(self, error: str) -> None:
        self._accept_writes = False
        self._faulted = True
        self._connected = False
        self.state.online = False
        self.state.status = "error"
        reason = mh.classify([error])
        self._halt_block = [error]
        self._halt_started_at = self._clock.now()
        self._halt_reason = reason
        self._halt_logged = False
        self.state.error = _clean(reason.raw or error, 200)
        self.state.message = (mh.message(reason) if reason.raw else
                                tr("The printer stopped with a fatal error. Switch it off at the power switch, then connect again."))
        self._message_is_display = False
        self._add_alert("fatal", "critical", self.state.message)
        for task in (self._poller_task, self._seed_task):
            if task is not None and not task.done():
                task.cancel()
        if self._halt_log_task is not None and not self._halt_log_task.done():
            self._halt_log_task.cancel()
        with contextlib.suppress(RuntimeError):
            self._halt_log_task = asyncio.create_task(self._halt_log_after_window(),
                                                      name=f"marlin-halt-log-{self.cfg.get('id')}")
        self.publish()

    # --- command slot, deadlines and writes ----------------------------------------------------------

    def _resolve_pending(self, outcome: CommandOutcome) -> None:
        pending = self._pending
        if pending is None:
            return
        self._pending = None
        if not pending.future.done():
            pending.future.set_result(outcome)

    def _fail_pending(self, outcome_name: str, error: str) -> None:
        pending = self._pending
        if pending is None:
            return
        lines = list(pending.lines)
        command = pending.command
        self._pending = None
        if not pending.future.done():
            pending.future.set_result(CommandOutcome(outcome_name, command, lines, error))

    async def _send_ordinary(self, command: str, *, control: bool = False, timeout_reason: str = "",
                             generation: int | None = None, _lock_held: bool = False,
                             allow_long: bool = True, source: str = "ampi-poll", command_id: str = "",
                             deadline_overrides: dict | None = None, expect_extra_ok: bool = False,
                             before_write=None) -> CommandOutcome:
        if not self._connected and self._port is None or self._faulted or self._closing or not self._accept_writes:
            return CommandOutcome("disconnected", command, [], tr("The printer is not connected."))
        if generation is None:
            generation = self._generation
        if not _lock_held:
            await self._ordinary_lock.acquire()
        try:
            if self._sm.state == mp.DRAIN and self._sm.check_deadline(self._clock.now()) is not None:
                self._drain_lost(command, self._no_reply_text(command))
                return CommandOutcome("disconnected", command, [], tr("The command slot is not free."))
            if self._sm.state != mp.IDLE or self._pending is not None:
                return CommandOutcome("disconnected", command, [], tr("The command slot is not free."))
            # Stopped-state defence for EVERY writer (D2, review a#3): while the old
            # 1.0 firmware is stopped only reads, M999 and the exact emergency line
            # may be written - control and SD sequences included, not just terminal
            # lines. The error is prose for internal callers (they show it directly);
            # the terminal path pre-checks and returns the key itself (review a-N3).
            if self._terminal_stopped_flag and not (mterm.is_read_line(command)
                                                    or mterm.command_token(command) in ("M999", "M112")):
                return CommandOutcome("aborted", command, [],
                                      self.state.message or "terminal.stopped_state")
            now = self._clock.now()
            try:
                self._sm.begin(command, now, control=control, allow_long=allow_long,
                               expect_extra_ok=expect_extra_ok, **(deadline_overrides or {}))
            except RuntimeError:
                return CommandOutcome("disconnected", command, [], tr("The command slot is not free."))
            loop = asyncio.get_running_loop()
            fut = loop.create_future()
            pending = _Pending(command, fut, [], control, timeout_reason, source, command_id,
                               deadline_overrides, expect_extra_ok)
            self._pending = pending
            if before_write is not None:
                refused = before_write()
                if refused:
                    self._sm.abort_pending(self._clock.now())
                    self._resolve_pending(CommandOutcome("aborted", command, [], refused))
                    return fut.result()
            try:
                self._write_ordinary(command)
            except Exception as exc:
                self._sm.halt("write failed")
                self._resolve_pending(CommandOutcome("not_confirmed", command, [], str(exc)))
                self._faulted = True
                self._connected = False
                self._accept_writes = False
                text = tr("Writing to the printer failed: {error}", error=_clean(exc, 160))
                self.set_offline(text)
                self._schedule_close()
                return CommandOutcome("not_confirmed", command, [], text)
            while not fut.done():
                now = self._clock.now()
                expired = self._sm.check_deadline(now)
                if expired is not None:
                    reason = timeout_reason or self._no_reply_text(command)
                    if control and command.startswith("M524"):
                        # M524 was written: never "the action did not happen" (L2, review ruling).
                        reason = mc.resync_lost_text(self.cfg.get("name") or self.cfg.get("id") or "")
                    elif control:
                        reason = tr("The control command {command} was not confirmed in time (lost reply); the "
                                    "action did not happen. The connection was closed; connect again explicitly.",
                                    command=command)
                    lines = list(pending.lines)
                    self._resolve_pending(CommandOutcome("not_confirmed", command, lines, reason))
                    self._faulted = True
                    self._connected = False
                    self._accept_writes = False
                    self.state.online = False
                    self.state.status = "offline"
                    self.state.message = reason
                    self._add_alert("lost_reply", "critical", reason)
                    self.publish()
                    log.info("%s: Marlin command %s lost its reply; closing the port (%s %s)",
                             self.cfg.get("name") or self.cfg.get("id"), command,
                             self.firmware.get("family") or FAMILY, self.firmware.get("version") or "")
                    self._schedule_close()
                    break
                sleeper = asyncio.create_task(self._clock.sleep(LOCK_CHUNK_S))
                done, _ = await asyncio.wait({fut, sleeper}, return_when=asyncio.FIRST_COMPLETED)
                if fut not in done and not sleeper.done():
                    sleeper.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await sleeper
            result = fut.result() if fut.done() else CommandOutcome("disconnected", command, [], "")
            # Extra-ok drain (D1): hold the slot until every owed ok is consumed, so no
            # poll or control sequence can slip between a command's two oks (X38).
            while self._sm.state == mp.DRAIN:
                expired = self._sm.check_deadline(self._clock.now())
                if expired is not None:
                    reason = self._no_reply_text(command)
                    self._drain_lost(command, reason)
                    return CommandOutcome("not_confirmed", command, list(pending.lines), reason)
                await asyncio.sleep(0.01)   # event-driven: the owed ok wakes via the line loop
            return result
        finally:
            if not _lock_held:
                self._ordinary_lock.release()

    @staticmethod
    def _no_reply_text(command: str) -> str:
        # The one lost-reply prose for every ADR 0007 close (drain paths included):
        # no new tr() call sites on terminal/drain paths (review b#6).
        return tr("No reply in time (lost reply): the command {command} was not "
                  "confirmed. The connection was closed; connect again explicitly.",
                  command=command)

    def _drain_lost(self, command: str, reason: str) -> None:
        """The owed extra ok never came: same ADR 0007 close as a lost reply."""
        self._drain_command = ""   # a lost drain proves no recovery (reviews a#9/b#10)
        self._drain_success = False
        self._terminal_quarantined = True   # watched or unwatched, a lost drain quarantines (b-N8)
        self._faulted = True
        self._connected = False
        self._accept_writes = False
        self.state.online = False
        self.state.status = "offline"
        self.state.message = reason
        self._add_alert("lost_reply", "critical", reason)
        self.publish()
        self._schedule_close()

    def _write_ordinary(self, command: str) -> None:
        if not self._accept_writes or self._port is None:
            raise OSError(tr("The port is not open."))
        payload = (command.rstrip("\r\n") + "\r\n").encode("ascii", "replace")
        with self._write_lock:
            if not self._accept_writes or self._port is None:
                raise OSError(tr("The port is not open."))
            self._port.write(payload)
        pending = self._pending
        self._terminal_emit("sent", command.rstrip("\r\n"),
                            pending.source if pending else "ampi-poll",
                            pending.command_id if pending else "")

    # --- reading polls -------------------------------------------------------------------------------

    async def _poll_loop(self, generation: int) -> None:
        # Poll plan (DECISIONS-A 7, table in marlin_reports): a skipped poll still advances its due
        # time, so no burst of polls follows a long skip.
        next_temp = self._clock.now()
        next_pos = self._clock.now()
        next_m27 = self._clock.now() + M27_POLL_S
        try:
            while generation == self._generation and not self._faulted and not self._closing:
                # Refresh clock and flags immediately before each decision: an awaited poll must
                # never feed stale flags (e.g. print just became known) into the next decision.
                now = self._clock.now()
                if self._sm.state == mp.DRAIN and self._sm.check_deadline(now) is not None:
                    # A drain nobody is waiting in (e.g. M108 on a firmware-side prompt)
                    # must not block every writer forever: ADR 0007 close instead.
                    self._drain_lost("drain", self._no_reply_text("drain"))
                    break
                if now >= next_temp:
                    interval = mr.temp_poll_interval(self._report_flags(), TEMP_POLL_S, now,
                                                     self._last_temp_report_at)
                    next_temp = now + (interval if interval is not None else TEMP_POLL_S)
                    if interval is not None:
                        await self._poll_temp(generation)
                now = self._clock.now()
                if now >= next_pos:
                    interval = mr.pos_poll_interval(self._report_flags(), POS_POLL_S)
                    next_pos = now + (interval if interval is not None else POS_POLL_S)
                    if interval is not None:
                        await self._poll_position(generation)
                now = self._clock.now()
                if now >= next_m27:
                    next_m27 = now + M27_POLL_S
                    if mr.m27_poll_due(self._report_flags(), now, self._last_sd_report_at, self._m27_due_now):
                        self._m27_due_now = False
                        await self._poll_m27(generation)
                await self._clock.sleep(LOCK_CHUNK_S)
        except asyncio.CancelledError:
            raise

    # The pollers never wait for the ordinary lock: between the locked() check and acquire() there is no await, and
    # asyncio.Lock.acquire() takes a free lock at once without yielding. It would only queue behind a waiter, and
    # nothing waits on this lock while the pollers run: every caller checks locked() first and answers "busy", and
    # the one blocking caller (M115 in connect) runs before the pollers start.
    async def _poll_temp(self, generation: int) -> None:
        if self._control_waiting or self._terminal_busy or self._terminal_stopped_flag:
            return
        if self._ordinary_lock.locked() or self._pending is not None or self._sm.state != mp.IDLE:
            return
        await self._ordinary_lock.acquire()
        try:
            if (self._faulted or not self._connected or self._pending is not None
                    or self._sm.state != mp.IDLE):
                return
            outcome = await self._send_ordinary("M105", generation=generation, _lock_held=True)
            if outcome.outcome == "ok" and outcome.lines:
                temps = None
                for line in outcome.lines:
                    temps = mp.parse_m105(line) or temps
                if temps is not None:
                    self._apply_temperatures(temps)
        finally:
            self._ordinary_lock.release()

    async def _poll_position(self, generation: int) -> None:
        if self._control_waiting or self._terminal_busy or self._terminal_stopped_flag:
            return
        if self._ordinary_lock.locked() or self._pending is not None or self._sm.state != mp.IDLE:
            return
        await self._ordinary_lock.acquire()
        try:
            if (self._faulted or not self._connected or self._pending is not None
                    or self._sm.state != mp.IDLE):
                return
            outcome = await self._send_ordinary("M114", generation=generation, _lock_held=True)
            if outcome.outcome == "ok":
                for line in outcome.lines:
                    if mp.parse_m114(line) is not None:
                        self._apply_position(line)
                        break
        finally:
            self._ordinary_lock.release()

    def _apply_m27_lines(self, lines) -> bool:
        """Shared M27 application (D17): the sequenced report application the poll uses,
        also applied for a manual M27. True when a usable SD state line was found."""
        for line in lines or []:
            if self._application_m27(line) is not None:
                return True
        return False

    def _apply_manual_m27(self, lines) -> None:
        if self._apply_m27_lines(lines):
            self._publish_or_name(self._generation)

    async def _poll_m27(self, generation: int) -> None:
        if self._control_waiting or self._terminal_busy or self._terminal_stopped_flag:
            return
        if self._ordinary_lock.locked() or self._pending is not None or self._sm.state != mp.IDLE:
            return
        await self._ordinary_lock.acquire()
        try:
            if (self._faulted or not self._connected or self._pending is not None
                    or self._sm.state != mp.IDLE):
                return
            sd_seq = self._unsolicited_sd_seq
            outcome = await self._send_ordinary("M27", generation=generation, _lock_held=True)
            if outcome.outcome == "superseded":
                return                      # EP cancel took over: no job-state change from this poll
            card_error = self._card_error(outcome.lines)
            if outcome.outcome not in ("ok", "error") and not card_error:
                # A lost reply, a halt or a lost link: the path that resolved the command already set the state and
                # published the honest reason. The SD state is unknown now, but this is no card error.
                self._drop_listing()
                self._sd_print_active = False
                self._clear_control_state()
                self.state.filename = ""
                self.state.progress = None
                self.publish()
                return
            if outcome.outcome != "ok" or card_error:
                self._drop_listing()
                self._sd_print_active = False
                self._clear_control_state()
                self.state.filename = ""
                self.state.progress = None
                if self.state.status in ("printing", "paused", "unknown"):
                    self.state.status = "standby"
                if card_error:
                    text = tr("No SD card: the printer could not open the card.")
                else:
                    text = outcome.error or tr("The SD card could not be listed.")
                self.state.error = _clean(text, 200)
                self._add_alert("card_error", "critical", text)
                self.publish()
                return
            if self._unsolicited_sd_seq != sd_seq:
                return                      # a fresher unsolicited report already decided; the ok still counts
            found = self._apply_m27_lines(outcome.lines)
            if found:
                self._publish_or_name(generation)   # the poll may be the first to see an adopted print (B15)
            else:
                log.debug("%s: M27 answer had no SD state line",
                          self.cfg.get("name") or self.cfg.get("id"))
        finally:
            self._ordinary_lock.release()

    # --- emergency path (the only priority writes) ---------------------------------------------------

    def _priority_write(self, payload: bytes, mid=None) -> str:
        """One priority write (M112 / EP M524) under the write lock. Returns ok | lock_timeout | closed;
        a write exception propagates. ``mid`` runs synchronously under the lock just before the write:
        the EP cancel enters SYNC and resolves the pending command there, with no await in between."""
        if not self._write_lock.acquire(timeout=EMERGENCY_LOCK_S):
            return "lock_timeout"
        try:
            if self._port is None or not self._accept_writes:
                return "closed"
            if mid is not None:
                mid()
            self._port.write(payload)
            return "ok"
        finally:
            self._write_lock.release()

    def _uncertain_priority_write(self, exc: Exception) -> None:
        """A priority write raised after mid() ran: the line may have reached the board,
        so its oks may still arrive. Ownership is NOT retracted; the link is faulted
        and closed (ADR 0007) and any pending ordinary command fails (review b-N2)."""
        name = self.cfg.get("name") or self.cfg.get("id") or ""
        text = mc.write_failed_text(name, _clean(str(exc), 160))
        self._terminal_quarantined = True
        self._lose_link(text)
        self._fail_pending("not_confirmed", text)

    async def emergency_stop(self, source: str = "system", command_id: str = "") -> EmergencyStopResult:
        name = self.cfg.get("name") or self.cfg.get("id")
        if self.caps.get("EMERGENCY_PARSER") is not True:
            return EmergencyStopResult("failed", tr("This printer firmware has no emergency parser (M112 is not "
                                                     "offered). Switch the printer off at the power switch."))
        port = self._port
        if port is None or not self._accept_writes or self._faulted or self._closing:
            result = self._emergency_failed(tr("The port is not open: switch the printer off at the power switch."))
            return result
        try:
            status = self._priority_write(b"M112\r\n")
        except Exception as exc:
            return self._emergency_failed(tr("The emergency stop could not be written ({error}): switch the printer "
                                              "off at the power switch.", error=_clean(exc, 120)))
        if status == "lock_timeout":
            return self._emergency_failed(tr("The emergency stop could not be written in time: switch the printer "
                                             "off at the power switch."))
        if status == "closed":
            return self._emergency_failed(tr("The port is not open: switch the printer off at the power "
                                             "switch."))
        self._terminal_emit("sent", "M112", source, command_id)
        # Written: atomically halt the state machine, abort any pending command, clear the queue.
        result = self._sm.emergency_halt()
        if self._pending is not None:
            lines = list(self._pending.lines)
            command = self._pending.command
            self._resolve_pending(CommandOutcome("aborted", command, lines, tr("aborted by emergency stop")))
        if self._queue is not None:
            while True:
                try:
                    self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
        task = self._poller_task
        if task is not None and not task.done():
            task.cancel()
        self._sd_print_active = False
        self._job_state_unknown = False
        self._faulted = True
        self._connected = False
        self._accept_writes = False
        self.state.online = False
        self.state.status = "offline"
        self.state.message = tr("Emergency stop (M112) was written; the halt is unconfirmed. Check the printer and "
                                "switch it off at the power switch if it is still moving or heating. Then switch the "
                                "printer off and on again and Connect.")
        self._add_alert("emergency_stop", "critical", self.state.message)
        self.publish()
        log.info("%s: Marlin M112 written (halt unconfirmed)", name)
        return EmergencyStopResult("sent", "")

    def _emergency_failed(self, error: str) -> EmergencyStopResult:
        self._faulted = True
        self._connected = False
        self._accept_writes = False
        self._sm.halt(error)
        self._fail_pending("not_confirmed", error)
        if self._queue is not None:
            while True:
                try:
                    self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
        task = self._poller_task
        if task is not None and not task.done():
            task.cancel()
        self.state.online = False
        self.state.status = "offline"
        self.state.message = tr("The emergency stop failed: {error} Cut the power at the power switch now.",
                                error=error)
        self._add_alert("emergency_stop_failed", "critical", self.state.message)
        self.publish()
        log.info("%s: Marlin M112 failed (%s)", self.cfg.get("name") or self.cfg.get("id"), _clean(error, 120))
        self._schedule_close()
        return EmergencyStopResult("failed", error)

    # --- SD card: listing and control (stage 1, ADR 0007) --------------------------------------------

    @staticmethod
    def _card_error(lines) -> bool:
        for raw in lines or []:
            low = str(raw or "").strip().lower()
            if ("sd open failed" in low or "no sd card" in low or "card failed" in low
                    or "card not present" in low or "sdcard not" in low or "sd init fail" in low):
                return True
        return False

    def _entries_from_m20(self, lines) -> list[dict]:
        entries: list[dict] = []
        for entry in mp.parse_m20(lines):
            valid = entry.valid
            try:
                self.validate_upload_name(entry.short_name)
            except UnsafeFilename:
                valid = False
            entries.append({"name": entry.short_name, "size": entry.size, "modified": None,
                            "long_name": entry.long_name, "valid": valid, "startable": valid})
        return entries

    def _no_card_error(self) -> PrinterError:
        self._drop_listing()
        return PrinterError(tr("No SD card: the printer could not open the card."))

    async def _mount_sd(self, generation: int) -> None:
        outcome = await self._send_ordinary("M21", generation=generation, _lock_held=True)
        if outcome.outcome == "superseded":
            raise mc.Superseded()         # silent unwind: listing and state stay as they were
        self._drop_listing()
        if outcome.outcome != "ok":
            self._drop_listing()
            raise PrinterError(outcome.error or tr("The SD card could not be mounted."))
        if self._card_error(outcome.lines):
            raise self._no_card_error()

    async def _fresh_m20(self, generation: int) -> list[dict]:
        outcome = await self._send_ordinary("M20", generation=generation, _lock_held=True)
        if outcome.outcome == "superseded":
            raise mc.Superseded()         # silent unwind: listing and state stay as they were
        if outcome.outcome != "ok" or self._card_error(outcome.lines):
            if outcome.outcome == "ok" or self._card_error(outcome.lines):
                raise self._no_card_error()
            self._drop_listing()
            raise PrinterError(outcome.error or tr("The SD card could not be listed."))
        entries = self._entries_from_m20(outcome.lines)
        self._listing = list(entries)
        self._listing_generation = self._generation
        return entries

    async def list_files(self) -> list[dict]:
        if self._terminal_stopped_flag:
            raise PrinterError(self.state.message or "terminal.stopped_state")
        self._require_sd()
        self._require_connected()
        if self._ordinary_lock.locked() or self._pending is not None or self._sm.state != mp.IDLE:
            raise PrinterError(tr("The printer is busy; the SD card list was not loaded."))
        await self._ordinary_lock.acquire()
        try:
            if not self._connected or self._faulted:
                raise PrinterError(tr("The printer is not connected."))
            generation = self._generation
            try:
                await self._mount_sd(generation)
                if generation != self._generation:
                    raise PrinterError(tr("The connection changed; the SD card list was not loaded."))
                entries = await self._fresh_m20(generation)
            except mc.Superseded:
                return self._current_listing()   # an EP cancel took over: silently keep the old listing
            self.publish()
            return entries
        finally:
            self._ordinary_lock.release()

    async def _call_guard(self, guard, name: str) -> None:
        if guard is None:
            return
        result = guard()
        if inspect.isawaitable(result):
            result = await result
        if isinstance(result, str) and result:
            raise PrinterError(result)
        if result is False:
            raise PrinterError(tr("{name}: the send guard refused the command.", name=name))

    async def start_print(self, filename: str, guard=None) -> None:
        if self._terminal_stopped_flag:
            raise PrinterError(self.state.message or "terminal.stopped_state")
        self._require_sd()
        self._require_connected()
        selected = self.validate_upload_name(filename)
        name = self.cfg.get("name") or self.cfg.get("id") or ""
        if self._ordinary_lock.locked() or self._pending is not None or self._sm.state != mp.IDLE:
            raise PrinterError(tr("{name}: {file} was not started – the printer is busy.", name=name, file=selected))
        await self._ordinary_lock.acquire()
        try:
            if not self._connected or self._faulted:
                raise PrinterError(tr("{name}: {file} was not started – the printer is not connected.",
                                      name=name, file=selected))
            generation = self._generation
            # 1) mount, 2) fresh list, 3) exact short-name match, 4) guard, M23, guard, M24
            try:
                await self._mount_sd(generation)
                if generation != self._generation:
                    raise PrinterError(tr("the connection changed"))
                entries = await self._fresh_m20(generation)
            except mc.Superseded:
                return                      # an EP cancel took over: unwind silently, nothing started
            except PrinterError as exc:
                raise PrinterError(tr("{name}: {file} was not started – {error}", name=name, file=selected,
                                      error=exc)) from exc
            match = next((e for e in entries if e["name"] == selected and e["valid"]), None)
            if match is None:
                self._drop_listing()
                raise PrinterError(tr("{name}: {file} was not started – it is not in the fresh SD card list.",
                                      name=name, file=selected))
            try:
                await self._call_guard(guard, name)
            except Exception as exc:
                raise PrinterError(tr("{name}: {file} was not started – {error}", name=name, file=selected,
                                      error=exc)) from exc
            outcome = await self._send_ordinary(f"M23 {match['name']}", generation=generation, _lock_held=True)
            if outcome.outcome == "superseded":
                return                      # silent unwind, no listing drop, no error text
            if outcome.outcome != "ok" or self._card_error(outcome.lines):
                if self._card_error(outcome.lines):
                    self._drop_listing()
                    raise PrinterError(tr("{name}: {file} was not started – no SD card.", name=name, file=selected))
                self._drop_listing()
                raise PrinterError(tr("{name}: {file} was not started – {error}", name=name, file=selected,
                                      error=outcome.error or tr("M23 was refused")))
            if any("file not found" in str(line).lower() for line in outcome.lines):
                self._drop_listing()
                raise PrinterError(tr("{name}: {file} was not started – the file was not found on the card.",
                                      name=name, file=selected))
            try:
                await self._call_guard(guard, name)
            except Exception as exc:
                raise PrinterError(tr("{name}: the file was selected but not started – {error}", name=name,
                                      error=exc)) from exc
            outcome = await self._send_ordinary("M24", generation=generation, _lock_held=True)
            if outcome.outcome == "superseded":
                return                      # silent unwind, no listing drop, no error text
            if outcome.outcome != "ok" or self._card_error(outcome.lines):
                if self._card_error(outcome.lines):
                    self._drop_listing()
                raise PrinterError(tr("{name}: the file was selected but not started – {error}", name=name,
                                      error=outcome.error or tr("M24 was refused")))
            if any("no sd file selected" in str(line).lower() for line in outcome.lines):
                raise PrinterError(tr("{name}: the file was selected but not started – the printer lost the selection.",
                                      name=name))
            self._sd_print_active = True
            self._job_state_unknown = False
            self._control_intent = ""
            self.state.filename = match["name"]
            self.state.progress = 0.0
            self.state.status = "printing"
            self.publish()
        finally:
            self._ordinary_lock.release()

    async def _confirm_m27(self, generation: int, epoch: int | None = None) -> None:
        intent = self._control_intent
        outcome = await self._send_ordinary("M27", control=True, generation=generation, _lock_held=True)
        if outcome.outcome == "superseded":
            raise mc.Superseded()
        # Ownership re-check right after the awaited send, before any mutation or publish: an EP cancel
        # (epoch bump) or a generation change may have landed while this M27 was in flight.
        if epoch is not None and epoch != self._cancel_epoch:
            raise mc.Superseded()
        if generation != self._generation:
            raise PrinterError(tr("The printer is not connected."))
        if outcome.outcome != "ok":
            self._clear_control_state()
            raise PrinterError(outcome.error or tr("The confirming M27 got no answer."))
        report = None
        report_line = None
        for line in outcome.lines:
            parsed = mp.parse_m27(line)
            if parsed is not None:
                report, report_line = parsed, line
                break
        if report is None:
            self._clear_control_state()
            self.state.status = "unknown"
            self.publish()
            raise PrinterError(tr("The printer did not confirm the requested state: its M27 answer had no usable "
                                  "SD state."))
        matches = report.printing if intent in ("pause", "resume") else not report.printing
        if not matches:
            self._clear_control_state()
            self.state.status = "unknown"
            self.publish()
            raise PrinterError(tr("The printer did not confirm the requested state: the M27 answer contradicts "
                                  "the control command."))
        self._application_m27(report_line)
        self.publish()

    async def _started_print_on_card(self, generation: int) -> bool:
        """Whether the card holds a started SD print the driver did not see begin (started at the printer's display
        or before AMPI connected). Marlin answers M27 for a file that M23 only selected like for a paused print, at
        byte 0 (bench capture, Marlin 2.1); an M24 would start that file without AMPI's check, so it does not count.
        Called with the ordinary lock held."""
        outcome = await self._send_ordinary("M27", generation=generation, _lock_held=True)
        if outcome.outcome == "superseded":
            raise mc.Superseded()
        if self._card_error(outcome.lines):
            self._drop_listing()
            raise self._no_card_error()
        if outcome.outcome != "ok":
            raise PrinterError(outcome.error or tr("The printer did not answer M27."))
        for line in outcome.lines:
            report = mp.parse_m27(line)
            if report is not None:
                return report.printing and bool(report.current_bytes)
        return False

    # --- control commands (stage B, DECISIONS-B B1/B3): one task owns one operation ---------------------

    def _printer_name(self) -> str:
        return self.cfg.get("name") or self.cfg.get("id") or ""

    def _stale(self, generation: int, epoch: int | None = None) -> bool:
        return (generation != self._generation or self._closing or self._faulted or not self._connected
                or self._sm.state == mp.HALTED or (epoch is not None and epoch != self._cancel_epoch))

    def _stale_result(self, kind: str, epoch: int) -> PrinterError:
        if kind in ("pause", "resume") and epoch != self._cancel_epoch:
            return PrinterError(mc.superseded_text(kind, self._printer_name()))
        return PrinterError(tr("The printer is not connected."))

    def _superseded_result(self, kind: str) -> PrinterError:
        if kind in ("pause", "resume"):
            return PrinterError(mc.superseded_text(kind, self._printer_name()))
        return PrinterError(tr("The printer is not connected."))

    async def _await_control(self, task: asyncio.Task, kind: str) -> ControlResult:
        """The caller waits at most the 15 s budget; the control task itself is never cancelled here."""
        started = self._clock.now()
        while not task.done():
            if self._clock.now() - started >= mp.CONTROL_DEADLINE_S:
                self._control_detached = True
                if self._control_stage == "queued":
                    return ControlResult("sent", mc.queued_text(kind, self._printer_name()))
                return ControlResult("sent", mc.sent_text(kind, self._printer_name()))
            # Race the task against a clock chunk (as _send_ordinary does): a task that finishes at once
            # must not wait for a fake-clock advance that may never come.
            sleeper = asyncio.create_task(self._clock.sleep(LOCK_CHUNK_S))
            done, _ = await asyncio.wait({task, sleeper}, return_when=asyncio.FIRST_COMPLETED)
            if sleeper not in done:
                sleeper.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await sleeper
        if task.cancelled():
            raise PrinterError(tr("The printer is not connected."))
        try:
            result = task.result()
        except asyncio.CancelledError:
            raise PrinterError(tr("The printer is not connected.")) from None
        if isinstance(result, PrinterError):
            raise result
        return result

    async def _start_control(self, kind: str, guard=None) -> ControlResult:
        if self._terminal_stopped_flag:
            raise PrinterError(self.state.message or "terminal.stopped_state")
        self._require_sd()
        self._require_connected()
        name = self._printer_name()
        task = self._control_task
        if task is not None and not task.done():
            if kind == "cancel" and self.caps.get("EMERGENCY_PARSER") is True and self._control_kind in ("pause", "resume"):
                self._cancel_epoch += 1       # synchronous supersede signal for the running pause/resume
            else:
                raise PrinterError(mc.refused_text(kind, name, self._control_kind))
        generation = self._generation
        epoch = self._cancel_epoch
        self._control_kind = kind
        self._control_stage = "queued"
        self._control_waiting = True          # set synchronously before the task starts: pollers start nothing
        self._control_detached = False
        task = asyncio.create_task(self._control_run(kind, guard, generation, epoch))
        self._control_task = task
        return await self._await_control(task, kind)

    async def _sleep_or_future(self, fut) -> None:
        """Sleep one clock chunk, but wake at once when ``fut`` completes (a fake clock may not advance
        while a direct caller awaits the control operation)."""
        sleeper = asyncio.create_task(self._clock.sleep(LOCK_CHUNK_S))
        done, _ = await asyncio.wait({fut, sleeper}, return_when=asyncio.FIRST_COMPLETED)
        if sleeper not in done:
            sleeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sleeper

    def _halt_truth(self) -> str | None:
        """The fatal-halt / emergency-stop outcome, if one already owns the state (review round: a halt
        or M112 is stronger than a resync L2 and must never be overwritten by it)."""
        if any(a.key in ("fatal", "emergency_stop", "emergency_stop_failed") for a in self.state.alerts) \
                or self.state.status == "error":
            return self.state.message or tr("The printer stopped with a fatal error.")
        return None

    def _lose_link(self, text: str) -> None:
        self._sm.halt(text)
        self._faulted = True
        self._connected = False
        self._accept_writes = False
        self.state.online = False
        self.state.status = "offline"
        self.state.message = text
        self._add_alert("lost_reply", "critical", text)
        self.publish()
        self._schedule_close()

    def _clear_control_alert(self) -> None:
        if any(a.key == "control_unconfirmed" for a in self.state.alerts):
            self.state.alerts = [a for a in self.state.alerts if a.key != "control_unconfirmed"]
            self.publish()

    async def _control_run(self, kind: str, guard, generation: int, epoch: int):
        """Runs one whole control operation; returns a ControlResult or a PrinterError, never raises."""
        acquired = False
        try:
            if kind == "cancel" and self.caps.get("EMERGENCY_PARSER") is True:
                try:
                    return await self._control_run_ep_cancel(generation)
                except asyncio.CancelledError:
                    # close() is the one canceller (last resort): M524 was already written, so the
                    # honest outcome is still L2, never a bare cancelled/not-connected.
                    current = asyncio.current_task()
                    if current is not None and hasattr(current, "uncancel"):
                        current.uncancel()
                    if self._control_stage in ("sent", "confirm"):
                        halt_text = self._halt_truth()
                        if halt_text is not None:
                            return PrinterError(halt_text)
                        return PrinterError(mc.resync_lost_text(self._printer_name()))
                    raise
            name = self._printer_name()
            epoched = epoch if kind != "cancel" else None
            guard_done = False
            if kind == "resume" and self._sd_print_active:
                # Guard first, without the slot: an external guard must not hold the ordinary lock
                # while it waits (review item 4). The M27 precondition is already known here.
                try:
                    await self._call_guard(guard, name)
                except Exception as exc:
                    if self._stale(generation, epoched):
                        return self._stale_result(kind, epoch)
                    return PrinterError(tr("{name}: the print was not resumed – {error}", name=name, error=exc))
                guard_done = True
                if self._stale(generation, epoched):
                    return self._stale_result(kind, epoch)
            while self._ordinary_lock.locked() or self._pending is not None or self._sm.state != mp.IDLE:
                if self._stale(generation, epoched):
                    return self._stale_result(kind, epoch)
                await self._clock.sleep(LOCK_CHUNK_S)
            if self._stale(generation, epoched):
                return self._stale_result(kind, epoch)
            await self._ordinary_lock.acquire()
            acquired = True
            if self._stale(generation, epoched):
                return self._stale_result(kind, epoch)
            previous = self.state.status
            try:
                started = self._sd_print_active or await self._started_print_on_card(generation)
            except mc.Superseded:
                return self._superseded_result(kind)
            except PrinterError as exc:
                return exc
            if self._stale(generation, epoched):
                return self._stale_result(kind, epoch)
            if not started:
                return PrinterError(mc.no_print_text(kind, name))
            if kind == "resume" and not guard_done:
                try:
                    await self._call_guard(guard, name)
                except mc.Superseded:
                    return self._superseded_result(kind)
                except Exception as exc:
                    if self._stale(generation, epoched):
                        return self._stale_result(kind, epoch)
                    return PrinterError(tr("{name}: the print was not resumed – {error}", name=name, error=exc))
                if self._stale(generation, epoched):
                    return self._stale_result(kind, epoch)
            self._control_intent = kind
            self._actions_since_m27.clear()
            self._job_state_unknown = True
            self.state.status = "unknown"
            self._control_stage = "sent"
            command = mc.COMMANDS[kind]
            outcome = await self._send_ordinary(command, control=True, generation=generation, _lock_held=True)
            if outcome.outcome == "superseded":
                return self._superseded_result(kind)
            if outcome.outcome == "not_confirmed":
                # Lost reply. For M524 the _send path already closed with the L2 text (M524 was written).
                return PrinterError(outcome.error or tr("The printer did not accept M25."))
            if self._stale(generation, epoched):
                return self._stale_result(kind, epoch)
            if self._card_error(outcome.lines):
                self._drop_listing()
                card_error = self._no_card_error()
                if self._control_detached:
                    self._add_alert("control_unconfirmed", "critical",
                                    mc.unconfirmed_text(kind, name, str(card_error)))
                    self.publish()
                return card_error
            if outcome.outcome != "ok":
                if kind == "cancel" and outcome.outcome == "error" and "unknown command" in (outcome.error or "").lower():
                    self._job_state_unknown = False
                    self._control_intent = ""
                    self.state.status = previous
                    self.publish()
                    return PrinterError(tr("{name}: the firmware does not know M524 (older firmware): the print was not "
                                          "stopped. Pause it with M25 and stop it at the printer's display or power switch.",
                                          name=name))
                if kind == "cancel":
                    # M524 was written and answered with an error: never "did not happen" — L2.
                    text = mc.resync_lost_text(name)
                    self._lose_link(text)
                    return PrinterError(text)
                self._job_state_unknown = False
                self._control_intent = ""
                self.state.status = previous
                self.publish()
                fallback = {"M25": tr("The printer did not accept M25."), "M24": tr("The printer did not accept M24."),
                            "M524": tr("The printer did not accept M524.")}[command]
                error_text = outcome.error or fallback
                if self._control_detached:
                    self._add_alert("control_unconfirmed", "critical", mc.unconfirmed_text(kind, name, error_text))
                    self.publish()
                return PrinterError(error_text)
            self.publish()
            try:
                await self._confirm_m27(generation, epoched)
            except mc.Superseded:
                return self._superseded_result(kind)
            except PrinterError as exc:
                if kind == "cancel" and (self._faulted or not self._connected):
                    # Confirming M27 lost on the wire after M524 was written: L2, never "did not happen".
                    text = mc.resync_lost_text(name)
                    self._lose_link(text)
                    return PrinterError(text)
                if self._stale(generation, epoched):
                    return self._stale_result(kind, epoch)
                if self._control_detached:
                    self._add_alert("control_unconfirmed", "critical", mc.unconfirmed_text(kind, name, str(exc)))
                    self.publish()
                return exc
            if self._stale(generation, epoched):
                return self._stale_result(kind, epoch)
            self._clear_control_alert()
            return ControlResult("confirmed")
        except asyncio.CancelledError:
            raise
        except mc.Superseded:
            return self._superseded_result(kind)
        except PrinterError as exc:
            return exc
        finally:
            if acquired and self._ordinary_lock.locked():
                self._ordinary_lock.release()
            if self._control_task is asyncio.current_task():
                self._control_waiting = False
                self._control_stage = ""
                self._control_kind = ""
                self._control_detached = False

    async def _control_run_ep_cancel(self, generation: int):
        """Emergency-parser cancel (B3): priority M524 write, then M118-marker resync, then confirming M27.
        Manages its own ordinary lock; the caller (_control_run) clears the control flags."""
        name = self._printer_name()
        lock_held = False
        try:
            if not self._sd_print_active:
                while self._ordinary_lock.locked() or self._pending is not None or self._sm.state != mp.IDLE:
                    if self._stale(generation):
                        return PrinterError(tr("The printer is not connected."))
                    await self._clock.sleep(LOCK_CHUNK_S)
                await self._ordinary_lock.acquire()
                lock_held = True
                if self._stale(generation):
                    return PrinterError(tr("The printer is not connected."))
                try:
                    started = await self._started_print_on_card(generation)
                except mc.Superseded:
                    return PrinterError(tr("The printer is not connected."))
                except PrinterError as exc:
                    return exc
                if self._stale(generation):
                    return PrinterError(tr("The printer is not connected."))
                if not started:
                    return PrinterError(mc.no_print_text("cancel", name))
            self._cancel_epoch += 1
            epoch = self._cancel_epoch
            if self._stale(generation):
                return PrinterError(tr("The printer is not connected."))
            snapshot = (self.state.status, self._control_intent, self._job_state_unknown,
                        list(self._actions_since_m27))
            self._control_intent = "cancel"
            self._actions_since_m27.clear()
            self._job_state_unknown = True
            self.state.status = "unknown"
            self._control_stage = "sent"
            now = self._clock.now()

            def _enter_sync() -> None:
                if self._terminal_stopped_flag:
                    raise _StoppedRefusal()   # re-checked under the write lock (a-N2)
                self._sm.enter_sync(now)
                if self._pending is not None:
                    pending, self._pending = self._pending, None
                    if not pending.future.done():
                        pending.future.set_result(CommandOutcome("superseded", pending.command,
                                                                 list(pending.lines), ""))

            try:
                status = self._priority_write(b"M524\r\n", mid=_enter_sync)
                if status == "ok":
                    self._terminal_emit("sent", "M524", "system", "")
            except _StoppedRefusal:
                self.state.status, self._control_intent, self._job_state_unknown, actions = snapshot
                self._actions_since_m27[:] = actions
                return PrinterError(self.state.message or "terminal.stopped_state")
            except Exception as exc:
                text = mc.write_failed_text(name, _clean(exc, 160))
                self._lose_link(text)
                return PrinterError(text)
            if status in ("lock_timeout", "closed"):
                # Nothing was written (W1): the job state is exactly as before the attempt.
                self.state.status, self._control_intent, self._job_state_unknown, actions = snapshot
                self._actions_since_m27[:] = actions
                if status == "lock_timeout":
                    return PrinterError(mc.write_timeout_text(name))
                return PrinterError(tr("The printer is not connected."))
            if not lock_held:
                while self._ordinary_lock.locked():
                    halt_text = self._halt_truth()
                    if halt_text is not None:
                        return PrinterError(halt_text)
                    if self._stale(generation):
                        text = mc.resync_lost_text(name)
                        if not self._closing and generation == self._generation:
                            self._lose_link(text)
                        return PrinterError(text)
                    if self._sm.check_deadline(self._clock.now()) is not None:
                        text = mc.resync_lost_text(name)
                        self._lose_link(text)
                        return PrinterError(text)
                    await self._clock.sleep(LOCK_CHUNK_S)
                await self._ordinary_lock.acquire()
                lock_held = True
            synced = False
            fut = None
            for n in range(1, mc.RESYNC_MAX_MARKERS + 1):
                marker = f"AMPI-MARK-{generation}-{n}"
                fut = asyncio.get_running_loop().create_future()
                self._sync_future = fut
                now = self._clock.now()
                try:
                    self._sm.expect_marker(marker, now)
                    self._write_ordinary(f"M118 {marker}")
                except Exception:
                    halt_text = self._halt_truth()
                    if halt_text is not None:
                        return PrinterError(halt_text)
                    text = mc.resync_lost_text(name)
                    self._lose_link(text)
                    return PrinterError(text)
                last_write = now
                while not fut.done():
                    halt_text = self._halt_truth()
                    if halt_text is not None:
                        return PrinterError(halt_text)
                    if self._stale(generation):
                        if not self._closing and generation == self._generation:
                            self._lose_link(mc.resync_lost_text(name))
                        return PrinterError(mc.resync_lost_text(name))
                    now = self._clock.now()
                    if self._sm.check_deadline(now) is not None:
                        text = mc.resync_lost_text(name)
                        self._lose_link(text)
                        return PrinterError(text)
                    quiet_since = last_write
                    if self._sm.last_busy_at is not None:
                        quiet_since = max(quiet_since, self._sm.last_busy_at)
                    if self._sm.state == mp.SYNC_WAIT and now - quiet_since >= mc.RESYNC_QUIET_S:
                        break
                    await self._sleep_or_future(fut)
                if fut.done() and fut.result() == "synced":
                    synced = True
                    break
                if fut.done():
                    halt_text = self._halt_truth()
                    return PrinterError(halt_text if halt_text is not None else mc.resync_lost_text(name))
                halt_text = self._halt_truth()
                if halt_text is not None:
                    return PrinterError(halt_text)
                if self._stale(generation):
                    return PrinterError(mc.resync_lost_text(name))
            if not synced and fut is not None:
                while not fut.done():
                    halt_text = self._halt_truth()
                    if halt_text is not None:
                        return PrinterError(halt_text)
                    if self._stale(generation):
                        if not self._closing and generation == self._generation:
                            self._lose_link(mc.resync_lost_text(name))
                        return PrinterError(mc.resync_lost_text(name))
                    if self._sm.check_deadline(self._clock.now()) is not None:
                        text = mc.resync_lost_text(name)
                        self._lose_link(text)
                        return PrinterError(text)
                    await self._sleep_or_future(fut)
                synced = fut.done() and fut.result() == "synced"
                if fut.done() and not synced:
                    halt_text = self._halt_truth()
                    if halt_text is not None:
                        return PrinterError(halt_text)
            self._sync_future = None
            if not synced:
                halt_text = self._halt_truth()
                if halt_text is not None:
                    return PrinterError(halt_text)
                text = mc.resync_lost_text(name)
                self._lose_link(text)
                return PrinterError(text)
            self._control_stage = "confirm"
            try:
                await self._confirm_m27(generation, epoch)
            except mc.Superseded:
                return PrinterError(mc.resync_lost_text(name))
            except PrinterError as exc:
                halt_text = self._halt_truth()
                if halt_text is not None:
                    return PrinterError(halt_text)
                if self._stale(generation) or self._faulted or not self._connected:
                    # The confirming M27 was lost after M524 was written: L2 everywhere, never
                    # "the action did not happen" (state message, alert and result alike).
                    text = mc.resync_lost_text(name)
                    self._lose_link(text)
                    return PrinterError(text)
                if self._control_detached:
                    self._add_alert("control_unconfirmed", "critical", mc.unconfirmed_text("cancel", name, str(exc)))
                    self.publish()
                return exc
            halt_text = self._halt_truth()
            if halt_text is not None:
                return PrinterError(halt_text)
            if generation != self._generation:
                return PrinterError(mc.resync_lost_text(name))
            self._clear_control_alert()
            return ControlResult("confirmed")
        finally:
            self._sync_future = None
            if lock_held and self._ordinary_lock.locked():
                self._ordinary_lock.release()

    async def pause(self) -> ControlResult:
        return await self._start_control("pause")

    async def resume(self, guard=None) -> ControlResult:
        return await self._start_control("resume", guard)

    async def cancel(self) -> ControlResult:
        return await self._start_control("cancel")

    async def set_temperature(self, heater_id: str, target: float) -> None:
        raise NotSupported(tr("Setting temperatures over USB is not available for this printer yet."))

    async def set_fan(self, fan_id: str, speed: float) -> None:
        raise NotSupported(tr("Setting fans over USB is not available for this printer yet."))

    async def heaters_off(self) -> None:
        raise NotSupported(tr("AMPI cannot switch off the heaters of a Marlin printer over USB in stage 1: switch "
                              "the heaters off at the printer's display or at the power switch."))

    async def upload(self, filename: str, data: bytes, *args, **kwargs) -> None:
        raise NotSupported(tr("Send files to this printer is not available for this printer yet."))

    def refresh(self) -> None:
        self.publish()


def mp_max_lines() -> int:
    return usb.MAX_LINES
