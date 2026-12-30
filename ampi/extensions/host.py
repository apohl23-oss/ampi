"""The extension host (ADR 0011): starts and stops extensions at run time, under the hub's reload lock.

One serialised transaction follows a switch, a rescan, a reload of the settings and the hub's start:
configure the registry, stop the extensions switched off / vanished / changed, reload the drivers,
start the switched-on ones, then send the extension list. The hub calls the steps from
reload_printers(); this module owns the extension side of that transaction.

Extensions run in AMPI's process and are trusted code (ADR 0001, ADR 0003): switching one off removes
its routes, files, tab, tools and hooks and cancels its tasks, but its module stays loaded.

Two contract notes for extension authors: a request handler already running when the switch-off
begins is not waited for (new requests answer 404 at once; cooperating handlers end with the hub),
and hooks (start/stop/driver_*) run while the hub holds its reload lock, so they must not call
set_plugin()/reload_printers() themselves -- that would deadlock on the lock.

Assistant tool cards: a tool handler returns a dict for the model and may add a "card" entry with the
card payload for the chat. The assistant lifts that payload out and the chat answer carries it in its
"cards" list as {"key": <extension key>, "card": <payload>} -- one such wrapper per card. The page
hands each wrapper to the named extension's card renderer.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from .. import plugins
from ..i18n import tr, tr_marked

log = logging.getLogger("ampi.hub")      # the hub's extensions log under the hub's name (ADR 0009)

STOP_TASK_WAIT_S = 5.0


@dataclass(frozen=True)
class Route:
    """One API route of an extension, below /api/ext/key/. handler(request, **params) answers; params are the
    URL-decoded {name} / {name:regex} values of the pattern. read_only routes also answer a monitoring token
    that has read access; all others need full access."""

    method: str
    path: str
    handler: Callable[..., Any]
    read_only: bool = False


@dataclass(frozen=True)
class Page:
    """The tab an extension adds. tab_id names the extension's tab (usually its key); the extension list
    carries it as ext-<key> (ADR 0011). scripts and styles are plain file names in its web/ folder."""

    tab_id: str
    label: str
    icon: str = ""
    scripts: tuple[str, ...] = ()
    styles: tuple[str, ...] = ()


@dataclass(frozen=True)
class AssistantTool:
    """A read-only tool for the assistant. handler(args) returns the data for the model and may add a "card"
    entry holding the card payload for the chat (the answer's "cards" then carries
    {"key": <extension key>, "card": <payload>}; see the module docstring). The name must start with
    the extension key followed by an underscore."""

    name: str
    description: str
    parameters: dict
    handler: Callable[..., Any]


_CREATE_RE = re.compile(
    r'CREATE\s+(?:UNIQUE\s+)?(?:TABLE|INDEX)\s+IF\s+NOT\s+EXISTS\s+["\[]?([\w-]+)["\]]?', re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_]\w*)(?::((?:[^{}]|\{[^{}]*\})*))?\}")


def compile_route_path(path: str) -> re.Pattern:
    """An extension route pattern ("/x/{name}/y/{id:[0-9]+}") as a regex over the decoded path after
    /api/ext/key. Raises ValueError on a pattern the host cannot compile, so a bad route fails the start."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError(tr("A route path must start with '/': {path}", path=path))
    out, pos, seen = [], 0, set()
    for match in _PLACEHOLDER_RE.finditer(path):
        literal = path[pos:match.start()]
        if "{" in literal or "}" in literal:      # a brace the placeholder pattern did not take
            raise ValueError(tr("A route path is not valid: {path}", path=path))
        out.append(re.escape(literal))
        name, pattern = match.group(1), match.group(2)
        if name in seen:
            raise ValueError(tr("A route path uses the name '{name}' twice: {path}", name=name, path=path))
        seen.add(name)
        out.append(f"(?P<{name}>" + (pattern or "[^/]+") + ")")
        pos = match.end()
    literal = path[pos:]
    if "{" in literal or "}" in literal:
        raise ValueError(tr("A route path is not valid: {path}", path=path))
    out.append(re.escape(literal))
    try:
        return re.compile("".join(out))
    except re.error as exc:
        raise ValueError(tr("A route path is not valid: {path} ({error})", path=path, error=exc)) from exc


