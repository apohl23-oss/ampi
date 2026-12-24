"""Automatic flow dynamics calibration of Bambu Lab printers (ADR 0004, part 2): offer, extrusion_cali, the run shown
as busy (not a print), extrusion_cali_get_result, the result rows and extrusion_cali_set."""

import asyncio
import copy
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from ampi import i18n
from ampi.hub import Hub
from ampi.printers import PrinterError, bambu, bambu_cali
from ampi.printers.bambu import BambuPrinter

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "printers" / "bambu-x1c-ams.json").read_text(encoding="utf-8"))
X1 = {"gcode_state": "IDLE", "nozzle_temper": 25, "bed_temper": 24, "nozzle_diameter": "0.6", "fun": "20011830F9CFF",
      "nozzle_type": "HX01", "print_error": 0, "stg_cur": -1, "gcode_file": "", "subtask_name": "",
      "ams": {"tray_now": "255", "ams": [{"id": "0", "tray": [
          {"id": "0", "tray_type": "PETG", "tray_info_idx": "GFG99", "tray_color": "FFFFFFFF"},
          {"id": "1", "tray_type": "PETG", "tray_info_idx": "GFG99", "tray_color": "FFFFFFFF"},
          {"id": "2", "tray_type": "PLA", "tray_info_idx": "GFA01", "tray_sub_brands": "PLA Matte",
           "tray_color": "000000FF"},
          {"id": "3", "tray_type": "PLA", "tray_info_idx": "GFA01", "tray_color": "000000FF"},
      ]}]}, "device": {"nozzle": {"info": [{"id": 0, "type": "HX01", "diameter": 0.6}]}}}
A1MINI = {"gcode_state": "IDLE", "nozzle_temper": 25, "bed_temper": 24, "nozzle_diameter": "0.4",
          "nozzle_type": "stainless_steel",
          "ams": {"tray_now": "255", "ams": [{"id": "0", "tray": [
              {"id": "0", "tray_type": "PLA", "tray_color": "00AE42FF"},
              {"id": "1", "tray_type": "", "tray_color": "00000000"},
          ]}]}, "vt_tray": {"id": "254", "tray_type": "TPU", "tray_color": "FF6910FF"}}
RUNNING = "/usr/etc/print/auto_filament_cali.gcode"


def printer(report=X1, control=True, model="x1", name="X1C", lists=True) -> tuple[BambuPrinter, list[dict]]:
    """A Bambu printer whose messages go to `sent`. With `lists` it answers the list read and the assignments after a
    keep as a printer that keeps every extrusion_cali_set: one entry per kept filament, every assignment accepted."""
    p = BambuPrinter({"id": "x1", "name": name, "serial": "S", "model": model, "control": control,
                      "host": "192.168.1.50", "access_code": "12345678"}, lambda s: None)
    sent: list[dict] = []

    def publish(topic, data):
        message = json.loads(data)
        sent.append(message)
        if lists:
            answer_lists(p, sent, message.get("print") or {})
        return SimpleNamespace(rc=0)
    p._client = SimpleNamespace(publish=publish)
    p._connected = True
    p._apply({"print": copy.deepcopy(report)})
    return p, sent


def kept_list(sent: list[dict]) -> list[dict]:
    """The printer's list after the keeps in `sent`: one entry per kept filament, cali_idx from 100."""
    kept = [f for m in sent if m["print"].get("command") == "extrusion_cali_set" for f in m["print"]["filaments"]]
    return [{"filament_id": f["filament_id"], "setting_id": f["setting_id"], "name": f["name"], "k_value": f["k_value"],
             "n_coef": f["n_coef"], "cali_idx": 100 + i, "is_history_setting": False} for i, f in enumerate(kept)]


def answer_lists(p: BambuPrinter, sent: list[dict], cmd: dict):
    command = cmd.get("command")
    if command == "extrusion_cali_get":
        reply = {"command": command, "sequence_id": cmd["sequence_id"], "filament_id": "",
                 "nozzle_diameter": cmd["nozzle_diameter"], "filaments": kept_list(sent), "result": "success"}
    elif command == "extrusion_cali_sel":
        reply = {**cmd, "result": "success", "reason": "success"}
    else:
        return
    asyncio.get_running_loop().call_soon(p._apply, {"print": reply})


def x1_report(**changes) -> dict:
    report = copy.deepcopy(X1)
    report.update(changes)
    return report


def a1mini_report(**changes) -> dict:
    report = copy.deepcopy(A1MINI)
    report.update(changes)
    return report


def tray(slot: int, material: str = "PLA", profile: str = "") -> dict:
    t = {"id": str(slot), "tray_type": material, "tray_color": "FFFFFFFF"}
    if profile:
        t["tray_info_idx"] = profile
    return t


def with_trays(unit0: list[dict], report=X1) -> dict:
    r = copy.deepcopy(report)
    r["ams"] = {"tray_now": "255", "ams": [{"id": "0", "tray": unit0}]}
    r.pop("vt_tray", None)
    return r


async def started(p: BambuPrinter, sent: list[dict], target: str = "1-3,1-1", plate: str = "textured_pei"):
    sent.clear()
    run = asyncio.create_task(p.calibrate("flow_dynamics", target, plate=plate))
    await asyncio.sleep(0)
    cmd = sent[-1]["print"]
    p._apply({"print": {"command": "extrusion_cali", "sequence_id": cmd["sequence_id"], "result": "success"}})
    await run
    sent.clear()
    return cmd


def run_report(p: BambuPrinter, state: str = "RUNNING", **changes):
    p._apply({"print": {"gcode_file": RUNNING, "gcode_state": state, "subtask_name": "auto_filament_cali",
                        "mc_percent": 40, "layer_num": 2, "total_layer_num": 5, **changes}})


def finish(p: BambuPrinter, state: str = "FINISH", **changes):
    p._apply({"print": {"gcode_state": state, "gcode_file": RUNNING, "print_error": 0, **changes}})


def result_reply(p: BambuPrinter, filaments: list[dict], sequence_id: str = "999", **extra):
    p._apply({"print": {"command": "extrusion_cali_get_result", "sequence_id": sequence_id, "result": "success",
                        "filaments": filaments, **extra}})


def row(tray_id: int, k, confidence: int = 0, name: str = "") -> dict:
    return {"tray_id": tray_id, "ams_id": 0 if tray_id < 255 else 255, "slot_id": tray_id % 4, "extruder_id": 0,
            "cali_idx": 6 + tray_id % 4, "nozzle_id": "HS00-0.6", "nozzle_diameter": "0.6", "filament_id": "GFA01",
            "setting_id": "GFSL99", "name": name, "k_value": k, "n_coef": "1.4", "confidence": confidence}


def en(fn):
    """Runs fn (every test of this file already runs in English through the autouse fixture `english`)."""
    async def run():
        return await fn() if asyncio.iscoroutinefunction(fn) else fn()
    return asyncio.run(run())


@pytest.fixture(autouse=True)
def english(monkeypatch):
    """The expected texts of this file are the English source strings (conftest pins German)."""
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


def freeze(monkeypatch, clock: list[float]) -> None:
    """Patches the driver's clock (bambu.time.time) to the list's value: the driver schedules from it."""
    monkeypatch.setattr(bambu, "time", _Clock(clock))


class _Clock:
    def __init__(self, clock: list[float]):
        self.clock = clock

    def __getattr__(self, name):
        return getattr(time, name)

    def time(self):
        return self.clock[0]


def commands(sent: list[dict], name: str) -> list[dict]:
    return [m["print"] for m in sent if m["print"].get("command") == name]


# --- offer -----------------------------------------------------------------------------------------------------------------

def test_x1c_offers_the_trays_with_known_profiles():
    p, _ = printer(FIXTURE["report"])
    cal = p.state.calibrations[0]
    assert [t["id"] for t in cal.targets] == ["1-1", "1-2", "1-3", "1-4"]
    assert [t["label"] for t in cal.targets] == ["AMS 1 · 1 · PETG", "AMS 1 · 2 · PETG", "AMS 1 · 3 · PLA",
                                                 "AMS 1 · 4 · PLA"]
    assert (cal.kind, cal.multi, cal.needs_apply, cal.clear_plate, cal.minutes) == ("flow_dynamics", True, True,
                                                                                     True, None)
    assert cal.plate_default == "textured_pei"
    assert [x["id"] for x in cal.plates] == ["textured_pei", "cool", "engineering", "high_temp", "supertack"]
    assert "short test line" in cal.note and "separate runs" in cal.note


def test_the_note_and_row_texts_are_translated():
    """In German the note and the row texts come from the catalog; the English texts are the source strings."""
    assert i18n.get_language() == "en"
    p, _ = printer(FIXTURE["report"])
    assert p.state.calibrations[0].note.startswith("Prints a short test line")
    try:
        i18n.set_language("de")
        cal = printer(FIXTURE["report"])[0].state.calibrations[0]
        assert "getrennten Läufen" in cal.note and "Testlinie" in cal.note
    finally:
        i18n.set_language("en")


@pytest.mark.parametrize("report", [x1_report(fun=""), {k: v for k, v in X1.items() if k != "fun"},
                                    x1_report(fun="20011830F9C7F"), x1_report(fun="200100000000")])   # no bit 7 / bit 40
def test_x1_without_bit_7_or_with_bit_40_is_not_offered(report):
    p, _ = printer(report)
    cal = p.state.calibrations
    assert len(cal) == 1 and not cal[0].available and cal[0].targets == [] and cal[0].note
    assert not any(c.available for c in cal)


def test_x1_with_bit_7_and_bit_40_uses_the_newer_path_that_is_not_built():
    cal = printer(x1_report(fun="20111830F9CFF"))[0].state.calibrations       # bits 7 and 40
    assert len(cal) == 1 and not cal[0].available
    assert cal[0].note == "this firmware uses a newer calibration path that AMPI does not support yet"


def test_a1_mini_is_offered_by_model_and_not_on_other_models():
    p, _ = printer(a1mini_report(), model="a1mini", name="A1 mini")
    cal = p.state.calibrations[0]
    assert [t["id"] for t in cal.targets] == ["1-1", "ext"] and cal.available and cal.multi
    for model in ("p1", "a1", "p2", "h2", "h3"):
        assert printer(x1_report(), model=model)[0].state.calibrations == [], model
        assert printer(a1mini_report(), model=model)[0].state.calibrations == [], model
    # a `fun` with bit 40 on an A1 mini: not offered (listed unavailable with a note, no targets)
    cal = printer(a1mini_report(fun=hex((1 << 40) | (1 << 7))[2:]), model="a1mini")[0].state.calibrations
    assert len(cal) == 1 and not cal[0].available and cal[0].targets == []
    # A1 mini with `fun` bit 7 but no bit 40: offered by model (a1mini reports have no fun; bit 40 is what counts)
    cal = printer(a1mini_report(fun="200100000080"), model="a1mini")[0].state.calibrations
    assert cal and cal[0].available
    # X1 without any flow type (no device nozzle, no print.nozzle_type): listed unavailable, the nozzle first
    cal = printer(x1_report(nozzle_type="", device={}))[0].state.calibrations
    assert len(cal) == 1 and not cal[0].available and cal[0].targets == []
    assert "flow type of the nozzle" in cal[0].note


def test_nozzle_diameter_and_flow_type_rule_the_offer():
    p, _ = printer(x1_report(nozzle_diameter="0.2"))
    cal = p.state.calibrations[0]
    assert not cal.available and cal.targets == []
    assert cal.note == "a 0.2 mm nozzle has no automatic flow dynamics calibration"
    assert not printer(x1_report(nozzle_diameter="0.5"))[0].state.calibrations[0].available
    assert printer(x1_report(nozzle_diameter=""))[0].state.calibrations[0].note == "the nozzle diameter is not known"
    p, _ = printer(x1_report(device={"nozzle": {"info": [{"id": 0, "type": "HU01"}]}}))
    assert not p.state.calibrations[0].available
    assert "flow type of the nozzle" in p.state.calibrations[0].note
    assert not printer(x1_report(nozzle_type="unknown", device={}))[0].state.calibrations[0].available
    # the 4-character types: U/T/B (TPU high flow, TPU 285, E3D) are unknown flow too
    for other in ("HU01", "HT01", "HB01"):
        assert bambu_cali.flow_type(x1_report(nozzle_type=other, device={})) is None, other
        assert not printer(x1_report(nozzle_type=other, device={}))[0].state.calibrations[0].available, other
    # high flow: flow type and nozzle_id ("HH00-0.6"); old material names mean standard flow
    report = x1_report(device={"nozzle": {"info": [{"id": 0, "type": "HH01"}]}})
    assert bambu_cali.flow_type(report) == "H" and bambu_cali.nozzle_id("H", "0.6") == "HH00-0.6"
    assert bambu_cali.flow_type(x1_report(nozzle_type="hardened_steel")) == "S"
    assert bambu_cali.flow_type(x1_report(nozzle_type="stainless_steel")) == "S"
    assert bambu_cali.flow_type(x1_report(nozzle_type="HX01")) == "S"
    # device.nozzle.info wins over print.nozzle_type
    assert bambu_cali.flow_type(x1_report(nozzle_type="HX01", device={"nozzle": {"info": [{"type": "HE01"}]}})) == "H"


