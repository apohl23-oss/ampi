"""Calibration results kept across restarts (ADR 0004): the table in ampi.db, the hub's log with the filament a flow
calibration measured, the saved values on the printer's state, the route with every result and what the AI gets with
a print's report."""

import asyncio
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import i18n
from ampi.calibrations import CalibrationLog, filament_of, for_report
from ampi.db import Database
from ampi.hub import Hub
from ampi.model import Filament, Heater, PrinterState
from ampi.printers import demo as demo_module
from ampi.web import create_app
from tests.test_calibration_core import add_demo

HEADS = [Heater("extruder", "Head 1", "nozzle"), Heater("extruder1", "Head 2", "nozzle")]


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


def result(at: float, target: str = "extruder1", ok: bool = True, value: str = "K 0.027", **kw) -> dict:
    return {"kind": "flow_dynamics", "label": "Flow dynamics", "target": target,
            "target_label": {"extruder": "Head 1", "extruder1": "Head 2"}.get(target, target), "at": at, "ok": ok,
            "value": value, "text": "" if ok else "no filament", "applyable": False, "applied": ok, **kw}


def two_heads() -> PrinterState:
    state = PrinterState("u1", "U1", "moonraker", online=True, status="standby")
    state.heaters = list(HEADS)
    state.filaments = [Filament("0", "Head 1", "PLA Matte", "#ffffff", vendor="Snapmaker"),
                       Filament("1", "Head 2", "PLA Silk", "#ff8000", vendor="Snapmaker")]
    return state


# --- the table -----------------------------------------------------------------------------------------------------

def test_the_table_keeps_every_result_and_finds_the_newest_per_target(tmp_path):
    db = Database(tmp_path / "ampi.db")
    db.save_calibration("u1", result(100.0, "extruder", value="K 0.030"))
    db.save_calibration("u1", result(200.0, "extruder", value="K 0.028"))
    db.save_calibration("u1", result(300.0, "extruder", ok=False, value=""))       # failed: the saved value stays
    db.save_calibration("u1", result(250.0, "extruder1", value="K 0.020"))
    db.save_calibration("x1", result(400.0, "extruder", value="K 0.040"))
    assert [c["value"] for c in db.latest_calibrations("u1")] == ["K 0.020", "K 0.028"]
    assert [c["at"] for c in db.calibrations("u1")] == [300.0, 250.0, 200.0, 100.0]
    assert [c["at"] for c in db.calibrations("u1", limit=2)] == [300.0, 250.0]
    db.save_calibration("u1", {**result(200.0, "extruder", value="K 0.028"), "applied": False})   # the same result
    assert len(db.calibrations("u1")) == 4 and db.calibration("u1", 200.0, "extruder")["applied"] is False
    assert db.calibration("u1", 999.0) is None and db.latest_calibrations("nobody") == []


# --- the filament a flow calibration measured --------------------------------------------------------------------

def test_the_filament_of_the_calibrated_head():
    state = two_heads()
    state.filaments[1].spool = {"id": "s1", "name": "Silk Orange 1 kg", "remaining": 800}
    assert filament_of(state, result(1.0, "extruder1")) == {
        "slot": "1", "label": "Head 2", "material": "PLA Silk", "color": "#ff8000", "vendor": "Snapmaker",
        "spool": "Silk Orange 1 kg"}
    assert filament_of(state, result(1.0, "extruder"))["material"] == "PLA Matte"
    assert filament_of(state, result(1.0, "extruder7")) is None                       # not a head of this printer
    assert filament_of(state, {**result(1.0), "kind": "bed_mesh"}) is None            # no filament in a bed mesh


def test_the_filament_fed_into_a_head_and_the_one_of_a_single_nozzle():
    state = PrinterState("h2d", "H2D", "bambu", online=True)
    state.heaters = [Heater("left", "Left", "nozzle"), Heater("right", "Right", "nozzle")]
    state.filaments = [Filament("0-0", "AMS 1 · 1", "PETG", head="Right"), Filament("0-1", "AMS 1 · 2", "PLA", head="Left")]
    assert filament_of(state, result(1.0, "right"))["material"] == "PETG"
    single = PrinterState("p", "P", "moonraker", online=True)
    single.heaters = [Heater("extruder", "Nozzle", "nozzle")]
    single.filaments = [Filament("gate0", "Gate 0", "PLA"), Filament("gate1", "Gate 1", "ASA", loaded=True)]
    assert filament_of(single, result(1.0, "extruder"))["material"] == "ASA"         # the one in the nozzle
    single.filaments[1].loaded = False
    assert filament_of(single, result(1.0, "extruder")) is None                      # two, none loaded: unknown
    single.filaments = [Filament("0", "Spool", "")]
    assert filament_of(single, result(1.0, "extruder")) is None                      # nothing known about it


# --- the log -------------------------------------------------------------------------------------------------------

