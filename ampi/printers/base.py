"""Common interface of all printer drivers."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import AsyncIterator, Callable

import aiohttp

from ..i18n import N_, tr, tr_marked
from ..model import CALIBRATION_LABELS, SPEED_MODES, Calibration, PrinterState

log = logging.getLogger(__name__)


class PrinterError(Exception):
    """Error whose text may be shown to the user."""


GCODE_ONLY = N_("This printer prints G-code files: export the plate as .gcode in the slicer.")


class NotSupported(PrinterError):
    pass


class UnsafeFilename(PrinterError):
    """A file name is not in the form this printer accepts (ADR 0007: exact 8.3 short name)."""


@dataclass
class EmergencyStopResult:
    """The contract of PrinterDriver.emergency_stop(): M112 has no acknowledgement.

    outcome: "sent" (written, halt unconfirmed) or "failed" (nothing was written; the port is offline).
    ok is always None: a write is never proof that the printer stopped.
    """

    outcome: str
    error: str = ""
    ok: bool | None = None

    def __post_init__(self) -> None:
        if self.outcome not in ("sent", "failed"):
            raise ValueError("outcome must be 'sent' or 'failed'")
        self.ok = None


@dataclass
class ControlResult:
    """Result of a Marlin pause/resume/cancel (stage B, DECISIONS-B B2). ``confirmed``: the printer
    confirmed the new state. ``sent``: written/queued but not yet confirmed -- ``ok`` is None (never a
    failure, never a success), and ``message`` is the text to show. Other drivers return None."""

    outcome: str
    message: str = ""
    ok: bool | None = None

    def __post_init__(self) -> None:
        if self.outcome not in ("confirmed", "sent"):
            raise ValueError("outcome must be 'confirmed' or 'sent'")
        self.ok = True if self.outcome == "confirmed" else None


@dataclass(frozen=True)
class TerminalInfo:
    """What a driver's manual G-code terminal can do (ADR 0010 §1); ``terminal_info()`` returning None
    means the printer has no terminal page. ``keepalive``/``emergency_parser``/``marlin_1x_line_number``
    are None when unknown -- never inferred from a merely non-empty caps dict (D4); an unknown
    ``marlin_1x_line_number`` is treated as Marlin 1.x by the safety classifier (S4)."""

    family: str  # "marlin" | "klipper" | "reprap"
    transport: str  # "usb" | "moonraker" | "rrf-http" | "rrf-sbc" | "demo"
    keepalive: bool | None
    emergency_parser: bool | None
    marlin_1x_line_number: bool | None
    multi_line: bool
    max_line_length: int
    max_reply_lines: int
    simulated: bool = False


_TERMINAL_OUTCOMES = ("ok", "error", "timeout", "not_confirmed", "disconnected", "busy", "halted",
                    "aborted", "superseded")


@dataclass
class TerminalReply:
    """The outcome of one ``send_terminal`` call (ADR 0010 §1). ``queued`` is a display state only
    (D21), never an outcome here; ``aborted``/``superseded`` are end-to-end outcomes (D16). A typed
    emergency stop that was only queued/written maps to ``not_confirmed`` via ``error``, never ``ok``
    from queueing alone (D19)."""

    outcome: str
    lines: list[str] = field(default_factory=list)  # every reply line, in wire order
    error: str = ""  # text for non-ok outcomes (translated by the caller where it owns the wording)
    elapsed_s: float = 0.0

    def __post_init__(self) -> None:
        if self.outcome not in _TERMINAL_OUTCOMES:
            raise ValueError(f"outcome must be one of {_TERMINAL_OUTCOMES}")


# The terminal extension's sink: direction, text, source, command id, time (ADR 0010 §1, ADR 0011).
TerminalSink = Callable[[str, str, str, str, float], None]


class PrinterDriver(ABC):
    kind = "base"

    def __init__(self, cfg: dict, on_update: Callable[[PrinterState], None]):
        self.cfg = cfg
        self.on_update = on_update
        self.state = PrinterState(id=cfg["id"], name=cfg["name"], kind=self.kind)
        self._task: asyncio.Task | None = None
        self._stopping = False
        # Set by snapshot(): when the camera served an old image (e.g. it is asleep), the time it was
        # taken (epoch seconds); None for a live image or when the camera does not tell.
        self.stale_image_time: float | None = None
        # Manual G-code terminal (ADR 0010 §1, ADR 0011): the terminal extension installs terminal_sink while it
        # runs, and every line a terminal-capable driver sends or receives goes through _terminal_emit to it. A
        # driver keeps no terminal log of its own.
        self.terminal_sink: TerminalSink | None = None

    def _terminal_emit(self, direction: str, text: str, source: str, command_id: str = "") -> None:
        """Hands one line to terminal_sink(direction, text, source, command_id, time). Returns at once while no
        sink is installed (the terminal extension is off). Sink exceptions are logged only: a dead browser or
        extension callback must never break a driver."""
        sink = self.terminal_sink
        if sink is None:
            return
        try:
            sink(direction, text, source, command_id, time.time())
        except Exception:
            log.exception("%s: terminal sink failed", self.cfg.get("name", "?"))

    # --- Lifecycle ----------------------------------------------------
    async def start(self) -> None:
        self._stopping = False
        self._task = asyncio.create_task(self._run_forever(), name=f"printer-{self.cfg['id']}")

    async def stop(self) -> None:
        self._stopping = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        await self.close()

    async def _run_forever(self) -> None:
        delay = 2.0
        while not self._stopping:
            started = time.monotonic()
            try:
                await self.run()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # connection lost: report offline and retry
                log.info("%s: connection lost (%s)", self.cfg["name"], exc)
            self.set_offline()
            if time.monotonic() - started > 60:
                delay = 2.0
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)

    def set_offline(self, message: str = "") -> None:
        # Also report a new reason when the printer is already offline (e.g. right after startup)
        if self.state.online or self.state.status != "offline" or (message and message != self.state.message):
            self.state.online = False
            self.state.status = "offline"
            self.state.message = message
            self.publish()

    def publish(self) -> None:
        self.state.updated = time.time()
        self.on_update(self.state)

    def refresh(self) -> None:
        """Rebuild the state from the last received data, e.g. after a language change."""

    def provides(self, name: str) -> bool:
        """Whether this driver has its own command or helper of that name, beyond what PrinterDriver answers (the hub
        checks a file before a print start only where the driver can start one). A driver in its own process says
        what its building block has."""
        return getattr(type(self), name, None) is not getattr(PrinterDriver, name, None)

    @abstractmethod
    async def run(self) -> None:
        """Connects and keeps the state up to date; returns when the connection is lost."""

    async def close(self) -> None:
        pass

    # --- Commands -----------------------------------------------------
    @abstractmethod
    async def pause(self) -> None: ...

    @abstractmethod
    async def resume(self, guard=None) -> None: ...

    @abstractmethod
    async def cancel(self) -> None: ...

    @abstractmethod
    async def set_temperature(self, heater_id: str, target: float) -> None: ...

    @abstractmethod
    async def set_fan(self, fan_id: str, speed: float) -> None: ...

    @abstractmethod
    async def heaters_off(self) -> None: ...

    def terminal_info(self) -> TerminalInfo | None:
        """Terminal descriptor, or None = this printer has no manual G-code terminal (ADR 0010 §1)."""
        return None

    async def send_terminal(self, line: str, *, command_id: str, timeout: float | None = None,
                            recheck: Callable[[], str] | None = None) -> TerminalReply:
        """Sends ONE line the hub took from a safety verdict's normalised_lines (never a blob) and collects
        every reply line until the command completes (ADR 0010 §1); timeout=None means the driver's
        per-command table. A second call while one runs returns outcome "busy" at once, before any await
        (D5). recheck: the driver calls it after it holds its slot or lock and right before it writes; a
        non-empty result (a "safety.*" or "terminal.*" key) means write nothing and return "aborted" with
        that key as error (§3 rule b). Drivers and the hub put keys, never prose, into error and into
        system log entries; the route and the page translate them. Raises NotSupported by default; the
        text carries no tr() yet on purpose (steps 1-4 add no catalog entries, F1)."""
        raise NotSupported("This printer has no manual G-code terminal.")

    @property
    def terminal_quarantined(self) -> bool:
        """True while an earlier terminal command timed out or lost its reply and nothing has proven yet
        that it finished (ADR 0010 §3 rule c): send_terminal then refuses new lines with "busy" and the
        error "terminal.quarantined". Cleared by fresh evidence (reply drained, idle state) or a reconnect."""
        return False

    @property
    def terminal_stopped(self) -> bool:
        """True while a Marlin 1.0 board sits in its old-form stopped state (ADR 0010 §3, D2): only reads
        and the M999 recovery may be sent. The hub maps it to the classifier state "stopped"."""
        return False

    def terminal_commands(self) -> frozenset[str] | None:
        """Upper-case command names the firmware reported (Klipper gcode/commands); None = not known."""
        return None

    async def terminal_macros(self, max_age_s: float = 60.0) -> frozenset[str] | None:
        """Upper-case names of user macros that run instead of a built-in command of the same name
        (Klipper gcode_macro objects, S1), fetched again when the cached list is older than max_age_s; a
        failed fetch keeps the last list. None = this firmware has no such macros or they are not known."""
        return None

    async def emergency_stop(self) -> EmergencyStopResult:
        """Stops motors and heaters at once (M112), without parking; the firmware needs a restart afterwards.
        Only drivers with state.can_emergency_stop; the others are cancelled instead. Returns the
        EmergencyStopResult contract (never raises for a failed write)."""
        raise NotSupported(tr("This printer has no emergency stop AMPI can send."))

    async def firmware_restart(self) -> None:
        """Restarts the firmware after an emergency stop or an error (drivers with state.can_emergency_stop)."""
        raise NotSupported(tr("AMPI cannot restart the firmware of this printer."))

    # Device panel. Locks (printing, cloud mode) and limits are checked in the hub before these run.
    async def jog(self, axis: str, distance: float) -> None:
        raise NotSupported(tr("This printer cannot be moved from AMPI."))

    async def home(self) -> None:
        raise NotSupported(tr("This printer cannot be moved from AMPI."))

    async def extrude(self, heater_id: str, length: float) -> None:
        raise NotSupported(tr("This printer cannot extrude from AMPI."))

    async def set_speed(self, level: int) -> None:
        raise NotSupported(tr("This printer has no speed modes."))

    async def set_light(self, on: bool) -> None:
        raise NotSupported(tr("This printer has no light that AMPI can switch."))

    async def select_camera(self, view: str) -> None:
        """Shows another of the printer's cameras in its live view (one of state.camera_views)."""
        raise NotSupported(tr("This printer has only one camera."))

    async def clear_plate(self) -> None:
        """Somebody confirmed in AMPI that the build plate is clear. A firmware that waits for this itself after a
        print (on its display) is told here; raises PrinterError if it does not take it. Most printers do not ask."""

    async def list_files(self) -> list[dict]:
        raise NotSupported(tr("This printer does not support listing files."))

    async def start_print(self, filename: str, guard=None) -> None:
        raise NotSupported(tr("This printer does not support starting prints remotely."))

    async def reconnect(self) -> bool:
        """Explicit Connect for a driver with a manual connection (Marlin over USB, ADR 0007)."""
        raise NotSupported(tr("This printer has no connection AMPI opens manually."))

    def validate_upload_name(self, name: str) -> str:
        """Checks a raw file name against this printer's naming rule and returns it (ADR 0007: the one 8.3
        short-name validator; raises UnsafeFilename before any normalisation)."""
        return name

    def start_check_mode(self, filename: str = "") -> str:
        """"contents" (default: read the file and check it) or "unchecked" (the printer cannot read a file back)."""
        return "contents"

    async def upload(self, filename: str, data: bytes) -> None:
        """Stores a file on the printer without starting it (drivers with state.can_upload; their start_print then
        takes the keywords mappings – from filament_mapping –, leveling, flow_cali and plate)."""
        raise NotSupported(tr("AMPI cannot send files to this printer yet."))

    # Whether the upload request itself starts the print (FlashForge): the hub then sends with upload_and_start instead
    # of upload followed by start_print
    starts_with_upload = False

    async def upload_and_start(self, filename: str, data: bytes, mappings=None, leveling: bool = False,
                               plate: int | None = None, flow_cali: bool = False) -> None:
        """Sends a file and starts it in one request (drivers with starts_with_upload). flow_cali: calibrate the flow
        at the start (only asked of a printer with state.can_flow_cali)."""
        raise NotSupported(tr("AMPI cannot send files to this printer yet."))

    def stored_file(self, filename: str, data: bytes, plate: int | None = None) -> tuple[str, bytes]:
        """The name and content a checked file is sent to this printer as: the file itself here. A printer that
        cannot print the format it is given gets another (FlashForge: a 3MF's plate G-code); the hub then uploads and
        starts that name. plate: the plate of a 3MF the G-code check read. Answers at once (in a worker thread)."""
        return filename, data

    # Whether filament_mapping also applies to plain G-code (the Snapmaker U1 maps T numbers to heads at the start);
    # elsewhere only sliced 3MF files carry a mapping
    remaps_gcode = False
    # Whether a file already on the printer needs the filament → slot mapping to print (Bambu: the AMS trays and the
    # plate go with the start); the hub then checks it and maps the slots chosen in the G-code check
    start_needs_mapping = False
    # Whether the printer reports a spool going out of a slot and in again (Bambu AMS trays): the hub then takes
    # spools with an RFID tag into the filament library and asks which spool a spool without one is
    detects_spools = False

    # The helpers below whose answer depends on their arguments – mapped_heads, slot_proposal, filament_mapping,
    # slot_suggestion, check_slot and upload_path – may also return an awaitable (plugin API 1.1: a coroutine
    # function, or a driver in its own process); the hub awaits them with plugins.settle. tool_slots, slot_options,
    # cache_folder and storage_folders answer at once.
    def mapped_heads(self, mappings) -> dict[int, int] | None:
        """The head (0-based) each filament prints with under mappings, {filament index: head}, so the G-code check
        looks at the chosen heads; None where the check follows the file (filament_map)."""
        return None

    def slot_proposal(self, tools: list[dict]) -> dict[str, str]:
        """Which slot each filament of a checked file would print from, {filament index: slot}; {} for none."""
        return {}

    def proposal_slot(self, value: str) -> str:
        """The slot (as in state.filaments) that a value of slot_proposal names."""
        return value

    def slot_value(self, slot: str) -> str:
        """The value slot_proposal and filament_mapping use for a slot of state.filaments (proposal_slot reversed)."""
        return slot

    def tool_slots(self) -> dict[int, str]:
        """The slot each slicer tool (T0, T1, …) prints from right now, {tool: slot}; {} without such a mapping."""
        return {}

    def check_kind(self) -> str:
        """The kind of printer the G-code check treats this one as: its own, unless it stands in for another."""
        return self.state.kind

    def filament_mapping(self, tools: list[dict], chosen: dict | None) -> tuple[object, list[str]]:
        """What start_print needs to print each filament of a sliced 3MF from a slot, and the same in words for the
        event list ("filament 1 → AMS 1 slot 2"). chosen: {filament index (0-based): slot}."""
        raise NotSupported(tr("AMPI cannot send files to this printer yet."))

    async def print_usage(self, filename: str) -> list[dict] | None:
        """Grams of each filament of the print that just ended and the slot that fed it, [{"index", "used_g",
        "slot"}] (slot None where unknown), for printers whose files the G-code check cannot read; None = ask the
        G-code check."""
        return None

    async def skipped_share(self, filename: str, skipped: dict[str, int | None],
                            end_layer: int | None = None) -> dict[int, float] | None:
        """For printers whose grams come from print_usage: the share (0–1) of each filament (0-based index) that the
        objects the print left out did not use (see object_use). skipped: object id → the layer at which it was seen
        skipped (None: unknown); end_layer: the last layer of a print that stopped early. None: unknown, the grams
        are charged in full. Printers the G-code check reads need none: the hub reads their file itself."""
        return None

    async def printed_share(self, filename: str, end_layer: int) -> dict[int, float] | None:
        """For printers whose grams come from print_usage: the share (0–1) of each filament (0-based index) that a
        print which stopped at end_layer used, as ObjectUse.printed_share counts it. None: unknown, the print is
        charged by its last progress. Printers the G-code check reads need none: the hub reads their file itself."""
        return None

    async def skip_objects(self, ids: list[str]) -> None:
        """Leaves objects of the running print out (ids of state.objects, checked by the hub)."""
        raise NotSupported(tr("This printer cannot skip objects."))

    async def calibrate(self, kind: str, target: str, plate: str = "") -> None:
        """Starts a calibration of state.calibrations (ADR 0004; checked by the hub) and returns once the printer took
        it, without waiting for its end. Progress and outcome go to state.calibration and state.calibration_result.
        For a multi routine target holds the chosen ids joined with ","; plate is only passed for a routine with plates."""
        raise NotSupported(tr("AMPI cannot start a calibration on this printer."))

    async def apply_calibration(self) -> None:
        """Keeps the last calibration result on the printer (state.calibration_result with applyable), or
        PrinterError when there is nothing to keep."""
        raise NotSupported(tr("AMPI cannot start a calibration on this printer."))

    async def answer_prompt(self, prompt_id: str, answer) -> None:
        """Answers the question of state.prompt (ADR 0005; checked by the hub with check_prompt_answer): "ok",
        "cancel", a choice index, a number or a text."""
        raise NotSupported(tr("AMPI cannot answer this printer's questions."))

    async def list_macros(self) -> list[dict]:
        """The macros the printer offers, [{"id", "label"}] (drivers with state.can_run_macros)."""
        raise NotSupported(tr("AMPI cannot run macros on this printer."))

    async def run_macro(self, macro_id: str) -> None:
        """Starts one macro of list_macros (checked by the hub)."""
        raise NotSupported(tr("AMPI cannot run macros on this printer."))

    async def set_z_offset(self, offset: float) -> None:
        """Sets the Z offset in mm (checked by the hub with check_z_offset; drivers that report state.z_offset)."""
        raise NotSupported(tr("AMPI cannot set the Z offset of this printer."))

    async def set_auto_off(self, on: bool, minutes: int) -> None:
        """The printer switches itself off this many minutes after a print (drivers that report state.auto_off)."""
        raise NotSupported(tr("This printer cannot switch itself off after a print."))

    def slot_options(self) -> dict | None:
        """Materials and colours the printer accepts for a slot (drivers with state.can_set_slots), else None."""
        return None

    def slot_suggestion(self, material: str, color: str) -> tuple[str, str]:
        """A spool's material and colour as the printer can store them ("" where nothing fits for sure)."""
        return "", ""

    def check_slot(self, slot: str, material: str, color: str) -> tuple[str, str, str, str]:
        """(slot label, material, colour, colour name) the printer accepts, or PrinterError."""
        raise NotSupported(tr("AMPI cannot write the filament of a slot to this printer."))

    async def set_slot(self, slot: str, material: str, color: str) -> None:
        """Writes material and colour of a slot to the printer (values from check_slot)."""
        raise NotSupported(tr("AMPI cannot write the filament of a slot to this printer."))

    def upload_path(self, filename: str) -> str:
        """Where upload() stores a file, as list_storage names it; "" when AMPI cannot manage that storage."""
        return ""

    def cache_folder(self) -> str:
        """The folder of storage_folders() where the printer keeps files sent to it (age limit); "" = none."""
        return ""

    def storage_folders(self) -> list[tuple[str, str]]:
        """Folders of the printer's storage AMPI lists and may delete in, as (path, label); drivers with
        state.can_manage_storage. Never system folders, never their subfolders."""
        return []

    async def list_storage(self, folders: list[str] | None = None) -> list[dict]:
        """The files in storage_folders() (or the given ones of them): [{"path", "label", "files": [{name, path,
        size (bytes), modified (epoch seconds or None)}]}], without folders this printer does not have."""
        raise NotSupported(tr("AMPI cannot manage the storage of this printer."))

    async def delete_storage(self, paths: list[str]) -> list[str]:
        """Deletes files (paths as list_storage gave them); returns those deleted. Checked by the hub first."""
        raise NotSupported(tr("AMPI cannot manage the storage of this printer."))

    async def read_storage(self, path: str) -> AsyncIterator:
        """One file of storage_folders() for a download (path as list_storage gave it), as an async generator: first
        its size in bytes (None if unknown), then its content in blocks."""
        raise NotSupported(tr("AMPI cannot manage the storage of this printer."))
        yield b""                              # an async generator, like the drivers' own

    async def thumbnail(self, filename: str = "") -> tuple[bytes, str] | None:
        """Preview image of a file on the printer, or of the running print without a name (state.can_thumbnail)."""
        return None

    async def download(self, filename: str) -> bytes:
        raise NotSupported(tr("Files cannot be downloaded from this printer. Please upload the file."))

    async def snapshot(self) -> tuple[bytes, str] | None:
        return None

    def camera_info(self) -> dict:
        """For the report: how the driver reaches the camera, if it says more than state.camera."""
        return {}

    async def frames(self, fps: float) -> AsyncIterator[tuple[bytes, str]]:
        """Camera images one after another for the live view, at most fps a second (state.camera). By default
        snapshot() in a loop; a driver whose camera sends a stream reads it over one connection instead."""
        async for frame in poll_frames(self.snapshot, fps):
            yield frame

    async def keep_heaters_on(self, seconds: float) -> None:
        """A preheat needs the heaters this long. Only printers that switch idle heaters off act on it."""

    async def end_heat_hold(self) -> None:
        """The preheat is over: undo what keep_heaters_on changed."""


