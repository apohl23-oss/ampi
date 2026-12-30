"""Zuordnung der Rohdaten von Moonraker und Bambu Lab auf das gemeinsame Modell."""

from ampi.model import PrinterState
from ampi.printers.bambu import map_report, merge_report
from ampi.printers.moonraker import build_state, estimate_remaining, fan_binding, select_objects


def u1_status(**overrides):
    """Nachbau des Objektstatus eines Snapmaker U1 (vier Köpfe, Kammersensor, Filament-Tabelle)."""
    status = {
        "webhooks": {"state": "ready", "state_message": "Printer is ready"},
        "print_stats": {"filename": "", "print_duration": 0.0, "filament_used": 0.0, "state": "standby",
                        "message": "", "info": {"total_layer": None, "current_layer": None}},
        "display_status": {"progress": 0.0},
        "virtual_sdcard": {"progress": 0.0},
        "pause_resume": {"is_paused": False},
        "heater_bed": {"temperature": 22.0, "target": 0.0},
        "extruder": {"temperature": 25.0, "target": 0.0},
        "extruder1": {"temperature": 25.0, "target": 0.0},
        "extruder2": {"temperature": 24.0, "target": 0.0},
        "extruder3": {"temperature": 26.0, "target": 0.0},
        "temperature_sensor cavity": {"temperature": 25.0},
        "fan": {"speed": 0.0},
        "fan_generic cavity_fan": {"speed": 0.0},
        "fan_generic e1_fan": {"speed": 0.5},
        "toolhead": {"extruder": "extruder1"},
        "filament_motion_sensor e0_filament": {"filament_detected": True, "enabled": True},
        "filament_motion_sensor e3_filament": {"filament_detected": False, "enabled": True},
        "print_task_config": {
            "filament_vendor": ["Snapmaker", "Generic", "Generic", "Generic"],
            "filament_type": ["PLA", "PETG", "PLA", "PLA"],
            "filament_sub_type": ["Matte", "", "", ""],
            "filament_color_rgba": ["FFFFFFFF", "000000FF", "FFFFFFFF", "D81B60FF"],
            "filament_exist": [True, True, True, True],
        },
    }
    for key, value in overrides.items():
        status[key] = {**status.get(key, {}), **value}
    return status


def test_select_objects_keeps_relevant_ones():
    available = ["gcode", "print_stats", "extruder", "extruder3", "heater_bed", "temperature_sensor cavity",
                 "fan_generic e1_fan", "gcode_macro T4", "tmc2209 extruder", "print_task_config"]
    chosen = select_objects(available)
    assert "extruder3" in chosen and "temperature_sensor cavity" in chosen and "print_task_config" in chosen
    assert "gcode_macro T4" not in chosen and "tmc2209 extruder" not in chosen


def test_moonraker_standby_u1():
    state = PrinterState("u1", "Snapmaker U1", "moonraker")
    build_state(state, u1_status())
    assert state.online and state.status == "standby"
    assert [h.label for h in state.heaters] == ["Kopf 1", "Kopf 2", "Kopf 3", "Kopf 4", "Bett", "Kammer"]
    chamber = state.heaters[-1]
    assert chamber.kind == "chamber" and chamber.target is None and not chamber.settable
    assert state.active_tool == "Kopf 2"
    labels = {f.id: f.label for f in state.fans}
    assert labels["fan"] == "Bauteillüfter Kopf 1"
    assert labels["fan_generic e1_fan"] == "Bauteillüfter Kopf 2"
    assert labels["fan_generic cavity_fan"] == "Kammerlüfter"
    assert state.filaments[0].material == "PLA Matte" and state.filaments[0].color == "#FFFFFF"
    assert state.filaments[3].color == "#D81B60"
    assert state.filaments[3].present is False   # Sensor meldet leer, obwohl die Tabelle "vorhanden" sagt
    assert state.progress is None and state.remaining_s is None


