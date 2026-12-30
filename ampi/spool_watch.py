"""Spool detection: an AMS reports each tray's spool going out and in, and what a Bambu spool's RFID tag says.

A spool with a tag goes into the filament library on its own, or is found there again by its tag, and is assigned to
its tray. A spool without a tag cannot be told apart from another one, so AMPI asks which library spool it is.

A tray counts as emptied only once it has been empty for SPOOL_GONE_S: the firmware reports a tray empty for a few
seconds while its filament is being set, and swapping a spool takes longer than that."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from .i18n import tr
from .model import Filament, PrinterState
from .monitor import Event
from .speech import farbname

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger(__name__)

SPOOL_GONE_S = 15.0
CLOSE_COLOR = 60        # largest difference per colour channel for a spool entered by hand to match a tag's colour


def same_filament(spool: dict, f: Filament) -> bool:
    """Whether a spool entered by hand is the filament the tray reports: same material, colour about the same."""
    if str(spool.get("material") or "").strip().upper() != f.material.strip().upper():
        return False
    a, b = str(spool.get("color") or ""), f.color or ""
    if len(a) != 7 or len(b) != 7:
        return True
    try:
        return max(abs(int(a[i:i + 2], 16) - int(b[i:i + 2], 16)) for i in (1, 3, 5)) <= CLOSE_COLOR
    except ValueError:
        return True


def spool_from_tag(state: PrinterState, f: Filament) -> dict:
    """A library entry from what the tag and the tray say; the rest in percent, where the AMS measures it."""
    rf = f.rfid or {}
    weight = rf.get("weight") or 1000.0
    color = "" if rf.get("clear") else f.color      # a clear filament has no colour (its product name says so)
    color_name = farbname(color) if color else ""
    name = " ".join(x for x in (rf.get("vendor"), rf.get("name") or f.material, color_name) if x)
    return {"name": name, "vendor": rf.get("vendor") or "", "material": f.material, "color": color,
            "colors": f.colors, "color_type": f.color_type, "color_name": color_name,
            "diameter": rf.get("diameter") or 1.75, "net_weight": weight,
            "remaining": round(weight * f.remaining / 100) if f.remaining is not None else None,
            "printer_id": state.id, "slot": f.slot, "source": "rfid",
            "notes": f"RFID {rf['product']}" if rf.get("product") else ""}


class SpoolWatch:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        # What each tray held when last seen: tag ("" without one), empty_since, gone (taken out and dealt with),
        # previous (the library spool that was in it before)
        self.slots: dict[tuple[str, str], dict] = {}
        self.questions: dict[tuple[str, str], dict] = {}     # trays whose new spool has no tag: which one is it?
        self.clashes: set[tuple[tuple[str, str], str]] = set()   # (tray, tag) reported where the spool is not: logged
        self.clock = time.time

    def list(self) -> list[dict]:
        return sorted(self.questions.values(), key=lambda q: q["since"])

    def observe(self, state: PrinterState) -> bool:
        """Compares a printer's trays with what they held before; returns whether the filament library changed."""
        driver = self.hub.drivers.get(state.id)
        if not state.online or driver is None or not driver.detects_spools:
            return False
        changed = asked = False
        now = self.clock()
        for f in state.filaments:
            # External spools report no spool going out or in: the Bambu one ("ext") and a SwapTek head's ("ext-247")
            if f.slot == "ext" or f.slot.startswith("ext-") or f.present is None:
                continue
            key = (state.id, f.slot)
            seen = self.slots.get(key)
            if f.rfid:
                here = self.hub.spools.in_slot(*key)              # in memory: most reports change nothing
                if not here or here.get("tag") != f.rfid["tag"]:
                    changed |= self._tagged(state, f, first=seen is None)
                asked |= self.questions.pop(key, None) is not None
                self.slots[key] = {"tag": f.rfid["tag"], "empty_since": None, "gone": False, "previous": None}
            elif f.present:
                if seen is not None and (seen["gone"] or self._long_empty(seen, now)):
                    changed |= self._take_out(key, seen)
                    if key not in self.questions:
                        self.questions[key] = self._question(state, f, seen.get("previous"), now)
                        asked = True
                        self._event(state, tr("{name}: the spool in {slot} was changed – which one is it?",
                                              name=state.name, slot=f.label))
                self.slots[key] = {"tag": "", "empty_since": None, "gone": False, "previous": None}
            elif seen is None:
                self.slots[key] = {"tag": "", "empty_since": now, "gone": False, "previous": None}
            elif seen["empty_since"] is None:
                seen["empty_since"] = now
        if asked:
            self.send()
        return changed

    def tick(self, now: float) -> None:
        """A tray empty for long enough had its spool taken out: the spool leaves it, an open question goes."""
        changed = asked = False
        for key, seen in list(self.slots.items()):
            if key[0] not in self.hub.drivers:                 # the printer was removed
                self.slots.pop(key, None)
                asked |= self.questions.pop(key, None) is not None
            elif not seen["gone"] and self._long_empty(seen, now):
                changed |= self._take_out(key, seen)
                asked |= self.questions.pop(key, None) is not None
        if changed:
            self.hub.spools_changed()
        if asked:
            self.send()

    def resolve(self) -> None:
        """Somebody put a spool into an asking tray (here or in the library): the question is answered."""
        answered = [key for key in self.questions if self.hub.spools.in_slot(*key)]
        for key in answered:
            self.questions.pop(key, None)
        if answered:
            self.send()

    async def answer(self, printer_id: str, slot: str, spool_id) -> None:
        """Which library spool the new one is; None leaves the tray without one."""
        key = (str(printer_id), str(slot))
        if key not in self.questions:
            raise ValueError(tr("This question has been answered already."))
        if spool_id not in (None, ""):
            self.hub.spools.get(int(spool_id))                   # an unknown spool is an error, not a silent no
            self.hub.spools.assign(int(spool_id), *key)
        self.questions.pop(key, None)
        self.hub.spools_changed()
        await self.hub.broadcast({"type": "spool_questions", "questions": self.list()})

    def send(self) -> None:
        asyncio.get_running_loop().create_task(
            self.hub.broadcast({"type": "spool_questions", "questions": self.list()}))

    # --- Inside -------------------------------------------------------
    @staticmethod
    def _long_empty(seen: dict, now: float) -> bool:
        return seen["empty_since"] is not None and now - seen["empty_since"] >= SPOOL_GONE_S

    def _take_out(self, key: tuple[str, str], seen: dict) -> bool:
        """Once per emptied tray: its library spool leaves it and is remembered as the likely one to come back."""
        if seen["gone"]:
            return False
        seen["gone"] = True
        spool = self.hub.spools.take_out(*key)
        if spool is not None:
            seen["previous"] = spool["id"]
        return spool is not None

    def _tagged(self, state: PrinterState, f: Filament, first: bool) -> bool:
        spools, tag, key = self.hub.spools, f.rfid["tag"], (state.id, f.slot)
        spool = spools.find_tag(tag)
        if spool is None:
            here = spools.in_slot(*key)
            if first and here and not here.get("tag") and same_filament(here, f):
                # entered by hand before AMPI read the tag (or before this version): the entry gets the tag
                spools.set_tag(here["id"], tag)
                self._event(state, tr("{name}: the RFID tag in {slot} belongs to the spool “{spool}”.",
                                      name=state.name, slot=f.label, spool=here["name"]))
                return True
            spool = spools.create(spool_from_tag(state, f), tag=tag)
            self._event(state, tr("{name}: new spool “{spool}” in {slot}, added to the filament library.",
                                  name=state.name, spool=spool["name"], slot=f.label))
            return True
        if spool["archived"] or (spool["printer_id"], spool["slot"]) != key:
            if not spool["archived"] and self._still_reports(spool["printer_id"], spool["slot"], tag):
                # Two trays report one tag (two simulated printers do): the spool stays where it was first seen
                # instead of moving on every report – each move runs every printer's state again
                if (key, tag) not in self.clashes:
                    self.clashes.add((key, tag))
                    log.warning("%s %s reports the RFID tag of the spool in %s %s; the spool stays there",
                                state.id, f.slot, spool["printer_id"], spool["slot"])
                return False
            if spool["archived"]:
                spools.update(spool["id"], {"archived": 0})
            spools.assign(spool["id"], *key)
            self._event(state, tr("{name}: spool “{spool}” recognised in {slot}.",
                                  name=state.name, spool=spool["name"], slot=f.label))
            return True
        return False

    def _still_reports(self, printer_id, slot, tag: str) -> bool:
        """Whether a tray still holds the spool with this tag, by its printer's latest report (for the printer being
        looked at that is the report at hand, so a spool moved within one AMS follows at once)."""
        state = self.hub.states.get(str(printer_id or ""))
        if state is None or not state.online:
            return False
        return any(f.slot == slot and f.rfid and f.rfid.get("tag") == tag for f in state.filaments)

    @staticmethod
    def _question(state: PrinterState, f: Filament, previous, now: float) -> dict:
        return {"printer_id": state.id, "printer": state.name, "slot": f.slot, "label": f.label,
                "material": f.material, "color": f.color, "colors": f.colors, "color_type": f.color_type,
                "previous": previous, "since": now}

    def _event(self, state: PrinterState, text: str) -> None:
        asyncio.get_running_loop().create_task(
            self.hub.handle_event(Event(state.id, state.name, "spool_detected", "info", text), state))
