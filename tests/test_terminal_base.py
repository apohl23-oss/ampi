"""Terminal capability defaults on PrinterDriver (ADR 0010 §1, PLAN step 4)."""

import asyncio
import dataclasses
import inspect
import subprocess
import sys

import pytest

from ampi.printers.base import NotSupported, PrinterDriver, TerminalInfo, TerminalReply


class BareDriver(PrinterDriver):
    """A driver with no terminal of its own: the abstract-only minimum."""

    async def run(self) -> None: ...
    async def pause(self) -> None: ...
    async def resume(self, guard=None) -> None: ...
    async def cancel(self) -> None: ...
    async def set_temperature(self, heater_id: str, target: float) -> None: ...
    async def set_fan(self, fan_id: str, speed: float) -> None: ...
    async def heaters_off(self) -> None: ...


class TerminalDriver(BareDriver):
    def terminal_info(self) -> TerminalInfo | None:
        return TerminalInfo(family="marlin", transport="usb", keepalive=None, emergency_parser=None,
                            marlin_1x_line_number=None, multi_line=False, max_line_length=255,
                            max_reply_lines=2000)

    async def send_terminal(self, line: str, *, command_id: str, timeout: float | None = None) -> TerminalReply:
        return TerminalReply("ok", lines=["ok"])


def _driver(cls=BareDriver):
    return cls({"id": "p1", "name": "Test printer"}, lambda state: None)


def _recording(driver):
    seen = []
    driver.terminal_sink = lambda *line: seen.append(line)
    return seen


def test_defaults_no_terminal():
    driver = _driver()
    assert driver.terminal_info() is None
    assert driver.terminal_sink is None
    assert not hasattr(driver, "term_log")  # ADR 0011: the log is the terminal extension's


def test_default_send_terminal_raises_not_supported():
    driver = _driver()
    with pytest.raises(NotSupported, match="no manual G-code terminal"):
        asyncio.run(driver.send_terminal("M105", command_id="c1"))
    params = inspect.signature(PrinterDriver.send_terminal).parameters
    assert params["command_id"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["timeout"].default is None


def test_provides_matches_overrides():
    bare = _driver()
    assert not bare.provides("send_terminal")
    assert not bare.provides("terminal_info")
    capable = _driver(TerminalDriver)
    assert capable.provides("send_terminal")
    assert capable.provides("terminal_info")


def test_terminal_info_is_frozen_and_keeps_unknowns():
    info = TerminalInfo(family="marlin", transport="usb", keepalive=None, emergency_parser=True,
                        marlin_1x_line_number=None, multi_line=False, max_line_length=255, max_reply_lines=10)
    assert info.keepalive is None and info.marlin_1x_line_number is None  # unknown, never inferred (D4/S4)
    assert info.simulated is False
    with pytest.raises(dataclasses.FrozenInstanceError):
        info.family = "klipper"


def test_terminal_reply_outcomes_incl_aborted_and_superseded():
    for outcome in ("ok", "error", "timeout", "not_confirmed", "disconnected", "busy", "halted", "aborted", "superseded"):
        assert TerminalReply(outcome).outcome == outcome
    with pytest.raises(ValueError):
        TerminalReply("queued")  # a display state only (D21), never a reply outcome
    reply = TerminalReply("ok")
    assert reply.lines == [] and reply.error == "" and reply.elapsed_s == 0.0
    reply.lines.append("x")
    assert TerminalReply("ok").lines == []  # no shared mutable default


def test_terminal_emit_hands_each_line_to_the_sink_in_order(monkeypatch):
    from ampi.printers import base

    monkeypatch.setattr(base.time, "time", lambda: 1234.5)
    driver = _driver()
    seen = _recording(driver)
    assert driver._terminal_emit("sent", "M105", "manual", "c1") is None
    driver._terminal_emit("received", "ok T:24.0", "manual", "c1")
    driver._terminal_emit("received", "echo:busy: processing", "firmware-event")
    assert seen == [("sent", "M105", "manual", "c1", 1234.5),
                    ("received", "ok T:24.0", "manual", "c1", 1234.5),
                    ("received", "echo:busy: processing", "firmware-event", "", 1234.5)]


def test_without_a_sink_emit_returns_at_once_and_keeps_nothing(monkeypatch):
    # ADR 0011: while the terminal extension is off no sink is installed, and a driver keeps no terminal log
    from ampi.printers import base

    clock = []
    monkeypatch.setattr(base.time, "time", lambda: clock.append(1) or 1.0)
    driver = _driver()
    before = dict(vars(driver))
    assert driver._terminal_emit("sent", "M105", "manual") is None
    assert clock == []  # not even the time is read
    assert vars(driver) == before


def test_terminal_emit_swallows_sink_exceptions(caplog):
    driver = _driver()

    def broken(*line):
        raise RuntimeError("dead browser")

    driver.terminal_sink = broken
    assert driver._terminal_emit("received", "echo:busy: processing", "firmware-event") is None
    assert "terminal sink failed" in caplog.text


def test_the_core_never_imports_the_terminal_extension():
    # ADR 0011: an AMPI where the terminal was never switched on imports none of its code
    code = ("import sys, ampi.printers, ampi.printers.base, ampi.hub, ampi.web; "
            "loaded = sorted(m for m in sys.modules if m.startswith('ampi.extensions.terminal')); "
            "print(loaded); sys.exit(1 if loaded else 0)")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr


def test_terminal_contract_defaults_mean_no_terminal_and_nothing_held():
    driver = _driver()
    assert driver.terminal_quarantined is False
    assert driver.terminal_stopped is False
    assert driver.terminal_commands() is None
    assert asyncio.run(driver.terminal_macros()) is None
    with pytest.raises(NotSupported):
        asyncio.run(driver.send_terminal("M105", command_id="c1", recheck=lambda: ""))
