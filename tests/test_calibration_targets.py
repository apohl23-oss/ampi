"""Several targets at once and a build plate for a calibration run (ADR 0004, 23 Dec 2026)."""

import asyncio
import json
import sqlite3

import pytest

from ampi import i18n
from ampi.calibrations import CalibrationLog
from ampi.db import Database
from ampi.hub import Hub
from ampi.model import Calibration, Filament, Heater, PrinterState
from ampi.printers import PrinterError, demo as demo_module
from ampi.printers.base import build_plates, calibration_plate, calibration_rows_value, check_calibration, plate_label
from tests.test_server import FakeDriver
from tests.test_calibration_core import add_demo

TARGETS = [{"id": "1-1", "label": "AMS 1·1"}, {"id": "1-2", "label": "AMS 1·2"}, {"id": "1-3", "label": "AMS 1·3"}]


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


def state(cal: Calibration) -> PrinterState:
    s = PrinterState("x1", "X1C", "bambu", online=True, status="standby")
    s.calibrations = [cal]
    return s


def multi_cal(**kw):
    return Calibration("flow_dynamics", "Flow dynamics (pressure advance)", list(TARGETS), multi=True,
                       clear_plate=True, **kw)


# --- multi targets -------------------------------------------------------------------------------------------------

def test_multi_accepts_a_list_and_a_comma_string_in_target_order():
    s = state(multi_cal())
    cal, chosen = check_calibration(s, "flow_dynamics", ["1-3", "1-1"], True)
    assert [c["id"] for c in chosen] == ["1-1", "1-3"]
    cal, chosen = check_calibration(s, "flow_dynamics", "1-3,1-1", True)
    assert [c["id"] for c in chosen] == ["1-1", "1-3"]
    cal, chosen = check_calibration(s, "flow_dynamics", "1-2", True)
    assert [c["id"] for c in chosen] == ["1-2"]


@pytest.mark.parametrize("target,words", [
    (None, "at least one"), ("", "at least one"), ([], "at least one"), (",", "at least one"),
    (["1-1", "1-1"], "only once"), ("1-1,1-1", "only once"), (["1-9"], "one or more"), ("1-9", "one or more"),
])
def test_multi_refuses_none_duplicates_and_unknown_ids(target, words):
    with pytest.raises(PrinterError, match=words):
        check_calibration(state(multi_cal()), "flow_dynamics", target, True)


def test_a_multi_routine_without_targets_cannot_start():
    for target in (None, "", "1-1"):
        with pytest.raises(PrinterError, match="no target right now"):
            check_calibration(state(Calibration("flow_dynamics", "Flow dynamics", [], multi=True)), "flow_dynamics",
                              target, True)


def test_the_value_of_several_rows_names_each_target_and_failed_ones():
    rows = [{"target": "1-1", "target_label": "AMS 1·1", "ok": True, "value": "K 0.020"},
            {"target": "1-2", "target_label": "AMS 1·2", "ok": False, "value": "", "text": "no result"}]
    assert calibration_rows_value(rows) == "AMS 1·1: K 0.020 · AMS 1·2: failed"


def test_a_single_target_routine_refuses_a_list_and_a_comma_string():
    cal = Calibration("flow_dynamics", "Flow dynamics", list(TARGETS))
    for target in (["1-1"], "1-1,1-2"):
        with pytest.raises(PrinterError, match="choose one of"):
            check_calibration(state(cal), "flow_dynamics", target, False)
    _cal, chosen = check_calibration(state(cal), "flow_dynamics", "1-1", False)
    assert chosen == TARGETS[0]


# --- build plate -----------------------------------------------------------------------------------------------------

