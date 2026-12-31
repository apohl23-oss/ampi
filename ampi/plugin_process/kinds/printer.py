"""Printer drivers (kind ``printer``) in their own process.

AMPI's side is a PrinterDriver subclass made per building block (make_proxy). Its run() asks the host to make the
block's driver ("create" with the printer's own settings and a ref of AMPI's choosing) and then waits until the
process ends. The driver in the host runs its own connection loop, as it would in AMPI, and every state it publishes
reaches the proxy as a "publish" notification with that ref, which the proxy copies into its own PrinterState – the
first one right after create, so a state can never overtake the answer that names its handle. A process that ends
takes its drivers with it: run() raises, the base class reports the printer offline and calls run() again, which makes
the driver anew once the process is back.

Commands are calls with the handle. What the hub asks without waiting comes from what the host sends along with the
state ("traits": the class attributes, slot options, storage folders, the tool → slot map, which commands the block
has); the six helpers that depend on their arguments return awaitables, which the hub awaits (plugins.settle). A
command the block does not have never crosses: the proxy answers as PrinterDriver does, in AMPI's language.

Files move in pieces of protocol.CHUNK: an upload in "$put" calls before the upload call itself, a download, camera
image or preview larger than one piece in "$take" calls, a download from the printer's storage in "$next" calls.
"""

from __future__ import annotations

import abc
import asyncio
import dataclasses
import functools
import itertools
import json
import logging
import math
import types
import typing
import weakref
from collections import OrderedDict
from typing import Any, AsyncIterator

from ... import i18n, plugins
from ...i18n import tr
from ...model import Filament, PrinterState
from ...printers.base import NotSupported, PrinterDriver, PrinterError, TerminalInfo, TerminalReply
from ...printers.marlin_terminal import deadline_overrides as _terminal_deadlines
from ...printers.moonraker_terminal import command_timeout as _klipper_timeout
from .. import protocol as p
from .base import Adapter as BaseAdapter
from .base import settle

log = logging.getLogger(__name__)

CREATE_TIMEOUT_S = 30.0         # the block's constructor and start(); its connection is made afterwards, in its task
COMMAND_TIMEOUT_S = 30.0         # ADR 0003, decision 5
FILE_TIMEOUT_S = 600.0          # a large file to or from a slow printer; one piece of it at a time
CLOSE_TIMEOUT_S = 10.0
MAX_TRANSFER = 512 * 1024 * 1024    # more than AMPI takes for one file (gcode_check.MAX_BYTES)
MAX_OPEN_TRANSFERS = 4
MAX_TEXT = 4000
MAX_ITEMS = 2000

# The commands of PrinterDriver a proxy forwards; the helpers that depend on their arguments; and the commands that
# may take as long as a file needs.
COMMANDS = ("pause", "resume", "cancel", "set_temperature", "set_fan", "heaters_off", "emergency_stop",
            "firmware_restart", "jog", "home", "extrude", "set_speed", "set_light", "clear_plate", "list_files",
            "start_print", "upload", "print_usage", "skip_objects", "set_z_offset", "set_auto_off", "set_slot",
            "list_storage", "delete_storage", "thumbnail", "download", "snapshot", "keep_heaters_on",
            "end_heat_hold", "calibrate", "apply_calibration", "answer_prompt", "list_macros", "run_macro",
            "send_terminal", "terminal_macros")
HELPERS = ("mapped_heads", "slot_proposal", "filament_mapping", "slot_suggestion", "check_slot", "upload_path")
STREAMS = ("read_storage",)
SLOW = frozenset({"upload", "download", "start_print", "list_files", "list_storage", "delete_storage",
                  "print_usage", "thumbnail", "read_storage"})
# What a driver may skip while its printer is not connected, as PrinterDriver does: nothing, or None
QUIET = frozenset({"snapshot", "thumbnail", "print_usage", "keep_heaters_on", "end_heat_hold"})
HELPER_DEFAULTS = {"mapped_heads": None, "slot_proposal": {}, "slot_suggestion": ("", ""), "upload_path": ""}
# Fields of the state that the hub sets or that come from the settings, never from the block
KEEP = frozenset({"id", "name", "updated", "plate_clear", "queued", "preheat", "job", "watch"})
SKIP_IN = {Filament: frozenset({"spool"})}
TRANSFER_KEY = "$transfer"
TERMINAL_RECHECK_TIMEOUT_S = 5.0     # the block-side recheck's wait for AMPI's answer; on expiry it aborts
TERMINAL_ACCEPTED_TIMEOUT_S = 30.0   # only the accepted marker crosses as a call; the reply is a notification
TERMINAL_WATCHDOG_MARGIN_S = 60.0    # the proxy abandons a command this long after the largest family bound
_TERMINAL_SPECIAL = frozenset({"send_terminal", "terminal_macros"})  # handled by the proxy itself, not _call


def not_provided(name: str) -> str:
    return tr("The building block “{name}” does not provide a printer driver.", name=name)


def own_settings(cfg: dict, manifest: plugins.Manifest) -> dict:
    """The printer's settings a block gets: the generic ones (id, name, host …) and the fields of its manifest."""
    keys = (*plugins.GENERIC_PRINTER_KEYS, *(field.key for field in manifest.fields))
    return {key: cfg[key] for key in keys if key in cfg}


# --- The state on the wire --------------------------------------------------------------------------------------------
def _finite(value: Any) -> Any:
    """JSON without NaN and Infinity, which the wire format refuses: a sensor that reads nothing reads None."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(item) for item in value]
    return value


def wire_state(state: PrinterState) -> dict:
    """The driver's state as the host sends it: without what AMPI keeps itself (KEEP, the spool of a slot)."""
    data = dataclasses.asdict(state)
    for key in KEEP:
        data.pop(key, None)
    for filament in data.get("filaments") or []:
        filament.pop("spool", None)
    return _finite(data)


@functools.cache
def _hints(cls: type) -> dict[str, Any]:
    return typing.get_type_hints(cls)


def _convert(value: Any, hint: Any) -> Any:
    """value as the type hint of a state field says, or ValueError: a block in its own process may be anyone's, and
    what it reports must not break AMPI's pages, its checks or its event log."""
    origin = typing.get_origin(hint)
    if origin in (typing.Union, types.UnionType):
        options = typing.get_args(hint)
        if value is None and type(None) in options:
            return None
        for option in options:
            if option is type(None):
                continue
            try:
                return _convert(value, option)
            except ValueError:
                pass
        raise ValueError(f"{value!r} is none of {hint}")
    if hint is Any or hint is object:
        return value
    if hint is bool:
        if isinstance(value, bool):
            return value
        raise ValueError(f"{value!r} is not a bool")
    if hint is int:
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        raise ValueError(f"{value!r} is not an int")
    if hint is float:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            return float(value)
        raise ValueError(f"{value!r} is not a number")
    if hint is str:
        if isinstance(value, str):
            return value[:MAX_TEXT]
        raise ValueError(f"{value!r} is not a string")
    if origin is list or hint is list:
        if not isinstance(value, list) or len(value) > MAX_ITEMS:
            raise ValueError("not a list, or too long")
        item = (typing.get_args(hint) or (Any,))[0]
        return [_convert(element, item) for element in value]
    if origin is dict or hint is dict:
        if not isinstance(value, dict) or len(value) > MAX_ITEMS:
            raise ValueError("not an object, or too large")
        args = typing.get_args(hint)
        if not args:
            return value
        return {str(key): _convert(item, args[1]) for key, item in value.items()}
    if isinstance(hint, type) and dataclasses.is_dataclass(hint):
        if not isinstance(value, dict):
            raise ValueError(f"{hint.__name__} must be an object")
        hints, skip, kwargs = _hints(hint), SKIP_IN.get(hint, frozenset()), {}
        for field in dataclasses.fields(hint):
            if field.name in value and field.name not in skip:
                kwargs[field.name] = _convert(value[field.name], hints[field.name])
            elif field.default is dataclasses.MISSING and field.default_factory is dataclasses.MISSING:
                raise ValueError(f"{hint.__name__} without {field.name}")
        return hint(**kwargs)
    raise ValueError(f"no rule for {hint}")