class _ExtensionDb:
    """The hub's database for one extension: everything of AMPI's database (in-process code is trusted, see
    ADR 0011), but ensure_schema only creates tables and indexes in the extension's own namespace."""

    def __init__(self, db: Any, key: str):
        self._db, self._key = db, key

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)

    def ensure_schema(self, sql: str) -> None:
        """Runs CREATE TABLE/INDEX IF NOT EXISTS statements for names starting ext_<key>_ and refuses the rest.
        The tables stay when the extension is switched off."""
        prefix = f"ext_{self._key}_"
        statements = [part.strip() for part in str(sql or "").split(";") if part.strip()]
        if not statements:
            raise ValueError(tr("No schema statement given."))
        for statement in statements:
            match = _CREATE_RE.match(statement)
            if match is None or not match.group(1).startswith(prefix):
                raise ValueError(tr("Only CREATE TABLE or INDEX IF NOT EXISTS for names starting with "
                                      "'{prefix}' is allowed.", prefix=prefix))
        db = self._db
        lock = getattr(db, "_lock", None)
        conn = db.conn
        if lock is None:
            for statement in statements:
                conn.execute(statement)
            return
        with lock:
            for statement in statements:
                conn.execute(statement)


class ExtensionContext:
    """What an extension gets from the host: the hub, its key, its own data folder, the database under the
    ext_ name rule, tracked tasks and broadcasts under its own key."""

    def __init__(self, hub: Any, key: str, host: "ExtensionHost"):
        self.hub, self.key = hub, key
        self._host = host
        self.db = _ExtensionDb(hub.db, key)
        self._data_dir: Path | None = None

    @property
    def data_dir(self) -> Path:
        """<data>/extensions/<key>/, created on first use. Everything an extension keeps goes there."""
        if self._data_dir is None:
            self._data_dir = Path(self.hub.data_dir) / "extensions" / self.key
            self._data_dir.mkdir(parents=True, exist_ok=True)
        return self._data_dir

    def create_task(self, coro: Any) -> asyncio.Task:
        """Starts a task the host tracks: on stop the host cancels it and waits at most STOP_TASK_WAIT_S."""
        task = asyncio.get_running_loop().create_task(coro)
        self._host._track(self.key, task)
        return task

    async def broadcast(self, data: Any) -> None:
        """Sends {"type": "ext", "key": key, "data": data} to the browsers. The host writes type and key;
        data cannot change them. 'ext' is no monitor message, so monitoring pages never get it. Unserializable
        data is refused here instead of failing the send to every client inside the hub's broadcast."""
        try:
            json.dumps(data)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"extension {self.key}: broadcast data is not JSON-serializable") from exc
        await self.hub.broadcast({"type": "ext", "key": self.key, "data": data})


@dataclass
class _Running:
    """A started extension: its instance plus everything the lookups (routes, files, tools, list) read."""

    key: str
    plugin_id: str
    manifest: Any
    instance: Any
    ctx: ExtensionContext
    routes: list = field(default_factory=list)          # (Route, compiled pattern)
    page: Page | None = None
    tools: list = field(default_factory=list)
    tasks: list = field(default_factory=list)
    web_dir: Path | None = None