def test_cloud_mode_busy_and_no_filament():
    assert printer(X1, control=False)[0].state.calibrations == []
    for gcode_state in ("RUNNING", "PAUSE", "PREPARE", "SLICING"):
        assert printer(x1_report(gcode_state=gcode_state))[0].state.calibrations == [], gcode_state
    cal = printer(with_trays([{"id": "0", "tray_type": "", "tray_color": "00000000"}]))[0].state.calibrations[0]
    assert not cal.available and cal.targets == []
    assert cal.note == "no slot has a filament with a known profile"


def test_only_known_profiles_and_never_tpu_from_ams_or_ams_ht():
    report = with_trays([tray(0, "TPU", "GFU99"), tray(1, "TPU", "GFU03"), tray(2, "PLA", "GFU04"),
                         tray(3, "PEEK", "GXX99")])
    report["ams"]["ams"].append({"id": "128", "tray": [tray(0, "PLA", "GFL99")]})          # AMS HT
    assert not printer(report)[0].state.calibrations[0].available
    report = with_trays([tray(0, "PLA", "GFL99"), tray(1, "TPU", "GFU99"), tray(2, "ASA", "GFB98")])
    report["ams"]["ams"].append({"id": "128", "tray": [tray(0, "PLA", "GFL99")]})
    assert [t["id"] for t in printer(report)[0].state.calibrations[0].targets] == ["1-1", "1-3"]
    report = with_trays([tray(0, "ABS", "GFB99"), tray(1, "PLA", "GFL99")], report=A1MINI)
    p, _ = printer(report, model="a1mini", name="A1 mini")
    assert [t["id"] for t in p.state.calibrations[0].targets] == ["1-2"]
    # the external spool: TPU 90A/85A (GFU03, GFU04) is never a target, even with another tray_type
    for material in ("TPU", "PLA", ""):
        for profile in ("GFU03", "GFU04"):
            report = with_trays([tray(0, "PLA", "GFL99"), tray(1, "PLA", "GFL99")])
            report["vt_tray"] = {"id": "254", "tray_type": material, "tray_info_idx": profile}
            assert [t["id"] for t in printer(report)[0].state.calibrations[0].targets] == ["1-1", "1-2"], \
                (material, profile)
    # TPU (GFU99) on the external spool is a target; in an AMS tray never
    report = with_trays([tray(0, "PLA", "GFL99"), tray(1, "PLA", "GFL99")])
    report["vt_tray"] = {"id": "254", "tray_type": "TPU", "tray_info_idx": "GFU99"}
    assert [t["id"] for t in printer(report)[0].state.calibrations[0].targets] == ["1-1", "1-2", "ext"]
    report = with_trays([tray(0, "PLA", "GFL99"), tray(1, "PLA", "GFL99"), tray(2, "TPU", "GFU99")])
    assert [t["id"] for t in printer(report)[0].state.calibrations[0].targets] == ["1-1", "1-2"]
    # an empty external spool (id 254, no filament) is no target
    report = with_trays([tray(0, "PLA", "GFL99"), tray(1, "PLA", "GFL99")])
    report["vt_tray"] = {"id": "254", "tray_type": ""}
    assert [t["id"] for t in printer(report)[0].state.calibrations[0].targets] == ["1-1", "1-2"]
    # an unknown tray_type without tray_info_idx is no target; an unknown tray_type with a known tray_info_idx
    # gets the row of that id (profile row by tray_info_idx first)
    assert printer(with_trays([tray(0, "PEEK")]))[0].state.calibrations[0].targets == []
    report = with_trays([tray(0, "Unknown", "GFL99")])
    cal = printer(report)[0].state.calibrations[0]
    assert [t["id"] for t in cal.targets] == ["1-1"] and cal.targets[0]["label"] == "AMS 1 · 1 · Unknown"
    # SLOT_TYPES fallback: PLA without tray_info_idx takes GFL99
    cal = printer(with_trays([tray(0, "PLA")]))[0].state.calibrations[0]
    assert [t["id"] for t in cal.targets] == ["1-1"]


# --- start -----------------------------------------------------------------------------------------------------------------

def test_extrusion_cali_exact_message_for_two_x1c_trays():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        return await started(p, sent, "1-3,1-1")
    cmd = asyncio.run(scenario())
    assert set(cmd) == {"sequence_id", "command", "nozzle_diameter", "mode", "filaments"}
    assert cmd["command"] == "extrusion_cali" and isinstance(cmd["sequence_id"], str)
    assert cmd["nozzle_diameter"] == "0.6" and cmd["mode"] == 0 and type(cmd["mode"]) is int
    assert cmd["filaments"] == [
        {"tray_id": 0, "ams_id": 0, "slot_id": 0, "extruder_id": 0, "bed_temp": 70, "nozzle_temp": 255,
         "filament_id": "GFG99", "setting_id": "GFSG99", "nozzle_id": "HS00-0.6", "nozzle_diameter": "0.6",
         "max_volumetric_speed": "12.000000"},
        {"tray_id": 2, "ams_id": 0, "slot_id": 2, "extruder_id": 0, "bed_temp": 55, "nozzle_temp": 220,
         "filament_id": "GFA01", "setting_id": "GFSL99", "nozzle_id": "HS00-0.6", "nozzle_diameter": "0.6",
         "max_volumetric_speed": "12.000000"},
    ]
    for f in cmd["filaments"]:
        for k in ("tray_id", "ams_id", "slot_id", "extruder_id", "bed_temp", "nozzle_temp"):
            assert type(f[k]) is int, k
        for k in ("filament_id", "setting_id", "nozzle_id", "nozzle_diameter", "max_volumetric_speed"):
            assert type(f[k]) is str, k


def test_external_spool_on_the_a1_mini():
    async def scenario():
        p, sent = printer(A1MINI, model="a1mini", name="A1 mini")
        return await started(p, sent, "ext", "textured_pei")
    cmd = asyncio.run(scenario())
    assert cmd["nozzle_diameter"] == "0.4" and cmd["mode"] == 0
    assert cmd["filaments"] == [{"tray_id": 255, "ams_id": 255, "slot_id": 0, "extruder_id": 0, "bed_temp": 30,
                                 "nozzle_temp": 240, "filament_id": "GFU99", "setting_id": "GFSU99_00",
                                 "nozzle_id": "HS00-0.4", "nozzle_diameter": "0.4",
                                 "max_volumetric_speed": "3.200000"}]


def test_start_refusals():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        errors = []
        # PETG may go on the SuperTack plate (70 °C in Bambu's profile): ABS there is test_suppertack_refused_…
        for target, plate in (("1-1", "cool"), ("1-9", "textured_pei"), ("1-3,1-3", "textured_pei"),
                              ("", "textured_pei"), ("1-3", "wood")):
            with pytest.raises(PrinterError) as info:
                await p.calibrate("flow_dynamics", target, plate=plate)
            errors.append(str(info.value))
        with pytest.raises(PrinterError) as info:
            await p.calibrate("flow_ratio", "1-3", plate="textured_pei")
        errors.append(str(info.value))
        p._apply({"print": {"gcode_state": "RUNNING"}})
        with pytest.raises(PrinterError) as info:
            await p.calibrate("flow_dynamics", "1-3", plate="textured_pei")
        busy = str(info.value)
        p._apply({"print": {"gcode_state": "IDLE"}})
        p._connected = False
        with pytest.raises(PrinterError) as info:
            await p.calibrate("flow_dynamics", "1-3", plate="textured_pei")
        offline = str(info.value)
        p._connected = True
        # not offered at all (cloud mode / a P1): no such calibration
        q, _ = printer(FIXTURE["report"], control=False)
        with pytest.raises(PrinterError) as info:
            await q.calibrate("flow_dynamics", "1-3", plate="textured_pei")
        cloud = str(info.value)
        return errors, sent, busy, offline, cloud
    errors, sent, busy, offline, cloud = asyncio.run(scenario())
    assert "AMS 1 · 1 · PETG" in errors[0] and "Cool Plate" in errors[0]       # the filament and the plate
    assert errors[0] == ("X1C: the plate Cool Plate cannot be used with AMS 1 · 1 · PETG: no usable bed temperature "
                         "for it.")
    assert "AMS 1 · 3 · PLA" in errors[1] and errors[2] and errors[3] and "Unknown build plate: wood" in errors[4]
    assert errors[5] == "X1C offers no such calibration. Offered: Flow dynamics (pressure advance)"
    assert "calibration can only start while the printer is ready" in busy
    assert offline == "The printer is not connected."      # refused by the sending itself, nothing kept
    assert cloud == "X1C offers no such calibration. Offered: -"     # cloud mode: nothing offered
    assert sent == []


def test_suppertack_refused_for_abs_and_classes_not_mixed():
    async def scenario():
        report = with_trays([tray(0, "ABS", "GFB99"), tray(1, "ASA", "GFB98"), tray(2, "PLA", "GFL99")])
        p, sent = printer(report)
        with pytest.raises(PrinterError, match="Cool Plate \\(SuperTack\\).*ABS"):
            await p.calibrate("flow_dynamics", "1-1", plate="supertack")
        with pytest.raises(PrinterError, match="bed temperature"):
            await p.calibrate("flow_dynamics", "1-2", plate="cool")
        return sent
    assert asyncio.run(scenario()) == []


def test_abs_and_pla_in_one_run_are_refused():
    async def scenario():
        report = with_trays([tray(0, "ABS", "GFB99"), tray(1, "PLA", "GFL99")])
        p, sent = printer(report)
        with pytest.raises(PrinterError) as info:
            await p.calibrate("flow_dynamics", "1-1,1-2", plate="textured_pei")
        assert str(info.value) == ("AMS 1 · 1 · ABS and AMS 1 · 2 · PLA cannot be calibrated in one run: one needs a "
                                   "hot bed, the other a cool one. Calibrate them separately.")
        # PETG (not in a class) with PLA is fine
        report = with_trays([tray(0, "PETG", "GFG99"), tray(1, "PLA", "GFL99")])
        p, sent = printer(report)
        task = asyncio.create_task(p.calibrate("flow_dynamics", "1-1,1-2", plate="textured_pei"))
        await asyncio.sleep(0)
        cmd = sent[-1]["print"]
        p._apply({"print": {"command": "extrusion_cali", "sequence_id": cmd["sequence_id"], "result": "success"}})
        await task
        return [f["bed_temp"] for f in cmd["filaments"]]
    beds = asyncio.run(scenario())
    assert beds == [70, 55]                     # each filament carries its own bed temperature


def test_a_fail_reply_is_a_printer_error_and_no_reply_keeps_the_run(monkeypatch):
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        task = asyncio.create_task(p.calibrate("flow_dynamics", "1-3", plate="textured_pei"))
        await asyncio.sleep(0)
        cmd = sent[-1]["print"]
        p._apply({"print": {"command": "extrusion_cali", "sequence_id": cmd["sequence_id"], "result": "fail",
                            "reason": "busy"}})
        with pytest.raises(PrinterError, match="busy"):
            await task
        assert p.state.calibration is None and p.state.calibration_result is None
        monkeypatch.setattr(bambu, "START_ACK_S", 0.01)
        await p.calibrate("flow_dynamics", "1-3", plate="textured_pei")
        return p._cali_run, p.state.calibration_result
    run, result = asyncio.run(scenario())
    assert run is not None and run["target"] == "1-3" and run["plate"] == "textured_pei"
    assert result is None


# --- run, end, result --------------------------------------------------------------------------------------------------------

