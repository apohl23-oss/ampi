"""Light show: the hidden easter egg that turns the lights of idle printers into a short show on a rock beat.

Every printer with a switchable light takes part. The show starts with a countdown: each printer's light is switched
on alone for one step, so the user can see that it really comes on (a light that does not report "on" is left out).
Then the lights play a fixed choreography of 64 beats, and at the end every light is set back to what it was before.

Each printer gets its switch commands only when its light has to change; every command is a task of its own, so a slow
printer (Klipper runs the light as G-code) does not hold up the others. A printer that started the call a little
earlier than the clock says is switched the same amount earlier: the light comes on near the beat.

The show stops when an emergency stop happens or a taking printer gets busy: printers must be idle to take part."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from .i18n import tr
from .model import PrinterState
from .monitor import Event
from .printers import PrinterError

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger(__name__)

MIN_PRINTERS = 3
BPM = 126.0
IDLE = ("standby", "complete", "cancelled")
COUNT_STEP_S = 2.0     # one countdown step per printer: its light is on alone for a moment
LIGHT_CHECK_S = 5.0    # how long a light may take to report "on": a Bambu printer answers the command in 0.01-0.6 s,
                       # its report follows 1.7-4 s later (measured), and either counts
MAX_LEAD_S = 0.3       # a slow printer (Klipper runs the light as G-code) is switched this much earlier at most
SWITCH_TIMEOUT_S = 5.0 # a printer that does not answer a switch command in this time is given up on for that command
BEATS = 64
LEAD_IN_S = 0.5        # time between "go" and the first beat
POLL_S = 0.05


def eligible(hub: "Hub") -> list[PrinterState]:
    """Printers that can take part, in the order of hub.states: online, can_control, light is not None, status in IDLE,
    no heater with a target > 0, no preheat, and a driver in hub.drivers."""
    found = []
    for pid, state in hub.states.items():
        if (state.online and state.can_control and state.light is not None and state.status in IDLE
                and not busy(state) and pid in hub.drivers):
            found.append(state)
    return found


def busy(state: PrinterState) -> bool:
    """A heater with a target above zero or a running preheat: the printer is doing something."""
    return bool(state.preheat) or any((h.target or 0) > 0 for h in state.heaters)


def frames(n: int) -> list[frozenset[int]]:
    """The choreography for n printers (positions 0..n-1 in card order): the positions lit on each beat.
    64 beats: 16 chase (beat b: {b % n}), 16 bounce (ping-pong 0..n-1..1), 16 flash (even beats all, odd beats none),
    12 alternate (even beats the even positions, odd beats the odd ones), 4 finale (all)."""
    all_on = frozenset(range(n))
    out: list[frozenset[int]] = []
    for b in range(16):                                     # chase
        out.append(frozenset({b % n}) if n else frozenset())
    if n > 1:                                               # ping-pong: 0, 1, …, n-1, n-2, …, 1
        swing = list(range(n)) + list(range(n - 2, 0, -1))
    else:
        swing = [0]
    for b in range(16):                                     # bounce
        out.append(frozenset({swing[b % len(swing)]}))
    for b in range(16):                                     # flash
        out.append(all_on if b % 2 == 0 else frozenset())
    for b in range(12):                                     # alternate
        out.append(frozenset(p for p in range(n) if p % 2 == b % 2))
    for _ in range(4):                                      # finale
        out.append(all_on)
    return out


class LightShow:
    def __init__(self, hub: "Hub", step_s: float = COUNT_STEP_S, check_s: float = LIGHT_CHECK_S,
                 beat_s: float | None = None):
        self.hub = hub
        self.step_s = step_s
        self.check_s = check_s
        self.beat_s = beat_s          # tests: a fixed beat instead of 60 / bpm
        self.task: asyncio.Task | None = None

    def status(self) -> dict:
        return {"running": self.task is not None and not self.task.done()}

    async def start(self, bpm: float = BPM) -> dict:
        """Starts the show at once and returns which printers take part; the run goes on in the background."""
        if self.status()["running"]:
            raise PrinterError(tr("The light show is already running."))
        states = eligible(self.hub)
        if len(states) < MIN_PRINTERS:
            raise PrinterError(tr("The light show needs at least {count} idle printers with a light.",
                                  count=MIN_PRINTERS))
        bpm = self._clamp(bpm)
        self.task = asyncio.get_running_loop().create_task(self._run(states, bpm), name="ampi-lightshow")
        return {"printers": [s.name for s in states], "bpm": bpm}

    async def stop(self) -> None:
        """Cancel and wait for the lights to be restored."""
        task = self.task
        if task is None or task.done():
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    def abort(self) -> None:
        """Cancel without waiting (emergency stop): the run restores the lights on its way out."""
        task = self.task
        if task is not None and not task.done():
            task.cancel()

    # --- Inside -------------------------------------------------------
    @staticmethod
    def _clamp(bpm) -> float:
        try:
            value = float(bpm)
        except (TypeError, ValueError):
            return BPM
        if value != value:                                  # NaN
            return BPM
        return round(min(200.0, max(60.0, value)), 1)

    async def _broadcast(self, **payload) -> None:
        try:
            await self.hub.broadcast({"type": "lightshow", **payload})
        except Exception:
            log.debug("light show: broadcast failed", exc_info=True)

    async def _switch(self, driver, on: bool) -> bool:
        """One switch command; False when it failed. Never raises (but lets a cancel through)."""
        try:
            await asyncio.wait_for(driver.set_light(on), SWITCH_TIMEOUT_S)
            return True
        except Exception:
            log.warning("light show: switching the light of %s %s failed", driver.state.name, "on" if on else "off",
                        exc_info=True)
            return False

    async def _restore(self, before: dict) -> None:
        """Every taking printer back to the light it had, all at once; never raises."""
        tasks = [self._switch(self.hub.drivers[pid], was) for pid, was in before.items() if pid in self.hub.drivers]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _why_stopped(self, epoch: int, states: list[PrinterState]) -> str | None:
        if self.hub._stop_epoch != epoch:
            return tr("Light show stopped.")
        for state in states:
            current = self.hub.states.get(state.id)
            if current is None or not current.online or current.status not in IDLE or busy(current):
                return tr("{name} is busy – the light show stopped.", name=state.name)
        return None

    async def _countdown(self, states: list[PrinterState]) -> tuple[list[PrinterState], dict[str, float]]:
        """Each light on alone for one step: which came on, and how long each took to confirm it (the lead: a Bambu
        printer's switch call returns at once, the printer switches when it answers)."""
        loop = asyncio.get_running_loop()
        passed: list[PrinterState] = []
        lead: dict[str, float] = {}
        for index, state in enumerate(states):
            driver = self.hub.drivers[state.id]
            await self._broadcast(phase="countdown", number=len(states) - index, printer=state.name)
            t0 = loop.time()
            ok = await self._switch(driver, True)
            until = t0 + self.check_s
            while ok:
                current = self.hub.states.get(state.id)
                if current is not None and current.light:
                    break
                if loop.time() >= until:
                    ok = False
                    break
                await asyncio.sleep(POLL_S)
            took = loop.time() - t0
            if ok:
                log.info("light show: %s confirmed its light after %.2f s", state.name, took)
            else:
                log.warning("light show: %s did not confirm its light within %.1f s", state.name, self.check_s)
            await self._broadcast(phase="check", printer=state.name, ok=ok)
            wait = t0 + self.step_s - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
            await self._switch(driver, False)
            if ok:
                passed.append(state)
                lead[state.id] = min(took, MAX_LEAD_S)
        return passed, lead

    async def _run(self, states: list[PrinterState], bpm: float) -> None:
        hub = self.hub
        loop = asyncio.get_running_loop()
        before = {s.id: bool(s.light) for s in states}
        epoch = hub._stop_epoch
        commands: list[asyncio.Task] = []
        end: dict = {"phase": "aborted", "message": tr("Light show stopped.")}
        try:
            await asyncio.gather(*[self._switch(hub.drivers[s.id], False) for s in states])     # 1. all off

            passed, lead = await self._countdown(states)                                      # 2. countdown
            if len(passed) < MIN_PRINTERS:                                                    # 3. too few lights
                end["message"] = tr("Only {ok} of {count} lights came on – the light show needs at least {min}.",
                                    ok=len(passed), count=len(states), min=MIN_PRINTERS)
                return
            reason = self._why_stopped(epoch, passed)
            if reason:
                end["message"] = reason
                return

            # 4. The show on a fixed clock. The loop wakes MAX_LEAD_S before each beat, so a printer with a lead can be
            # switched that much earlier; every command is a task of its own, a slow printer holds up nobody.
            play = frames(len(passed))
            beat = self.beat_s or 60.0 / bpm
            start = loop.time() + LEAD_IN_S
            await self._broadcast(phase="go", printers=[s.name for s in passed], bpm=bpm, beats=len(play))
            previous: frozenset[int] = frozenset()
            for b, frame in enumerate(play):
                at = start + b * beat
                wait = at - MAX_LEAD_S - loop.time()
                if wait > 0:
                    await asyncio.sleep(wait)
                reason = self._why_stopped(epoch, passed)
                if reason:
                    end["message"] = reason
                    return
                for position, state in enumerate(passed):
                    on = position in frame
                    if on != (position in previous):
                        commands.append(loop.create_task(self._at(hub.drivers[state.id], on, at - lead[state.id])))
                previous = frame
            await asyncio.sleep(max(0.0, start + len(play) * beat - loop.time()))      # the last beat plays out
            end = {"phase": "done"}
            try:
                await hub.handle_event(Event("", "AMPI", "lightshow", "info",
                                             tr("Light show with {count} printers.", count=len(passed))))
            except Exception:
                log.debug("light show: event failed", exc_info=True)
        except asyncio.CancelledError:
            end = {"phase": "aborted", "message": tr("Light show stopped.")}
            raise
        except Exception:
            log.exception("light show failed")
        finally:
            if commands:                                    # at most one beat ahead: let them finish, then restore
                await asyncio.gather(*commands, return_exceptions=True)
            await self._restore(before)
            await self._broadcast(**end)                   # only now: the lights are as they were

    async def _at(self, driver, on: bool, when: float) -> None:
        """One switch command, sent at its time (at once if that has passed)."""
        wait = when - asyncio.get_running_loop().time()
        if wait > 0:
            await asyncio.sleep(wait)
        await self._switch(driver, on)
