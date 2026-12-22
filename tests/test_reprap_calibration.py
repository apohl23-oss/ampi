"""RepRapFirmware: questions (M291 boxes answered with M292), macros (M98) and calibrations (M303, G29 S0, G32,
M500), ADR 0004 and 0005. The G-codes follow Duet Web Control 3.6 (MessageBoxDialog.vue) and RepRapFirmware 3.5
(Heat.cpp TuneHeater, Heater.cpp StartAutoTune, GCodes.cpp WriteConfigOverrideFile)."""

import asyncio
import copy
import time

import pytest

from ampi.i18n import set_language
from ampi.printers.base import PrinterError, check_prompt_answer
from ampi.printers.reprap import (RepRapPrinter, map_model, prompt_code, rrf_calibrations, rrf_prompt,
                                  tune_targets)
from tests.test_reprap import FakeDuet, duet_model, mapped, with_duet


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")     # the assertions below match the English texts
    set_language("en")
    yield
    set_language("de")


def calibratable(**extra):
    """The idle tool changer of test_reprap with heater limits and models, a probe, a probe grid and cold heaters."""
    model = duet_model()
    for heater, limit in zip(model["heat"]["heaters"], (120, 285, 285, 80)):
        heater.update(max=limit, state="off", current=24.0,
                      model={"enabled": True, "heatingRate": 2.4, "coolingRate": 0.25, "deadTime": 5.5})
    model["sensors"]["probes"] = [{"type": 9}]
    model["move"]["axes"][2]["homed"] = True
    model["move"]["compensation"] = {"type": "none", "meshDeviation": None,
                                     "probeGrid": {"axes": ["X", "Y"], "mins": [10, 10], "maxs": [290, 190],
                                                   "spacings": [40, 40], "radius": 0}}
    model["move"]["calibration"] = {"final": None, "initial": None}
    model.update(extra)
    return model


def driver(model=None, system=("config.g", "bed.g", "homeall.g"), mode="standalone"):
    """A connected driver without HTTP: gcode() collects the codes."""
    printer = RepRapPrinter({"id": "duet", "name": "Duet", "type": "reprap", "host": "192.168.1.50"}, lambda s: None)
    printer.mode, printer.object_model, printer._system_files = mode, model or calibratable(), list(system)
    printer.codes = []
    printer.release = asyncio.Event()
    printer.reply = ""

    async def gcode(code, timeout=None):
        printer.codes.append(code)
        if mode == "sbc" and timeout:
            await printer.release.wait()
            if printer.reply.startswith("Error"):
                raise PrinterError(printer.reply)
        return ""

    async def poll():
        printer.polls += 1                   # the object model is the test's: nothing to read

    printer.polls = 0
    printer.gcode, printer.poll = gcode, poll
    printer.refresh()
    return printer


def box(mode, **fields):
    return {"mode": mode, "seq": 7, "title": "Plate", "message": "Is the plate clear?", "cancelButton": False,
            "choices": None, "default": None, "min": None, "max": None, "timeout": 0, **fields}


# --- Questions ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("mode, kind", [(0, "info"), (1, "info"), (2, "ok"), (3, "ok_cancel"), (4, "choice"),
                                        (5, "int"), (6, "float"), (7, "text")])
def test_every_box_mode_is_a_question(mode, kind):
    prompt = rrf_prompt(box(mode, choices=["PLA", "PETG"] if mode == 4 else None))
    assert prompt["id"] == "7" and prompt["kind"] == kind
    assert (prompt["title"], prompt["message"]) == ("Plate", "Is the plate clear?")
    assert prompt["choices"] == (["PLA", "PETG"] if mode == 4 else [])


def test_box_fields_and_no_box():
    assert rrf_prompt(None) is None and rrf_prompt({"mode": 2}) is None and rrf_prompt(box(9)) is None
    prompt = rrf_prompt(box(5, min=0, max=10, default=3, cancelButton=True))
    assert (prompt["min"], prompt["max"], prompt["default"], prompt["cancel"]) == (0.0, 10.0, 3, True)
    state = mapped(duet_model(messageBox=box(3)))
    assert state.prompt["kind"] == "ok_cancel" and state.can_run_macros
    assert any("Is the plate clear?" in a.text for a in state.alerts)       # still announced as before
    assert mapped(duet_model()).prompt is None