def test_a_calibration_run_is_busy_and_no_print(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        p, sent = printer(FIXTURE["report"])
        p.on_update = hub._on_state
        p._loop = asyncio.get_running_loop()
        hub.drivers["x1"], hub.states["x1"] = p, p.state
        await started(p, sent, "1-3")
        run_report(p)
        await asyncio.sleep(0.05)
        state = p.state
        assert state.status == "busy" and state.filename == "" and state.calibration is not None
        assert state.calibration["target"] == "1-3" and state.calibration["text"]
        assert state.calibrations == [] and state.elapsed_s is None and state.progress is None
        run_report(p, "PAUSE", stg_cur=8)
        assert state.calibration["text"] == "Calibrating the flow dynamics"
        p._apply({"print": {"gcode_state": "FAILED", "gcode_file": RUNNING, "print_error": 0}})
        assert state.status == "standby" and state.calibration is None        # a FAILED is no cancelled print
        # a run started at the screen, then the next report without it: clears at once, fetches nothing
        assert p.state.calibration_result["text"] == "The printer stopped the calibration."
        p._cali_result = None              # the driver keeps its last result: start from none
        run_report(p, "RUNNING")
        assert p.state.status == "busy" and p.state.calibration["target"] == ""
        p._apply({"print": {"gcode_state": "IDLE", "gcode_file": ""}})
        assert p.state.status == "standby" and p.state.calibration is None
        assert p.state.calibration_result is None and commands(sent, "extrusion_cali_get_result") == []
        events = [e["kind"] for e in hub.db.recent_events(50)]
        assert "print_started" not in events and "print_finished" not in events
        assert hub.db.count("jobs") == 0
        hub.db.close()
    asyncio.run(scenario())


def test_a_run_started_elsewhere_is_shown_without_target():
    p, _ = printer(FIXTURE["report"])
    run_report(p)
    assert p.state.status == "busy" and p.state.filename == ""
    assert p.state.calibration["target"] == "" and p.state.calibration["target_label"] == ""
    finish(p)
    assert p.state.status == "standby" and p.state.calibration is None and p.state.calibration_result is None


def test_finish_fetches_the_result_once_and_repeats_every_5_s(monkeypatch):
    clock = [1000.0]

    async def scenario():
        p, sent = printer(FIXTURE["report"])
        freeze(monkeypatch, clock)
        await started(p, sent, "1-3")
        run_report(p)
        finish(p)
        first = commands(sent, "extrusion_cali_get_result")
        assert len(first) == 1 and first[0]["nozzle_diameter"] == "0.6"
        assert set(first[0]) == {"sequence_id", "command", "nozzle_diameter"}
        clock[0] += 2.0
        p._apply({"print": {"gcode_state": "FINISH"}})
        assert len(commands(sent, "extrusion_cali_get_result")) == 1          # not more often than every 5 s
        clock[0] += 3.5
        p._apply({"print": {"gcode_state": "FINISH"}})
        fetches = commands(sent, "extrusion_cali_get_result")
        assert len(fetches) == 2 and fetches[1]["nozzle_diameter"] == "0.6"
        result_reply(p, [row(2, "0.020")], sequence_id="424242")     # another sequence id: matched by name
        at = p.state.calibration_result["at"]
        clock[0] += 30.0
        p._apply({"print": {"gcode_state": "FINISH"}})
        p._apply({"print": {"gcode_state": "IDLE"}})
        return p.state.calibration_result, len(commands(sent, "extrusion_cali_get_result")), len(first), at, clock[0]
    res, n, first_n, at, end = asyncio.run(scenario())
    finish_at = 1000.0                         # dated when the run ended, not when the printer answered
    assert first_n == 1 and n == 2
    assert res["ok"] and res["value"] == "AMS 1 · 3 · PLA: K 0.020" and res["rows"][0]["target"] == "1-3"
    assert res["target"] == "1-3" and res["target_label"] == "AMS 1 · 3 · PLA"
    assert res["kind"] == "flow_dynamics" and res["label"] == "Flow dynamics (pressure advance)"
    assert res["plate"] == "textured_pei" and res["plate_label"] == "Textured PEI Plate"
    assert at == finish_at < end and res["text"] == ""
    assert res["rows"] == [{"target": "1-3", "target_label": "AMS 1 · 3 · PLA", "ok": True, "value": "K 0.020",
                            "text": ""}]


def test_rows_confidence_missing_slot_and_254_as_external():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-1,1-2,1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(0, "0.030", name="PETG"), row(0, "0.032"), row(1, "0.040", confidence=1),
                         row(2, "11.0"),                                    # dropped: k > 10
                         {**row(2, "0.025"), "k_value": 0.025, "nozzle_diameter": 0.6}])
        return p.state.calibration_result, p._cali_rows
    res, raw = en(scenario)
    rows = {r["target"]: r for r in res["rows"]}
    assert rows["1-1"]["ok"] and rows["1-1"]["value"] == "K 0.032"            # the last row for the slot
    assert not rows["1-2"]["ok"] and rows["1-2"]["text"] == "the printer could not measure it"
    assert rows["1-3"]["ok"] and res["ok"] and res["applyable"] and not res["applied"]
    assert res["value"] == "AMS 1 · 1 · PETG: K 0.032 · AMS 1 · 2 · PETG: failed · AMS 1 · 3 · PLA: K 0.025"
    assert res["target"] == "1-1,1-2,1-3" and res["plate"] == "textured_pei"
    assert res["plate_label"] == "Textured PEI Plate" and len(raw) == 2

    async def external():
        p, sent = printer(A1MINI, model="a1mini", name="A1 mini")
        await started(p, sent, "ext", "textured_pei")
        run_report(p)
        finish(p)
        result_reply(p, [{**row(254, "0.015"), "ams_id": 255, "slot_id": 0}])
        # still fetching: the report without a calibration print keeps the run and clears the calibration entry
        p._apply({"print": {"gcode_state": "IDLE", "gcode_file": ""}})
        assert p.state.calibration is None and p.state.calibration_result["ok"]
        return p.state.calibration_result
    res = asyncio.run(external())
    assert res["rows"] == [{"target": "ext", "target_label": "External spool · TPU", "ok": True, "value": "K 0.015",
                            "text": ""}]
    assert res["target"] == "ext" and res["applyable"] and not res["applied"]


def test_missing_slot_in_the_reply():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-1,1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(0, "0.030")])
        return p.state.calibration_result
    res = en(scenario)
    assert res["rows"][1] == {"target": "1-3", "target_label": "AMS 1 · 3 · PLA", "ok": False, "value": "",
                              "text": "no result for this slot"}
    assert res["ok"] and res["applyable"]


def test_failed_run_fetches_nothing():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent)
        run_report(p)
        finish(p, "FAILED")
        return p.state.calibration_result, commands(sent, "extrusion_cali_get_result"), p.state.status
    res, fetches, status = en(scenario)
    assert fetches == [] and not res["ok"] and res["text"] == "The printer stopped the calibration."
    assert not res["applyable"] and not res["applied"] and res["rows"] and not any(r["ok"] for r in res["rows"])
    assert res["value"] == "AMS 1 · 1 · PETG: failed · AMS 1 · 3 · PLA: failed"
    # FAILED without print_error is how Bambu reports a cancelled system print (no alert): still no "print finished"
    assert status == "standby"


def test_a_failed_run_with_an_error_code_keeps_the_error_mapping_and_sends_no_request():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent)
        run_report(p)
        p._apply({"print": {"gcode_state": "FAILED", "gcode_file": RUNNING, "print_error": 0x03004003}})
        return p.state.status, p.state.alerts, commands(sent, "extrusion_cali_get_result"), \
            p.state.calibration_result
    status, alerts, fetches, res = asyncio.run(scenario())
    assert status == "error" and alerts and fetches == []
    assert not res["ok"] and res["text"] == "The printer stopped the calibration."


def test_no_reply_within_120_s(monkeypatch):
    clock = [500.0]

    async def scenario():
        p, sent = printer(FIXTURE["report"])
        freeze(monkeypatch, clock)
        await started(p, sent)
        run_report(p)
        finish(p)
        assert len(commands(sent, "extrusion_cali_get_result")) == 1
        clock[0] += 60.0
        p._apply({"print": {"gcode_state": "FINISH"}})
        assert len(commands(sent, "extrusion_cali_get_result")) == 2
        clock[0] += 61.0
        p._apply({"print": {"gcode_state": "FINISH"}})
        res = p.state.calibration_result
        clock[0] += 30.0
        p._apply({"print": {"gcode_state": "FINISH"}})
        return res, len(commands(sent, "extrusion_cali_get_result")), p.state.calibration_result
    res, n, later = asyncio.run(scenario())
    assert n == 2 and not res["ok"] and res["text"] == "The printer sent no result."
    assert not res["applyable"] and later == res

    # just before 120 s the request is repeated, at 120 s it gives up
    clock[0] = 500.0

    async def edge():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent)
        run_report(p)
        finish(p)
        clock[0] += 119.0
        p._apply({"print": {"gcode_state": "FINISH"}})
        assert len(commands(sent, "extrusion_cali_get_result")) == 2 and not p.state.calibration_result
        clock[0] += 1.0
        p._apply({"print": {"gcode_state": "FINISH"}})
        return len(commands(sent, "extrusion_cali_get_result")), p.state.calibration_result
    n, res = asyncio.run(edge())
    assert n == 2 and res["text"] == "The printer sent no result."


def test_a_fail_reply_to_the_result_request_is_a_failed_result():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-3")
        run_report(p)
        finish(p)
        p._apply({"print": {"command": "extrusion_cali_get_result", "sequence_id": "77", "result": "fail",
                            "reason": "no record"}})
        return p.state.calibration_result, len(commands(sent, "extrusion_cali_get_result"))
    res, n = asyncio.run(scenario())
    assert n == 1 and not res["ok"] and not res["applyable"] and res["text"] == "no record"
    assert res["rows"] == [{"target": "1-3", "target_label": "AMS 1 · 3 · PLA", "ok": False, "value": "",
                            "text": "no record"}]          # the reason reaches every row, and so the history


# --- keep ---------------------------------------------------------------------------------------------------------------------

NUMBER_FIELDS = {"tray_id", "extruder_id", "ams_id", "slot_id"}


def test_extrusion_cali_set_sends_bambu_studios_types_and_marks_applied():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-1,1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(2, 0.025), {**row(0, "0.030", name="PETG Sunlu"), "nozzle_diameter": 0.6}])
        sent.clear()
        task = asyncio.create_task(p.apply_calibration())
        await asyncio.sleep(0)
        cmd = sent[-1]["print"]
        p._apply({"print": {"command": "extrusion_cali_set", "sequence_id": cmd["sequence_id"], "result": "success"}})
        await task
        return cmd, p.state.calibration_result
    cmd, res = asyncio.run(scenario())
    assert set(cmd) == {"sequence_id", "command", "nozzle_diameter", "filaments"}
    assert cmd["command"] == "extrusion_cali_set" and cmd["nozzle_diameter"] == "0.6"
    by = {f["tray_id"]: f for f in cmd["filaments"]}
    # the row's cali_idx is not sent: AMPI always adds a new entry, it never overwrites one
    assert by[2] == {"tray_id": 2, "extruder_id": 0, "nozzle_id": "HS00-0.6", "nozzle_diameter": "0.6",
                     "ams_id": 0, "slot_id": 2, "filament_id": "GFA01", "setting_id": "GFSL99", "name": "AMPI PLA 1-3",
                     "k_value": "0.025", "n_coef": "1.4"}
    assert by[0]["name"] == "PETG Sunlu 1-1" and by[0]["nozzle_diameter"] == "0.6"
    assert all(type(v) is (int if k in NUMBER_FIELDS else str) for k, v in by[0].items())
    assert res["applied"] is True


def test_keep_sends_what_an_x1c_answered_kept_and_bound():
    """The hardware test of 2026-12-24 (X1C, 0.6 nozzle, AMS 1-1 PETG and 1-3 PLA Matte): its result reply, and the
    message that it answered with success, kept as two new entries and bound to both trays by itself."""
    async def scenario():
        p, sent = printer()
        await started(p, sent, "1-1,1-3", "high_temp")
        run_report(p)
        finish(p)
        result_reply(p, [{"confidence": 0, "filament_id": "GFG99", "k_value": "0.024817", "n_coef": "1.000000",
                          "setting_id": "GFSG99", "tray_id": 0},
                         {"confidence": 0, "filament_id": "GFA01", "k_value": "0.013777", "n_coef": "1.000000",
                          "setting_id": "GFSL99", "tray_id": 2}], nozzle_diameter="0.6")
        sent.clear()
        task = asyncio.create_task(p.apply_calibration())
        await asyncio.sleep(0)
        cmd = sent[-1]["print"]
        p._apply({"print": {**cmd, "result": "success"}})
        await task
        return cmd, p.state.calibration_result
    cmd, res = asyncio.run(scenario())
    assert {k: v for k, v in cmd.items() if k != "sequence_id"} == {
        "command": "extrusion_cali_set", "nozzle_diameter": "0.6", "filaments": [
            {"tray_id": 0, "extruder_id": 0, "nozzle_id": "HS00-0.6", "nozzle_diameter": "0.6", "ams_id": 0,
             "slot_id": 0, "filament_id": "GFG99", "setting_id": "GFSG99", "name": "AMPI PETG 1-1",
             "k_value": "0.024817", "n_coef": "1.000000"},
            {"tray_id": 2, "extruder_id": 0, "nozzle_id": "HS00-0.6", "nozzle_diameter": "0.6", "ams_id": 0,
             "slot_id": 2, "filament_id": "GFA01", "setting_id": "GFSL99", "name": "AMPI PLA 1-3",
             "k_value": "0.013777", "n_coef": "1.000000"}]}
    assert res["applied"] is True


def test_keep_refusals_and_fail_reply():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        with pytest.raises(PrinterError) as info:
            await p.apply_calibration()
        assert str(info.value) == "There is no calibration result to keep."
        await started(p, sent, "1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(2, "0.020")])
        sent.clear()
        # printer not ready: refused before anything is sent
        p._apply({"print": {"gcode_state": "RUNNING"}})
        with pytest.raises(PrinterError, match="can only be kept while the printer is ready"):
            await p.apply_calibration()
        assert sent == []
        p._apply({"print": {"gcode_state": "IDLE"}})
        task = asyncio.create_task(p.apply_calibration())
        await asyncio.sleep(0)
        cmd = sent[-1]["print"]
        p._apply({"print": {"command": "extrusion_cali_set", "sequence_id": cmd["sequence_id"], "result": "fail",
                            "reason": "nope"}})
        with pytest.raises(PrinterError) as info:
            await task
        assert "nope" in str(info.value) and not p.state.calibration_result["applied"]
        # a fail reply is no kept result: it raises and leaves applied False
        return p.state.calibration_result["applied"]
    assert asyncio.run(scenario()) is False


def test_keep_sends_one_extrusion_cali_set_and_no_reply_is_no_kept_result(monkeypatch):
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(2, "0.020")])
        sent.clear()
        monkeypatch.setattr(bambu, "SLOT_ACK_S", 0.01)
        with pytest.raises(PrinterError, match="did not confirm keeping the calibration result"):
            await p.apply_calibration()
        cmd = sent[-1]["print"]
        # no extrusion_cali_sel here (binding by itself is a hardware question)
        assert [m["print"]["command"] for m in sent] == ["extrusion_cali_set"]
        assert cmd["filaments"][0]["name"] == "AMPI PLA 1-3" and cmd["filaments"][0]["tray_id"] == 2
        unanswered = p.state.calibration_result
        # answered now: a real wait, since a 0.01 s timeout and an answer may fall due in one loop run on Windows,
        # where Python 3.12.0's wait_for lets the timeout win
        monkeypatch.setattr(bambu, "SLOT_ACK_S", 5.0)
        task = asyncio.create_task(p.apply_calibration())          # kept again, now answered
        await asyncio.sleep(0)
        again = commands(sent, "extrusion_cali_set")[-1]
        p._apply({"print": {"command": "extrusion_cali_set", "sequence_id": again["sequence_id"], "result": "success"}})
        await task
        return unanswered, p.state.calibration_result, p.state.calibrations
    unanswered, kept, offer = asyncio.run(scenario())
    assert unanswered["applied"] is False and unanswered["applyable"] and unanswered["ok"]
    assert kept["applied"] is True and offer and offer[0].available


