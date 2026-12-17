"""AMPI's side of a building block in its own process: start it, talk to it, watch it, stop it (docs/adr/0003,
decision 5).

One PluginProcess per building block, started on first use. A process that stops on its own fails its open calls
and starts again on the next use, but only after a delay that doubles from 1 s to 60 s; one that cannot even load its
block stays failed until the block is switched off and on or searched again, as a broken block in AMPI's own process
does. Every call has a time limit; a block that does not answer in time is stopped, because it is stuck.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import importlib.util
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator

from ..i18n import tr, tr_marked
from ..plugins import Plugin, PluginError
from . import protocol as p
from . import containment
from .containment import ResumeError, WindowsJob, landlock_rules, minimal_env, system_level

log = logging.getLogger(__name__)

INIT_TIMEOUT_S = 30.0           # importing a block may take a while (its own imports)
STOP_GRACE_S = 5.0              # shutdown, then kill
FIRST_DELAY_S = 1.0
MAX_DELAY_S = 60.0
STABLE_S = 60.0                 # a process that ran this long before it stopped starts again without delay
STDERR_TAIL = 20


class RemoteError(PluginError):
    """The building block answered with an error: code is the JSON-RPC code, type the class of what it raised and
    status its status attribute, if it had an int one (ampi.llm.ProviderError has)."""

    def __init__(self, message: str, code: int = p.BLOCK_ERROR, type_name: str = "", status: int | None = None):
        super().__init__(message)
        self.code = code
        self.type = type_name
        self.status = status


def host_command(plugin_id: str) -> list[str]:
    """How AMPI starts a host: itself with the subcommand. A frozen build has no Python to start, but it can start
    itself; on Windows the console variant, which a pipe suits (started without a window, see _spawn_options)."""
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable)
        console = executable.with_name("ampi.exe")
        if os.name == "nt" and executable.name.lower() == "ampiw.exe" and console.is_file():
            executable = console
        return [str(executable), "plugin-host", "--id", plugin_id]
    # -P: the block's folder (the working directory) never comes before AMPI's own modules
    return [sys.executable, "-P", "-m", "ampi", "plugin-host", "--id", plugin_id]


CREATE_SUSPENDED = 0x00000004


def _spawn_options(suspended: bool = False) -> dict:
    if os.name == "nt":                         # suspended: it runs once it is in its Job Object (WindowsJob.assign)
        return {"creationflags": subprocess.CREATE_NO_WINDOW | (CREATE_SUSPENDED if suspended else 0)}
    return {"start_new_session": True}          # a process group of its own: stopping it stops what it started


def display_name(plugin: Plugin) -> str:
    return tr_marked(plugin.manifest.name) if plugin.source == "builtin" else plugin.manifest.name


def block_folder(plugin: Plugin) -> str | None:
    """Where the block's code lives: its folder, or the folder of an installed package's top-level module (found
    without importing it)."""
    if plugin.source == "folder":
        return plugin.location or None
    top = plugin.manifest.entry.partition(":")[0].split(".")[0]
    try:
        spec = importlib.util.find_spec(top)
    except (ImportError, ValueError):
        return None
    if spec is None:
        return None
    if spec.submodule_search_locations:
        return str(list(spec.submodule_search_locations)[0])
    return str(Path(spec.origin).parent) if spec.origin else None


class PluginProcess:
    def __init__(self, plugin: Plugin, manager: ProcessManager):
        self.plugin = plugin
        self.manager = manager
        self.id = plugin.manifest.id
        self.proc: asyncio.subprocess.Process | None = None
        self.state = "stopped"                  # stopped, starting, running, waiting (after it stopped on its own)
        self.containment: dict = {}
        self.error = ""
        self.failure = ""                       # could not load: no new attempt until it is made anew
        self.crashes = 0
        self.generation = 0                     # counts the starts: handles of one start mean nothing in the next
        self._gone: asyncio.Event | None = None     # set when the process of this start has ended
        # Requests of the block (the narrow API) and notifications other than log, set by the kind's proxy
        self.handlers: dict[str, Callable[[Any], Awaitable[Any]]] = {}
        self.listeners: dict[str, Callable[[Any], None]] = {}
        self._offers: dict[str, int] = {}
        self._answers: set[asyncio.Task] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock: asyncio.Lock | None = None
        self._job: WindowsJob | None = None
        self._reader: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._next_id = 0
        self._started_at = 0.0
        self._delay = 0.0
        self._next_start = 0.0
        self._stopping = False
        self._stderr: collections.deque[str] = collections.deque(maxlen=STDERR_TAIL)

    @property
    def name(self) -> str:
        return display_name(self.plugin)

    @property
    def running(self) -> bool:
        return self.state == "running" and self.proc is not None and self.proc.returncode is None

    def status(self) -> dict:
        """What the settings page shows: state, process id, how often it stopped and why, and how it is held in."""
        retry = max(0.0, self._next_start - time.monotonic()) if self.state == "waiting" else 0.0
        pid = (self.containment.get("pid") or self.proc.pid) if self.running and self.proc else None
        return {"state": self.state, "pid": pid,
                "crashes": self.crashes, "error": self.failure or self.error, "retry_in_s": round(retry, 1),
                "containment": dict(self.containment)}

    def allowed(self, permission: str) -> bool:
        return permission in self.plugin.manifest.permissions

    @contextlib.contextmanager
    def offering(self, method: str, handler: Callable[[Any], Awaitable[Any]]) -> Iterator[None]:
        """Offers the block a request back into AMPI while the block works on a call of AMPI: vision.ask_image during
        a check, run_tool during a chat. Calls that overlap share the offer; it ends with the last of them."""
        self.handlers.setdefault(method, handler)
        self._offers[method] = self._offers.get(method, 0) + 1
        try:
            yield
        finally:
            left = self._offers.get(method, 1) - 1
            if left > 0:
                self._offers[method] = left
            else:
                self._offers.pop(method, None)
                self.handlers.pop(method, None)

    # --- Calls -----------------------------------------------------------------------------------------------------
    async def ask(self, method: str, params: Any = None, timeout: float = 30.0) -> Any:
        """One request to the block, starting its process first if needed. PluginError when it cannot start, stops
        or does not answer in time; RemoteError when the block raised."""
        await self.ensure_started()
        return await self._request(method, params, timeout)

    async def ask_running(self, method: str, params: Any = None, timeout: float = 30.0) -> Any:
        """Like ask, but only while the process runs: None instead of starting it (closing a handle, a refresh)."""
        if not self.running or self._loop is not asyncio.get_running_loop():
            return None
        return await self._request(method, params, timeout)

    async def wait_ended(self, generation: int | None = None) -> None:
        """Returns when the process of the current start – or of the given one – has ended: stopped by AMPI, stuck or
        crashed. A kind that keeps objects in the block (a printer driver) waits here and makes them anew after the
        next start."""
        gone = self._gone
        if gone is None or not self.running or (generation is not None and generation != self.generation):
            return
        await gone.wait()

    async def ensure_started(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not None and self._loop is not loop:
            self._abandon()             # made in an event loop that is gone (each asyncio.run of a test is one)
        if self.running:
            return
        if self._lock is None or self._loop is not loop:
            self._lock, self._loop = asyncio.Lock(), loop
        async with self._lock:
            if self.running:
                return
            if self.failure:
                raise PluginError(self.failure)
            wait = self._next_start - time.monotonic()
            if wait > 0:
                raise PluginError(tr("The building block “{name}” stopped: {error} AMPI starts it again in {seconds} s.",
                                     name=self.name, error=self.error, seconds=max(1, round(wait))))
            await self._start(loop)

    async def _start(self, loop: asyncio.AbstractEventLoop) -> None:
        manifest = self.plugin.manifest
        folder = block_folder(self.plugin)
        cwd = folder if folder and Path(folder).is_dir() else None
        self.state, self._stopping, self.error = "starting", False, ""
        self._stderr.clear()
        windows_job = None
        if os.name == "nt":
            try:
                windows_job = WindowsJob()      # made first: the process is in it before it runs (see assign)
            except OSError as exc:      # the block runs, without the cap; the settings page shows 0 MB
                log.warning("%s: no Job Object for the building block: %s", self.id, exc)
        try:
            proc = await asyncio.create_subprocess_exec(
                *host_command(self.id), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=cwd, env=minimal_env(), limit=p.LINE_LIMIT,
                **_spawn_options(suspended=windows_job is not None))
        except OSError as exc:
            if windows_job is not None:
                windows_job.close()
            self._crashed(str(exc) or type(exc).__name__)
            raise PluginError(tr("The building block “{name}” stopped: {error}", name=self.name, error=self.error)) \
                from exc
        self.proc, self._started_at = proc, time.monotonic()
        self.generation += 1
        self._gone = asyncio.Event()
        job = None
        if windows_job is not None:
            self._job = windows_job
            job = {"name": windows_job.name, "memory_mb": windows_job.memory_mb}
            try:
                windows_job.assign(proc.pid, resume=True)   # the process AMPI started: a launcher, or the host
            except ResumeError as exc:                      # it would never run: end it like a failed start
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
                windows_job.close()
                self.proc, self._job = None, None
                self._crashed(str(exc))
                raise PluginError(tr("The building block “{name}” stopped: {error}", name=self.name,
                                     error=self.error)) from exc
            except OSError as exc:
                log.debug("%s: Job Object for pid %s: %s", self.id, proc.pid, exc)
        self._reader = loop.create_task(self._read(proc), name=f"plugin-{self.id}-stdout")
        self._stderr_task = loop.create_task(self._read_stderr(proc), name=f"plugin-{self.id}-stderr")
        network = "network" in manifest.permissions
        rules = (landlock_rules(folder, self.manager.data_dir, network) if system_level()["level"] == "B" else None)
        params = {"id": self.id, "kind": manifest.kind, "entry": manifest.entry, "source": self.plugin.source,
                  "location": folder if self.plugin.source == "folder" else None,
                  "permissions": list(manifest.permissions), "memory_mb": containment.ADDRESS_SPACE_LIMIT_MB,
                  "landlock": rules, "windows_job": job}
        try:
            answer = await self._request("init", params, INIT_TIMEOUT_S)
        except RemoteError as exc:
            if exc.code in (p.LOAD_ERROR, p.WRONG_KIND):
                from .kinds import module

                self.failure = (module(manifest.kind).not_provided(self.name) if exc.code == p.WRONG_KIND else
                                tr("The building block “{name}” could not be loaded: {error}", name=self.name,
                                   error=str(exc)))
                await self.stop()
                self.state = "stopped"
                raise PluginError(self.failure) from exc
            await self._kill()
            raise
        except PluginError:
            await self._kill()
            raise
        self.containment = dict(answer.get("containment") or {}) if isinstance(answer, dict) else {}
        self.state = "running"
        log.info("%s: building block started in its own process (pid %s, Landlock %s)", self.id,
                 self.containment.get("pid") or proc.pid, self.containment.get("landlock") or "no")

    async def _request(self, method: str, params: Any, timeout: float) -> Any:
        proc = self.proc
        if proc is None or proc.returncode is not None or proc.stdin is None:
            raise PluginError(tr("The building block “{name}” stopped: {error}", name=self.name,
                                 error=self.error or tr("not running")))
        try:
            data = p.dumps(p.request(self._next_id + 1, method, params))
        except (p.ProtocolError, TypeError, ValueError) as exc:
            raise PluginError(tr("The building block “{name}” cannot take this: {error}", name=self.name,
                                 error=exc)) from exc
        self._next_id += 1
        message_id = self._next_id
        future = asyncio.get_running_loop().create_future()
        self._pending[message_id] = future
        try:
            try:
                proc.stdin.write(data)
                await proc.stdin.drain()
            except (ConnectionError, RuntimeError, OSError) as exc:
                raise PluginError(tr("The building block “{name}” stopped: {error}", name=self.name,
                                     error=self.error or str(exc))) from exc
            try:
                reply = await asyncio.wait_for(future, timeout)
            except asyncio.TimeoutError:
                text = tr("The building block “{name}” did not answer within {seconds} s.", name=self.name,
                          seconds=round(timeout))
                log.warning("%s: %s – stopping it", self.id, text)
                self.error = text
                await self._kill()
                raise PluginError(text) from None
        finally:
            self._pending.pop(message_id, None)
        error = reply.get("error")
        if error is not None:
            error = error if isinstance(error, dict) else {}
            data_part = error.get("data") if isinstance(error.get("data"), dict) else {}
            status = data_part.get("status")
            raise RemoteError(str(error.get("message") or tr("unknown error")), int(error.get("code") or 0),
                              str(data_part.get("type") or ""),
                              status if isinstance(status, int) and not isinstance(status, bool) else None)
        return reply.get("result")

    # --- What the block sends --------------------------------------------------------------------------------------
    async def _read(self, proc: asyncio.subprocess.Process) -> None:
        reason = ""
        try:
            while True:
                try:
                    line = await proc.stdout.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    reason = tr("it sent a message larger than 8 MiB")
                    break
                if not line:
                    break
                try:
                    message = p.loads(line)
                except p.ProtocolError as exc:
                    reason = tr("it broke the protocol: {error}", error=exc)
                    break
                self._dispatch(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:                # never leave a process without its reader
            reason = str(exc) or type(exc).__name__
        if reason and proc is self.proc:
            log.warning("%s: %s – stopping it", self.id, reason)
            self.error = reason
            await self._kill()
        await self._ended(proc)

    def _dispatch(self, message: dict) -> None:
        if p.is_response(message):
            future = self._pending.get(message.get("id"))       # type: ignore[arg-type]
            if future is not None and not future.done():
                future.set_result(message)
            return
        method = message.get("method")
        params = message.get("params")
        if "id" in message:
            task = asyncio.get_running_loop().create_task(self._answer(message["id"], method, params))
            self._answers.add(task)                 # the loop keeps only a weak reference to a task
            task.add_done_callback(self._answers.discard)
            return
        if method == "log" and isinstance(params, dict):
            level = logging.getLevelName(str(params.get("level") or "INFO"))
            logging.getLogger(f"ampi.plugin.{self.id}").log(level if isinstance(level, int) else logging.INFO,
                                                            "%s", str(params.get("message") or "")[:4000])
            return
        listener = self.listeners.get(str(method))
        if listener is not None:
            try:
                listener(p.decode(params))
            except Exception:
                log.exception("%s: handling %s failed", self.id, method)

    async def _answer(self, message_id, method, params) -> None:
        """A request of the block to AMPI: only what the kind's proxy offers right now, nothing else."""
        handler = self.handlers.get(str(method)) if isinstance(method, str) else None
        if handler is None:
            reply = p.error(message_id, p.METHOD_NOT_FOUND, f"AMPI offers no {method!r} to this building block")
        else:
            try:
                reply = p.result(message_id, p.encode(await handler(p.decode(params))))
            except PermissionError as exc:
                reply = p.error(message_id, p.DENIED, str(exc))
            except Exception as exc:
                reply = p.error(message_id, p.BLOCK_ERROR, str(exc) or type(exc).__name__)
        proc = self.proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            return
        try:
            proc.stdin.write(p.dumps(reply))
            await proc.stdin.drain()
        except (p.ProtocolError, TypeError, ValueError):
            proc.stdin.write(p.dumps(p.error(message_id, p.INTERNAL_ERROR, "the answer is too large")))
        except (ConnectionError, RuntimeError, OSError):
            pass

    async def _read_stderr(self, proc: asyncio.subprocess.Process) -> None:
        """What the block prints or a traceback: into AMPI's log, and the last lines into the reason it stopped."""
        logger = logging.getLogger(f"ampi.plugin.{self.id}")
        while True:
            try:
                line = await proc.stderr.readline()
            except (ValueError, asyncio.LimitOverrunError):
                continue
            except Exception:
                return
            if not line:
                return
            text = line.decode("utf-8", "replace").rstrip()
            if text:
                self._stderr.append(text)
                logger.info("%s", text[:4000])

    async def _ended(self, proc: asyncio.subprocess.Process) -> None:
        """The process is gone: its open calls fail, and unless AMPI stopped it, it waits before its next start."""
        try:
            await asyncio.wait_for(proc.wait(), STOP_GRACE_S)
        except (asyncio.TimeoutError, Exception):
            self._kill_now(proc)
        if os.name != "nt":
            try:                        # what the block started may outlive the host: its process group goes too
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        if self._stderr_task is not None:
            try:
                await asyncio.wait_for(self._stderr_task, 1)
            except (asyncio.TimeoutError, Exception):
                pass
        if proc is not self.proc:
            return
        if self._job is not None:
            self._job.close()
            self._job = None
        if self._gone is not None:
            self._gone.set()
        stopped_on_purpose = self._stopping
        if not stopped_on_purpose and not self.failure:
            detail = self.error or tr("exit code {code}", code=proc.returncode)
            last = next((line for line in reversed(self._stderr) if line.strip()), "")
            if last and not self.error:
                detail = f"{detail} – {last[:300]}"
            self._crashed(detail)
            log.warning("%s: building block stopped: %s", self.id, detail)
        text = tr("The building block “{name}” stopped: {error}", name=self.name,
                  error=self.error or tr("exit code {code}", code=proc.returncode))
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(PluginError(text))
        self._pending.clear()
        if stopped_on_purpose:
            self.state = "stopped"

    def _crashed(self, detail: str) -> None:
        self.crashes += 1
        self.error = detail
        ran = time.monotonic() - self._started_at if self._started_at else 0.0
        self._delay = FIRST_DELAY_S if ran >= STABLE_S or not self._delay else min(MAX_DELAY_S, self._delay * 2)
        self._next_start = time.monotonic() + self._delay
        self.state = "waiting"

    # --- Stopping --------------------------------------------------------------------------------------------------
    async def stop(self) -> None:
        """Shutdown, then kill after STOP_GRACE_S. A stop by AMPI is no crash: the next start does not wait."""
        proc = self.proc
        if proc is None:
            self.state = "stopped"
            return
        if self._loop is not None and self._loop is not asyncio.get_running_loop():
            self._abandon()
            return
        self._stopping = True
        if proc.returncode is None:
            try:
                await self._request("shutdown", None, STOP_GRACE_S)
            except PluginError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), STOP_GRACE_S)
            except asyncio.TimeoutError:
                self._kill_now(proc)
        if self._reader is not None:
            try:
                await asyncio.wait_for(self._reader, STOP_GRACE_S + 1)
            except (asyncio.TimeoutError, Exception):
                pass
        if self._job is not None:
            self._job.close()
            self._job = None
        self._delay, self._next_start = 0.0, 0.0
        self.state = "stopped"

    async def _kill(self) -> None:
        """Kills the host and waits until its reader has done the bookkeeping (failed calls, the delay), so the
        status is right when this returns – unless the reader itself asks, which then does it next."""
        proc = self.proc
        if proc is not None and proc.returncode is None:
            self._kill_now(proc)
            try:
                await asyncio.wait_for(proc.wait(), STOP_GRACE_S)
            except asyncio.TimeoutError:
                pass
        reader = self._reader
        if reader is not None and reader is not asyncio.current_task() and not reader.done():
            try:
                await asyncio.wait_for(asyncio.shield(reader), STOP_GRACE_S + 2)
            except (asyncio.TimeoutError, Exception):
                pass

    def _kill_now(self, proc) -> None:
        """Kills the host and whatever it started: its process group on POSIX, its Job Object on Windows."""
        try:
            if os.name == "nt":
                if self._job is not None:
                    self._job.terminate()
                else:
                    proc.kill()
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except Exception:
                pass

    def _abandon(self) -> None:
        """A process of an event loop that is gone cannot be talked to any more: kill it and start over."""
        proc = self.proc
        if proc is not None and proc.returncode is None:
            try:
                if os.name == "nt":
                    if self._job is not None:
                        self._job.terminate()
                    else:
                        os.kill(proc.pid, signal.SIGTERM)
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        if self._job is not None:
            self._job.close()
            self._job = None
        if self._gone is not None:
            try:
                self._gone.set()        # an event of the old loop: whoever waits there is gone with it
            except RuntimeError:
                pass
            self._gone = None
        self.proc, self._reader, self._stderr_task, self._lock, self._loop = None, None, None, None, None
        self._pending.clear()
        self.state = "stopped"


