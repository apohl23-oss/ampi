"""Regelwerk: Statuswechsel, Zeitgeber und einmalige Meldungen."""

import copy

from ampi.config import DEFAULTS
from ampi.model import Heater, PrinterState
from ampi.monitor import Monitor

RULES = copy.deepcopy(DEFAULTS["rules"])


def make(status="standby", **kw):
    s = PrinterState("u1", "U1", "moonraker", online=True, status=status, filename=kw.pop("filename", "box.gcode"))
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def kinds(events):
    return [e.kind for e in events]


def test_print_lifecycle():
    m = Monitor()
    assert m.evaluate(make("standby"), RULES, 0) == []
    assert kinds(m.evaluate(make("printing", progress=0.0, remaining_s=3600), RULES, 10)) == ["print_started"]
    assert kinds(m.evaluate(make("printing", progress=0.55, remaining_s=1500), RULES, 20)) == ["milestone"]
    assert m.evaluate(make("printing", progress=0.6, remaining_s=1400), RULES, 30) == []
    assert kinds(m.evaluate(make("paused", progress=0.6), RULES, 40)) == ["print_paused"]
    assert kinds(m.evaluate(make("printing", progress=0.6), RULES, 50)) == ["print_resumed"]
    events = m.evaluate(make("complete", progress=1.0, elapsed_s=3700), RULES, 60)
    assert kinds(events) == ["print_finished"]
    assert "box" in events[0].text and "1 Stunde 2 Minuten" in events[0].text


def test_startup_mid_print_is_silent():
    m = Monitor()
    assert m.evaluate(make("printing", progress=0.95), RULES, 0) == []
    # 50 und 90 % sind schon vorbei und werden nicht nachträglich angesagt
    assert m.evaluate(make("printing", progress=0.97), RULES, 10) == []


def test_offline_after_delay_and_back_online():
    m = Monitor()
    m.evaluate(make("printing", progress=0.1), RULES, 0)
    offline = make("offline")
    offline.online = False
    assert m.evaluate(offline, RULES, 10) == []
    events = m.evaluate(offline, RULES, 10 + RULES["offline_after_s"])
    assert kinds(events) == ["printer_offline"] and events[0].severity == "critical"
    assert m.evaluate(offline, RULES, 500) == []                      # nur einmal melden
    assert kinds(m.evaluate(make("printing", progress=0.2), RULES, 600)) == ["printer_online"]


def test_temperature_limit_triggers_action_once():
    m = Monitor()
    hot = make("printing", progress=0.3, heaters=[Heater("extruder", "Kopf 1", "nozzle", 312.0, 220.0)])
    m.evaluate(make("printing", progress=0.3), RULES, 0)
    events = m.evaluate(hot, RULES, 1)
    assert kinds(events) == ["temp_limit"] and events[0].action == "pause_heaters_off"
    assert m.evaluate(hot, RULES, 2) == []


def test_deviation_only_after_target_reached_and_delay():
    m = Monitor()
    m.evaluate(make("printing", progress=0.1), RULES, 0)
    heating = make("printing", progress=0.1, heaters=[Heater("heater_bed", "Bett", "bed", 30.0, 60.0)])
    assert m.evaluate(heating, RULES, 1) == []          # Aufheizen ist keine Abweichung
    reached = make("printing", progress=0.1, heaters=[Heater("heater_bed", "Bett", "bed", 59.0, 60.0)])
    m.evaluate(reached, RULES, 100)
    cold = make("printing", progress=0.2, heaters=[Heater("heater_bed", "Bett", "bed", 40.0, 60.0)])
    assert m.evaluate(cold, RULES, 110) == []
    events = m.evaluate(cold, RULES, 110 + RULES["temp_deviation"]["after_s"])
    assert kinds(events) == ["temp_warning"] and "zu kalt" in events[0].text


def test_heating_idle():
    m = Monitor()
    idle = make("standby", heaters=[Heater("extruder", "Kopf 1", "nozzle", 200.0, 200.0)])
    assert m.evaluate(idle, RULES, 0) == []
    events = m.evaluate(idle, RULES, RULES["heating_idle"]["after_min"] * 60 + 1)
    assert kinds(events) == ["heating_idle"]
    assert m.evaluate(idle, RULES, 99999) == []


