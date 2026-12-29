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
