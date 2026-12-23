"""A printer whose type has no usable building block: it stays in the list and says why.

Switching off a building block, an unknown printer type or a plugin that cannot be loaded must not make a
printer disappear: its settings stay, the card still shows the type it was configured with, and the reason
stands where the status usually does. Nothing here touches the network – there is nothing to reach.
"""

from __future__ import annotations

import asyncio

from .base import NotSupported, PrinterDriver


class UnavailablePrinter(PrinterDriver):
    """Stands in for a printer AMPI cannot drive right now, and tells the user what is missing."""

    kind = "unavailable"

    def __init__(self, cfg: dict, on_update, reason: str):
        super().__init__(cfg, on_update)
        self.reason = reason
        # The state keeps the configured type, so the interface still shows which printer this was meant to be.
        self.state.kind = str(cfg.get("type") or "moonraker")
        self._say_why()           # the hub sends its states before a driver starts, and they already must fit

    # --- Lifecycle ----------------------------------------------------
    def _say_why(self) -> None:
        """The state of a printer nothing can be done with: the reason stands where the status usually does."""
        self.state.online = False
        self.state.status = "offline"
        self.state.can_control = False
        self.state.can_list_files = False
        self.state.message = self.reason
        self.state.control_note = self.reason
        self.state.upload_note = self.reason    # sending and queueing name it too, not "cannot send files yet"

    def refresh(self) -> None:
        """The server language changed: say why again, in the new language."""
        from . import unavailable_reason      # here, not at the top: the package imports this module on first use
        self.reason = unavailable_reason(self.cfg) or self.reason
        self._say_why()
        self.publish()

    async def run(self) -> None:
        """States the reason, publishes it once and waits until stopped: no address, no retries."""
        self._say_why()
        self.publish()
        await asyncio.Event().wait()          # only stop() ends this, so _run_forever never retries

    # --- Commands -----------------------------------------------------
    def _refused(self) -> NotSupported:
        """Every command answers with the reason the printer is unavailable, never with a guess."""
        return NotSupported(self.reason)

    async def pause(self) -> None:
        raise self._refused()

    async def resume(self) -> None:
        raise self._refused()

    async def cancel(self) -> None:
        raise self._refused()

    async def set_temperature(self, heater_id: str, target: float) -> None:
        raise self._refused()

    async def set_fan(self, fan_id: str, speed: float) -> None:
        raise self._refused()

    async def heaters_off(self) -> None:
        raise self._refused()

    async def emergency_stop(self) -> None:
        raise self._refused()

    async def firmware_restart(self) -> None:
        raise self._refused()

    async def jog(self, axis: str, distance: float) -> None:
        raise self._refused()

    async def home(self) -> None:
        raise self._refused()

    async def extrude(self, heater_id: str, length: float) -> None:
        raise self._refused()

    async def set_speed(self, level: int) -> None:
        raise self._refused()

    async def set_light(self, on: bool) -> None:
        raise self._refused()

    async def skip_objects(self, ids: list[str]) -> None:
        raise self._refused()

    async def set_z_offset(self, offset: float) -> None:
        raise self._refused()

    async def set_auto_off(self, on: bool, minutes: int) -> None:
        raise self._refused()

    async def set_slot(self, slot: str, material: str, color: str) -> None:
        raise self._refused()

    async def list_files(self) -> list[dict]:
        raise self._refused()

    async def start_print(self, filename: str) -> None:
        raise self._refused()

    async def upload(self, filename: str, data: bytes) -> None:
        raise self._refused()

    async def download(self, filename: str) -> bytes:
        raise self._refused()

    async def list_storage(self, folders: list[str] | None = None) -> list[dict]:
        raise self._refused()

    async def delete_storage(self, paths: list[str]) -> list[str]:
        raise self._refused()

    async def read_storage(self, path: str):
        """Stays an async generator like the drivers', so the hub's download path fails the same way."""
        raise self._refused()
        yield b""