@pytest.mark.parametrize("kind, answer, code", [
    ("ok", "ok", "M292 S7"), ("info", "ok", "M292 S7"), ("ok_cancel", "cancel", "M292 P1 S7"),
    ("choice", 1, "M292 R{1} S7"), ("int", 5, "M292 R{5} S7"), ("float", 2.5, "M292 R{2.5} S7"),
    ("text", 'PLA "matt" it\'s', 'M292 R{"PLA ""matt"" it\'\'s"} S7'), ("text", "ok", 'M292 R{"ok"} S7'),
    ("text", "cancel", "M292 P1 S7"),
])
def test_answers_are_sent_as_duet_web_control_sends_them(kind, answer, code):
    assert prompt_code("7", kind, answer) == code


def test_answer_prompt_checks_the_question_shown_now():
    async def scenario():
        printer = driver(calibratable(state={**duet_model()["state"], "messageBox": box(4, choices=["a", "b"])}))
        answer = check_prompt_answer(printer.state, "7", 1)
        await printer.answer_prompt("7", answer)
        assert printer.codes == ["M292 R{1} S7"] and printer.polls == 1     # read again right before
        with pytest.raises(PrinterError, match="no longer asks"):
            await printer.answer_prompt("6", 0)

    asyncio.run(scenario())


def test_an_answer_in_sbc_mode_does_not_wait_for_the_box():
    async def scenario():
        printer = driver(calibratable(state={**duet_model()["state"], "messageBox": box(2)}), mode="sbc")

        async def slow(code, timeout=None):
            printer.codes.append(code)
            await asyncio.sleep(3600)

        printer.gcode = slow
        printer.poll = driver().poll
        import ampi.printers.reprap as reprap
        before, reprap.ANSWER_TIMEOUT_S = reprap.ANSWER_TIMEOUT_S, 0.01
        try:
            await printer.answer_prompt("7", "ok")
        finally:
            reprap.ANSWER_TIMEOUT_S = before
        assert printer.codes == ["M292 S7"]

    asyncio.run(scenario())


# --- Macros ---------------------------------------------------------------------------------------------------
def test_macros_are_listed_and_started_with_m98():
    fake = FakeDuet()
    fake.model["directories"] = {"macros": "0:/macros/", "system": "0:/sys/"}
    fake.files["0:/macros"] = [{"type": "f", "name": "Z-Home.g"}, {"type": "d", "name": "teile"},
                               {"type": "f", "name": "bedheizen"}, {"type": "f", "name": ".hidden.g"}]
    fake.files["0:/macros/teile"] = [{"type": "f", "name": "rein.g"}, {"type": "d", "name": "tiefer"}]

    async def scenario(printer):
        await printer.connect()
        await printer.load()
        printer.refresh()
        macros = await printer.list_macros()
        assert macros == [{"id": "0:/macros/bedheizen", "label": "bedheizen"},
                          {"id": "0:/macros/Z-Home.g", "label": "Z-Home"},
                          {"id": "0:/macros/teile/rein.g", "label": "teile/rein"}]
        await printer.run_macro("0:/macros/teile/rein.g")
        for wrong in ("0:/sys/config.g", "0:/macros/../sys/config.g", '0:/macros/a".g', "0:/macros/", ""):
            with pytest.raises(PrinterError, match="macro folder"):
                await printer.run_macro(wrong)
        return fake.codes

    assert with_duet(fake, scenario) == ['M98 P"0:/macros/teile/rein.g"']


# --- What is offered ------------------------------------------------------------------------------------------
def test_heater_targets_respect_limit_and_temperature_now():
    model = calibratable()
    targets = [t["id"] for t in tune_targets(model)]
    # tools first with M303 T (the tool's fans), then bed (limit 120) and chamber (limit 80) with M303 H
    assert targets == ["T0@210", "T0@240", "T0@270", "T1@210", "T1@240", "T1@270", "H0@60", "H0@80", "H0@100",
                       "H3@45", "H3@60"]
    assert tune_targets(model)[0]["label"] == "Head 1 · 210 °C"
    model["heat"]["heaters"][0]["max"] = 110            # 100 °C is too close to the limit
    model["heat"]["heaters"][3]["current"] = 25.0       # 45 °C is not more than 20 °C above the chamber now
    model["heat"]["heaters"][2]["state"] = "fault"
    targets = [t["id"] for t in tune_targets(model)]
    assert "H0@100" not in targets and "H0@80" in targets and "H3@45" not in targets
    assert not any(t.startswith("T1@") for t in targets)


