"""Print jobs with their own id (AMPI-001, AMPI-004): spools from the start, one charge per job, AMPI restarts,
prints that ended unseen, late image checks, and the migration of an older ampi.db."""

import asyncio
import sqlite3

from ampi.db import Database
from ampi.hub import Hub
from ampi.monitor import Event
from tests.test_integrations import camera_printer
from tests.test_plugin_vision import install_fake_vision
from tests.test_spools import tool_changer


def analysis(*grams):
    """A G-code analysis that reports these grams for tool 0, 1, …"""
    async def analyze(printer_id, filename):
        return {"tools": [{"index": i, "used_g": g} for i, g in enumerate(grams)]}
    return analyze


def started(state):
    return Event(state.id, state.name, "print_started", "info", "start")


def ended(state, kind="print_finished"):
    return Event(state.id, state.name, kind, "info", "end")


async def settle():
    await asyncio.sleep(0.05)              # lets the background tasks (filament, events) run


def left(hub):
    return {s["name"]: s["remaining"] for s in hub.spools.list()}


def test_a_spool_swapped_during_the_print_is_not_charged(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        tool_changer(hub)                                    # U1-like, two heads, printing
        hub.analyze_printer_file = analysis(120.0, 30.0)
        a = hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "u1", "slot": "0"})
        state = hub.states["u1"]
        await hub.handle_event(started(state), state)
        job = hub.jobs.current("u1")
        assert job["spools"] == {"0": a["id"]}
        hub.spools.create({"name": "B", "net_weight": 1000, "printer_id": "u1", "slot": "0"})   # A swapped for B
        hub.spools.create({"name": "C", "net_weight": 1000, "printer_id": "u1", "slot": "1"})   # head 2 gets one
        hub._on_state(state)                                 # C counts for its slot, B does not replace A
        await hub.handle_event(ended(state), state)
        await settle()
        assert left(hub) == {"A": 880.0, "B": 1000.0, "C": 970.0}
        spool_used = [e for e in hub.events if e["kind"] == "spool_used"]
        assert len(spool_used) == 1 and spool_used[0]["job"] == job["uid"]

        await hub._use_filament({**job, "spools": {"0": a["id"]}}, 1.0)     # the same job again: no second charge
        assert left(hub)["A"] == 880.0
    asyncio.run(scenario())


def test_no_double_end_when_state_updates_overtake_the_end_event(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        tool_changer(hub)
        hub.analyze_printer_file = analysis(100.0)
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "u1", "slot": "0"})
        state = hub.states["u1"]
        state.status = "standby"
        hub._on_state(state)                                 # the monitor knows the printer
        state.status = "printing"
        hub._on_state(state)
        await settle()
        uid = hub.jobs.current("u1")["uid"]
        state.status = "complete"
        for _ in range(3):                                   # more updates before the end event is handled
            hub._on_state(state)
        await settle()
        finished = [e for e in hub.events if e["kind"] == "print_finished"]
        assert len(finished) == 1 and finished[0]["job"] == uid and not finished[0]["catch_up"]
        assert left(hub) == {"A": 900.0} and len(hub.db.recent_jobs()) == 1
    asyncio.run(scenario())


def test_a_new_print_during_the_camera_capture_of_an_error_keeps_both_jobs_apart(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = camera_printer(hub)
        shots = []

        async def slow_snapshot():                           # the error event waits for the camera …
            shots.append(1)
            await asyncio.sleep(0.1)
            return b"\xff\xd8x\xff\xd9", "image/jpeg"
        driver.snapshot = slow_snapshot
        state = hub.states["u1"]
        await hub.handle_event(started(state), state)
        failed = hub.jobs.current("u1")["uid"]
        error = asyncio.create_task(hub.handle_event(ended(state, "print_error"), state))
        await asyncio.sleep(0.02)                            # … and meanwhile the next print starts
        await hub.handle_event(started(state), state)
        await error
        running = hub.jobs.current("u1")
        assert shots and running is not None and running["uid"] != failed
        assert [(j["uid"], j["result"]) for j in hub.db.recent_jobs()] == [(failed, "Fehler")]
    asyncio.run(scenario())


def test_a_caught_up_error_takes_no_camera_image(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        camera_printer(hub)
        state = hub.states["u1"]
        await hub.handle_event(started(state), state)
        hub.db.close()
        hub = Hub(tmp_path)
        driver = camera_printer(hub)
        shots = []

        async def snapshot():
            shots.append(1)
            return b"\xff\xd8x\xff\xd9", "image/jpeg"
        driver.snapshot = snapshot
        state = hub.states["u1"]
        state.status = "error"                               # failed while AMPI was stopped
        hub._on_state(state)
        await settle()
        errors = [e for e in hub.events if e["kind"] == "print_error"]
        assert len(errors) == 1 and errors[0]["catch_up"] and not errors[0]["image"] and not shots
    asyncio.run(scenario())


def test_a_print_running_while_ampi_restarts_keeps_its_job(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        tool_changer(hub)
        a = hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "u1", "slot": "0"})
        state = hub.states["u1"]
        await hub.handle_event(started(state), state)
        uid = hub.jobs.current("u1")["uid"]
        hub.db.close()

        hub = Hub(tmp_path)                                  # AMPI restarts in the middle of the print
        tool_changer(hub)
        hub.analyze_printer_file = analysis(100.0)
        assert hub.jobs.current("u1") == {**hub.jobs.current("u1"), "uid": uid, "spools": {"0": a["id"]}}
        hub.spools.assign(a["id"], "", "")                   # taken out meanwhile: it was loaded when it printed
        state = hub.states["u1"]
        hub._on_state(state)                                 # first state after the restart: still printing
        assert hub.jobs.current("u1")["uid"] == uid
        await hub.handle_event(ended(state), state)
        await settle()
        assert hub.spools.get(a["id"])["remaining"] == 900.0
        jobs = hub.db.recent_jobs()
        assert [(j["uid"], j["result"]) for j in jobs] == [(uid, "fertig")]
    asyncio.run(scenario())


def test_a_print_that_ended_while_ampi_was_down_is_caught_up(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        tool_changer(hub)
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "u1", "slot": "0"})
        state = hub.states["u1"]
        await hub.handle_event(started(state), state)
        uid = hub.jobs.current("u1")["uid"]
        hub.db.close()

        hub = Hub(tmp_path)
        tool_changer(hub)
        hub.analyze_printer_file = analysis(100.0)
        state = hub.states["u1"]
        state.status = "complete"                            # finished while AMPI was stopped
        hub._on_state(state)
        await settle()
        hub._on_state(state)                                 # further updates change nothing
        await settle()
        finished = [e for e in hub.events if e["kind"] == "print_finished"]
        assert len(finished) == 1 and finished[0]["catch_up"] and finished[0]["job"] == uid
        assert "nicht verbunden" in finished[0]["text"] and hub.jobs.current("u1") is None
        assert left(hub) == {"A": 900.0}
        hub.config.data["announce"].update(enabled=True, events={"print_finished": True})
        late, live = ended(state), ended(state)
        late.catch_up = True
        assert not hub.should_announce(late) and hub.should_announce(live)    # old news is not read out
    asyncio.run(scenario())


