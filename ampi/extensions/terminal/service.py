"""The terminal service: the single chokepoint between senders and the drivers (ADR 0010 section 4).

Created fresh on every start of the extension, with its ExtensionContext. It installs ``terminal_sink``
in every terminal-capable driver, keeps one ring log per printer (``log.py``, surviving a driver
replacement), re-classifies every line right before the driver writes it through the ``recheck``
closure, applies the policy mapping and the per-line rate limit, sends the normalised lines one by one,
writes sent history (``history.py``) only for lines with a manual ``sent`` entry, and broadcasts batched
``ext`` messages (key ``terminal``) every 100 ms through ``ctx.broadcast``.

Outcomes and log entries carry ``safety.*``/``terminal.*`` keys, never user-facing prose; the routes
and the page (later steps) translate them. Hooks run under the hub's reload lock, so they never call
``set_plugin()``/``reload_printers()`` and never clear a driver's own quarantine.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
import uuid
from collections import OrderedDict, deque
from typing import Any

from ... import policy
from ...printers.base import NotSupported, TerminalReply
from ...printers.demo import DemoMarlinPrinter, DemoPrinter
from .history import TerminalSentHistory
from .log import TerminalLog, _refused_reason
from .quick import quick_buttons_for_family
from .texts import REASON_TEXTS, reason_text
from .safety import (CONTINUES_WAITING_JOB, LOCKED_OR_STALE, MAX_BLOB_CHARS, Caps, Verdict, _bad_char,
                     classify, classify_line, family_of, terminal_state)

log = logging.getLogger("ampi.hub")      # the hub's extensions log under the hub's name (ADR 0009)

#: Every ``terminal.*`` key this module can put into an outcome or a system log entry.
TERMINAL_KEYS = (
    "terminal.unavailable", "terminal.busy", "terminal.quarantined", "terminal.timeout",
    "terminal.disconnected", "terminal.stopped_state", "terminal.reply_truncated",
    "terminal.rate_limited", "terminal.state_changed", "terminal.aborted", "terminal.error",
    "terminal.not_recorded", "terminal.macros_unavailable",
)

_LEVELS = {"allow": 0, "warn": 1, "confirm": 2, "refuse": 3}
_RATE_LIMIT = 10                 # manual sends per minute and client, counted per line
_RATE_WINDOW_S = 60.0
_BATCH_FLUSH_S = 0.1             # terminal WebSocket messages are batched this often (ADR 0010 section 4)
_BATCH_MAX_ENTRIES = 500         # pending + in-flight batch bound per printer; ampi-poll entries drop first
_BATCH_MAX_OUTCOMES = 500        # the same bound for outcome notifications
_MAX_DONE_COMMANDS = 500         # live command registry bound; queued/running records are never evicted
_TOKEN_RE = re.compile(r"^\s*(?:N\d+\s*)?([A-Za-z]+)(\d*)", re.I)

# Safety klass -> policy.refusal action (ADR 0010 section 2): the rule book decides again on top of the
# classifier's stale/locked inputs. Heat needs a non-zero target or policy counts it as safe. M108/M876
# continue a waiting job and map to "answer_prompt" -- a real MOVE-risk action in ampi/policy.py (there
# is no "move" action) -- so a stale or locked printer holds the line back through the rule book too.
_POLICY_ACTION = {
    "heat": ("set_temperature", {"target": 1.0}),
    "motion": ("jog", {}),
    "probe_level": ("jog", {}),
    "sd_file": ("start_print", {}),
    "unknown": ("run_macro", {}),
}

_DEMO_TYPES = (DemoPrinter, DemoMarlinPrinter)


def _token(line: str) -> str:
    """The canonical command token of one normalised line, without parameters ("" when none)."""
    match = _TOKEN_RE.match(line or "")
    return (match.group(1).upper() + match.group(2)) if match else ""


def _refused_verdict(klass: str, reason_key: str) -> Verdict:
    return Verdict("refuse", klass, reason_key, (), (), (), frozenset())


def _translated_entry(entry: dict) -> dict:
    """One outgoing log entry: a system note that carries a reason key also carries its
    translated text, so live batches read like the backfill route's entries do."""
    item = dict(entry)
    text = item.get("text") or ""
    if item.get("direction") == "system" and text in REASON_TEXTS:
        item["reason_key"] = text
        item["reason"] = reason_text(text)
        item["text_translated"] = item["reason"]
    return item


def _simulated_demo(info: Any) -> bool:
    """A descriptor of a built-in demo driver: marked simulated and on the demo transport."""
    try:
        return info is not None and info.simulated is True and info.transport == "demo"
    except Exception:
        return False


def _safe_flag(driver: Any, name: str) -> bool:
    """A guarded driver flag read: a raising property reads as False, never escapes into a driver call."""
    try:
        return bool(getattr(driver, name, False))
    except Exception:
        return False


def _waiting(driver: Any) -> bool:
    return _safe_flag(driver, "terminal_waiting")


def _escape_kind(lines, driver: Any) -> str | None:
    """The gate escape of a single normalised line: an exact ``M112``, or ``M108``/``M876`` while the
    firmware really waits (guarded read). ``None`` for every ordinary send."""
    if len(lines) != 1:
        return None
    if lines[0].strip().upper() == "M112":
        return "M112"
    token = _token(lines[0])
    if token in ("M108", "M876") and _waiting(driver):
        return token
    return None