def apply_state(state: PrinterState, data: dict) -> list[str]:
    """Copies the block's state into AMPI's, field by field. A field that does not fit keeps its last value; the
    names of those fields come back, for the log."""
    hints, refused = _hints(PrinterState), []
    for field in dataclasses.fields(PrinterState):
        if field.name in KEEP or field.name not in data:
            continue
        try:
            value = _convert(data[field.name], hints[field.name])
        except ValueError:
            refused.append(field.name)
            continue
        setattr(state, field.name, value)
    return refused


_TERMINAL_FAMILIES = frozenset({"marlin", "klipper", "reprap"})
_TERMINAL_TRANSPORTS = frozenset({"usb", "moonraker", "rrf-http", "rrf-sbc", "demo"})
_TERMINAL_OUTCOME_SET = frozenset({"ok", "error", "timeout", "not_confirmed", "disconnected", "busy",
                                   "halted", "aborted", "superseded"})


def _terminal_info_from(value: Any) -> TerminalInfo | None:
    """Strictly rebuilds a TerminalInfo from its trait dict; ValueError on anything malformed (the trait is
    then logged and treated as no terminal, never breaking publish). Nothing is coerced or truncated:
    an integral float for an int field, an over-long string or an out-of-domain value is rejected."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("terminal_info must be an object")
    fields = {field.name for field in dataclasses.fields(TerminalInfo)}
    if set(value) - fields:
        raise ValueError("terminal_info has unknown fields")
    for name in fields - {"simulated"}:
        if name not in value:
            raise ValueError(f"terminal_info without {name}")
    if not isinstance(value["family"], str) or not isinstance(value["transport"], str) \
            or value["family"] not in _TERMINAL_FAMILIES or value["transport"] not in _TERMINAL_TRANSPORTS:
        raise ValueError("terminal_info family or transport is not known")
    for name in ("keepalive", "emergency_parser", "marlin_1x_line_number"):
        if value[name] is not None and not isinstance(value[name], bool):
            raise ValueError(f"terminal_info {name} must be a bool or None")
    for name in ("multi_line", "simulated"):
        if name in value and not isinstance(value[name], bool):
            raise ValueError(f"terminal_info {name} must be a bool")
    for name in ("max_line_length", "max_reply_lines"):
        if not isinstance(value[name], int) or isinstance(value[name], bool) or value[name] < 0:
            raise ValueError(f"terminal_info {name} must be a non-negative int")
    return TerminalInfo(family=value["family"], transport=value["transport"],
                        keepalive=value["keepalive"], emergency_parser=value["emergency_parser"],
                        marlin_1x_line_number=value["marlin_1x_line_number"],
                        multi_line=value["multi_line"], max_line_length=value["max_line_length"],
                        max_reply_lines=value["max_reply_lines"], simulated=value.get("simulated", False))


def _terminal_reply_from(value: Any) -> TerminalReply:
    """Rebuilds a TerminalReply from its wire dict, validating the whole reply first: unknown fields,
    wrong JSON types, non-list or non-string lines, too many or over-long lines, or a negative or
    non-finite elapsed all yield one safe error reply — even when the outcome claims "ok"."""
    bad = TerminalReply("error", error="terminal.error")
    if not isinstance(value, dict) or set(value) - {"outcome", "lines", "error", "elapsed_s"}:
        return bad
    outcome, lines = value.get("outcome"), value.get("lines", [])
    error, elapsed = value.get("error", ""), value.get("elapsed_s", 0.0)
    if not isinstance(outcome, str) or outcome not in _TERMINAL_OUTCOME_SET \
            or not isinstance(error, str) or len(error) > MAX_TEXT:
        return bad
    if not isinstance(lines, list) or len(lines) > MAX_ITEMS \
            or any(not isinstance(item, str) or len(item) > MAX_TEXT for item in lines):
        return bad
    if not isinstance(elapsed, (int, float)) or isinstance(elapsed, bool) \
            or not math.isfinite(elapsed) or elapsed < 0:
        return bad
    return TerminalReply(outcome, lines=list(lines), error=error, elapsed_s=float(elapsed))


# --- AMPI's side ----------------------------------------------------------------------------------------------------
# The drivers that wait for the state of a process, by the ref each sent with its create
_ROUTES: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_REFS = itertools.count(1)
_ORPHANS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()     # handles already being closed, per process
_CLOSING: set[asyncio.Task] = set()


def _routes(process) -> dict[int, ProcessPrinter]:
    routes = _ROUTES.get(process)
    if routes is None:
        routes = _ROUTES[process] = {}
    return routes


def _publish(process, params: Any) -> None:
    if not isinstance(params, dict):
        return
    driver = _routes(process).get(params.get("ref"))
    if driver is not None:
        driver._take(params)
        return
    # A driver whose printer AMPI stopped while it was being made: nobody waits for it, and it must not stay
    # connected to the printer next to the one AMPI makes instead
    handle = params.get("handle")
    seen = _ORPHANS.setdefault(process, set())
    if isinstance(handle, int) and (process.generation, handle) not in seen:
        seen.add((process.generation, handle))
        task = asyncio.get_running_loop().create_task(_close_orphan(process, handle))
        _CLOSING.add(task)
        task.add_done_callback(_CLOSING.discard)


_RECHECKS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # (handle, command id) -> (proxy, fn)


def _route_terminal(process, kind: str, params: Any) -> None:
    """Routes one terminal notification to its proxy by ref, like a publish. The route is registered
    before create, so a notification for an unknown ref belongs to nobody: dropped, never buffered."""
    if not isinstance(params, dict):
        return
    driver = _routes(process).get(params.get("ref"))
    if driver is None:
        log.debug("%s: terminal %s for an unknown printer ref dropped", process.id, kind)
        return
    driver._take_terminal(kind, params)


def _terminal_entry(process, params: Any) -> None:
    _route_terminal(process, "entry", params)


def _terminal_reply_notification(process, params: Any) -> None:
    _route_terminal(process, "reply", params)


def _rechecks(process) -> dict:
    entries = _RECHECKS.get(process)
    if entries is None:
        entries = _RECHECKS[process] = {}
    return entries


async def _recheck_request(process, params: Any) -> str:
    """The block's terminal.recheck request: only an open command of the named handle may be rechecked;
    anything else is denied (the block process turns a refusal into its abort key)."""
    if not isinstance(params, dict):
        raise PermissionError("terminal.recheck denied")
    handle, command_id = params.get("handle"), params.get("command_id")
    if not isinstance(handle, int) or isinstance(handle, bool) or not isinstance(command_id, str):
        raise PermissionError("terminal.recheck denied")
    entry = _rechecks(process).get((handle, command_id))
    if entry is None:
        raise PermissionError("terminal.recheck denied")
    _proxy, fn = entry
    if fn is None:
        return ""
    try:
        result = fn()
        if asyncio.iscoroutine(result):
            result = await result
    except asyncio.CancelledError:
        raise
    except Exception:
        return "terminal.disconnected"
    return result if isinstance(result, str) else "terminal.disconnected"


async def _close_orphan(process, handle: int) -> None:
    try:
        await process.ask_running("close", {"handle": handle}, CLOSE_TIMEOUT_S)
    except plugins.PluginError:
        pass


def _int_keys(value: Any) -> dict[int, Any]:
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, item in value.items():
        try:
            result[int(key)] = item
        except (TypeError, ValueError):
            continue
    return result


class ProcessPrinter(PrinterDriver):
    """A printer driver of a building block in its own process, as the hub sees it. make_proxy makes one subclass
    per building block, with its plugin."""

    plugin: plugins.Plugin

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        self.kind = self.plugin.manifest.key
        self.state.kind = self.kind
        self._process = None
        self._handle: int | None = None
        self._ref: int | None = None
        self._generation = 0
        self._provides: frozenset[str] = frozenset()
        self._tasks: set[asyncio.Task] = set()
        self._warned = False
        # What the host sends along with the state; instance attributes hide PrinterDriver's class attributes
        self.remaps_gcode = False
        self.start_needs_mapping = False
        self.detects_spools = False
        self._slot_options: dict | None = None
        self._cache_folder = ""
        self._storage_folders: list[tuple[str, str]] = []
        self._tool_slots: dict[int, str] = {}
        self._terminal_info: TerminalInfo | None = None
        self._terminal_commands_cache: frozenset[str] | None = None
        self._terminal_flags = {"quarantined": False, "stopped": False, "waiting": False}
        self._terminal_pending: dict[str, asyncio.Future] = {}
        self._terminal_tombstones: set[str] = set()   # abandoned command ids whose outcome is still unknown
        self._warned_terminal = False

    @property
    def terminal_sink(self):        # type: ignore[override]  forwarded to the block when it changes
        return getattr(self, "_terminal_sink_value", None)

    @terminal_sink.setter
    def terminal_sink(self, value) -> None:
        previous = getattr(self, "_terminal_sink_value", None)
        self._terminal_sink_value = value
        if value is not previous and getattr(self, "_process", None) is not None and self.connected:
            self._schedule_sink_sync()

    def _schedule_sink_sync(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return                  # no loop here: run() syncs the sink again when the block connects
        task = loop.create_task(self._sync_block_sink())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _sync_block_sink(self, initial: bool = False) -> None:
        process, handle = getattr(self, "_process", None), getattr(self, "_handle", None)
        if process is None or handle is None:
            return
        if initial and self._terminal_sink_value is None:
            return                  # a fresh block driver has no sink; only an installed one is forwarded
        try:
            await process.ask_running("terminal_sink",
                                      {"handle": handle, "installed": self._terminal_sink_value is not None},
                                      COMMAND_TIMEOUT_S)
        except plugins.PluginError:
            pass

    @property
    def terminal_quarantined(self) -> bool:
        # the proxy's own latch (an abandoned command, kinds/printer.py send_terminal) or's with the trait
        return bool(getattr(self, "_terminal_tombstones", None)) or self._terminal_flags["quarantined"]

    @property
    def terminal_stopped(self) -> bool:
        return self._terminal_flags["stopped"]

    @property
    def terminal_waiting(self) -> bool:
        return self._terminal_flags["waiting"]

    @property
    def connected(self) -> bool:
        process = self._process
        return (process is not None and self._handle is not None and process.running
                and process.generation == self._generation)

    # --- Lifecycle -----------------------------------------------------------------------------------------------
    async def run(self) -> None:
        from .. import HOSTS

        process = HOSTS.process(self.plugin)
        process.listeners.setdefault("publish", functools.partial(_publish, process))
        process.listeners.setdefault("terminal_entry", functools.partial(_terminal_entry, process))
        process.listeners.setdefault("terminal_reply", functools.partial(_terminal_reply_notification, process))
        ref = next(_REFS)
        routes = _routes(process)
        routes[ref] = self                  # before create: its first state may come before its answer is read
        params = {"cfg": own_settings(self.cfg, self.plugin.manifest), "language": i18n.get_language(), "ref": ref,
                  "terminal_sink": self._terminal_sink_value is not None}
        try:
            answer = await process.ask("create", params, CREATE_TIMEOUT_S)
            if not isinstance(answer, dict) or not isinstance(answer.get("handle"), int):
                raise plugins.PluginError(tr("The building block “{name}” cannot take this: {error}",
                                             name=process.name, error="create"))
        except plugins.PluginError as exc:       # cannot start, broken, waiting to start again: the card says why
            routes.pop(ref, None)
            self.set_offline(str(exc))
            raise
        except BaseException:
            routes.pop(ref, None)
            raise
        self._process, self._handle, self._ref = process, answer["handle"], ref
        self._generation = process.generation
        self._terminal_tombstones.clear()   # a fresh process owes no answer for an abandoned command
        await self._sync_block_sink(initial=True)
        await process.wait_ended(self._generation)      # cancelled by stop(): close() ends the block's driver
        self._forget()
        text = tr("The building block “{name}” stopped: {error}", name=process.name,
                  error=process.error or tr("not running"))
        self.set_offline(text)
        raise plugins.PluginError(text)

    async def close(self) -> None:
        process, handle, generation = self._process, self._handle, self._generation
        self._forget()
        # Not published: the hub has let go of this driver, and a state from it would bring the printer back
        self.state.online = False
        if process is not None and handle is not None and process.generation == generation:
            try:
                await process.ask_running("close", {"handle": handle}, CLOSE_TIMEOUT_S)
            except plugins.PluginError:
                pass

    def _forget(self) -> None:
        if self._process is not None:
            _routes(self._process).pop(self._ref, None)
        self._process, self._handle, self._ref = None, None, None
        self._disconnected_pending()

    def _disconnected_pending(self) -> None:
        """The process died or this driver was closed with terminal commands open: end them disconnected."""
        pending, self._terminal_pending = self._terminal_pending, {}
        for future in pending.values():
            if not future.done():
                future.set_result(TerminalReply("disconnected", error="terminal.disconnected"))

    def refresh(self) -> None:
        """A new language: the block rebuilds its labels in it."""
        if self.connected:
            task = asyncio.get_running_loop().create_task(self._refresh())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _refresh(self) -> None:
        try:
            await self._process.ask_running("call", {"handle": self._handle, "method": "refresh",
                                                     "args": [i18n.get_language()]}, COMMAND_TIMEOUT_S)
        except (plugins.PluginError, AttributeError) as exc:
            log.debug("%s: refresh: %s", self.cfg.get("name"), exc)

    # --- What the block reports ----------------------------------------------------------------------------------
    def _take(self, message: dict) -> None:
        traits = message.get("traits")
        if isinstance(traits, dict):
            self._traits(traits)
        state = message.get("state")
        if isinstance(state, dict):
            refused = apply_state(self.state, state)
            if refused and not self._warned:
                self._warned = True
                log.warning("%s: the building block reports fields AMPI cannot use: %s", self.cfg.get("name"),
                            ", ".join(refused))
            self.publish()

    def _traits(self, traits: dict) -> None:
        self.remaps_gcode = traits.get("remaps_gcode") is True
        self.start_needs_mapping = traits.get("start_needs_mapping") is True
        self.detects_spools = traits.get("detects_spools") is True
        options = traits.get("slot_options")
        self._slot_options = options if isinstance(options, dict) else None
        folder = traits.get("cache_folder")
        self._cache_folder = folder if isinstance(folder, str) else ""
        folders = traits.get("storage_folders")
        self._storage_folders = [(str(item[0]), str(item[1])) for item in folders or []
                                 if isinstance(item, list) and len(item) == 2] if isinstance(folders, list) else []
        self._tool_slots = {tool: str(slot) for tool, slot in _int_keys(traits.get("tool_slots")).items()}
        provides = traits.get("provides")
        self._provides = frozenset(name for name in provides or [] if isinstance(name, str)) \
            if isinstance(provides, list) else frozenset()
        try:
            self._terminal_info = _terminal_info_from(traits.get("terminal_info"))
        except (ValueError, TypeError):
            self._terminal_info = None
            if not self._warned_terminal:
                self._warned_terminal = True
                log.warning("%s: the building block reports a terminal descriptor AMPI cannot use",
                            self.cfg.get("name"))
        commands = traits.get("terminal_commands")
        self._terminal_commands_cache = frozenset(item.upper() for item in commands if isinstance(item, str)) \
            if isinstance(commands, list) else None
        self._terminal_flags = {
            "quarantined": traits.get("terminal_quarantined") is True,
            "stopped": traits.get("terminal_stopped") is True,
            "waiting": traits.get("terminal_waiting") is True}

    def provides(self, name: str) -> bool:
        return name in self._provides

    # --- The manual G-code terminal (the descriptor and flags travel as traits) -----------------------------
    def terminal_info(self) -> TerminalInfo | None:
        return self._terminal_info

    def terminal_commands(self) -> frozenset[str] | None:
        return self._terminal_commands_cache

    async def terminal_macros(self, max_age_s: float = 60.0) -> frozenset[str] | None:
        if not self.connected:
            return None
        if "terminal_macros" not in self._provides:
            return None
        try:
            value = await self._helper("terminal_macros", max_age_s)
        except PrinterError:
            return None
        if not isinstance(value, (list, tuple, set, frozenset)):
            return None
        return frozenset(str(item).upper() for item in value if isinstance(item, str))

    def _take_terminal(self, kind: str, params: dict) -> None:
        if kind == "entry":
            sink = self.terminal_sink
            if sink is None:
                return                      # the terminal extension is off: drop, as _terminal_emit does
            direction, text = params.get("direction"), params.get("text")
            source, command_id, stamp = params.get("source"), params.get("command_id"), params.get("stamp")
            if not all(isinstance(item, str) for item in (direction, text, source, command_id)):
                return
            if not isinstance(stamp, (int, float)) or isinstance(stamp, bool) or not math.isfinite(stamp):
                return
            try:
                sink(direction, text, source, command_id, float(stamp))   # origin stamp preserved
            except Exception:
                log.exception("%s: terminal sink failed", self.cfg.get("name", "?"))
            return
        if kind == "reply":
            command_id = params.get("command_id")
            if not isinstance(command_id, str):
                return
            reply = _terminal_reply_from(params.get("reply"))   # validated first, then it may clear...
            self._terminal_tombstones.discard(command_id)        # ...an abandoned command's tombstone
            future = self._terminal_pending.get(command_id)
            if future is not None and not future.done():
                future.set_result(reply)

    async def send_terminal(self, line: str, *, command_id: str, timeout: float | None = None,
                            recheck=None) -> TerminalReply:
        """An accepted-command call: the block answers at once and its final reply comes later as a
        notification, so a wait of minutes never trips the generic process time-out. The wait here
        follows the drivers' shared terminal time-out table, not COMMAND_TIMEOUT_S."""
        if "send_terminal" not in self._provides:
            raise NotSupported("This printer has no manual G-code terminal.")
        if command_id in self._terminal_pending:
            return TerminalReply("busy", error="terminal.busy")
        if self._terminal_tombstones:
            return TerminalReply("busy", error="terminal.quarantined")
        if not self.connected:
            return TerminalReply("disconnected", error="terminal.disconnected")
        process, handle = self._process, self._handle
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._terminal_pending[command_id] = future
        _rechecks(process)[(handle, command_id)] = (self, recheck)
        # The block driver owns the command deadline; this wait is only a transport watchdog: the
        # largest outer bound any family's shared table allows for this line, plus a margin.
        keepalive = self._terminal_info.keepalive if self._terminal_info is not None else None
        bounds: list[float] = []
        try:
            bounds.append(max(_terminal_deadlines(line, keepalive, None).values()))
        except Exception:
            pass
        try:
            bounds.append(float(_klipper_timeout(line)))
        except Exception:
            pass
        if timeout is not None:
            bounds.append(float(timeout))
        wait_s = max(bounds or [60.0]) + TERMINAL_WATCHDOG_MARGIN_S
        started = asyncio.get_running_loop().time()
        abandoned = False
        try:
            with process.offering("terminal.recheck", functools.partial(_recheck_request, process)):
                from ..process import RemoteError

                try:
                    answer = await process.ask(
                        "call", {"handle": handle, "method": "send_terminal", "args": [line],
                                 "kwargs": {"command_id": command_id, "timeout": timeout}},
                        TERMINAL_ACCEPTED_TIMEOUT_S)
                except asyncio.CancelledError:
                    abandoned = True
                    raise
                except RemoteError as exc:
                    if exc.type == "TerminalBusy":
                        return TerminalReply("busy", error="terminal.busy")
                    abandoned = True
                    return TerminalReply("disconnected", error="terminal.disconnected")
                except Exception:
                    abandoned = True
                    return TerminalReply("disconnected", error="terminal.disconnected")
                if self._process is not process:
                    abandoned = True
                    return TerminalReply("disconnected", error="terminal.disconnected")
                if not isinstance(answer, dict) or answer.get("accepted") is not True \
                        or answer.get("command_id") != command_id:
                    abandoned = True
                    return TerminalReply("error", error="terminal.error")
                try:
                    reply = await asyncio.wait_for(asyncio.shield(future), wait_s)
                except asyncio.TimeoutError:
                    abandoned = True
                    return TerminalReply("timeout", error="terminal.timeout",
                                         elapsed_s=asyncio.get_running_loop().time() - started)
                return reply
        except asyncio.CancelledError:
            abandoned = True
            raise
        finally:
            _rechecks(process).pop((handle, command_id), None)
            if self._terminal_pending.get(command_id) is future:
                self._terminal_pending.pop(command_id, None)
            if abandoned:
                # the outcome is unknown now: latch the quarantine until the block's final reply for
                # this command arrives (or the process reconnects), and tell the block to stop it
                self._terminal_tombstones.add(command_id)
                self._schedule_block_cancel(process, handle, command_id)

    def _schedule_block_cancel(self, process, handle: int, command_id: str) -> None:
        async def cancel() -> None:
            try:
                answer = await process.ask_running("terminal_cancel",
                                                   {"handle": handle, "command_id": command_id}, 5.0)
            except Exception:
                return                  # best effort: the process may be gone; the tombstone remembers
            if isinstance(answer, dict) and answer.get("running") is False:
                self._terminal_tombstones.discard(command_id)   # nothing runs, so nothing is unknown

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(cancel())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- Calls ---------------------------------------------------------------------------------------------------
    async def _invoke(self, method: str, args: tuple | list = (), kwargs: dict | None = None,
                      timeout: float | None = None) -> dict:
        """One call to the driver in the block; the answer's envelope. PrinterError when it is not connected or the
        call fails, NotSupported when the block raised that."""
        if not self.connected:
            raise PrinterError(tr("The printer is not connected."))
        params: dict = {"handle": self._handle, "method": method, "args": p.encode(list(args))}
        if kwargs:
            params["kwargs"] = p.encode(kwargs)
        from ..process import RemoteError

        try:
            answer = await self._process.ask("call", params, timeout or (
                FILE_TIMEOUT_S if method in SLOW else COMMAND_TIMEOUT_S))
        except RemoteError as exc:
            if exc.type == "NotSupported":
                raise NotSupported(str(exc)) from None
            raise PrinterError(str(exc)) from None
        except plugins.PluginError as exc:
            raise PrinterError(str(exc)) from None
        return answer if isinstance(answer, dict) else {}

    async def _call(self, method: str, *args, **kwargs) -> Any:
        if not self.connected:
            if method in QUIET:
                return None
            raise PrinterError(tr("The printer is not connected."))
        if method not in self._provides:                    # what the block does not have, PrinterDriver answers
            return await settle(getattr(PrinterDriver, method)(self, *args, **kwargs))
        if method == "upload" and len(args) == 2 and isinstance(args[1], (bytes, bytearray, memoryview)):
            args = (args[0], await self._put(bytes(args[1])))
        answer = await self._invoke(method, args, kwargs)
        if method == "snapshot":
            stale = answer.get("stale_image_time")
            self.stale_image_time = (float(stale) if isinstance(stale, (int, float)) and not isinstance(stale, bool)
                                     and math.isfinite(stale) else None)
        value = await self._fetch(p.decode(answer.get("value")))
        if method in ("snapshot", "thumbnail") and isinstance(value, list) and len(value) == 2:
            return value[0], value[1]                       # (image, content type), as from a driver in AMPI
        return value

    async def _put(self, data: bytes) -> Any:
        """A file for an upload: inline when it is small, else in pieces, then named by its transfer token."""
        if len(data) <= p.CHUNK:
            return data
        token = None
        for start in range(0, len(data), p.CHUNK):
            answer = await self._invoke("$put", [token, data[start:start + p.CHUNK]], timeout=FILE_TIMEOUT_S)
            token = answer.get("value")
        return {TRANSFER_KEY: token}

    async def _fetch(self, value: Any) -> Any:
        """A value from the block with every large file in it fetched piece by piece."""
        if isinstance(value, dict):
            if TRANSFER_KEY in value and len(value) == 2 and isinstance(value.get("size"), int):
                return await self._take_transfer(str(value[TRANSFER_KEY]), value["size"])
            return {key: await self._fetch(item) for key, item in value.items()}
        if isinstance(value, list):
            return [await self._fetch(item) for item in value]
        return value

    async def _take_transfer(self, token: str, size: int) -> bytes:
        if not 0 <= size <= MAX_TRANSFER:
            raise PrinterError(tr("The building block “{name}” cannot take this: {error}",
                                  name=self._process.name if self._process else "?", error="size"))
        data = bytearray()
        while len(data) < size:
            piece = p.decode((await self._invoke("$take", [token, len(data)], timeout=FILE_TIMEOUT_S)).get("value"))
            if not isinstance(piece, bytes) or not piece:
                raise PrinterError(tr("The building block “{name}” cannot take this: {error}",
                                      name=self._process.name if self._process else "?", error="transfer"))
            data += piece
        return bytes(data[:size])

    async def _helper(self, method: str, *args) -> Any:
        if not self.connected:
            if method in HELPER_DEFAULTS:                   # the G-code check of a file works without the printer
                return HELPER_DEFAULTS[method]
            raise PrinterError(tr("The printer is not connected."))
        if method not in self._provides:
            return await settle(getattr(PrinterDriver, method)(self, *args))
        return p.decode((await self._invoke(method, args)).get("value"))

    # --- What the hub asks without waiting -----------------------------------------------------------------------
    def tool_slots(self) -> dict[int, str]:
        return dict(self._tool_slots)

    def slot_options(self) -> dict | None:
        return self._slot_options

    def cache_folder(self) -> str:
        return self._cache_folder

    def storage_folders(self) -> list[tuple[str, str]]:
        return list(self._storage_folders)

    # --- The helpers that depend on their arguments (the hub awaits them) -----------------------------------------
    async def mapped_heads(self, mappings):
        value = await self._helper("mapped_heads", mappings)
        heads = {key: head for key, head in _int_keys(value).items()
                 if isinstance(head, int) and not isinstance(head, bool)}
        return heads or None

    async def slot_proposal(self, tools: list[dict]) -> dict[str, str]:
        value = await self._helper("slot_proposal", tools)
        return {str(key): str(slot) for key, slot in value.items()} if isinstance(value, dict) else {}

    async def filament_mapping(self, tools: list[dict], chosen: dict | None):
        value = await self._helper("filament_mapping", tools, chosen)
        if not (isinstance(value, (list, tuple)) and len(value) == 2 and isinstance(value[1], list)):
            raise PrinterError(tr("The building block “{name}” cannot take this: {error}",
                                  name=self._process.name if self._process else "?", error="filament_mapping"))
        return value[0], [str(word) for word in value[1]]

    async def slot_suggestion(self, material: str, color: str) -> tuple[str, str]:
        value = await self._helper("slot_suggestion", material, color)
        return (str(value[0]), str(value[1])) if isinstance(value, (list, tuple)) and len(value) == 2 else ("", "")

    async def check_slot(self, slot: str, material: str, color: str) -> tuple[str, str, str, str]:
        value = await self._helper("check_slot", slot, material, color)
        if not (isinstance(value, (list, tuple)) and len(value) == 4):
            raise PrinterError(tr("The building block “{name}” cannot take this: {error}",
                                  name=self._process.name if self._process else "?", error="check_slot"))
        return tuple(str(item) for item in value)       # type: ignore[return-value]

    async def upload_path(self, filename: str) -> str:
        value = await self._helper("upload_path", filename)
        return value if isinstance(value, str) else ""

    # --- The download from the printer's storage ------------------------------------------------------------------
    async def read_storage(self, path: str) -> AsyncIterator:
        if not self.connected:
            raise PrinterError(tr("The printer is not connected."))
        if "read_storage" not in self._provides:
            async for item in PrinterDriver.read_storage(self, path):
                yield item
            return
        opened = p.decode((await self._invoke("$open", [path])).get("value"))
        if not isinstance(opened, dict) or not isinstance(opened.get("stream"), str):
            raise PrinterError(tr("The printer is not connected."))
        token, finished = opened["stream"], False
        size = opened.get("size")
        try:
            yield size if isinstance(size, int) and not isinstance(size, bool) else None
            while True:
                piece = p.decode((await self._invoke("$next", [token], timeout=FILE_TIMEOUT_S)).get("value"))
                if piece is None:
                    finished = True
                    return
                if not isinstance(piece, bytes):
                    raise PrinterError(tr("The printer is not connected."))
                yield piece
        finally:
            if not finished and self.connected:
                try:
                    await self._invoke("$done", [token])
                except PrinterError:
                    pass