def test_printer_alert_once_and_not_at_startup():
    from ampi.model import Alert
    m = Monitor()
    old = Alert("532-0-1", "critical", "Fremdkörper auf dem Druckbett erkannt")
    assert m.evaluate(make("printing", progress=0.1, alerts=[old]), RULES, 0) == []      # beim Start schon da
    new = Alert("532-0-2", "critical", "Spaghetti erkannt – Filament hängt lose")
    events = m.evaluate(make("paused", progress=0.1, alerts=[old, new]), RULES, 10)
    assert kinds(events) == ["printer_alert", "print_paused"]
    assert events[0].severity == "critical" and "Spaghetti" in events[0].text
    assert "Grund: Fremdkörper" in events[1].text                                        # erste Meldung als Grund
    assert m.evaluate(make("paused", progress=0.1, alerts=[old, new]), RULES, 20) == []
    m.evaluate(make("paused", progress=0.1, alerts=[]), RULES, 30)
    assert kinds(m.evaluate(make("paused", progress=0.1, alerts=[new]), RULES, 40)) == ["printer_alert"]


def test_a_printer_message_with_its_own_full_stop_gets_no_second_one():
    from ampi.model import Alert
    m = Monitor()
    m.evaluate(make("printing", progress=0.1, alerts=[]), RULES, 0)
    events = m.evaluate(make("printing", progress=0.1, alerts=[Alert("hms-1", "warn", "Die Tür scheint offen zu sein.")]),
                        RULES, 10)
    assert events[0].text == "U1: Die Tür scheint offen zu sein."


def test_a_milestone_without_time_left_names_no_time():
    m = Monitor()
    m.evaluate(make("printing", progress=0.0, remaining_s=900), RULES, 0)
    events = m.evaluate(make("printing", progress=0.9, remaining_s=0), RULES, 10)
    assert kinds(events) == ["milestone"] and events[0].text == "U1: 90 % geschafft."
    m = Monitor()
    m.evaluate(make("printing", progress=0.0, remaining_s=900), RULES, 0)
    events = m.evaluate(make("printing", progress=0.5, remaining_s=480), RULES, 10)
    assert events[0].text == "U1: 50 % geschafft, noch etwa 8 Minuten."


def test_unknown_in_between_is_neither_an_end_nor_a_start():
    """B15: Marlin shows "unknown" while a pause, resume or cancel waits for its confirming M27."""
    m = Monitor()
    m.evaluate(make("standby"), RULES, 0)
    assert kinds(m.evaluate(make("printing", progress=0.1), RULES, 10)) == ["print_started"]
    assert m.evaluate(make("unknown", progress=0.1), RULES, 20) == []
    assert kinds(m.evaluate(make("paused", progress=0.1), RULES, 30)) == ["print_paused"]
    assert m.evaluate(make("unknown", progress=0.1), RULES, 40) == []
    assert kinds(m.evaluate(make("printing", progress=0.1), RULES, 50)) == ["print_resumed"]
    assert m.evaluate(make("unknown", progress=0.2), RULES, 60) == []
    assert kinds(m.evaluate(make("cancelled"), RULES, 70)) == ["print_cancelled"]


def test_unknown_at_startup_then_printing_is_a_silent_start_mid_print():
    m = Monitor()
    assert m.evaluate(make("unknown"), RULES, 0) == []
    assert m.evaluate(make("printing", progress=0.4), RULES, 10) == []


def test_fatal_halt_without_link_reports_the_error_with_its_reason_at_once():
    """B16: a Marlin halt sets status "error" and drops the link; the error comes at once, not as
    "no longer reachable" a minute later."""
    m = Monitor()
    m.evaluate(make("standby"), RULES, 0)
    m.evaluate(make("printing", progress=0.1), RULES, 10)
    halted = make("error", progress=0.1, online=False, message="The heater did not heat up (Heating failed).",
                  error="Error:Heating failed, system stopped! Heater_ID: E0")
    events = m.evaluate(halted, RULES, 20)
    assert kinds(events) == ["print_error"] and events[0].severity == "critical"
    assert "The heater did not heat up (Heating failed)." in events[0].text
    assert m.evaluate(halted, RULES, 200) == []          # no "no longer reachable" afterwards
    assert kinds(m.evaluate(make("standby"), RULES, 300)) == ["printer_online"]


def test_error_without_link_at_startup_stays_silent():
    m = Monitor()
    assert m.evaluate(make("error", online=False, message="halted"), RULES, 0) == []
