"""A printer driver that talks to no printer at all: the template for AMPI building blocks.

This module is what a printer plugin's manifest points at (``entry`` in ``plugin.json``). It shows the whole
contract of a printer driver; the same class runs inside AMPI or in a process of its own (the manifest allows both):

* subclass :class:`ampi.printers.base.PrinterDriver`;
* set ``kind`` to the printer type from the manifest (the ``key`` of the building block);
* implement ``run()``, which fills ``self.state`` and calls ``self.publish()`` about once per second until the
  task is cancelled, and the commands AMPI can send to every printer;
* raise :class:`ampi.printers.base.NotSupported` for everything the printer cannot do.

Nothing here opens a network connection or touches a file. Everything a real driver would receive from its
printer is simulated in memory, so this file is safe to copy and start from. A real driver would replace the
simulation in ``run()`` with its protocol (HTTP, WebSocket, MQTT …), keep the same state model, and call
``publish()`` whenever the state changed.
"""

from __future__ import annotations

import asyncio

from ampi.model import Heater
from ampi.printers.base import NotSupported, PrinterDriver, check_target

# How often run() reports the state to AMPI and how much the simulated nozzle warms up per report.
PUBLISH_INTERVAL_S = 1.0
NOZZLE_STEP_C = 5.0
AMBIENT_C = 20.0

DEFAULT_GREETING = "Hello from a building block"


def _number(value, default: float) -> float:
    """A number from the settings, or the default. The settings page stores plugin fields as plain numbers."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class VirtualPrinter(PrinterDriver):
    """A printer that exists only in AMPI: one nozzle that slowly reaches its target temperature and one bed.

    It is deliberately small, but it follows the same rules as the drivers AMPI ships, so the web interface,
    the hub and the event log treat it like any other printer.
    """

    # The printer type this driver answers to. It must be the "key" of plugin.json, otherwise AMPI never
    # finds this class for a printer of that type.
    kind = "example-virtual"

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        # Settings from plugin.json's "fields", as the user entered them in the printer form. The defaults in
        # plugin.json and here should agree, because an older printer entry may miss a newer field.
        self.nozzle_target = _number(cfg.get("nozzle_target"), 0.0)
        self.greeting = str(cfg.get("greeting") or DEFAULT_GREETING)

        # The state model is vendor independent: every driver maps its own data onto it. A printer that cannot
        # list files or be controlled says so here, and the interface hides what would not work.
        self.state.can_list_files = False
        self.state.can_control = True
        self.state.heaters = [
            # id, label, kind, actual, target, settable, max_temp
            Heater(id="nozzle", label="Nozzle", kind="nozzle", actual=AMBIENT_C,
                   target=self.nozzle_target, settable=True, max_temp=300.0),
            Heater(id="bed", label="Bed", kind="bed", actual=AMBIENT_C,
                   target=0.0, settable=True, max_temp=120.0),
        ]

    # --- Lifecycle ----------------------------------------------------
    async def run(self) -> None:
        """Brings the printer online and reports about once per second until AMPI cancels the task.

        ``run()`` must not return on its own while the printer is reachable: AMPI retries with a growing delay
        when it does. Raising an exception means "connection lost"; being cancelled means AMPI stops the driver.
        """
        self.state.online = True
        self.state.status = "standby"            # a printer that is ready but not printing
        self.state.message = self.greeting       # a short line the card shows, e.g. a status from the printer
        self.publish()                           # report at once, so the card is not empty for a second

        while True:
            await asyncio.sleep(PUBLISH_INTERVAL_S)
            self._heat_one_step()
            self.publish()

    def _heat_one_step(self) -> None:
        """Moves the simulated nozzle towards its target, the way a real heater would: never past it."""
        nozzle = self.state.find_heater("nozzle")
        if nozzle is None or nozzle.actual is None or nozzle.target is None:
            return
        if nozzle.actual < nozzle.target:
            nozzle.actual = min(nozzle.target, nozzle.actual + NOZZLE_STEP_C)
        elif nozzle.actual > nozzle.target:
            nozzle.actual = max(nozzle.target, nozzle.actual - NOZZLE_STEP_C)

    async def close(self) -> None:
        """Releases what run() opened. This driver has nothing to release; a real one closes its session here."""
        self.state.online = False

    # --- Commands AMPI sends to every printer --------------------------
    async def set_temperature(self, heater_id: str, target: float) -> None:
        """Sets a heater's target in memory. The hub has already checked the range against the state."""
        heater, target = check_target(self.state, heater_id, target)
        heater.target = target
        # Remember the nozzle target, so a reconnect starts from what the user last asked for.
        if heater.kind == "nozzle":
            self.nozzle_target = target
        self.publish()

    async def heaters_off(self) -> None:
        """Switches every heater off: a target of 0 means "do not heat", not "cool down to 0 °C"."""
        for heater in self.state.heaters:
            if heater.settable:
                heater.target = 0.0
        self.nozzle_target = 0.0
        self.publish()

    async def pause(self) -> None:
        raise NotSupported("This example printer has nothing to pause.")

    async def resume(self) -> None:
        raise NotSupported("This example printer has no paused print to resume.")

    async def cancel(self) -> None:
        raise NotSupported("This example printer has no print to cancel.")

    async def set_fan(self, fan_id: str, speed: float) -> None:
        raise NotSupported("This example printer has no fan.")
