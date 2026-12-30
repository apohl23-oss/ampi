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

from .. import backup, camera_advisor, costs, extensions, fixes, gcode_check, i18n, local_camera, openai_oauth, \
    plugin_process, plugins, policy
from ..assistant import Assistant
from ..calibrations import CalibrationLog
from ..camera import CameraFeeds
from ..colorimetry import ColourCatalogue
from ..config import MAX_LOCK_REASON, Config
from ..db import Database
from ..extensions.host import ExtensionHost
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

from .common import (
    STOP_LOCK_WAIT_S,
    _held_briefly,
    log,
    MOTION_ACTIONS, UNSAFE_OBJECT_ID, QUIET_ACTIONS,
    JOB_EVENTS, END_EVENTS, CAUGHT_UP,
    IMAGE_EVENTS, MAX_IMAGES, PENDING_TTL,
    UNDO_S, QUEUE_READY, QUEUE_START_GRACE_S,
    MAX_DELETE, EMERGENCY_WAIT_S, AI_PROBE_S,
    MONITOR_MESSAGES, CheckBlocked, UPLOAD_SUFFIXES,
    MAX_UPLOAD_NAME, _base_name, upload_name,
    PendingAction, in_quiet_hours, with_reaction,
    no_upload, no_trial
)
from .queue import _QueueMixin
from .printcosts import _PrintCostsMixin
from .files import _FilesMixin
from .events import _EventsMixin
from .blocks import _BlocksMixin
from .chatgpt import _ChatGPTMixin
from .clients import _ClientsMixin
from .printerstorage import _PrinterStorageMixin
from .actions import _ActionsMixin


class Hub(_QueueMixin, _PrintCostsMixin, _FilesMixin, _EventsMixin, _BlocksMixin, _ChatGPTMixin, _ClientsMixin, _PrinterStorageMixin, _ActionsMixin):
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
        self.extensions = ExtensionHost(self)      # the running extensions (ADR 0011); created with the hub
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
        self._stopping = False        # stop() has begun: a reload still holding the lock starts nothing new
        self._ext_rescan_pending = False   # a rescan waits inside the lock: discovery runs in the transaction

    # --- Lifecycle ----------------------------------------------------
    async def start(self) -> None:
        plugin_process.HOSTS.configure(data_dir=self.data_dir, hub=self)
        self._ext_rescan_pending = True          # discovered inside the first transaction, under the lock
        await self.reload_printers()
        self._tasks.append(asyncio.create_task(self._ticker(), name="ampi-ticker"))

    async def stop(self) -> None:
        self._stopping = True        # a reload holding the lock must not start drivers/extensions any more
        async with _held_briefly(self._reload_lock, STOP_LOCK_WAIT_S):   # serialised with a reload in progress
            self.cancel_chatgpt_login()         # the callback listener of a pending sign-in closes with AMPI
            if self.setup_jobs.task is not None:    # an installer AMPI started ends with it
                self.setup_jobs.task.cancel()
            try:                                # a running light show sets the lights back while drivers run
                await asyncio.wait_for(self.lightshow.stop(), 3)
            except Exception:
                log.debug("light show: not stopped in time", exc_info=True)
            for task in self._tasks:
                task.cancel()
            extensions_host = getattr(self, "extensions", None)
            if extensions_host is not None:
                await extensions_host.stop_all()    # extensions use the drivers, so they end before them
            await self.cameras.stop()           # the feeds use the drivers, so they end before them
            for driver in list(self.drivers.values()):
                await driver.stop()
            self.drivers.clear()
            await local_camera.stop_all()       # the capture programs of cameras on this computer
            await plugin_process.HOSTS.stop_all()   # building blocks in their own process end with AMPI

    async def reload_printers(self) -> None:
        """Brings the drivers in line with the settings. One reload at a time: the loops below wait for drivers
        to stop, and a second reload in between would find printers gone that its own list still holds.

        This is the one serialised transaction of ADR 0011, under _reload_lock: configure the registry, stop
        the extensions switched off / vanished / changed, reload the drivers, start the switched-on ones,
        then send the extension list."""
        async with self._reload_lock:
            if getattr(self, "_ext_rescan_pending", False):
                self._ext_rescan_pending = False
                self._discover_plugins()        # discovery mutates the registry: only inside the transaction
            plugins.REGISTRY.configure(self.config.get("plugins"))
            host = getattr(self, "extensions", None)
            stopped = await host.stop_unwanted() if host is not None else []
            if getattr(self, "_stopping", False):
                return                          # shutdown began: start nothing any more
            if host is not None and stopped:
                await host.send_list()          # removals reach the pages before a changed extension restarts
            try:
                await self._reload_printers()
                await self.cameras.restart()    # a replaced driver: its live camera connects again, viewers stay
            finally:
                # even when a driver failed to start, the extensions switched on now start and the
                # pages get the list -- the error then still propagates to the caller as before
                if host is not None and not getattr(self, "_stopping", False):
                    await host.start_new()
                    await host.send_list()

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
                old_driver = self.drivers.pop(pid)
                host = getattr(self, "extensions", None)
                if host is not None:
                    await host.driver_removed(pid, old_driver)   # extensions let go before the driver stops
                await old_driver.stop()
                self.states.pop(pid, None)
                self.monitor.forget(pid)
                self._block_reasons.pop(pid, None)
                self._block_classes.pop(pid, None)
        for pid, pcfg in wanted.items():
            if pid not in self.drivers:
                if getattr(self, "_stopping", False):
                    break                       # shutdown: do not start drivers any more
                driver = create_driver(copy.deepcopy(pcfg), self._on_state)
                self.drivers[pid] = driver
                self.states[pid] = driver.state
                self._block_reasons[pid] = unavailable_reason(pcfg)
                self._block_classes[pid] = driver_class(pcfg)
                await driver.start()
                host = getattr(self, "extensions", None)
                if host is not None:
                    await host.driver_added(pid, driver)         # extensions meet the new driver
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

    @staticmethod
    def _charged(tool: dict, share: float, left: dict[int, float], printed: dict[int, float] | None = None) -> float:
        """The grams of one filament to charge: its share of the print (of a cancelled print: what its layers up to
        the last one took, where the file tells, else the share), less what its skipped objects did not use."""
        index = int(tool.get("index") or 0)
        part = printed.get(index, share) if printed else share
        return tool["used_g"] * max(0.0, part - left.get(index, 0.0))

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
