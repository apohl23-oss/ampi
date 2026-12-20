"""Options for helper programs AMPI starts (ffmpeg, ssh, PowerShell, git, pip)."""

from __future__ import annotations

import subprocess
import sys

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def no_window() -> dict:
    """Keyword arguments for subprocess.run/Popen and asyncio.create_subprocess_exec: on Windows the child gets no
    console window. AMPI started from the installer, the start menu or autostart runs without a console (ampiw.exe),
    and Windows would open a new console window for every console program it starts."""
    return {"creationflags": CREATE_NO_WINDOW} if sys.platform == "win32" else {}


async def reap(proc) -> None:
    """Kills a child process that still runs and waits until it has ended, so none is left behind."""
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.wait()
