"""Event, report and announcement methods of the hub.

Mixin only, no behaviour here. Logs through ampi.hub (see .common).
"""

from __future__ import annotations

import asyncio
import copy
import time
import uuid
from datetime import datetime
from pathlib import Path

from .. import gcode_check
from ..gcode_check import HEAD_KINDS
from ..i18n import tr, tr_marked
from ..model import ACTIVE, PrinterState, can_heat
from ..monitor import Event, PRINTER_ACTIONS, short_name
from ..object_use import ObjectUse
from ..printers import NotSupported, PrinterDriver
from ..speech import sprechtext
from ..voice import synthesize

from .common import CAUGHT_UP, END_EVENTS, IMAGE_EVENTS, JOB_EVENTS, MAX_IMAGES, in_quiet_hours, log, with_reaction


class _EventsMixin:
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
                or state.status in (*ACTIVE, "busy", "offline", "unknown")):
            return []                       # "unknown" is not an end either: the next known status decides (B15)
        if state.status in CAUGHT_UP:
            kind, severity, text = CAUGHT_UP[state.status]
            self._ending.add(state.id)
            return [Event(state.id, state.name, kind, severity,
                          tr_marked(text, name=state.name, title=short_name(job["file"])), catch_up=True)]
        self.jobs.finish_unknown(state.id, time.time())     # ready again, outcome unknown: nothing is charged
        self._print_slots.pop(state.id, None)
        self._skips.pop(state.id, None)
        log.info("%s: the print %s ended while AMPI was not looking; result unknown.", state.name, job["file"] or tr("untitled"))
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
            # Counted before anything below waits (a camera picture, a reaction): meanwhile the queue's tick would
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
            # Spoken in a task of its own: a voice on another computer takes seconds per line, and a print added
            # over the REST API answered only once its line was spoken (five orders at once waited for each other).
            # The order stays: the task takes the voice lock in say() before any task started after it does.
            asyncio.get_running_loop().create_task(self.say(event.text, severity=event.severity))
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