# The fans of each head as the U1's printer.cfg binds them (configfile settings, firmware 2.0.0.205)
U1_SETTINGS = {"extruder": {"fan": "fan", "nozzle_diameter": 0.4}, "extruder1": {"fan": "fan_generic e1_fan"},
               "extruder2": {"fan": "fan_generic e2_fan"}, "extruder3": {"fan": "fan_generic e3_fan"},
               "heater_bed": {"max_temp": 100}}


def test_u1_fan_binding_comes_from_the_extruder_sections():
    assert fan_binding(U1_SETTINGS) == {"extruder": "fan", "extruder1": "fan_generic e1_fan",
                                        "extruder2": "fan_generic e2_fan", "extruder3": "fan_generic e3_fan"}
    # plain Klipper: no extruder binds [fan], so nothing is bound
    assert fan_binding({"extruder": {"nozzle_diameter": 0.4}, "extruder1": {"fan": "fan_generic t1"}}) == {}
    assert fan_binding({}) == {}


def test_u1_part_fan_is_the_active_heads():
    # On the U1 [fan] is the part fan of the active head (ACTIVATE_EXTRUDER binds it). With head 3 active, AMPI
    # showed it as "part fan head 1" and head 3's own fan beside it: one fan under two names at the same speed.
    binding = fan_binding(U1_SETTINGS)
    state = PrinterState("u1", "U1", "moonraker")
    status = u1_status(toolhead={"extruder": "extruder2"}, fan={"speed": 0.5},
                       **{"fan_generic e2_fan": {"speed": 0.5}, "fan_generic e3_fan": {"speed": 0.0}})
    build_state(state, status, binding=binding)
    assert [(f.id, f.label, f.speed) for f in state.fans] == [
        ("fan_generic e1_fan", "Bauteillüfter Kopf 2", 0.5),
        ("fan", "Bauteillüfter Kopf 3 (aktiv)", 0.5),
        ("fan_generic e3_fan", "Bauteillüfter Kopf 4", 0.0),
        ("fan_generic cavity_fan", "Kammerlüfter", 0.0)]            # head 1's fan cannot be reached meanwhile

    build_state(state, u1_status(toolhead={"extruder": "extruder"}, **{"fan_generic e2_fan": {"speed": 0.0},
                                                                     "fan_generic e3_fan": {"speed": 0.0}}),
                binding=binding)
    assert [f.label for f in state.fans] == ["Bauteillüfter Kopf 1 (aktiv)", "Bauteillüfter Kopf 2",
                                             "Bauteillüfter Kopf 3", "Bauteillüfter Kopf 4", "Kammerlüfter"]

    build_state(state, u1_status(toolhead={"extruder": ""}), binding=binding)     # no head reported yet
    assert state.fans[0].label == "Bauteillüfter des aktiven Kopfes"


def test_a_single_head_ignores_a_fan_binding():
    state = PrinterState("k", "Klipper", "moonraker")
    build_state(state, {"extruder": {"temperature": 20.0, "target": 0.0}, "fan": {"speed": 0.2},
                        "toolhead": {"extruder": "extruder"}}, binding={"extruder": "fan"})
    assert [(f.id, f.label) for f in state.fans] == [("fan", "Bauteillüfter")]


def test_moonraker_printing_and_paused():
    state = PrinterState("u1", "U1", "moonraker")
    status = u1_status(print_stats={"state": "printing", "filename": "box.gcode", "print_duration": 600.0,
                                    "info": {"current_layer": 12, "total_layer": 100}},
                       display_status={"progress": 0.25})
    build_state(state, status, {"estimated_time": 2400})
    assert state.status == "printing" and state.progress == 0.25
    assert state.layer == 12 and state.total_layers == 100
    assert 1700 < state.remaining_s < 1900
    status["pause_resume"]["is_paused"] = True
    build_state(state, status)
    assert state.status == "paused"