def test_bed_mesh_needs_probe_and_grid_and_levelling_a_bed_g():
    model = calibratable()
    assert [c.kind for c in rrf_calibrations(model, ["bed.g"])] == ["heater_tune", "bed_mesh", "bed_level"]
    assert [c.kind for c in rrf_calibrations(model, ["config.g"])] == ["heater_tune", "bed_mesh"]
    assert [c.kind for c in rrf_calibrations(model, None)] == ["heater_tune", "bed_mesh"]
    grid = model["move"]["compensation"]["probeGrid"]
    grid["spacings"] = [0, 40]
    assert [c.kind for c in rrf_calibrations(model, ["bed.g"])] == ["heater_tune", "bed_level"]
    model["sensors"]["probes"] = [{"type": 0}]
    assert [c.kind for c in rrf_calibrations(model, ["bed.g"])] == ["heater_tune"]
    found = rrf_calibrations(calibratable(), ["bed.g"])
    assert (found[0].heats, found[0].moves, found[0].needs_apply) == (True, False, True)
    assert all(c.clear_plate and c.moves and not c.needs_apply for c in found[1:])
    assert "M501" in found[0].note


def test_nothing_is_offered_while_the_printer_works():
    printer = driver()
    assert [c.kind for c in printer.state.calibrations] == ["heater_tune", "bed_mesh", "bed_level"]
    for status in ("processing", "busy", "paused", "halted", "off"):
        printer.object_model["state"]["status"] = status
        printer.refresh()
        assert printer.state.calibrations == [], status


# --- Running --------------------------------------------------------------------------------------------------
def test_heater_tuning_runs_and_is_kept_with_m500():
    async def scenario():
        printer = driver()
        await printer.calibrate("heater_tune", "T0@240")
        assert printer.codes == ["M303 T0 S240"]
        entry = printer.state.calibration
        assert (entry["kind"], entry["target"], entry["target_label"]) == ("heater_tune", "T0@240", "Head 1 · 240 °C")
        assert entry["text"] == "Starting …" and printer.state.calibrations == []
        with pytest.raises(PrinterError, match="running already"):
            await printer.calibrate("bed_mesh", "")
        heater = printer.object_model["heat"]["heaters"][1]
        heater["state"] = "tuning"
        printer.refresh()
        assert printer.state.calibration["text"] == "Tuning Head 1 …"
        heater.update(state="off", model={**heater["model"], "heatingRate": 2.95, "deadTime": 4.85})
        printer.refresh()
        result = printer.state.calibration_result
        assert printer.state.calibration is None
        assert (result["ok"], result["value"], result["applyable"], result["applied"]) == (
            True, "heating 2.95 °C/s, dead time 4.85 s", True, False)
        assert [c.kind for c in printer.state.calibrations] == ["heater_tune", "bed_mesh", "bed_level"]
        await printer.apply_calibration()
        assert printer.codes[-1] == "M500"
        result = printer.state.calibration_result
        assert (result["applyable"], result["applied"]) == (False, True) and "M501" in result["text"]
        with pytest.raises(PrinterError, match="nothing|no calibration result"):
            await printer.apply_calibration()

    asyncio.run(scenario())


def test_tuning_that_ends_without_a_new_model_failed():
    async def scenario():
        printer = driver()
        await printer.calibrate("heater_tune", "H0@80")
        assert printer.codes == ["M303 H0 S80"]
        heater = printer.object_model["heat"]["heaters"][0]
        heater["state"] = "tuning"
        printer.refresh()
        heater["state"] = "off"                 # e.g. "Heater 0 tuning failed"
        printer.refresh()
        result = printer.state.calibration_result
        assert (result["ok"], result["applyable"], result["applied"]) == (False, False, False)
        assert "did not change" in result["text"]
        with pytest.raises(PrinterError):
            await printer.apply_calibration()

    asyncio.run(scenario())


def test_a_routine_the_printer_never_starts_fails_after_a_minute():
    async def scenario():
        printer = driver()
        await printer.calibrate("heater_tune", "T1@210")
        printer.refresh()
        assert printer.state.calibration is not None
        printer._run["since"] = time.time() - 61          # e.g. the firmware refused the target
        printer.refresh()
        assert printer.state.calibration is None
        assert "did not start" in printer.state.calibration_result["text"]

    asyncio.run(scenario())


def test_bed_mesh_homes_first_and_reports_the_deviation():
    async def scenario():
        model = calibratable()
        model["move"]["axes"][2]["homed"] = False
        printer = driver(model)
        await printer.calibrate("bed_mesh", "")
        assert printer.codes == ["G28\nG29 S0"]
        model["state"]["status"] = "busy"
        printer.refresh()
        assert printer.state.status == "busy" and printer.state.calibration["text"] == "Probing the bed …"
        model["state"]["status"] = "idle"           # the compensation type is not what tells: only the new values
        model["move"]["compensation"].update(meshDeviation={"deviation": 0.0523, "mean": 0.01})
        printer.refresh()
        result = printer.state.calibration_result
        assert (result["ok"], result["value"], result["applied"], result["applyable"]) == (
            True, "deviation 0.052 mm", True, False)
        assert result["text"] == "Saved as heightmap.csv."

    asyncio.run(scenario())


