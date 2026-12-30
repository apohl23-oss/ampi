"""Simulated manual G-code terminal for the two built-in demo drivers (ADR 0010 step 10).

The demo answers from canned replies and never changes demo state: an ``M112`` answers ``ok`` like a
Marlin 1.0 board would (no halt, no reply beyond ``ok``) while the simulated printer keeps running.
It follows the same single-flight and recheck contract as a real driver (ADR 0010 section 1/3), so the
hub and the terminal page can be exercised against ``ampi serve --demo`` without hardware.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Callable

from .base import TerminalInfo, TerminalReply

# Every "terminal.*" error key this module can return, for step 13 to translate (F1).
TERMINAL_KEYS = ("terminal.busy",)

_TOKEN = re.compile(r"^\s*(?:N\d+\s*)?([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)
_M503 = (
    "echo:; Settings from demo storage:",
    "echo:  G21    ; Units in mm (mm)",
    "echo:; Filament settings: Disabled",
    "echo:  M200 D1.75",
    "echo:  M201 X3000.00 Y3000.00 Z100.00 E10000.00",
    "echo:  M204 P3000.00 R3000.00 T3000.00",
    "echo:  M205 B20000.00 S0.00 T0.00 J0.01",
    "echo:  M206 X0.00 Y0.00 Z0.00",
    "echo:  M301 P22.200017 I1.080565 D114.500000",
    "echo:  M304 P10.000000 I0.833584 D461.285714",
    "ok",
)


def _command_token(line: str) -> str:
    """The upper-case command token of one line (comment and checksum stripped), or "" when there is none."""
    text = line.split(";", 1)[0].split("*", 1)[0]
    match = _TOKEN.match(text)
    return match.group(1).upper() if match else ""


def _heater_values(driver) -> tuple[list[tuple[float, float]], tuple[float, float]]:
    """(actual, target) per nozzle plus the bed, from the demo state; room temperature when unknown."""
    nozzles: list[tuple[float, float]] = []
    bed = (24.0, 0.0)
    for heater in getattr(driver.state, "heaters", []) or []:
        actual = 24.0 if heater.actual is None else float(heater.actual)
        target = 0.0 if heater.target is None else float(heater.target)
        if heater.kind == "nozzle":
            nozzles.append((actual, target))
        elif heater.kind == "bed":
            bed = (actual, target)
    if not nozzles:  # state not refreshed yet: fall back to the demo driver's own temperature model
        temp, target_of = getattr(driver, "_temp", None), getattr(driver, "_target", None)
        if temp is not None and target_of is not None:
            nozzles.append((float(temp(target_of("extruder", 250.0))), float(target_of("extruder", 250.0))))
            bed = (float(temp(target_of("heater_bed", 70.0), phase=1)), float(target_of("heater_bed", 70.0)))
        else:
            nozzles.append((24.0, 0.0))
    return nozzles, bed


def canned_reply(driver, line: str) -> list[str]:
    """The canned reply lines for one normalised line; reads demo state, never writes it."""
    token = _command_token(line)
    family = driver._demo_terminal_family()
    if token == "M105":
        nozzles, (bed_actual, bed_target) = _heater_values(driver)
        temps = " ".join(f"T{i}:{actual:.1f} /{target:.1f}" for i, (actual, target) in enumerate(nozzles))
        return [f"ok {temps} B:{bed_actual:.1f} /{bed_target:.1f}"]
    if token == "M114":
        pos = [float(v) for v in (getattr(driver, "pos", None) or [0.0, 0.0, 0.0])][:3]
        pos += [0.0] * (3 - len(pos))
        return [f"X:{pos[0]:.2f} Y:{pos[1]:.2f} Z:{pos[2]:.2f} E:0.00 Count X:0 Y:0 Z:0", "ok"]
    if token == "M115":
        firmware = "Klipper 0.13.0" if family == "klipper" else "Marlin 2.1.2"
        return [f"FIRMWARE_NAME:{firmware} (demo) SOURCE_CODE_URL:localhost PROTOCOL_VERSION:1.0 "
                f"MACHINE_TYPE:AMPI Demo EXTRUDER_COUNT:1 UUID:00000000-0000-0000-0000-000000000000", "ok"]
    if token == "M503":
        return list(_M503)
    if token == "M119":
        return ["Reporting endstop status", "x_min: open  y_min: open  z_min: open",
                "x_max: open  y_max: open  z_max: open", "ok"]
    return ["ok"]


class DemoTerminalMixin:
    """Terminal capability for the built-in demo drivers: simulated, stateless, single-flight.

    ``_demo_terminal_family()`` says which firmware family the demo imitates; subclasses override it
    where the family depends on the demo model."""

    def _demo_terminal_family(self) -> str:
        return "klipper"

    def terminal_info(self) -> TerminalInfo | None:
        family = self._demo_terminal_family()
        return TerminalInfo(family=family, transport="demo",
                            keepalive=None, emergency_parser=True,
                            marlin_1x_line_number=False if family == "marlin" else None,
                            multi_line=False, max_line_length=200, max_reply_lines=100, simulated=True)

    async def send_terminal(self, line: str, *, command_id: str, timeout: float | None = None,
                            recheck: Callable[[], str] | None = None) -> TerminalReply:
        """Answers one line with a canned reply and logs sent/received with source "manual".

        Single-flight like a real driver: the busy flag is taken before any await, so a concurrent
        call returns ``busy`` at once. ``recheck`` runs after the flag is taken and right before the
        (simulated) write; a non-empty key aborts without emitting anything. The ``sleep(0)`` while
        holding the flag is the simulated wire time -- it makes the busy window observable to a
        concurrent caller instead of finishing before it can run. ``timeout`` is ignored: the canned
        reply is instant."""
        if getattr(self, "_demo_terminal_busy", False):
            return TerminalReply("busy", error=TERMINAL_KEYS[0])
        self._demo_terminal_busy = True
        started = time.monotonic()
        try:
            if recheck is not None:
                key = recheck()
                if key:
                    return TerminalReply("aborted", error=key, elapsed_s=time.monotonic() - started)
            self._terminal_emit("sent", line, "manual", command_id)
            await asyncio.sleep(0)
            lines = canned_reply(self, line)
            for reply_line in lines:
                self._terminal_emit("received", reply_line, "manual", command_id)
            return TerminalReply("ok", lines=lines, elapsed_s=time.monotonic() - started)
        finally:
            self._demo_terminal_busy = False
