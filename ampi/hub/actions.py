"""Action methods of the hub: locks, proposals and confirmations, describing and performing actions.

Mixin only, no behaviour here. Logs through ampi.hub (see .common).
"""

from __future__ import annotations

import asyncio
import time
import uuid

from .. import backup, fixes, policy
from ..config import MAX_LOCK_REASON
from ..i18n import tr
from ..printers import PrinterError

from .common import PENDING_TTL, PendingAction, UNDO_S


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