def test_bed_mesh_without_a_new_mesh_failed():
    async def scenario():
        printer = driver()
        await printer.calibrate("bed_mesh", "")
        assert printer.codes == ["G29 S0"]
        printer.object_model["state"]["status"] = "busy"
        printer.refresh()
        printer.object_model["state"]["status"] = "idle"     # e.g. the probe was not triggered
        printer.refresh()
        result = printer.state.calibration_result
        assert result["ok"] is False and "no new bed mesh" in result["text"]

    asyncio.run(scenario())


def test_bed_levelling_runs_bed_g_and_reports_the_final_deviation():
    async def scenario():
        printer = driver()
        await printer.calibrate("bed_level", "")
        assert printer.codes == ["G32"]
        printer.object_model["state"]["status"] = "busy"
        printer.refresh()
        assert printer.state.calibration["text"] == "Levelling the bed …"
        printer.object_model["state"]["status"] = "idle"
        printer.object_model["move"]["calibration"]["final"] = {"deviation": 0.012, "mean": 0.0}
        printer.refresh()
        result = printer.state.calibration_result
        assert (result["ok"], result["value"]) == (True, "deviation 0.012 mm")

    asyncio.run(scenario())


def test_an_emergency_stop_ends_the_routine():
    async def scenario():
        printer = driver()
        await printer.calibrate("bed_level", "")
        printer.object_model["state"]["status"] = "busy"
        printer.refresh()
        printer.object_model["state"]["status"] = "halted"
        printer.refresh()
        result = printer.state.calibration_result
        assert result["ok"] is False and "emergency stop" in result["text"]

    asyncio.run(scenario())


def test_calibrate_checks_the_request():
    async def scenario():
        printer = driver()
        with pytest.raises(PrinterError, match="not offered"):
            await printer.calibrate("heater_tune", "T0@300")
        with pytest.raises(PrinterError, match="not available"):
            await printer.calibrate("flow_dynamics", "")
        without = driver(system=("config.g",))
        with pytest.raises(PrinterError, match="not available"):
            await without.calibrate("bed_level", "")
        printing = driver()
        printing.object_model["state"]["status"] = "processing"
        printing.refresh()
        with pytest.raises(PrinterError, match="ready"):
            await printing.calibrate("heater_tune", "T0@240")
        assert printer.codes == without.codes == printing.codes == []

    asyncio.run(scenario())


def test_sbc_mode_follows_the_routine_and_reports_an_error_reply():
    async def scenario():
        printer = driver(mode="sbc")
        await printer.calibrate("bed_mesh", "")
        await asyncio.sleep(0)
        assert printer.codes == ["G29 S0"] and printer.state.calibration is not None
        printer.reply = "Error: G29: Z probe already triggered"
        printer.release.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        result = printer.state.calibration_result
        assert result["ok"] is False and "already triggered" in result["text"]
        assert printer._run is None and printer._run_task is None

    asyncio.run(scenario())


def test_stop_ends_only_amps_wait():
    async def scenario():
        printer = driver(mode="sbc")
        await printer.calibrate("bed_level", "")
        await asyncio.sleep(0)
        task = printer._run_task
        await printer.stop()
        assert task.cancelled() and printer._run_task is None

    asyncio.run(scenario())


def test_the_system_folder_is_read_once_per_connection():
    fake = FakeDuet()
    fake.model["directories"] = {"macros": "0:/macros/", "system": "0:/sys/"}
    fake.model["sensors"]["probes"] = [{"type": 5}]
    fake.files["0:/sys"] = [{"type": "f", "name": "config.g"}, {"type": "f", "name": "bed.g"}]

    async def scenario(printer):
        await printer.connect()
        await printer.load()
        await printer._read_system()
        printer.refresh()
        return printer._system_files, [c.kind for c in printer.state.calibrations]

    files, kinds = with_duet(fake, scenario)
    assert files == ["config.g", "bed.g"] and "bed_level" in kinds


def test_map_model_alone_offers_no_calibration():
    """Calibrations come from the driver (it follows the run); the pure mapping leaves them alone."""
    state = mapped(copy.deepcopy(calibratable()))
    assert state.calibrations == [] and state.calibration is None
    memo = {}
    map_model(state, calibratable(), memo)
    assert state.calibrations == []


