"""More of what the printers report: the humidity in a Bambu AMS, the nozzle range each spool names (checked against
the file's temperatures), the Klipper hotend fans with their tachometer (watched by the monitor), and the Snapmaker
U1's filament feed errors, power loss and air purifier."""

import pytest

from ampi.config import DEFAULTS
from ampi.gcode_check import analyze
from ampi.model import Alert, Fan, Heater, PrinterState
from ampi.monitor import Monitor
from ampi.printers.bambu import ams_climate, map_report, nozzle_range
from ampi.printers.demo import DEMO_PRINTERS, DemoPrinter
from ampi.printers.moonraker import (build_fans, build_state, feed_alerts, feed_failures, heater_fans,
                                     power_loss_alert, purifier_summary, rfid_ranges, select_objects,
                                     subscribe_fields)
from tests.test_gcode import GOOD_BODY, ams, codes, orca_file

RULES = DEFAULTS["rules"]


# --- Bambu: AMS humidity and the trays' nozzle range ---------------------------------------------------------
def test_the_humidity_of_each_ams_with_a_sensor():
    units = [{"id": "0", "humidity": "2", "humidity_raw": "34", "temp": "28.6", "dry_time": 0},   # X1C's AMS
             {"id": "1", "humidity": "5", "humidity_raw": "0", "temp": "0.0", "dry_time": 0},    # AMS lite
             {"id": "128", "humidity_raw": "18", "temp": "45.0", "dry_time": 130},              # AMS HT drying
             {"id": "2", "humidity_raw": "x"}, "junk"]
    assert ams_climate(units) == [
        {"id": "0", "label": "AMS 1", "humidity_pct": 34, "temp_c": 28.6, "dry_min": 0},
        {"id": "128", "label": "AMS HT 1", "humidity_pct": 18, "temp_c": 45.0, "dry_min": 130}]


@pytest.mark.parametrize("tray, expected", [
    ({"nozzle_temp_min": "220", "nozzle_temp_max": "270"}, (220, 270)),
    ({"nozzle_temp_min": "0", "nozzle_temp_max": "0"}, (None, None)),          # the empty external spool
    ({"nozzle_temp_min": "260", "nozzle_temp_max": "220"}, (None, None)),
    ({"nozzle_temp_min": "x", "nozzle_temp_max": "230"}, (None, None)),
    ({}, (None, None)),
])
def test_the_nozzle_range_of_a_tray(tray, expected):
    assert nozzle_range(tray) == expected


def test_map_report_fills_both():
    state = PrinterState("x1c", "X1C", "bambu")
    report = {"nozzle_temper": 28, "bed_temper": 25, "gcode_state": "IDLE",
              "ams": {"ams": [{"id": "0", "humidity_raw": "34", "temp": "28.6", "tray": [
                  {"id": "0", "tray_type": "PETG", "nozzle_temp_min": "220", "nozzle_temp_max": "270"},
                  {"id": "1"}]}]},
              "vt_tray": {"tray_type": "TPU", "nozzle_temp_min": "200", "nozzle_temp_max": "240"}}
    map_report(state, report, "x1")
    assert state.ams[0]["humidity_pct"] == 34
    assert [(f.slot, f.nozzle_min, f.nozzle_max) for f in state.filaments] == [
        ("1-1", 220, 270), ("1-2", None, None), ("ext", 200, 240)]


# --- G-code check: the spool's nozzle range ------------------------------------------------------------------
def tray(material, low, high, i=1, loaded=False):
    return {"slot": str(i), "label": f"AMS 1 · {i}", "material": material, "color": "", "present": True,
            "loaded": loaded, "nozzle_min": low, "nozzle_max": high}


PLA = orca_file(GOOD_BODY, model="Bambu Lab X1 Carbon", types="PLA")        # printed at 215 °C


def test_a_spool_meant_for_hotter_printing_is_reported():
    report = analyze(PLA, "probe.gcode", {**ams(), "filaments": [tray("PLA", 220, 250)]})
    assert [f["text"] for f in report["findings"] if f["code"] == "spool_temp"] == [
        "Filament 1 wird mit 215 °C gedruckt, die Spule in AMS 1 · 1 (PLA) ist aber für 220–250 °C gedacht."]