def test_keep_uses_the_row_name_and_the_external_spool_row(monkeypatch):
    async def scenario():
        p, sent = printer(A1MINI, model="a1mini", name="A1 mini")
        await started(p, sent, "ext", "textured_pei")
        run_report(p)
        finish(p)
        result_reply(p, [{**row(254, "0.015"), "ams_id": 255, "slot_id": 0, "nozzle_id": "HS00-0.4",
                          "nozzle_diameter": "0.4", "filename": "x", "filament_id": "GFU99", "setting_id": "GFSU99_00",
                          "k_value": "0.015", "n_coef": "2"}])
        sent.clear()
        task = asyncio.create_task(p.apply_calibration())
        await asyncio.sleep(0)
        cmd = sent[-1]["print"]
        p._apply({"print": {"command": "extrusion_cali_set", "sequence_id": cmd["sequence_id"], "result": "success"}})
        await task
        return cmd["filaments"]
    filaments = asyncio.run(scenario())
    assert filaments == [{"tray_id": 254, "extruder_id": 0, "nozzle_id": "HS00-0.4", "nozzle_diameter": "0.4",
                          "ams_id": 255, "slot_id": 0, "filament_id": "GFU99", "setting_id": "GFSU99_00",
                          "name": "AMPI TPU ext", "k_value": "0.015", "n_coef": "2"}]


async def sent_next(sent: list[dict], command: str) -> dict:
    """The next message the printer sends, once it is `command` (the keep goes on after each answer)."""
    for _ in range(50):
        if sent and sent[-1]["print"].get("command") == command:
            return sent[-1]["print"]
        await asyncio.sleep(0)
    raise AssertionError(f"{command} was not sent: {[m['print'].get('command') for m in sent]}")


def a1_with_ams_lite() -> dict:
    return with_trays([{"id": "0"}, tray(1, "PLA", "GFL96"), tray(2, "PETG", "GFG01"), tray(3, "PETG", "GFG00")],
                      report=A1MINI)


def test_keep_on_an_a1_mini_assigns_the_kept_entry_to_its_slot():
    """The hardware test of 2026-12-24 (A1 mini, AMS lite 1-2 PLA): every reply as the printer sent it. The A1 mini
    kept the entry (cali_idx 860, k shortened to "0.04135") without assigning it: the slot still said cali_idx -1."""
    async def scenario():
        p, sent = printer(a1_with_ams_lite(), model="a1mini", name="A1 mini", lists=False)
        await started(p, sent, "1-2", "high_temp")
        p._apply({"print": {"gcode_state": "IDLE", "gcode_file": "auto_filament_cali.gcode",
                            "subtask_name": "auto_filament_cali.gcode"}})
        p._apply({"print": {"gcode_state": "RUNNING"}})
        p._apply({"print": {"gcode_state": "FINISH", "gcode_file": ""}})
        result_reply(p, [{"tray_id": 1, "filament_id": "GFL96", "setting_id": "GFSL96_00",
                          "k_value": 0.041358016431331635, "n_coef": 1, "confidence": 0}], nozzle_diameter="0.4")
        sent.clear()
        task = asyncio.create_task(p.apply_calibration())
        keep = await sent_next(sent, "extrusion_cali_set")
        p._apply({"print": {**keep, "reason": "success", "result": "success"}})
        read = await sent_next(sent, "extrusion_cali_get")
        p._apply({"print": {"command": "extrusion_cali_get", "filament_id": "", "nozzle_diameter": "0.4",
                            "sequence_id": read["sequence_id"], "reason": "success", "result": "success",
                            "filaments": [{"setting_id": "GFSL96_00", "filament_id": "GFL96", "name": "AMPI PLA 1-2",
                                           "k_value": "0.04135", "n_coef": "1", "cali_idx": 860,
                                           "is_history_setting": False}]}})
        select = await sent_next(sent, "extrusion_cali_sel")
        p._apply({"print": {**select, "reason": "success", "result": "success"}})
        await task
        return keep, read, select, p
    keep, read, select, p = asyncio.run(scenario())
    state = p.state
    assert keep["filaments"] == [{"tray_id": 1, "extruder_id": 0, "nozzle_id": "HS00-0.4", "nozzle_diameter": "0.4",
                                  "ams_id": 0, "slot_id": 1, "filament_id": "GFL96", "setting_id": "GFSL96_00",
                                  "name": "AMPI PLA 1-2", "k_value": "0.041358016431331635", "n_coef": "1"}]
    assert (read["filament_id"], read["nozzle_diameter"]) == ("", "0.4")
    assert {k: v for k, v in select.items() if k not in ("sequence_id", "command")} == {
        "tray_id": 1, "ams_id": 0, "slot_id": 1, "cali_idx": 860, "filament_id": "GFL96", "nozzle_diameter": "0.4"}
    assert state.calibration_result["applied"] is True
    assert state.nozzle_diameter == 0.4 and not {"filaments", "cali_idx"} & set(p._store)


def test_two_slots_of_the_same_filament_get_an_entry_and_an_assignment_each():
    async def scenario():
        p, sent = printer()                                   # X1: 1-1 and 1-2 both PETG GFG99
        await started(p, sent, "1-1,1-2")
        run_report(p)
        finish(p)
        result_reply(p, [row(0, "0.030"), row(1, "0.034")])
        task = asyncio.create_task(p.apply_calibration())
        keep = await sent_next(sent, "extrusion_cali_set")
        p._apply({"print": {**keep, "result": "success"}})
        await task
        return keep, commands(sent, "extrusion_cali_sel")
    keep, selects = asyncio.run(scenario())
    assert [f["name"] for f in keep["filaments"]] == ["AMPI PETG 1-1", "AMPI PETG 1-2"]
    assert sorted((s["tray_id"], s["cali_idx"]) for s in selects) == [(0, 100), (1, 101)]


