"""Simulated terminal of the built-in demo drivers (ADR 0010 step 10): canned, stateless replies."""

import asyncio
import copy

from ampi.printers.demo import DemoMarlinPrinter, DemoPrinter
from tests.terminal_recorder import record


def klipper_demo():
    driver = DemoPrinter({"id": "demo-u1", "name": "Demo U1", "type": "demo", "model": "u1",
                          "scenario": "printing"}, lambda s: None)
    record(driver)
    driver.refresh()
    return driver


def marlin_demo():
    driver = DemoMarlinPrinter({"id": "demo-marlin", "name": "Marlin USB (Demo)", "type": "marlin",
                                "demo": True}, lambda s: None)
    record(driver)
    asyncio.run(driver.reconnect())
    return driver


def send(driver, line, command_id="cmd-1", **kwargs):
    return asyncio.run(driver.send_terminal(line, command_id=command_id, **kwargs))


def test_terminal_info_is_simulated_with_the_imitated_family():
    klipper_info = klipper_demo().terminal_info()
    assert klipper_info.simulated and klipper_info.transport == "demo" and klipper_info.family == "klipper"
    marlin_info = marlin_demo().terminal_info()
    assert marlin_info.simulated and marlin_info.transport == "demo" and marlin_info.family == "marlin"
    assert marlin_info.marlin_1x_line_number is False and not marlin_info.multi_line


def test_canned_replies():
    driver = klipper_demo()
    reply = send(driver, "M105")
    nozzle = next(h for h in driver.state.heaters if h.kind == "nozzle")
    bed = next(h for h in driver.state.heaters if h.kind == "bed")
    assert reply.outcome == "ok" and f"T0:{nozzle.actual:.1f} /{nozzle.target:.1f}" in reply.lines[0]
    assert f"B:{bed.actual:.1f} /{bed.target:.1f}" in reply.lines[0]
    assert driver.pos == [5.1, 5.1, 199.9]
    assert send(driver, "M114").lines[0].startswith("X:5.10 Y:5.10 Z:199.90")
    assert send(driver, "M115").lines[0].startswith("FIRMWARE_NAME:Klipper")
    marlin = marlin_demo()
    assert marlin.state.heaters[0].actual is not None
    assert f"T0:{marlin.state.heaters[0].actual:.1f}" in send(marlin, "M105").lines[0]
    assert send(marlin, "M115").lines[0].startswith("FIRMWARE_NAME:Marlin")
    settings = send(driver, "M503")
    assert len(settings.lines) > 3 and settings.lines[-1] == "ok"
    assert "x_min: open" in send(driver, "M119").lines[1]
    assert send(driver, "G28").lines == ["ok"]
    assert send(driver, "EMERGENCY_STOP").lines == ["ok"] and driver.state.status == "printing"


def test_sent_and_received_lines_are_emitted_as_manual():
    driver = klipper_demo()
    send(driver, "M105", command_id="cmd-9")
    entries = driver.terminal_sink.entries
    assert [(e.direction, e.source, e.command_id) for e in entries] == [
        ("sent", "manual", "cmd-9"), ("received", "manual", "cmd-9")]
    assert entries[0].text == "M105" and entries[1].text.startswith("ok T0:")


def test_m112_answers_ok_and_leaves_the_state_alone():
    for driver in (klipper_demo(), marlin_demo()):
        before = (copy.deepcopy(driver.state), copy.deepcopy(getattr(driver, "targets", {})),
                  list(getattr(driver, "pos", [])), getattr(driver, "halted", None),
                  getattr(driver, "_printing", None))
        reply = send(driver, "M112")
        assert reply.outcome == "ok" and reply.lines == ["ok"]
        after_state = driver.state
        assert (after_state.status, after_state.online, after_state.progress) == \
               (before[0].status, before[0].online, before[0].progress)
        assert [(h.kind, h.actual, h.target) for h in after_state.heaters] == \
               [(h.kind, h.actual, h.target) for h in before[0].heaters]
        assert getattr(driver, "targets", {}) == before[1]
        assert list(getattr(driver, "pos", [])) == before[2]
        assert getattr(driver, "halted", None) == before[3] and getattr(driver, "_printing", None) == before[4]