MAX_FRAME = 4_000_000


def first_jpeg(data: bytes) -> bytes | None:
    """The first complete JPEG in an MJPEG stream (multipart parts between SOI and EOI markers)."""
    start = data.find(b"\xff\xd8")
    if start < 0:
        return None
    end = data.find(b"\xff\xd9", start + 2)
    return data[start:end + 2] if end >= 0 else None


def split_jpegs(buffer: bytes) -> tuple[list[bytes], bytes]:
    """The complete JPEG images in a piece of an MJPEG stream, and the rest that still waits for its end."""
    frames = []
    while True:
        start = buffer.find(b"\xff\xd8")
        if start < 0:                       # keep a lone 0xFF: the start marker may continue in the next piece
            return frames, buffer[-1:] if buffer.endswith(b"\xff") else b""
        end = buffer.find(b"\xff\xd9", start + 2)
        if end < 0:
            rest = buffer[start:]
            return frames, rest if len(rest) <= MAX_FRAME else b""
        frames.append(buffer[start:end + 2])
        buffer = buffer[end + 2:]


FRAME_RETRY_S = 2.0       # no image: ask again after this long


async def poll_frames(fetch: Callable, fps: float, seen: bytes | None = None) -> AsyncIterator[tuple[bytes, str]]:
    """Live images from a function that fetches one image: at most fps a second, the same image only once
    (a camera that writes a file more slowly than it is read). seen: an image the caller already sent."""
    interval = 1 / max(0.2, fps)
    last = seen
    if seen is not None:
        await asyncio.sleep(interval)
    while True:
        started = time.monotonic()
        try:
            shot = await fetch()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug("Camera image failed: %s", exc)
            shot = None
        if not shot:
            await asyncio.sleep(FRAME_RETRY_S)
            continue
        if shot[0] != last:
            last = shot[0]
            yield shot
        await asyncio.sleep(max(0.0, interval - (time.monotonic() - started)))