def test_moonraker_klippy_not_ready_is_error():
    state = PrinterState("u1", "U1", "moonraker")
    build_state(state, u1_status(webhooks={"state": "shutdown", "state_message": "MCU 'e2' shutdown"}))
    assert state.status == "error" and "e2" in state.error


def test_estimate_remaining_blends_sources():
    assert estimate_remaining(None, 100, 1000) is None
    assert estimate_remaining(1.0, 100, 1000) == 0.0
    assert estimate_remaining(0.01, 10, 1000) == 990.0          # früh: nur Slicer
    assert abs(estimate_remaining(0.6, 600, None) - 400) < 1e-6  # ohne Slicer: Hochrechnung


def test_bambu_merge_and_map():
    store: dict = {}
    merge_report(store, {"print": {"gcode_state": "RUNNING", "mc_percent": 42, "mc_remaining_time": 75,
                                   "subtask_name": "Halter", "layer_num": 30, "total_layer_num": 120,
                                   "nozzle_temper": 219.5, "nozzle_target_temper": 220, "bed_temper": 60,
                                   "bed_target_temper": 60, "chamber_temper": 5, "cooling_fan_speed": "15",
                                   "ams": {"ams": [{"id": "0", "tray": [
                                       {"id": "0", "tray_type": "PLA", "tray_color": "FF0000FF", "remain": 80},
                                       {"id": "1"}]}]}}})
    merge_report(store, {"print": {"mc_percent": 43}})   # Teilmeldung ändert nur ein Feld
    state = PrinterState("p1s", "P1S", "bambu")
    map_report(state, store, "p1", now=1_800_000_000)
    assert state.status == "printing" and state.progress == 0.43 and state.remaining_s == 4500
    assert [h.label for h in state.heaters] == ["Düse", "Bett"]      # P1 hat keinen echten Kammersensor
    assert state.fans[0].speed == 1.0
    assert state.filaments[0].color == "#FF0000" and state.filaments[0].remaining == 80
    assert state.filaments[1].present is False
    assert state.can_list_files is False


def test_bambu_merges_ams_trays_by_id():
    def slots(store):
        state = PrinterState("a1", "A1 mini", "bambu")
        map_report(state, store, "a1mini", now=1_800_000_000)
        return [(f.slot, f.material, f.color, f.colors) for f in state.filaments]

    store: dict = {}
    merge_report(store, {"print": {"ams": {"ams": [{"id": "0", "humidity": "4", "tray": [
        {"id": "0", "state": 3, "tray_type": "PLA", "tray_color": "AF7933FF", "k": 0.02, "cols": ["FF0000FF",
                                                                                                   "0000FFFF"]},
        {"id": "1", "state": 3, "tray_type": "PETG", "tray_color": "000000FF"}]}]}}})
    # Nach extrusion_cali_sel meldet die Firmware nur den neuen Flusswert: Material und Farbe bleiben stehen
    merge_report(store, {"print": {"ams": {"ams": [{"id": "0", "tray": [{"id": "0", "k": 0.03, "cali_idx": -1}]}]}}})
    assert slots(store)[:2] == [("1-1", "PLA", "#AF7933", ["#FF0000", "#0000FF"]), ("1-2", "PETG", "#000000", [])]
    assert store["ams"]["ams"][0]["humidity"] == "4" and store["ams"]["ams"][0]["tray"][0]["k"] == 0.03
    # Nur die ID (so meldet der A1 mini ein leeres Fach) oder ein state ohne Spulen-Bit: das Fach ist leer
    merge_report(store, {"print": {"ams": {"ams": [{"id": "0", "tray": [{"id": "1"}]}]}}})
    assert slots(store)[1] == ("1-2", "", "", [])
    # Eine neue Spule ersetzt das Fach ganz: die Farbliste der alten bleibt nicht hängen
    merge_report(store, {"print": {"ams": {"ams": [{"id": "0", "tray": [
        {"id": "0", "state": 3, "tray_type": "PETG", "tray_color": "FFFFFFFF"}]}]}}})
    assert slots(store)[0] == ("1-1", "PETG", "#FFFFFF", [])
    merge_report(store, {"print": {"ams": {"ams": [{"id": "0", "tray": [{"id": "0", "state": 0}]}]}}})
    assert slots(store)[0] == ("1-1", "", "", [])
    # Eine zweite Einheit kommt dazu, die erste bleibt; eine leere Liste (AMS abgezogen) räumt alle ab
    merge_report(store, {"print": {"ams": {"ams": [{"id": "1", "tray": [
        {"id": "0", "state": 3, "tray_type": "ABS", "tray_color": "FF0000FF"}]}]}}})
    assert [s[0] for s in slots(store)] == ["1-1", "1-2", "2-1"]
    merge_report(store, {"print": {"ams": {"ams": []}}})
    assert slots(store) == []


