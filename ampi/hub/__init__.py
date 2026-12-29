"""Central hub: manages printers, events, announcements, the AI and the connected browsers."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import logging
import re
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import AsyncIterator

from .. import backup, camera_advisor, costs, fixes, gcode_check, i18n, local_camera, openai_oauth, plugin_process, plugins, policy
from ..assistant import Assistant
from ..calibrations import CalibrationLog
from ..camera import CameraFeeds
from ..colorimetry import ColourCatalogue
from ..config import MAX_LOCK_REASON, Config
from ..db import Database
from ..gcode_check import HEAD_KINDS, analyze, summary_for_ai
from ..i18n import N_, tr, tr_marked
from ..lightshow import LightShow
from ..model import ACTIVE, SPEED_MODES, PrinterState, PrintObject, can_heat
from ..monitor import PRINTER_ACTIONS, Event, Monitor, short_name
from ..object_use import ObjectUse
from ..preheat import Preheater, make_plan
from ..printers import (NotSupported, PrinterDriver, PrinterError, bambu_hms, create_driver, driver_class,
                       unavailable_reason)
from ..printer_files import (CHECK_EVERY_S, FIRST_CHECK_S, SANE_TIME, UploadLog, file_list, normalize_settings,
                            same_print, size_text)
from ..printqueue import PrintQueue, check_copies, clean_reference
from ..setup_jobs import Installer
from ..printers.base import (CALIBRATION_READY, EmergencyStopResult, calibration_label, calibration_plate,
                            check_auto_off, check_calibration, check_extrude, check_jog, check_level,
                            check_prompt_answer, check_z_offset, plate_label)

MOTION_ACTIONS = ("jog", "home", "extrude")
# An object id goes into a G-code line (Klipper: EXCLUDE_OBJECT NAME=…): nothing in it may end the name or add a command
UNSAFE_OBJECT_ID = re.compile(r"[\s;#\"'\\]")
QUIET_ACTIONS = ("jog", "extrude", "set_light", "set_z_offset")
from ..records import JobLog, Maintenance
from ..speech import sprechtext
from ..spoolman_db import Catalog
from ..spool_watch import SpoolWatch
from ..spools import SpoolStore, spool_material
from ..updater import Updater
from ..voice import synthesize
from ..vision import Vision
from ..watch import ProcessWatch
from ..webhooks import Webhooks
from ..webpush import WebPush

log = logging.getLogger(__name__)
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


class Hub:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        # Sign in with ChatGPT: the saved accounts live next to the configuration, in auth/chatgpt/
        openai_oauth.configure(data_dir / "auth" / "chatgpt")
        self.chatgpt_login: dict | None = None   # the one sign-in attempt the settings page is waiting for
        self.config = Config(data_dir / "config.json")
        self.config.listeners.append(self._config_written)
        i18n.set_language(self.config.get("general", "language"))
        self.drivers: dict[str, PrinterDriver] = {}
        self.states: dict[str, PrinterState] = {}
        self._block_reasons: dict[str, str] = {}    # why each driver is an unavailable one, "" for a real driver
        self._block_classes: dict[str, type | None] = {}    # the class each driver was made from, if any
        self.monitor = Monitor()
        self.db = Database(data_dir / "ampi.db")
        self.db.import_jsonl(data_dir / "events.jsonl", data_dir / "jobs.jsonl")     # files of earlier versions
        self.db.prune_events()
        self.events: deque[dict] = deque(self.db.recent_events(200), maxlen=200)
        self.jobs = JobLog(self.db)
        self.calibrations = CalibrationLog(self.db)     # every calibration result, kept across restarts
        self.spools = SpoolStore(self.db)
        self.spool_watch = SpoolWatch(self)             # RFID spools into the library, which spool after a swap
        self.lightshow = LightShow(self)                # the easter egg: lights of idle printers in a show
        self.queue = PrintQueue(self.db, data_dir / "queue")
        self.plates: dict[str, bool] = {}               # print queue: plate confirmed clear since the last print
        self._dispatching: set[str] = set()
        self.uploads = UploadLog(self.db)              # files AMPI sent, deleted after their print if wanted
        self._storage_checked: dict[str, float] = {}   # last look for old cache files, by printer
        self.catalog = Catalog(data_dir)              # SpoolmanDB, downloaded on request
        self.colours = ColourCatalogue(data_dir)      # the user's own colour catalogue (AMPI ships none)
        self._print_slots: dict[str, set[str]] = {}     # slots loaded while a print ran (single nozzle)
        # Objects the running print left out → the layer at which AMPI first saw each skipped (None: unknown)
        self._skips: dict[str, dict[str, int | None]] = {}
        # The last progress of the running print: the drivers report none once a print is cancelled; a cancelled print
        # whose file does not tell what each layer took is charged by it
        self._progress: dict[str, float] = {}
        # The file AMPI last started on a printer with a map table → the head (0-based) of each filament (Snapmaker
        # U1): its spools are charged by these, not by filament n → head n
        self._start_heads: dict[str, tuple[str, dict[int, int]]] = {}
        self._ending: set[str] = set()                   # printers whose job end event is on its way
        self.webhooks = Webhooks(self)
        self.push = WebPush(self)               # notifications on phones and desktops (ADR 0006)
        self.vision = Vision(self)
        self.watch = ProcessWatch(self)
        self.cameras = CameraFeeds(self)               # live camera feeds, one connection per watched camera
        self.preheater = Preheater(self)
        self.updater = Updater(self)
        self.maintenance = Maintenance(data_dir / "maintenance.json")
        self.assistant = Assistant(self)
        self.setup_jobs = Installer(self.broadcast)    # what the setup assistant installs, one job at a time
        self.pending: dict[str, PendingAction] = {}
        self.setting_undo: dict[str, dict] = {}   # settings the assistant changed, undoable for UNDO_S
        self.chat_log: deque[dict] = deque(maxlen=40)
        self.clients: dict = {}       # WebSocket → access level of its page ("full" or "read")
        self.audio: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
        self._dirty: set[str] = set()
        self._tasks: list[asyncio.Task] = []
        self._tts_lock = asyncio.Lock()
        self._reload_lock = asyncio.Lock()     # settings, plugin switches and rescans reload the printers
        self._chat_lock = asyncio.Lock()
        self._checks: OrderedDict[str, dict] = OrderedDict()   # G-code check results by file and printer state
        # What a checked file prints besides its parts (supports, a prime tower), by printer and file name: the image
        # check of the print tells the model, so tree supports are not taken for spaghetti
        self._print_context: OrderedDict[tuple[str, str], dict] = OrderedDict()
        self._stop_epoch = 0          # counts emergency stops: a print being sent while one happens does not start

    # --- Lifecycle ----------------------------------------------------
    async def start(self) -> None:
        plugin_process.HOSTS.configure(data_dir=self.data_dir, hub=self)
        self._discover_plugins()
        await self.reload_printers()
        self._tasks.append(asyncio.create_task(self._ticker(), name="ampi-ticker"))

    async def stop(self) -> None:
        self.cancel_chatgpt_login()             # the callback listener of a pending sign-in closes with AMPI
        if self.setup_jobs.task is not None:    # an installer AMPI started ends with it
            self.setup_jobs.task.cancel()
        try:                                    # a running light show sets the lights back while the drivers still run
            await asyncio.wait_for(self.lightshow.stop(), 3)
        except Exception:
            log.debug("light show: not stopped in time", exc_info=True)
        for task in self._tasks:
            task.cancel()
        await self.cameras.stop()               # the feeds use the drivers, so they end before them
        for driver in list(self.drivers.values()):
            await driver.stop()
        self.drivers.clear()
        await local_camera.stop_all()           # the capture programs of cameras on this computer
        await plugin_process.HOSTS.stop_all()       # building blocks in their own process end with AMPI

    async def reload_printers(self) -> None:
        """Brings the drivers in line with the settings. One reload at a time: the loops below wait for drivers
        to stop, and a second reload in between would find printers gone that its own list still holds."""
        async with self._reload_lock:
            await self._reload_printers()
            await self.cameras.restart()        # a replaced driver: its live camera connects again, viewers stay

    async def _reload_printers(self) -> None:
        plugins.REGISTRY.configure(self.config.get("plugins"))    # which printer types exist right now
        bambu_hms.TEXTS.configure(self.data_dir / "hms", self.config.get("bambu", "hms_texts", default=True))
        wanted = {p["id"]: p for p in self.config.get("printers") if p.get("enabled", True)}
        for pid in list(self.drivers):
            pcfg = wanted.get(pid)
            # the driver also goes when its building block appeared, vanished or changed: the reason must update
            reason = "" if pcfg is None else unavailable_reason(pcfg)
            # and when its block was found anew or moved between processes (a block in its own process: a new class)
            if (pcfg is None or self.drivers[pid].cfg != pcfg or self._block_reasons.get(pid) != reason
                    or self._block_classes.get(pid) is not driver_class(pcfg)):
                await self.drivers.pop(pid).stop()
                self.states.pop(pid, None)
                self.monitor.forget(pid)
                self._block_reasons.pop(pid, None)
                self._block_classes.pop(pid, None)
        for pid, pcfg in wanted.items():
            if pid not in self.drivers:
                driver = create_driver(copy.deepcopy(pcfg), self._on_state)
                self.drivers[pid] = driver
                self.states[pid] = driver.state
                self._block_reasons[pid] = unavailable_reason(pcfg)
                self._block_classes[pid] = driver_class(pcfg)
                await driver.start()
        for pid, state in self.states.items():
            info = camera_advisor.reference_info(self.data_dir, pid)
            if info and isinstance(info.get("saved_at"), (int, float)):
                state.camera_reference_at = float(info["saved_at"])
        await self.broadcast({"type": "printers", "states": [s.to_dict() for s in self.states.values()]})

    async def _ticker(self) -> None:
        last_maintenance = last_probe = 0.0
        while True:
            await asyncio.sleep(5)
            try:
                if time.time() - last_probe > AI_PROBE_S:
                    last_probe = time.time()
                    asyncio.get_running_loop().create_task(self.probe_ai())
                for state in list(self.states.values()):
                    self._evaluate(state)
                now = time.time()
                self.vision.tick(now)
                self.watch.tick(now)
                self.spool_watch.tick(now)
                await self.preheater.tick(now)
                if self.updater.due(now):
                    asyncio.get_running_loop().create_task(self.updater.check())
                for pid, pending in list(self.pending.items()):
                    if now > pending.expires:
                        self.pending.pop(pid, None)
                        await self._send_pending()
                await self._queue_tick(now)
                self._storage_tick(now)
                if now - last_maintenance > 60:
                    last_maintenance = now
                    for state in list(self.states.values()):
                        for item in self.maintenance.newly_due(state.id, now):
                            text = tr("{name}: Maintenance due – {item}.", name=state.name, item=item["label"])
                            await self.handle_event(Event(state.id, state.name, "maintenance_due", "info", text), state)
            except Exception:
                log.exception("Error in the monitoring loop")

    # --- States -------------------------------------------------------
    def _on_state(self, state: PrinterState) -> None:
        self.states[state.id] = state
        state.locked = self.lock_of(state.id)
        if self.spool_watch.observe(state):        # a spool came, went or moved: every printer shows the library anew
            self.spools_changed()                  # (which runs this method again for every printer, this one too)
            return
        for filament in state.filaments:           # the spool from the filament library, if one is assigned
            filament.spool = self.spools.summary(state.id, filament.slot)
        # A new calibration result is written with the filament it measured (after the spools above are set)
        state.calibration_saved = self.calibrations.observe(state)
        if state.status == "printing":
            loaded = {f.slot for f in state.filaments if f.loaded}
            if loaded:
                self._print_slots.setdefault(state.id, set()).update(loaded)
        if state.status in ACTIVE:              # a spool put in during the print counts for its slot
            self.jobs.note_spools(state.id, self.spools.assigned(state.id))
            self._note_skips(state)
            if state.progress is not None:
                self._progress[state.id] = state.progress
        self._evaluate(state)
        if state.id not in self._dirty:
            self._dirty.add(state.id)
            asyncio.get_running_loop().call_later(0.4, self._flush_state, state.id)

    def _note_skips(self, state: PrinterState) -> None:
        """Keeps the layer at which each skipped object was first seen skipped: what it would have used after that
        layer is not charged when the print ends. A layer the printer did not report yet is filled in by a later
        report – later means less is taken off, never more."""
        skips = self._skips.get(state.id)
        for obj in state.objects:
            if obj.skipped and (skips is None or skips.get(obj.id) is None):
                skips = self._skips.setdefault(state.id, {})
                skips[obj.id] = state.layer

    def _flush_state(self, printer_id: str) -> None:
        self._dirty.discard(printer_id)
        state = self.states.get(printer_id)
        if state is not None:
            # The job the browser sends back with a skip, so it never hits the next print
            state.job = (self.jobs.current(printer_id) or {}).get("uid", "")
            state.plate_clear = self.plates.get(printer_id, False)
            state.queued = self.queue.open_count(printer_id)
            state.watch = self.vision.card(printer_id)
            state.print_hours = None if state.totals else self.print_hours(printer_id)   # its own counter first
            asyncio.get_running_loop().create_task(self.broadcast({"type": "state", "printer": state.to_dict()}))

    def print_hours(self, printer_id: str) -> dict | None:
        """The entered hours before AMPI plus the hours AMPI recorded, for a printer with hours entered in the
        settings (only types without their own counter keep the field, see config.print_hours_before)."""
        cfg = next((p for p in self.config.get("printers") or [] if p.get("id") == printer_id), None)
        entered = float((cfg or {}).get("print_hours_before") or 0.0)
        if entered <= 0:
            return None
        return {"entered_h": round(entered, 1), "recorded_h": round(self.maintenance.print_hours(printer_id), 1)}

    async def probe_ai(self) -> None:
        """Checks that the AI answers; if that changed, the browsers show or hide what needs it."""
        try:
            changed = await self.assistant.probe()
        except Exception:
            log.exception("AI check failed")
            return
        if changed:
            await self.broadcast({"type": "client", "client": self.client_config()})
            for printer_id in list(self.states):
                self.refresh_state(printer_id)        # the AI watcher's line on the cards

    def refresh_state(self, printer_id: str) -> None:
        """Sends a printer's state again because something the hub adds to it changed (e.g. an image check)."""
        if printer_id in self.states and printer_id not in self._dirty:
            self._dirty.add(printer_id)
            asyncio.get_running_loop().call_later(0.4, self._flush_state, printer_id)

    def _evaluate(self, state: PrinterState) -> None:
        events = self.monitor.evaluate(state, self.config.get("rules"))
        if any(e.kind in END_EVENTS for e in events):
            self._ending.add(state.id)          # handled in a task: until then the job counts as ending
        elif not any(e.kind in JOB_EVENTS for e in events):
            events += self._catch_up(state)
        if events:
            snapshot = copy.deepcopy(state)
            for event in events:
                asyncio.get_running_loop().create_task(self.handle_event(event, snapshot))

    def _catch_up(self, state: PrinterState) -> list[Event]:
        """A job is still open although the printer is no longer printing and no end was seen (AMPI was restarted,
        or the printer restarted while it was out of reach): end it with what the printer shows now."""
        job = self.jobs.current(state.id)
        if (job is None or not state.online or state.id in self._ending
                or state.status in (*ACTIVE, "busy", "offline")):
            return []
        if state.status in CAUGHT_UP:
            kind, severity, text = CAUGHT_UP[state.status]
            self._ending.add(state.id)
            return [Event(state.id, state.name, kind, severity,
                          tr_marked(text, name=state.name, title=short_name(job["file"])), catch_up=True)]
        self.jobs.finish_unknown(state.id, time.time())     # ready again, outcome unknown: nothing is charged
        self._print_slots.pop(state.id, None)
        self._skips.pop(state.id, None)
        log.info("%s: the print %s ended while AMPI was not looking; result unknown.", state.name, job["file"])
        return []

    # --- Events -------------------------------------------------------
    async def handle_event(self, event: Event, state: PrinterState | None = None) -> None:
        # The job bookkeeping comes first, before anything waits (camera, automatic reaction): a print that starts
        # meanwhile must not be taken for the one that just ended
        job, slots, skipped, progress, heads, queued = None, set(), {}, None, None, None
        try:
            if state is not None and event.kind in JOB_EVENTS:
                job = self.jobs.on_event(event, state, self.spools.assigned(event.printer_id))
                slots = self._print_slots.pop(event.printer_id, set())     # loaded during the print that ended
                skipped = self._skips.pop(event.printer_id, {})            # and the objects it left out
                progress = self._progress.pop(event.printer_id, None)      # and how far it got
                if event.kind in END_EVENTS:
                    heads = self._started_heads(event.printer_id, job)     # and the heads AMPI started it on
        finally:
            if event.kind in END_EVENTS:
                self._ending.discard(event.printer_id)
        if not event.job:                        # which print it belongs to (the one that just ended, if any)
            current = job or self.jobs.current(event.printer_id)
            event.job = current["uid"] if current else ""
        if event.kind == "print_started":
            self.plates[event.printer_id] = False          # any print uses the plate, queued or not
            if event.job and state is not None:
                self.uploads.link(event.printer_id, event.job, state.filename)
            entry = self.queue.printing(event.printer_id)
            if entry is not None and not entry["job"] and event.job:
                entry = self.queue.note_job(entry["id"], event.job)
                event.queue = self._queue_info(entry, entry["done"] + 1)
        elif event.kind in END_EVENTS:
            if not event.queue:                                 # the end of a queued copy names its entry too
                entry = self.queue.printing(event.printer_id)
                if entry is not None and (not entry["job"] or not event.job or entry["job"] == event.job):
                    event.queue = self._queue_info(entry, entry["done"] + 1)
            # Counted before anything below waits (the announcement takes seconds): meanwhile the queue's tick would
            # see a ready printer without a job and stop the queue as if the copy had never shown up
            queued = self._queue_count(event)
        if event.kind in IMAGE_EVENTS and not event.image and not event.catch_up:    # no picture of the past
            event.image = await self.capture(event.printer_id)
        if event.action in PRINTER_ACTIONS:
            event.text = with_reaction(event.text, await self._auto_action(event))
        record = event.to_dict()
        self.events.append(record)
        self.db.add_event(record)
        self.webhooks.dispatch(record)
        self.push.dispatch(record)
        if job is not None:
            if job.get("duration_s"):
                self.maintenance.add_hours(event.printer_id, job["duration_s"] / 3600)
            if event.kind in ("print_finished", "print_cancelled"):
                finished = event.kind == "print_finished"
                share = 1.0 if finished else (state.progress if state.progress is not None else progress) or 0.0
                asyncio.get_running_loop().create_task(self._use_filament(
                    job, share, slots, skipped, None if finished else state.layer, heads))
        await self.broadcast({"type": "event", "event": record})
        if self.should_announce(event):
            await self.say(event.text, severity=event.severity)
        if event.kind == "print_finished" and event.job:
            asyncio.get_running_loop().create_task(self._delete_own_upload(event.printer_id, event.job))
        if event.kind in END_EVENTS:
            if queued is not None:              # what the end meant for the queue, after the end itself
                await self.handle_event(queued)
                self._queue_changed(event.printer_id)
            if not event.catch_up:              # the AI watcher's report on the print that just ended
                asyncio.get_running_loop().create_task(self._report(event, job, state))

    async def _report(self, event: Event, job: dict | None, state: PrinterState | None) -> None:
        try:
            await self.watch.report(event, job, state)
        except Exception:
            log.exception("Report on the print failed")

    async def _use_filament(self, job: dict, share: float, slots: set[str] = frozenset(),
                            skipped: dict[str, int | None] | None = None, end_layer: int | None = None,
                            heads: dict[int, int] | None = None) -> None:
        """After a print: takes what it used off the spools of this job – those that were loaded when it ran, not
        those in the slots now – and only once per job. What it used comes from the driver when it reports it (Bambu:
        the tray per filament and the grams from the print's file), else from the G-code analysis. slots: the slots
        seen loaded during the print (cross-checks Bambu's trays, picks the spool of a single-nozzle printer).
        skipped: the objects the print left out → the layer at which each was seen skipped; what they did not use
        after it is not charged (see object_use). end_layer: the last layer of a print that was cancelled: it is
        charged by what the file's layers up to there take (see printed_share), the share being the fallback where
        that is unknown – a progress counts the start sequence's time and is far ahead of the filament early on.
        heads: filament index → head (0-based) of a print AMPI started with a map table (Snapmaker U1)."""
        printer_id, filename = job["printer_id"], job["file"]
        state = self.states.get(printer_id)
        spools = {str(slot): sid for slot, sid in (job.get("spools") or {}).items()}
        if not filename or (share <= 0 and end_layer is None) or state is None or not spools:
            return
        try:
            driver = self.driver(printer_id)              # PrinterError when it was removed meanwhile
            usage = await driver.print_usage(filename)
        except Exception as exc:
            log.info("%s: filament use of %s unknown: %s", state.name, filename, exc)
            return
        used: dict[int, float] = {}
        left: dict[int, float] = {}               # filament index → share its skipped objects did not use
        printed: dict[int, float] = {}            # filament index → share a cancelled print used
        if usage is not None:
            if skipped:
                left = await self._left_out_reported(driver, state, filename, skipped, end_layer)
            if end_layer is not None:
                printed = await self._printed_reported(driver, state, filename, end_layer)
            tools = [t for t in usage if t.get("used_g") and t["used_g"] > 0]
            # Every filament's tray must be known and seen loaded during the print (a stale mapping fails that);
            # then each tray's spool is charged, and a tray without a library spool is simply left out
            if tools and all(t.get("slot") for t in tools) and (not slots or all(t["slot"] in slots for t in tools)):
                for t in tools:
                    if t["slot"] in spools:
                        sid = spools[t["slot"]]
                        used[sid] = used.get(sid, 0.0) + self._charged(t, share, left, printed)
            elif len(tools) == 1:
                candidates = slots & set(spools) if slots else set(spools)
                if len(candidates) == 1:
                    used = {spools[candidates.pop()]: self._charged(tools[0], share, left, printed)}
                else:
                    log.info("%s: %s: no single spool for its filament use, nothing charged", state.name, filename)
            elif tools:
                log.info("%s: %s: the trays of filaments %s are not known, nothing charged", state.name, filename,
                         [t.get("index", 0) + 1 for t in tools])
        else:
            try:
                # The file is read once more for its objects and layers: download it once
                data = await driver.download(filename) if skipped or end_layer is not None else None
                report = await (self.analyze_printer_file(printer_id, filename) if data is None
                                else self.analyze_printer_file(printer_id, filename, data))
            except Exception as exc:              # e.g. Bambu: the file cannot be downloaded
                log.info("%s: filament use of %s unknown: %s", state.name, filename, exc)
                return
            if data is not None:
                use = await self._file_use(state, data, filename)
                if use is not None and skipped:
                    left = self._log_left_out(state, filename, skipped, use.left_out(skipped, end_layer))
                if use is not None and end_layer is not None:
                    printed = self._log_printed(state, filename, end_layer, use.printed_share(end_layer))
            tools = [t for t in report.get("tools") or [] if t.get("used_g")]
            tool_slots = driver.tool_slots()
            if tool_slots:                        # a Klipper MMU: each tool prints from the gate or lane it is mapped to
                used = self._use_per_tool(tools, tool_slots, spools, share, left, printed)
                log.debug("%s: tools %s print from %s", state.name, [t["index"] for t in tools], tool_slots)
            elif state.kind in HEAD_KINDS and len(state.heaters_of("nozzle")) > 1:
                for t in tools:                   # head n prints tool n, unless the start mapped it to another head
                    head = str((heads or {}).get(int(t["index"]), t["index"]))
                    if head in spools:
                        sid = spools[head]
                        used[sid] = used.get(sid, 0.0) + self._charged(t, share, left, printed)
            elif len(tools) == 1:
                candidates = slots & set(spools) if slots else set(spools)
                if len(candidates) == 1:
                    used = {spools[candidates.pop()]: self._charged(tools[0], share, left, printed)}
        used = {sid: grams for sid, grams in used.items() if grams > 0}
        changed = self.spools.charge_job(job["uid"], used)
        if changed:
            texts = [tr("{spool}: {grams:.0f} g used, about {left:.0f} g left", spool=spool["name"],
                        grams=used[spool["id"]], left=spool["remaining"]) for spool in changed]
            if left:
                texts[-1] += " – " + tr("skipped objects not counted")
            self.spools_changed()
            await self.handle_event(Event(printer_id, state.name, "spool_used", "info",
                                          f"{state.name}: " + "; ".join(texts), job=job["uid"]))

    @staticmethod
    def _charged(tool: dict, share: float, left: dict[int, float], printed: dict[int, float] | None = None) -> float:
        """The grams of one filament to charge: its share of the print (of a cancelled print: what its layers up to
        the last one took, where the file tells, else the share), less what its skipped objects did not use."""
        index = int(tool.get("index") or 0)
        part = printed.get(index, share) if printed else share
        return tool["used_g"] * max(0.0, part - left.get(index, 0.0))

    async def _left_out_reported(self, driver: PrinterDriver, state: PrinterState, filename: str,
                                 skipped: dict[str, int | None], end_layer: int | None) -> dict[int, float]:
        """What the skipped objects did not use, from a driver that reports the grams itself (Bambu)."""
        try:
            found = await driver.skipped_share(filename, skipped, end_layer) or {}
            left = {int(index): min(1.0, max(0.0, float(part))) for index, part in found.items()}
        except Exception as exc:
            log.info("%s: %s: what the skipped objects did not use is unknown, they are charged: %s",
                     state.name, filename, exc)
            return {}
        return self._log_left_out(state, filename, skipped, left)

    async def _printed_reported(self, driver: PrinterDriver, state: PrinterState, filename: str,
                                end_layer: int) -> dict[int, float]:
        """What a cancelled print used up to its last layer, from a driver that reports the grams itself (Bambu)."""
        try:
            found = await driver.printed_share(filename, end_layer) or {}
            printed = {int(index): min(1.0, max(0.0, float(part))) for index, part in found.items()}
        except Exception as exc:
            log.info("%s: %s: what the layers up to %s took is unknown, charged by progress: %s",
                     state.name, filename, end_layer, exc)
            return {}
        return self._log_printed(state, filename, end_layer, printed)

    @staticmethod
    async def _file_use(state: PrinterState, data: bytes, filename: str) -> ObjectUse | None:
        """What each object and layer of the print's file takes (a second pass, only after a skip or a cancel)."""
        try:
            return await asyncio.to_thread(gcode_check.object_use, data, filename)
        except Exception as exc:
            log.info("%s: %s: the objects and layers of the file are unknown: %s", state.name, filename, exc)
            return None

    @staticmethod
    def _log_left_out(state: PrinterState, filename: str, skipped: dict[str, int | None],
                      left: dict[int, float]) -> dict[int, float]:
        log.info("%s: %s: objects %s skipped (from layer), share not used per filament %s", state.name, filename,
                 skipped, {index + 1: round(part, 3) for index, part in sorted(left.items())})
        return left

    @staticmethod
    def _log_printed(state: PrinterState, filename: str, end_layer: int,
                     printed: dict[int, float]) -> dict[int, float]:
        log.info("%s: %s: stopped at layer %s, share used per filament %s", state.name, filename, end_layer,
                 {index + 1: round(part, 3) for index, part in sorted(printed.items())})
        return printed

    @staticmethod
    def _use_per_tool(tools: list[dict], tool_slots: dict[int, str], spools: dict[str, int],
                      share: float, left: dict[int, float] | None = None,
                      printed: dict[int, float] | None = None) -> dict[int, float]:
        """Grams per spool where each slicer tool prints from the slot tool_slots maps it to (a Klipper MMU):
        {spool id: grams}, summed per spool because several tools can share one slot."""
        used: dict[int, float] = {}
        for t in tools:
            slot = tool_slots.get(int(t["index"]))
            if slot is None or str(slot) not in spools:
                continue
            sid = spools[str(slot)]
            used[sid] = used.get(sid, 0.0) + Hub._charged(t, share, left or {}, printed)
        return used

    def spools_changed(self) -> None:
        """The filament library changed: show it in every printer's state."""
        for state in list(self.states.values()):
            self._on_state(state)
        self.spool_watch.resolve()

    @property
    def image_dir(self) -> Path:
        return self.data_dir / "bilder"

    async def capture(self, printer_id: str) -> str:
        """Stores the current camera image so an event can be checked later."""
        driver = self.drivers.get(printer_id)
        if driver is None or not driver.state.camera:
            return ""
        try:
            result = await asyncio.wait_for(driver.snapshot(), 8)
        except Exception as exc:
            log.debug("No image for the event: %s", exc)
            return ""
        if not result or not result[0]:
            return ""
        return self.store_image(printer_id, *result)

    def store_image(self, printer_id: str, body: bytes, content_type: str) -> str:
        """Keeps a camera image under bilder/ (the newest MAX_IMAGES) and returns its file name."""
        name = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{printer_id}" + (".png" if "png" in content_type else ".jpg")
        self.image_dir.mkdir(parents=True, exist_ok=True)
        (self.image_dir / name).write_bytes(body)
        for old in sorted(self.image_dir.iterdir())[:-MAX_IMAGES]:
            old.unlink(missing_ok=True)
        return name

    async def _auto_action(self, event: Event) -> str:
        """The automatic reaction to an event: pause and heaters off. Both lower the risk, so the rules of policy.py
        never hold them back – not a lock, not old data; a pause only reaches the print it was meant for."""
        driver = self.drivers.get(event.printer_id)
        if driver is None:
            return ""
        done = []
        current = self.jobs.current(event.printer_id)
        try:
            if "pause" in event.action and event.job and current and current["uid"] != event.job:
                # e.g. an image check that took long: its print is over and another one runs now
                done.append(tr("No pause: a different print is running now."))
            elif "pause" in event.action and driver.state.status == "printing":
                await driver.pause()
                done.append(tr("I paused the print."))
        except Exception as exc:
            done.append(tr("The automatic reaction failed: {error}", error=exc))
        if "heaters_off" in event.action:
            if not can_heat(driver.state):
                done.append(tr("Heaters off skipped: AMPI cannot set this printer's heaters – switch them off "
                               "at the printer's display or at the power switch."))
                return " ".join(done)
            try:
                await driver.heaters_off()
                await self.preheater.stop(event.printer_id)
                done.append(tr("The heaters are switched off."))
            except NotSupported as exc:
                done.append(str(exc))
            except Exception as exc:
                done.append(tr("The automatic reaction failed: {error}", error=exc))
        return " ".join(done)

    def should_announce(self, event: Event) -> bool:
        announce = self.config.get("announce")
        if event.catch_up:                     # old news (it ended while AMPI was not running): only in the list
            return False
        if not announce.get("enabled") or not announce.get("events", {}).get(event.kind, False):
            return False
        quiet = announce.get("quiet_hours") or {}
        if in_quiet_hours(quiet):
            return event.severity == "critical" and quiet.get("allow_critical", True)
        return True

    async def say(self, text: str, severity: str = "info", kind: str = "announce") -> None:
        tts = self.config.get("tts")
        audio_url = None
        if tts.get("provider", "browser") != "browser":
            try:
                async with self._tts_lock:
                    result = await synthesize(tts, text)
                if result:
                    audio_id = uuid.uuid4().hex
                    self.audio[audio_id] = result
                    while len(self.audio) > 30:
                        self.audio.popitem(last=False)
                    audio_url = f"/api/audio/{audio_id}"
            except Exception as exc:
                log.warning("Speech output failed, the browser takes over: %s", exc)
        await self.broadcast({"type": "say", "text": sprechtext(text), "display": text, "audio": audio_url,
                              "severity": severity, "kind": kind})

    # --- Actions ------------------------------------------------------
    @property
    def materials(self) -> list[dict]:
        """Material profiles for preheating (Settings → Materials)."""
        return self.config.get("materials", "profiles", default=[]) or []

    def driver(self, printer_id: str) -> PrinterDriver:
        driver = self.drivers.get(printer_id)
        if driver is None:
            raise PrinterError(tr("Printer unknown or disabled."))
        return driver

    async def describe(self, printer_id: str, action: str, params: dict) -> str:
        state = self.driver(printer_id).state
        name = state.name
        if action == "printer_setting":      # AMPI's own setting for the printer, not a command to it: also offline
            policy.check(state, action, params, lock=self.lock_of(printer_id), now=time.time())
            key = str(params.get("key") or "")
            before, after = fixes.check(self.config.printer(printer_id) or {}, key, params.get("value"))
            if state.status in ACTIVE:
                # any change restarts the driver and the monitor forgets the print (its end, the filament used)
                raise PrinterError(tr("{name} is printing: change the {setting} after the print.", name=name,
                                      setting=fixes.label(key)))
            return tr("{name}: change the {setting} from “{before}” to “{after}”", name=name,
                      setting=fixes.label(key), before=fixes.shown(key, before), after=fixes.shown(key, after))
        if not state.can_control:
            raise PrinterError(f"{name}: {state.control_note or tr('This printer cannot be controlled.')}")
        # The same rules for every way in (button, AI, MCP, voice, queue), checked again right before a confirmed
        # action runs: heating, moving and starting need a reachable printer with fresh data that is not locked
        policy.check(state, action, params, lock=self.lock_of(printer_id), now=time.time())
        if action == "set_temperature":
            heater = state.find_heater(params.get("heater", ""))
            if heater is None:
                raise PrinterError(tr("{name} has no heater '{heater}'.", name=name, heater=params.get("heater")))
            if not heater.settable:
                raise PrinterError(tr("{name}: AMPI can only read {part}, not set it.", name=name,
                                      part=heater.label))
            target = float(params.get("target", 0))
            if target == 0:
                return tr("{name}: switch off {heater}", name=name, heater=heater.label)
            return tr("{name}: set {heater} to {target:.0f} °C", name=name, heater=heater.label, target=target)
        if action == "set_fan":
            fan = state.find_fan(params.get("fan", ""))
            if fan is None:
                raise PrinterError(tr("{name} has no fan '{fan}'.", name=name, fan=params.get("fan")))
            if not fan.settable:
                raise PrinterError(tr("{name}: AMPI can only read {part}, not set it.", name=name, part=fan.label))
            return tr("{name}: set {fan} to {percent} %", name=name, fan=fan.label,
                      percent=round(float(params.get("speed", 0)) * 100))
        if action in MOTION_ACTIONS and not state.motion:    # refused before a proposal, not after the confirmation
            raise PrinterError(f"{name}: " + tr("This printer cannot be moved from AMPI."))
        if action in MOTION_ACTIONS and (not state.online or state.status in (*ACTIVE, "busy", "offline")):
            raise PrinterError(tr("{name}: moving is locked while the printer prints or is busy.", name=name))
        if action == "jog":
            axis, distance = check_jog(params.get("axis", ""), params.get("distance", 0))
            return tr("{name}: move {axis} by {distance} mm", name=name, axis=axis.upper(), distance=f"{distance:+g}")
        if action == "home":
            return tr("{name}: home all axes", name=name)
        if action == "extrude":
            heater, length = check_extrude(state, params.get("heater", ""), params.get("length", 0))
            if length < 0:
                return tr("{name}: retract {length} mm on {heater}", name=name, length=f"{-length:g}", heater=heater.label)
            return tr("{name}: extrude {length} mm on {heater}", name=name, length=f"{length:g}", heater=heater.label)
        if action == "set_speed":
            label, percent = SPEED_MODES[check_level(params.get("level"))]
            return tr("{name}: speed mode {mode} ({percent} %)", name=name, mode=tr_marked(label), percent=percent)
        if action == "set_light":
            return tr("{name}: light on", name=name) if params.get("on") else tr("{name}: light off", name=name)
        if action == "set_z_offset":
            offset = check_z_offset(state, params.get("offset"))
            return tr("{name}: Z offset {offset} mm", name=name, offset=f"{offset:+.2f}")
        if action == "set_auto_off":
            on, minutes = check_auto_off(params.get("on"), params.get("minutes"))
            if not on:
                return tr("{name}: stay on after the print", name=name)
            return tr("{name}: switch off {minutes} min after the print", name=name, minutes=minutes)
        if action == "set_slot":
            slot_id = str(params.get("slot", ""))
            spool = (self._slot_spool(self.driver(printer_id), slot_id, self._spool_number(params["spool_id"]))
                     if params.get("spool_id") not in (None, "") else None)
            if "material" not in params and spool is not None:
                # library only: a printer that cannot store a slot's filament, or one that is not idle (the device
                # view assigns spools at any time too)
                filament = next((f for f in state.filaments if f.slot == slot_id), None)
                if filament is None:
                    raise PrinterError(tr("{name} has no slot “{slot}”. Name one of: {slots}", name=name, slot=slot_id,
                                          slots=", ".join(f.label for f in state.filaments)))
                text = tr("{name}: put the spool “{spool}” into {slot} (filament library only; the printer keeps its "
                          "own setting)", name=name, spool=spool["name"], slot=filament.label)
            else:
                if not state.online or state.status in (*ACTIVE, "busy", "offline"):
                    raise PrinterError(tr("{name}: the filament of a slot can only be set while the printer is idle.",
                                          name=name))
                label, material, _color, color_name = await plugins.settle(self.driver(printer_id).check_slot(
                    slot_id, str(params.get("material", "")), str(params.get("color", ""))))
                text = tr("{name}: {slot} holds {material}, {color}", name=name, slot=label, material=material,
                          color=color_name)
                if spool is not None:
                    text += " – " + tr("spool “{spool}”", spool=spool["name"])
            if spool is not None:                       # what the assignment does to the library
                if spool.get("printer_id") and spool.get("slot") and \
                        (spool["printer_id"], str(spool["slot"])) != (printer_id, slot_id):
                    other = self.states.get(spool["printer_id"])
                    at = next((f.label for f in other.filaments if f.slot == spool["slot"]), None) if other else None
                    text += " " + tr("(moves from {place})", place=f"{other.name if other else spool['printer_id']} "
                                                                  f"{at or spool['slot']}")
                there = self.spools.in_slot(printer_id, slot_id)
                if there is not None and there["id"] != spool["id"]:
                    text += " " + tr("(“{spool}” comes out)", spool=there["name"])
            return text
        if action == "start_print":
            text = tr("{name}: print file “{file}”", name=name, file=params.get("file", ""))
            slots = [str(w) for w in params.get("slots") or []]      # fixed by start_proposal
            return f"{text} – {', '.join(slots)}" if slots else text
        if action == "pause":
            return tr("{name}: pause print", name=name)
        if action == "resume":
            return tr("{name}: resume print", name=name)
        if action == "cancel":
            return tr("{name}: cancel print", name=name)
        if action == "heaters_off":
            if not can_heat(state):
                raise PrinterError(tr("{name}: AMPI cannot switch off the heaters of this printer because it "
                                      "cannot set them – switch them off at the printer's display or at the "
                                      "power switch.", name=name))
            return tr("{name}: switch off all heaters", name=name)
        if action == "preheat" and not can_heat(state):
            raise PrinterError(tr("{name}: AMPI cannot preheat this printer because it cannot set its heaters.",
                                  name=name))
        if action == "reconnect":
            # A statement like Disconnect's: it is the toast and the event after Connect (BEFUNDE B10). The question
            # with the reset warning is asked by the Connect button itself; only the user may connect.
            return tr("{name}: open the USB port (Connect)", name=name)
        if action == "disconnect":
            if state.kind != "marlin":
                raise PrinterError(tr("Only a Marlin printer over USB is disconnected by hand; the others keep their connection."))
            return tr("{name}: close the USB port (Disconnect)", name=name)
        if action == "emergency_stop":
            if not state.can_emergency_stop:
                raise PrinterError(tr("AMPI cannot send an emergency stop (M112) to this printer. Switch it off at the power switch."))
            if state.kind == "marlin":    # ADR 0007: M112 has no acknowledgement; the halt stays unconfirmed
                return tr("{name}: emergency stop (M112) was written; the halt is unconfirmed. Check the printer and switch it off at the power switch if it is still moving or heating. Then switch the printer off and on again and Connect.", name=name)
            return tr("{name}: emergency stop (M112) – motors and heaters off at once", name=name)
        if action == "firmware_restart":
            if not state.can_emergency_stop:
                raise PrinterError(tr("AMPI cannot restart the firmware of this printer."))
            if state.status in ACTIVE:
                raise PrinterError(tr("{name}: not while a print runs.", name=name))
            return tr("{name}: restart the firmware", name=name)
        if action == "preheat":
            return make_plan(state, self.materials, params).description
        if action == "skip_objects":
            names = ", ".join(o.name for o in self.skip_targets(state, params))
            return tr("{name}: skip {objects} for the rest of this print", name=name, objects=names)
        if action == "queue_file":                     # proposed by an AI or an MCP client (queue_proposal)
            text = tr("{name}: queue “{file}”, {copies} ×", name=name, file=upload_name(params.get("file", "")),
                      copies=check_copies(params.get("copies", 1)))
            text += f" ({params['reference']})" if params.get("reference") else ""
            slots = [str(w) for w in params.get("slots") or []]
            return f"{text} – {', '.join(slots)}" if slots else text
        if action == "calibrate":
            calibration, target = check_calibration(state, params.get("kind"), params.get("target"),
                                                    params.get("plate_clear"), plate=params.get("plate"))
            what = calibration_label(calibration.kind, calibration.label)
            if isinstance(target, list):
                what += f" – {', '.join(str(t.get('label') or t.get('id')) for t in target)}"
            elif target is not None:
                what += f" – {target.get('label') or target.get('id')}"
            if calibration.plates:
                plate_id = calibration_plate(calibration, params.get("plate"))
                label = next((p.get("label") for p in calibration.plates if str(p.get("id")) == plate_id), plate_label(plate_id))
                what += tr(" on {plate}", plate=label)
            effects = [tr("heats") if calibration.heats else "", tr("moves") if calibration.moves else "",
                       tr("uses the build plate") if calibration.clear_plate else ""]
            text = tr("{name}: calibrate {what}", name=name, what=what)
            effects = [e for e in effects if e]
            return f"{text} ({', '.join(effects)})" if effects else text
        if action == "answer_prompt":
            answer = check_prompt_answer(state, params.get("id"), params.get("answer"))
            prompt = state.prompt or {}
            question = str(prompt.get("title") or prompt.get("message") or "")[:80]
            if answer == "cancel":
                return tr("{name}: cancel the question “{question}”", name=name, question=question)
            if prompt.get("kind") == "choice":
                answer = (prompt.get("choices") or [])[answer]
            elif answer == "ok":
                answer = tr("OK")
            return tr("{name}: answer “{question}” with {answer}", name=name, question=question, answer=answer)
        if action == "run_macro":
            if not state.can_run_macros:
                raise PrinterError(tr("AMPI cannot run macros on this printer."))
            if not state.online or state.status not in CALIBRATION_READY:
                raise PrinterError(tr("{name}: a macro can only be started while the printer is ready.", name=name))
            macro = await self._listed_macro(printer_id, params.get("macro"))
            return tr("{name}: run the macro “{macro}”", name=name, macro=macro["label"])
        if action == "apply_calibration":
            result = state.calibration_result or {}
            if not result.get("applyable") or result.get("applied"):
                raise PrinterError(tr("{name}: there is no calibration result to keep.", name=name))
            if not state.online or state.status not in CALIBRATION_READY or state.calibration:
                raise PrinterError(tr("{name}: a calibration result can only be kept while the printer is ready.",
                                      name=name))
            what = calibration_label(str(result.get("kind") or ""), str(result.get("label") or ""))
            kept = [r for r in result.get("rows") or [] if isinstance(r, dict) and r.get("ok")]
            if len(kept) > 1:           # only the rows that measured something are kept
                return tr("{name}: keep {n} results ({calibration})", name=name, n=len(kept), calibration=what)
            if kept:
                return tr("{name}: keep {value} ({calibration})", name=name, value=kept[0].get("value") or "?",
                          calibration=f"{what} – {kept[0].get('target_label') or kept[0].get('target')}")
            if result.get("target_label"):
                what += f" – {result['target_label']}"
            return tr("{name}: keep {value} ({calibration})", name=name, value=result.get("value") or "?",
                      calibration=what)
        if action == "plate_clear":
            if not state.online or state.status not in QUEUE_READY:
                raise PrinterError(tr("{name}: the plate can only be confirmed while the printer is ready.",
                                      name=name))
            return tr("{name}: build plate is clear", name=name)
        raise PrinterError(tr("Unknown action: {action}", action=action))

    async def list_macros(self, printer_id: str) -> list[dict]:
        driver = self.driver(printer_id)
        if not driver.state.can_run_macros:
            raise NotSupported(tr("AMPI cannot run macros on this printer."))
        return await driver.list_macros()

    async def _listed_macro(self, printer_id: str, macro_id) -> dict:
        """A macro the printer lists now (ADR 0005): no other name ever reaches it."""
        wanted = str(macro_id or "")
        macro = next((m for m in await self.list_macros(printer_id) if str(m.get("id")) == wanted), None)
        if macro is None:
            raise PrinterError(tr("The printer has no macro “{macro}”.", macro=wanted))
        return macro

    def skip_targets(self, state: PrinterState, params: dict) -> list[PrintObject]:
        """The objects a skip request names, checked against the print running now.

        params: objects (ids or names), job and file of the print they were chosen in. Asked again when a proposal
        is confirmed, so a skip never reaches the next print or an object that has gone."""
        name = state.name
        if not state.skip_supported:
            raise PrinterError(f"{name}: {state.skip_note or tr('This printer cannot skip objects.')}")
        if state.status not in ACTIVE:
            raise PrinterError(tr("{name}: objects can only be skipped while a print runs.", name=name))
        job = (self.jobs.current(state.id) or {}).get("uid", "")
        if str(params.get("job") or "") != job or str(params.get("file") or "") != state.filename:
            raise PrinterError(tr("{name}: a different print is running now; nothing was skipped.", name=name))
        wanted = params.get("objects")
        if not isinstance(wanted, list) or not wanted or len(wanted) > 200:
            raise PrinterError(tr("{name}: choose the objects to skip.", name=name))
        known: dict[str, PrintObject] = {}
        for obj in state.objects:
            known[obj.id.lower()] = obj
            known.setdefault(obj.name.lower(), obj)
        chosen: list[PrintObject] = []
        for item in wanted:
            obj = known.get(str(item).strip().lower())
            if obj is None:
                left = ", ".join(o.name for o in state.objects if not o.skipped) or tr("none")
                raise PrinterError(tr("{name}: this print has no object “{object}”. Objects: {objects}",
                                      name=name, object=item, objects=left))
            if obj.skipped:
                raise PrinterError(tr("{name}: “{object}” is skipped already.", name=name, object=obj.name))
            if UNSAFE_OBJECT_ID.search(obj.id):
                raise PrinterError(tr("{name}: AMPI does not send the unusual object name “{object}” to the printer.",
                                      name=name, object=obj.id))
            if obj not in chosen:
                chosen.append(obj)
        if all(o.skipped or o in chosen for o in state.objects):
            raise PrinterError(tr("{name}: that would skip every object left. Cancel the print instead.", name=name))
        return chosen

    def _accepts_guard(self, driver: PrinterDriver, method: str) -> bool:
        try:
            params = inspect.signature(getattr(type(driver), method)).parameters
        except (TypeError, ValueError):
            return False
        return "guard" in params

    def _thermal_warning(self, driver: PrinterDriver, printer_id: str) -> str:
        warning = getattr(driver, "thermal_warning", "")
        if not isinstance(warning, str) or not warning:
            return ""
        cfg = self.config.printer(printer_id) or {}
        accepted = bool(cfg.get("thermal_risk_accepted", False)) or bool(getattr(driver, "thermal_risk_accepted", False))
        return "" if accepted else warning

    def _guard_for(self, printer_id: str, driver: PrinterDriver, action: str, source: str, params: dict):
        epoch = self._stop_epoch
        generation = getattr(driver, "generation", None)
        name = driver.state.name

        def guard():
            if getattr(driver, "generation", None) != generation:
                raise PrinterError(tr("{name}: the connection changed; the file was not started.", name=name))
            if self._stop_epoch != epoch:
                raise PrinterError(tr("{name}: emergency stop; the file was not started.", name=name))
            if params.get("force") and source != "user":
                raise PrinterError(tr("{name}: only the user may skip the check; the file was not started.", name=name))
            state = driver.state
            policy.check(state, "start_print" if action == "start_print" else "resume",
                         lock=self.lock_of(printer_id), now=time.time())
            if action == "start_print" and (state.status in ACTIVE or state.status == "busy"):
                raise PrinterError(tr("{name}: a print is running or the printer is busy; nothing was started.",
                                      name=name))
            return True
        return guard

    async def perform(self, printer_id: str, action: str, params: dict, source: str = "user",
                      accept_thermal_risk: bool = False) -> str:
        driver = self.driver(printer_id)
        if accept_thermal_risk and (source != "user" or action not in ("start_print", "resume")):
            raise PrinterError(tr("The thermal risk can only be accepted by the user when starting or resuming a print."))
        if action in ("reconnect", "disconnect") and source != "user":
            raise PrinterError(tr("Only the user can connect to the printer."))
        description = await self.describe(printer_id, action, params)
        if action == "printer_setting":
            return await self._apply_setting(printer_id, params, description, source)
        forced = action == "start_print" and bool(params.get("force")) and source == "user"
        if action in ("start_print", "resume"):
            warning = self._thermal_warning(driver, printer_id)
            if warning:
                if accept_thermal_risk:
                    printers = [dict(p, thermal_risk_accepted=True) if p["id"] == printer_id else p
                                for p in self.config.data["printers"]]
                    self.config.update({"printers": printers})
                    setter = getattr(driver, "set_thermal_risk_accepted", None)
                    if callable(setter):
                        setter(True)
                else:
                    raise CheckBlocked(tr("{name}: {warning}", name=driver.state.name, warning=warning),
                                       "thermal_warning")
        if action == "reconnect":
            await driver.reconnect()
            await self._action_event(printer_id, driver.state.name, description, source, False)
            return tr("Done: {action}.", action=description)
        if action == "disconnect":
            await driver.close()
            await self._action_event(printer_id, driver.state.name, description, source, False)
            return tr("Done: {action}.", action=description)
        if action == "emergency_stop":
            await self.preheater.stop(printer_id)
            result = await driver.emergency_stop()
            await self._action_event(printer_id, driver.state.name, description, source, False)
            if isinstance(result, EmergencyStopResult) and result.outcome == "sent":
                return tr("{name}: emergency stop (M112) was written; the halt is unconfirmed. Check the printer and switch it off at the power switch if it is still moving or heating. Then switch the printer off and on again and Connect.", name=driver.state.name)
            if isinstance(result, EmergencyStopResult) and result.outcome == "failed":
                return tr("{name}: the emergency stop failed: {error} Cut the power at the power switch now.", name=driver.state.name, error=result.error)
            return tr("Done: {action}.", action=description)
        if action == "pause":
            await driver.pause()
        elif action == "resume":
            guard = self._guard_for(printer_id, driver, "resume", source, params)
            if self._accepts_guard(driver, "resume"):
                await driver.resume(guard=guard)
            else:
                await driver.resume()
        elif action == "cancel":
            await driver.cancel()
        elif action == "heaters_off":
            await driver.heaters_off()
            await self.preheater.stop(printer_id)
        elif action == "firmware_restart":
            await driver.firmware_restart()
        elif action == "preheat":
            await self.preheater.start(make_plan(driver.state, self.materials, params))
        elif action == "set_temperature":
            await driver.set_temperature(params["heater"], float(params["target"]))
        elif action == "set_fan":
            await driver.set_fan(params["fan"], float(params["speed"]))
        elif action == "start_print":
            # Bambu always; the Snapmaker U1 with a head assignment (the send card for a stored file, start_proposal):
            # checked with the chosen slots and started with them
            if driver.start_needs_mapping or (driver.remaps_gcode and isinstance(params.get("mapping"), dict)):
                words = await self._start_stored(driver, printer_id, params, forced)
                if words and not params.get("slots"):          # a proposal of start_proposal names them already
                    description += f" ({', '.join(words)})"
            else:
                # Binding check before every print start, whoever asks for it; only a user may skip it.
                if not forced and driver.provides("start_print"):
                    await self._check_before_print(driver, printer_id, params["file"])
                guard = self._guard_for(printer_id, driver, "start_print", source, params)
                if self._accepts_guard(driver, "start_print"):
                    await driver.start_print(params["file"], guard=guard)
                else:
                    await driver.start_print(params["file"])
        elif action == "jog":
            await driver.jog(*check_jog(params["axis"], params["distance"]))
        elif action == "home":
            await driver.home()
        elif action == "extrude":
            heater, length = check_extrude(driver.state, params.get("heater", ""), params["length"])
            await driver.extrude(heater.id, length)
        elif action == "set_speed":
            await driver.set_speed(check_level(params["level"]))
        elif action == "set_light":
            await driver.set_light(bool(params.get("on")))
        elif action == "set_z_offset":
            await driver.set_z_offset(check_z_offset(driver.state, params["offset"]))
        elif action == "set_auto_off":
            await driver.set_auto_off(*check_auto_off(params.get("on"), params.get("minutes")))
        elif action == "set_slot":
            if "material" in params:
                await driver.set_slot(str(params["slot"]), str(params["material"]), str(params["color"]))
            if params.get("spool_id") not in (None, ""):    # only after the printer took the filament
                self.spools.assign(self._spool_number(params["spool_id"]), printer_id, str(params["slot"]))
                self.spools_changed()
        elif action == "calibrate":
            calibration, target = check_calibration(driver.state, params.get("kind"), params.get("target"),
                                                    params.get("plate_clear"), plate=params.get("plate"))
            if isinstance(target, list):
                target_id = ",".join(str(t["id"]) for t in target)
            elif target is not None:
                target_id = str(target["id"])
            else:
                target_id = ""
            # The plate is used from the moment the command goes out, not once the printer answered (a Bambu
            # printer takes up to 15 s): the queue must not start a print on it meanwhile. It stays used when the
            # printer refuses: confirming it again is safe, guessing it clear is not (a lock or an emergency stop
            # may have used it in between)
            if calibration.clear_plate:
                self.plates[printer_id] = False
            if calibration.plates:
                await driver.calibrate(calibration.kind, target_id,
                                       plate=calibration_plate(calibration, params.get("plate")))
            else:
                await driver.calibrate(calibration.kind, target_id)
        elif action == "apply_calibration":
            await driver.apply_calibration()
        elif action == "answer_prompt":
            await driver.answer_prompt(str(params["id"]),
                                       check_prompt_answer(driver.state, params.get("id"), params.get("answer")))
        elif action == "run_macro":
            await driver.run_macro((await self._listed_macro(printer_id, params.get("macro")))["id"])
        elif action == "skip_objects":
            await driver.skip_objects([o.id for o in self.skip_targets(driver.state, params)])
        elif action == "queue_file":                   # read back from the printer and checked again on queuing
            name = str(params["file"])
            await self.enqueue(printer_id, name, await driver.download(name), copies=params.get("copies", 1),
                               mapping=params.get("mapping"), leveling=bool(params.get("leveling", True)),
                               flow_cali=bool(params.get("flow_cali")), reference=str(params.get("reference") or ""),
                               source=source)
        elif action == "plate_clear":                  # its own action event
            return await self.confirm_plate_clear(printer_id, source=source)
        if action in QUIET_ACTIONS and source == "user":   # jogging and the light would flood the event list; what
            return tr("Done: {action}.", action=description)  # an AI or MCP client switched is listed
        await self._action_event(printer_id, driver.state.name, description, source, forced)
        return tr("Done: {action}.", action=description)

    async def _action_event(self, printer_id: str, name: str, description: str, source: str, forced: bool) -> None:
        if forced:
            text = tr("Executed (user, G-code check skipped): {action}", action=description)
        elif source == "user":
            text = tr("Executed (user): {action}", action=description)
        elif source == "confirmed":
            text = tr("Executed (confirmed): {action}", action=description)
        else:
            text = tr("Executed ({source}): {action}", source=source, action=description)
        record = Event(printer_id, name, "action", "info", text)
        self.events.append(record.to_dict())
        self.db.add_event(record.to_dict())
        self.webhooks.dispatch(record.to_dict())
        self.push.dispatch(record.to_dict())
        await self.broadcast({"type": "event", "event": record.to_dict()})

    # --- Printer locks ------------------------------------------------
    def lock_of(self, printer_id: str) -> dict | None:
        """The printer's lock ({"reason", "since"}) or None. While it is locked AMPI does not heat, move or start it."""
        return (self.config.get("locks") or {}).get(printer_id)

    async def set_lock(self, printer_id: str, locked: bool, reason: str = "", source: str = "user") -> dict | None:
        """Locks a printer – e.g. while somebody works on it – or unlocks it. Locked, nothing heats, moves or starts it
        through AMPI: no button, no AI, no MCP client and no print queue. What already runs goes on, and pause, cancel,
        heaters off and the emergency stop keep working. Locking also takes back a plate confirmed clear, so the queue
        starts its next copy only after somebody confirms the plate again. The lock stays across restarts."""
        state = self.driver(printer_id).state
        locks = dict(self.config.get("locks") or {})
        if locked:
            reason = " ".join(str(reason or "").split())[:MAX_LOCK_REASON]
            locks[printer_id] = {"reason": reason, "since": time.time()}
            self.plates[printer_id] = False
            description = tr("{name}: locked – AMPI does not heat, move or start it", name=state.name)
            description += f" ({reason})" if reason else ""
        elif printer_id in locks:
            del locks[printer_id]
            description = tr("{name}: unlocked", name=state.name)
        else:
            return None
        self.config.update({"locks": locks})
        self._queue_changed(printer_id)                # the card shows the lock, the queue the plate
        await self._action_event(printer_id, state.name, description, source, False)
        return self.lock_of(printer_id)

    # --- Emergency stop -----------------------------------------------
    async def emergency_stop(self, hard: bool = False, source: str = "user") -> dict:
        """Stops every printer: cancels what prints, switches off every heater and preheat, holds the print queues
        (every plate counts as used until somebody confirms it clear) and drops what the AI proposed. A file on its way
        to a printer is not started. hard: printers with an emergency stop (Klipper, RepRapFirmware) get M112 –
        motors and heaters off at once, no parking, a firmware restart afterwards; a Marlin printer over USB also
        gets M112, but the halt is unconfirmed there and needs a power cycle and Connect (no firmware restart);
        the others are cancelled.

        All printers at the same time, so a slow one holds up nobody; the answer comes after EMERGENCY_WAIT_S at the
        latest, printers still busy stopping carry on. Not a replacement for the printer's own emergency switch."""
        self._stop_epoch += 1
        self.lightshow.abort()
        for printer_id in self.drivers:
            self.plates[printer_id] = False
        if self.pending:
            self.pending.clear()
            await self._send_pending()
        loop = asyncio.get_running_loop()
        tasks = {pid: loop.create_task(self._stop_printer(driver, hard)) for pid, driver in list(self.drivers.items())}
        if tasks:
            await asyncio.wait(tasks.values(), timeout=EMERGENCY_WAIT_S)
        results = []
        for pid, task in tasks.items():
            name = self.drivers[pid].state.name if pid in self.drivers else pid
            if task.done():
                ok, text, outcome = task.result()
            else:
                ok, text, outcome = None, tr("{name}: still stopping – the printer finishes its current move first.",
                                             name=name), "pending"
            results.append({"printer_id": pid, "name": name, "ok": ok, "outcome": outcome, "text": text})
        lines = " ".join(r["text"] for r in results) or tr("No printer is set up.")
        title = tr("Emergency stop (hard, M112)") if hard else tr("Emergency stop")
        text = tr("{title} by {source}: {results}", title=title,
                  source=tr("the user") if source == "user" else source, results=lines)
        await self.handle_event(Event("", "AMPI", "emergency_stop", "critical", text))
        failed = any(r["outcome"] == "failed" or r["ok"] is False for r in results)
        sent = any(r["outcome"] == "sent" for r in results)
        if failed:
            top_ok, top_outcome = False, "failed"
        elif sent:
            top_ok, top_outcome = None, "sent"
        else:
            top_ok, top_outcome = all(bool(r["ok"]) for r in results), "done"
        return {"ok": top_ok, "outcome": top_outcome, "hard": hard, "printers": results, "text": text}

    async def _stop_printer(self, driver: PrinterDriver, hard: bool) -> tuple[bool | None, str, str]:
        """One printer of the emergency stop: (stopped, what happened, outcome). Never raises."""
        state = driver.state
        name = state.name
        try:
            await self.preheater.stop(state.id)
        except Exception as exc:
            log.warning("%s: preheat not ended: %s", name, exc)
        if not state.online or state.status == "offline":
            return False, tr("{name}: not reachable – stop it on the printer.", name=name), "failed"
        if not state.can_control:
            return False, tr("{name}: AMPI may only watch this printer – stop it on the printer.", name=name), "failed"
        if hard and state.can_emergency_stop:
            try:
                result = await driver.emergency_stop()
            except Exception as exc:           # then at least cancel and switch the heaters off
                log.warning("%s: emergency stop failed: %s", name, exc)
            else:
                if isinstance(result, EmergencyStopResult):
                    if result.outcome == "sent":
                        return None, tr("{name}: emergency stop (M112) was written; the halt is unconfirmed. Check the "
                                        "printer and switch it off at the power switch if it is still moving or heating. "
                                        "Then switch the printer off and on again and Connect.", name=name), "sent"
                    return False, tr("{name}: the emergency stop failed: {error} Cut the power at the power switch now.",
                                     name=name, error=result.error), "failed"
                if state.kind == "marlin":    # a Marlin driver without an EmergencyStopResult still gets no confirmed-halt text
                    return None, tr("{name}: emergency stop (M112) was written; the halt is unconfirmed. Check the "
                                    "printer and switch it off at the power switch if it is still moving or heating. "
                                    "Then switch the printer off and on again and Connect.", name=name), "sent"
                return True, tr("{name}: emergency stop (M112), motors and heaters off. Restart the firmware before "
                                "the next print.", name=name), "done"
        done, ok = [], True
        if state.status in ACTIVE:
            try:
                await driver.cancel()
                done.append(tr("print cancelled"))
            except Exception as exc:
                ok = False
                done.append(tr("cancelling failed ({error})", error=exc))
        try:
            await driver.heaters_off()
            done.append(tr("heaters off"))
        except NotSupported as exc:
            ok = False
            done.append(str(exc))
        except Exception as exc:
            ok = False
            done.append(tr("switching off the heaters failed ({error})", error=exc))
        return ok, tr("{name}: {done}.", name=name, done=", ".join(done)), "done" if ok else "failed"

    async def send_file(self, printer_id: str, filename: str, data: bytes, *, start: bool = True,
                        mapping: dict | None = None, leveling: bool = False, force: bool = False,
                        source: str = "user", flow_cali: bool = False) -> str:
        """Sends a file to the printer and, with start, prints it with the chosen filament → slot mapping.

        The file in hand is checked like before every print start (an error stops the start; only a user may print
        anyway). The mapping goes with the start, never with a plain upload (see FlashForgePrinter._send). flow_cali:
        calibrate the flow at the start, on a printer that can (state.can_flow_cali; elsewhere it is left out)."""
        driver = self.driver(printer_id)
        state = driver.state
        epoch = self._stop_epoch
        if not state.can_upload:
            raise no_upload(state)
        if state.upload_trial and source != "user":
            raise no_trial(state)
        name = upload_name(filename)
        if not data:
            raise ValueError(tr("No file received."))
        if start and (state.status in ACTIVE or state.status == "busy"):
            raise PrinterError(tr("{name}: the printer is busy; nothing was sent.", name=state.name))
        if start:
            policy.check(state, "start_print", lock=self.lock_of(printer_id), now=time.time())
        forced = bool(force) and source == "user"
        flow_cali = bool(flow_cali) and state.can_flow_cali
        report = await self.analyze_printer_file(printer_id, name, data)
        mappings, words, heads = None, [], None
        if name.lower().endswith(".3mf") or driver.remaps_gcode:
            if start:
                mappings, words = await plugins.settle(driver.filament_mapping(report.get("tools") or [], mapping))
                heads = await plugins.settle(driver.mapped_heads(mappings))
                if heads:                  # check the heads this start uses, not those the file would use
                    report = await self.analyze_printer_file(printer_id, name, data, heads=heads)
        elif mapping and any(str(v) != str(int(k) + 1) for k, v in mapping.items() if str(k).isdigit()):
            raise PrinterError(tr("Heads can only be chosen for 3MF files: a plain G-code file prints filament 1 "
                                  "with head 1, filament 2 with head 2 and so on."))
        if start and not forced and report.get("verdict") == "fehler":
            errors = [f["text"] for f in report.get("findings") or [] if f.get("level") == "fehler"]
            raise CheckBlocked(tr("{name}: print not started – the G-code check found errors: {errors}",
                                  name=state.name, errors=" ".join(errors[:3]) or "?"), "gcode_check")
        # What goes out may differ from the file in hand (FlashForge: a 3MF's plate G-code): its name is the one stored
        # and started, and a plate number belongs to the 3MF only
        stored, payload = await asyncio.to_thread(driver.stored_file, name, data, report.get("plate"))
        plate = report.get("plate") if payload is data else None
        name = upload_name(stored)
        together = start and driver.starts_with_upload      # one request sends and starts (FlashForge)
        if together:
            if self._stop_epoch != epoch:
                raise PrinterError(tr("{name}: emergency stop while the file was being checked – it was not started.",
                                      name=state.name))
            await driver.upload_and_start(name, payload, mappings=mappings, leveling=leveling, plate=plate,
                                          flow_cali=flow_cali)
            if self._stop_epoch != epoch:             # the stop came while the file was on its way: undo the start
                try:
                    await driver.cancel()
                except Exception as exc:              # never report a cancel that did not happen
                    log.warning("%s: cancelling %s, started during an emergency stop, failed: %s", state.name, name,
                                exc)
                    raise PrinterError(tr("{name}: emergency stop while the file was being sent – the print it "
                                          "started could not be cancelled ({error}). Stop it on the printer.",
                                          name=state.name, error=exc)) from exc
                raise PrinterError(tr("{name}: emergency stop while the file was being sent – the print it started "
                                      "was cancelled.", name=state.name))
        else:
            await driver.upload(name, payload)
        path = await plugins.settle(driver.upload_path(name))
        if path and state.can_manage_storage:
            self.uploads.add(printer_id, path)
        if start and not together and self._stop_epoch != epoch:
            raise PrinterError(tr("{name}: emergency stop while the file was being sent – it was not started.",
                                  name=state.name))
        if start:
            if not together:
                await driver.start_print(name, mappings=mappings, leveling=leveling, plate=plate,
                                         flow_cali=flow_cali)
            self._note_heads(printer_id, name, heads)
            description = tr("{name}: send “{file}” and start the print", name=state.name, file=name)
            if words:
                description += " (" + ", ".join(words) + ")"
        else:
            description = tr("{name}: send “{file}”", name=state.name, file=name)
        await self._action_event(printer_id, state.name, description, source, forced and start)
        return tr("Done: {action}.", action=description)

    # --- Printer storage ------------------------------------------------
    def storage_settings(self, printer_id: str) -> dict:
        return normalize_settings((self.config.get("storage") or {}).get(printer_id))

    def set_storage_settings(self, printer_id: str, settings: dict) -> dict:
        """Changes how AMPI tidies up one printer's storage (own uploads, age limit of the cache)."""
        self.driver(printer_id)                                   # an unknown printer is an error
        if not isinstance(settings, dict):
            raise ValueError(tr("Invalid storage settings."))
        storage = dict(self.config.get("storage") or {})
        storage[printer_id] = normalize_settings({**self.storage_settings(printer_id), **settings})
        self.config.update({"storage": storage})
        self._storage_checked.pop(printer_id, None)               # a new age limit is looked at soon
        return self.storage_settings(printer_id)

    def _in_use(self, printer_id: str):
        """A test for files the printer may be using now: those of the running print. While a print runs whose file
        AMPI does not know, every file counts as in use."""
        state = self.states.get(printer_id)
        if state is None or not (state.status in ACTIVE or state.status == "busy"):
            return lambda name: False
        current = state.filename
        if not current:
            return lambda name: True
        return lambda name: same_print(name, current)

    async def storage_overview(self, printer_id: str) -> dict:
        """The files in the printer's storage folders with their sizes, which of them AMPI sent and which the running
        print may use."""
        driver = self.driver(printer_id)
        folders = await driver.list_storage()
        in_use, own = self._in_use(printer_id), self.uploads.paths(printer_id)
        for folder in folders:
            folder["files"].sort(key=lambda f: f.get("modified") or 0, reverse=True)
            for f in folder["files"]:
                f["in_use"] = in_use(f["path"])
                f["own"] = f["path"] in own
            folder["total"] = sum(f["size"] for f in folder["files"])
        return {"printer_id": printer_id, "folders": folders, "free_gb": driver.state.disk_free_gb,
                "cache_folder": driver.cache_folder(), "settings": self.storage_settings(printer_id)}

    async def delete_storage(self, printer_id: str, paths: list, source: str = "user") -> list[str]:
        """Deletes chosen files in the printer's storage; never one the running print may use."""
        driver = self.driver(printer_id)
        name = driver.state.name
        paths = list(dict.fromkeys(str(p) for p in (paths or []) if p))
        if not paths:
            raise ValueError(tr("No files chosen."))
        if len(paths) > MAX_DELETE:
            raise ValueError(tr("At most {count} files at once.", count=MAX_DELETE))
        in_use = self._in_use(printer_id)
        busy = [p for p in paths if in_use(p)]
        if busy:
            raise PrinterError(tr("{name}: “{file}” may belong to the running print; nothing was deleted.",
                                  name=name, file=busy[0].rpartition("/")[2]))
        deleted = await driver.delete_storage(paths)
        if deleted:
            await self._action_event(printer_id, name, tr("{name}: delete on the printer: {files}", name=name,
                                                          files=file_list(deleted)), source, False)
        return deleted

    async def storage_file(self, printer_id: str, path: str) -> tuple[str, int | None, AsyncIterator[bytes]]:
        """One file of the printer's storage for a download: its name, its size (None if unknown) and its blocks.
        The path checks and the connection happen here, before the browser gets an answer."""
        blocks = self.driver(printer_id).read_storage(str(path or ""))
        size = await anext(blocks)
        return str(path).rpartition("/")[2], size, blocks

    async def _delete_own_upload(self, printer_id: str, job: str) -> None:
        """After a finished print: deletes the file AMPI sent for it, if that is switched on for the printer. The
        print queue keeps its own copy, so a later copy is sent again."""
        paths = self.uploads.take(printer_id, job)
        driver = self.drivers.get(printer_id)
        if not paths or driver is None or not self.storage_settings(printer_id)["own_uploads"]:
            return
        try:
            deleted = await driver.delete_storage(paths)
            log.info("%s: deleted after its print: %s", driver.state.name, ", ".join(deleted))
        except (PrinterError, NotSupported, OSError) as exc:
            log.warning("%s: %s not deleted after its print: %s", driver.state.name, ", ".join(paths), exc)

    def _storage_tick(self, now: float) -> None:
        """Every few hours, for each printer with an age limit: delete older files in its cache, between prints."""
        for printer_id, state in list(self.states.items()):
            driver = self.drivers.get(printer_id)
            days = self.storage_settings(printer_id)["cache_days"]
            if not days or driver is None or not driver.cache_folder() or not state.can_manage_storage:
                continue
            last = self._storage_checked.setdefault(printer_id, now - CHECK_EVERY_S + FIRST_CHECK_S)
            if (now - last < CHECK_EVERY_S or not state.online or state.status in ACTIVE or state.status == "busy"
                    or printer_id in self._ending or printer_id in self._dispatching):
                continue
            self._storage_checked[printer_id] = now
            asyncio.get_running_loop().create_task(self._tidy_cache(printer_id, days))

    async def _tidy_cache(self, printer_id: str, days: int) -> None:
        """Deletes the files in the printer's cache older than days. A file whose date the printer does not know
        (clock not set) stays, as does one the running print may use."""
        driver = self.drivers.get(printer_id)
        if driver is None:
            return
        name, folder = driver.state.name, driver.cache_folder()
        try:
            listed = await driver.list_storage([folder])
            limit, in_use = time.time() - days * 86400, self._in_use(printer_id)
            old = [f for d in listed for f in d["files"]
                   if f.get("modified") and SANE_TIME < f["modified"] < limit and not in_use(f["path"])]
            deleted = set(await driver.delete_storage([f["path"] for f in old])) if old else set()
        except (PrinterError, NotSupported, OSError) as exc:
            log.warning("%s: old files in the cache not deleted: %s", name, exc)
            return
        if deleted:
            size = sum(f["size"] for f in old if f["path"] in deleted)
            text = tr("{name}: clear out the cache – {count} file(s) older than {days} days, {size}", name=name,
                      count=len(deleted), days=days, size=size_text(size))
            await self._action_event(printer_id, name, text, tr("storage cleanup"), False)

    # --- Print queue ----------------------------------------------------
    @staticmethod
    def _queue_info(entry: dict, copy_no: int) -> dict:
        """What an event says about its queue entry, for webhooks (a shop system can match it by reference)."""
        return {"entry": entry["id"], "file": entry["file"], "reference": entry["reference"], "copy": copy_no,
                "copies": entry["copies"], "status": entry["status"]}

    @staticmethod
    def _ref(entry: dict) -> str:
        return f" ({entry['reference']})" if entry.get("reference") else ""

    def queue_overview(self) -> dict:
        return {"entries": self.queue.entries(), "plates": {pid: self.plates.get(pid, False) for pid in self.states}}

    def _queue_changed(self, printer_id: str) -> None:
        state = self.states.get(printer_id)
        if state is not None:
            self._on_state(state)                      # count and plate on the printer's card
        asyncio.get_running_loop().create_task(self.broadcast({"type": "queue", **self.queue_overview()}))

    async def enqueue(self, printer_id: str, filename: str, data: bytes, *, copies: int = 1,
                      mapping: dict | None = None, leveling: bool = False, reference: str = "",
                      source: str = "user", flow_cali: bool = False) -> dict:
        """Adds a file to a printer's queue, to print `copies` times. Checked now against the printer as it is: an
        error refuses it, as nobody stands by to decide "print anyway" when its turn comes; the check runs again
        before every copy, and a slot assignment that does not fit is refused here already."""
        driver = self.driver(printer_id)
        state = driver.state
        if not state.can_upload:
            raise no_upload(state)
        if state.upload_trial:
            raise no_trial(state)
        name = upload_name(filename)
        if not data:
            raise ValueError(tr("No file received."))
        copies = check_copies(copies)
        report = await self.analyze_printer_file(printer_id, name, data)
        if name.lower().endswith(".3mf") or driver.remaps_gcode:
            mappings, _words = await plugins.settle(driver.filament_mapping(report.get("tools") or [], mapping))
            heads = await plugins.settle(driver.mapped_heads(mappings))
            if heads:
                report = await self.analyze_printer_file(printer_id, name, data, heads=heads)
        elif mapping and any(str(v) != str(int(k) + 1) for k, v in mapping.items() if str(k).isdigit()):
            raise PrinterError(tr("Heads can only be chosen for 3MF files: a plain G-code file prints filament 1 "
                                  "with head 1, filament 2 with head 2 and so on."))
        self._refuse_queue_errors(state.name, report)
        entry = self.queue.add(printer_id, name, data, copies=copies, mapping=mapping, leveling=leveling,
                               reference=reference, flow_cali=bool(flow_cali) and state.can_flow_cali)
        text = tr("{name}: “{file}” queued, {copies} ×{ref}", name=state.name, file=name, copies=copies,
                  ref=self._ref(entry))
        await self.handle_event(Event(printer_id, state.name, "queue_added", "info", text,
                                      queue=self._queue_info(entry, 0)))
        self._queue_changed(printer_id)
        asyncio.get_running_loop().create_task(self._dispatch(printer_id))
        return entry

    @staticmethod
    def _refuse_queue_errors(name: str, report: dict) -> None:
        if report.get("verdict") == "fehler":
            errors = [f["text"] for f in report.get("findings") or [] if f.get("level") == "fehler"]
            raise CheckBlocked(tr("{name}: not queued – the G-code check found errors: {errors}",
                                  name=name, errors=" ".join(errors[:3]) or "?"), "gcode_check")

    async def queue_proposal(self, printer_id: str, filename: str, copies=1, reference: str = "") -> dict:
        """What an AI or an MCP client proposes to queue: a file stored on the printer, checked now, so a file with
        errors is refused before anybody is asked. The slots are the ones AMPI proposes, fixed in the proposal and
        named in its description: the person who confirms sees what every copy prints from."""
        driver = self.driver(printer_id)
        if not driver.state.can_upload:
            raise no_upload(driver.state)
        if driver.state.upload_trial:
            raise no_trial(driver.state)
        filename = str(filename or "")
        upload_name(filename)                          # a file that cannot be sent is refused now, not on confirming
        params = {"file": filename, "copies": check_copies(copies), "reference": clean_reference(reference),
                  "leveling": True}                    # as over the REST API: measure the bed before every copy
        report = await self.analyze_printer_file(printer_id, filename)
        self._refuse_queue_errors(driver.state.name, report)
        if filename.lower().endswith(".3mf") or driver.remaps_gcode:
            tools = report.get("tools") or []
            chosen = await plugins.settle(driver.slot_proposal(tools))
            # refuses a filament without a slot
            _mappings, words = await plugins.settle(driver.filament_mapping(tools, chosen))
            params.update(mapping=chosen, slots=words)
        return params

    async def start_proposal(self, printer_id: str, filename: str, slots=None) -> dict:
        """What an AI or an MCP client proposes to print from a printer's storage. Where the start takes a filament →
        slot mapping (the Snapmaker U1's heads; a Bambu printer's AMS trays for a sliced 3MF), the file is checked now
        with the slots it will use – AMPI's proposal, or the slot the user named for a filament – and they are fixed in
        the proposal and named in its description: the person who confirms sees what each filament prints from."""
        driver = self.driver(printer_id)
        filename = str(filename or "")
        params: dict = {"file": filename}
        if not (driver.remaps_gcode or (driver.start_needs_mapping and filename.lower().endswith(".3mf"))):
            if slots:
                raise PrinterError(tr("{name} prints every filament from the slot the file names; AMPI cannot choose "
                                      "one.", name=driver.state.name))
            return params
        data = await driver.download(filename)
        report = await self.analyze_printer_file(printer_id, filename, data)
        tools = report.get("tools") or []
        chosen = dict(await plugins.settle(driver.slot_proposal(tools)))
        chosen.update(self._named_slots(driver, tools, slots))
        # refuses an unknown or empty slot before anybody is asked
        mappings, words = await plugins.settle(driver.filament_mapping(tools, chosen))
        heads = await plugins.settle(driver.mapped_heads(mappings))
        if heads:                                   # check the heads this start uses, as send_file does
            report = await self.analyze_printer_file(printer_id, filename, data, heads=heads)
        if report.get("verdict") == "fehler":       # the AI is told before anybody is asked
            errors = [f["text"] for f in report.get("findings") or [] if f.get("level") == "fehler"]
            raise CheckBlocked(tr("{name}: print not started – the G-code check found errors: {errors}",
                                  name=driver.state.name, errors=" ".join(errors[:3]) or "?"), "gcode_check")
        params.update(mapping=chosen, slots=words, leveling=True)     # as the send card: measure the bed first
        return params

    @staticmethod
    def _named_slots(driver: PrinterDriver, tools: list[dict], slots) -> dict[str, str]:
        """The slots an AI or an MCP client named, [{"filament": n (from 1), "slot": name}], as {filament index: value
        of slot_proposal}. A slot is named as under filament in the printer state (its label, e.g. "Head 2"); case
        and spaces do not count. Anything else is refused, so a bare number can never pick the wrong head."""
        chosen: dict[str, str] = {}
        if not slots:
            return chosen
        if not isinstance(slots, list):
            raise PrinterError(tr("Name the slots as a list of filament and slot."))
        used = {int(t["index"]) for t in tools}
        names = {" ".join(f.label.split()).casefold(): f for f in driver.state.filaments}
        for item in slots:
            item = item if isinstance(item, dict) else {}
            raw = item.get("filament")
            if isinstance(raw, bool) or not str(raw).strip().isdigit():     # not true, 1.5 or "eins"
                raise PrinterError(tr("Name the filament as a number, e.g. 1."))
            number = int(str(raw).strip())
            if number - 1 not in used:
                raise PrinterError(tr("The file does not use filament {n}.", n=number))
            filament = names.get(" ".join(str(item.get("slot") or "").split()).casefold())
            if filament is None:
                raise PrinterError(tr("{name} has no slot “{slot}”. Name one of: {slots}", name=driver.state.name,
                                      slot=str(item.get("slot") or ""),
                                      slots=", ".join(f.label for f in driver.state.filaments)))
            chosen[str(number - 1)] = driver.slot_value(filament.slot)
        return chosen

    async def confirm_plate_clear(self, printer_id: str, source: str = "user") -> str:
        """Somebody cleared the plate: the next queued copy may start."""
        state = self.driver(printer_id).state
        if not state.online or state.status not in QUEUE_READY:
            raise PrinterError(tr("{name}: the plate can only be confirmed while the printer is ready.", name=state.name))
        policy.check(state, "plate_clear", lock=self.lock_of(printer_id), now=time.time())   # it starts the queue
        await self.driver(printer_id).clear_plate()        # a printer that also asks on its display (FlashForge)
        self.plates[printer_id] = True
        description = tr("{name}: build plate is clear", name=state.name)
        await self._action_event(printer_id, state.name, description, source, False)
        self._queue_changed(printer_id)
        await self._dispatch(printer_id)
        return tr("Done: {action}.", action=description)

    def queue_remove(self, entry_id: int) -> dict:
        entry = self.queue.remove(entry_id)
        self._queue_changed(entry["printer_id"])
        return entry

    def queue_move(self, entry_id: int, step: int) -> dict:
        entry = self.queue.move(entry_id, step)
        self._queue_changed(entry["printer_id"])
        return entry

    async def queue_retry(self, entry_id: int) -> dict:
        entry = self.queue.retry(entry_id)
        self._queue_changed(entry["printer_id"])
        await self._dispatch(entry["printer_id"])
        return entry

    async def _dispatch(self, printer_id: str) -> None:
        """Starts the next copy of a printer's queue once its plate is confirmed clear and it is ready."""
        driver = self.drivers.get(printer_id)
        if driver is None or printer_id in self._dispatching:
            return
        state = driver.state
        if not (self.plates.get(printer_id) and state.online and state.can_upload and not state.upload_trial
                and state.status in QUEUE_READY):
            return
        if policy.refusal(state, "start_print", lock=self.lock_of(printer_id), now=time.time()):
            return                                     # locked or old data: the copy waits instead of failing
        if self.jobs.current(printer_id) or printer_id in self._ending:
            return                                     # the last print is still being booked
        entry = self.queue.head(printer_id)
        if entry is None or entry["status"] != "waiting":
            return                                     # empty, printing, or held by an entry that stopped
        self._dispatching.add(printer_id)
        self.plates[printer_id] = False                # this plate is used now, whatever happens next
        copy_no = entry["done"] + 1
        try:
            entry = self.queue.start_run(entry["id"])
            try:
                await self.send_file(printer_id, entry["file"], self.queue.data(entry), start=True,
                                     mapping=entry["mapping"], leveling=entry["leveling"], source=tr("print queue"),
                                     flow_cali=entry["flow_cali"])
            except Exception as exc:
                self.plates[printer_id] = True         # nothing was printed: the plate is still clear
                entry = self.queue.fail(entry["id"], str(exc))
                text = tr("{name}: queue stopped – “{file}” (copy {copy} of {copies}) did not start: {error}",
                          name=state.name, file=entry["file"], copy=copy_no, copies=entry["copies"], error=exc)
                await self.handle_event(Event(printer_id, state.name, "queue_failed", "warn", text,
                                              queue=self._queue_info(entry, copy_no)))
                return
            text = tr("{name}: queue started “{file}”, copy {copy} of {copies}{ref}", name=state.name,
                      file=entry["file"], copy=copy_no, copies=entry["copies"], ref=self._ref(entry))
            await self.handle_event(Event(printer_id, state.name, "queue_started", "info", text,
                                          queue=self._queue_info(entry, copy_no)))
        finally:
            self._dispatching.discard(printer_id)
            self._queue_changed(printer_id)

    def _queue_count(self, event: Event) -> Event | None:
        """A print ended: counts the copy of its queue entry, or stops the queue if it did not finish, and returns the
        event that says so (None: not a queued print). It waits for nothing, so handle_event books the copy in the same
        step as the job: the queue's tick never sees a copy whose print has ended but that is not counted yet."""
        entry = self.queue.printing(event.printer_id)
        if entry is None or (entry["job"] and event.job and entry["job"] != event.job):
            return None                                # not a queued print
        copy_no, name = entry["done"] + 1, event.printer_name
        info = {"file": entry["file"], "copy": copy_no, "copies": entry["copies"]}
        if event.kind == "print_finished":
            entry = self.queue.finish_run(entry["id"])
            if entry["status"] == "done":
                kind, severity = "queue_done", "info"
                text = tr("{name}: series “{file}” done – {copies} of {copies}{ref}", name=name, ref=self._ref(entry),
                          **{k: info[k] for k in ("file", "copies")})
            else:
                kind, severity = "queue_next", "info"
                text = tr("{name}: copy {copy} of {copies} of “{file}” done. Clear the plate and press “Plate clear” "
                          "for the next one.", name=name, **info)
        else:
            entry = self.queue.fail(entry["id"], event.text)
            kind, severity = "queue_failed", "warn"
            text = tr("{name}: queue stopped – copy {copy} of {copies} of “{file}” did not finish. Check the printer, "
                      "then try the entry again or remove it.", name=name, **info)
        return Event(event.printer_id, name, kind, severity, text, job=event.job, queue=self._queue_info(entry, copy_no))

    async def _queue_tick(self, now: float) -> None:
        """Every few seconds: start what may start, and stop a queue whose copy never showed up as a print."""
        for printer_id, state in list(self.states.items()):
            entry = self.queue.printing(printer_id)
            if (entry is not None and printer_id not in self._dispatching and state.online
                    and state.status in QUEUE_READY and not self.jobs.current(printer_id)
                    and printer_id not in self._ending and now - entry["updated"] > QUEUE_START_GRACE_S):
                copy_no = entry["done"] + 1
                entry = self.queue.fail(entry["id"], tr("No print showed up, or AMPI could not tell how it ended."))
                text = tr("{name}: queue stopped – copy {copy} of {copies} of “{file}” is not running, and AMPI could "
                          "not tell how it ended. Check the printer, then try the entry again or remove it.",
                          name=state.name, copy=copy_no, copies=entry["copies"], file=entry["file"])
                await self.handle_event(Event(printer_id, state.name, "queue_failed", "warn", text,
                                              queue=self._queue_info(entry, copy_no)))
                self._queue_changed(printer_id)
            await self._dispatch(printer_id)

    async def propose(self, printer_id: str, action: str, params: dict, source: str = "ai",
                      turn: str = "") -> PendingAction:
        description = await self.describe(printer_id, action, params)
        pending = PendingAction(uuid.uuid4().hex[:10], printer_id, self.driver(printer_id).state.name,
                                action, params, description, source, turn=turn, expires=time.time() + PENDING_TTL,
                                job=self._job_of(printer_id))
        self.pending[pending.id] = pending
        asyncio.get_running_loop().create_task(self._send_pending())
        return pending

    async def confirm(self, pending_id: str) -> str:
        pending = self.pending.pop(pending_id, None)
        if pending is None:
            return tr("This action is no longer pending.")
        if time.time() > pending.expires:
            await self._send_pending()
            return tr("This action has expired. Please ask again.")
        if self._bound_to_print(pending) and self._job_of(pending.printer_id) != pending.job:
            # e.g. "cancel" proposed for one print, confirmed after the next one started: it would hit the wrong print
            await self._send_pending()
            return tr("{name}: a different print is running now, or the print has ended – nothing was done. Please ask "
                      "again.", name=pending.printer_name)
        try:
            # perform() checks the rules of policy.py again: the printer as it is now, not as it was when proposed
            result = await self.perform(pending.printer_id, pending.action, pending.params, source="confirmed")
        except Exception as exc:
            result = tr("Failed: {action} – {error}", action=pending.description, error=exc)
        await self._send_pending()
        return result

    def _job_of(self, printer_id: str) -> str:
        return (self.jobs.current(printer_id) or {}).get("uid", "")

    @staticmethod
    def _bound_to_print(pending: PendingAction) -> bool:
        """Whether a proposal holds only for the print it was made for: everything but switching heaters off, which
        is right whatever runs."""
        if pending.action == "set_temperature":
            return policy.risk(pending.action, pending.params) != policy.SAFE
        return pending.action not in ("heaters_off", "printer_setting")

    # --- Settings the assistant changed (fixes.py) ----------------------------------
    def _set_printer_value(self, printer_id: str, key: str, value) -> None:
        printers = [dict(p, **{key: value}) if p["id"] == printer_id else p for p in self.config.data["printers"]]
        self.config.update({"printers": printers})

    @staticmethod
    def _setting_now(cfg: dict, key: str):
        return cfg.get(key, 0 if key == "print_hours_before" else "")

    async def _apply_setting(self, printer_id: str, params: dict, description: str, source: str) -> str:
        """A confirmed setting change: a backup first, then the change, then the drivers in line with it. The old
        value stays at hand for UNDO_S."""
        cfg = self.config.printer(printer_id)
        if cfg is None:
            raise PrinterError(tr("This printer is no longer set up."))
        key = str(params.get("key") or "")
        before, after = fixes.check(cfg, key, params.get("value"))
        try:
            saved = await asyncio.to_thread(backup.auto_backup, self.data_dir, "setting")
        except Exception as exc:              # no backup, no change
            raise PrinterError(tr("The backup before the change failed, so nothing was changed: {error}",
                                  error=exc)) from exc
        cfg = self.config.printer(printer_id)
        if cfg is None or self._setting_now(cfg, key) != before:
            # saved in Settings while the backup ran: that wins, and the undo would hold a stale value
            raise PrinterError(tr("The setting was changed in the meantime; nothing was changed."))
        self._set_printer_value(printer_id, key, after)
        name, setting = self.driver(printer_id).state.name, fixes.label(key)
        undo = {"id": uuid.uuid4().hex[:10], "printer_id": printer_id, "key": key, "before": before, "after": after,
                "text": tr("{name}: {setting} now “{after}” (before: “{before}”)", name=name, setting=setting,
                           after=fixes.shown(key, after), before=fixes.shown(key, before)),
                "back": tr("{name}: {setting} back to “{before}”", name=name, setting=setting,
                           before=fixes.shown(key, before)),
                "backup": saved.name, "expires": time.time() + UNDO_S}
        self.setting_undo[undo["id"]] = undo
        await self.reload_printers()
        await self.broadcast({"type": "client", "client": self.client_config()})
        await self._send_undo()
        await self._action_event(printer_id, (self.config.printer(printer_id) or cfg)["name"], description, source,
                                 False)
        return tr("Done: {action}.", action=description)

    async def undo_setting(self, undo_id: str) -> str:
        """Puts a setting the assistant changed back, if nobody changed it again since."""
        undo = self.setting_undo.pop(undo_id, None)
        if undo is None or time.time() > undo["expires"]:
            await self._send_undo()
            return tr("This change can no longer be undone here; the backup made before it is under Settings → "
                      "Backup.")
        cfg = self.config.printer(undo["printer_id"])
        if cfg is None or self._setting_now(cfg, undo["key"]) != undo["after"]:
            await self._send_undo()
            return tr("The setting was changed again in the meantime; nothing was undone.")
        self._set_printer_value(undo["printer_id"], undo["key"], undo["before"])
        await self.reload_printers()
        await self.broadcast({"type": "client", "client": self.client_config()})
        await self._send_undo()
        await self._action_event(undo["printer_id"], (self.config.printer(undo["printer_id"]) or cfg)["name"],
                                 undo["back"], "user", False)
        return tr("Done: {action}.", action=undo["back"])

    def undo_list(self) -> list[dict]:
        """For the page: what changed (camera addresses masked) and the seconds left, measured here, so a clock
        that is off on the device does not shorten or stretch the time."""
        now = time.time()
        for uid in [u for u, entry in self.setting_undo.items() if entry["expires"] <= now]:
            self.setting_undo.pop(uid, None)
        return [{"id": e["id"], "printer_id": e["printer_id"], "text": e["text"], "left": round(e["expires"] - now, 1)}
                for e in self.setting_undo.values()]

    async def _send_undo(self) -> None:
        await self.broadcast({"type": "undo", "undo": self.undo_list()})

    def reject(self, pending_id: str) -> None:
        if self.pending.pop(pending_id, None) is not None:
            asyncio.get_running_loop().create_task(self._send_pending())

    async def _send_pending(self) -> None:
        await self.broadcast({"type": "pending", "pending": [p.to_dict() for p in self.pending.values()]})

    async def list_files(self, printer_id: str) -> list[dict]:
        return await self.driver(printer_id).list_files()

    async def slot_choices(self, printer_id: str) -> dict:
        """Materials and colours the printer accepts for a slot, with a proposal per slot: the spool assigned there in
        the filament library, else what the printer reports now – as the printer can store it."""
        driver = self.driver(printer_id)
        options = driver.slot_options()
        if not options or not driver.state.can_set_slots:
            raise NotSupported(tr("AMPI cannot write the filament of a slot to this printer."))
        slots = []
        for f in driver.state.filaments:
            spool = self.spools.in_slot(printer_id, f.slot) or {}
            material, color = await plugins.settle(driver.slot_suggestion(spool_material(spool) or f.material,
                                                                          spool.get("color") or f.color))
            slots.append({"slot": f.slot, "label": f.label, "material": material, "color": color,
                          "spool": spool.get("name") or "", "now": {"material": f.material, "color": f.color}})
        return {**options, "slots": slots}

    async def slot_request(self, printer_id: str, slot, material=None, color=None, spool=None) -> dict:
        """The params of set_slot for what an AI or an MCP client said: a slot named by its label, a material and a
        colour as words or as #RRGGBB, and optionally a spool of the filament library to put there.

        Everything is turned into what the printer can store (a FlashForge colour snaps to its palette), so the
        proposal names what really ends up in the slot. Idle and the printer's own check are left to describe()."""
        driver = self.driver(printer_id)
        state = driver.state
        wanted = " ".join(str(slot or "").split()).casefold()
        filament = next((f for f in state.filaments if " ".join(f.label.split()).casefold() == wanted), None)
        if filament is None:                            # label only: slot ids differ from what users say
            raise PrinterError(tr("{name} has no slot “{slot}”. Name one of: {slots}", name=state.name,
                                  slot=str(slot or ""), slots=", ".join(f.label for f in state.filaments)))
        spool_id = self._spool_number(spool) if spool not in (None, "") else None
        record = self._slot_spool(driver, filament.slot, spool_id) if spool_id is not None else None
        if not self._slots_writable(driver):
            if record is None:
                raise NotSupported(tr("AMPI cannot write the filament of a slot to this printer."))
            return {"slot": filament.slot, "spool_id": spool_id}     # library only: material and colour ignored
        options = driver.slot_options()
        materials = list(options.get("materials") or [])
        word = str(material or "").strip() or (spool_material(record) if record is not None else "")
        if not word:
            raise PrinterError(tr("Name a material: {materials}", materials=", ".join(materials)))
        known = next((m for m in materials if m.casefold() == word.casefold()), None)
        material_final = known or (await plugins.settle(driver.slot_suggestion(word, "")))[0]
        if not material_final:
            raise PrinterError(tr("The printer only knows these materials: {materials}",
                                  materials=", ".join(materials)))
        names = ", ".join(c["name"] for c in options.get("colors") or [])
        word = str(color or "").strip() or (str(record.get("color") or "") if record is not None else "")
        if not word:
            raise PrinterError(tr("Name a colour as #RRGGBB or by name: {colors}", colors=names))
        match = re.fullmatch(r"#?[0-9A-Fa-f]{6}", word)
        if match:
            colour = "#" + word.lstrip("#").upper()
        else:
            said = " ".join(word.split()).casefold()
            found = next((c for c in options.get("colors") or [] if c["name"].casefold() == said), None)
            if found is None:
                raise PrinterError(tr("Name a colour as #RRGGBB or by name: {colors}", colors=names))
            colour = found["hex"].upper()
        _m, stored = await plugins.settle(driver.slot_suggestion(material_final, colour))
        params = {"slot": filament.slot, "material": material_final, "color": stored or colour}
        if spool_id is not None:
            params["spool_id"] = spool_id
        return params

    @staticmethod
    def _spool_number(value) -> int:
        """A spool number as an AI or an MCP client sends it: an integer or digits, never true or "eins"."""
        if isinstance(value, bool):
            raise PrinterError(tr("Name the spool by its number from the filament library."))
        if isinstance(value, int):
            number = value
        elif isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():   # not "²"
            number = int(value.strip())
        else:
            raise PrinterError(tr("Name the spool by its number from the filament library."))
        if number < 1:
            raise PrinterError(tr("Name the spool by its number from the filament library."))
        return number

    def _slot_spool(self, driver: PrinterDriver, slot_id: str, spool_id: int) -> dict:
        """The spool of the filament library that goes into a slot, checked: not archived, and not a spool the
        printer reads by itself (spool_watch would assign that one anyway, and a wrong tag would win)."""
        record = self.spools.get(spool_id)
        if record.get("archived"):
            raise PrinterError(tr("The spool “{spool}” is archived.", spool=record["name"]))
        filament = next((f for f in driver.state.filaments if f.slot == slot_id), None)
        tag = (filament.rfid or {}).get("tag") if filament is not None else None
        if tag and tag != record.get("tag"):
            raise PrinterError(tr("{slot} holds a spool with an RFID tag; AMPI recognises it by itself.",
                                  slot=filament.label))
        return record

    @staticmethod
    def _slots_writable(driver: PrinterDriver) -> bool:
        """Whether the printer can store a slot's filament now (a Snapmaker U1 cannot at all)."""
        return bool(driver.slot_options()) and driver.state.can_set_slots

    # --- G-code check --------------------------------------------------
    def gcode_target(self, printer_id: str, heads: dict[int, int] | None = None) -> dict:
        """What the check needs to know about the target printer (model, build volume, heads, loaded filament).
        heads: the head each filament prints with at this start, {filament index: head}, where it is chosen."""
        driver = self.driver(printer_id)
        s, kind = driver.state, driver.check_kind()             # a demo printer is checked like the one it plays
        slots = None
        if kind == "bambu":
            slots = len([f for f in s.filaments if f.slot != "ext"]) or 1
        target = {"name": s.name, "kind": kind, "model": s.model, "volume": s.build_volume,
                  "nozzles": len(s.heaters_of("nozzle")), "nozzle_diameter": s.nozzle_diameter, "slots": slots,
                  "filaments": [asdict(f) for f in s.filaments]}
        if heads:
            target["head_map"] = {str(k): int(v) for k, v in sorted(heads.items())}
        tool_slots = driver.tool_slots()                         # a Klipper MMU: tool n prints from this slot
        if tool_slots:
            target["tool_slots"] = {str(tool): slot for tool, slot in sorted(tool_slots.items())}
        return target

    async def analyze_gcode(self, data: bytes, filename: str, printer_id: str = "",
                            heads: dict[int, int] | None = None) -> dict:
        target = self.gcode_target(printer_id, heads) if printer_id else None
        report = await asyncio.get_running_loop().run_in_executor(None, analyze, data, filename, target)
        report["printer_id"] = printer_id
        driver = self.drivers.get(printer_id)
        if driver is not None and driver.state.can_upload:     # the send card starts from the driver's proposal
            report["slot_proposal"] = await plugins.settle(driver.slot_proposal(report.get("tools") or []))
        return report

    async def analyze_printer_file(self, printer_id: str, filename: str, data: bytes | None = None,
                                   heads: dict[int, int] | None = None) -> dict:
        """G-code check of a file on the printer. The same file checked for the same printer state comes from a
        cache, so the check before the print start does not repeat a check the user or the AI just ran."""
        if data is None:
            data = await self.driver(printer_id).download(filename)
        target = json.dumps(self.gcode_target(printer_id, heads), sort_keys=True, ensure_ascii=False, default=str)
        key = hashlib.sha256(data + filename.encode() + target.encode()).hexdigest()
        report = self._checks.get(key)
        if report is None:
            report = await (self.analyze_gcode(data, filename, printer_id, heads=heads) if heads
                            else self.analyze_gcode(data, filename, printer_id))
            self._checks[key] = report
            while len(self._checks) > 20:
                self._checks.popitem(last=False)
        self._note_print_context(printer_id, filename, report)
        return copy.deepcopy(report)

    def _note_print_context(self, printer_id: str, filename: str, report: dict) -> None:
        context = {k: report.get(k) for k in ("support", "support_type", "support_style", "prime_tower")}
        key = (printer_id, _base_name(filename))
        self._print_context.pop(key, None)
        self._print_context[key] = context
        while len(self._print_context) > 40:
            self._print_context.popitem(last=False)

    def print_context(self, printer_id: str) -> dict | None:
        """Supports and prime tower of the file the printer prints now, if AMPI checked that file (None: unknown)."""
        state = self.states.get(printer_id)
        if state is None or not state.filename:
            return None
        return self._print_context.get((printer_id, _base_name(state.filename)))

    async def _start_stored(self, driver: PrinterDriver, printer_id: str, params: dict, forced: bool) -> list[str]:
        """Prints a file already on a printer whose start needs the filament → slot mapping (Bambu; the Snapmaker U1
        with a head assignment): read back from the printer, checked like a file being sent, started with the plate
        of that check and the slots chosen in the G-code check. Without a chosen mapping a Bambu driver refuses; an AI
        or an MCP client brings the slots of start_proposal."""
        name = str(params.get("file") or "")
        if not isinstance(params.get("mapping"), dict):
            await driver.start_print(name)               # explains where such prints are started
            self._note_heads(printer_id, name, None)
            return []
        epoch = self._stop_epoch
        data = await driver.download(name)
        report = await self.analyze_printer_file(printer_id, name, data)
        mappings, words = await plugins.settle(driver.filament_mapping(report.get("tools") or [], params["mapping"]))
        proposed = params.get("slots")
        if proposed and [str(w) for w in proposed] != words:     # the file changed since an AI or MCP client proposed
            raise PrinterError(tr("{name}: “{file}” changed since the proposal. Please ask again.",
                                  name=driver.state.name, file=name))
        heads = await plugins.settle(driver.mapped_heads(mappings))
        if heads:                       # check the heads this start uses, not those the file would use (as send_file)
            report = await self.analyze_printer_file(printer_id, name, data, heads=heads)
        if not forced and report.get("verdict") == "fehler":
            errors = [f["text"] for f in report.get("findings") or [] if f.get("level") == "fehler"]
            raise CheckBlocked(tr("{name}: print not started – the G-code check found errors: {errors}",
                                  name=driver.state.name, errors=" ".join(errors[:3]) or "?"), "gcode_check")
        if self._stop_epoch != epoch:
            raise PrinterError(tr("{name}: emergency stop while the file was being checked – it was not started.",
                                  name=driver.state.name))
        await driver.start_print(name, mappings=mappings, leveling=bool(params.get("leveling")),
                                 plate=report.get("plate"),
                                 flow_cali=bool(params.get("flow_cali")) and driver.state.can_flow_cali)
        self._note_heads(printer_id, name, heads)
        return words

    def _note_heads(self, printer_id: str, filename: str, heads: dict[int, int] | None) -> None:
        """Remembers the heads a start put the file's filaments on (a map table), for the spools charged when the
        print ends; a start without a map table forgets them."""
        if heads:
            self._start_heads[printer_id] = (filename, dict(heads))
        else:
            self._start_heads.pop(printer_id, None)

    def _started_heads(self, printer_id: str, job: dict | None) -> dict[int, int] | None:
        """The heads of the print that just ended, if AMPI started its file with a map table (None: filament n
        printed with head n, as the printer does without one)."""
        started = self._start_heads.pop(printer_id, None)
        if started is None or job is None:
            return None
        names = [str(name or "").replace("\\", "/").rsplit("/", 1)[-1] for name in (started[0], job.get("file"))]
        return started[1] if names[0] == names[1] else None

    async def _check_before_print(self, driver: PrinterDriver, printer_id: str, filename: str) -> None:
        """Refuses a print start when the G-code check finds errors or cannot read the file."""
        name = driver.state.name
        if driver.start_check_mode(filename) == "unchecked":
            raise CheckBlocked(tr("{name}: AMPI could not check this file: the printer cannot read it back, so the "
                                  "G-code check did not run. Print it anyway?", name=name), "unchecked")
        try:
            data = await driver.download(filename)
        except NotSupported:
            raise CheckBlocked(tr("{name}: files on this printer cannot be checked before printing. Check the file "
                                  "under G-code check first.", name=name), "unchecked") from None
        report = await self.analyze_printer_file(printer_id, filename, data)
        errors = [f["text"] for f in report.get("findings") or [] if f.get("level") == "fehler"]
        if report.get("verdict") == "fehler":
            raise CheckBlocked(tr("{name}: print not started – the G-code check found errors: {errors}",
                                  name=name, errors=" ".join(errors[:3]) or "?"), "gcode_check")

    async def review_gcode(self, report: dict) -> dict:
        return await self.assistant.review(summary_for_ai(report))

    # --- Print costs ---------------------------------------------------
    def priced_spool(self, data: object) -> object:
        """A spool from the filament page: a price without a currency is in the currency of the print costs now."""
        if isinstance(data, dict) and data.get("price") not in (None, "") and not data.get("price_currency"):
            data["price_currency"] = (self.config.get("costs") or {}).get("currency") or "EUR"
        return data

    def _spool_prices(self, printer_id: str, report: dict) -> dict[int, float]:
        """Price per kg, in the currency of the print costs, of the spool each filament of a checked file would print
        from, where the spool's price is known: the slot the driver proposes, else the only slot of the printer, else
        the head the slicer chose. A filament whose slot is not known keeps the price list."""
        driver = self.drivers.get(printer_id)
        if driver is None:
            return {}
        settings = self.config.get("costs") or {}
        cur, rates = settings.get("currency") or "EUR", settings.get("rates") or {}
        slots = [f.slot for f in driver.state.filaments]
        tools = [t for t in report.get("tools") or [] if isinstance(t, dict)]
        proposal = report.get("slot_proposal") if isinstance(report.get("slot_proposal"), dict) else {}
        prices: dict[int, float] = {}
        for tool in tools:
            try:
                index = int(tool.get("index") or 0)
            except (TypeError, ValueError):
                continue
            pick = proposal.get(str(index))
            if pick:
                slot = driver.proposal_slot(str(pick))
            elif len(slots) == 1:
                slot = slots[0]
            elif isinstance(tool.get("head"), int):
                slot = str(tool["head"])
            else:
                continue
            spool = self.spools.in_slot(printer_id, slot) if slot in slots else None
            price, net = (spool or {}).get("price"), (spool or {}).get("net_weight") or 1000.0
            if not (isinstance(price, (int, float)) and price > 0 and net > 0):
                continue
            try:
                price = costs.convert(price, spool.get("price_currency") or cur, cur, rates)
            except ValueError:                    # a currency AMPI no longer knows: taken as it is
                pass
            prices[index] = price / net * 1000.0
        return prices

    def cost_estimate(self, report: dict, quantity: object = 1, currency: str | None = None,
                      overrides: dict | None = None) -> dict:
        """What printing a checked file costs (costs.py), with the prices under Settings → Print costs, the price of
        the spool each filament comes from where it is known, and one image check per check interval while it prints
        when the image recognition watches this printer."""
        printer_id = str(report.get("printer_id") or "")
        driver = self.drivers.get(printer_id)
        state = driver.state if driver is not None else None
        vision = self.config.get("vision") or {}
        interval = vision.get("interval_s") if vision.get("enabled") and state is not None and state.camera else None
        try:
            pieces = max(1, min(10000, int(quantity or 1)))
        except (TypeError, ValueError):
            pieces = 1
        estimate = costs.estimate(
            report, self.config.get("costs") or {}, printer_id=printer_id,
            model=(state.model if state is not None and state.model else "") or str(report.get("printer_model") or ""),
            spool_prices=self._spool_prices(printer_id, report), ai_interval_s=interval, quantity=pieces,
            currency=currency or None, overrides=overrides if isinstance(overrides, dict) else None)
        return {**estimate, "currencies": list(costs.CURRENCIES)}

    def cost_info(self) -> dict:
        """What Settings → Print costs shows: the settings, the currencies and, per printer, the researched values of
        its model in the settings currency (the placeholders of its empty fields)."""
        settings = self.config.get("costs") or {}
        plain = {**settings, "printers": {}}
        printers = {}
        for p in self.config.get("printers") or []:
            state = self.states.get(p["id"])
            model = (state.model if state is not None and state.model else "") or str(p.get("model") or "")
            profile = costs.printer_costs(plain, p["id"], model)
            printers[p["id"]] = {"name": profile["name"] if profile["key"] else "",
                                 **{k: round(profile[k], 4) for k in costs.PRINTER_FIELDS}}
        return {"settings": settings, "currencies": list(costs.CURRENCIES), "symbols": dict(costs.SYMBOLS),
                "printers": printers}

    def with_cost(self, report: dict) -> dict:
        """The check report with its print costs; a cost that cannot be worked out never breaks the check."""
        try:
            report["cost"] = self.cost_estimate(report)
        except Exception:
            log.exception("Print costs of %s", report.get("file") or "?")
            report["cost"] = None
        return report

    # --- Conversation -------------------------------------------------
    async def chat(self, text: str, speak: bool = True) -> dict:
        user = {"role": "user", "text": text, "ts": time.time()}
        self.chat_log.append(user)
        await self.broadcast({"type": "chat", "message": user})
        async with self._chat_lock:
            try:
                result = await self.assistant.ask(text)
                reply, provider, ok = result["text"], result["provider"], True
                images, choices = result.get("images") or [], result.get("choices")
                cards = {k: result[k] for k in ("setup", "issue") if result.get(k)}
            except Exception as exc:
                reply, provider, ok = tr("The AI is not reachable right now: {error}", error=exc), "", False
                images, choices, cards = [], None, {}
        answer = {"role": "assistant", "text": reply, "ts": time.time(), "ok": ok, "provider": provider}
        if images:                                # camera images the assistant looked at, shown with its answer
            answer["images"] = images
        if choices:                               # its question (ask_user): the chat shows the answers as buttons
            answer["choices"] = choices
        answer.update(cards)                      # setup cards and a GitHub draft, shown under the answer
        self.chat_log.append(answer)
        await self.broadcast({"type": "chat", "message": answer})
        if ok and speak and reply and self.config.get("announce", "speak_chat_replies"):
            asyncio.get_running_loop().create_task(self.say(reply, kind="chat"))
        return answer

    # --- Building blocks --------------------------------------------------
    def _discover_plugins(self) -> None:
        """Looks for building blocks again: the plugin folder in the data directory and the installed packages.
        Only plugin.json is read, so nothing of a plugin runs here; and a folder AMPI cannot even read is only
        logged – AMPI has to start and Settings has to answer whatever a user copied in."""
        try:
            plugins.REGISTRY.discover(self.data_dir / "plugins")
        except Exception as exc:            # a broken plugin folder may never break AMPI
            log.warning("Looking for building blocks failed: %s", exc)

    def plugins_overview(self) -> dict:
        """What Settings shows under "Building blocks": the plugin API of this AMPI, the folder where the
        plugins go, and every building block found – with the reason when it cannot be used."""
        return {"api": plugins.API_VERSION_TEXT, "folder": str(self.data_dir / "plugins"),
                "isolation": plugin_process.system_level(), "plugins": plugins.REGISTRY.describe()}

    async def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> dict:
        return await self.set_plugin(plugin_id, enabled=enabled)

    async def set_plugin(self, plugin_id: str, enabled: bool | None = None, runtime: str | None = None) -> dict:
        """Switches one building block on or off and chooses where it runs ("process" or "inprocess", only what its
        manifest allows; built-ins always run in AMPI), then reconnects what needs it. Only the web API with the full
        access token gets here, which is what starting a building block takes."""
        plugin = plugins.REGISTRY.get(plugin_id)
        if plugin is None:
            raise ValueError(tr("Unknown building block: {id}.", id=plugin_id))
        settings = copy.deepcopy(self.config.get("plugins") or {})
        current = dict(settings.get(plugin_id) or {}) if isinstance(settings.get(plugin_id), dict) else {}
        if enabled is not None:
            current["enabled"] = bool(enabled)
        if runtime is not None:
            if plugin.source == "builtin" or runtime not in plugin.manifest.runtime:
                name = tr_marked(plugin.manifest.name) if plugin.source == "builtin" else plugin.manifest.name
                raise ValueError(tr("The building block “{name}” cannot run there.", name=name))
            current["runtime"] = runtime
        settings[plugin_id] = current
        self.config.update({"plugins": settings})
        await self._plugins_changed()
        return next(item for item in plugins.REGISTRY.describe() if item["id"] == plugin_id)

    async def rescan_plugins(self) -> dict:
        """Looks for building blocks again: the plugin folder and the installed packages. Nothing is imported,
        so this stays safe with a plugin a user just copied in."""
        self._discover_plugins()
        await self._plugins_changed()
        return self.plugins_overview()

    async def _plugins_changed(self) -> None:
        """Everything that uses a building block follows a switch or a rescan: the printers are rebuilt (which
        configures the registry), AI providers built from the old state are forgotten, and the browsers get a fresh
        client message, so none keeps using a voice building block that was just switched off. Processes of blocks
        that were switched off, moved into AMPI's process or found anew (a search reloads their code) are stopped."""
        await self.reload_printers()
        await plugin_process.HOSTS.reconcile(plugins.REGISTRY)
        self.assistant.reset()
        await self.broadcast({"type": "client", "client": self.client_config()})
        asyncio.get_running_loop().create_task(self.probe_ai())     # an AI building block came or went

    # --- ChatGPT sign-in (openai_oauth.py) ----------------------------------
    async def start_chatgpt_login(self, profile_id: str | None = None) -> str:
        """Starts a sign-in on this host's loopback address (the settings page opens the returned address) and
        waits for the callback in the background. A second call cancels the attempt that is still running.
        Returns the address for the browser only: it carries the state and PKCE challenge, so it is never logged."""
        from .. import openai_oauth

        lock = self.__dict__.setdefault("_chatgpt_start_lock", asyncio.Lock())
        async with lock:        # two quick clicks: the second waits, then cancels the first instead of "port in use"
            self.cancel_chatgpt_login()
            auth = openai_oauth.manager()
            attempt = await auth.start_login(profile_id, port=openai_oauth.DEFAULT_PORT)
            task = asyncio.create_task(self._finish_chatgpt_login(attempt), name="ampi-chatgpt-login")
            self.chatgpt_login = {"attempt": attempt, "task": task, "done": False, "profile": profile_id,
                                  "result": None, "error": None}
        log.info("ChatGPT sign-in started (%s)", "new account" if profile_id is None else profile_id)
        return attempt.url

    async def _finish_chatgpt_login(self, attempt) -> None:
        """Waits for the callback and records the outcome in the hub: the new profile id, or an error text."""
        error: str | None = None
        result: str | None = None
        try:
            result = await attempt.wait()
        except asyncio.CancelledError:
            # the sign-in was cancelled from the settings page (or AMPI stops): the attempt is over; record it
            attempt.cancel()
            if attempt.done:
                error = tr("ChatGPT sign-in was cancelled.")
            raise
        except openai_oauth.AuthError as exc:
            error = exc.message
        except Exception:           # noqa: BLE001 - a broken callback ends the attempt, it must not stay "running"
            error = tr("ChatGPT sign-in failed.")
            log.debug("ChatGPT sign-in failed", exc_info=True)
        finally:
            current = self.chatgpt_login
            # a cancelled old attempt must not overwrite the outcome of the attempt that replaced it
            if current is not None and current.get("attempt") is attempt:
                current.update(done=True, result=result, error=error)
                if result is not None:
                    log.info("ChatGPT sign-in finished: profile %s", result)
                elif error:
                    log.info("ChatGPT sign-in did not finish: %s", error)

    def cancel_chatgpt_login(self) -> bool:
        """Ends the running sign-in attempt (its listener closes at once); True when there was one."""
        current = self.chatgpt_login
        if current is None or current.get("done"):
            return False
        attempt = current["attempt"]
        # the attempt closes its loopback listener at once, and whoever waits on it gets "cancelled"
        attempt.cancel()
        task = current.get("task")
        if task is not None and not task.done() and task is not asyncio.current_task():
            # a task already waiting ends at once and records the outcome; one that was still starting its wait
            # runs on into the cancelled attempt and catches the cancellation there
            asyncio.get_running_loop().call_soon(task.cancel)
        return True

    def chatgpt_login_status(self) -> dict:
        """The part of the sign-in the settings page polls: running, and how the last attempt ended."""
        current = self.chatgpt_login
        if current is None:
            return {"active": False, "profile": None, "result": None, "error": None}
        active = not current["done"] and not current["attempt"].done
        # once the attempt is over the waiting task records result or error on its next step
        return {"active": active, "profile": current["profile"] if active else None,
                "result": current["result"], "error": current["error"]}

    async def chatgpt_logout(self, profile_id: str) -> dict:
        """Signs the account out: revokes the refresh token at the issuer and clears the saved tokens."""
        from .. import openai_oauth

        if not isinstance(profile_id, str) or not profile_id.strip():
            raise openai_oauth.AuthError(tr("Unknown ChatGPT profile."), "unknown_profile")
        revoked = await openai_oauth.manager().logout(profile_id.strip())
        return {"revoked": bool(revoked)}

    # --- Language -----------------------------------------------------
    async def set_language(self, setting: str) -> dict:
        """Switches the server language ("de", "en" or "auto"). Stored events keep their text."""
        code = i18n.resolve(setting)
        self.config.update({"general": {**self.config.get("general"), "language": setting},
                            "stt": {**self.config.get("stt"), "language": code}})
        i18n.set_language(setting)
        self.assistant.reset()
        for driver in list(self.drivers.values()):
            driver.refresh()          # rebuild labels (heaters, fans …) in the new language
        client = self.client_config()
        await self.broadcast({"type": "client", "client": client})
        return client

    # --- Browser connections ------------------------------------------
    def _config_written(self) -> None:
        """Tells the open pages that the settings changed: a settings page loads them again before it saves."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:            # written before the server runs, e.g. the first access token
            return
        loop.create_task(self.broadcast({"type": "config", "revision": self.config.revision}))

    def client_config(self) -> dict:
        tts, stt = self.config.get("tts"), self.config.get("stt")
        return {"tts_provider": tts.get("provider"), "browser_voice": tts.get("browser_voice", ""),
                "stt_provider": stt.get("provider"), "stt_language": stt.get("language") or i18n.get_language(),
                "speak_chat_replies": self.config.get("announce", "speak_chat_replies"),
                "ai_enabled": self.config.get("ai", "enabled"),
                "ai_ready": self.assistant.ready,
                # the setup assistant opens by itself until it was finished or skipped, while no printer is set up
                "setup_open": not self.config.get("setup", "done") and not self.config.get("printers"),
                "language": i18n.get_language(), "language_setting": self.config.get("general", "language")}

    def hello(self, level: str = "full") -> dict:
        """The first WebSocket message. A page with a monitoring token gets empty chat, pending actions and spool
        questions (see MONITOR_MESSAGES)."""
        for state in self.states.values():
            state.job = (self.jobs.current(state.id) or {}).get("uid", "")
        full = level == "full"
        return {"type": "hello", "states": [s.to_dict() for s in self.states.values()],
                "events": list(self.events)[-80:], "chat": list(self.chat_log) if full else [],
                "pending": [p.to_dict() for p in self.pending.values()] if full else [],
                "undo": self.undo_list() if full else [],
                "client": self.client_config(),
                "spool_questions": self.spool_watch.list() if full else [],
                "lightshow": self.lightshow.status(),
                "update": self.updater.status}

    @staticmethod
    def visible(message: dict, level: str) -> bool:
        """Whether a WebSocket message goes to a page with this access level."""
        if level == "full":
            return True
        return message.get("type") in MONITOR_MESSAGES and not (
            message.get("type") == "say" and message.get("kind") == "chat")    # a spoken chat answer is chat

    async def broadcast(self, message: dict) -> None:
        for ws, level in list(self.clients.items()):
            if not self.visible(message, level):
                continue
            try:
                await ws.send_json(message)
            except Exception:
                self.clients.pop(ws, None)