def test_one_fitting_spool_is_enough_with_one_nozzle():
    report = analyze(PLA, "probe.gcode", {**ams(), "filaments": [tray("PLA", 220, 250), tray("PLA", 190, 230, 2)]})
    assert "spool_temp" not in codes(report)
    none = analyze(PLA, "probe.gcode", {**ams(), "filaments": [tray("PLA", 220, 250), tray("PLA", 225, 260, 2)]})
    assert [f["text"] for f in none["findings"] if f["code"] == "spool_temp"] == [
        "Filament 1 wird mit 215 °C gedruckt, aber keine der geladenen PLA-Spulen ist dafür gedacht "
        "(220–250 °C, 225–260 °C)."]


def test_no_range_or_another_material_says_nothing():
    for filaments in ([tray("PLA", None, None)], [tray("PETG", 230, 260)]):
        assert "spool_temp" not in codes(analyze(PLA, "probe.gcode", {**ams(), "filaments": filaments}))


def test_no_second_warning_when_the_temperature_is_off_anyway():
    hot = PLA.replace(b"S215", b"S280")                  # above the file's own range: temp_high already says it
    report = analyze(hot, "probe.gcode", {**ams(), "filaments": [tray("PLA", 190, 230)]})
    assert "temp_high" in codes(report) and "spool_temp" not in codes(report)


def test_a_head_printer_compares_with_the_spool_in_that_head():
    target = {"name": "U1", "kind": "moonraker", "nozzles": 4, "slots": 4, "nozzle_diameter": 0.4,
              "filaments": [{"slot": "0", "label": "Kopf 1", "material": "PLA", "present": True,
                             "nozzle_min": 220, "nozzle_max": 240}]}
    report = analyze(orca_file(GOOD_BODY, types="PLA"), "u1.gcode", target)
    assert any(f["code"] == "spool_temp" and "Kopf 1" in f["text"] for f in report["findings"])


# --- Klipper hotend fans -------------------------------------------------------------------------------------
U1_FANS = {"heater_fan e0_nozzle_fan": {"speed": 1.0, "rpm": 5400.0},
           "heater_fan e1_nozzle_fan": {"speed": 0.0, "rpm": 0.0},
           "heater_fan power_fan": {"speed": 0.0, "rpm": None}}


def test_the_heater_fans_are_shown_not_set():
    fans = heater_fans(U1_FANS, 4)
    assert [(f.id, f.label, f.rpm, f.hotend, f.settable) for f in fans] == [
        ("heater_fan e0_nozzle_fan", "Hotend-Lüfter Kopf 1", 5400.0, True, False),
        ("heater_fan e1_nozzle_fan", "Hotend-Lüfter Kopf 2", 0.0, True, False),
        ("heater_fan power_fan", "Power fan", None, False, False)]
    assert heater_fans({"heater_fan hotend_fan": {"speed": 1.0}}, 1)[0].label == "Hotend-Lüfter"


def test_the_heater_fans_come_after_the_others():
    fans = build_fans({"fan": {"speed": 0.5}, **U1_FANS}, ["extruder"], "extruder")
    assert [f.id for f in fans] == ["fan", "heater_fan e0_nozzle_fan", "heater_fan e1_nozzle_fan",
                                    "heater_fan power_fan"]


def test_the_new_objects_are_subscribed_with_few_fields():
    available = ["print_stats", "heater_fan e0_nozzle_fan", "filament_feed left", "power_loss_check",
                 "power_loss_check e0", "purifier", "filament_detect"]
    assert set(select_objects(available)) == set(available)
    assert subscribe_fields("power_loss_check e0") == subscribe_fields("power_loss_check") == ["power_loss_flag"]
    assert subscribe_fields("heater_fan e0_nozzle_fan") is None