def test_bambu_failed_with_and_without_error():
    state = PrinterState("x1", "X1C", "bambu")
    map_report(state, {"gcode_state": "FAILED", "print_error": 0}, "x1")
    assert state.status == "cancelled"
    map_report(state, {"gcode_state": "FAILED", "print_error": 50348038, "chamber_temper": 31}, "x1")   # 0300_4006
    assert state.status == "error" and state.error.startswith("Fehlercode 0300")
    assert [a.code for a in state.alerts] == ["0300_4006"]


def test_bambu_a_cancel_with_its_error_code_is_a_cancel_not_a_fault():
    # The X1C (01.12) and the A1 mini (01.08) end a cancelled print as FAILED with 0300_400C ("The task was
    # canceled"), and keep the code in their reports after it
    texts = {"0300400C": "Die Aufgabe wurde abgebrochen.", "0500400E": "Der Auftrag wurde storniert."}
    for code in (0x0300400C, 0x0500400E):
        state = PrinterState("x1", "X1C", "bambu")
        map_report(state, {"gcode_state": "FAILED", "print_error": code}, "x1", texts=lambda kind, c: texts.get(c, ""))
        assert (state.status, state.error, state.alerts) == ("cancelled", "", [])
        map_report(state, {"gcode_state": "IDLE", "print_error": code}, "x1", texts=lambda kind, c: texts.get(c, ""))
        assert (state.status, state.error, state.alerts) == ("standby", "", [])


def test_bambu_finish_counts_only_a_print_that_got_its_layers():
    # Seen on an X1C (01.12.01.00): stuck in stg_cur 77 (preparing the AMS), stopped, then reported FINISH at layer 0
    # of 13 with 0500_40C0 (AMS communication fault) and mc_percent 100. Nothing was printed.
    stuck = {"gcode_state": "FINISH", "layer_num": 0, "total_layer_num": 13, "mc_percent": 100,
             "print_error": 0x050040C0, "stg_cur": -1}
    state = PrinterState("x1", "X1C", "bambu")
    map_report(state, stuck, "x1")
    assert state.status == "error" and [a.code for a in state.alerts] == ["0500_40C0"]
    assert state.progress is None
    map_report(state, {**stuck, "print_error": 0}, "x1")          # the same end without a fault: stopped, not done
    assert (state.status, state.alerts) == ("cancelled", [])
    map_report(state, {**stuck, "layer_num": 9}, "x1")            # a fault after some of the layers
    assert state.status == "error"
    for done in ({"layer_num": 13, "total_layer_num": 13, "print_error": 0},
                 {"layer_num": 13, "total_layer_num": 13, "print_error": 0x050040C0},  # a fault after its last layer
                 {"print_error": 0},             # a FINISH that names no layers, as a calibration's end
                 {"total_layer_num": 13, "print_error": 0x050040C0}):  # no layer reported: nothing known of them
        map_report(state, {"gcode_state": "FINISH", "mc_percent": 100, **done}, "x1")
        assert (state.status, state.progress) == ("complete", 1.0), done