def keep_with(answer_read, answer_select=None):
    """Keeps a measured 1-2 on an X1C whose list read and assignment are answered by the given functions."""
    async def scenario():
        p, sent = printer(lists=False)
        await started(p, sent, "1-1,1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(2, "0.020", name="PLA Basic"), row(0, "0.030")])
        task = asyncio.create_task(p.apply_calibration())
        keep = await sent_next(sent, "extrusion_cali_set")
        p._apply({"print": {**keep, "result": "success"}})
        read = await sent_next(sent, "extrusion_cali_get")
        answer_read(p, read, keep)
        while answer_select is not None:
            try:
                select = await sent_next(sent, "extrusion_cali_sel")
            except AssertionError:
                break
            sent.append({"print": {"command": "answered"}})
            answer_select(p, select)
        try:
            await task
            error = None
        except PrinterError as exc:
            error = str(exc)
        return p.state.calibration_result, error
    return asyncio.run(scenario())


def entries_for(keep: dict, cali_from: int = 7000) -> list[dict]:
    return [{"filament_id": f["filament_id"], "setting_id": f["setting_id"], "name": f["name"],
             "k_value": f["k_value"], "cali_idx": cali_from + i} for i, f in enumerate(keep["filaments"])]


def test_keep_without_a_list_entry_counts_as_kept_and_names_the_slots_to_choose():
    def read(p, cmd, keep):     # the list does not hold the new entry for 1-1 ("AMPI PETG 1-1")
        entries = [e for e in entries_for(keep) if e["name"] != "AMPI PETG 1-1"]
        p._apply({"print": {"command": "extrusion_cali_get", "sequence_id": cmd["sequence_id"], "result": "success",
                            "nozzle_diameter": "0.6", "filaments": entries}})
    def select(p, cmd):
        p._apply({"print": {**cmd, "result": "success"}})
    result, error = keep_with(read, select)
    assert result["applied"] is True                          # keeping it again would only add another entry
    assert error and "not assigned to AMS 1 · 1" in error and "AMS 1 · 3" not in error


def test_keep_with_a_refused_assignment_names_that_slot():
    def read(p, cmd, keep):
        p._apply({"print": {"command": "extrusion_cali_get", "sequence_id": cmd["sequence_id"], "result": "success",
                            "nozzle_diameter": "0.6", "filaments": entries_for(keep)}})
    def select(p, cmd):
        p._apply({"print": {**cmd, "result": "fail" if cmd["tray_id"] == 2 else "success", "reason": "x"}})
    result, error = keep_with(read, select)
    assert result["applied"] is True and error and "AMS 1 · 3" in error and "AMS 1 · 1" not in error


def test_keep_without_an_answer_to_the_list_read_names_every_slot(monkeypatch):
    monkeypatch.setattr(bambu, "SLOT_ACK_S", 0.05)
    result, error = keep_with(lambda p, cmd, keep: None)
    assert result["applied"] is True and "AMS 1 · 1" in error and "AMS 1 · 3" in error


def test_another_clients_list_and_assignment_answers_are_no_report():
    p, sent = printer()
    for command in ("extrusion_cali_get", "extrusion_cali_sel", "extrusion_cali_del"):
        p._apply({"print": {"command": command, "sequence_id": "77", "nozzle_diameter": "0.4", "filament_id": "",
                            "tray_id": 2, "cali_idx": 5, "result": "success",
                            "filaments": [{"name": "x", "k_value": "0.02", "cali_idx": 3}]}})
    assert p.state.nozzle_diameter == 0.6                     # Bambu Studio reading the 0.4 list on a 0.6 nozzle
    assert not {"filaments", "tray_id", "cali_idx"} & set(p._store)


def test_the_list_entry_of_a_kept_filament_is_found_by_name_filament_and_value():
    kept = {"filament_id": "GFA01", "setting_id": "GFSL99", "name": "AMPI PLA", "k_value": "0.041358016431331635"}
    old = {"filament_id": "GFA01", "setting_id": "GFSL99", "name": "AMPI PLA", "k_value": "0.0300", "cali_idx": 5}
    new = {"filament_id": "GFA01", "setting_id": "GFSL99", "name": "AMPI PLA", "k_value": "0.04135", "cali_idx": 860}
    other = {**new, "name": "Bambu PLA Basic", "cali_idx": 7}
    assert bambu_cali.kept_entry(kept, [old, other, new]) is new
    assert bambu_cali.kept_entry(kept, [old, other]) is None   # another value or another name is no entry for it
    assert bambu_cali.kept_entry(kept, [{**new, "setting_id": "GFSL95"}]) is None
    assert bambu_cali.kept_entry(kept, [{**new, "cali_idx": None}]) is None


def test_the_external_spool_is_assigned_by_its_number_in_the_reports():
    kept = {"tray_id": 0, "ams_id": 255, "slot_id": 0, "filament_id": "GFL99"}
    a1 = bambu_cali.external_tray({"vt_tray": {"id": "254"}})
    assert (a1, bambu_cali.external_tray({"vt_tray": {"id": "255"}}), bambu_cali.external_tray({})) == (254, 255, 255)
    assert bambu_cali.build_select(kept, 12, "0.4", a1) == {"tray_id": 254, "ams_id": 255, "slot_id": 0,
                                                            "cali_idx": 12, "filament_id": "GFL99",
                                                            "nozzle_diameter": "0.4"}


def test_an_a1_minis_run_ends_as_standby_and_its_row_for_the_external_spool_is_read():
    """The hardware test of 2026-12-24 (A1 mini, TPU on the external spool): the reports and the result reply as the
    printer sent them. Its FINISH report empties gcode_file, and it answers for the external spool with tray_id 0."""
    async def scenario():
        p, sent = printer(A1MINI, model="a1mini", name="A1 mini")
        await started(p, sent, "ext", "high_temp")
        p._apply({"print": {"gcode_state": "IDLE", "gcode_file": "auto_filament_cali.gcode",
                            "subtask_name": "auto_filament_cali.gcode"}})
        p._apply({"print": {"gcode_state": "RUNNING", "mc_print_stage": "2"}})
        assert p.state.status == "busy" and p.state.calibration["target"] == "ext"
        p._apply({"print": {"gcode_state": "FINISH", "gcode_file": "", "mc_print_stage": "1"}})
        ended = (p.state.status, p.state.filename, p.state.progress)
        asked = commands(sent, "extrusion_cali_get_result")
        result_reply(p, [{"tray_id": 0, "filament_id": "GFU99", "setting_id": "GFSU99_00", "k_value": 0.5,
                          "n_coef": 1, "confidence": 2}], nozzle_diameter="0.4")
        return ended, asked, p.state.calibration_result
    ended, asked, res = asyncio.run(scenario())
    assert ended == ("standby", "", None)              # the end of a calibration is no finished print
    assert len(asked) == 1
    assert [(r["target"], r["ok"], r["text"]) for r in res["rows"]] == [("ext", False, bambu_cali.NOT_MEASURED)]


def test_a_single_row_under_another_number_belongs_to_the_external_spool_sent_alone():
    chosen = [{"id": "ext", "label": "External spool", "unit": 255, "tray": 0, "tray_type": "PLA",
               "tray_info_idx": "GFL99"}]
    run = {"kind": "flow_dynamics", "label": "Flow dynamics", "chosen": chosen}
    result, raw_ok = bambu_cali.build_result(run, [{"tray_id": 0, "k_value": "0.020", "confidence": 0,
                                                    "filament_id": "GFL99", "setting_id": "GFSL99"}], "cool", 1.0)
    assert [(r["target"], r["ok"], r["value"]) for r in result["rows"]] == [("ext", True, "K 0.020")]
    [f] = bambu_cali.build_set_filaments(raw_ok, chosen, "0.4", "HS00-0.4")
    # the printer's own number back, the slot from what AMPI sent
    assert (f["tray_id"], f["ams_id"], f["slot_id"], f["name"]) == (0, 255, 0, "AMPI PLA ext")


def test_a_single_row_is_not_guessed_for_another_filament_or_for_an_ams_slot():
    ext = [{"id": "ext", "label": "External spool", "unit": 255, "tray": 0, "tray_type": "PLA", "tray_info_idx": "GFL99"}]
    ams = [{"id": "1-2", "label": "AMS 1 · 2", "unit": 0, "tray": 1, "tray_type": "PLA", "tray_info_idx": "GFL99"}]
    petg = {"tray_id": 0, "k_value": "0.099", "confidence": 0, "filament_id": "GFG99"}
    pla = {"tray_id": 2, "k_value": "0.020", "confidence": 0, "filament_id": "GFL99"}
    for chosen, row_ in ((ext, petg), (ams, pla)):
        run = {"kind": "flow_dynamics", "label": "Flow dynamics", "chosen": chosen}
        result, raw_ok = bambu_cali.build_result(run, [row_], "cool", 1.0)
        assert [r["text"] for r in result["rows"]] == [bambu_cali.NO_ROW] and raw_ok == []


def test_one_row_under_an_unknown_number_is_not_guessed_for_several_slots():
    chosen = [{"id": "1-2", "label": "AMS 1 · 2", "unit": 0, "tray": 1, "tray_type": "PLA"},
              {"id": "1-3", "label": "AMS 1 · 3", "unit": 0, "tray": 2, "tray_type": "PLA"}]
    run = {"kind": "flow_dynamics", "label": "Flow dynamics", "chosen": chosen}
    result, raw_ok = bambu_cali.build_result(run, [{"tray_id": 5, "k_value": "0.02", "confidence": 0}], "cool", 1.0)
    assert [r["text"] for r in result["rows"]] == [bambu_cali.NO_ROW, bambu_cali.NO_ROW] and raw_ok == []


def test_the_external_spool_is_calibrated_alone():
    async def scenario():
        p, sent = printer(a1_with_ams_lite(), model="a1mini", name="A1 mini")
        p._store["vt_tray"] = {"id": "254", "tray_type": "PLA", "tray_info_idx": "GFL99", "tray_color": "FFFFFFFF"}
        p._remap()
        with pytest.raises(PrinterError, match="external spool is calibrated on its own"):
            await p.calibrate("flow_dynamics", "1-2,ext", plate="textured_pei")
        return commands(sent, "extrusion_cali")
    assert asyncio.run(scenario()) == []


def test_rows_under_unknown_numbers_are_not_guessed_for_several_slots():
    chosen = [{"id": "1-2", "label": "AMS 1 · 2", "unit": 0, "tray": 1, "tray_type": "PLA"},
              {"id": "1-3", "label": "AMS 1 · 3", "unit": 0, "tray": 2, "tray_type": "PETG"}]
    run = {"kind": "flow_dynamics", "label": "Flow dynamics", "chosen": chosen}
    rows = [{"tray_id": 5, "k_value": "0.02", "confidence": 0}, {"tray_id": 6, "k_value": "0.03", "confidence": 0}]
    result, raw_ok = bambu_cali.build_result(run, rows, "cool", 1.0)
    assert [r["text"] for r in result["rows"]] == [bambu_cali.NO_ROW, bambu_cali.NO_ROW] and raw_ok == []


def test_the_last_job_is_the_calibration_by_gcode_file_else_by_subtask_name():
    ended = bambu_cali.ended_as_calibration
    assert ended({"gcode_file": "/data/auto_filament_cali.gcode", "subtask_name": "x"})
    assert ended({"gcode_file": "", "subtask_name": "auto_filament_cali.gcode"})         # A1 mini after FINISH
    assert not ended({"gcode_file": "/sdcard/part.gcode", "subtask_name": "auto_filament_cali.gcode"})
    assert not ended({"gcode_file": "", "subtask_name": "part"}) and not ended({})
    # a running calibration is still known by its file alone
    assert not bambu_cali.is_calibration_run({"gcode_file": "", "subtask_name": "auto_filament_cali.gcode"})


def test_an_a1_minis_failed_run_without_its_file_is_stopped_not_read():
    async def scenario():
        p, sent = printer(A1MINI, model="a1mini", name="A1 mini")
        await started(p, sent, "ext", "high_temp")
        p._apply({"print": {"gcode_state": "IDLE", "gcode_file": "auto_filament_cali.gcode",
                            "subtask_name": "auto_filament_cali.gcode"}})
        p._apply({"print": {"gcode_state": "RUNNING"}})
        p._apply({"print": {"gcode_state": "FAILED", "gcode_file": "", "print_error": 0}})
        return p.state.status, commands(sent, "extrusion_cali_get_result"), p.state.calibration_result
    status, asked, res = asyncio.run(scenario())
    assert status == "standby" and asked == [] and res["ok"] is False
    assert [r["text"] for r in res["rows"]] == [bambu_cali.STOPPED]


# --- hub: plate used by a calibration with clear_plate ------------------------------------------------------------

def test_hub_marks_the_plate_used_after_a_calibration(tmp_path):
    from tests.test_calibration_core import add_demo

    async def scenario():
        hub = Hub(tmp_path)
        driver = add_demo(hub, "x1")
        driver.refresh()
        cal = driver.state.calibrations[0]
        hub.plates["d"] = True
        await hub.perform("d", "calibrate", {"kind": "flow_dynamics", "target": cal.targets[0]["id"],
                                             "plate_clear": True, "plate": "cool"})
        used = hub.plates.get("d")
        hub.db.close()
        return used, driver.state.calibration_result
    used, result = asyncio.run(scenario())
    assert used is False and result is None          # cleared after the start, before any result


def test_hub_keeps_the_plate_clear_when_as_described_refuses_the_start(tmp_path):
    from tests.test_calibration_core import add_demo

    async def scenario():
        hub = Hub(tmp_path)
        driver = add_demo(hub, "x1")
        driver.refresh()
        hub.plates["d"] = True
        with pytest.raises(PrinterError):
            await hub.perform("d", "calibrate", {"kind": "flow_dynamics", "target": "1-1", "plate_clear": False})
        used = hub.plates.get("d")
        hub.db.close()
        return used
    assert asyncio.run(scenario()) is True


# --- the run AMPI sent, before and after the reports show it ----------------------------------------------------------

def test_an_old_finish_in_the_report_is_not_the_end_of_a_new_run():
    """After an earlier calibration the report still names its file with FINISH: a run just sent waits for its own."""
    async def scenario():
        p, sent = printer(x1_report(gcode_file=RUNNING, gcode_state="FINISH"))
        assert p.state.calibrations and p.state.calibrations[0].available
        await started(p, sent, "1-3")
        finish(p)                                    # still the old run's FINISH
        waiting = p.state.calibration, commands(sent, "extrusion_cali_get_result"), p.state.calibrations
        run_report(p, "PREPARE")
        finish(p)                                    # now the end of the run AMPI sent
        return waiting, commands(sent, "extrusion_cali_get_result")
    (shown, fetched_early, offer), fetched = asyncio.run(scenario())
    assert shown["target"] == "1-3" and shown["text"] == "Starting the calibration …"
    assert fetched_early == [] and offer == []
    assert len(fetched) == 1


def test_a_run_that_never_shows_up_ends_as_not_started(monkeypatch):
    clock = [1000.0]

    async def scenario():
        p, sent = printer(FIXTURE["report"])
        freeze(monkeypatch, clock)
        await started(p, sent, "1-3")
        clock[0] += bambu_cali.CALI_START_S - 1
        p._apply({"print": {"gcode_state": "IDLE"}})
        before = p.state.calibration_result
        clock[0] += 2
        p._apply({"print": {"gcode_state": "IDLE"}})
        return before, p.state.calibration_result, p.state.calibration, p.state.calibrations, sent
    before, result, shown, offer, sent = asyncio.run(scenario())
    assert before is None
    assert result["text"] == "AMPI did not see the calibration start on the printer." and not result["ok"]
    assert result["rows"][0]["text"] == result["text"] and not result["applyable"]     # every row says why
    assert shown is None and offer and offer[0].available and sent == []


def test_a_reply_to_a_calibration_command_is_no_report():
    """extrusion_cali_get_result carries nozzle_diameter and filaments: neither may land in the printer's state."""
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(2, "0.030")], nozzle_diameter="0.4")      # another client's, for 0.4: not this run's
        assert p.state.calibration_result is None and p.state.nozzle_diameter == 0.6
        result_reply(p, [row(2, "0.020")], nozzle_diameter="0.6", gcode_state="IDLE")
        return p
    p = asyncio.run(scenario())
    assert p.state.nozzle_diameter == 0.6 and "filaments" not in p._store
    assert p.state.calibration_result["rows"][0]["value"] == "K 0.020"
    assert p._store.get("gcode_state") == "FINISH"     # the reply's fields never merge into the report
    assert p.state.calibration_result["ok"]


def test_a_second_start_while_the_first_is_sent_is_refused():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        first = asyncio.create_task(p.calibrate("flow_dynamics", "1-3", plate="textured_pei"))
        await asyncio.sleep(0)
        with pytest.raises(PrinterError, match="a calibration is running already"):
            await p.calibrate("flow_dynamics", "1-4", plate="textured_pei")
        cmd = sent[-1]["print"]
        p._apply({"print": {"command": "extrusion_cali", "sequence_id": cmd["sequence_id"], "result": "success"}})
        await first
        return commands(sent, "extrusion_cali")
    assert len(asyncio.run(scenario())) == 1


def test_a_finish_missed_while_away_still_fetches_the_result():
    """The report shows another file after the run (AMPI was disconnected at its end): the result is asked for."""
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-3")
        run_report(p)
        p._apply({"print": {"gcode_state": "IDLE", "gcode_file": ""}})
        asked = commands(sent, "extrusion_cali_get_result")
        result_reply(p, [row(2, "0.021")])
        return asked, p.state.calibration_result, p.state.status
    asked, result, status = asyncio.run(scenario())
    assert len(asked) == 1 and result["ok"] and result["rows"][0]["value"] == "K 0.021"
    assert status == "standby"


# --- review findings (23 Dec 2026): partial reports, the answer window, keeping, the history -------------------------

def hub_printer(tmp_path):
    hub = Hub(tmp_path)
    p, sent = printer(FIXTURE["report"])
    p.on_update = hub._on_state
    p._loop = asyncio.get_running_loop()
    hub.drivers["x1"], hub.states["x1"] = p, p.state
    return hub, p, sent


def test_a_partial_report_of_the_run_sent_is_no_print_of_the_previous_file(tmp_path):
    """The fixture's last print (FINISH, its file) stays in the store: a first report naming only PREPARE belongs to
    the calibration AMPI sent, not to that print."""
    async def scenario():
        hub, p, sent = hub_printer(tmp_path)
        await started(p, sent, "1-3")
        p._apply({"print": {"gcode_state": "PREPARE"}})
        shown = p.state.status, p.state.filename, p.state.calibration["target"]
        run_report(p)
        finish(p)
        result_reply(p, [row(2, "0.020")])
        await asyncio.sleep(0.05)
        events = [e["kind"] for e in hub.db.recent_events(50)]
        jobs = hub.db.count("jobs")
        hub.db.close()
        return shown, events, jobs, p.state.calibration_result
    shown, events, jobs, result = asyncio.run(scenario())
    assert shown == ("busy", "", "1-3")
    assert not [e for e in events if e.startswith("print_")] and jobs == 0 and result["ok"]


def test_idle_after_running_without_finish_still_fetches_the_result():
    """A report naming only IDLE keeps the calibration file in the store: the run ended all the same."""
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-3")
        run_report(p)
        p._apply({"print": {"gcode_state": "IDLE"}})
        asked, text = commands(sent, "extrusion_cali_get_result"), p.state.calibration["text"]
        result_reply(p, [row(2, "0.022")])
        return asked, text, p.state.calibration_result, p.state.calibration
    asked, text, result, shown = asyncio.run(scenario())
    assert len(asked) == 1 and text == "Reading the result …"
    assert result["ok"] and result["rows"][0]["value"] == "K 0.022" and shown is None