def test_concurrent_call_returns_busy_at_once():
    driver = klipper_demo()

    async def two():
        return await asyncio.gather(
            driver.send_terminal("M105", command_id="first"),
            driver.send_terminal("M105", command_id="second"))

    first, second = asyncio.run(two())
    assert first.outcome == "ok"
    assert second.outcome == "busy" and second.error == "terminal.busy" and second.lines == []
    assert [e.command_id for e in driver.terminal_sink.entries] == ["first", "first"]


def test_recheck_abort_writes_nothing_and_frees_the_slot():
    driver = marlin_demo()
    reply = send(driver, "M105", recheck=lambda: "safety.read_printing")
    assert reply.outcome == "aborted" and reply.error == "safety.read_printing" and reply.lines == []
    assert driver.terminal_sink.entries == []
    assert send(driver, "M105").outcome == "ok"     # the slot is free again after an abort


def test_the_service_gives_a_demo_printer_the_family_it_imitates(tmp_path):
    """The demo drivers share the kind "demo"; through the service the Klipper demo must classify as
    Klipper, or every line on the demo U1 would be refused as an unknown family."""
    from tests.test_terminal_service import make_service

    _hub, service, _driver = make_service(tmp_path, pid="demo-u1", driver=klipper_demo())
    descriptor = service.terminal_descriptor("demo-u1")
    assert descriptor["available"] and descriptor["family"] == "klipper"
    assert service.classify_terminal("demo-u1", "M105").klass == "read"


def test_the_demo_bambu_models_have_no_terminal_like_the_real_ones(tmp_path):
    """ADR 0010: Bambu Lab printers get no terminal; the demo must not show one the real printer lacks."""
    import pytest

    from ampi.printers.base import NotSupported
    from tests.test_terminal_service import make_service

    driver = DemoPrinter({"id": "demo-x1c", "name": "Demo X1C", "type": "demo", "model": "x1"}, lambda s: None)
    assert driver.terminal_info() is None
    with pytest.raises(NotSupported):
        send(driver, "M105")
    _hub, service, _driver = make_service(tmp_path, pid="demo-x1c", driver=driver)
    assert service.terminal_descriptor("demo-x1c")["available"] is False


def test_only_a_simulated_demo_descriptor_names_the_family(tmp_path):
    """A non-demo kind, a descriptor not marked simulated, or another transport keeps the family unknown."""
    from ampi.printers.base import TerminalInfo
    from tests.test_terminal_service import make_service

    def info(simulated, transport):
        return TerminalInfo(family="klipper", transport=transport, keepalive=None, emergency_parser=True,
                            marlin_1x_line_number=None, multi_line=False, max_line_length=200,
                            max_reply_lines=100, simulated=simulated)

    for kind, simulated, transport in (("demo", False, "demo"), ("demo", True, "usb"), ("bambu", True, "demo")):
        _hub, service, driver = make_service(tmp_path / f"{kind}-{simulated}-{transport}")
        driver.state.kind = kind
        driver._info = info(simulated, transport)
        assert service.terminal_descriptor("p1")["family"] == "unknown", (kind, simulated, transport)
    # A driver that is not a built-in demo (a plugin printer, say) gains nothing by calling itself "demo"
    # with a simulated demo-transport descriptor: it stays an unknown family, and its lines are refused
    _hub, service, driver = make_service(tmp_path / "impostor")
    driver.state.kind = "demo"
    driver._info = info(True, "demo")
    assert service.terminal_descriptor("p1")["family"] == "unknown"
    assert service.classify_terminal("p1", "M105").reason_key == "safety.unknown_family"
