"""Material profiles and preheating: one confirmation heats head and bed for the loaded filament.

Profiles live in the configuration (Settings → Materials). The defaults are generic values derived from
manufacturers' data sheets; everyone can change them and add own materials (e.g. TPU Silk).

Materials such as ABS can have a heat soak: the bed alone heats for a while so an enclosed build chamber
warms up before printing (less warping). The nozzle stays as it is, the print start heats it.

Lifecycle of a preheat: heating (or soak) → ready (announced) → hold → heaters off, if no print started.
A print start, the printer switching the heaters off or "heaters off" ends it earlier.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .i18n import tr
from .materials import DEFAULT_HOLD_MIN, find_profile
from .materials import key as _key
from .model import ACTIVE, Heater, PrinterState
from .monitor import Event
from .printers.base import PrinterError

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger(__name__)

MAX_HEATUP_S = 20 * 60         # heating that has not reached its targets by then counts as done anyway
REACHED_C = 3.0                # a heater this close below its target counts as heated up


@dataclass
class Plan:
    printer_id: str
    name: str                     # printer name
    material: str                 # as loaded or asked for, e.g. "PLA Matte"
    profile: dict
    head: Heater | None
    nozzle_target: float          # 0 = leave the nozzle as it is (heat soak)
    bed: Heater | None
    bed_target: float
    soak_s: float
    soak_available_min: int = 0   # heat soak this printer could do with this profile (the UI offers it)
    limited: list[str] = field(default_factory=list)

    @property
    def targets(self) -> dict[str, float]:
        out = {}
        if self.bed is not None and self.bed_target:
            out[self.bed.id] = self.bed_target
        if self.head is not None and self.nozzle_target:
            out[self.head.id] = self.nozzle_target
        return out

    @property
    def description(self) -> str:
        what = self.material if _key(self.material) == _key(self.profile["name"]) else \
            tr("{material}, profile {profile}", material=self.material, profile=self.profile["name"])
        if self.soak_s:
            text = tr("{name}: heat {bed} to {bed_target:.0f} °C and hold it {minutes:.0f} min so the build chamber "
                      "warms up ({material})", name=self.name, bed=self.bed.label, bed_target=self.bed_target,
                      minutes=self.soak_s / 60, material=what)
        elif self.head is not None and self.bed is not None and self.bed_target:
            text = tr("{name}: preheat {head} to {nozzle:.0f} °C and {bed} to {bed_target:.0f} °C ({material})",
                      name=self.name, head=self.head.label, nozzle=self.nozzle_target, bed=self.bed.label,
                      bed_target=self.bed_target, material=what)
        else:
            text = tr("{name}: preheat {head} to {nozzle:.0f} °C ({material})", name=self.name,
                      head=self.head.label, nozzle=self.nozzle_target, material=what)
        return " ".join([text, *self.limited])


def _nozzle(state: PrinterState, wanted: str) -> Heater:
    nozzles = [h for h in state.heaters if h.kind == "nozzle" and h.settable]
    if wanted:
        heater = state.find_heater(wanted)
        if heater is None or heater not in nozzles:
            raise PrinterError(tr("{name} has no print head '{head}'.", name=state.name, head=wanted))
        return heater
    if not nozzles:
        raise PrinterError(tr("{name} has no print head that AMPI can heat.", name=state.name))
    return next((h for h in nozzles if h.label == state.active_tool), nozzles[0])


def loaded_material(state: PrinterState, head: Heater, profiles: list[dict]) -> str:
    """The filament in the given head: the head's own filament (tool changer), the tray loaded into the nozzle
    (Bambu AMS) or the only material that is present. Empty if that is not clear."""
    present = [f for f in state.filaments if f.material and f.present is not False]
    own = next((f for f in present if head.label in (f.label, f.head)), None)
    if own is None:
        own = next((f for f in present if f.loaded), None)
    if own is not None:
        return own.material
    kinds = set()
    for f in present:                      # e.g. an AMS with only PLA in it: then it is PLA, whichever tray
        profile = find_profile(profiles, f.material)
        kinds.add(profile["name"] if profile else _key(f.material))
    return present[0].material if len(kinds) == 1 else ""


def preheat_unavailable(state: PrinterState) -> str | None:
    """Why no preheat is possible right now, or None while the printer is idle.

    The single source of truth for the idle rule: make_plan() raises it for a real preheat,
    the preheat-plan preview answers 200 with it (a busy printer is the expected case when
    the control tab opens, not an error), and the UI only shows the text it gets.
    """
    if not state.online or state.status in (*ACTIVE, "busy", "offline"):
        return tr("{name}: preheating is only possible while the printer is idle.", name=state.name)
    return None


def make_plan(state: PrinterState, profiles: list[dict], params: dict) -> Plan:
    name = state.name
    if reason := preheat_unavailable(state):
        raise PrinterError(reason)
    head = _nozzle(state, str(params.get("head") or "").strip())
    material = str(params.get("material") or "").strip() or loaded_material(state, head, profiles)
    if not material:
        loaded = sorted({f.material for f in state.filaments if f.material and f.present is not False})
        raise PrinterError(tr("{name}: which material? Loaded: {loaded}. Profiles: {profiles}.", name=name,
                              loaded=", ".join(loaded) or tr("unknown"),
                              profiles=", ".join(p["name"] for p in profiles)))
    profile = find_profile(profiles, material)
    if profile is None:
        raise PrinterError(tr("No material profile for {material}. Add it under Settings → Materials.",
                              material=material))
    bed = next((h for h in state.heaters if h.kind == "bed" and h.settable), None)
    # A heat soak only makes sense where there is a build chamber to warm up
    enclosed = any(h.kind == "chamber" for h in state.heaters)
    soak_min = profile["soak_min"] if enclosed and bed is not None and profile["bed"] else 0
    soak = params.get("soak", True) not in (False, 0, "0", "false", "no")
    soak_s = soak_min * 60.0 if soak else 0.0
    plan = Plan(state.id, name, material, profile, head, 0.0 if soak_s else float(profile["nozzle"]),
                bed, float(profile["bed"]) if bed is not None else 0.0, soak_s, soak_min)
    for heater, attr in ((head, "nozzle_target"), (bed, "bed_target")):
        limit = heater.max_temp if heater is not None else None
        if limit and getattr(plan, attr) > limit:
            setattr(plan, attr, float(limit))
            plan.limited.append(tr("({heater} limited to {limit:.0f} °C, the printer's maximum)",
                                   heater=heater.label, limit=limit))
    if not plan.targets:
        raise PrinterError(tr("Profile {profile} has no temperatures to preheat.", profile=profile["name"]))
    return plan


class Preheater:
    """Follows running preheats: announces when they are ready and switches the heaters off again."""

    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.active: dict[str, dict] = {}

    @property
    def hold_s(self) -> float:
        return float(self.hub.config.get("materials", "hold_min", default=DEFAULT_HOLD_MIN)) * 60

    async def start(self, plan: Plan) -> None:
        """Heats and then follows the preheat. If a command fails part-way, the heaters already sent are set back
        to 0, so nothing heats without AMPI watching it. (The preheat is registered only afterwards: registered
        first, the tick could see a target still at 0 between two commands and end it as "switched off".)"""
        driver = self.hub.driver(plan.printer_id)
        sent: list[str] = []
        try:
            for heater_id, target in plan.targets.items():
                sent.append(heater_id)               # before the await: a failed command may still have arrived
                await driver.set_temperature(heater_id, target)
            # Klipper switches idle heaters off after its idle_timeout (5 min on the U1): ask for the whole preheat
            await driver.keep_heaters_on(plan.soak_s + MAX_HEATUP_S + self.hold_s)
        except Exception as exc:
            still_on = await self._undo(driver, sent)
            if not still_on:
                raise
            # Not even switching back off worked (connection gone?): keep these heaters on the list, so the tick
            # goes on trying to switch them off instead of leaving them heating unwatched
            now = time.time()
            self.active[plan.printer_id] = {
                "material": plan.material, "profile": plan.profile["name"], "targets": plan.targets,
                "phase": "ready", "started": now, "until": now, "aborted": True, "off_failed": True}
            labels = {h.id: h.label for h in (plan.head, plan.bed) if h is not None}
            raise PrinterError(tr("{error} Still switched on: {heaters}. AMPI keeps trying to switch them off – check "
                                  "the printer.", error=exc, heaters=", ".join(labels.get(i, i) for i in still_on))
                               ) from exc
        now = time.time()
        self.active[plan.printer_id] = {
            "material": plan.material, "profile": plan.profile["name"], "targets": plan.targets,
            "phase": "soak" if plan.soak_s else "heating", "started": now,
            "until": now + plan.soak_s if plan.soak_s else now + MAX_HEATUP_S}
        self._publish(plan.printer_id)

    @staticmethod
    async def _undo(driver, heater_ids: list[str]) -> list[str]:
        """Sets these heaters back to 0 after a failed start; returns those that could not be switched off."""
        still_on = []
        for heater_id in heater_ids:
            try:
                await driver.set_temperature(heater_id, 0)
            except Exception as exc:
                still_on.append(heater_id)
                log.warning("Heater %s not switched off after a failed preheat: %s", heater_id, exc)
        try:
            await driver.end_heat_hold()
        except Exception as exc:
            log.debug("Idle timeout not restored after a failed preheat: %s", exc)
        return still_on

    async def stop(self, printer_id: str) -> bool:
        """Ends a preheat without a message (heaters off, print started, printer gone). False if none was running."""
        if self.active.pop(printer_id, None) is None:
            return False
        self._publish(printer_id)
        driver = self.hub.drivers.get(printer_id)
        if driver is not None:
            try:
                await driver.end_heat_hold()
            except Exception as exc:
                log.debug("Idle timeout of %s not restored: %s", printer_id, exc)
        return True

    def _publish(self, printer_id: str) -> None:
        state = self.hub.states.get(printer_id)
        if state is None:
            return
        entry = self.active.get(printer_id)
        shown = entry is not None and not entry.get("aborted")      # a failed start is not "preheated" in the UI
        state.preheat = {k: entry[k] for k in ("material", "profile", "phase", "until")} if shown else None
        self.hub._on_state(state)

    async def tick(self, now: float) -> None:
        for printer_id, entry in list(self.active.items()):
            state = self.hub.states.get(printer_id)
            if state is None or state.status in ACTIVE:
                await self.stop(printer_id)          # printer removed, or the print has started: nothing to do
                continue
            if not state.online:
                continue                             # connection lost: keep watching, switch off once it is back
            heaters = {h.id: h for h in state.heaters}
            # After a failed start some targets may never have arrived: switch off regardless of what they show
            if not entry.get("aborted") and any(not (heaters.get(hid) and heaters[hid].target)
                                                for hid in entry["targets"]):
                await self.stop(printer_id)
                await self._event(state, "preheat_end", tr("{name}: preheating ended – the printer switched the "
                                                           "heating off.", name=state.name))
                continue
            if entry["phase"] in ("heating", "soak"):
                reached = all((heaters[hid].actual or 0) >= target - REACHED_C
                              for hid, target in entry["targets"].items())
                if (entry["phase"] == "heating" and reached) or now >= entry["until"]:
                    entry["phase"], entry["until"] = "ready", now + self.hold_s
                    self._publish(printer_id)
                    await self._event(state, "preheat_ready", self._ready_text(state, entry, reached),
                                      "info" if reached else "warn")
            elif now >= entry["until"]:
                # Switch off first and end the preheat only when that worked: a failure is reported once and
                # tried again with every tick instead of being forgotten
                try:
                    await self.hub.driver(printer_id).heaters_off()
                except Exception as exc:
                    from .printers.base import NotSupported
                    if isinstance(exc, NotSupported):
                        await self.stop(printer_id)
                        await self._event(state, "preheat_end", tr("{name}: {error}", name=state.name, error=exc),
                                          "warn")
                        continue
                    log.info("%s: heaters not switched off after preheating: %s", state.name, exc)
                    if not entry.get("off_failed"):
                        entry["off_failed"] = True
                        await self._event(state, "preheat_end", tr(
                            "{name}: the heaters could not be switched off after preheating ({error}). AMPI keeps "
                            "trying – please check the printer.", name=state.name, error=exc), "warn")
                    continue
                if not await self.stop(printer_id):
                    continue                         # someone switched off meanwhile: that already told the user
                if entry.get("aborted"):
                    await self._event(state, "preheat_end", tr(
                        "{name}: the heaters of the failed preheat are switched off now.", name=state.name))
                else:
                    await self._event(state, "preheat_end", tr(
                        "{name}: no print within {minutes:.0f} min after preheating – heaters switched off.",
                        name=state.name, minutes=self.hold_s / 60))

    @staticmethod
    def _ready_text(state: PrinterState, entry: dict, reached: bool) -> str:
        # The chamber is listed too: after a heat soak it is the temperature that matters
        temps = ", ".join(f"{h.label} {h.actual:.0f} °C" for h in state.heaters
                          if h.actual is not None and (h.id in entry["targets"] or h.kind == "chamber"))
        if not reached:
            return tr("{name}: preheating for {material} has not reached its temperatures ({temps}).",
                      name=state.name, material=entry["material"], temps=temps)
        return tr("{name}: preheated for {material} ({temps}). Ready to print.", name=state.name,
                  material=entry["material"], temps=temps)

    async def _event(self, state: PrinterState, kind: str, text: str, severity: str = "info") -> None:
        await self.hub.handle_event(Event(state.id, state.name, kind, severity, text), state)