def test_a_result_is_written_once_with_the_filament_it_measured(tmp_path):
    db = Database(tmp_path / "ampi.db")
    log = CalibrationLog(db)
    state = two_heads()
    assert log.observe(state) == []                                    # nothing calibrated yet
    state.calibration_result = result(1000.0, "extruder1", applied=False, applyable=True)
    saved = log.observe(state)
    assert [c["value"] for c in saved] == ["K 0.027"] and saved[0]["filament"]["material"] == "PLA Silk"
    state.filaments[1].material = "PETG"                               # another spool later: the result keeps its own
    state.calibration_result = {**state.calibration_result, "applied": True}           # kept on the printer
    saved = log.observe(state)
    assert saved[0]["applied"] is True and saved[0]["filament"]["material"] == "PLA Silk"
    assert len(db.calibrations("u1")) == 1
    state.calibration_result = result(2000.0, "extruder1", ok=False, value="")        # a failed run
    assert [c["at"] for c in log.observe(state)] == [1000.0]           # the saved value stays
    assert [c["ok"] for c in log.history("u1")] == [False, True]


def test_the_log_writes_nothing_while_the_result_stays_the_same(tmp_path, monkeypatch):
    db = Database(tmp_path / "ampi.db")
    log = CalibrationLog(db)
    state = two_heads()
    state.calibration_result = result(1000.0)
    log.observe(state)
    writes = []
    save, latest = db.save_calibration, db.latest_calibrations
    monkeypatch.setattr(db, "save_calibration", lambda *a: writes.append(a))
    monkeypatch.setattr(db, "latest_calibrations", lambda *a: pytest.fail("read again"))
    for _ in range(5):                                                 # a state arrives every second or so
        log.observe(state)
    restarted = CalibrationLog(db)          # a new log (AMPI restarted) sees the result it wrote before: no write
    monkeypatch.setattr(db, "latest_calibrations", latest)
    restarted.observe(state)
    assert writes == []
    monkeypatch.setattr(db, "save_calibration", save)
    assert len(db.calibrations("u1")) == 1


# --- through the hub, across a restart ---------------------------------------------------------------------------

def test_saved_values_survive_a_restart(tmp_path, monkeypatch):
    async def calibrate() -> list[dict]:
        hub = Hub(tmp_path)
        driver = add_demo(hub, "u1")
        head = driver.state.calibrations[0].targets[1]
        await hub.perform("d", "calibrate", {"kind": "flow_dynamics", "target": head["id"], "plate_clear": False})
        monkeypatch.setattr(demo_module, "CALIBRATION_S", 0.0)
        driver.refresh()
        driver.publish()                                               # as the demo's own loop does every second
        hub.db.close()
        return driver.state.calibration_saved

    async def restart() -> tuple[list[dict], dict]:
        hub = Hub(tmp_path)
        driver = add_demo(hub, "u1")                                   # a new driver knows no result
        driver.publish()
        assert driver.state.calibration_result is None
        hub.db.close()
        return driver.state.calibration_saved, driver.state.to_dict()

    saved = asyncio.run(calibrate())
    assert [(c["target_label"], c["value"]) for c in saved] == [("Head 2", "K 0.032")]
    assert saved[0]["filament"]["material"].startswith("PETG")       # the demo U1 has PETG in head 2
    again, sent = asyncio.run(restart())
    assert again == saved and sent["calibration_saved"] == saved


def test_the_route_lists_every_result(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        hub.db.save_calibration("u1", result(100.0, "extruder"))
        hub.db.save_calibration("u1", result(200.0, "extruder", ok=False, value=""))
        async with TestClient(TestServer(create_app(hub))) as client:
            rows = await (await client.get("/api/printers/u1/calibrations")).json()
            empty = await (await client.get("/api/printers/other/calibrations")).json()
        return rows, empty
    rows, empty = asyncio.run(scenario())
    assert [(r["at"], r["ok"]) for r in rows] == [(200.0, False), (100.0, True)] and empty == []


# --- the AI watcher's report -------------------------------------------------------------------------------------

def test_what_the_report_gets():
    now = time.time()
    saved = [{**result(now - 3600, "extruder1"), "filament": {"material": "PLA Silk", "vendor": "Snapmaker", "spool": ""}},
             {**result(now - 10 * 86400, "extruder"), "filament": {"material": "PLA", "spool": "Basic Black"}},
             {**result(now - 2 * 86400, "extruder"), "kind": "bed_mesh", "label": "Bed mesh", "target_label": "",
              "value": "0.12 mm", "filament": None, "applied": False}]
    assert for_report(saved, now) == [
        {"routine": "Flow dynamics", "target": "Head 2", "value": "K 0.027", "days_ago": 0,
         "measured_with": "Snapmaker PLA Silk", "kept_on_printer": True},
        {"routine": "Flow dynamics", "target": "Head 1", "value": "K 0.027", "days_ago": 10,
         "measured_with": "Basic Black", "kept_on_printer": True},
        {"routine": "Bed mesh", "target": "", "value": "0.12 mm", "days_ago": 2, "measured_with": None,
         "kept_on_printer": False}]
    assert len(for_report(saved * 5, now)) == 8
