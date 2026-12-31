"""``ampi plugin-host --id <id>``: one building block in a process of its own (docs/adr/0003, decision 3).

AMPI starts this, sends ``init`` (where the block is, what it may do) and then the kind's calls. The host takes the
real stdin and stdout for the protocol and gives the block /dev/null and stderr instead, so a print() in a block can
never break a message. Before it imports the block it applies the process limits and, where there is Landlock, the
rules AMPI sent (containment.py). It ends when AMPI says ``shutdown`` or goes away (stdin closes).
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import os
import sys
import threading
from typing import Any

from . import protocol as p
from .containment import ADDRESS_SPACE_LIMIT_MB, apply_landlock, apply_limits, join_job

log = logging.getLogger("ampi.plugin_host")


class HostApiError(Exception):
    """AMPI refused or failed a request of the building block (the narrow host API)."""


class _LogForward(logging.Handler):
    """The block's log records reach AMPI's log as "log" notifications, with the block's id in front."""

    def __init__(self, host: Host):
        super().__init__(logging.INFO)
        self.host = host

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.host.notify("log", {"level": record.levelname, "name": record.name,
                                     "message": self.format(record)[:4000]})
        except Exception:               # logging must never take the host down
            pass


class Host:
    def __init__(self, plugin_id: str, out, loop: asyncio.AbstractEventLoop, inbox: asyncio.Queue):
        self.plugin_id = plugin_id
        self.loop = loop
        self.inbox = inbox
        self.adapter = None
        self.done = False
        self._out = out
        self._out_lock = threading.Lock()
        self._next = 0
        self._next_lock = threading.Lock()
        self._pending: dict[str, asyncio.Future] = {}
        self._pending_sync: dict[str, dict] = {}
        self._tasks: set[asyncio.Task] = set()

    # --- Sending ---------------------------------------------------------------------------------------------------
    def send(self, message: dict) -> None:
        data = p.dumps(message)
        with self._out_lock:
            self._out.write(data)
            self._out.flush()

    def notify(self, method: str, params: Any = None) -> None:
        self.send(p.notification(method, params))

    def _next_message_id(self) -> str:
        with self._next_lock:                 # request() runs on the loop, request_sync may run on any thread
            self._next += 1
            return f"b{self._next}"

    async def request(self, method: str, params: Any = None, timeout: float | None = None) -> Any:
        """Asks AMPI (publish is a notification; this is for run_tool, vision.ask_image …). HostApiError when AMPI
        says no."""
        message_id = self._next_message_id()
        future = self.loop.create_future()
        self._pending[message_id] = future
        try:
            self.send(p.request(message_id, method, p.encode(params)))
            reply = await asyncio.wait_for(future, timeout)
        finally:
            self._pending.pop(message_id, None)
        if "error" in reply:
            error = reply.get("error") or {}
            raise HostApiError(str(error.get("message") or "AMPI refused the request"))
        return p.decode(reply.get("result"))

    def _deliver_sync(self, message: dict) -> bool:
        """Hands a reply to a request_sync waiter (called from the reader thread)."""
        box = self._pending_sync.get(str(message.get("id")))
        if box is None:
            return False
        box["reply"] = message
        box["event"].set()
        return True

    def request_sync(self, method: str, params: Any = None, timeout: float | None = None) -> Any:
        """A blocking form of request() for callbacks a driver calls synchronously (the terminal recheck):
        the reply is picked up by the reader thread, so waiting here does not need this loop to run."""
        message_id = self._next_message_id()
        box: dict = {"event": threading.Event(), "reply": None}
        self._pending_sync[message_id] = box
        try:
            self.send(p.request(message_id, method, p.encode(params)))
            if not box["event"].wait(timeout):
                raise HostApiError("AMPI did not answer in time")
        finally:
            self._pending_sync.pop(message_id, None)
        reply = box["reply"] or {}
        if "error" in reply:
            error = reply.get("error") or {}
            raise HostApiError(str(error.get("message") or "AMPI refused the request"))
        return p.decode(reply.get("result"))

    # --- Receiving -------------------------------------------------------------------------------------------------
    async def run(self) -> None:
        while not self.done:
            line = await self.inbox.get()
            if line is None:                    # AMPI went away: nothing left to serve
                break
            if isinstance(line, Exception):
                self.send(p.error(None, p.INVALID_REQUEST, str(line)))
                break
            try:
                message = p.loads(line)
            except p.ProtocolError as exc:
                self.send(p.error(None, p.PARSE_ERROR, str(exc)))
                continue
            if p.is_response(message):
                future = self._pending.get(str(message.get("id")))
                if future is not None and not future.done():
                    future.set_result(message)
                continue
            method = message.get("method")
            if "id" not in message:
                continue                        # AMPI sends no notifications to a block
            if not isinstance(method, str):
                self.send(p.error(message.get("id"), p.INVALID_REQUEST, "method must be a string"))
                continue
            task = asyncio.ensure_future(self.handle(message["id"], method, message.get("params")))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        if self.adapter is not None:
            try:
                await asyncio.wait_for(self.adapter.close_all(), 3)
            except Exception:
                log.debug("closing the handles failed", exc_info=True)

    async def handle(self, message_id, method: str, params: Any) -> None:
        try:
            value = await self.dispatch(method, params if isinstance(params, dict) else {})
        except p.RpcError as exc:
            self.send(p.error(message_id, exc.code, exc.message, exc.data))
            return
        except Exception as exc:                # the building block raised: AMPI reads why
            data: dict[str, Any] = {"type": type(exc).__name__}
            status = getattr(exc, "status", None)
            if isinstance(status, int) and not isinstance(status, bool):
                data["status"] = status         # ampi.llm.ProviderError(message, status)
            self.send(p.error(message_id, p.BLOCK_ERROR, str(exc) or type(exc).__name__, data))
            return
        try:
            self.send(p.result(message_id, value))
        except (TypeError, ValueError, p.ProtocolError) as exc:
            self.send(p.error(message_id, p.BLOCK_ERROR, f"the answer cannot be sent: {exc}",
                              {"type": type(exc).__name__}))
        if method == "shutdown":
            self.inbox.put_nowait(None)

    async def dispatch(self, method: str, params: dict) -> Any:
        if method == "init":
            return self.init(params)
        if method == "shutdown":
            self.done = True
            return {}
        if self.adapter is None:
            raise p.RpcError(p.INVALID_REQUEST, "init comes first")
        if method == "create":
            return await self.adapter.create(params)
        if method == "call":
            return await self.adapter.call(params)
        if method == "close":
            return await self.adapter.close(params)
        if method == "terminal_sink" and hasattr(self.adapter, "terminal_sink"):
            return self.adapter.terminal_sink(params)            # type: ignore[attr-defined]
        if method == "terminal_cancel" and hasattr(self.adapter, "terminal_cancel"):
            return self.adapter.terminal_cancel(params)          # type: ignore[attr-defined]
        raise p.RpcError(p.METHOD_NOT_FOUND, f"unknown method {method!r}")

    def init(self, params: dict) -> dict:
        """Limits first, then Landlock, then the block: nothing of it runs before the host is held in."""
        if self.adapter is not None:
            raise p.RpcError(p.INVALID_REQUEST, "init was already sent")
        from ..plugins import API_VERSION_TEXT
        from .kinds import adapter_for

        kind = str(params.get("kind") or "")
        try:
            adapter_type = adapter_for(kind)
        except Exception as exc:
            raise p.RpcError(p.INVALID_PARAMS, str(exc)) from exc
        containment: dict = {"pid": os.getpid()}
        containment.update(apply_limits(int(params.get("memory_mb") or ADDRESS_SPACE_LIMIT_MB)))
        job = params.get("windows_job")
        if isinstance(job, dict) and join_job(str(job.get("name") or "")):
            containment["memory_mb"] = int(job.get("memory_mb") or 0)
        rules = params.get("landlock")
        containment.update(apply_landlock(rules) if isinstance(rules, dict)
                           else {"landlock": 0, "network_limited": False})
        location = params.get("location")
        if isinstance(location, str) and location and location not in sys.path:
            sys.path.append(location)
        entry = str(params.get("entry") or "")
        try:
            module_name, _, attribute = entry.partition(":")
            target: Any = importlib.import_module(module_name)
            for part in attribute.split("."):
                target = getattr(target, part)
        except Exception as exc:
            raise p.RpcError(p.LOAD_ERROR, str(exc) or type(exc).__name__, {"type": type(exc).__name__}) from exc
        try:
            self.adapter = adapter_type(self, target, params)
        except p.RpcError:
            raise
        except Exception as exc:
            raise p.RpcError(p.WRONG_KIND, str(exc) or type(exc).__name__) from exc
        return {"api": API_VERSION_TEXT, "containment": containment}