async def url_frames(session: aiohttp.ClientSession, url: str, fps: float, **kwargs) -> AsyncIterator[tuple[bytes, str]]:
    """Live images from a camera address: an MJPEG stream is read over one connection (images beyond fps are
    dropped), a snapshot address is fetched again and again. Ends when the camera closes the stream."""
    interval = 1 / max(0.2, fps)
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=20)
    first = None
    async with session.get(url, timeout=timeout, **kwargs) as resp:
        if resp.status != 200:
            raise PrinterError(tr("The camera answered with status {status}.", status=resp.status))
        kind = resp.headers.get("Content-Type", "")
        if kind.startswith("image/"):
            first = await resp.read()
            yield first, kind.split(";")[0]
        else:
            buffer, sent = b"", 0.0
            async for chunk in resp.content.iter_any():
                frames, buffer = split_jpegs(buffer + chunk)
                if frames and time.monotonic() - sent >= interval:
                    sent = time.monotonic()
                    yield frames[-1], "image/jpeg"
    if first is not None:                  # a snapshot address: fetch it again and again
        async def one() -> tuple[bytes, str] | None:
            return await fetch_snapshot(session, url, timeout=aiohttp.ClientTimeout(total=10), **kwargs)
        async for frame in poll_frames(one, fps, seen=first):
            yield frame