def test_plate_explicit_default_unknown_and_none_possible():
    cal = multi_cal(plates=build_plates(), plate_default="textured_pei")
    assert calibration_plate(cal, "cool") == "cool"
    assert calibration_plate(cal, "") == "textured_pei"
    assert calibration_plate(cal, None) == "textured_pei"
    with pytest.raises(PrinterError, match="Unknown build plate"):
        calibration_plate(cal, "wood")
    with pytest.raises(PrinterError, match="Textured PEI Plate"):
        calibration_plate(cal, "wood")
    no_default = multi_cal(plates=build_plates())
    with pytest.raises(PrinterError, match="Choose a build plate:.*Textured PEI Plate"):
        calibration_plate(no_default, "")
    # through check_calibration too
    check_calibration(state(cal), "flow_dynamics", ["1-1"], True, plate="engineering")
    check_calibration(state(cal), "flow_dynamics", ["1-1"], True)
    with pytest.raises(PrinterError, match="Unknown build plate"):
        check_calibration(state(cal), "flow_dynamics", ["1-1"], True, plate="wood")
    with pytest.raises(PrinterError, match="Choose a build plate"):
        check_calibration(state(no_default), "flow_dynamics", ["1-1"], True)


def test_build_plates_and_labels():
    assert [p["id"] for p in build_plates()] == ["textured_pei", "cool", "engineering", "high_temp", "supertack"]
    assert plate_label("supertack") == "Cool Plate (SuperTack)"
    assert plate_label("textured_pei") == "Textured PEI Plate"


# --- hub describe / perform -------------------------------------------------------------------------------------------

class RecordingDriver(FakeDriver):
    async def calibrate(self, kind, target, **kwargs):
        self.calls.append((kind, target, kwargs))


class OldDriver(FakeDriver):
    async def calibrate(self, kind, target):  # no plate parameter, as before
        self.calls = [(kind, target)]


def add_recording(hub, driver, cals, pid="x1"):
    driver.state.online, driver.state.status, driver.state.name = True, "standby", "X1C"
    driver.state.heaters = [Heater("nozzle", "Nozzle", "nozzle")]
    driver.state.calibrations = cals
    hub.drivers[pid], hub.states[pid] = driver, driver.state
    return driver


