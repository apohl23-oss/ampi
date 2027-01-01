"""Moonraker gaps: free temperature sensors, kinematics none, and Klipper MCUs.

Fixtures are built from the Fly-C8 recording, sanitised (no hosts, serials or
mcu_constants); the same reduced status is in tests/fixtures/printers/fly-c8.json.
"""

import asyncio
import json
import math
from pathlib import Path

import aiohttp
import pytest

from ampi import diagnose
from ampi.hub import Hub
from ampi.model import PrinterState
from ampi.printers import PrinterError
from ampi.printers.demo import DEMO_PRINTERS, DemoPrinter
from ampi.printers.moonraker import MoonrakerPrinter, build_state, select_objects, subscribe_fields
from ampi.printers.moonraker_sensors import can_move, free_sensors, mcu_summaries

FIXTURE = Path(__file__).parent / "fixtures" / "printers" / "fly-c8.json"


def fly_status():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["status"]


def state_from(status, **kwargs):
    state = PrinterState("k", "K", "moonraker")
    build_state(state, status, **kwargs)
    return state


def base_status(extra=None):
    status = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"},
              "toolhead": {"position": [0.0, 0.0, 0.0, 0.0], "homed_axes": ""}}
    status.update(extra or {})
    return status


# --- Recording end-to-end ------------------------------------------------------------------------------------


def test_recording_yields_sensors_mcus_and_no_motion():
    state = state_from(fly_status(), kinematics="none")
    assert state.heaters == []
    assert [s.id for s in state.sensors] == sorted(
        k for k in fly_status() if k.startswith("temperature_sensor "))
    assert len(state.sensors) == 8
    assert all(s.kind == "sensor" and s.settable is False and s.target is None for s in state.sensors)
    by_id = {s.id: s for s in state.sensors}
    assert by_id["temperature_sensor Fly-C8"].actual == 35.06
    assert by_id["temperature_sensor Box_SHT36_PA4"].actual == 28.48
    assert state.motion is False
    assert state.position == [0.0, 0.0, 0.0]
    assert [m["id"] for m in state.mcus] == ["mcu", "mcu host", "mcu sht36"]
    assert [m["name"] for m in state.mcus] == ["", "host", "sht36"]
    assert state.mcus[0]["version"] == "v0.12.0-113-g28f06a10"
    assert state.mcus[1]["version"] == "v1.4.0-g8b2869b1d9"
    assert [m["awake_s"] for m in state.mcus] == [0.002, 0.001, 0.003]
    assert all(m["retransmits"] == 0 and m["invalid"] == 0 for m in state.mcus)
    data = state.to_dict()
    assert data["sensors"][0]["kind"] == "sensor" and len(data["mcus"]) == 3
    assert state.find_heater("temperature_sensor Fly-C8") is None


# --- Chamber detection untouched -----------------------------------------------------------------------------


def test_chamber_heater_generic_keeps_chamber_sensor_out_of_sensors():
    state = state_from(base_status({
        "heater_generic chamber_heater": {"temperature": 40, "target": 45},
        "temperature_sensor chamber": {"temperature": 41},
        "temperature_sensor box": {"temperature": 25},
    }))
    chamber = [h for h in state.heaters if h.kind == "chamber"]
    assert len(chamber) == 1 and chamber[0].settable and chamber[0].target == 45
    assert [s.id for s in state.sensors] == ["temperature_sensor box"]


def test_chamber_word_temperature_sensor_becomes_the_chamber_heater():
    state = state_from(base_status({"temperature_sensor my_chamber": {"temperature": 33}}))
    assert [(h.id, h.kind, h.settable) for h in state.heaters] == [
        ("temperature_sensor my_chamber", "chamber", False)]
    assert state.sensors == []


def test_only_first_of_two_chamber_sensors_is_used_and_second_dropped():
    state = state_from(base_status({
        "temperature_sensor chamber_a": {"temperature": 30},
        "temperature_sensor chamber_b": {"temperature": 31},
        "temperature_sensor box": {"temperature": 25},
    }))
    assert [h.id for h in state.heaters if h.kind == "chamber"] == ["temperature_sensor chamber_a"]
    assert [s.id for s in state.sensors] == ["temperature_sensor box"]


def test_chamber_word_temperature_fan_without_chamber_heater_is_a_sensor():
    state = state_from(base_status({"temperature_fan chamber_fan": {"temperature": 38}}))
    assert state.heaters == []
    assert [s.id for s in state.sensors] == ["temperature_fan chamber_fan"]


def test_extruder_and_bed_are_never_duplicated_as_sensors():
    state = state_from(base_status({
        "extruder": {"temperature": 200, "target": 0},
        "heater_bed": {"temperature": 60, "target": 0},
        "temperature_sensor hotend": {"temperature": 55},
    }))
    assert [h.id for h in state.heaters] == ["extruder", "heater_bed"]
    assert [s.id for s in state.sensors] == ["temperature_sensor hotend"]