async def fetch_snapshot(session: aiohttp.ClientSession, url: str, **kwargs) -> tuple[bytes, str] | None:
    """One camera image from a snapshot URL or from the first frame of an MJPEG stream."""
    async with session.get(url, **kwargs) as resp:
        if resp.status != 200:
            return None
        kind = resp.headers.get("Content-Type", "")
        if kind.startswith("image/"):
            return await resp.read(), kind
        buffer = b""
        async for chunk in resp.content.iter_any():
            buffer += chunk
            frame = first_jpeg(buffer)
            if frame:
                return frame, "image/jpeg"
            if len(buffer) > MAX_FRAME:
                break
    return None


TEMP_MAX = {"nozzle": 350.0, "bed": 130.0, "chamber": 80.0}


def check_target(state: PrinterState, heater_id: str, target: float):
    heater = state.find_heater(heater_id)
    if heater is None or not heater.settable:
        raise PrinterError(tr("Unknown or non-adjustable heater: {heater}", heater=heater_id))
    target = float(target)
    limit = min(TEMP_MAX.get(heater.kind, 300.0), heater.max_temp or float("inf"))
    if not 0 <= target <= limit:
        raise PrinterError(tr("Target temperature {target:.0f} °C is outside 0–{limit:.0f} °C.",
                              target=target, limit=limit))
    return heater, target