def fan_state(speed, rpm, online=True):
    state = PrinterState("u1", "U1", "moonraker", online=online, status="printing")
    state.heaters = [Heater("extruder", "Kopf 1", "nozzle", 220.0, 220.0)]
    state.fans = [Fan("heater_fan e0_nozzle_fan", "Hotend-Lüfter Kopf 1", speed, settable=False, rpm=rpm,
                      hotend=True)]
    return state


def stalls(events):
    return [e for e in events if e.kind == "fan_stalled"]


def test_a_stopped_hotend_fan_is_reported_once():
    monitor, rules = Monitor(), {**RULES, "fan_watch": {"enabled": True, "after_s": 20, "action": "pause"}}
    assert not stalls(monitor.evaluate(fan_state(1.0, 5400.0), rules, now=0))          # seen turning
    assert not stalls(monitor.evaluate(fan_state(1.0, 0.0), rules, now=10))
    event, = stalls(monitor.evaluate(fan_state(1.0, 0.0), rules, now=31))
    assert event.severity == "critical" and event.action == "pause"
    assert event.text == ("U1: Hotend-Lüfter Kopf 1 ist eingeschaltet, dreht sich aber nicht. Das Filament kann "
                          "oberhalb der Düse weich werden und sie verstopfen.")
    assert not stalls(monitor.evaluate(fan_state(1.0, 0.0), rules, now=60))            # not again
    monitor.evaluate(fan_state(1.0, 5300.0), rules, now=70)                             # turns again
    monitor.evaluate(fan_state(1.0, 0.0), rules, now=80)
    assert stalls(monitor.evaluate(fan_state(1.0, 0.0), rules, now=101))


def test_a_tachometer_never_seen_turning_raises_no_alarm():
    monitor = Monitor()
    for now in (0, 30, 60, 600):
        assert not stalls(monitor.evaluate(fan_state(1.0, 0.0), RULES, now=now))


def test_a_fan_switched_off_or_a_rule_switched_off_says_nothing():
    monitor = Monitor()
    monitor.evaluate(fan_state(1.0, 5400.0), RULES, now=0)
    for now in (10, 40, 80):
        assert not stalls(monitor.evaluate(fan_state(0.0, 0.0), RULES, now=now))     # off: not turning is right
    off = {**RULES, "fan_watch": {"enabled": False}}
    monitor = Monitor()
    monitor.evaluate(fan_state(1.0, 5400.0), off, now=0)
    assert not stalls(monitor.evaluate(fan_state(1.0, 0.0), off, now=100))


def test_the_rule_is_on_by_default():
    assert DEFAULTS["rules"]["fan_watch"] == {"enabled": True, "after_s": 20, "action": "none"}
    assert DEFAULTS["announce"]["events"]["fan_stalled"] and DEFAULTS["announce"]["events"]["ams_humid"]


# --- AMS humidity in the monitor -----------------------------------------------------------------------------
def humid_state(pct):
    state = PrinterState("x1c", "X1C", "bambu", online=True, status="standby")
    state.ams = [{"id": "0", "label": "AMS 1", "humidity_pct": pct, "temp_c": 25.0, "dry_min": 0}]
    return state


def humid(events):
    return [e for e in events if e.kind == "ams_humid"]


def test_a_humid_ams_is_announced_when_it_crosses_the_limit():
    monitor = Monitor()
    assert not humid(monitor.evaluate(humid_state(34), RULES, now=0))
    event, = humid(monitor.evaluate(humid_state(41), RULES, now=10))
    assert event.severity == "info"
    assert event.text == "X1C: Im AMS 1 sind es 41 % Luftfeuchte. Trockenmittel wechseln oder trocknen."
    assert not humid(monitor.evaluate(humid_state(45), RULES, now=20))
    assert not humid(monitor.evaluate(humid_state(37), RULES, now=30))     # not 5 % below: still the same
    assert not humid(monitor.evaluate(humid_state(41), RULES, now=40))
    monitor.evaluate(humid_state(30), RULES, now=50)                       # new desiccant
    assert humid(monitor.evaluate(humid_state(42), RULES, now=60))


