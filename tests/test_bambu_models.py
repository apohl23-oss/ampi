"""Newer Bambu Lab printers (H2S, H2C, H3C, P3C): packed temperatures, two nozzles, built-in AMS, limits."""

import asyncio

from ampi.gcode_check import model_info, model_key
from ampi.materials import DEFAULT_MATERIALS, normalize_materials
from ampi.model import PrinterState
from ampi.preheat import make_plan
from ampi.printers.bambu import NOZZLES, BambuPrinter, map_report

PROFILES = normalize_materials({"profiles": DEFAULT_MATERIALS})["profiles"]


def packed(current: int, target: int = 0) -> int:
    """H2-generation firmware: current temperature in the low 16 bits, target above."""
    return current | target << 16


def tray(tray_id: int, material: str) -> dict:
    return {"id": str(tray_id), "tray_type": material, "tray_color": "FFFFFFFF"}


def test_h2s_reads_the_chamber_from_the_packed_field():
    state = PrinterState(id="h2s", name="H2S", kind="bambu")
    store = {"gcode_state": "IDLE", "nozzle_temper": 275, "nozzle_target_temper": 275, "bed_temper": 105,
             "bed_target_temper": 105,
             "device": {"extruder": {"state": 1, "info": [{"id": 0, "temp": packed(275, 275), "snow": 0x0000}]},
                        "ctc": {"info": {"temp": packed(60, 60)}}},
             "ams": {"tray_now": "0", "ams": [{"id": "0", "tray": [tray(0, "ABS"), tray(1, "ASA")]}]}}
    map_report(state, store, "h2s")
    temps = {h.kind: (h.actual, h.target, h.max_temp) for h in state.heaters}
    assert temps == {"nozzle": (275.0, 275.0, 350.0), "bed": (105.0, 105.0, 120.0), "chamber": (60.0, 60.0, None)}
    assert [f.loaded for f in state.filaments] == [True, False]
    plan = make_plan(PrinterState(**{**state.__dict__, "status": "standby"}), PROFILES, {})
    assert plan.profile["name"] == "ABS" and plan.soak_available_min == 30     # enclosed: heat soak offered


def test_h2c_has_two_nozzles_with_their_own_spools():
    state = PrinterState(id="h2c", name="H2C", kind="bambu")
    store = {"gcode_state": "IDLE", "nozzle_temper": 40, "bed_temper": 53, "bed_target_temper": 0,
             "device": {"extruder": {"state": 2 | 1 << 4,                 # two extruders, the left one active
                                     "info": [{"id": 0, "temp": packed(44), "snow": 0x0001},
                                              {"id": 1, "temp": packed(40, 220), "snow": 0xFEFF}]},
                        "ctc": {"info": {"temp": packed(35)}}},
             "ams": {"tray_now": "255", "ams": [{"id": "0", "tray": [tray(0, "PLA"), tray(1, "PETG")]}]},
             "vt_tray": {"tray_type": "TPU"}}
    map_report(state, store, "h2c")
    nozzles = {h.id: (h.actual, h.target) for h in state.heaters_of("nozzle")}
    assert nozzles == {"nozzle": (44.0, 0.0), "nozzle_left": (40.0, 220.0)}
    left = state.find_heater("nozzle_left")
    assert state.active_tool == left.label
    fed = {f.material: f.head for f in state.filaments if f.loaded}
    assert fed == {"PETG": state.find_heater("nozzle").label, "TPU": left.label}
    idle = PrinterState(**{**state.__dict__, "status": "standby", "online": True})
    assert make_plan(idle, PROFILES, {}).material == "TPU"                       # the active, left nozzle
    assert make_plan(idle, PROFILES, {"head": "nozzle"}).material == "PETG"


def test_h2c_sets_each_nozzle_by_its_index():
    sent = []
    printer = BambuPrinter({"id": "h2c", "name": "H2C", "serial": "S", "model": "h2c", "control": True},
                           lambda s: None)
    printer._command = lambda command, **extra: sent.append((command, extra))
    map_report(printer.state, {"gcode_state": "IDLE", "bed_temper": 20, "device": {"extruder": {"info": [
        {"id": 0, "temp": packed(20)}, {"id": 1, "temp": packed(20)}]}}}, "h2c")

    async def scenario():
        await printer.set_temperature("nozzle_left", 230)
        await printer.heaters_off()
    asyncio.run(scenario())
    assert sent[0] == ("set_nozzle_temp", {"extruder_index": 1, "target_temp": 230})
    assert sent[1:3] == [("set_nozzle_temp", {"extruder_index": i, "target_temp": 0}) for i in NOZZLES]
    assert sent[3][0] == "gcode_line" and "M140 S0" in sent[3][1]["param"]


def test_h3c_built_in_ams_and_the_loaded_tray():
    state = PrinterState(id="h3c", name="H3C", kind="bambu")
    store = {"gcode_state": "IDLE", "nozzle_temper": 17, "bed_temper": 19,
             "device": {"extruder": {"state": 1, "info": [{"id": 0, "temp": packed(17), "snow": 0x2003}]},
                        "ctc": {"info": {"temp": packed(16)}}},
             "ams": {"tray_now": "255", "ams": [{"id": "32", "tray": [tray(i, "PLA" if i != 3 else "PETG")
                                                                      for i in range(9)]}]}}
    map_report(state, store, "h3c")
    loaded = [f for f in state.filaments if f.loaded]
    assert len(state.filaments) == 9 and len(loaded) == 1 and loaded[0].material == "PETG"
    assert "4" in loaded[0].label and "33" not in loaded[0].label                # "Built-in AMS · 4"
    assert {h.kind: h.max_temp for h in state.heaters if h.max_temp} == {"nozzle": 350.0, "bed": 120.0}