def test_hub_describes_multi_with_plate_and_keeping_rows(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        cal = multi_cal(plates=build_plates(), plate_default="textured_pei")
        driver = add_recording(hub, RecordingDriver({"id": "x1", "name": "X1C"}, hub._on_state), [cal])
        text = await hub.describe("x1", "calibrate", {"kind": "flow_dynamics", "target": "1-1,1-3",
                                                      "plate_clear": True, "plate": "textured_pei"})
        assert text == ("X1C: calibrate Flow dynamics (pressure advance) – AMS 1·1, AMS 1·3 on Textured PEI Plate "
                        "(heats, moves, uses the build plate)"), text
        driver.state.calibration_result = {
            "kind": "flow_dynamics", "label": "Flow dynamics (pressure advance)", "target": "1-1,1-2,1-3",
            "target_label": "AMS 1·1, AMS 1·2, AMS 1·3", "at": 100.0, "ok": True, "value": "x", "text": "",
            "applyable": True, "applied": False,
            "rows": [{"target": t, "target_label": f"AMS {t}", "ok": True, "value": "K 0.020", "text": ""}
                     for t in ("1-1", "1-2", "1-3")]}
        assert await hub.describe("x1", "apply_calibration", {}) == \
            "X1C: keep 3 results (Flow dynamics (pressure advance))"
        # only the rows that measured something are kept, and one of them is named with its slot
        rows = driver.state.calibration_result["rows"]
        rows[2].update(ok=False, value="", text="no result for this slot")
        assert await hub.describe("x1", "apply_calibration", {}) == \
            "X1C: keep 2 results (Flow dynamics (pressure advance))"
        rows[1].update(ok=False, value="", text="no result for this slot")
        assert await hub.describe("x1", "apply_calibration", {}) == \
            "X1C: keep K 0.020 (Flow dynamics (pressure advance) – AMS 1-1)"
    asyncio.run(scenario())


def test_perform_passes_plate_only_for_routines_with_plates(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        cal = multi_cal(plates=build_plates(), plate_default="textured_pei")
        driver = add_recording(hub, RecordingDriver({"id": "x1", "name": "X1C"}, hub._on_state), [cal])
        await hub.perform("x1", "calibrate", {"kind": "flow_dynamics", "target": ["1-1", "1-3"],
                                              "plate_clear": True, "plate": "cool"})
        assert driver.calls == [("flow_dynamics", "1-1,1-3", {"plate": "cool"})]

        plain = Calibration("flow_dynamics", "Flow dynamics", list(TARGETS), clear_plate=True)
        old = add_recording(hub, OldDriver({"id": "x1", "name": "X1C"}, hub._on_state), [plain])
        await hub.perform("x1", "calibrate", {"kind": "flow_dynamics", "target": "1-2", "plate_clear": True})
        assert old.calls == [("flow_dynamics", "1-2")]
    asyncio.run(scenario())


# --- calibration log with rows ----------------------------------------------------------------------------------------

def row_result(at=1000.0, applied=False):
    return {"kind": "flow_dynamics", "label": "Flow dynamics (pressure advance)", "target": "1-1,1-2",
            "target_label": "AMS 1·1, AMS 1·2", "at": at, "ok": True,
            "value": "AMS 1·1: K 0.020 · AMS 1·2: K 0.023", "text": "", "applyable": True, "applied": applied,
            "plate": "textured_pei", "plate_label": "Textured PEI Plate",
            "rows": [{"target": "1-1", "target_label": "AMS 1·1", "ok": True, "value": "K 0.020", "text": ""},
                     {"target": "1-2", "target_label": "AMS 1·2", "ok": True, "value": "K 0.023", "text": ""}]}


def bambu_state():
    s = PrinterState("x1", "X1C", "bambu", online=True, status="standby")
    s.heaters = [Heater("nozzle", "Nozzle", "nozzle")]
    s.filaments = [Filament("1-1", "AMS 1·1", "PLA", "#ffffff", loaded=True),
                   Filament("1-2", "AMS 1·2", "PETG", "#111111")]
    return s


def test_log_writes_one_record_per_row_with_the_slots_filament_and_updates_applied(tmp_path):
    db = Database(tmp_path / "ampi.db")
    log = CalibrationLog(db)
    s = bambu_state()
    s.calibration_result = row_result()
    saved = log.observe(s)
    assert sorted(c["target"] for c in saved) == ["1-1", "1-2"]
    records = db.calibrations("x1")
    assert sorted(c["target"] for c in records) == ["1-1", "1-2"]
    rows = {c["target"]: c for c in records}
    assert rows["1-2"]["filament"]["material"] == "PETG"     # its own slot, not 1-1, the one loaded
    assert rows["1-1"]["filament"]["material"] == "PLA"
    assert rows["1-2"]["plate"] == "textured_pei" and rows["1-2"]["plate_label"] == "Textured PEI Plate"
    assert rows["1-1"]["value"] == "K 0.020" and rows["1-2"]["value"] == "K 0.023"
    s.calibration_result = row_result(applied=True)
    log.observe(s)
    records = db.calibrations("x1")
    assert len(records) == 2 and all(c["applied"] for c in records)


def test_a_result_without_target_at_the_same_time_never_takes_over_a_row(tmp_path):
    db = Database(tmp_path / "ampi.db")
    log = CalibrationLog(db)
    s = bambu_state()
    s.calibration_result = row_result()
    log.observe(s)
    s.calibration_result = {"kind": "bed_mesh", "label": "Bed mesh", "target": "", "target_label": "", "at": 1000.0,
                            "ok": True, "value": "done", "text": "", "applyable": False, "applied": True}
    log.observe(s)
    records = {c["target"]: c for c in db.calibrations("x1")}
    assert sorted(records) == ["", "1-1", "1-2"]
    assert records["1-1"]["kind"] == "flow_dynamics" and records["1-1"]["value"] == "K 0.020"
    assert records[""]["kind"] == "bed_mesh"
    assert db.calibration("x1", 1000.0) == records[""]


def test_a_single_target_result_keeps_its_plate(tmp_path):
    db = Database(tmp_path / "ampi.db")
    log = CalibrationLog(db)
    s = bambu_state()
    s.calibration_result = {"kind": "flow_dynamics", "label": "Flow dynamics", "target": "1-2",
                            "target_label": "AMS 1·2", "at": 500.0, "ok": True, "value": "K 0.030", "text": "",
                            "applyable": True, "applied": False, "plate": "cool", "plate_label": "Cool Plate"}
    saved = log.observe(s)
    assert [(c["target"], c["plate"], c["plate_label"]) for c in saved] == [("1-2", "cool", "Cool Plate")]


# --- database migration ------------------------------------------------------------------------------------------------

def test_an_old_database_keeps_its_rows_and_saves_per_target(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE calibrations (id INTEGER PRIMARY KEY, printer_id TEXT NOT NULL, at REAL NOT NULL,
            kind TEXT, target TEXT, ok INTEGER, data TEXT NOT NULL);
        CREATE UNIQUE INDEX calibrations_result ON calibrations (printer_id, at);
    """)
    record = {"at": 100.0, "kind": "flow_dynamics", "label": "Flow dynamics", "target": "1-1",
              "target_label": "AMS 1·1", "ok": True, "value": "K 0.020", "text": "", "applyable": False,
              "applied": True, "filament": None}
    conn.execute("INSERT INTO calibrations (printer_id, at, kind, target, ok, data) VALUES (?, ?, ?, ?, ?, ?)",
                 ("x1", 100.0, "flow_dynamics", None, 1, json.dumps(record)))
    conn.commit()
    conn.close()

    db = Database(path)
    # the old row survives and gets the target its record names, in the column too
    assert db.conn.execute("SELECT target FROM calibrations").fetchall() == [("1-1",)]
    assert [r[2] for r in db.conn.execute("PRAGMA index_info(calibrations_result)")] == ["printer_id", "at", "target"]
    assert db.calibration("x1", 100.0, "1-1")["value"] == "K 0.020"
    db.save_calibration("x1", {**record, "target": "1-2", "value": "K 0.023"})
    db.save_calibration("x1", {**record, "target": "1-1", "value": "K 0.021", "applied": False})   # replaces it
    assert sorted((c["target"], c["value"]) for c in db.calibrations("x1")) == [("1-1", "K 0.021"), ("1-2", "K 0.023")]
    assert sorted(c["target"] for c in db.latest_calibrations("x1")) == ["1-1", "1-2"]
    db.close()
    db = Database(path)                     # opened again: nothing changes any more
    assert len(db.calibrations("x1")) == 2
    db.close()


# --- demo end to end through the hub ------------------------------------------------------------------------------------

def test_the_demo_x1_calibrates_two_slots_on_a_plate_and_keeps_both(tmp_path, monkeypatch):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_demo(hub, "x1")
        cal = driver.state.calibrations[0]
        assert cal.multi and cal.plate_default == "textured_pei" and cal.plates == build_plates()
        ids = [t["id"] for t in cal.targets[:2]]
        params = {"kind": "flow_dynamics", "target": ",".join(ids), "plate_clear": True, "plate": "cool"}
        text = await hub.describe("d", "calibrate", params)
        assert "Cool Plate" in text and cal.targets[0]["label"] in text
        await hub.perform("d", "calibrate", params)
        monkeypatch.setattr(demo_module, "CALIBRATION_S", 0.0)
        driver.refresh()
        result = driver.state.calibration_result
        assert [r["target"] for r in result["rows"]] == ids
        assert [r["value"] for r in result["rows"]] == ["K 0.020", "K 0.023"]
        assert result["target"] == ",".join(ids) and result["plate"] == "cool"
        assert result["ok"] and result["applyable"] and not result["applied"]
        driver.publish()
        await hub.perform("d", "apply_calibration", {})
        assert driver.state.calibration_result["applied"] is True
        hub.db.close()
        return ids, driver.state.calibration_saved

    ids, saved = asyncio.run(scenario())
    assert sorted(c["target"] for c in saved) == sorted(ids)
    assert all(c["plate"] == "cool" and c["applied"] for c in saved)


def test_a_demo_bambu_printer_without_filament_offers_no_calibration(tmp_path):
    hub = Hub(tmp_path)
    driver = add_demo(hub, "x1")
    driver.state.filaments = []
    assert driver._calibrations() == []