def _forwarding(name: str):
    async def command(self, *args, **kwargs):
        return await self._call(name, *args, **kwargs)

    command.__name__ = command.__qualname__ = name
    command.__doc__ = f"Forwarded to the building block's driver: {name}."
    return command


for _name in COMMANDS:
    if _name not in _TERMINAL_SPECIAL:
        setattr(ProcessPrinter, _name, _forwarding(_name))
abc.update_abstractmethods(ProcessPrinter)        # PrinterDriver's abstract commands are there now


def make_proxy(plugin: plugins.Plugin) -> type:
    """The driver class AMPI makes printers of this type from (Plugin.load returns it, create_driver makes it)."""
    name = "".join(part.capitalize() for part in plugin.manifest.key.replace("-", "_").split("_")) or "Block"
    return type(f"{name}ProcessPrinter", (ProcessPrinter,), {"plugin": plugin, "kind": plugin.manifest.key})


# --- The host's side --------------------------------------------------------------------------------------------------
def _quietly(method, default):
    """A synchronous helper's answer for the traits, or its default when it is not synchronous or fails."""
    try:
        value = method()
    except Exception:
        log.debug("%s failed", getattr(method, "__name__", method), exc_info=True)
        return default
    if asyncio.iscoroutine(value):
        value.close()
        return default
    return value