def test_demo_u1_still_has_exactly_one_chamber_heater_and_no_chamber_sensor():
    driver = DemoPrinter(next(p for p in DEMO_PRINTERS if p["id"] == "demo-u1"), lambda s: None)
    driver.refresh()
    chamber = [h for h in driver.state.heaters if h.kind == "chamber"]
    assert len(chamber) == 1
    assert not any("chamber" in s.id.lower() or "cavity" in s.id.lower() for s in driver.state.sensors)
    assert driver.state.motion is True


# --- temperature_fan -----------------------------------------------------------------------------------------


def test_temperature_fan_is_read_only_sensor_without_target():
    sensors = free_sensors({"temperature_fan chamber_fan": {"temperature": 40, "target": 45, "speed": 0.5}}, set())
    assert len(sensors) == 1
    assert sensors[0].actual == 40.0 and sensors[0].target is None and sensors[0].settable is False


def test_temperature_fan_label_collision_gets_fan_suffix():
    sensors = free_sensors({
        "temperature_sensor box": {"temperature": 20},
        "temperature_fan box": {"temperature": 30},
    }, set())
    fan = next(s for s in sensors if s.id.startswith("temperature_fan"))
    plain = next(s for s in sensors if s.id.startswith("temperature_sensor"))
    assert fan.label.endswith("Fan") or fan.label.endswith("Lüfter")
    assert "·" in fan.label and plain.label == "Box"


def test_temperature_fan_no_suffix_when_same_named_sensor_is_invalid():
    sensors = free_sensors({
        "temperature_sensor box": {"temperature": "x"},
        "temperature_fan box": {"temperature": 30},
    }, set())
    assert [s.label for s in sensors] == ["Box"]


# --- Odd sensor values ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "x", math.nan, math.inf, True])
def test_odd_temperatures_are_skipped(value):
    sensors = free_sensors({
        "temperature_sensor bad": {"temperature": value},
        "temperature_sensor good": {"temperature": 21},
    }, set())
    assert [s.id for s in sensors] == ["temperature_sensor good"]


def test_missing_temperature_and_non_dict_objects_are_skipped():
    sensors = free_sensors({
        "temperature_sensor missing": {},
        "temperature_sensor notdict": 12,
        "temperature_sensor good": {"temperature": 22},
    }, set())
    assert [s.id for s in sensors] == ["temperature_sensor good"]


# --- Motion matrix -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kinematics", ["none", "None", " NONE ", "NoNe"])
def test_can_move_false_only_for_none(kinematics):
    assert can_move(kinematics) is False
    assert state_from(base_status(), kinematics=kinematics).motion is False


@pytest.mark.parametrize("kinematics", ["cartesian", "corexy", "delta", "", None])
def test_can_move_true_for_other_or_unknown(kinematics):
    assert can_move(kinematics) is True
    assert state_from(base_status(), kinematics=kinematics).motion is True


def test_build_state_without_kinematics_keeps_motion():
    assert state_from(base_status()).motion is True


@pytest.mark.parametrize("action,params", [
    ("jog", {"axis": "x", "distance": 1}),
    ("home", {}),
    ("extrude", {"heater": "extruder", "length": 1}),
])
def test_hub_refuses_motion_when_kinematics_none(tmp_path, action, params):
    hub = Hub(tmp_path)
    driver = DemoPrinter(next(p for p in DEMO_PRINTERS if p["id"] == "demo-x1c"), lambda s: None)
    driver.refresh()
    driver.state.motion = False
    driver.state.status = "standby"
    hub.drivers["demo-x1c"], hub.states["demo-x1c"] = driver, driver.state
    with pytest.raises(PrinterError, match="fahren|cannot be moved"):
        asyncio.run(hub.propose("demo-x1c", action, params))
    assert not hub.pending


# --- Subscription stays small --------------------------------------------------------------------------------


def test_subscription_includes_sensors_and_mcus_but_not_canbus_or_macros():
    report = json.loads(FIXTURE.read_text(encoding="utf-8"))
    available = report["objects"] + ["temperature_fan x"]
    chosen = select_objects(available)
    for name in [k for k in fly_status() if k.startswith("temperature_sensor ")]:
        assert name in chosen
    assert "temperature_fan x" in chosen
    assert "mcu" in chosen and "mcu host" in chosen and "mcu sht36" in chosen
    assert not any(o.startswith("canbus_stats") or o.startswith("gcode_macro") for o in chosen)
    assert subscribe_fields("mcu sht36") == ["mcu_version", "last_stats"]
    assert subscribe_fields("mcu") == ["mcu_version", "last_stats"]
    assert subscribe_fields("temperature_sensor Fly-C8") == ["temperature"]
    assert subscribe_fields("temperature_fan x") == ["temperature"]
    assert subscribe_fields("heater_bed") is None