def test_the_answer_window_hides_the_old_result_keeps_a_new_one_and_restores_it_on_a_refusal():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(2, "0.020")])
        # a second run, its answer withheld: the old result is gone at once, the printer busy
        task = asyncio.create_task(p.calibrate("flow_dynamics", "1-3", plate="textured_pei"))
        await asyncio.sleep(0)
        waiting = p.state.calibration_result, p.state.status, p.state.calibrations
        cmd = commands(sent, "extrusion_cali")[-1]
        run_report(p)
        finish(p)
        result_reply(p, [row(2, "0.025")])            # the whole run before the printer's answer
        p._apply({"print": {"command": "extrusion_cali", "sequence_id": cmd["sequence_id"], "result": "success"}})
        await task
        second = p.state.calibration_result
        # a third start that the printer refuses: the second result comes back, still applyable
        task = asyncio.create_task(p.calibrate("flow_dynamics", "1-3", plate="textured_pei"))
        await asyncio.sleep(0)
        cmd = commands(sent, "extrusion_cali")[-1]
        p._apply({"print": {"command": "extrusion_cali", "sequence_id": cmd["sequence_id"], "result": "fail",
                            "reason": "busy"}})
        with pytest.raises(PrinterError, match="busy"):
            await task
        return waiting, second, p.state.calibration_result, p._cali_rows, p.state.status
    (old, status, offer), second, restored, rows, after = asyncio.run(scenario())
    assert old is None and status == "busy" and offer == []
    assert second["rows"][0]["value"] == "K 0.025"
    assert restored is second and rows and restored["applyable"] and after == "standby"


def test_the_hub_takes_the_plate_when_the_command_goes_out_and_keeps_it_used_on_a_refusal(tmp_path):
    async def scenario():
        hub, p, sent = hub_printer(tmp_path)
        hub.plates["x1"] = True
        params = {"kind": "flow_dynamics", "target": "1-3", "plate_clear": True, "plate": "textured_pei"}
        task = asyncio.create_task(hub.perform("x1", "calibrate", params))
        for _ in range(5):
            await asyncio.sleep(0)
            if commands(sent, "extrusion_cali"):
                break
        during = hub.plates.get("x1"), p.state.status
        cmd = commands(sent, "extrusion_cali")[-1]
        p._apply({"print": {"command": "extrusion_cali", "sequence_id": cmd["sequence_id"], "result": "fail",
                            "reason": "busy"}})
        with pytest.raises(PrinterError):
            await task
        refused = hub.plates.get("x1")
        task = asyncio.create_task(hub.perform("x1", "calibrate", params))
        for _ in range(5):
            await asyncio.sleep(0)
            if len(commands(sent, "extrusion_cali")) == 2:
                break
        cmd = commands(sent, "extrusion_cali")[-1]
        p._apply({"print": {"command": "extrusion_cali", "sequence_id": cmd["sequence_id"], "result": "success"}})
        await task
        hub.db.close()
        return during, refused, hub.plates.get("x1")
    during, refused, taken = asyncio.run(scenario())
    assert during == (False, "busy")         # the queue sees a used plate and a busy printer while it waits
    assert refused is False and taken is False      # confirming it again is safe, guessing it clear is not


def test_a_failed_run_with_an_error_code_is_no_job(tmp_path):
    async def scenario():
        hub, p, sent = hub_printer(tmp_path)
        await started(p, sent, "1-3")
        run_report(p)
        p._apply({"print": {"gcode_state": "FAILED", "gcode_file": RUNNING, "print_error": 0x03004003}})
        await asyncio.sleep(0.05)
        jobs, status, alerts = hub.db.count("jobs"), p.state.status, p.state.alerts
        hub.db.close()
        return jobs, status, alerts
    jobs, status, alerts = asyncio.run(scenario())
    assert jobs == 0 and status == "error" and alerts       # the error and its alert stay, no job row


def test_one_keep_at_a_time_and_no_start_while_it_waits():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(2, "0.020")])
        sent.clear()
        task = asyncio.create_task(p.apply_calibration())
        await asyncio.sleep(0)
        with pytest.raises(PrinterError, match="being kept already"):
            await p.apply_calibration()
        offer = p.state.calibrations                 # no start offered while the keep waits
        with pytest.raises(PrinterError, match="being kept already"):
            await p.calibrate("flow_dynamics", "1-3", plate="textured_pei")
        cmd = commands(sent, "extrusion_cali_set")[-1]
        p._apply({"print": {"command": "extrusion_cali_set", "sequence_id": cmd["sequence_id"], "result": "success"}})
        await task
        return len(commands(sent, "extrusion_cali_set")), commands(sent, "extrusion_cali"), \
            p.state.calibration_result, offer, p.state.calibrations
    n, starts, result, during, after = asyncio.run(scenario())
    assert n == 1 and starts == [] and result["applied"] and during == [] and after


def test_keeping_part_of_a_result_marks_only_its_ok_rows_kept_in_the_history(tmp_path):
    async def scenario():
        hub, p, sent = hub_printer(tmp_path)
        await started(p, sent, "1-1,1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(0, "0.020"), row(2, "0.030", confidence=1)])
        at = p.state.calibration_result["at"]
        sent.clear()
        task = asyncio.create_task(p.apply_calibration())
        await asyncio.sleep(0)
        cmd = commands(sent, "extrusion_cali_set")[-1]
        p._apply({"print": {"command": "extrusion_cali_set", "sequence_id": cmd["sequence_id"], "result": "success"}})
        await task
        await asyncio.sleep(0.05)
        kept, failed = hub.db.calibration("x1", at, "1-1"), hub.db.calibration("x1", at, "1-3")
        hub.db.close()
        return cmd["filaments"], kept, failed
    filaments, kept, failed = asyncio.run(scenario())
    assert [f["tray_id"] for f in filaments] == [0]
    assert kept["ok"] and kept["applyable"] and kept["applied"]
    assert not failed["ok"] and not failed["applyable"] and not failed["applied"]


def test_no_tpu_from_an_ams_tray_by_its_profile_and_no_tray_without_tray_type():
    report = with_trays([tray(0, "PLA", "GFU99"), {"id": "1", "tray_type": "", "tray_info_idx": "GFL99"},
                         tray(2, "PLA", "GFL99")])
    report["vt_tray"] = {"id": "254", "tray_type": "", "tray_info_idx": "GFU99"}
    cal = printer(report)[0].state.calibrations[0]
    assert [t["id"] for t in cal.targets] == ["1-3"]


def test_rows_need_a_finite_k_and_take_the_replys_nozzle_diameter():
    rows = bambu_cali.clean_rows({"nozzle_diameter": "0.4", "filaments": [
        {"tray_id": 0, "k_value": "nan"}, {"tray_id": 1, "k_value": "inf"}, {"tray_id": 2, "k_value": float("nan")},
        {"tray_id": 3, "k_value": "0.020"}, {"tray_id": 4, "k_value": "0.021", "nozzle_diameter": "0.6"}]})
    assert [(r["tray_id"], r["nozzle_diameter"]) for r in rows] == [(3, "0.4"), (4, "0.6")]


def test_keep_fills_what_a_row_leaves_out_from_the_slot_and_the_run(monkeypatch):
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-3")
        run_report(p)
        finish(p)
        sparse = {k: v for k, v in row(2, "0.020").items() if k not in ("ams_id", "slot_id", "nozzle_id",
                                                                       "nozzle_diameter", "cali_idx", "n_coef")}
        result_reply(p, [sparse], nozzle_diameter="0.6")
        sent.clear()
        task = asyncio.create_task(p.apply_calibration())
        await asyncio.sleep(0)
        cmd = commands(sent, "extrusion_cali_set")[-1]
        p._apply({"print": {"command": "extrusion_cali_set", "sequence_id": cmd["sequence_id"], "result": "success"}})
        await task
        return cmd["filaments"][0]
    f = asyncio.run(scenario())
    assert (f["ams_id"], f["slot_id"], f["nozzle_id"], f["nozzle_diameter"]) == (0, 2, "HS00-0.6", "0.6")
    assert "cali_idx" not in f and f["n_coef"] == "0"           # a new entry; never an empty n coefficient


def test_result_rows_in_german():
    async def scenario():
        i18n.set_language("de")
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-1,1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(2, "0.030", confidence=1)])
        return p.state.calibration_result
    result = asyncio.run(scenario())
    assert [r["text"] for r in result["rows"]] == ["kein Ergebnis für diesen Platz", "der Drucker konnte es nicht messen"]
    assert result["value"] == "AMS 1 · 1 · PETG: fehlgeschlagen · AMS 1 · 3 · PLA: fehlgeschlagen"


def test_an_unusable_device_nozzle_type_falls_back_and_an_a1_mini_with_an_unreadable_fun_is_refused():
    assert bambu_cali.flow_type(x1_report(nozzle_type="HH01", device={"nozzle": {"info": [{"type": "??"}]}})) == "H"
    cal = printer(a1mini_report(fun="zzzz"), model="a1mini", name="A1 mini")[0].state.calibrations[0]
    assert not cal.available and cal.note == "this firmware has no automatic flow dynamics calibration"


def test_a_calibrations_tray_mapping_is_no_candidate_for_the_next_print():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        before = dict(p._pending_trays)
        await started(p, sent, "1-3")
        run_report(p, ams_mapping=[2])
        finish(p, ams_mapping=[2])
        return before, dict(p._pending_trays)
    before, after = asyncio.run(scenario())
    assert after == before


def test_an_odd_nozzle_diameter_is_not_rounded_to_a_supported_one():
    cal = printer(x1_report(nozzle_diameter="0.42"))[0].state.calibrations[0]          # rounded it would be 0.4
    assert not cal.available and cal.note == "the nozzle diameter 0.42 mm is not supported (0.4, 0.6, 0.8 mm only)"
    i18n.set_language("de")
    cal = printer(x1_report(nozzle_diameter="0.42"))[0].state.calibrations[0]
    assert cal.note == "der Düsendurchmesser 0,42 mm wird nicht unterstützt (nur 0,4, 0,6, 0,8 mm)"


def test_the_watchdog_ends_a_run_at_its_deadline_while_no_report_comes(monkeypatch):
    clock = [1000.0]

    async def scenario():
        p, sent = printer(FIXTURE["report"])
        freeze(monkeypatch, clock)
        await started(p, sent, "1-3")
        p._connected = False
        p.set_offline("No data from the printer")
        clock[0] += bambu_cali.CALI_START_S + 1
        p._cali_tick()
        not_started = p.state.calibration_result, p.state.calibration, p.state.online
        # a second run, read while the printer falls silent: it ends at the fetching deadline, dated at its end
        p._connected = True
        p._apply({"print": {"gcode_state": "IDLE"}})
        await started(p, sent, "1-3")
        run_report(p)
        finish(p)
        ended = clock[0]
        p._connected = False
        p.set_offline("No data from the printer")
        clock[0] += bambu_cali.CALI_POLL_MAX_S + 1
        p._cali_tick()
        return not_started, p.state.calibration_result, ended
    (first, shown, online), second, ended = asyncio.run(scenario())
    assert first["text"] == "AMPI did not see the calibration start on the printer." and shown is None and not online
    assert second["text"] == "The printer sent no result." and second["at"] == ended


def test_keep_sends_the_printers_own_tray_id_back_and_255_when_the_row_has_none():
    chosen = [{"id": "ext", "unit": 255, "tray": 0, "tray_type": "PLA", "tray_info_idx": "GFL99"}]
    out = bambu_cali.build_set_filaments([{"tray_id": 254, "k_value": 0.02, "cali_idx": 3}, {"k_value": 0.02}],
                                         chosen, "0.4", "HS00-0.4")
    assert (out[0]["tray_id"], out[0]["ams_id"], out[0]["slot_id"]) == (254, 255, 0) and "cali_idx" not in out[0]
    assert (out[1]["tray_id"], out[1]["ams_id"], out[1]["slot_id"]) == (255, 255, 0)


@pytest.mark.parametrize("reply, text", [({"result": "fail"}, "no reason given"),
                                         ({"result": "fail", "reason": "fail"}, "no reason given"),
                                         ({"result": "fail", "err_code": 1234}, "1234"),
                                         ({"result": "fail", "reason": "no filament"}, "no filament")])
def test_a_refusal_never_shows_the_bare_word_fail(reply, text):
    assert bambu_cali.refusal(reply) == text


# --- review round 2 (23 Dec 2026) ----------------------------------------------------------------------------------

def test_partial_reports_without_a_file_stay_the_run_sent_until_its_file_shows(tmp_path):
    """Two active reports naming no file (the store still has the previous print's), then the system file: no print,
    no early result request, and the run AMPI sent is followed to its result."""
    async def scenario():
        hub, p, sent = hub_printer(tmp_path)
        before = p._store.get("gcode_file")
        await started(p, sent, "1-3")
        p._apply({"print": {"gcode_state": "PREPARE"}})
        p._apply({"print": {"gcode_state": "RUNNING"}})
        shown = p.state.status, p.state.filename, p.state.calibration["target"], commands(sent, "extrusion_cali_get_result")
        run_report(p)
        finish(p)
        result_reply(p, [row(2, "0.020")])
        await asyncio.sleep(0.05)
        events = [e["kind"] for e in hub.db.recent_events(50)]
        jobs = hub.db.count("jobs")
        hub.db.close()
        return before, shown, events, jobs, p.state.calibration_result
    before, shown, events, jobs, result = asyncio.run(scenario())
    assert before                                    # the fixture's last print left its file in the store
    assert shown == ("busy", "", "1-3", [])
    assert not [e for e in events if e.startswith("print_")] and jobs == 0 and result["ok"]


