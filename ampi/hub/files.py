"""File, slot and G-code check methods of the hub.

Mixin only, no behaviour here. Logs through ampi.hub (see .common).
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
from dataclasses import asdict

from .. import plugins
from ..gcode_check import DISPLAY_ONLY_SLOTS, analyze, summary_for_ai
from ..i18n import tr
from ..printers import NotSupported, PrinterDriver, PrinterError
from ..spools import spool_material

from .common import CheckBlocked, _base_name


class _FilesMixin:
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
            # the external spool ("ext") and an H2's ("ext-l", "ext-r"), which a start cannot use, are no AMS room
            slots = len([f for f in s.filaments if f.slot != "ext" and f.slot not in DISPLAY_ONLY_SLOTS]) or 1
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