class FakeWs:
    def __init__(self, messages):
        self.sent, self.messages = [], messages

    async def send_json(self, data):
        self.sent.append(data)

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        class Msg:
            type = aiohttp.WSMsgType.TEXT

            def __init__(self, data):
                self.data = data

            async def text(self):
                return self.data

            def json(self):
                return json.loads(self.data)

        for message in self.messages:
            yield Msg(json.dumps(message))


def test_subscribe_payload_for_mcu_and_sensors_is_field_limited():
    driver = MoonrakerPrinter({"id": "k", "name": "Klipper", "host": "localhost"}, lambda s: None)
    ws = FakeWs([{"jsonrpc": "2.0", "id": 1, "result": {"status": {}}}])
    asyncio.run(driver._listen(ws, ["mcu sht36", "temperature_sensor Fly-C8", "heater_bed"]))
    objects = ws.sent[0]["params"]["objects"]
    assert objects["mcu sht36"] == ["mcu_version", "last_stats"]
    assert objects["temperature_sensor Fly-C8"] == ["temperature"]
    assert objects["heater_bed"] is None
    assert "mcu_constants" not in json.dumps(objects)


# --- MCU odd values ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kinematics, motion", [("none", False), ("corexy", True), (None, True)])
def test_the_driver_reads_kinematics_and_keeps_none_despite_a_malformed_field(kinematics, motion):
    # The live path, not build_state alone: _read_machine caches the kinematics and _apply hands them on.
    # A malformed value further down the settings (stepper_x here) must not lose a present "none";
    # only a missing value fails open.
    driver = MoonrakerPrinter({"id": "k", "name": "K", "host": "192.168.1.50"}, lambda s: None)
    settings = {"stepper_x": {"position_max": "not a number"}}
    if kinematics is not None:
        settings["printer"] = {"kinematics": kinematics}

    async def request(method, path, **kwargs):
        if "configfile" in path:
            return {"result": {"status": {"configfile": {"settings": settings}}}}
        return {"result": {"software_version": "v0.13.0"}}
    driver._request = request

    async def scenario():
        await driver._read_machine(list(fly_status()))
        driver._status.update(fly_status())
        driver._apply()
    asyncio.run(scenario())
    assert driver.state.motion is motion


def test_mcu_summaries_copy_only_the_listed_fields():
    # mcu_constants, build versions and the other last_stats counters stay on the printer
    status = base_status({"mcu": {"mcu_version": "v0.13.0", "mcu_build_versions": "gcc: zz-marker",
                                  "mcu_constants": {"CLOCK_FREQ": 1, "MCU": "zz-marker"},
                                  "last_stats": {"mcu_awake": 0.01, "bytes_retransmit": 0, "bytes_invalid": 0,
                                                 "freq": 1, "zz_marker": 1}}})
    mcus = state_from(status).mcus
    assert [set(m) for m in mcus] == [{"id", "name", "version", "awake_s", "retransmits", "invalid"}]
    assert "zz" not in json.dumps(mcus)


def test_mcu_missing_last_stats_still_listed_with_none_values():
    mcus = mcu_summaries({"mcu": {"mcu_version": "v1"}})
    assert mcus == [{"id": "mcu", "name": "", "version": "v1", "awake_s": None,
                     "retransmits": None, "invalid": None}]


def test_mcu_negative_and_string_counts_become_none():
    mcus = mcu_summaries({"mcu x": {"mcu_version": "v1", "last_stats": {
        "mcu_awake": -1, "bytes_retransmit": "2", "bytes_invalid": True}}})
    assert mcus[0]["name"] == "x"
    assert mcus[0]["awake_s"] is None and mcus[0]["retransmits"] is None and mcus[0]["invalid"] is None


def test_mcu_non_dict_skipped_and_canbus_ignored():
    assert mcu_summaries({"mcu": "x", "canbus_stats mcu": {"bytes_retransmit": 9}}) == []
    assert mcu_summaries({}) == []


def test_mcu_counts_stay_ints_and_awake_is_float():
    mcus = mcu_summaries({"mcu": {"last_stats": {"mcu_awake": 2, "bytes_retransmit": 3.9, "bytes_invalid": 0}}})
    assert mcus[0]["awake_s"] == 2.0 and mcus[0]["retransmits"] == 3 and mcus[0]["invalid"] == 0


# --- Diagnose replay and page state fields -------------------------------------------------------------------


def test_diagnose_replay_of_fly_c8_fixture():
    report = json.loads(FIXTURE.read_text(encoding="utf-8"))
    summary = diagnose.summarize(diagnose.replay(report))
    assert summary["motion"] is False
    assert summary["sensors"] == sorted(k for k in fly_status() if k.startswith("temperature_sensor "))
    assert summary["mcus"] == ["mcu", "mcu host", "mcu sht36"]
    assert summary == report["expected"]


def test_page_state_fields_for_fly_c8():
    state = state_from(fly_status(), kinematics="none")
    data = state.to_dict()
    assert len(data["sensors"]) == 8 and data["mcus"] and data["motion"] is False
    assert {s["id"] for s in data["sensors"]} == {s.id for s in state.sensors}