def test_bambu_names_the_newer_preparation_stages():
    state = PrinterState("x1", "X1C", "bambu")
    map_report(state, {"gcode_state": "RUNNING", "stg_cur": 77, "layer_num": 0, "total_layer_num": 13}, "x1")
    assert (state.status, state.message) == ("printing", "AMS wird vorbereitet")
    map_report(state, {"gcode_state": "RUNNING", "stg_cur": 82}, "x1")
    assert state.message == "Betttemperatur stabilisiert sich"


def test_u1_exceptions_and_detection():
    from ampi.model import PrinterState
    status = u1_status(
        exception_manager={"exceptions": [
            {"id": 532, "index": 0, "code": 2, "level": 2, "message": "detected noodle"},
            {"id": 523, "index": 2, "code": 38, "level": 2, "message": "detect filament tangled!"},
            {"id": 526, "index": 0, "code": 7, "level": 1, "message": "bed heating slow"}]},
        defect_detection={"main_enable": True, "noodle": {"enable": True}, "clean_bed": {"enable": True},
                          "residue": {"enable": False}, "nozzle": {"enable": False}},
        print_task_config={"filament_entangle_detect": True})
    state = PrinterState("u1", "U1", "moonraker")
    build_state(state, status)
    assert [a.text for a in state.alerts] == ["Spaghetti erkannt – Filament hängt lose",
                                               "Filament an Kopf 3 verheddert", "Heizbett: bed heating slow"]
    assert [a.level for a in state.alerts] == ["critical", "critical", "warn"]
    assert state.alerts[0].key == "532-0-2"
    assert state.detection == {"Spaghetti": True, "Bett frei": True, "Reste auf dem Bett": False,
                               "Düse verschmutzt": False, "Verheddern": True}
    assert "exception_manager" in select_objects(["exception_manager", "defect_detection", "gcode"])


def test_bambu_hms_xcam_and_print_error():
    from ampi.model import PrinterState
    store = {"gcode_state": "PAUSE", "print_error": 0x0C008001, "nozzle_diameter": "0.4",
             "hms": [{"attr": 0x0C000300, "code": 0x00030008}, {"attr": 0, "code": 0}],
             "xcam": {"spaghetti_detector": True, "first_layer_inspector": False, "print_halt": True}}
    state = PrinterState("x1c", "X1C", "bambu")
    map_report(state, store, "x1", now=1000)
    assert [a.key for a in state.alerts] == ["err-0C00_8001", "hms-0C00_0300_0003_0008"]
    assert state.alerts[1].text == "Kamera-KI-Erkennung meldet HMS 0C00_0300_0003_0008 (Hinweis)"
    assert state.alerts[1].level == "warn" and state.alerts[0].level == "critical"
    assert state.detection == {"Spaghetti": True, "Erste Schicht": False, "Bei Fehler anhalten": True}
    assert state.build_volume == [256, 256, 256] and state.nozzle_diameter == 0.4 and state.model == "x1"


def test_bambu_first_layer_inspection_is_a_status_not_an_alert():
    from ampi.config import DEFAULTS
    from ampi.model import PrinterState
    from ampi.monitor import Monitor
    scan = {"attr": 0x0C000300, "code": 0x0003000B}                  # HMS 0C00_0300_0003_000B, seen on a real X1C
    store = {"gcode_state": "RUNNING", "nozzle_diameter": "0.6", "hms": []}
    state = PrinterState("x1c", "X1C", "bambu", online=True)
    monitor = Monitor()
    map_report(state, store, "x1", now=1000)
    monitor.evaluate(state, DEFAULTS["rules"], now=1000)            # the monitor knows the printer
    map_report(state, {**store, "hms": [scan]}, "x1", now=1010)     # after layer 1 the X1C scans it
    events = monitor.evaluate(state, DEFAULTS["rules"], now=1010)
    assert state.alerts == [] and state.message == "Prüft die erste Schicht – bitte einen Moment warten"
    assert not any(e.kind == "printer_alert" for e in events)
    map_report(state, store, "x1", now=1100)                        # scan done: the line goes away
    assert state.message == ""