def _read_lines(stream, loop: asyncio.AbstractEventLoop, inbox: asyncio.Queue, host: "Host | None" = None) -> None:
    """The protocol's stdin, line by line, in a thread: a pipe from AMPI cannot be read by every event loop
    (Windows), and a line may be up to 8 MiB."""
    def put(item) -> bool:
        try:
            loop.call_soon_threadsafe(inbox.put_nowait, item)
            return True
        except RuntimeError:            # the loop is closed: the host is ending anyway
            return False

    while True:
        try:
            line = stream.readline(p.LINE_LIMIT)
        except (OSError, ValueError):
            line = b""
        if not line:
            put(None)
            return
        if len(line) >= p.LINE_LIMIT and not line.endswith(b"\n"):
            put(p.ProtocolError(f"a line longer than {p.MAX_MESSAGE} bytes"))
            return
        if host is not None and b'"id":"b' in line:
            try:
                message = p.loads(line)
            except p.ProtocolError:
                message = None
            if message is not None and p.is_response(message) and host._deliver_sync(message):
                continue
        if not put(line):
            return


def main(plugin_id: str) -> int:
    # The protocol keeps private copies of stdin and stdout; the block's stdin reads nothing and its stdout is
    # stderr, so neither print() nor a C library writing to fd 1 can break a message.
    proto_in = os.fdopen(os.dup(0), "rb")
    proto_out = os.fdopen(os.dup(1), "wb")
    devnull = os.open(os.devnull, os.O_RDWR)
    os.dup2(devnull, 0)
    os.dup2(2, 1)
    os.close(devnull)
    sys.stdout = sys.stderr

    async def serve() -> None:
        loop = asyncio.get_running_loop()
        inbox: asyncio.Queue = asyncio.Queue()
        host = Host(plugin_id, proto_out, loop, inbox)
        root = logging.getLogger()
        root.handlers[:] = [_LogForward(host)]
        root.setLevel(logging.INFO)
        threading.Thread(target=_read_lines, args=(proto_in, loop, inbox, host), daemon=True,
                         name="ampi-plugin-host-reader").start()
        await host.run()

    code = 0
    try:
        asyncio.run(serve())
    except Exception:
        log.exception("the plugin host failed")
        code = 1
    for stream in (proto_out, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    # Threads the block started must not keep the host alive once AMPI said goodbye
    os._exit(code)
