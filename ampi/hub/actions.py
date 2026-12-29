"""Action methods of the hub: locks, proposals and confirmations, describing and performing actions.

Mixin only, no behaviour here. Logs through ampi.hub (see .common).
"""

from __future__ import annotations

import asyncio
import inspect
import time
import uuid

from .. import backup, fixes, plugins, policy
from ..config import MAX_LOCK_REASON
from ..i18n import tr, tr_marked
from ..model import ACTIVE, PrintObject, PrinterState, SPEED_MODES, can_heat
from ..monitor import Event
from ..preheat import make_plan
from ..printers import NotSupported, PrinterDriver, PrinterError
from ..printers.base import (CALIBRATION_READY, ControlResult, EmergencyStopResult, calibration_label, calibration_plate,
    check_auto_off, check_calibration, check_extrude, check_jog, check_level, check_prompt_answer, check_z_offset,
    plate_label)
from ..printqueue import check_copies

from .common import (CheckBlocked, MOTION_ACTIONS, PENDING_TTL, PendingAction, QUEUE_READY, QUIET_ACTIONS, UNDO_S,
    UNSAFE_OBJECT_ID, upload_name)


class _ActionsMixin:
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
        control_result = None
        if action == "pause":
            control_result = await driver.pause()
        elif action == "resume":
            guard = self._guard_for(printer_id, driver, "resume", source, params)
            if self._accepts_guard(driver, "resume"):
                control_result = await driver.resume(guard=guard)
            else:
                control_result = await driver.resume()
        elif action == "cancel":
            control_result = await driver.cancel()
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
        if isinstance(control_result, ControlResult) and control_result.outcome == "sent":
            await self._action_event(printer_id, driver.state.name, description, source, forced,
                                     text=control_result.message)
            return control_result.message
        if action in QUIET_ACTIONS and source == "user":   # jogging and the light would flood the event list; what
            return tr("Done: {action}.", action=description)  # an AI or MCP client switched is listed
        await self._action_event(printer_id, driver.state.name, description, source, forced)
        return tr("Done: {action}.", action=description)

    async def _action_event(self, printer_id: str, name: str, description: str, source: str, forced: bool,
                            text: str | None = None) -> None:
        if text is not None:
            record = Event(printer_id, name, "action", "info", text)
            self.events.append(record.to_dict())
            self.db.add_event(record.to_dict())
            self.webhooks.dispatch(record.to_dict())
            self.push.dispatch(record.to_dict())
            await self.broadcast({"type": "event", "event": record.to_dict()})
            return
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