def _is_exact_demo(driver: Any) -> bool:
    """Force-allow belongs only to the two built-in demo classes themselves (ADR 0010 section 1):
    an exact type check, never ``isinstance`` (no subclasses) and never a ``simulated`` claim."""
    return type(driver) in _DEMO_TYPES


class TerminalService:
    """Chokepoint, ring logs, batching and sent history for one run of the terminal extension."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.hub = ctx.hub
        self.history = TerminalSentHistory(ctx)
        self._logs: dict[str, TerminalLog] = {}
        self._drivers: dict[str, Any] = {}                 # printer_id -> driver we installed a sink on
        self._sinks: dict[str, Any] = {}                   # printer_id -> our sink callable
        self._commands: OrderedDict[str, dict] = OrderedDict()
        self._written: set[str] = set()                    # command_ids with a manual "sent" entry
        self._tasks: dict[str, dict[Any, tuple]] = {}      # pid -> {task: (command_ids, lines, gate_token)}
        self._pending_sends: dict[str, dict] = {}          # token -> send still before its first task
        self._escape_inflight: dict[str, dict] = {}        # pid -> the one in-flight escape send
        self._gate: dict[str, str] = {}                    # pid -> token of the accepted send owning it
        self._rate: dict[str, deque] = {}                  # client -> send timestamps (monotonic)
        self._pending: dict[str, dict] = {}
        self._stored: dict[str, bool] = {}                 # pid -> has_stored_settings earned by M500/M501
        self._caps_cache: dict[str, tuple] = {}            # pid -> (klipper commands, macros)
        self._flush_task: Any = None
        self._stopping = False

    # --- lifecycle -------------------------------------------------------------------------------

    async def start(self) -> None:
        """Install the sink on every existing driver and start the 100 ms batch loop through the context,
        so the host cancels it on stop and nothing keeps running while the extension is off."""
        self._stopping = False
        for pid, driver in list(getattr(self.hub, "drivers", {}).items()):
            self._install_sink(pid, driver)
        self._ensure_flush()      # exactly one owner: never a second loop beside the sink-queued one

    async def stop(self) -> None:
        """End everything: remove every sink we installed, finalise and cancel running sends, end the
        batch loop. The host also calls driver_removed first; both paths finalise idempotently."""
        self._stopping = True
        self._end_pending_sends()                       # sends still in their capability refresh
        for pid in list(self._drivers):
            self._remove_sink(pid, self._drivers[pid])
        for pid in list(self._tasks):
            self._finalise_pid_tasks(pid, "disconnected")
        current = asyncio.current_task()
        tasks = [task for by_pid in self._tasks.values() for task in by_pid if task is not current]
        for task in tasks:
            task.cancel()
        if self._flush_task is not None and self._flush_task is not current and not self._flush_task.done():
            self._flush_task.cancel()
            tasks.append(self._flush_task)
        if tasks:
            from ..host import STOP_TASK_WAIT_S        # the host's own stop budget (ADR 0011)
            _done, still = await asyncio.wait(tasks, timeout=STOP_TASK_WAIT_S)
            if still:
                log.warning("terminal: %d task(s) did not end within the stop budget and keep running",
                            len(still))
        self._tasks.clear()
        self._gate.clear()
        self._escape_inflight.clear()
        self._drivers.clear()
        self._sinks.clear()

    def _end_pending_sends(self, pid: str | None = None, driver: Any = None) -> None:
        """End sends that have not created their task yet (still in the capability refresh): cancel
        their refresh tasks -- never the callers, which then return a clean refusal -- so no record or
        driver call can appear after removal/stop. The generation re-check after the refresh is the
        second line of defence for a refresh that suppresses the cancellation."""
        current = asyncio.current_task()
        for entry in list(self._pending_sends.values()):
            if pid is not None and entry["pid"] != pid:
                continue
            if driver is not None and entry["driver"] is not driver:
                continue
            task = entry.get("task")
            if task is not None and task is not current and not task.done():
                task.cancel()

    def _create_task(self, coro) -> asyncio.Task:
        create = getattr(self.ctx, "create_task", None)
        if callable(create):
            return create(coro)
        return asyncio.get_running_loop().create_task(coro)

    # --- driver hooks (forwarded by the extension; under the hub's reload lock) -------------------

    async def driver_added(self, printer_id: str, driver: Any) -> None:
        """Install the sink on a new driver. A fresh generation inherits neither the cached macro/command
        lists nor the stored-settings flag of the old one, and installing a sink never clears the
        driver's own quarantine -- only the driver clears that (ADR 0010 section 3)."""
        if self._stopping:
            return                       # a stopped service installs nothing and starts nothing
        previous = self._drivers.get(printer_id)
        if previous is not None and previous is not driver:
            self._remove_sink(printer_id, previous)
            self._caps_cache.pop(printer_id, None)
            self._stored.pop(printer_id, None)
        self._install_sink(printer_id, driver)

    async def driver_removed(self, printer_id: str, driver: Any) -> None:
        """Remove the sink, clear per-generation caches and finalise the removed driver's sends as
        ``disconnected`` synchronously (their tasks are then cancelled; finalisation is idempotent and
        also runs from the tasks' done callbacks, so a never-started task cannot strand its commands)."""
        installed = self._drivers.get(printer_id)
        if installed is driver:
            self._drivers.pop(printer_id, None)
            self._remove_sink(printer_id, driver)
        if installed is None or installed is driver:
            # only the removed generation's caches go; a late duplicate removal must not wipe the
            # replacement's caps cache or stored-settings flag
            self._caps_cache.pop(printer_id, None)
            self._stored.pop(printer_id, None)
        self._end_pending_sends(printer_id, driver)
        self._finalise_pid_tasks(printer_id, "disconnected", driver)

    def _driver(self, pid: str) -> Any:
        drivers = getattr(self.hub, "drivers", None)
        if drivers is not None and pid in drivers:
            return drivers[pid]
        return self._drivers.get(pid)

    def _install_sink(self, pid: str, driver: Any) -> None:
        if self._drivers.get(pid) is driver and self._sinks.get(pid) is not None:
            return                       # already installed (start() then the host's driver_added)
        self._drivers[pid] = driver

        def sink(direction, text, source, command_id, stamp, _pid=pid, _driver=driver):
            self._on_entry(_pid, _driver, direction, text, source, command_id, stamp)

        try:
            driver.terminal_sink = sink
        except Exception:
            log.warning("terminal: printer %s refused the sink", pid, exc_info=True)
            return
        self._sinks[pid] = sink
        ring = self._log(pid)
        if ring.last_seq == 0:           # a fresh ring starts with the "not recorded" system entry
            entry = ring.append_system("terminal.not_recorded", time=time.time())
            self._queue_entry(pid, entry.to_dict())

    def _remove_sink(self, pid: str, driver: Any) -> None:
        sink = self._sinks.pop(pid, None)
        try:
            if sink is not None and getattr(driver, "terminal_sink", None) is sink:
                driver.terminal_sink = None
        except Exception:
            pass

    # --- ring log, sink entries and the bounded batch ---------------------------------------------

    def _log(self, pid: str) -> TerminalLog:
        ring = self._logs.get(pid)
        if ring is None:
            ring = self._logs[pid] = TerminalLog()
        return ring

    def _on_entry(self, pid: str, driver: Any, direction: str, text: str, source: str,
                  command_id: str, stamp: float) -> None:
        if self._stopping or self._drivers.get(pid) is not driver:
            return                       # a removed driver's late lines never enter the new generation
        try:
            entry = self._log(pid).append(direction, text, source, command_id or "", time=stamp)
        except Exception:
            return                       # the log contract is strict; a bad line must not break the driver
        if (entry.direction == "sent" and entry.source == "manual" and entry.command_id
                and entry.command_id in self._commands):
            self._written.add(entry.command_id)      # the only evidence a line reached the wire
        record = self._commands.get(entry.command_id) if entry.command_id else None
        if record is not None and entry.direction == "received" and record["state"] == "queued":
            record["state"] = "running"                # running starts at the first reply/busy line
        self._queue_entry(pid, entry.to_dict())

    def _pending_for(self, pid: str) -> dict:
        pending = self._pending.get(pid)
        if pending is None:
            pending = self._pending[pid] = {
                "entries": [], "outcomes": OrderedDict(),
                "inflight_entries": [], "inflight_outcomes": OrderedDict(),
                "trunc_notified": False,
            }
        return pending

    def _queue_entry(self, pid: str, data: dict) -> None:
        pending = self._pending_for(pid)
        pending["entries"].append(data)
        self._bound_batch(pid, pending)
        self._ensure_flush()

    def _queue_outcome(self, pid: str, command_id: str, outcome: str) -> None:
        pending = self._pending_for(pid)
        pending["outcomes"][command_id] = outcome
        self._bound_batch(pid, pending)
        self._ensure_flush()

    def _ensure_flush(self) -> None:
        if self._stopping or (self._flush_task is not None and not self._flush_task.done()):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return                       # no loop (a direct driver call): entries stay pending
        self._flush_task = self._create_task(self._flush_loop())

    @staticmethod
    def _drop_oldest_poll(pending: dict) -> bool:
        for key in ("entries", "inflight_entries"):
            entries = pending[key]
            for index, entry in enumerate(entries):
                if entry.get("source") == "ampi-poll":
                    entries.pop(index)
                    return True
        return False

    @staticmethod
    def _drop_oldest_entry(pending: dict) -> bool:
        for key in ("entries", "inflight_entries"):
            if pending[key]:
                pending[key].pop(0)
                return True
        return False

    @staticmethod
    def _drop_oldest_outcome(pending: dict) -> bool:
        for key in ("outcomes", "inflight_outcomes"):
            if pending[key]:
                pending[key].popitem(last=False)
                return True
        return False

    def _bound_batch(self, pid: str, pending: dict) -> None:
        """Bound pending + in-flight entries and outcomes alike: oldest ampi-poll entries drop first,
        then oldest others, with one ``terminal.reply_truncated`` system entry in a reserved slot so
        the emitted batch never exceeds the bound."""
        entry_count = lambda: len(pending["entries"]) + len(pending["inflight_entries"])
        outcome_count = lambda: len(pending["outcomes"]) + len(pending["inflight_outcomes"])
        dropped = False
        while entry_count() > _BATCH_MAX_ENTRIES:
            if self._drop_oldest_poll(pending):
                continue
            self._drop_oldest_entry(pending)
            dropped = True
        while outcome_count() > _BATCH_MAX_OUTCOMES:
            self._drop_oldest_outcome(pending)
            dropped = True
        if dropped and not pending["trunc_notified"]:
            while entry_count() >= _BATCH_MAX_ENTRIES:
                if not self._drop_oldest_poll(pending):
                    self._drop_oldest_entry(pending)
            entry = self._log(pid).append_system("terminal.reply_truncated", time=time.time())
            pending["entries"].append(entry.to_dict())
            pending["trunc_notified"] = True

    async def _flush_loop(self) -> None:
        """Every 100 ms, send each printer's pending batch as ``{kind, printer_id, entries, outcomes}``
        through ``ctx.broadcast`` (the host wraps it as an ``ext`` message of key ``terminal``)."""
        try:
            while not self._stopping:
                await asyncio.sleep(_BATCH_FLUSH_S)
                for pid in list(self._pending):
                    pending = self._pending.get(pid)
                    if pending is None or (not pending["entries"] and not pending["outcomes"]):
                        continue
                    pending["inflight_entries"], pending["entries"] = pending["entries"], []
                    pending["inflight_outcomes"], pending["outcomes"] = pending["outcomes"], OrderedDict()
                    pending["trunc_notified"] = False        # the note flag belongs to the swapped-out batch
                    ring = self._logs.get(pid)
                    data = {"kind": "terminal", "printer_id": pid, "epoch": ring.epoch if ring is not None else "",
                            "entries": [_translated_entry(e) for e in pending["inflight_entries"]],
                            "outcomes": dict(pending["inflight_outcomes"])}
                    try:
                        await self.ctx.broadcast(data)
                    except asyncio.CancelledError:
                        raise                        # the host's stop cancellation must end this loop
                    except Exception:
                        log.warning("terminal: broadcast for printer %s failed", pid, exc_info=True)
                    finally:
                        pending["inflight_entries"] = []
                        pending["inflight_outcomes"] = OrderedDict()
        except asyncio.CancelledError:
            raise
        finally:
            if self._flush_task is asyncio.current_task():
                self._flush_task = None

    # --- driver context: state, stale/locked and Caps, fresh at every decision ----------------------

    def _sync_context(self, pid: str, driver: Any) -> tuple[str, str, bool, bool, Caps]:
        """(family, state, stale, locked, caps) from what is already known -- no awaits, for the advisory
        classify and for the driver's recheck closure. ``terminal_stopped`` wins over the status mapping,
        and the kind's family wins over a disagreeing descriptor (ADR 0010 section 1)."""
        state = getattr(driver, "state", None)
        kind = getattr(state, "kind", None) or getattr(driver, "kind", "") or ""
        family = family_of(kind)
        try:
            info = driver.terminal_info()
        except Exception:
            info = None
        if family == "unknown" and kind.strip().lower() == "demo" and _simulated_demo(info):
            # The built-in demo drivers all share the kind "demo", which names no family; their simulated
            # descriptor says which firmware they imitate. Only a simulated, demo-transport descriptor counts.
            family = family_of(getattr(info, "family", "") or "")
        if _safe_flag(driver, "terminal_stopped"):
            term_state = "stopped"
        else:
            term_state = terminal_state(getattr(state, "status", "") or "",
                                       bool(getattr(state, "online", False)))
        now = time.time()
        try:
            stale = bool(state is not None and policy.stale(state, now))
        except Exception:
            stale = False
        try:
            lock_of = getattr(self.hub, "lock_of", None)
            locked = bool(lock_of(pid)) if callable(lock_of) else False
        except Exception:
            locked = False
        commands, macros = self._caps_cache.get(pid, (None, None))
        caps = Caps(
            emergency_parser=bool(getattr(info, "emergency_parser", False)),
            marlin_1x_line_number=getattr(info, "marlin_1x_line_number", None),
            has_stored_settings=self._stored.get(pid),
            klipper_commands=commands if family == "klipper" else None,
            klipper_macros=macros if family == "klipper" else None,
            rrf_macros=macros if family == "reprap" else None,
            max_line_length=int(getattr(info, "max_line_length", 0) or 255),
        )
        return family, term_state, stale, locked, caps

    async def _context(self, pid: str, driver: Any) -> tuple[str, str, bool, bool, Caps]:
        """Like the sync context, but refreshes the macro list through the driver first. A failed macro
        refresh keeps the last list and logs a system entry, so a stale safety cache stays visible."""
        family, _state, _stale, _locked, caps = self._sync_context(pid, driver)
        cached_commands, cached_macros = self._caps_cache.get(pid, (None, None))
        macros = cached_macros
        try:
            fetched = driver.terminal_macros(60)
            fetched = await fetched if inspect.isawaitable(fetched) else fetched
        except asyncio.CancelledError:
            raise
        except Exception:
            fetched = None
            if not self._stopping and self._drivers.get(pid) is driver:
                self._note_system(pid, "terminal.macros_unavailable")
        if fetched is not None:
            macros = frozenset(str(m).upper() for m in fetched)
        commands = cached_commands
        try:
            got = driver.terminal_commands()
            got = await got if inspect.isawaitable(got) else got
        except asyncio.CancelledError:
            raise
        except Exception:
            got = None
        if got is not None:
            commands = frozenset(str(c).upper() for c in got)
        if not self._stopping and self._drivers.get(pid) is driver:
            self._caps_cache[pid] = (commands, macros)      # an old generation never writes the cache
        return self._sync_context(pid, driver)

    def _policy_refuses(self, pid: str, driver: Any, verdict: Verdict, line: str = "") -> bool:
        """Whether the rule book (policy.refusal) holds this class back on a locked/stale/offline printer."""
        action = _POLICY_ACTION.get(verdict.klass)
        if _token(line) in ("M108", "M876"):
            action = ("answer_prompt", {})
        if action is None:
            return False
        state = getattr(driver, "state", None)
        if state is None:
            return False
        try:
            lock_of = getattr(self.hub, "lock_of", None)
            lock = lock_of(pid) if callable(lock_of) else None
            return bool(policy.refusal(state, action[0], action[1], lock=lock, now=time.time()))
        except Exception:
            return False

    def _permissive_caps(self, caps: Caps) -> Caps:
        """Caps for the demo force path: the transport limits stay, every state-dependent input goes."""
        return Caps(emergency_parser=caps.emergency_parser,
                    marlin_1x_line_number=caps.marlin_1x_line_number,
                    max_line_length=caps.max_line_length)

    def _demo_lines(self, blob: Any, family: str, caps: Caps) -> tuple[str, ...] | None:
        """Validated normalised lines for the exact-demo force path, or None when any line is refused
        even in a permissive context (shell, credentials, card-write and invalid lines stay refused --
        raw blob text is never reconstructed or sent)."""
        # split exactly as the classifier does (CR, LF, CRLF only) -- str.splitlines() would also
        # split on vertical tab / Unicode separators that the classifier refuses as bad input
        raw_lines = (re.split(r"\r\n|\r|\n", blob) if isinstance(blob, str)
                     else [str(item) for item in (blob or [])])
        if len(raw_lines) > 200 or sum(len(item) for item in raw_lines) > MAX_BLOB_CHARS:
            return None
        permissive = self._permissive_caps(caps)
        lines: list[str] = []
        for raw in raw_lines:
            if _bad_char(raw):
                return None                      # the same input validation as the main classifier
            verdict = classify_line(raw, family, "idle", permissive)
            if verdict.level == "refuse":
                return None
            lines.extend(verdict.normalised_lines)
        return tuple(lines)

    def _note_system(self, pid: str, text: str) -> None:
        entry = self._log(pid).append_system(text, time=time.time())
        self._queue_entry(pid, entry.to_dict())

    def _note_refused(self, pid: str, reason_key: str) -> None:
        """A refusal reaches the ring log as its reason key only -- never the raw line."""
        entry = self._log(pid).append_refused(reason_key, time=time.time())
        self._queue_entry(pid, entry.to_dict())

    # --- public API (routes in a later step sit on these) -------------------------------------------

    def terminal_descriptor(self, pid: str) -> dict:
        """The descriptor route's payload: availability and caps, family from the printer kind."""
        driver = self._driver(pid)
        info = None
        if driver is not None:
            try:
                info = driver.terminal_info()
            except Exception:
                info = None
        if driver is not None:
            family = self._sync_context(pid, driver)[0]
        else:
            family = family_of("")
        available = info is not None
        return {
            "available": available, "printer_id": pid, "family": family,
            "transport": getattr(info, "transport", "") or "",
            "keepalive": getattr(info, "keepalive", None),
            "emergency_parser": getattr(info, "emergency_parser", None),
            "marlin_1x_line_number": getattr(info, "marlin_1x_line_number", None),
            "simulated": bool(getattr(info, "simulated", False)),
            "max_line_length": int(getattr(info, "max_line_length", 0) or 0),
            "multi_line": bool(getattr(info, "multi_line", False)),
            "settings_backup": bool(available and family == "marlin"),
            "quarantined": bool(driver is not None and _safe_flag(driver, "terminal_quarantined")),
            "quick_buttons": [g.to_dict() for g in quick_buttons_for_family(family)] if available else [],
            "note": "" if available else "terminal.unavailable",
        }

    def classify_terminal(self, pid: str, blob: Any) -> Verdict:
        """Advisory classification only (the badge): a send always re-classifies, this verdict is never
        reused for sending. Uses the cached macro/command lists, refreshed on send."""
        driver = self._driver(pid)
        if driver is None:
            return _refused_verdict("unknown", "terminal.unavailable")
        try:
            info = driver.terminal_info()
        except Exception:
            info = None
        if info is None:
            return _refused_verdict("unknown", "terminal.unavailable")
        family, state, stale, locked, caps = self._sync_context(pid, driver)
        return classify(blob, family, state, caps, stale=stale, locked=locked)

    def terminal_command(self, pid: str, command_id: str) -> dict | None:
        """One sent line's record for the poll fallback: {state: queued|running|done, outcome, lines, error}."""
        record = self._commands.get(command_id)
        if record is None or record.get("printer_id") != pid:
            return None
        return {"state": record["state"], "outcome": record["outcome"],
                "lines": list(record["lines"]), "error": record["error"]}

    async def await_command(self, pid: str, command_id: str, timeout: float = 30.0) -> dict | None:
        """Wait (bounded) for one command record to reach done; return the record or None on timeout."""
        deadline = time.monotonic() + max(float(timeout), 0.0)
        while True:
            record = self.terminal_command(pid, command_id)
            if record is not None and record.get("state") == "done":
                return record
            if time.monotonic() >= deadline:
                return record if record is not None and record.get("state") == "done" else None
            await asyncio.sleep(0.05)

    def terminal_entries(self, pid: str, since_seq: int = 0, include_ampi: bool = True,
                         limit: int = 200) -> dict:
        """Ring-log entries plus the sent-history dropdown lines: {entries, next_seq, history}."""
        ring = self._logs.get(pid)
        if ring is None:
            return {"entries": [], "next_seq": int(since_seq or 0), "epoch": "",
                    "history": self.history.recent_lines(pid, 50)}
        if since_seq:
            picked = [e for e in ring.since(int(since_seq), limit=ring.capacity)
                      if include_ampi or e.source not in ("ampi-poll", "autoreport")][:max(int(limit), 0)]
        else:
            picked = ring.recent(limit=max(int(limit), 0), include_ampi=include_ampi)
        held = ring.entries
        next_seq = picked[-1].seq if picked else (held[-1].seq if held else int(since_seq or 0))
        return {"entries": [e.to_dict() for e in picked], "next_seq": next_seq, "epoch": ring.epoch,
                "history": self.history.recent_lines(pid, 50)}

    # --- sending: the chokepoint ----------------------------------------------------------------------

    async def send_terminal(self, pid: str, blob: Any, *, confirm: bool = False, client: str = "") -> dict:
        """Classify, confirm and rate-limit a blob, then send its normalised lines sequentially in a
        background task (one command_id per line). The per-printer busy gate is taken before the first
        await, so a concurrent client gets an immediate ``busy`` without a command id or a history row;
        an exact single-line ``M112`` and a waiting ``M108``/``M876`` keep their escape paths."""
        if self._stopping:
            verdict = _refused_verdict("unknown", "terminal.unavailable")
            return {"status": "refused", "verdict": verdict, "error": "terminal.unavailable"}
        driver = self._driver(pid)
        if driver is None:
            verdict = _refused_verdict("unknown", "terminal.unavailable")
            return {"status": "refused", "verdict": verdict, "error": "terminal.unavailable"}
        try:
            info = driver.terminal_info()
        except Exception:
            info = None
        if info is None:
            verdict = _refused_verdict("unknown", "terminal.unavailable")
            return {"status": "refused", "verdict": verdict, "error": "terminal.unavailable"}
        if _safe_flag(driver, "terminal_quarantined"):
            self._note_refused(pid, "terminal.quarantined")
            verdict = _refused_verdict("unknown", "terminal.quarantined")
            return {"status": "refused", "verdict": verdict, "error": "terminal.quarantined"}

        family, state, stale, locked, caps = self._sync_context(pid, driver)
        preliminary = classify(blob, family, state, caps, stale=stale, locked=locked)
        escape_kind = _escape_kind(preliminary.normalised_lines, driver)
        gate_token: str | None = None
        escape_tokenless = False
        escape_cid: str | None = None
        inflight_escape = self._escape_inflight.get(pid)
        if escape_kind and inflight_escape:
            # at most one escape in flight per printer: a repeated exact M112 coalesces onto it,
            # a repeated M108/M876 (or any escape over a different escape) answers busy
            # only onto a recorded command: a placeholder whose send is still deciding may never get
            # one, and an accepted id must always resolve
            if (escape_kind == "M112" and inflight_escape["kind"] == "M112"
                    and inflight_escape["command_id"] in self._commands):
                cid = inflight_escape["command_id"]
                return {"status": "accepted", "command_ids": [cid], "command_id": cid,
                        "verdict": preliminary, "coalesced": True}
            self._note_refused(pid, "terminal.busy")
            verdict = _refused_verdict("unknown", "terminal.busy")
            return {"status": "busy", "verdict": verdict, "error": "terminal.busy"}
        if pid in self._gate and not escape_kind:
            self._note_refused(pid, "terminal.busy")
            verdict = _refused_verdict("unknown", "terminal.busy")
            return {"status": "busy", "verdict": verdict, "error": "terminal.busy"}
        if pid in self._gate:
            escape_tokenless = True                     # the emergency bypass proceeds tokenless
        else:
            gate_token = str(uuid.uuid4())              # escapes on a free gate take a normal token
            self._gate[pid] = gate_token
        if escape_kind:
            escape_cid = str(uuid.uuid4())
            self._escape_inflight[pid] = {"kind": escape_kind, "command_id": escape_cid,
                                          "token": gate_token}
        pending_token = str(uuid.uuid4())
        pending_entry = {"pid": pid, "driver": driver, "task": None}
        self._pending_sends[pending_token] = pending_entry

        accepted = False
        try:
            if escape_kind == "M112":
                # An emergency stop never waits for the macro refresh (up to the driver's HTTP time-out
                # when the list is stale and the host is slow): an exact M112 does not depend on macros.
                family, state, stale, locked, caps = self._sync_context(pid, driver)
            else:
                # The refresh runs in its own task: stop and driver removal cancel only the refresh, never
                # the caller (a route handler or any longer-lived task), which then gets a clean refusal.
                refresh = self._create_task(self._context(pid, driver))
                pending_entry["task"] = refresh
                try:
                    family, state, stale, locked, caps = await refresh
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if not refresh.cancelled() or (current is not None and current.cancelling()):
                        raise                           # the caller itself was cancelled
                    verdict = _refused_verdict("unknown", "terminal.disconnected")
                    return {"status": "refused", "verdict": verdict, "error": "terminal.disconnected"}
            if self._stopping or self._drivers.get(pid) is not driver:
                verdict = _refused_verdict("unknown", "terminal.disconnected")
                return {"status": "refused", "verdict": verdict, "error": "terminal.disconnected"}
            verdict = classify(blob, family, state, caps, stale=stale, locked=locked)
            demo_force = _is_exact_demo(driver)
            lines = verdict.normalised_lines
            if demo_force and verdict.level == "refuse":
                demo_lines = self._demo_lines(blob, family, caps)
                if demo_lines:
                    lines = demo_lines
            if escape_tokenless and not _escape_kind(lines, driver):
                if pid in self._gate:
                    self._note_refused(pid, "terminal.busy")
                    busy = _refused_verdict("unknown", "terminal.busy")
                    return {"status": "busy", "verdict": busy, "error": "terminal.busy"}
                gate_token = str(uuid.uuid4())
                self._gate[pid] = gate_token
                escape_tokenless = False
                if escape_cid and self._escape_inflight.get(pid, {}).get("command_id") == escape_cid:
                    del self._escape_inflight[pid]
                    escape_cid = None
            if any(_token(ln) in ("M108", "M876") for ln in lines) and not _waiting(driver):
                self._note_refused(pid, CONTINUES_WAITING_JOB)
                refused = Verdict("refuse", verdict.klass, CONTINUES_WAITING_JOB, verdict.reason_params,
                                  (), verdict.suggested_lines, verdict.flags)
                return {"status": "refused", "verdict": refused, "error": CONTINUES_WAITING_JOB}
            policy_refused = any(
                self._policy_refuses(pid, driver,
                                     classify_line(ln, family, state, caps, stale=stale, locked=locked), ln)
                for ln in lines) if lines else self._policy_refuses(pid, driver, verdict)
            if not demo_force and (verdict.level == "refuse" or policy_refused):
                reason = LOCKED_OR_STALE if (policy_refused and verdict.level != "refuse") else verdict.reason_key
                refused = verdict
                if reason != verdict.reason_key:
                    refused = Verdict("refuse", verdict.klass, reason, verdict.reason_params, (),
                                      verdict.suggested_lines, verdict.flags)
                self._note_refused(pid, reason)
                return {"status": "refused", "verdict": refused, "error": reason}
            if demo_force and verdict.level == "refuse" and not lines:
                self._note_refused(pid, verdict.reason_key)
                return {"status": "refused", "verdict": verdict, "error": verdict.reason_key}
            if not demo_force and verdict.level == "confirm" and not confirm:
                return {"status": "needs_confirm", "verdict": verdict}
            if not lines:
                return {"status": "done", "command_ids": [], "verdict": verdict, "outcomes": {}}
            exact_emergency = len(lines) == 1 and lines[0].strip().upper() == "M112"
            if not exact_emergency:
                key = client or ""
                now = time.monotonic()
                stamps = self._rate.get(key)
                while stamps and now - stamps[0] > _RATE_WINDOW_S:
                    stamps.popleft()
                if stamps is not None and not stamps:
                    del self._rate[key]                     # no empty deques kept per client
                    stamps = None
                if (len(stamps) if stamps else 0) + len(lines) > _RATE_LIMIT:   # per line, not per blob
                    self._note_refused(pid, "terminal.rate_limited")
                    return {"status": "rate_limited", "verdict": verdict, "error": "terminal.rate_limited"}
                self._rate.setdefault(key, deque()).extend([now] * len(lines))
            if self._stopping or self._drivers.get(pid) is not driver:
                verdict = _refused_verdict("unknown", "terminal.disconnected")
                return {"status": "refused", "verdict": verdict, "error": "terminal.disconnected"}
            baselines = [classify_line(ln, family, state, caps, stale=stale, locked=locked) for ln in lines]
            command_ids = []
            for index, ln in enumerate(lines):
                command_id = escape_cid if (index == 0 and escape_cid) else str(uuid.uuid4())
                command_ids.append(command_id)
                self._commands[command_id] = {"printer_id": pid, "state": "queued", "outcome": "",
                                              "lines": [], "error": ""}
            task = self._create_task(self._run(pid, driver, lines, command_ids, baselines, family, state))
            self._tasks.setdefault(pid, {})[task] = (tuple(command_ids), tuple(lines), gate_token, driver,
                                                     escape_cid)
            task.add_done_callback(lambda done, _pid=pid: self._task_done(_pid, done))
            accepted = True
            return {"status": "accepted", "command_ids": command_ids,
                    "command_id": command_ids[0] if command_ids else "", "verdict": verdict}
        finally:
            self._pending_sends.pop(pending_token, None)
            if not accepted:
                if gate_token is not None and self._gate.get(pid) == gate_token:
                    del self._gate[pid]
                if escape_cid and self._escape_inflight.get(pid, {}).get("command_id") == escape_cid:
                    del self._escape_inflight[pid]

    def _recheck(self, pid: str, driver: Any, line: str, baseline: Verdict,
                 family: str, blob_state: str) -> str:
        """The closure handed to the driver: called after it holds its slot, right before it writes.
        A non-empty key aborts (the driver writes nothing); "" lets the line through. The fresh family
        must match the blob-time one, guarded reads never raise into the driver, and the exact-demo
        force path honours the same permissive classification at recheck time as at send time."""
        if self._stopping or self._drivers.get(pid) is not driver:
            return "terminal.disconnected"
        if _safe_flag(driver, "terminal_quarantined"):
            return "terminal.quarantined"
        fresh_family, state, stale, locked, caps = self._sync_context(pid, driver)
        if fresh_family != family:
            return "terminal.state_changed"
        if _token(line) in ("M108", "M876") and not _waiting(driver):
            return CONTINUES_WAITING_JOB
        if _is_exact_demo(driver):
            fresh = classify_line(line, family, "idle", self._permissive_caps(caps))
            return fresh.reason_key if fresh.level == "refuse" else ""
        fresh_line = classify_line(line, family, state, caps, stale=stale, locked=locked)
        if _LEVELS.get(fresh_line.level, 3) > _LEVELS.get(baseline.level, 0):
            return fresh_line.reason_key
        if state != blob_state:
            return "terminal.state_changed"
        if self._policy_refuses(pid, driver, fresh_line, line):
            return LOCKED_OR_STALE
        return ""

    async def _run(self, pid: str, driver: Any, lines, command_ids, baselines, family, blob_state) -> None:
        """Send the lines sequentially; stop at the first non-ok outcome and report the rest aborted.
        Every record is settled in a finally-shaped way: cancellation (including a task cancelled
        before its first step -- handled by the done callback) ends the remaining lines disconnected."""
        current: int | None = None
        try:
            for index, (line, command_id, baseline) in enumerate(zip(lines, command_ids, baselines)):
                if self._stopping or self._drivers.get(pid) is not driver:
                    for rest in range(index, len(lines)):
                        self._finish_record(pid, command_ids[rest], lines[rest], "disconnected",
                                            "terminal.disconnected")
                    return
                current = index
                recheck = (lambda _l=line, _b=baseline:
                           self._recheck(pid, driver, _l, _b, family, blob_state))
                try:
                    reply = await driver.send_terminal(line, command_id=command_id, recheck=recheck)
                except NotSupported:
                    reply = TerminalReply("error", error="terminal.unavailable")
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.warning("terminal: driver send failed for printer %s", pid, exc_info=True)
                    reply = TerminalReply("error", error="terminal.error")
                if reply is None:                       # against contract: an error, never a silent ok
                    reply = TerminalReply("error", error="terminal.error")
                outcome = getattr(reply, "outcome", "error") or "error"
                error = getattr(reply, "error", "") or ""
                self._finish_record(pid, command_id, line, outcome, error,
                                    list(getattr(reply, "lines", []) or []))
                current = None
                if outcome != "ok":
                    for rest in range(index + 1, len(lines)):
                        self._finish_record(pid, command_ids[rest], lines[rest], "aborted",
                                            error or "terminal.aborted")
                    return
        except asyncio.CancelledError:
            start = current if current is not None else 0
            for index in range(start, len(lines)):
                self._finish_record(pid, command_ids[index], lines[index], "disconnected",
                                    "terminal.disconnected")
            raise
        finally:
            for index, command_id in enumerate(command_ids):     # idempotent safety net
                record = self._commands.get(command_id)
                if record is not None and record["state"] != "done":
                    self._finish_record(pid, command_id, lines[index], "disconnected",
                                        "terminal.disconnected")

    def _finish_record(self, pid: str, command_id: str, line: str, outcome: str, error: str = "",
                       reply_lines: list | None = None) -> bool:
        """Settle one record exactly once: registry, sent history and the WS outcome. History is written
        only when the sink recorded this command's manual ``sent`` entry (a line that really reached the
        wire) and the line is no refuse-always line; a history failure is logged and never strands the
        record, its outcome or the rest of its batch."""
        record = self._commands.get(command_id)
        if record is None or record["state"] == "done":
            self._written.discard(command_id)      # never leave wire evidence behind on this path
            return False
        record.update(state="done", outcome=outcome, error=error or "",
                      lines=list(reply_lines or []))
        reached_wire = command_id in self._written
        try:
            if reached_wire and not _refused_reason(line):
                self.history.add_sent(pid, command_id, line, outcome)
        except Exception:
            log.warning("terminal: sent-history write failed for printer %s", pid, exc_info=True)
        finally:
            self._written.discard(command_id)
            if outcome == "ok" and reached_wire and _token(line) in ("M500", "M501"):
                self._stored[pid] = True
            try:
                self._queue_outcome(pid, command_id, outcome)
            except Exception:
                log.warning("terminal: outcome queue failed for printer %s", pid, exc_info=True)
            self._prune_commands()
        return True

    def _prune_commands(self) -> None:
        """Keep the live registry bounded: evict the oldest done records, never queued or running ones."""
        done = [cid for cid, record in self._commands.items() if record["state"] == "done"]
        excess = len(done) - _MAX_DONE_COMMANDS
        for cid in done:
            if excess <= 0:
                break
            self._commands.pop(cid, None)
            excess -= 1

    def _task_done(self, pid: str, task: Any) -> None:
        """Done callback for every send task: finalise whatever its coroutine never settled (a task
        cancelled before its first step never runs its body) and release its busy gate."""
        info = self._tasks.get(pid, {}).pop(task, None)
        if info is None:
            return
        command_ids, lines, gate_token, _driver, escape_cid = info
        for command_id, line in zip(command_ids, lines):
            self._finish_record(pid, command_id, line, "disconnected", "terminal.disconnected")
        if gate_token is not None and self._gate.get(pid) == gate_token:
            del self._gate[pid]
        if escape_cid and self._escape_inflight.get(pid, {}).get("command_id") == escape_cid:
            del self._escape_inflight[pid]
        if not task.cancelled():
            try:
                task.exception()
            except Exception:
                pass

    def _finalise_pid_tasks(self, pid: str, outcome: str, driver: Any = None) -> None:
        """Synchronously finalise a printer's running sends (driver removed / service stopping) and
        cancel their tasks; the done callbacks then find every record already done. With a driver,
        only that driver's sends are finalised -- a late removal of an old generation must never
        disconnect a command running on its replacement."""
        by_pid = self._tasks.get(pid, {})
        for task, (command_ids, lines, gate_token, task_driver, escape_cid) in list(by_pid.items()):
            if driver is not None and task_driver is not driver:
                continue
            for command_id, line in zip(command_ids, lines):
                self._finish_record(pid, command_id, line, outcome, "terminal.disconnected")
            if gate_token is not None and self._gate.get(pid) == gate_token:
                del self._gate[pid]
            if escape_cid and self._escape_inflight.get(pid, {}).get("command_id") == escape_cid:
                del self._escape_inflight[pid]
            if not task.done():
                task.cancel()
