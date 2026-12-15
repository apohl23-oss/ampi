"""Light show: the choreography, who may take part, a whole run with a dead lamp, an emergency stop and the API."""

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import lightshow
from ampi.hub import Hub
from ampi.lightshow import IDLE, LightShow, eligible, frames
from ampi.model import Heater, PrinterState
from ampi.printers import PrinterError
from ampi.printers.bambu import BambuPrinter
from ampi.web import create_app
from tests.test_server import FakeDriver


class LampDriver(FakeDriver):
    def __init__(self, cfg, on_update):
        super().__init__(cfg, on_update)
        self.lights = []                       # every set_light call: (time, on)

    async def set_light(self, on):
        self.lights.append((asyncio.get_running_loop().time(), on))
        self.state.light = on
        self.publish()


class DeadLampDriver(LampDriver):
    async def set_light(self, on):
        self.lights.append((asyncio.get_running_loop().time(), on))


class LateLampDriver(LampDriver):
    """Like a Bambu printer without its answer: the light reports "on" only with a later report."""
    async def set_light(self, on):
        self.lights.append((asyncio.get_running_loop().time(), on))

        def report():
            self.state.light = on
            self.publish()
        asyncio.get_running_loop().call_later(0.12, report)


def printer(hub: Hub, pid: str = "p1", name: str = "P1", light: bool = False) -> PrinterState:
    driver = LampDriver({"id": pid, "name": name}, hub._on_state)
    state = PrinterState(id=pid, name=name, kind="moonraker", online=True, status="standby", light=light)
    driver.state = state
    hub.drivers[pid], hub.states[pid] = driver, state
    return state


def dead(hub: Hub, pid: str, name: str) -> PrinterState:
    driver = DeadLampDriver({"id": pid, "name": name}, hub._on_state)
    state = PrinterState(id=pid, name=name, kind="moonraker", online=True, status="standby", light=False)
    driver.state = state
    hub.drivers[pid], hub.states[pid] = driver, state
    return state


async def capture(hub: Hub) -> list[dict]:
    seen: list[dict] = []

    async def broadcast(message):
        if message.get("type") == "lightshow":         # the hub's own messages (state, event) are not looked at
            seen.append(message)

    hub.broadcast = broadcast
    return seen


def fast_show(hub: Hub) -> LightShow:
    hub.lightshow = LightShow(hub, step_s=0.02, check_s=0.05, beat_s=0.01)
    return hub.lightshow


def switches(driver, after: float) -> list[bool]:
    return [on for when, on in driver.lights if when > after]


@pytest.mark.parametrize("n", range(3, 9))
def test_frames(n):
    play = frames(n)
    assert len(play) == 64 and lightshow.BEATS == 64
    lit = set().union(*play)
    assert lit == set(range(n))
    assert play[-4:] == [frozenset(range(n))] * 4
    assert all(len(f) <= n for f in play)
    chase = [next(iter(f)) for f in play[:16]]
    assert chase == [b % n for b in range(16)]
    swing = list(range(n)) + list(range(n - 2, 0, -1))
    assert [next(iter(f)) for f in play[16:32]] == [swing[b % len(swing)] for b in range(16)]
    assert play[32:48:2] == [frozenset(range(n))] * 8 and play[33:48:2] == [frozenset()] * 8


def test_frames_for_one_printer():
    play = frames(1)
    assert len(play) == 64 and play[16:32] == [frozenset({0})] * 16 and play[-1] == frozenset({0})


def test_who_may_take_part(tmp_path):
    hub = Hub(tmp_path)
    printer(hub, "ok1", "OK 1")
    printer(hub, "ok2", "OK 2")
    printer(hub, "ok3", "OK 3")
    printer(hub, "ok4", "OK 4", light=True)
    hub.states["ok4"].status = "complete"
    printer(hub, "off", "Off").online = False
    printer(hub, "busy", "Busy").status = "printing"
    printer(hub, "hot", "Hot").heaters = [Heater("extruder", "Kopf", "nozzle", 20.0, 210.0)]
    printer(hub, "cold", "Cold").heaters = [Heater("extruder", "Kopf", "nozzle", 20.0, None)]
    printer(hub, "nolight", "No light", light=None)
    printer(hub, "monitor", "Monitor").can_control = False
    printer(hub, "preheat", "Preheat").preheat = {"material": "PLA", "phase": "heating", "until": 0}
    printer(hub, "nodriver", "No driver")
    hub.drivers.pop("nodriver")
    assert [s.id for s in eligible(hub)] == ["ok1", "ok2", "ok3", "ok4", "cold"]

    hub.states.pop("cold")
    hub.states["ok4"].status = "printing"
    assert len(eligible(hub)) == 3
    hub.states["ok3"].status = "cancelled"            # still idle
    assert [s.id for s in eligible(hub)] == ["ok1", "ok2", "ok3"]

    async def scenario():
        hub.states["ok2"].online = False
        show = fast_show(hub)
        with pytest.raises(PrinterError):
            await show.start()
        assert not show.status()["running"]

    asyncio.run(scenario())