class ExtensionHost:
    """The running extensions (hub.extensions). The hub drives the transaction; the host owns stopping and
    starting one extension and the lookups the web routes, the hello message and the assistant read."""

    def __init__(self, hub: Any):
        self.hub = hub
        self._running: dict[str, _Running] = {}
        self._failed: dict[str, str] = {}    # key -> problem text of the last failed start; configure() would
        #                                   # clear it, so the host reapplies it while the start stays unretried
        self._pending_tasks: dict[str, list] = {}

    # --- lookups (routes, files, tools, list) ---------------------------------------------------
    def get(self, key: str) -> _Running | None:
        return self._running.get(key)

    def _track(self, key: str, task: asyncio.Task) -> None:
        record = self._running.get(key)
        if record is not None:
            record.tasks.append(task)
        else:                                # a task started while starting, before the record is listed
            self._pending_tasks.setdefault(key, []).append(task)

    def list_entries(self) -> list[dict]:
        """One entry per running extension with a page, as the 'extensions' message carries it."""
        out = []
        for record in self._running.values():
            if record.page is None:
                continue
            page = record.page
            out.append({"key": record.key,
                        "tab": {"id": f"ext-{record.key}", "label": page.label, "icon": page.icon},
                        "scripts": [f"/ext/{record.key}/{quote(name)}" for name in page.scripts],
                        "styles": [f"/ext/{record.key}/{quote(name)}" for name in page.styles]})
        return out

    def list_message(self) -> dict:
        return {"type": "extensions", "extensions": self.list_entries()}

    async def send_list(self) -> None:
        await self.hub.broadcast(self.list_message())

    def snapshot(self) -> dict[str, tuple[_Running, AssistantTool]]:
        """Tools by name with their record, taken when a turn starts. Dispatch checks the record is still
        the running one, so an extension switched off mid-turn has no handler called."""
        return {tool.name: (record, tool) for record in self._running.values() for tool in record.tools}


    # --- the transaction (hub._reload_lock held by the caller) -----------------------------------
    def _desired(self) -> dict[str, Any]:
        """The extensions to run now, by key: switched on, usable and the owner of their key."""
        out = {}
        for plugin in plugins.REGISTRY.plugins("extension"):
            if not plugin.usable:
                continue
            owner = plugins.REGISTRY.find("extension", plugin.manifest.key)
            if owner is plugin:
                out[plugin.manifest.key] = plugin
        return out

    def forget_failures(self) -> None:
        """A rescan may retry a failed start (ADR 0011): the new discovery is a new attempt's occasion."""
        self._failed.clear()

    async def stop_unwanted(self) -> list[str]:
        """Stops what was switched off, vanished or changed (a different manifest than the running one).
        Returns the stopped keys, so the hub can send the list without them before a changed extension
        restarts under the same key (the page then disposes the old generation instead of keeping it)."""
        desired = self._desired()
        for key in list(self._failed):
            if key not in desired:             # switched off (or vanished): a later switch on may retry
                self._failed.pop(key, None)
        stopped = []
        for key, record in list(self._running.items()):
            plugin = desired.get(key)
            changed = plugin is None or plugin.manifest.id != record.plugin_id or plugin.manifest != record.manifest
            if changed:
                await self._stop(key)
                stopped.append(key)
        return stopped

    async def start_new(self) -> None:
        """Starts every switched-on extension that is not running and whose last start did not fail."""
        for key, plugin in self._desired().items():
            if key in self._failed:            # not retried, but the error stays visible as the block's problem
                if not plugin.problem:
                    plugin.problem = self._failed[key]
                continue
            if key not in self._running:
                await self._start(plugin)

    async def stop_all(self) -> None:
        """Stops every running extension (the hub's stop, before cameras and drivers)."""
        for key in list(self._running):
            await self._stop(key)

    # --- driver hooks ------------------------------------------------------------------------------
    async def driver_removed(self, printer_id: str, driver: Any) -> None:
        """driver_removed for every running extension, before an old driver's stop(). One extension's
        error stops neither the others nor the driver change."""
        for record in list(self._running.values()):
            hook = self._hook(record.instance, "driver_removed", record.key)
            if hook is None:
                continue
            try:
                await plugins.settle(hook(printer_id, driver))
            except Exception:
                log.warning("extension %s: driver_removed failed for %s", record.key, printer_id, exc_info=True)

    async def driver_added(self, printer_id: str, driver: Any) -> None:
        """driver_added for every running extension, after a new driver's successful start()."""
        for record in list(self._running.values()):
            hook = self._hook(record.instance, "driver_added", record.key)
            if hook is None:
                continue
            try:
                await plugins.settle(hook(printer_id, driver))
            except Exception:
                log.warning("extension %s: driver_added failed for %s", record.key, printer_id, exc_info=True)


    # --- one extension -----------------------------------------------------------------------------
    async def _start(self, plugin: Any) -> None:
        key = plugin.manifest.key
        ctx = ExtensionContext(self.hub, key, self)
        record = _Running(key=key, plugin_id=plugin.manifest.id, manifest=plugin.manifest,
                          instance=None, ctx=ctx, tasks=list(self._pending_tasks.pop(key, [])))
        try:
            cls = plugin.load()              # the entry class; an instance is made new on every start
            instance = cls(ctx)
            record.instance = instance
            start = getattr(instance, "start", None)
            if start is not None:
                await plugins.settle(start())
            for printer_id, driver in list(self.hub.drivers.items()):
                hook = getattr(instance, "driver_added", None)
                if hook is not None:
                    await plugins.settle(hook(printer_id, driver))
            record.routes = [(route, compile_route_path(route.path))
                             for route in self._call(instance, "routes") or []]
            record.page = self._call(instance, "page")
            record.tools = self._call(instance, "assistant_tools") or []
            self._check_routes_and_page(record)
            self._check_tools(record)
            module = inspect.getmodule(cls)
            if module is not None and getattr(module, "__file__", None):
                record.web_dir = Path(module.__file__).resolve().parent / "web"
        except Exception as exc:
            log.warning("extension %s: could not be started: %s", key, exc)
            name = tr_marked(plugin.manifest.name) if plugin.source == "builtin" else plugin.manifest.name
            problem = tr("The extension “{name}” could not be started: {error}", name=name, error=exc)
            self._failed[key] = problem
            plugin.problem = problem
            await self._stop_record(record)
            return
        record.tasks.extend(self._pending_tasks.pop(key, []))
        self._running[key] = record          # only now do routes, files, tools and the list see it

    @staticmethod
    def _call(instance: Any, name: str) -> Any:
        method = getattr(instance, name, None)
        return method() if method is not None else None

    @staticmethod
    def _check_routes_and_page(record: _Running) -> None:
        """Routes need a method and a path, the page must be a Page whose files are plain names: a bad
        declaration fails the start instead of breaking a request or the file server later."""
        for route in record.routes:
            route_obj = route[0]
            if not isinstance(route_obj, Route) or not str(route_obj.method or "").strip() or not route_obj.path:
                raise ValueError(tr("An extension route needs a method and a path."))
        if record.page is not None:
            if not isinstance(record.page, Page):
                raise ValueError(tr("An extension page must be a Page or None."))
            if record.page.tab_id != record.key:   # the list names the tab ext-<key>; a different id would be ignored
                raise ValueError(tr("An extension page tab_id must be its key."))
            if not isinstance(record.page.scripts, (list, tuple)) or not isinstance(record.page.styles, (list, tuple)):
                raise ValueError(tr("An extension page needs plain file names."))
            for name in (*record.page.scripts, *record.page.styles):
                if not name or name in (".", "..") or "/" in name or "\\" in name:
                    raise ValueError(tr("An extension page needs plain file names."))

    def _check_tools(self, record: _Running) -> None:
        """Tool names must start with '<key>_' and be unique in AMPI, the assistant's own tools included;
        a bad tool fails the start."""
        seen = {tool.name for other in self._running.values() for tool in other.tools}
        try:
            from ..assistant import TOOLS
            seen.update(tool["name"] for tool in TOOLS)
        except Exception:
            pass
        for tool in record.tools:
            if not isinstance(tool, AssistantTool):
                raise ValueError(tr("A tool of an extension must be an AssistantTool."))
            if not isinstance(tool.parameters, dict):
                raise ValueError(tr("A tool of an extension needs a parameters schema."))
            if not tool.name.startswith(f"{record.key}_"):
                raise ValueError(tr("A tool of the extension '{key}' must start with '{prefix}'.",
                                    key=record.key, prefix=f"{record.key}_"))
            if tool.name in seen:
                raise ValueError(tr("The tool '{name}' is already there.", name=tool.name))
            seen.add(tool.name)


    async def _stop(self, key: str) -> None:
        record = self._running.pop(key, None)     # out of every lookup before any await (ADR 0011)
        if record is not None:
            await self._stop_record(record)

    @staticmethod
    def _hook(instance: Any, name: str, key: str) -> Any:
        """An extension hook, looked up inside the step that uses it: a property that raises when read
        must not escape a stop step (every stop step runs even when an earlier one raised)."""
        try:
            return getattr(instance, name, None)
        except Exception:
            log.warning("extension %s: looking up %s failed", key, name, exc_info=True)
            return None

    async def _stop_record(self, record: _Running) -> None:
        """The stop order: driver_removed for every driver, cancel the tracked tasks (at most 5 s), then
        stop(). Every step runs even when an earlier one raised; errors are logged per step."""
        self._running.pop(record.key, None)
        record.tasks.extend(self._pending_tasks.pop(record.key, []))
        deadline = asyncio.get_running_loop().time() + STOP_TASK_WAIT_S   # one budget for the whole stop
        instance = record.instance
        if instance is not None:
            hook = self._hook(instance, "driver_removed", record.key)
            if hook is not None:
                for printer_id, driver in list(self.hub.drivers.items()):
                    try:
                        await plugins.settle(hook(printer_id, driver))
                    except Exception:
                        log.warning("extension %s: driver_removed failed for %s", record.key, printer_id,
                                    exc_info=True)
        await self._cancel_tracked(record, deadline)          # includes tasks the hooks above started
        if instance is not None:
            stop = self._hook(instance, "stop", record.key)
            if stop is not None:
                try:
                    await plugins.settle(stop())
                except Exception:
                    log.warning("extension %s: stop() failed", record.key, exc_info=True)
        await self._cancel_tracked(record, deadline)          # tasks stop() itself started, drained too

    async def _cancel_tracked(self, record: _Running, deadline: float) -> None:
        """Cancels the tracked tasks, then keeps draining tasks started from cancellation cleanup until
        none are pending -- a cleanup that creates a task must end before stop() runs, not after it. All
        rounds share the stop's one deadline, so a chain of spawning tasks cannot stretch the wait."""
        for _round in range(10):
            record.tasks.extend(self._pending_tasks.pop(record.key, []))
            if not record.tasks:
                return
            await self._cancel_tasks(record.key, record.tasks, deadline)
            record.tasks = []
            if not self._pending_tasks.get(record.key):
                return
        log.warning("extension %s: its tasks keep starting new tasks while being cancelled", record.key)

    async def _cancel_tasks(self, key: str, tasks: list, deadline: float | None = None) -> None:
        """Cancels and waits until the deadline (STOP_TASK_WAIT_S from now when none is given): a task
        that suppresses its cancellation must not hold the stop past it, so this waits with
        asyncio.wait (which returns on timeout) instead of awaiting the tasks themselves."""
        running = [task for task in tasks if not task.done()]
        for task in running:
            task.add_done_callback(_consume_task)
            task.cancel()
        if not running:
            return
        wait = STOP_TASK_WAIT_S if deadline is None else max(0.0, deadline - asyncio.get_running_loop().time())
        _done, pending = await asyncio.wait(running, timeout=wait)
        if pending:
            log.warning("extension %s: %d task(s) did not end within the stop budget and keep running",
                        key, len(pending))


def _consume_task(task: asyncio.Task) -> None:
    """Retrieves a cancelled task's outcome so a late exception is not reported as never retrieved."""
    if not task.cancelled():
        task.exception()
