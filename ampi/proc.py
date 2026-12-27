"""Options for helper programs AMPI starts (ffmpeg, ssh, PowerShell, git, pip)."""

from __future__ import annotations

import asyncio
import subprocess
import sys

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def no_window() -> dict:
    """Keyword arguments for subprocess.run/Popen and asyncio.create_subprocess_exec: on Windows the child gets no
    console window. AMPI started from the installer, the start menu or autostart runs without a console (ampiw.exe),
    and Windows would open a new console window for every console program it starts."""
    return {"creationflags": CREATE_NO_WINDOW} if sys.platform == "win32" else {}


DRAIN_S = 3.0


async def _drain(stream) -> None:
    """Reads a pipe to its end and throws the data away."""
    while True:
        try:
            if not await stream.read(65536):
                return
        except RuntimeError:          # a reader cancelled a moment ago still holds the stream: let it finish
            await asyncio.sleep(0.01)
        except Exception:
            return


async def reap(proc) -> None:
    """Kills a child process that still runs and waits until it has ended, so none is left behind. Its unread output
    is read away first (for at most DRAIN_S seconds): from Python 3.12 on wait() returns only once every pipe has
    reported its end, and a pipe whose reader stopped while more than its limit was waiting is paused and never
    would (a camera that sent big images until it was let go)."""
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    pipes = [s for s in (getattr(proc, "stdout", None), getattr(proc, "stderr", None))
             if isinstance(s, asyncio.StreamReader)]
    if pipes:
        drains = [asyncio.ensure_future(_drain(pipe)) for pipe in pipes]
        try:
            await asyncio.wait(drains, timeout=DRAIN_S)
        finally:
            for task in drains:
                task.cancel()
    await proc.wait()
