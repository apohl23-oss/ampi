"""Module-level names of ampi.hub: constants, the refused-check error and small helpers."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime

from ..i18n import N_, tr
from ..model import PrinterState
from ..printers import NotSupported, PrinterError

# Every part of ampi.hub logs under this one name, never under the name of its own module.
log = logging.getLogger("ampi.hub")


MOTION_ACTIONS = ("jog", "home", "extrude")
# An object id goes into a G-code line (Klipper: EXCLUDE_OBJECT NAME=…): nothing in it may end the name or add a command
UNSAFE_OBJECT_ID = re.compile(r"[\s;#\"'\\]")
QUIET_ACTIONS = ("jog", "extrude", "set_light", "set_z_offset")


JOB_EVENTS = ("print_started", "print_finished", "print_cancelled", "print_error")
END_EVENTS = JOB_EVENTS[1:]
# A job still open although the printer shows one of these: it ended while AMPI was not looking
CAUGHT_UP = {"complete": ("print_finished", "info", N_("{name}: Print finished while AMPI was not connected – {title}.")),
             "cancelled": ("print_cancelled", "warn",
                           N_("{name}: The print was cancelled while AMPI was not connected – {title}.")),
             "error": ("print_error", "critical", N_("{name}: Error during a print while AMPI was not connected."))}
IMAGE_EVENTS = ("printer_alert", "print_error", "vision_alert")   # a camera image is stored for these events
MAX_IMAGES = 300
PENDING_TTL = 90.0    # seconds an action proposed by the AI stays confirmable
UNDO_S = 600.0        # seconds a setting the assistant changed can be undone with one tap
QUEUE_READY = ("standby", "complete", "cancelled")   # a queued copy starts only from these
QUEUE_START_GRACE_S = 180.0   # a copy sent this long ago without a print showing up stops the queue
MAX_DELETE = 500              # files in one delete request
EMERGENCY_WAIT_S = 20.0       # the emergency stop answers after this; slower printers (RRF pauses first) carry on
AI_PROBE_S = 300.0            # how often AMPI checks that the AI providers answer (chat button, AI watcher)
# WebSocket messages a page signed in with a monitoring token gets: the printers, their events and announcements –
# not the assistant's chat, the actions waiting for confirmation or the spool questions. A new message type stays
# with full access until it is listed here.
MONITOR_MESSAGES = {"printers", "state", "event", "queue", "client", "config", "update", "lightshow", "say"}


class CheckBlocked(PrinterError):
    """A print start refused by the G-code check; a user (never the AI) may start it anyway."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code     # gcode_check = errors found, unchecked = the printer's files cannot be read


UPLOAD_SUFFIXES = (".gcode", ".gco", ".g", ".3mf")
MAX_UPLOAD_NAME = 120


def _base_name(name: str) -> str:
    """A file name without its folders: the printer may report "folder/part.gcode" for a file AMPI checked as
    "part.gcode"."""
    return re.split(r"[\\/]", str(name or ""))[-1]


def upload_name(name: str) -> str:
    """The name a file is stored under on the printer: no folders, no control characters, a known ending."""
    base = re.split(r"[\\/]", str(name or ""))[-1]
    base = "".join(ch for ch in base if ch >= " " and ch != "\x7f").strip()
    if not base.lower().endswith(UPLOAD_SUFFIXES) or base.startswith("."):
        raise PrinterError(tr("Only .gcode and .3mf files can be sent to a printer."))
    if len(base) > MAX_UPLOAD_NAME:
        stem, dot, suffix = base.rpartition(".")
        base = stem[:MAX_UPLOAD_NAME - len(suffix) - 1] + dot + suffix
    return base


@dataclass
class PendingAction:
    id: str
    printer_id: str
    printer_name: str
    action: str
    params: dict
    description: str
    source: str
    created: float = field(default_factory=time.time)
    turn: str = ""        # the AI answer that proposed it; a spoken "yes" only confirms that answer's actions
    expires: float = 0.0
    job: str = ""         # the print running when it was proposed ("" = none): it is confirmed only for that print

    def to_dict(self) -> dict:
        return asdict(self)


def in_quiet_hours(quiet: dict, now: datetime | None = None) -> bool:
    if not quiet.get("enabled"):
        return False
    now = now or datetime.now()

    def minutes(text: str) -> int:
        h, m = (text or "0:0").split(":")
        return int(h) * 60 + int(m)

    try:
        start, end = minutes(quiet.get("start", "22:00")), minutes(quiet.get("end", "07:00"))
    except ValueError:
        return False
    t = now.hour * 60 + now.minute
    return start <= t < end if start <= end else (t >= start or t < end)


def with_reaction(text: str, reaction: str) -> str:
    """An event's text with what AMPI did about it as a sentence of its own: the reason of an image check or a rule
    may end without a full stop. Nothing is added when there was no reaction."""
    if not reaction:
        return text
    text = text.rstrip()
    if text and text[-1] not in ".!?…":
        text += "."
    return f"{text} {reaction}"


def no_upload(state: PrinterState) -> NotSupported:
    """The refusal to send a file to a printer that cannot take one, with the reason when sending is switched off."""
    text = tr("{name}: AMPI cannot send files to this printer yet.", name=state.name)
    return NotSupported(f"{text} {state.upload_note}" if state.upload_note else text)


def no_trial(state: PrinterState) -> NotSupported:
    """The refusal while sending to a printer is a supervised test (state.upload_trial): only a person sends, from the
    send card, one file at a time – no queue, no AI, no MCP client."""
    return NotSupported(tr("{name}: sending files is a test for now – only you can send, from the send card, one file at "
                           "a time.", name=state.name))


STOP_LOCK_WAIT_S = 10.0     # how long stop() waits for a reload in progress before it stops without the lock


@contextlib.asynccontextmanager
async def _held_briefly(lock: asyncio.Lock, timeout: float):
    """Holds the lock for the block if it can be had within timeout, else runs the block without it: a reload
    that hangs (a driver whose start never returns) must not keep AMPI from stopping or restarting after an
    update. Hub._stopping, set before, keeps that reload from starting anything new."""
    try:
        await asyncio.wait_for(lock.acquire(), timeout)
        acquired = True
    except asyncio.TimeoutError:
        acquired = False
        log.warning("stop: a reload is still running after %.0f s; stopping without waiting for it", timeout)
    try:
        yield
    finally:
        if acquired:
            lock.release()
