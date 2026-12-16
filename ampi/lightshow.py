"""Light show: the hidden easter egg that turns the lights of idle printers into a short show on a rock beat.

Every printer with a switchable light takes part. The show starts with a countdown: each printer's light is switched
on alone for one step, so the user can see that it really comes on (a light that does not report "on" is left out).
Then the lights play a fixed choreography of 64 beats, and at the end every light is set back to what it was before.

Each printer gets its switch commands only when its light has to change; every command is a task of its own, so a slow
printer (Klipper runs the light as G-code) does not hold up the others. A printer that started the call a little
earlier than the clock says is switched the same amount earlier: the light comes on near the beat.

The show stops when an emergency stop happens or a taking printer gets busy: printers must be idle to take part.

Music: the user may upload one music file of their own (data/lightshow/, never part of AMPI). The browser that starts
the show plays it; "go" tells it when, so music and lights follow the same clock. The settings (tempo, the second of
the music at which the lights start, music earlier or later, length) are kept next to it in settings.json."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .i18n import tr
from .model import PrinterState
from .monitor import Event
from .printers import PrinterError
from .storage import write_json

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
LEAD_IN_S = 0.5        # time between "go" and the first beat (without an intro)
POLL_S = 0.05

# Settings: default, lowest, highest
SETTINGS = {"bpm": (BPM, 60.0, 200.0), "intro_s": (0.0, 0.0, 120.0), "offset_ms": (0.0, -2000.0, 2000.0),
            "length_s": (30.0, 10.0, 300.0)}
MUSIC_MAX_MB = 40
MUSIC_BUSY_S = 2.0     # Windows keeps a file locked until the reply that served it has closed it
MUSIC_TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg",
               ".wav": "audio/wav", ".flac": "audio/flac"}


def sniff_audio(data: bytes, name: str = "") -> str | None:
    """The kind of audio file by its first bytes (the name only tells ADTS-AAC from MP3): an extension of MUSIC_TYPES."""
    head = data[:12]
    if head.startswith(b"ID3"):
        return ".mp3"
    if head.startswith(b"fLaC"):
        return ".flac"
    if head.startswith(b"OggS"):
        return ".ogg"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return ".wav"
    if head[4:8] == b"ftyp":
        return ".m4a"
    if len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0:     # an MPEG frame: MP3, or AAC in ADTS
        return ".aac" if head[1] & 0x06 == 0 and name.lower().endswith(".aac") else ".mp3"
    return None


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


def frames(n: int, beats: int = BEATS) -> list[frozenset[int]]:
    """The choreography for n printers (positions 0..n-1 in card order): the positions lit on each beat.
    A round of 60 beats: 16 chase (beat b: {b % n}), 16 bounce (ping-pong 0..n-1..1), 16 flash (even beats all, odd
    beats none), 12 alternate (even beats the even positions, odd beats the odd ones); repeated or cut to the length,
    then 4 beats finale (all). 64 beats are one round and the finale."""
    body = _round(n)
    total = max(beats, 8)
    return [body[b % len(body)] for b in range(total - 4)] + [frozenset(range(n))] * 4


def beats_for(length_s: float, bpm: float) -> int:
    """Beats for a show of about this length: whole bars of four, at least four bars."""
    return max(16, round(length_s * bpm / 60 / 4) * 4)


def _round(n: int) -> list[frozenset[int]]:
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
    return out


class LightShow:
    def __init__(self, hub: "Hub", step_s: float = COUNT_STEP_S, check_s: float = LIGHT_CHECK_S,
                 beat_s: float | None = None):
        self.hub = hub
        self.step_s = step_s
        self.check_s = check_s
        self.beat_s = beat_s          # tests: a fixed beat instead of 60 / bpm
        self.task: asyncio.Task | None = None
        self.folder = Path(hub.data_dir) / "lightshow"

    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def status(self) -> dict:
        """For the browser: whether it runs, the settings and the music (name, size, version) or None."""
        return {"running": self.running(), **self.settings(), "music": self.music()}

    async def start(self, bpm: float | None = None) -> dict:
        """Starts the show at once and returns which printers take part; the run goes on in the background. Without a
        tempo (or with one that is not a number) the saved one counts."""
        if self.running():
            raise PrinterError(tr("The light show is already running."))
        states = eligible(self.hub)
        if len(states) < MIN_PRINTERS:
            raise PrinterError(tr("The light show needs at least {count} idle printers with a light.",
                                  count=MIN_PRINTERS))
        settings = self.settings()
        bpm = _number(bpm, settings["bpm"], *SETTINGS["bpm"][1:])
        beats = beats_for(settings["length_s"], bpm)
        self.task = asyncio.get_running_loop().create_task(self._run(states, bpm, beats, settings["intro_s"]),
                                                           name="ampi-lightshow")
        return {"printers": [s.name for s in states], "bpm": bpm}

    # --- Settings and music -----------------------------------------
    def _saved(self) -> dict:
        try:
            data = json.loads((self.folder / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def settings(self) -> dict:
        saved = self._saved()
        return {key: _number(saved.get(key), default, low, high) for key, (default, low, high) in SETTINGS.items()}

    def save_settings(self, incoming: dict) -> dict:
        """Takes the known settings that are numbers (each clamped to its range); the rest stays."""
        if not isinstance(incoming, dict):
            raise ValueError(tr("The settings could not be read."))
        saved = self._saved()
        for key, (default, low, high) in SETTINGS.items():
            if key in incoming:
                saved[key] = _number(incoming[key], saved.get(key, default), low, high)
        write_json(self.folder / "settings.json", saved)
        return self.status()

    def music(self) -> dict | None:
        found = self.music_file()
        if found is None:
            return None
        path, kind = found
        stat = path.stat()
        return {"name": str(self._saved().get("music_name") or path.name), "size": stat.st_size, "type": kind,
                "version": int(stat.st_mtime)}

    def music_file(self) -> tuple[Path, str] | None:
        for ext, kind in MUSIC_TYPES.items():
            path = self.folder / f"music{ext}"
            if path.is_file():
                return path, kind
        return None

    async def save_music(self, data: bytes, name: str = "") -> dict:
        """Keeps one music file (a new one replaces the old one), checked by its first bytes."""
        if not data:
            raise ValueError(tr("No file received."))
        if len(data) > MUSIC_MAX_MB * 1024 * 1024:
            raise ValueError(tr("The music file is too large (at most {mb} MB).", mb=MUSIC_MAX_MB))
        ext = sniff_audio(data, name)
        if ext is None:
            raise ValueError(tr("Choose a music file (MP3, M4A, AAC, OGG, WAV or FLAC)."))
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / f"music{ext}.tmp"
        tmp.write_bytes(data)
        try:
            await self._remove_music_files()
        except ValueError:
            tmp.unlink(missing_ok=True)
            raise
        tmp.replace(self.folder / f"music{ext}")
        saved = self._saved()
        saved["music_name"] = re.sub(r"[\x00-\x1f]", "", Path(name.replace("\\", "/")).name)[:120] or f"music{ext}"
        write_json(self.folder / "settings.json", saved)
        return self.status()

    async def remove_music(self) -> dict:
        await self._remove_music_files()
        saved = self._saved()
        if saved.pop("music_name", None) is not None:
            write_json(self.folder / "settings.json", saved)
        return self.status()

    async def _remove_music_files(self) -> None:
        """Windows refuses to delete a file a reply is still closing (WinError 32): waits for that, briefly."""
        deadline = time.monotonic() + MUSIC_BUSY_S
        for ext in MUSIC_TYPES:
            path = self.folder / f"music{ext}"
            while True:
                try:
                    path.unlink(missing_ok=True)
                    break
                except PermissionError as exc:
                    if time.monotonic() >= deadline:
                        raise ValueError(tr("The old music file is still in use: try again in a moment.")) from exc
                    await asyncio.sleep(POLL_S)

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

    async def _run(self, states: list[PrinterState], bpm: float, beats: int = BEATS, intro_s: float = 0.0) -> None:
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
            # switched that much earlier; every command is a task of its own, a slow printer holds up nobody. The music
            # (in the browser) starts LEAD_IN_S after "go", the lights intro_s later: at that second of the music.
            play = frames(len(passed), beats)
            beat = self.beat_s or 60.0 / bpm
            start = loop.time() + LEAD_IN_S + intro_s
            await self._broadcast(phase="go", printers=[s.name for s in passed], bpm=bpm, beats=len(play),
                                  music_in=LEAD_IN_S, first_beat=round(LEAD_IN_S + intro_s, 3))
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


def _number(value, default: float, low: float, high: float) -> float:
    """A setting as a number in its range, to two decimals (a tempo of 125.5 instead of 125.455 drifts by 70 ms over
    three minutes); the default for anything that is not a number."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number or number in (float("inf"), float("-inf")):      # NaN, infinity
        return default
    return round(min(high, max(low, number)), 2)