def test_a_printer_restart_ends_the_job_as_unknown(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        tool_changer(hub)
        hub.analyze_printer_file = analysis(100.0)
        hub.spools.create({"name": "A", "net_weight": 1000, "printer_id": "u1", "slot": "0"})
        state = hub.states["u1"]
        await hub.handle_event(started(state), state)
        state.status = "standby"                             # printer restarted: no "complete", no "cancelled"
        hub._on_state(state)
        await settle()
        assert hub.jobs.current("u1") is None and left(hub) == {"A": 1000.0}     # nothing guessed
        assert hub.db.recent_jobs()[0]["result"] == "unbekannt"
        stats = hub.jobs.stats()["u1"]
        assert stats["jobs"] == 1 and stats["success_rate"] is None             # unknown does not count as failed
    asyncio.run(scenario())


def test_a_late_image_check_does_not_count_for_the_next_print(tmp_path, monkeypatch):
    async def scenario():
        hub = Hub(tmp_path)
        driver = camera_printer(hub)
        hub.config.data["vision"].update(enabled=True, backend="ai", action="pause")
        state = hub.states["u1"]
        await hub.handle_event(started(state), state)
        first = hub.jobs.current("u1")["uid"]

        async def slow_ai(data, mime):                       # while the model looks, the print changes
            await hub.handle_event(ended(state, "print_cancelled"), state)
            await hub.handle_event(started(state), state)
            return {"visible": True, "failure": True, "confidence": 0.95, "reason": "Spaghetti"}
        install_fake_vision(monkeypatch, slow_ai)
        hub.vision._jobs["u1"] = {"uid": first, "since": 0.0, "hits": 1, "ewm": 0.0, "alerted": False}
        result = await hub.vision.check("u1")                # would be the second hit in a row
        assert result["stale"] and driver.calls == []
        assert not any(e["kind"] == "vision_alert" for e in hub.events)

        await hub.handle_event(Event("u1", "U1", "vision_alert", "critical", "x", action="pause", job=first), state)
        assert driver.calls == [] and "anderer Druck" in hub.events[-1]["text"]      # an alarm of the old job
        current = hub.jobs.current("u1")["uid"]
        await hub.handle_event(Event("u1", "U1", "vision_alert", "critical", "x", action="pause", job=current),
                               state)
        assert driver.calls == ["pause"]
    asyncio.run(scenario())


def test_an_older_database_gets_the_job_columns(tmp_path):
    path = tmp_path / "ampi.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE jobs (id INTEGER PRIMARY KEY, printer_id TEXT, printer TEXT, file TEXT, started REAL, ended REAL,
                           duration_s REAL, result TEXT, filament_mm REAL);
        INSERT INTO jobs (printer_id, printer, file, started, ended, duration_s, result)
        VALUES ('u1', 'U1', 'alt.gcode', 1, 3601, 3600, 'fertig');""")
    con.commit()
    con.close()
    db = Database(path)
    assert {"uid", "spools", "charged"} <= {row[1] for row in db.conn.execute("PRAGMA table_info(jobs)")}
    assert db.recent_jobs()[0]["file"] == "alt.gcode" and db.job_stats()["u1"]["success_rate"] == 100
    assert db.running_jobs() == []
    db.close()
    Database(path).close()                                   # a second start changes nothing