def test_a_humid_ams_at_startup_is_only_shown():
    monitor = Monitor()
    assert not humid(monitor.evaluate(humid_state(55), RULES, now=0))
    assert not humid(monitor.evaluate(humid_state(56), RULES, now=10))


# --- Snapmaker U1: feed errors, power loss, purifier, RFID ---------------------------------------------------
def feed(state="load_finish", error="ok", channel="extruder1"):
    return {"filament_feed left": {channel: {"module_exist": True, "filament_detected": True,
                                             "channel_state": state, "channel_error": error,
                                             "channel_error_state": "none", "channel_action_state": state}}}


def test_a_failed_feed_gets_its_reason():
    assert feed_failures(feed()) == {}
    assert feed_failures(feed("load_finish", "timeout")) == {}             # an old error, the channel works again
    assert feed_failures(feed("load_fail", "no_filament")) == {1: "kein Filament am Einlass"}
    assert feed_failures(feed("unload_fail", "brand_new")) == {1: "brand new"}


def test_the_feed_exception_gets_the_reason_and_none_is_doubled():
    raised = [Alert(key="525-1-12", level="critical", text="Filamentzuführung: feed error")]
    assert feed_alerts(feed("load_fail", "wheel_speed"), raised) == []
    assert raised[0].text == "Filamentzuführung an Kopf 2: das Filament dreht das Messrad nicht"
    added = feed_alerts(feed("load_fail", "wheel_speed"), [])
    assert [(a.key, a.level, a.text) for a in added] == [
        ("feed-1", "warn", "Filamentzuführung an Kopf 2: das Filament dreht das Messrad nicht")]


def test_a_power_loss_is_told_in_words():
    assert power_loss_alert({"power_loss_check": {"power_loss_flag": 0}}) is None
    assert power_loss_alert({"power_loss_check e2": {"power_loss_flag": 1}}).key == "power-loss"
    state = PrinterState("u1", "U1", "moonraker")
    build_state(state, {"webhooks": {"state": "shutdown", "state_message": "mcu: Power loss triggered"}})
    assert state.status == "error" and state.alerts[0].level == "critical"
    assert state.message == state.error == "Stromausfall: Der Drucker hat keine Netzspannung mehr und hat angehalten."


def test_the_purifier_only_when_attached():
    assert purifier_summary({"power_detected": False, "inner_fan_work_time": 0.0}) is None
    assert purifier_summary({"power_detected": True, "inner_fan_work_time": 45360.0}) == {"hours": 12.6}
    assert purifier_summary({"power_detected": True, "inner_fan_work_time": None}) == {"hours": None}


def test_the_rfid_tag_names_the_nozzle_range():
    blank = {"MAIN_TYPE": "NONE", "HOTEND_MIN_TEMP": 0, "HOTEND_MAX_TEMP": 0}
    tag = {"MAIN_TYPE": "PETG", "HOTEND_MIN_TEMP": 230, "HOTEND_MAX_TEMP": 260}
    assert rfid_ranges({"info": [blank, tag, {**tag, "HOTEND_MAX_TEMP": 9000}]}) == {1: (230, 260)}
    assert rfid_ranges(None) == {} and rfid_ranges({"info": "x"}) == {}
    state = PrinterState("u1", "U1", "moonraker")
    build_state(state, {"print_task_config": {"filament_type": ["PLA", "PETG"]},
                        "filament_detect": {"info": [blank, tag]}})
    assert [(f.nozzle_min, f.nozzle_max) for f in state.filaments] == [(None, None), (230, 260)]


def test_the_demo_shows_it_all():
    u1 = DemoPrinter(next(p for p in DEMO_PRINTERS if p["id"] == "demo-u1"), lambda s: None)
    u1.refresh()
    assert any(f.hotend and f.rpm for f in u1.state.fans)
    assert u1.state.filaments[0].nozzle_min == 190
    x1c = DemoPrinter(next(p for p in DEMO_PRINTERS if p["id"] == "demo-x1c"), lambda s: None)
    x1c.refresh()
    assert x1c.state.ams[0]["humidity_pct"] == 31
    assert {f.nozzle_min for f in x1c.state.filaments if f.material == "PLA"} == {190}