JOG_AXES = ("x", "y", "z")
MAX_JOG_MM = 50.0
MAX_EXTRUDE_MM = 50.0
MIN_EXTRUDE_TEMP = 170.0      # Klipper's default min_extrude_temp; Bambu firmware uses a similar limit


def check_jog(axis: str, distance: float) -> tuple[str, float]:
    axis = str(axis or "").strip().lower()
    if axis not in JOG_AXES:
        raise PrinterError(tr("Unknown axis: {axis}", axis=axis))
    distance = float(distance)
    if distance == 0 or abs(distance) > MAX_JOG_MM:
        raise PrinterError(tr("A single move must be between 0.1 and {limit:.0f} mm.", limit=MAX_JOG_MM))
    return axis, round(distance, 2)


def extrude_heater(state: PrinterState, heater_id: str = ""):
    """The nozzle to extrude with: the given one, else the active head, else the only nozzle."""
    nozzles = state.heaters_of("nozzle")
    if heater_id:
        heater = state.find_heater(heater_id)
        if heater is None or heater.kind != "nozzle":
            raise PrinterError(tr("Unknown or non-adjustable heater: {heater}", heater=heater_id))
        return heater
    active = next((h for h in nozzles if h.label == state.active_tool), None)
    if active or nozzles:
        return active or nozzles[0]
    raise PrinterError(tr("This printer reports no nozzle."))