def test_a_print_started_elsewhere_while_the_run_is_sent_is_a_print_and_the_run_ends_as_not_started(monkeypatch):
    clock = [1000.0]

    async def scenario():
        p, sent = printer(FIXTURE["report"])
        freeze(monkeypatch, clock)
        await started(p, sent, "1-3")
        p._apply({"print": {"gcode_state": "PREPARE", "gcode_file": "/sdcard/other.gcode", "subtask_name": "other"}})
        p._apply({"print": {"gcode_state": "RUNNING", "mc_percent": 3}})
        shown = p.state.status, p.state.filename, p._cali_run["phase"], commands(sent, "extrusion_cali_get_result")
        clock[0] += bambu_cali.CALI_START_S + 1
        p._apply({"print": {"gcode_state": "RUNNING", "mc_percent": 4}})
        return shown, p.state.calibration_result, p.state.status
    (status, filename, phase, asked), result, after = asyncio.run(scenario())
    assert (status, filename, phase, asked) == ("printing", "other", "sent", [])        # shown by its task name
    assert result["text"] == "AMPI did not see the calibration start on the printer." and after == "printing"


def test_no_print_start_while_a_calibration_starts_even_when_the_printer_shows_an_error():
    from ampi import policy

    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-3")
        p._apply({"print": {"gcode_state": "FAILED", "gcode_file": RUNNING, "print_error": 0x03004003}})
        return p.state.status, policy.refusal(p.state, "start_print", lock=None, now=time.time())
    status, refusal = asyncio.run(scenario())
    assert status == "error" and "nothing was started" in refusal


def test_the_firmware_repeating_the_calibrations_mapping_is_no_candidate_after_the_run():
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        await started(p, sent, "1-3")
        run_report(p, ams_mapping=[2])
        finish(p, ams_mapping=[2])
        result_reply(p, [row(2, "0.020")])
        before = dict(p._pending_trays)
        p._apply({"print": {"gcode_state": "IDLE", "gcode_file": "", "ams_mapping": [2]}})
        repeated = dict(p._pending_trays)
        p._apply({"print": {"gcode_state": "IDLE", "gcode_file": "", "ams_mapping": [0]}})
        return before, repeated, dict(p._pending_trays)
    before, repeated, other = asyncio.run(scenario())
    assert repeated == before and other == {0: "1-1"}      # another mapping is a candidate as before


def test_a_finished_print_nobody_saw_start_is_a_job_even_without_a_file(tmp_path):
    from ampi.records import JobLog
    hub = Hub(tmp_path)
    try:
        jobs = JobLog(hub.db)
        state = SimpleNamespace(id="x1", name="X1C", filename="", elapsed_s=600.0, filament_used_mm=None)
        finished = jobs.on_event(SimpleNamespace(kind="print_finished", ts=1000.0), state)
        error = jobs.on_event(SimpleNamespace(kind="print_error", ts=1001.0), state)
        assert finished and finished["result"] == "fertig" and error is None and hub.db.count("jobs") == 1
    finally:
        hub.db.close()


def test_odd_numbers_in_a_reply_never_break_the_report():
    rows = bambu_cali.clean_rows({"filaments": [{"tray_id": "inf", "k_value": "0.02", "confidence": "1e400"},
                                                {"tray_id": 2, "k_value": "0.02", "confidence": "inf"}]})
    assert len(rows) == 2
    assert bambu_cali.build_set_filaments(rows, [], "0.4", "HS00-0.4")[0]["tray_id"] == 255


def test_a_numeric_fun_is_read_as_the_number_it_is():
    bits = int("20011830F9CFF", 16)
    cal = printer(x1_report(fun=bits))[0].state.calibrations[0]
    assert cal.available
    assert not printer(x1_report(fun=bits | (1 << 40)))[0].state.calibrations[0].available


def test_a_printer_that_went_away_during_the_answer_window_stays_offline(monkeypatch):
    """No answer comes from a printer that went away: the end of calibrate() must not show it online again (a reply
    would prove it is there, and mark it online rightly)."""
    async def scenario():
        p, sent = printer(FIXTURE["report"])
        monkeypatch.setattr(bambu, "START_ACK_S", 0.05)
        task = asyncio.create_task(p.calibrate("flow_dynamics", "1-3", plate="textured_pei"))
        await asyncio.sleep(0)
        p.set_offline("No data from the printer")
        await task                                   # no answer: the run stays sent
        return p.state.online, p.state.status, p.state.calibration["text"], p._cali_run["phase"]
    assert asyncio.run(scenario()) == (False, "offline", "Starting the calibration …", "sent")


# --- Round 3 of the review (2026-12-24): answers, interruptions and slots during a keep -----------------------------
async def keep_answered(p: BambuPrinter, sent: list[dict]):
    """Keeps the result, the printer answering the keep with success (list and assignments as `printer` answers)."""
    task = asyncio.create_task(p.apply_calibration())
    keep = await sent_next(sent, "extrusion_cali_set")
    p._apply({"print": {**keep, "result": "success"}})
    await task
    return keep


def measured(p: BambuPrinter, sent: list[dict], target: str, rows: list[dict]):
    async def run():
        await started(p, sent, target)
        run_report(p)
        finish(p)
        result_reply(p, rows, nozzle_diameter="0.6")
    return run()


def test_another_clients_reply_under_the_same_sequence_id_is_no_answer():
    """Replies go to every client: one under the pending sequence id and command that repeats something else (a list
    for 0.4 on this 0.6 nozzle, an assignment of another entry) is not the answer AMPI waits for."""
    def read(p, cmd, keep):
        p._apply({"print": {"command": "extrusion_cali_get", "sequence_id": cmd["sequence_id"], "result": "success",
                            "nozzle_diameter": "0.4", "filaments": [{**e, "cali_idx": 999} for e in entries_for(keep)]}})
        p._apply({"print": {"command": "extrusion_cali_get", "sequence_id": cmd["sequence_id"], "result": "success",
                            "nozzle_diameter": "0.6", "filaments": entries_for(keep)}})
    selects = []

    def select(p, cmd):
        selects.append(cmd)
        p._apply({"print": {**cmd, "cali_idx": 999, "result": "fail"}})
        p._apply({"print": {**cmd, "result": "success"}})
    result, error = keep_with(read, select)
    assert error is None and sorted(s["cali_idx"] for s in selects) == [7000, 7001]
    assert all(not r["text"] for r in result["rows"])


def test_another_clients_keep_answer_under_the_same_sequence_id_is_no_answer(monkeypatch):
    monkeypatch.setattr(bambu, "SLOT_ACK_S", 0.05)

    async def scenario():
        p, sent = printer()
        await measured(p, sent, "1-3", [row(2, "0.020")])
        task = asyncio.create_task(p.apply_calibration())
        keep = await sent_next(sent, "extrusion_cali_set")
        p._apply({"print": {**keep, "nozzle_diameter": "0.4", "result": "success"}})
        with pytest.raises(PrinterError, match="did not confirm"):
            await task
        return p.state.calibration_result
    assert asyncio.run(scenario())["applied"] is False


def test_no_print_starts_while_a_keep_waits_and_one_started_elsewhere_stops_the_assignment():
    from ampi import policy

    async def scenario():
        p, sent = printer(lists=False)
        await measured(p, sent, "1-3", [row(2, "0.020")])
        task = asyncio.create_task(p.apply_calibration())
        keep = await sent_next(sent, "extrusion_cali_set")
        refusal = policy.refusal(p.state, "start_print", None, lock=None, now=time.time())
        p._apply({"print": {**keep, "result": "success"}})
        read = await sent_next(sent, "extrusion_cali_get")
        p._apply({"print": {"gcode_state": "RUNNING", "gcode_file": "model.gcode", "subtask_name": "model"}})
        p._apply({"print": {"command": "extrusion_cali_get", "sequence_id": read["sequence_id"], "result": "success",
                            "nozzle_diameter": "0.6", "filaments": entries_for(keep)}})
        with pytest.raises(PrinterError, match="not assigned to AMS 1 · 3"):
            await task
        return refusal, commands(sent, "extrusion_cali_sel"), p.state
    refusal, selects, state = asyncio.run(scenario())
    assert "busy" in refusal and selects == []
    assert state.status == "printing" and state.calibration_result["applied"] is True
    assert state.calibration_result["rows"][0]["text"] == bambu_cali.NOT_ASSIGNED_ROW


def test_a_lost_connection_after_the_keep_names_the_slots_to_choose():
    async def scenario():
        p, sent = printer(lists=False)
        await measured(p, sent, "1-3", [row(2, "0.020")])
        task = asyncio.create_task(p.apply_calibration())
        keep = await sent_next(sent, "extrusion_cali_set")
        p._connected = False
        p._apply({"print": {**keep, "result": "success"}})
        with pytest.raises(PrinterError, match="not assigned to AMS 1 · 3"):
            await task
        return p.state.calibration_result
    result = asyncio.run(scenario())
    assert result["applied"] is True and result["rows"][0]["text"] == bambu_cali.NOT_ASSIGNED_ROW


def test_keep_without_an_answer_to_an_assignment_names_that_slot(monkeypatch):
    monkeypatch.setattr(bambu, "SLOT_ACK_S", 0.05)

    def read(p, cmd, keep):
        p._apply({"print": {"command": "extrusion_cali_get", "sequence_id": cmd["sequence_id"], "result": "success",
                            "nozzle_diameter": "0.6", "filaments": entries_for(keep)}})

    def select(p, cmd):
        if cmd["tray_id"] != 2:
            p._apply({"print": {**cmd, "result": "success"}})
    result, error = keep_with(read, select)
    assert error and "AMS 1 · 3" in error and "AMS 1 · 1" not in error
    assert [(r["target"], r["text"]) for r in result["rows"]] == [("1-1", ""), ("1-3", bambu_cali.NOT_ASSIGNED_ROW)]


def test_a_slot_holding_another_filament_by_now_is_not_assigned():
    async def scenario():
        p, sent = printer()
        await measured(p, sent, "1-1,1-3", [row(0, "0.030"), row(2, "0.020")])
        p._apply({"print": {"ams": {"ams": [{"id": "0", "tray": [
            {"id": "2", "tray_type": "PETG", "tray_info_idx": "GFG99", "tray_color": "FFFFFFFF"}]}]}}})
        with pytest.raises(PrinterError, match="not assigned to AMS 1 · 3"):
            await keep_answered(p, sent)
        return commands(sent, "extrusion_cali_sel")
    assert [s["tray_id"] for s in asyncio.run(scenario())] == [0]


def test_a_print_after_an_a1_minis_calibration_ends_as_a_print():
    p, sent = printer(a1_with_ams_lite(), model="a1mini", name="A1 mini")
    p._apply({"print": {"gcode_state": "IDLE", "gcode_file": "auto_filament_cali.gcode",
                        "subtask_name": "auto_filament_cali.gcode"}})
    p._apply({"print": {"gcode_state": "RUNNING"}})
    p._apply({"print": {"gcode_state": "FINISH", "gcode_file": ""}})
    assert p.state.status == "standby"
    p._apply({"print": {"gcode_state": "RUNNING"}})             # a print whose reports do not name its file
    assert p.state.status == "printing"
    p._apply({"print": {"gcode_state": "FINISH", "gcode_file": ""}})
    assert p.state.status == "complete"


def test_keep_uses_the_runs_nozzle_diameter():
    async def scenario():
        p, sent = printer()
        await measured(p, sent, "1-3", [row(2, "0.020")])
        p._apply({"print": {"nozzle_diameter": "0.4"}})        # reported before the keep: not the run's
        keep = await keep_answered(p, sent)
        return keep, commands(sent, "extrusion_cali_get") + commands(sent, "extrusion_cali_sel")
    keep, asked = asyncio.run(scenario())
    assert keep["nozzle_diameter"] == "0.6" and [m["nozzle_diameter"] for m in asked] == ["0.6", "0.6"]


def test_keep_of_an_a1_minis_external_spool_assigns_it_by_its_number_in_the_reports():
    async def scenario():
        report = a1mini_report(vt_tray={"id": "254", "tray_type": "PLA", "tray_info_idx": "GFL99",
                                        "tray_color": "FFFFFFFF"})
        p, sent = printer(report, model="a1mini", name="A1 mini")
        await started(p, sent, "ext", "textured_pei")
        p._apply({"print": {"gcode_state": "IDLE", "gcode_file": "auto_filament_cali.gcode",
                            "subtask_name": "auto_filament_cali.gcode"}})
        p._apply({"print": {"gcode_state": "RUNNING"}})
        p._apply({"print": {"gcode_state": "FINISH", "gcode_file": ""}})
        result_reply(p, [{"tray_id": 0, "filament_id": "GFL99", "setting_id": "GFSL99", "k_value": 0.02,
                          "n_coef": 1, "confidence": 0}], nozzle_diameter="0.4")
        keep = await keep_answered(p, sent)
        return keep, commands(sent, "extrusion_cali_sel"), p.state.calibration_result
    keep, selects, result = asyncio.run(scenario())
    f = keep["filaments"][0]
    assert (f["tray_id"], f["ams_id"], f["slot_id"], f["name"]) == (0, 255, 0, "AMPI PLA ext")
    assert [(s["tray_id"], s["ams_id"], s["slot_id"]) for s in selects] == [(254, 255, 0)]
    assert result["applied"] is True and not result["rows"][0]["text"]


