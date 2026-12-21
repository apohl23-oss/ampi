"""Installs what the setup assistant offers, only when the user presses the button for it: ffmpeg and Ollama through
winget (Windows) or Homebrew (macOS), and a local model through Ollama's own API. Linux needs the admin password for
this, so the page shows the command to copy instead (sysinfo.install_plan).

One job runs at a time. Its progress goes to the open pages as {"type": "setup_job", "job": {...}}; the job keeps
the last line of the installer's output, never more, and the installer gets no input from the page except which
program (and which model) to install.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable

import aiohttp

from . import sysinfo
from .i18n import N_, tr, tr_marked
from .proc import no_window, reap

log = logging.getLogger(__name__)

OLLAMA_URL = "http://127.0.0.1:11434"
WINGET_IDS = {"ffmpeg": "Gyan.FFmpeg", "ollama": "Ollama.Ollama"}
WINGET_ALREADY = (-1978335189, 0x8A15002B)     # APPINSTALLER_CLI_ERROR_UPDATE_NOT_APPLICABLE: already installed
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,60}(:[a-z0-9._-]{1,40})?$")
LABELS = {"ffmpeg": N_("Installing ffmpeg"), "ollama": N_("Setting up Ollama"), "model": N_("Loading the model")}
COMMAND_TIMEOUT_S = 1800
START_WAIT_S = 40
NOTIFY_EVERY_S = 0.3
_SIZE = re.compile(r"([\d.,]+)\s*(KB|MB|GB)\s*/\s*([\d.,]+)\s*(KB|MB|GB)", re.I)
_PERCENT = re.compile(r"(\d{1,3})(?:[.,]\d+)?\s*%")
_UNITS = {"kb": 1, "mb": 1024, "gb": 1024 * 1024}


def progress_of(line: str) -> int | None:
    """Percent from an installer's progress line ("12.5 MB / 80.1 MB", " 45%")."""
    match = _SIZE.search(line)
    if match:
        try:
            done = float(match.group(1).replace(",", ".")) * _UNITS[match.group(2).lower()]
            total = float(match.group(3).replace(",", ".")) * _UNITS[match.group(4).lower()]
        except ValueError:
            return None
        return max(0, min(100, round(done * 100 / total))) if total else None
    match = _PERCENT.search(line)
    return min(100, int(match.group(1))) if match else None


def clean_line(line: str) -> str:
    """An output line as text for the page: without progress bar blocks and control characters, at most 160 chars."""
    text = re.sub(r"[\u2580-\u259f\u25a0-\u25ff\x00-\x1f]+", " ", line)
    return re.sub(r"\s{2,}", " ", text).strip()[:160]


class Job:
    def __init__(self, what: str, model: str = ""):
        self.id = uuid.uuid4().hex[:10]
        self.what, self.model = what, model
        self.state = "running"          # running | done | failed
        self.percent: int | None = None
        self.message = ""
        self.started, self.finished = time.time(), 0.0

    def to_dict(self) -> dict:
        return {"id": self.id, "what": self.what, "model": self.model, "label": tr_marked(LABELS[self.what]),
                "state": self.state, "percent": self.percent, "message": self.message,
                "started": self.started, "finished": self.finished}