def check_extrude(state: PrinterState, heater_id: str, length: float):
    heater = extrude_heater(state, heater_id)
    length = float(length)
    if length == 0 or abs(length) > MAX_EXTRUDE_MM:
        raise PrinterError(tr("Extrude between 1 and {limit:.0f} mm at a time.", limit=MAX_EXTRUDE_MM))
    if heater.actual is None or heater.actual < MIN_EXTRUDE_TEMP:
        raise PrinterError(tr("{heater} is at {temp} – heat it to at least {limit:.0f} °C before extruding.",
                              heater=heater.label, limit=MIN_EXTRUDE_TEMP,
                              temp="?" if heater.actual is None else f"{heater.actual:.0f} °C"))
    return heater, round(length, 1)


MAX_Z_OFFSET = 1.0       # mm either way: plenty for a first layer, far from driving the nozzle into the bed
MAX_Z_STEP = 0.2         # mm per change, measured from the offset the printer reports


def _finite(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if not math.isfinite(number):            # json.loads accepts NaN and Infinity, which slip past every limit
        raise PrinterError(tr("That is not a number: {value}", value=value))
    return number


def check_z_offset(state: PrinterState, offset) -> float:
    """The new Z offset (mm), or PrinterError. Only small steps away from what the printer reports now."""
    if state.z_offset is None or not state.online:
        raise PrinterError(tr("{name} reports no Z offset right now.", name=state.name))
    offset = round(_finite(offset), 3)
    if abs(offset) > MAX_Z_OFFSET:
        raise PrinterError(tr("The Z offset must stay between −{limit} and +{limit} mm.", limit=f"{MAX_Z_OFFSET:g}"))
    if abs(offset - state.z_offset) > MAX_Z_STEP + 1e-9:
        raise PrinterError(tr("Change the Z offset by at most {step} mm at a time (it is {now} mm now).",
                              step=f"{MAX_Z_STEP:g}", now=f"{state.z_offset:+.2f}"))
    return offset


AUTO_OFF_MINUTES = (1, 240)


def check_auto_off(on, minutes) -> tuple[bool, int]:
    on = on is True or str(on).lower() in ("true", "1", "on")
    if not on:
        return False, 0
    value = _finite(minutes)
    if value != int(value) or not AUTO_OFF_MINUTES[0] <= value <= AUTO_OFF_MINUTES[1]:
        raise PrinterError(tr("Switch off after {low} to {high} whole minutes.", low=AUTO_OFF_MINUTES[0],
                              high=AUTO_OFF_MINUTES[1]))
    return True, int(value)


def check_level(level) -> int:
    try:
        level = int(level)
    except (TypeError, ValueError):
        level = 0
    if level not in SPEED_MODES:
        raise PrinterError(tr("Unknown speed mode: {level}", level=level))
    return level


def check_speed(state: PrinterState, fan_id: str, speed: float):
    fan = state.find_fan(fan_id)
    if fan is None or not fan.settable:
        raise PrinterError(tr("Unknown or non-adjustable fan: {fan}", fan=fan_id))
    speed = float(speed)
    if speed > 1.0:          # tolerate percentages
        speed = speed / 100.0
    if not 0 <= speed <= 1:
        raise PrinterError(tr("Fan speed must be between 0 and 100 %."))
    return fan, speed


CALIBRATION_READY = ("standby", "complete", "cancelled")   # a calibration starts only from these (ADR 0004)


BUILD_PLATES = [
    ("textured_pei", N_("Textured PEI Plate")),
    ("cool", N_("Cool Plate")),
    ("engineering", N_("Engineering Plate")),
    ("high_temp", N_("High Temp Plate")),
    ("supertack", N_("Cool Plate (SuperTack)")),
]


def build_plates() -> list[dict]:
    """The build plates to choose from for a calibration, [{"id", "label"}] in the active language."""
    return [{"id": plate_id, "label": tr_marked(label)} for plate_id, label in BUILD_PLATES]


def plate_label(plate_id: str) -> str:
    """The name of a build plate in the active language (the id itself when unknown)."""
    for pid, label in BUILD_PLATES:
        if pid == plate_id:
            return tr_marked(label)
    return str(plate_id or "")


def calibration_plate(calibration: Calibration, plate=None) -> str:
    """The build plate a calibration needs: the chosen one, else its default. "" for a routine without plates.

    Refuses a plate that is not offered, and a missing one when the routine has no default."""
    if not calibration.plates:
        return ""
    chosen = str(plate or "")
    if not chosen:
        chosen = str(calibration.plate_default or "")
    labels = ", ".join(str(p.get("label") or p.get("id")) for p in calibration.plates)
    if not chosen:
        raise PrinterError(tr("Choose a build plate: {plates}", plates=labels))
    if chosen not in {str(p.get("id")) for p in calibration.plates}:
        raise PrinterError(tr("Unknown build plate: {plate}. Choose one of: {plates}", plate=chosen, plates=labels))
    return chosen


def calibration_rows_value(rows: list[dict]) -> str:
    """The value of a run on several targets: each row's "<target>: <value>", failed ones "<target>: failed"."""
    return " · ".join(f"{r.get('target_label') or r.get('target')}: "
                      + (str(r.get("value") or tr("done")) if r.get("ok") else tr("failed")) for r in rows)


def calibration_label(kind: str, fallback: str = "") -> str:
    """The name of a kind of calibration in the active language."""
    label = CALIBRATION_LABELS.get(kind)
    return tr_marked(label) if label else (fallback or kind)


def check_calibration(state: PrinterState, kind, target, plate_clear, plate=None) -> tuple[Calibration, dict | list | None]:
    """The routine and target a calibration request names, checked against what the printer offers now.

    The printer must be ready (not printing, paused, busy or offline), run no calibration and no preheat; a routine
    that uses the build plate also needs plate_clear set to True by the person who starts it."""
    name = state.name
    if not state.online or state.status not in CALIBRATION_READY:
        raise PrinterError(tr("{name}: a calibration can only start while the printer is ready.", name=name))
    if state.calibration:
        raise PrinterError(tr("{name}: a calibration is running already.", name=name))
    if state.preheat:
        raise PrinterError(tr("{name}: preheating is running; stop it before calibrating.", name=name))
    calibration = next((c for c in state.calibrations if c.kind == str(kind or "")), None)
    if calibration is None:
        offered = ", ".join(calibration_label(c.kind, c.label) for c in state.calibrations if c.available)
        raise PrinterError(tr("{name} offers no such calibration. Offered: {offered}", name=name,
                              offered=offered or tr("none")))
    if not calibration.available:
        raise PrinterError(f"{name}: {calibration.note or tr('This calibration is not available on this printer.')}")
    chosen = None
    if calibration.multi and not calibration.targets:      # several targets, but none to choose now: never a run
        raise PrinterError(tr("{name}: this calibration has no target right now.", name=name))
    if calibration.targets:
        labels = ", ".join(str(t.get("label") or t.get("id")) for t in calibration.targets)
        ids = {str(t.get("id")) for t in calibration.targets}
        if calibration.multi:
            if target is None:
                wanted: list[str] = []
            elif isinstance(target, (list, tuple)):
                wanted = [str(t) for t in target if str(t) != ""]
            elif isinstance(target, str):
                wanted = [t.strip() for t in target.split(",") if t.strip() != ""]
            else:
                wanted = [str(target)]
            if not wanted:
                raise PrinterError(tr("{name}: choose at least one of: {targets}", name=name, targets=labels))
            if len(wanted) != len(set(wanted)):
                raise PrinterError(tr("{name}: choose each target only once: {targets}", name=name, targets=labels))
            if any(w not in ids for w in wanted):
                raise PrinterError(tr("{name}: choose one or more of: {targets}", name=name, targets=labels))
            chosen = [t for t in calibration.targets if str(t.get("id")) in set(wanted)]
        else:
            if isinstance(target, (list, tuple)) or (isinstance(target, str) and "," in target):
                raise PrinterError(tr("{name}: choose one of: {targets}", name=name, targets=labels))
            chosen = next((t for t in calibration.targets if str(t.get("id")) == str(target if target is not None else "")),
                          None)
            if chosen is None:
                raise PrinterError(tr("{name}: choose one of: {targets}", name=name, targets=labels))
    if calibration.plates:
        calibration_plate(calibration, plate)
    if calibration.clear_plate and plate_clear is not True:
        raise PrinterError(tr("{name}: confirm first that the build plate is clear and empty.", name=name))
    return calibration, chosen


PROMPT_KINDS = ("info", "ok", "ok_cancel", "choice", "int", "float", "text")
MAX_PROMPT_TEXT = 200


def check_prompt_answer(state: PrinterState, prompt_id, answer):
    """The answer to the question the printer shows now (state.prompt, ADR 0005), as the driver sends it: "ok",
    "cancel", a choice index (int), a number or a text. A different prompt_id means the question changed meanwhile."""
    name = state.name
    prompt = state.prompt
    if not isinstance(prompt, dict) or str(prompt.get("id")) != str(prompt_id if prompt_id is not None else ""):
        raise PrinterError(tr("{name}: the printer no longer asks this question.", name=name))
    kind = prompt.get("kind")
    if answer == "cancel":
        if kind == "ok_cancel" or prompt.get("cancel"):
            return "cancel"
        raise PrinterError(tr("{name}: this question cannot be cancelled.", name=name))
    if kind in ("info", "ok", "ok_cancel"):
        if answer == "ok":
            return "ok"
    elif kind == "choice":
        choices = prompt.get("choices") or []
        if isinstance(answer, int) and not isinstance(answer, bool) and 0 <= answer < len(choices):
            return answer
    elif kind in ("int", "float"):
        try:
            value = float(answer)
        except (TypeError, ValueError):
            value = None
        if value is not None and math.isfinite(value) and (kind == "float" or value.is_integer()):
            low, high = prompt.get("min"), prompt.get("max")
            if (low is None or value >= low) and (high is None or value <= high):
                return int(value) if kind == "int" else value
            raise PrinterError(tr("{name}: the answer must lie between {low} and {high}.", name=name,
                                  low="–" if low is None else f"{low:g}", high="–" if high is None else f"{high:g}"))
    elif kind == "text":
        if isinstance(answer, str) and not any(ord(c) < 32 for c in answer):
            low, high = prompt.get("min"), prompt.get("max")
            high = MAX_PROMPT_TEXT if high is None else min(int(high), MAX_PROMPT_TEXT)
            if (low is None or len(answer) >= low) and len(answer) <= high:
                return answer
    raise PrinterError(tr("{name}: that is no answer to this question.", name=name))