def _quiet_flag(driver: Any, name: str) -> bool:
    try:
        return bool(getattr(driver, name))
    except Exception:
        return False


class Adapter(BaseAdapter):
    def __init__(self, host, entry: Any, params: dict):
        self._dirty: set[int] = set()
        self._sent: dict[int, str] = {}         # the traits last sent, per handle
        self._refs: dict[int, int] = {}         # AMPI's ref of each handle, sent with its state
        self._incoming: dict[str, bytearray] = {}
        self._outgoing: OrderedDict[str, bytes] = OrderedDict()
        self._streams: dict[str, dict] = {}
        self._tokens = 0
        self._terminal_tasks: dict[int, dict[str, asyncio.Task]] = {}
        self._forward_sinks: dict[int, Any] = {}
        self._provides: frozenset[str] = frozenset()
        super().__init__(host, entry, params)

    def check(self) -> None:
        if not (isinstance(self.entry, type) and issubclass(self.entry, PrinterDriver)):
            raise TypeError("the entry is not a printer driver class")
        # What the block's driver does beyond PrinterDriver: the proxy forwards only that
        self._provides = frozenset(name for name in (*COMMANDS, *HELPERS, *STREAMS)
                                   if getattr(self.entry, name, None) is not getattr(PrinterDriver, name, None))

    def _token(self) -> str:
        self._tokens += 1
        return f"t{self._tokens}"

    # --- Printers ------------------------------------------------------------------------------------------------
    async def create(self, params: dict) -> Any:
        cfg = params.get("cfg")
        if not isinstance(cfg, dict) or not cfg.get("id") or not isinstance(cfg.get("name"), str):
            raise p.RpcError(p.INVALID_PARAMS, "create takes the printer's settings")
        ref = params.get("ref")
        if not isinstance(ref, int) or isinstance(ref, bool):
            raise p.RpcError(p.INVALID_PARAMS, "create takes AMPI's ref")
        _set_language(params.get("language"))
        link: dict = {}
        driver = self.entry(cfg, lambda _state: self._changed(link.get("handle")))
        handle = link["handle"] = self.add_handle(driver)
        self._refs[handle] = ref
        self._forward_sinks[handle] = self._make_forward_sink(handle)   # installed only while AMPI has a sink
        if params.get("terminal_sink") is True:
            driver.terminal_sink = self._forward_sinks[handle]
        try:
            driver._terminal_host = self.host       # so a block can ask AMPI directly in its own tests
            driver._terminal_handle = handle
        except Exception:
            pass
        await driver.start()
        self._changed(handle)               # the first state and traits, sent after this answer
        return {"handle": handle}

    async def close(self, params: dict) -> Any:
        driver = self.handle(params)
        handle = params["handle"]
        tasks = self._terminal_tasks.pop(handle, {})
        for task in tasks.values():
            task.cancel()
        if tasks:                   # let cancelled commands flush their flags while the ref still resolves
            try:
                await asyncio.wait_for(asyncio.gather(*tasks.values(), return_exceptions=True), 5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
        self.handles.pop(handle, None)
        self._sent.pop(handle, None)
        self._refs.pop(handle, None)
        self._forward_sinks.pop(handle, None)
        await driver.stop()
        return {}

    def terminal_sink(self, params: dict) -> Any:
        """AMPI installed or removed its terminal sink on the proxy: mirror that on the block driver, so
        with no sink the forwarding sink is absent and no entries cross the pipe or trigger publishes."""
        driver = self.handle(params)
        handle = params["handle"]
        try:
            driver.terminal_sink = self._forward_sinks.get(handle) if params.get("installed") is True else None
        except Exception:
            log.debug("the driver's terminal sink cannot be changed", exc_info=True)
        return {}

    def terminal_cancel(self, params: dict) -> Any:
        """AMPI abandoned an accepted terminal command: cancel exactly that block task. Answers whether
        one was running: with none running no final reply will ever arrive for the command."""
        handle, command_id = params.get("handle"), params.get("command_id")
        running = False
        if isinstance(handle, int) and not isinstance(handle, bool) and isinstance(command_id, str):
            task = self._terminal_tasks.get(handle, {}).get(command_id)
            if task is not None and not task.done():
                task.cancel()
                running = True
        return {"running": running}

    def _traits(self, handle: int, driver: PrinterDriver, record: bool = True) -> dict | None:
        """The traits when they changed since they were last sent for this handle (always the first time).
        With record=False the sent-bookkeeping is left alone (the direct publish before a recheck)."""
        tool_slots = _quietly(driver.tool_slots, {})
        traits = {
            "remaps_gcode": bool(driver.remaps_gcode), "start_needs_mapping": bool(driver.start_needs_mapping),
            "detects_spools": bool(driver.detects_spools),
            "slot_options": _quietly(driver.slot_options, None),
            "cache_folder": _quietly(driver.cache_folder, ""),
            "storage_folders": [list(item) for item in _quietly(driver.storage_folders, []) or []],
            "tool_slots": {str(tool): slot for tool, slot in (tool_slots or {}).items()},
            "terminal_info": self._terminal_info_dict(driver),
            "terminal_commands": self._terminal_commands(driver),
            "terminal_quarantined": _quiet_flag(driver, "terminal_quarantined"),
            "terminal_stopped": _quiet_flag(driver, "terminal_stopped"),
            "terminal_waiting": _quiet_flag(driver, "terminal_waiting"),
            "provides": sorted(self._provides)}
        traits = _finite(traits)
        try:
            text = json.dumps(traits, sort_keys=True)
        except (TypeError, ValueError) as exc:
            if not record:        # the direct publish before a recheck must not silently lose the traits
                raise ValueError("the driver's traits cannot be sent") from exc
            log.warning("the driver's slot options or folders cannot be sent", exc_info=True)
            return None
        if self._sent.get(handle) == text:
            return None
        if not record:
            return traits
        self._sent[handle] = text
        return traits

    def _terminal_info_dict(self, driver: PrinterDriver) -> dict | None:
        info = _quietly(driver.terminal_info, None)
        if info is None:
            return None
        try:
            return _finite(dataclasses.asdict(info))
        except (TypeError, ValueError):
            log.warning("the driver's terminal descriptor cannot be sent", exc_info=True)
            return None

    def _terminal_commands(self, driver: PrinterDriver) -> list[str] | None:
        commands = _quietly(driver.terminal_commands, None)
        if not isinstance(commands, (list, tuple, set, frozenset)):
            return None
        return sorted(str(item).upper() for item in commands if isinstance(item, str))

    def _make_forward_sink(self, handle: int):
        """The block driver's own _terminal_emit lands here while AMPI has a sink installed: forward each
        entry as a notification with the printer's ref (origin stamp preserved), and mark the handle
        changed so a descriptor change in the traits is re-sent without waiting for an unrelated publish."""
        def sink(direction, text, source, command_id, stamp, _handle=handle):
            try:
                self.host.notify("terminal_entry", p.encode(_finite({
                    "ref": self._refs.get(_handle), "handle": _handle,
                    "direction": str(direction), "text": str(text), "source": str(source),
                    "command_id": str(command_id), "stamp": float(stamp)})))
            except Exception:
                log.debug("a terminal entry cannot be sent", exc_info=True)
            self._changed(_handle)

        return sink

    def _publish_now(self, handle: int, driver: PrinterDriver) -> None:
        """Sends the current state and traits for one handle right away, without touching the sent-
        bookkeeping or the dirty set: the recheck wrapper calls this (possibly from a driver thread)
        so AMPI answers the recheck against the state the driver just published, in wire order."""
        message: dict = {"ref": self._refs.get(handle), "handle": handle, "state": wire_state(driver.state)}
        traits = self._traits(handle, driver, record=False)
        if traits is not None:
            message["traits"] = traits
        self.host.notify("publish", p.encode(message))

    def _changed(self, handle: int | None) -> None:
        """on_update of a driver, from wherever it publishes (also a thread of its own): sent once per turn."""
        if handle is None:
            return
        try:
            self.host.loop.call_soon_threadsafe(self._mark, handle)
        except RuntimeError:                    # the loop is closed: the host is ending
            pass

    def _mark(self, handle: int) -> None:
        if handle not in self._dirty:
            self._dirty.add(handle)
            self.host.loop.call_soon(self._flush, handle)

    def _flush(self, handle: int) -> None:
        self._dirty.discard(handle)
        driver = self.handles.get(handle)
        if driver is None:
            return
        try:
            message: dict = {"ref": self._refs.get(handle), "handle": handle, "state": wire_state(driver.state)}
            traits = self._traits(handle, driver)
            if traits is not None:
                message["traits"] = traits
            self.host.notify("publish", p.encode(message))
        except Exception:
            log.exception("the printer's state cannot be sent")

    # --- Calls ---------------------------------------------------------------------------------------------------
    async def call(self, params: dict) -> Any:
        driver = self.handle(params)
        method = params.get("method")
        args = p.decode(params.get("args") if params.get("args") is not None else [])
        kwargs = p.decode(params.get("kwargs") if params.get("kwargs") is not None else {})
        if not isinstance(args, list) or not isinstance(kwargs, dict):
            raise p.RpcError(p.INVALID_PARAMS, "args must be a list and kwargs an object")
        if method == "$put":
            return {"value": self._put(args)}
        if method == "$take":
            return {"value": p.encode(self._take_piece(args))}
        if method in ("$open", "$next", "$done"):
            return {"value": p.encode(await self._stream(driver, method, args))}
        if method == "refresh":
            _set_language(args[0] if args else None)
            await settle(driver.refresh())
            self._changed(params["handle"])
            return {"value": None}
        if method == "send_terminal":
            return self._accept_terminal(driver, params.get("handle"), args, kwargs)
        if method == "terminal_macros":
            if method not in self._provides:
                raise p.RpcError(p.METHOD_NOT_FOUND, f"a printer driver has no {method!r}")
            value = await settle(driver.terminal_macros(*args, **kwargs))
            names = value if isinstance(value, (list, tuple, set, frozenset)) else []
            return {"value": p.encode(sorted(str(item).upper() for item in names if isinstance(item, str)))}
        if method not in COMMANDS and method not in HELPERS:
            raise p.RpcError(p.METHOD_NOT_FOUND, f"a printer driver has no {method!r}")
        args = [self._resolve(item) for item in args]
        kwargs = {key: self._resolve(item) for key, item in kwargs.items()}
        value = await settle(getattr(driver, method)(*args, **kwargs))
        if method == "mapped_heads" and isinstance(value, dict):
            value = {str(key): head for key, head in value.items()}
        answer = {"value": p.encode(_finite(self._offer(value)))}
        if method == "snapshot":
            answer["stale_image_time"] = _finite(driver.stale_image_time)
        return answer

    def _accept_terminal(self, driver: PrinterDriver, handle: Any, args: Any, kwargs: Any) -> dict:
        """Starts the block's send_terminal as a task and answers at once with the accepted marker; the
        final reply travels later as a notification, so a long command never trips a call time-out."""
        if not isinstance(handle, int) or isinstance(handle, bool) or not isinstance(args, list) \
                or len(args) != 1 or not isinstance(args[0], str) or not isinstance(kwargs, dict):
            raise p.RpcError(p.INVALID_PARAMS, "send_terminal takes a line and a command id")
        command_id = kwargs.get("command_id")
        if not isinstance(command_id, str) or not command_id:
            raise p.RpcError(p.INVALID_PARAMS, "send_terminal takes a command id")
        running = self._terminal_tasks.setdefault(handle, {})
        if command_id in running and not running[command_id].done():
            raise p.RpcError(p.BLOCK_ERROR, "terminal command already open", {"type": "TerminalBusy"})
        timeout = kwargs.get("timeout")
        timeout = float(timeout) if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) \
            and math.isfinite(timeout) else None

        def recheck(_handle=handle, _cid=command_id) -> str:
            try:                        # AMPI must recheck against the state the driver just published
                self._publish_now(_handle, driver)
            except Exception:
                log.debug("the state before a terminal recheck cannot be sent", exc_info=True)
                return "terminal.disconnected"      # fail closed: never recheck against a stale state
            try:
                value = self.host.request_sync(
                    "terminal.recheck", {"handle": _handle, "command_id": _cid},
                    timeout=TERMINAL_RECHECK_TIMEOUT_S)
            except Exception:
                return "terminal.disconnected"      # a lost answer must never let a line through
            return value if isinstance(value, str) else "terminal.disconnected"

        task = asyncio.get_running_loop().create_task(
            self._run_terminal(driver, handle, args[0], command_id, timeout, recheck))
        running[command_id] = task
        task.add_done_callback(lambda _t, _h=handle, _c=command_id: self._terminal_done(_h, _c, _t))
        return {"accepted": True, "command_id": command_id}

    def _terminal_done(self, handle: int, command_id: str, task: asyncio.Task) -> None:
        running = self._terminal_tasks.get(handle)
        if running is not None and running.get(command_id) is task:
            running.pop(command_id, None)

    async def _run_terminal(self, driver: PrinterDriver, handle: int, line: str, command_id: str,
                            timeout: float | None, recheck) -> None:
        ref = self._refs.get(handle)        # captured: close may pop the refs while this task ends
        try:
            try:
                value = await settle(driver.send_terminal(line, command_id=command_id, timeout=timeout,
                                                          recheck=recheck))
            except asyncio.CancelledError:
                self._notify_terminal_reply(handle, command_id, ref,
                                            TerminalReply("disconnected", error="terminal.disconnected"))
                raise
            except NotSupported:
                reply = TerminalReply("error", error="terminal.unavailable")
            except Exception:
                log.debug("the block's send_terminal failed", exc_info=True)
                reply = TerminalReply("error", error="terminal.error")
            else:
                try:
                    reply = value if isinstance(value, TerminalReply) else _terminal_reply_from(
                        dataclasses.asdict(value)
                        if dataclasses.is_dataclass(value) and not isinstance(value, type) else value)
                except Exception:
                    reply = TerminalReply("error", error="terminal.error")   # a final reply always goes out
            self._notify_terminal_reply(handle, command_id, ref, reply)
        finally:
            self._changed(handle)           # flags (quarantine etc.) may have changed with the reply

    def _notify_terminal_reply(self, handle: int, command_id: str, ref: Any, reply: TerminalReply) -> None:
        try:
            self.host.notify("terminal_reply", p.encode(_finite({
                "ref": ref, "handle": handle, "command_id": command_id,
                "reply": dataclasses.asdict(reply)})))
        except Exception:
            log.debug("a terminal reply cannot be sent", exc_info=True)

    def _put(self, args: list) -> str:
        if len(args) != 2 or not isinstance(args[1], bytes) or not (args[0] is None or isinstance(args[0], str)):
            raise p.RpcError(p.INVALID_PARAMS, "$put takes a token and a piece")
        token = args[0] or self._token()
        buffer = self._incoming.setdefault(token, bytearray())
        if len(buffer) + len(args[1]) > MAX_TRANSFER:
            self._incoming.pop(token, None)
            raise p.RpcError(p.INVALID_PARAMS, "the file is too large")
        buffer += args[1]
        return token

    def _resolve(self, value: Any) -> Any:
        """An argument that names an upload in pieces becomes the file."""
        if isinstance(value, dict) and set(value) == {TRANSFER_KEY}:
            data = self._incoming.pop(str(value[TRANSFER_KEY]), None)
            if data is None:
                raise p.RpcError(p.INVALID_PARAMS, "unknown transfer")
            return bytes(data)
        return value

    def _offer(self, value: Any) -> Any:
        """An answer with every file larger than one piece replaced by a transfer AMPI fetches with $take."""
        if isinstance(value, (bytes, bytearray, memoryview)) and len(value) > p.CHUNK:
            if len(value) > MAX_TRANSFER:
                raise ValueError("the file is too large")
            token = self._token()
            self._outgoing[token] = bytes(value)
            while len(self._outgoing) > MAX_OPEN_TRANSFERS:
                self._outgoing.popitem(last=False)
            return {TRANSFER_KEY: token, "size": len(value)}
        if isinstance(value, dict):
            return {key: self._offer(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._offer(item) for item in value]
        return value

    def _take_piece(self, args: list) -> bytes:
        if len(args) != 2 or not isinstance(args[0], str) or not isinstance(args[1], int):
            raise p.RpcError(p.INVALID_PARAMS, "$take takes a token and an offset")
        data = self._outgoing.get(args[0])
        if data is None:
            raise p.RpcError(p.INVALID_PARAMS, "unknown transfer")
        piece = data[args[1]:args[1] + p.CHUNK]
        if args[1] + p.CHUNK >= len(data):
            self._outgoing.pop(args[0], None)
        return piece

    async def _stream(self, driver: PrinterDriver, method: str, args: list) -> Any:
        if method == "$open":
            if len(args) != 1 or not isinstance(args[0], str):
                raise p.RpcError(p.INVALID_PARAMS, "$open takes a path")
            stream = driver.read_storage(args[0])
            size = await stream.__anext__()
            token = self._token()
            self._streams[token] = {"stream": stream, "rest": b""}
            while len(self._streams) > MAX_OPEN_TRANSFERS:
                old = self._streams.pop(next(iter(self._streams)))
                await _close_stream(old["stream"])
            return {"stream": token, "size": size if isinstance(size, int) and not isinstance(size, bool) else None}
        if len(args) != 1 or not isinstance(args[0], str):
            raise p.RpcError(p.INVALID_PARAMS, f"{method} takes a token")
        entry = self._streams.get(args[0])
        if method == "$done":
            if entry is not None:
                self._streams.pop(args[0], None)
                await _close_stream(entry["stream"])
            return None
        if entry is None:
            raise p.RpcError(p.INVALID_PARAMS, "unknown stream")
        rest = entry["rest"]
        while not rest:
            try:
                block = await entry["stream"].__anext__()
            except StopAsyncIteration:
                self._streams.pop(args[0], None)
                return None
            if not isinstance(block, (bytes, bytearray, memoryview)):
                raise TypeError("read_storage must yield bytes after the size")
            rest = bytes(block)
        entry["rest"] = rest[p.CHUNK:]
        return rest[:p.CHUNK]

    async def close_all(self) -> None:
        for tasks in self._terminal_tasks.values():
            for task in tasks.values():
                task.cancel()
        self._terminal_tasks.clear()
        for entry in list(self._streams.values()):
            await _close_stream(entry["stream"])
        self._streams.clear()
        await super().close_all()


async def _close_stream(stream) -> None:
    try:
        await stream.aclose()
    except Exception:
        pass


def _set_language(code: Any) -> None:
    if isinstance(code, str) and code:
        i18n.set_language(code)