def test_a_whole_run_leaves_every_light_as_it_was(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        printer(hub, "p1", "P1")
        printer(hub, "p2", "P2", light=True)          # was on before the show
        printer(hub, "p3", "P3")
        dead(hub, "p4", "P4")
        seen = await capture(hub)
        show = fast_show(hub)
        result = await show.start(bpm=5000)
        assert result == {"printers": ["P1", "P2", "P3", "P4"], "bpm": 200.0}
        assert show.status()["running"]
        with pytest.raises(PrinterError):
            await show.start()
        await asyncio.wait_for(show.task, 3)

        phases = [m["phase"] for m in seen]
        assert phases.count("countdown") == 4 and phases.count("check") == 4
        assert [m["number"] for m in seen if m["phase"] == "countdown"] == [4, 3, 2, 1]
        checks = [m for m in seen if m["phase"] == "check"]
        assert [m["printer"] for m in checks] == ["P1", "P2", "P3", "P4"]
        assert [m["ok"] for m in checks] == [True, True, True, False]
        assert all(m["type"] == "lightshow" for m in seen)
        assert phases.index("go") > max(i for i, p in enumerate(phases) if p == "check")
        assert phases[-1] == "done" and "aborted" not in phases
        go = next(m for m in seen if m["phase"] == "go")
        assert go == {"type": "lightshow", "phase": "go", "printers": ["P1", "P2", "P3"], "bpm": 200.0,
                      "beats": 64}

        p4 = hub.drivers["p4"].lights          # off, on in its step, off again; nothing in the show, then restored
        assert [on for _, on in p4] == [False, True, False, False]
        assert len(switches(hub.drivers["p1"], p4[2][0])) > 4

        assert len([on for _, on in hub.drivers["p1"].lights if on]) > 1      # the choreography switched it
        assert hub.states["p1"].light is False and hub.states["p2"].light is True
        assert hub.states["p3"].light is False and hub.states["p4"].light is False
        assert not show.status()["running"]
        [event] = [e for e in hub.events if e["kind"] == "lightshow"]
        assert event["text"] == "Lichtshow mit 3 Druckern."

        # A second run works; its lights go back too
        seen.clear()
        await show.start()
        await asyncio.wait_for(show.task, 3)
        assert "done" in [m["phase"] for m in seen] and hub.states["p2"].light is True

    asyncio.run(scenario())


def test_an_emergency_stop_during_the_show_restores_the_lights(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        for i in range(1, 5):
            printer(hub, f"p{i}", f"P{i}", light=i == 1)
        seen = await capture(hub)
        show = fast_show(hub)
        await show.start()
        while not any(m["phase"] == "go" for m in seen):
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.02)
        await hub.emergency_stop()
        await asyncio.wait({show.task}, timeout=3)      # the run ends cancelled, after it restored the lights
        assert show.task.cancelled()
        assert not show.status()["running"]
        aborted = [m for m in seen if m["phase"] == "aborted"]
        assert aborted and aborted[-1]["message"] == "Lichtshow abgebrochen."
        assert hub.states["p1"].light is True
        assert all(hub.states[f"p{i}"].light is False for i in range(2, 5))

    asyncio.run(scenario())


def test_a_printer_that_gets_busy_stops_the_show(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        for i in range(1, 4):
            printer(hub, f"p{i}", f"P{i}")
        seen = await capture(hub)
        show = fast_show(hub)
        await show.start()
        while not any(m["phase"] == "go" for m in seen):
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.02)
        hub.states["p2"].status = "printing"
        await asyncio.wait_for(show.task, 3)
        aborted = [m for m in seen if m["phase"] == "aborted"]
        assert aborted and "P2" in aborted[-1]["message"]
        assert all(hub.states[f"p{i}"].light is False for i in range(1, 4))
        assert not show.status()["running"]

    asyncio.run(scenario())


def test_a_light_that_confirms_late_still_takes_part(tmp_path):
    """The first runs on real printers: A1 minis reported their light 2.7-4 s after the command, past the check."""
    async def scenario():
        hub = Hub(tmp_path)
        printer(hub, "p1", "P1")
        printer(hub, "p2", "P2")
        late = LateLampDriver({"id": "p3", "name": "P3"}, hub._on_state)
        late.state = PrinterState(id="p3", name="P3", kind="bambu", online=True, status="standby", light=False)
        hub.drivers["p3"], hub.states["p3"] = late, late.state
        seen = await capture(hub)
        hub.lightshow = show = LightShow(hub, step_s=0.02, check_s=0.5, beat_s=0.01)
        await show.start()
        await asyncio.wait_for(show.task, 5)
        checks = {m["printer"]: m["ok"] for m in seen if m["phase"] == "check"}
        assert checks == {"P1": True, "P2": True, "P3": True}
        assert seen[-1]["phase"] == "done"
        await asyncio.sleep(0.4)                          # its last reports (the finale, then the restore) arrive
        assert hub.states["p3"].light is False and late.lights[-1][1] is False
        steps = late.lights[1:3]                          # on in its step, off once it confirmed (not before)
        assert [on for _, on in steps] == [True, False] and steps[1][0] - steps[0][0] >= 0.1

    asyncio.run(scenario())


def test_a_bambu_printer_confirms_its_light_with_its_answer():
    """Measured: the answer to ledctrl comes after 0.01-0.6 s, the report with the light 1.7-4 s later."""
    p = BambuPrinter({"id": "a1", "name": "A1 mini", "serial": "S", "model": "a1mini", "control": True,
                      "host": "192.168.1.50", "access_code": "12345678"}, lambda s: None)
    p._apply({"print": {"gcode_state": "IDLE", "nozzle_temper": 25, "bed_temper": 24, "lights_report": [
        {"node": "chamber_light", "mode": "off"}, {"node": "work_light", "mode": "flashing"}]}})
    assert p.state.light is False

    def answer(mode, result="success"):
        p._apply({"system": {"command": "ledctrl", "led_node": "chamber_light", "led_mode": mode,
                             "sequence_id": "7", "result": result}})

    answer("on")
    assert p.state.light is True
    assert {"node": "work_light", "mode": "flashing"} in p._store["lights_report"]
    p._apply({"print": {"nozzle_temper": 26}})                   # a part of a report without the light: still on
    assert p.state.light is True
    p._apply({"print": {"lights_report": [{"node": "chamber_light", "mode": "off"}]}})   # a report has the last word
    assert p.state.light is False
    answer("on", result="failed")
    assert p.state.light is False

    q = BambuPrinter({"id": "a2", "name": "A1 mini 2", "serial": "T", "model": "a1mini", "control": True,
                      "host": "192.168.1.50", "access_code": "12345678"}, lambda s: None)
    q._apply({"print": {"gcode_state": "IDLE", "nozzle_temper": 25, "bed_temper": 24}})
    assert q.state.light is None                                 # never reported a light
    q._apply({"system": {"command": "ledctrl", "led_node": "chamber_light", "led_mode": "on", "result": "success"}})
    assert q.state.light is True


def test_too_few_lights_come_on(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        dead(hub, "p1", "P1")
        dead(hub, "p2", "P2")
        printer(hub, "p3", "P3")
        seen = await capture(hub)
        show = fast_show(hub)
        await show.start()
        await asyncio.wait_for(show.task, 3)
        assert [m["phase"] for m in seen][-1] == "aborted"
        assert "1 von 3" in seen[-1]["message"] and "go" not in [m["phase"] for m in seen]
        assert hub.states["p3"].light is False and not show.status()["running"]

    asyncio.run(scenario())


def test_stop_and_hello(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        for i in range(1, 4):
            printer(hub, f"p{i}", f"P{i}", light=i == 2)
        seen = await capture(hub)
        assert hub.hello()["lightshow"] == {"running": False}
        show = LightShow(hub, step_s=0.01, check_s=0.02)
        hub.lightshow = show
        await show.start()
        assert hub.hello()["lightshow"] == {"running": True}
        while not any(m["phase"] == "go" for m in seen):
            await asyncio.sleep(0.005)
        await show.stop()
        assert not show.status()["running"] and hub.states["p2"].light is True
        assert hub.states["p1"].light is False
        await show.stop()                       # nothing to stop: no error

    asyncio.run(scenario())


def test_the_api(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/lightshow/start")
            assert resp.status == 400                       # no printers at all
            printer(hub, "p1", "P1")
            printer(hub, "p2", "P2")
            printer(hub, "p3", "P3")
            hub.states["p3"].status = "printing"
            resp = await client.post("/api/lightshow/start", json={})
            assert resp.status == 400
            assert "3" in (await resp.json())["error"]
            hub.states["p3"].status = "standby"
            hub.lightshow = LightShow(hub, step_s=0.02, check_s=0.05, beat_s=0.01)
            resp = await client.post("/api/lightshow/start", json={"bpm": 100})
            assert resp.status == 200
            assert await resp.json() == {"ok": True, "printers": ["P1", "P2", "P3"], "bpm": 100.0}
            resp = await client.post("/api/lightshow/start")       # already running
            assert resp.status == 400
            resp = await client.post("/api/lightshow/stop")
            assert resp.status == 200 and await resp.json() == {"ok": True}
            assert not hub.lightshow.status()["running"]
            resp = await client.post("/api/lightshow/start", json={"bpm": "xyz"})
            assert resp.status == 200 and (await resp.json())["bpm"] == 126.0
            await client.post("/api/lightshow/stop")

    asyncio.run(scenario())
