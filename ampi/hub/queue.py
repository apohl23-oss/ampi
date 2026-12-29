"""Print-queue methods -- mixin only, no behaviour here. Logs through ampi.hub (see .common)."""

from __future__ import annotations

import asyncio
import time

from .. import plugins, policy
from ..i18n import tr
from ..monitor import Event
from ..printers import PrinterDriver, PrinterError
from ..printqueue import check_copies, clean_reference

from .common import CheckBlocked, QUEUE_READY, no_trial, no_upload, upload_name


class _QueueMixin:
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