def test_the_list_entry_must_have_the_kept_filament_the_nearest_value_and_a_real_index():
    kept = {"filament_id": "GFA01", "setting_id": "GFSL99", "name": "AMPI PLA 1-3", "k_value": "0.0200"}
    same = {"setting_id": "GFSL99", "name": "AMPI PLA 1-3"}
    other_filament = {**same, "filament_id": "GFG99", "k_value": "0.0200", "cali_idx": 1}
    farther = {**same, "filament_id": "GFA01", "k_value": "0.0204", "cali_idx": 2}
    nearer = {**same, "filament_id": "GFA01", "k_value": "0.0201", "cali_idx": 3}
    no_index = {**same, "filament_id": "GFA01", "k_value": "0.0200", "cali_idx": -1}
    assert bambu_cali.kept_entry(kept, [other_filament, farther, no_index, nearer]) is nearer
    assert bambu_cali.kept_entry(kept, [other_filament, no_index]) is None
    # the A1 mini's second keep (2026-12-24): entry 860 overwritten with the new value, shortened
    second = {"filament_id": "GFL96", "setting_id": "GFSL96_00", "name": "AMPI PLA 1-2", "k_value": "0.041582"}
    entry = {**second, "k_value": "0.04158", "cali_idx": 860}
    assert bambu_cali.kept_entry(second, [entry]) is entry


def test_a_row_name_gets_the_slot_too():
    chosen = [{"id": "1-1", "label": "AMS 1 · 1", "unit": 0, "tray": 0, "tray_type": "PLA"},
              {"id": "1-3", "label": "AMS 1 · 3", "unit": 0, "tray": 2, "tray_type": "PLA"}]
    raw_ok = [{**row(0, "0.03", name="Generic PLA"), bambu_cali.ROW_SLOT: 0},
              {**row(2, "0.02", name="Generic PLA"), bambu_cali.ROW_SLOT: 2}]
    assert [f["name"] for f in bambu_cali.build_set_filaments(raw_ok, chosen, "0.6")] == ["Generic PLA 1-1",
                                                                                         "Generic PLA 1-3"]
    # one row alone too: a later run of the same name and filament in another slot would overwrite it on an A1 mini
    assert [f["name"] for f in bambu_cali.build_set_filaments(raw_ok[:1], chosen, "0.6")] == ["Generic PLA 1-1"]
    assert [f["name"] for f in bambu_cali.build_set_filaments(
        [{**raw_ok[0], "name": "Generic PLA 1-1"}], chosen, "0.6")] == ["Generic PLA 1-1"]


def test_only_success_or_no_result_counts_as_taken():
    answers = ("success", "SUCCESS", "", None, "fail", "error")
    assert [bambu_cali.refused({"result": r}) for r in answers] == [False, False, False, False, True, True]


# --- Round 4 of the review (2026-12-24) ------------------------------------------------------------------------------
def test_another_clients_list_for_one_filament_under_the_same_sequence_id_is_no_answer():
    def read(p, cmd, keep):
        p._apply({"print": {"command": "extrusion_cali_get", "sequence_id": cmd["sequence_id"], "result": "success",
                            "filament_id": "GFA01", "nozzle_diameter": "0.6", "filaments": []}})
        p._apply({"print": {"command": "extrusion_cali_get", "sequence_id": cmd["sequence_id"], "result": "success",
                            "filament_id": "", "nozzle_diameter": "0.6", "filaments": entries_for(keep)}})

    def select(p, cmd):
        p._apply({"print": {**cmd, "result": "success"}})
    result, error = keep_with(read, select)
    assert error is None


def test_another_material_under_the_same_rfid_id_is_not_assigned():
    async def scenario():
        p, sent = printer()
        await measured(p, sent, "1-3", [row(2, "0.020")])
        p._apply({"print": {"ams": {"ams": [{"id": "0", "tray": [
            {"id": "2", "tray_type": "PETG", "tray_info_idx": "GFA01", "tray_color": "FFFFFFFF"}]}]}}})
        with pytest.raises(PrinterError, match="not assigned to AMS 1 · 3"):
            await keep_answered(p, sent)
        return commands(sent, "extrusion_cali_sel")
    assert asyncio.run(scenario()) == []


def test_after_a_new_login_an_end_without_its_file_goes_by_name_again():
    p, sent = printer(a1_with_ams_lite(), model="a1mini", name="A1 mini")
    p._apply({"print": {"gcode_state": "RUNNING", "gcode_file": "model.gcode", "subtask_name": "model"}})
    p._apply({"print": {"gcode_state": "FINISH"}})
    assert p._last_job_cali is False
    p._client = SimpleNamespace(subscribe=lambda topic: None, publish=p._client.publish)
    p._on_connect(p._client, None, None, SimpleNamespace(is_failure=False))
    # a calibration ran on the screen while AMPI was away: the first report after the login is its end
    p._apply({"print": {"gcode_state": "FINISH", "gcode_file": "", "subtask_name": "auto_filament_cali.gcode"}})
    assert p.state.status == "standby" and p.state.filename == ""


def test_a_start_or_a_result_answered_with_another_refusal_than_fail_is_refused():
    async def start():
        p, sent = printer()
        task = asyncio.create_task(p.calibrate("flow_dynamics", "1-3", plate="textured_pei"))
        cmd = await sent_next(sent, "extrusion_cali")
        p._apply({"print": {**cmd, "result": "error", "reason": "busy"}})
        with pytest.raises(PrinterError, match="busy"):
            await task
        return p
    assert asyncio.run(start()).state.calibration is None

    async def fetch():
        p, sent = printer()
        await started(p, sent, "1-3")
        run_report(p)
        finish(p)
        result_reply(p, [row(2, "0.020")], nozzle_diameter="0.6", result="error", reason="busy")
        return p.state.calibration_result
    result = asyncio.run(fetch())
    assert not result["ok"] and not result["applyable"] and "busy" in result["rows"][0]["text"]


def test_a_job_named_before_it_runs_stops_the_assignment():
    async def scenario():
        p, sent = printer(lists=False)
        await measured(p, sent, "1-3", [row(2, "0.020")])
        task = asyncio.create_task(p.apply_calibration())
        keep = await sent_next(sent, "extrusion_cali_set")
        p._apply({"print": {**keep, "result": "success"}})
        read = await sent_next(sent, "extrusion_cali_get")
        p._apply({"print": {"gcode_state": "IDLE", "gcode_file": "model.gcode", "subtask_name": "model"}})
        p._apply({"print": {"command": "extrusion_cali_get", "sequence_id": read["sequence_id"], "result": "success",
                            "nozzle_diameter": "0.6", "filaments": entries_for(keep)}})
        with pytest.raises(PrinterError, match="not assigned"):
            await task
        return commands(sent, "extrusion_cali_sel")
    assert asyncio.run(scenario()) == []


async def sent_again(sent: list[dict], command: str, before: dict, seconds: float = 5.0) -> dict:
    """The next `command` after `before` (another sequence id), waiting in real time: a repeat follows a timeout."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        last = sent[-1]["print"] if sent else {}
        if last.get("command") == command and last.get("sequence_id") != before["sequence_id"]:
            return last
        await asyncio.sleep(0.01)
    raise AssertionError(f"{command} was not sent again")


def test_an_unanswered_list_read_and_assignment_are_asked_once_more(monkeypatch):
    monkeypatch.setattr(bambu, "SLOT_ACK_S", 0.05)

    async def scenario():
        p, sent = printer(lists=False)
        await measured(p, sent, "1-3", [row(2, "0.020")])
        task = asyncio.create_task(p.apply_calibration())
        keep = await sent_next(sent, "extrusion_cali_set")
        p._apply({"print": {**keep, "result": "success"}})
        first = await sent_next(sent, "extrusion_cali_get")
        again = await sent_again(sent, "extrusion_cali_get", first)     # unanswered: asked again
        p._apply({"print": {"command": "extrusion_cali_get", "sequence_id": again["sequence_id"], "result": "success",
                            "nozzle_diameter": "0.6", "filaments": entries_for(keep)}})
        select = await sent_next(sent, "extrusion_cali_sel")
        retry = await sent_again(sent, "extrusion_cali_sel", select)
        p._apply({"print": {**retry, "result": "success"}})
        await task
        return p.state.calibration_result
    result = asyncio.run(scenario())
    assert result["applied"] is True and not result["rows"][0]["text"]


def test_the_external_spool_is_kept_as_ams_unit_255_whatever_its_row_says():
    chosen = [{"id": "ext", "label": "External spool", "unit": 255, "tray": 0, "tray_type": "PLA",
               "tray_info_idx": "GFL99"}]
    raw_ok = [{"tray_id": 0, "ams_id": 254, "slot_id": 0, "filament_id": "GFL99", "k_value": "0.02",
               bambu_cali.ROW_SLOT: 255}]
    [f] = bambu_cali.build_set_filaments(raw_ok, chosen, "0.4")
    assert (f["ams_id"], bambu_cali.kept_slot(f)) == (255, "ext")


def test_the_external_spool_takes_only_a_single_row_naming_its_filament():
    chosen = [{"id": "ext", "label": "External spool", "unit": 255, "tray": 0, "tray_type": "PLA",
               "tray_info_idx": "GFL99"}]
    run = {"kind": "flow_dynamics", "label": "Flow dynamics", "chosen": chosen}
    unnamed = {"tray_id": 0, "k_value": "0.020", "confidence": 0}
    named = {**unnamed, "filament_id": "GFL99"}
    for rows in ([unnamed], [named, {**named, "k_value": "0.030"}], [{**named, "tray_id": 1}, named]):
        result, raw_ok = bambu_cali.build_result(run, rows, "cool", 1.0)
        assert raw_ok == [] and [r["text"] for r in result["rows"]] == [bambu_cali.NO_ROW]


def test_a_tie_in_the_list_goes_to_the_same_coefficient_then_to_the_newest_entry():
    kept = {"filament_id": "GFA01", "setting_id": "GFSL99", "name": "AMPI PLA 1-3", "k_value": "0.0200",
            "n_coef": "1.4"}
    same = {"filament_id": "GFA01", "setting_id": "GFSL99", "name": "AMPI PLA 1-3", "k_value": "0.0200"}
    old_n = {**same, "n_coef": "1.0", "cali_idx": 9}
    kept_n = {**same, "n_coef": "1.4", "cali_idx": 5}
    newer = {**same, "n_coef": "1.4", "cali_idx": "7.0"}
    assert bambu_cali.kept_entry(kept, [old_n, kept_n]) is kept_n
    assert bambu_cali.kept_entry(kept, [old_n, kept_n, newer]) is newer
    assert bambu_cali.entry_index(newer) == 7


def test_a1_minis_second_keep_assigns_the_overwritten_entry():
    """The hardware test of 2026-12-24, second run on the same A1 mini: K 0.041582 kept under the same name and
    filament overwrote entry 860 ("0.04158"); AMPI assigned 860 again."""
    async def keep_run(p, sent, k_measured, k_listed):
        await started(p, sent, "1-2", "high_temp")
        p._apply({"print": {"gcode_state": "IDLE", "gcode_file": "auto_filament_cali.gcode",
                            "subtask_name": "auto_filament_cali.gcode"}})
        p._apply({"print": {"gcode_state": "RUNNING"}})
        p._apply({"print": {"gcode_state": "FINISH", "gcode_file": ""}})
        result_reply(p, [{"tray_id": 1, "filament_id": "GFL96", "setting_id": "GFSL96_00", "k_value": k_measured,
                          "n_coef": 1, "confidence": 0}], nozzle_diameter="0.4")
        task = asyncio.create_task(p.apply_calibration())
        keep = await sent_next(sent, "extrusion_cali_set")
        p._apply({"print": {**keep, "reason": "success", "result": "success"}})
        read = await sent_next(sent, "extrusion_cali_get")
        p._apply({"print": {"command": "extrusion_cali_get", "filament_id": "", "nozzle_diameter": "0.4",
                            "sequence_id": read["sequence_id"], "reason": "success", "result": "success",
                            "filaments": [{"setting_id": "GFSL96_00", "filament_id": "GFL96", "name": "AMPI PLA 1-2",
                                           "k_value": k_listed, "n_coef": "1", "cali_idx": 860,
                                           "is_history_setting": False}]}})
        select = await sent_next(sent, "extrusion_cali_sel")
        p._apply({"print": {**select, "reason": "success", "result": "success"}})
        await task
        return keep, select

    async def scenario():
        p, sent = printer(a1_with_ams_lite(), model="a1mini", name="A1 mini", lists=False)
        first = await keep_run(p, sent, 0.041358016431331635, "0.04135")
        second = await keep_run(p, sent, 0.041582, "0.04158")
        return first, second, p.state.calibration_result
    (keep1, sel1), (keep2, sel2), result = asyncio.run(scenario())
    assert keep1["filaments"][0]["name"] == keep2["filaments"][0]["name"] == "AMPI PLA 1-2"
    assert keep2["filaments"][0]["k_value"] == "0.041582" and sel1["cali_idx"] == sel2["cali_idx"] == 860
    assert result["applied"] is True and not result["rows"][0]["text"]


def test_a_job_running_under_the_old_names_stops_the_assignment():
    async def scenario():
        p, sent = printer(lists=False)
        await measured(p, sent, "1-3", [row(2, "0.020")])
        task = asyncio.create_task(p.apply_calibration())
        keep = await sent_next(sent, "extrusion_cali_set")
        p._apply({"print": {**keep, "result": "success"}})
        read = await sent_next(sent, "extrusion_cali_get")
        p._apply({"print": {"gcode_state": "RUNNING"}})       # names nothing new, but runs
        p._apply({"print": {"command": "extrusion_cali_get", "sequence_id": read["sequence_id"], "result": "success",
                            "nozzle_diameter": "0.6", "filaments": entries_for(keep)}})
        with pytest.raises(PrinterError, match="not assigned"):
            await task
        return commands(sent, "extrusion_cali_sel")
    assert asyncio.run(scenario()) == []