# --- Found in review --------------------------------------------------------------------------------------------
def test_a_target_exactly_20_degrees_above_now_is_not_offered():
    model = calibratable()
    model["heat"]["heaters"][0]["current"] = 40.0          # the firmware refuses 60 °C (needs more than 20 °C)
    targets = [t["id"] for t in tune_targets(model)]
    assert "H0@60" not in targets and "H0@80" in targets


def test_levelling_counts_a_new_mesh_deviation_and_says_so_when_bed_g_measures_nothing():
    async def scenario():
        printer = driver()
        await printer.calibrate("bed_level", "")
        printer.object_model["state"]["status"] = "busy"
        printer.refresh()
        printer.object_model["state"]["status"] = "idle"
        printer.object_model["move"]["compensation"]["meshDeviation"] = {"deviation": 0.031, "mean": 0.0}
        printer.refresh()
        assert printer.state.calibration_result["value"] == "deviation 0.031 mm"
        await printer.calibrate("bed_level", "")
        printer.object_model["state"]["status"] = "busy"
        printer.refresh()
        printer.object_model["state"]["status"] = "idle"
        printer.refresh()
        result = printer.state.calibration_result
        assert result["ok"] is False and "bed.g may not measure one" in result["text"]

    asyncio.run(scenario())


def test_a_print_started_meanwhile_ends_the_following():
    async def scenario():
        printer = driver()
        await printer.calibrate("bed_mesh", "")
        printer.object_model["state"]["status"] = "processing"
        printer.refresh()
        result = printer.state.calibration_result
        assert result["ok"] is False and "A print started" in result["text"]

    asyncio.run(scenario())


def test_a_routine_that_never_ends_is_given_up_after_an_hour():
    async def scenario():
        printer = driver()
        await printer.calibrate("bed_level", "")
        printer.object_model["state"]["status"] = "busy"     # e.g. bed.g waits on a box nobody answers
        printer.refresh()
        printer._run["since"] = time.time() - 3601
        printer.refresh()
        result = printer.state.calibration_result
        assert result["ok"] is False and "60 minutes" in result["text"]

    asyncio.run(scenario())


def test_calibrate_reads_the_printer_again_and_refuses_during_a_preheat():
    async def scenario():
        printer = driver()

        async def started_meanwhile():
            printer.object_model["state"]["status"] = "processing"

        printer.poll = started_meanwhile
        with pytest.raises(PrinterError, match="ready"):
            await printer.calibrate("bed_mesh", "")
        warming = driver()
        warming.state.preheat = {"material": "PLA"}
        with pytest.raises(PrinterError, match="preheat"):
            await warming.calibrate("heater_tune", "T0@240")
        assert printer.codes == warming.codes == []

    asyncio.run(scenario())


def test_m500_reports_when_config_g_does_not_load_it():
    async def scenario():
        printer = driver(mode="sbc")
        await printer.calibrate("heater_tune", "T0@240")
        heater = printer.object_model["heat"]["heaters"][1]
        heater["state"] = "tuning"
        printer.refresh()
        heater.update(state="off", model={**heater["model"], "heatingRate": 3.1})
        printer.refresh()

        async def warns(code, timeout=None):
            printer.codes.append(code)
            return "Warning: No M501 command was executed in config.g"

        printer.gcode = warns
        await printer.apply_calibration()
        result = printer.state.calibration_result
        assert printer.codes[-1] == "M500"
        assert (result["applied"], result["applyable"]) == (False, False) and "no M501" in result["text"]

    asyncio.run(scenario())


def test_macros_need_a_ready_printer_and_a_proper_folder():
    async def scenario():
        printer = driver()
        printer.object_model["state"]["status"] = "processing"
        printer.refresh()
        with pytest.raises(PrinterError, match="ready"):
            await printer.run_macro("0:/macros/Z-Home.g")
        printer.object_model["directories"] = {"macros": "/"}      # a root that would match everything
        assert printer._macro_root() == "0:/macros"
        with pytest.raises(PrinterError, match="macro folder"):
            await printer.run_macro("/sys/config.g")
        assert printer.codes == []

    asyncio.run(scenario())


def test_a_missing_macro_folder_in_sbc_mode_is_an_empty_list():
    fake = FakeDuet(sbc=True)

    async def scenario(printer):
        await printer.connect()
        await printer.load()
        printer.refresh()
        return await printer.list_macros()

    assert with_duet(fake, scenario) == []