class ProcessManager:
    """Every building block process AMPI runs, by plugin id. A process belongs to one Plugin object: a search makes
    new ones, and the old processes are stopped by the next reconcile."""

    def __init__(self) -> None:
        self._processes: dict[str, PluginProcess] = {}
        self._retired: list[PluginProcess] = []
        self.data_dir: Path | None = None
        self.hub = None                         # for host APIs that need AMPI (the assistant), set by Hub.start

    def configure(self, data_dir: Path | None = None, hub=None) -> None:
        self.data_dir = Path(data_dir) if data_dir else None
        self.hub = hub

    def process(self, plugin: Plugin) -> PluginProcess:
        current = self._processes.get(plugin.manifest.id)
        if current is None or current.plugin is not plugin:
            if current is not None:
                self._retired.append(current)
            current = PluginProcess(plugin, self)
            self._processes[plugin.manifest.id] = current
        return current

    def status(self, plugin_id: str) -> dict | None:
        current = self._processes.get(plugin_id)
        return current.status() if current is not None else None

    async def reconcile(self, registry) -> None:
        """Stops every process whose building block is gone, was found anew, is switched off, cannot be used or no
        longer runs in its own process."""
        for plugin_id, current in list(self._processes.items()):
            plugin = registry.get(plugin_id)
            if plugin is not current.plugin or not plugin.usable or plugin.runtime != "process":
                del self._processes[plugin_id]
                self._retired.append(current)
        retired, self._retired = self._retired, []
        for current in retired:
            await current.stop()

    async def stop_all(self) -> None:
        processes = list(self._processes.values()) + self._retired
        self._processes, self._retired = {}, []
        await asyncio.gather(*(current.stop() for current in processes), return_exceptions=True)