class Installer:
    def __init__(self, notify: Callable[[dict], Awaitable[None]] | None = None):
        self.notify = notify
        self.jobs: list[Job] = []
        self.task: asyncio.Task | None = None
        self._told = 0.0

    def status(self) -> list[dict]:
        return [j.to_dict() for j in self.jobs[-6:]]

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    def start(self, what: str, model: str = "") -> dict:
        if what not in LABELS:
            raise ValueError(tr("AMPI cannot install that."))
        if self.busy:
            raise ValueError(tr("An installation is running. Please wait until it is done."))
        if what == "model":
            model = model.strip().lower()
            if not MODEL_RE.fullmatch(model):
                raise ValueError(tr("Invalid model name."))
        elif not (what == "ollama" and sysinfo.ollama_binary()):      # an installed Ollama only needs to start
            plan = sysinfo.install_plan(what)
            if not plan["auto"]:
                raise ValueError(tr("AMPI cannot install this itself here. Run this command: {command}",
                                    command=plan["command"]) if plan["command"] else
                                 tr("AMPI cannot install programs inside its Docker container."))
        job = Job(what, model)
        self.jobs.append(job)
        self.task = asyncio.get_running_loop().create_task(self._run(job), name=f"setup-{what}")
        return job.to_dict()

    async def _tell(self, job: Job, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._told < NOTIFY_EVERY_S:
            return
        self._told = now
        if self.notify:
            with contextlib.suppress(Exception):
                await self.notify({"type": "setup_job", "job": job.to_dict()})

    async def _run(self, job: Job) -> None:
        await self._tell(job, force=True)
        try:
            if job.what == "ffmpeg":
                await self._ffmpeg(job)
            elif job.what == "ollama":
                await self._ollama(job)
            else:
                await self._model(job)
            job.state, job.percent = "done", 100
        except asyncio.CancelledError:
            job.state, job.message = "failed", tr("The installation was stopped.")
            raise
        except Exception as exc:          # anything the installer reports is the job's failure, not AMPI's
            log.warning("Setup job %s failed: %s", job.what, exc)
            job.state = "failed"
            job.message = str(exc) or tr("The installation failed.")
        finally:
            job.finished = time.time()
            await self._tell(job, force=True)

    # --- running an installer ---------------------------------------------
    async def _command(self, job: Job, cmd: list[str]) -> int:
        env = {**os.environ, "NONINTERACTIVE": "1", "HOMEBREW_NO_AUTO_UPDATE": "1"}
        proc = await asyncio.create_subprocess_exec(*cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                    stderr=subprocess.STDOUT, env=env, **no_window())
        assert proc.stdout is not None
        try:
            async with asyncio.timeout(COMMAND_TIMEOUT_S):
                rest = ""
                while chunk := await proc.stdout.read(1024):
                    parts = re.split(r"[\r\n]+", rest + chunk.decode("utf-8", "replace"))
                    rest = parts.pop()
                    for part in parts:
                        await self._line(job, part)
                if rest:
                    await self._line(job, rest)
                return await proc.wait()
        except TimeoutError:
            raise RuntimeError(tr("The installation took too long and was stopped.")) from None
        finally:
            await reap(proc)

    async def _line(self, job: Job, line: str) -> None:
        percent = progress_of(line)
        text = clean_line(line)
        if percent is not None:
            job.percent = percent
        if text and not re.fullmatch(r"[\d.,%/\sKMGB-]*", text):     # not just a bare progress figure
            job.message = text
        await self._tell(job)

    async def _install(self, job: Job, what: str) -> None:
        plan = sysinfo.install_plan(what)
        if plan["via"] == "winget":
            code = await self._command(job, [sysinfo.winget() or "winget", "install", "--id", WINGET_IDS[what], "-e",
                                             "--silent", "--accept-package-agreements",
                                             "--accept-source-agreements", "--disable-interactivity"])
            if code != 0 and code not in WINGET_ALREADY:
                raise RuntimeError(tr("winget ended with code {code}.", code=code))
        elif plan["via"] == "brew":
            code = await self._command(job, [sysinfo.homebrew() or "brew", "install", what])
            if code != 0:
                raise RuntimeError(tr("Homebrew ended with code {code}.", code=code))
        else:
            raise RuntimeError(tr("AMPI cannot install this itself here."))

    async def _ffmpeg(self, job: Job) -> None:
        from .printers.bambu import find_ffmpeg

        await self._install(job, "ffmpeg")
        if not find_ffmpeg():
            raise RuntimeError(tr("ffmpeg was installed, but AMPI does not find it yet. Restart AMPI."))
        job.message = tr("ffmpeg is ready.")

    # --- Ollama ---------------------------------------------------------------
    async def _ollama(self, job: Job) -> None:
        if not sysinfo.ollama_binary():
            await self._install(job, "ollama")
        job.percent, job.message = None, tr("Starting Ollama …")
        await self._tell(job, force=True)
        await self.start_ollama()
        job.message = tr("Ollama is running.")

    async def start_ollama(self) -> None:
        if await ollama_running():
            return
        binary = sysinfo.ollama_binary()
        if not binary:
            raise RuntimeError(tr("Ollama is not installed."))
        brew = sysinfo.homebrew() if sys.platform == "darwin" else None
        if brew and binary.startswith(("/opt/homebrew", "/usr/local")):
            await asyncio.to_thread(subprocess.run, [brew, "services", "start", "ollama"], capture_output=True,
                                    timeout=60)
        else:
            app = Path(binary).with_name("ollama app.exe")         # Windows: the tray app starts the server
            cmd = [str(app)] if os.name == "nt" and app.is_file() else [binary, "serve"]
            flags = no_window()
            if os.name == "nt":
                flags = {"creationflags": flags.get("creationflags", 0) | subprocess.CREATE_NEW_PROCESS_GROUP}
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=os.name != "nt", **flags)
        deadline = time.monotonic() + START_WAIT_S
        while time.monotonic() < deadline:
            if await ollama_running():
                return
            await asyncio.sleep(1)
        raise RuntimeError(tr("Ollama does not answer. Start it once yourself, then try again."))

    async def _model(self, job: Job) -> None:
        await self.start_ollama()
        layers: dict[str, tuple[int, int]] = {}
        timeout = aiohttp.ClientTimeout(total=None, sock_read=600)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(f"{OLLAMA_URL}/api/pull", json={"model": job.model, "stream": True}) as resp:
                if resp.status != 200:
                    raise RuntimeError(tr("Ollama refused the model ({status}).", status=resp.status))
                async for raw in resp.content:
                    with contextlib.suppress(ValueError):
                        data = json.loads(raw)
                        if data.get("error"):
                            raise RuntimeError(str(data["error"])[:200])
                        if data.get("total"):
                            layers[str(data.get("digest") or "")] = (int(data.get("completed") or 0),
                                                                    int(data["total"]))
                            done, total = (sum(v[i] for v in layers.values()) for i in (0, 1))
                            job.percent = round(done * 100 / total) if total else None
                        status = str(data.get("status") or "")
                        job.message = (tr("Loading {model} …", model=job.model) if status.startswith("pulling")
                                       else clean_line(status))
                        await self._tell(job)
                        if status == "success":
                            job.message = tr("{model} is ready.", model=job.model)
                            return
        raise RuntimeError(tr("The download of the model stopped. Try again."))


async def ollama_running() -> bool:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as session:
            async with session.get(f"{OLLAMA_URL}/api/version") as resp:
                return resp.status == 200
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return False