def test_older_firmware_keeps_working():
    state = PrinterState(id="x1c", name="X1C", kind="bambu")
    store = {"gcode_state": "IDLE", "nozzle_temper": 25, "bed_temper": 25, "chamber_temper": 31,
             "ams": {"tray_now": "5", "ams": [{"id": "0", "tray": [tray(0, "PLA")]},
                                              {"id": "1", "tray": [tray(0, "PLA"), tray(1, "PETG")]}]}}
    map_report(state, store, "x1")
    assert state.find_heater("chamber").actual == 31.0
    assert [f.material for f in state.filaments if f.loaded] == ["PETG"]          # AMS 2, tray 2


def test_new_models_in_the_gcode_check():
    names = {text: model_key(text) for text in ("Bambu Lab H2S 0.4 nozzle", "Bambu Lab H2C", "Bambu Lab H2D",
                                                "Bambu Lab H2D Pro", "Bambu Lab H3C 0.4 nozzle", "Bambu Lab P3C")}
    assert names == {"Bambu Lab H2S 0.4 nozzle": "h2s", "Bambu Lab H2C": "h2c", "Bambu Lab H2D": "h2",
                     "Bambu Lab H2D Pro": "h2", "Bambu Lab H3C 0.4 nozzle": "h3c", "Bambu Lab P3C": "p3c"}
    assert model_info("h2s") == ((340, 320, 340), False)
    assert model_info("p3c") == ((256, 256, 260), False)


def test_login_problems_keep_their_reason():
    """Callback order recorded on an A1 mini: a wrong access code gives "Not authorized" and then a disconnect; a
    wrong serial number signs in and is dropped at once, before any report."""
    from types import SimpleNamespace

    from paho.mqtt.packettypes import PacketTypes
    from paho.mqtt.reasoncodes import ReasonCode

    printer = BambuPrinter({"id": "a1", "name": "A1 mini", "serial": "S", "model": "a1mini"}, lambda s: None)
    printer._call = lambda fn, *args: fn(*args)               # the MQTT thread hands over to the event loop
    client = SimpleNamespace(subscribe=lambda *a: None, publish=lambda *a, **k: SimpleNamespace(rc=0))
    printer._client = client
    gone = ReasonCode(PacketTypes.DISCONNECT, identifier=128)

    printer._on_connect(client, None, {}, ReasonCode(PacketTypes.CONNACK, identifier=135))
    printer._on_disconnect(client, None, {}, gone)
    assert printer.state.message == "Der Drucker hat den Zugangscode abgelehnt."

    printer._on_connect(client, None, {}, ReasonCode(PacketTypes.CONNACK, identifier=0))
    printer._on_disconnect(client, None, {}, gone)
    assert "Stimmt die Seriennummer?" in printer.state.message

    printer._on_connect(client, None, {}, ReasonCode(PacketTypes.CONNACK, identifier=0))
    printer._on_message(client, None, SimpleNamespace(payload=b'{"print": {}}'))
    printer._on_disconnect(client, None, {}, gone)
    assert printer.state.message == "Verbindung getrennt"


def test_elapsed_time_without_a_start_time_from_the_printer(monkeypatch):
    """The X1C, A1 mini and P1S send no gcode_start_time, so AMPI counts from the start it saw itself."""
    from ampi.printers import bambu

    t0 = 1_800_000_000.0
    clock = [t0]
    monkeypatch.setattr(bambu.time, "time", lambda: clock[0])
    printer = BambuPrinter({"id": "p1s", "name": "P1S", "serial": "S", "model": "p1"}, lambda s: None)

    def report(state: str, after: float, **extra) -> None:
        clock[0] = t0 + after
        printer._apply({"print": {"gcode_state": state, "nozzle_temper": 200, "bed_temper": 60, "mc_percent": 10,
                                  "mc_remaining_time": 50, **extra}})

    report("RUNNING", 0)                        # already printing when AMPI connected: the start is unknown
    assert printer.state.status == "printing" and printer.state.elapsed_s is None
    report("FINISH", 100)
    assert printer.state.status == "complete" and printer.state.elapsed_s is None
    report("PREPARE", 1_000)
    assert printer.state.elapsed_s == 0.0
    report("RUNNING", 3_400)
    assert printer.state.elapsed_s == 2_400.0
    report("PAUSE", 3_500)
    assert printer.state.elapsed_s == 2_500.0
    report("FINISH", 3_560)                     # the finished print keeps its duration for the message
    assert printer.state.status == "complete" and printer.state.elapsed_s == 2_500.0
    report("IDLE", 4_000)
    assert printer.state.elapsed_s is None
    report("RUNNING", 6_000, gcode_start_time=str(int(t0 + 5_000)))     # a start time from the printer comes first
    assert printer.state.elapsed_s == 1_000.0
