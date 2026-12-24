"""Klipper extras in the device view: the flatness of the loaded bed mesh (bed_mesh.probed_matrix), the volume the
head extrudes right now (motion_report.live_extruder_velocity times the filament's cross section) and the printer's
own computer (Moonraker's notify_proc_stat_update, sent every second without a subscription)."""

import asyncio
import math

import aiohttp
import pytest

from ampi.model import PrinterState
from ampi.printers.demo import DEMO_PRINTERS, DemoPrinter
from ampi.printers.moonraker import (SUBSCRIBE_FIELDS, MoonrakerPrinter, build_state, host_changed, host_summary,
                                     mesh_summary, select_objects, volumetric_flow)


# --- Bed mesh ------------------------------------------------------------------------------------------------
def test_the_mesh_says_how_flat_the_bed_is():
    mesh = {"profile_name": "default", "probed_matrix": [[-0.09, -0.02, 0.05], [0.0, 0.01, 0.03], [-0.04, 0.0, 0.02]]}
    assert mesh_summary(mesh) == {"range_mm": 0.14, "profile": "default", "points": 9}


@pytest.mark.parametrize("mesh", [None, {}, {"probed_matrix": [[]]}, {"probed_matrix": [[0.1, "x", None]]},
                                  {"probed_matrix": [[math.nan, 0.1, 0.2, 0.3]]}, "mesh"])
def test_without_a_loaded_mesh_there_is_no_line(mesh):
    assert mesh_summary(mesh) is None


# --- Flow ----------------------------------------------------------------------------------------------------
def test_the_flow_is_the_extruder_speed_times_the_filament_area():
    status = {"motion_report": {"live_extruder_velocity": 4.0}}
    assert volumetric_flow(status) == round(4.0 * math.pi * 0.875 ** 2, 1)       # 1.75 mm filament: 9.6 mm³/s
    assert volumetric_flow(status, 2.85) == round(4.0 * math.pi * 1.425 ** 2, 1)  # 2.85 mm filament


@pytest.mark.parametrize("status, expected", [
    ({"motion_report": {"live_extruder_velocity": -25.0}}, 0.0),        # a retraction
    ({"motion_report": {"live_extruder_velocity": 7.1e-15}}, 0.0),      # standing still
    ({"motion_report": {"live_position": [0, 0, 0, 0]}}, None),         # not subscribed
    ({}, None),
    ({"motion_report": {"live_extruder_velocity": "x"}}, None),
    ({"motion_report": {"live_extruder_velocity": math.inf}}, None),
])
def test_odd_speeds(status, expected):
    assert volumetric_flow(status) == expected


def test_an_odd_filament_diameter_falls_back_to_1_75():
    status = {"motion_report": {"live_extruder_velocity": 1.0}}
    assert volumetric_flow(status, 0.4) == volumetric_flow(status, None) == 2.4


def test_build_state_fills_both():
    state = PrinterState("k", "Klipper", "moonraker")
    build_state(state, {"print_stats": {"state": "printing", "filename": "a.gcode"},
                        "bed_mesh": {"profile_name": "p", "probed_matrix": [[0.0, 0.1], [0.2, 0.3]]},
                        "motion_report": {"live_extruder_velocity": 2.0}}, filament_diameter=1.75)
    assert state.bed_mesh == {"range_mm": 0.3, "profile": "p", "points": 4} and state.flow_mm3s == 4.8


def test_only_the_needed_fields_are_subscribed():
    chosen = select_objects(["print_stats", "toolhead", "bed_mesh", "motion_report", "extruder"])
    assert "bed_mesh" in chosen and "motion_report" in chosen
    assert SUBSCRIBE_FIELDS["motion_report"] == ["live_extruder_velocity"]
    assert "probed_matrix" in SUBSCRIBE_FIELDS["bed_mesh"]


# --- The printer's computer ----------------------------------------------------------------------------------
# notify_proc_stat_update as Moonraker sends it (moonraker/components/proc_stats.py), values of a real U1
PROC = {"moonraker_stats": {"time": 1.0, "cpu_usage": 2.1, "memory": 41000, "mem_units": "kB"}, "cpu_temp": 44.301,
        "network": {}, "system_cpu_usage": {"cpu": 12.0}, "system_memory": {"total": 984740, "available": 505680,
                                                                              "used": 479060},
        "websocket_connections": 2}


def test_the_host_stats_in_short():
    assert host_summary(PROC) == {"cpu_temp": 44, "mem_free_pct": 51}
    assert host_summary({**PROC, "cpu_temp": None}) == {"cpu_temp": None, "mem_free_pct": 51}
    assert host_summary({"cpu_temp": None, "system_memory": {}}) is None
    assert host_summary({"cpu_temp": 400.0}) is None and host_summary(None) is None


def test_small_changes_are_not_sent_again():
    a = {"cpu_temp": 44, "mem_free_pct": 51}
    assert not host_changed(a, {"cpu_temp": 45, "mem_free_pct": 53})
    assert host_changed(a, {"cpu_temp": 46, "mem_free_pct": 51})
    assert host_changed(a, {"cpu_temp": 44, "mem_free_pct": 45})
    assert host_changed(None, a) and host_changed(a, None) and not host_changed(None, None)
    assert host_changed(a, {"cpu_temp": None, "mem_free_pct": 51})


class FakeWs:
    """The WebSocket of _listen: the subscription answer, then the given notifications, then closed."""

    def __init__(self, messages):
        self.sent, self.messages = [], messages

    async def send_json(self, data):
        self.sent.append(data)

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        import json

        class Msg:
            type = aiohttp.WSMsgType.TEXT

            def __init__(self, data):
                self.data = data

            def json(self):
                return json.loads(self.data)

        for m in self.messages:
            yield Msg(json.dumps(m))


def test_the_proc_stats_reach_the_state_and_the_subscription_asks_for_fields_only():
    published = []
    driver = MoonrakerPrinter({"id": "k", "name": "Klipper", "host": "localhost"}, lambda s: published.append(s.host))
    ws = FakeWs([{"jsonrpc": "2.0", "id": 1, "result": {"status": {"print_stats": {"state": "standby"}}}},
                 {"jsonrpc": "2.0", "method": "notify_proc_stat_update", "params": [PROC]},
                 {"jsonrpc": "2.0", "method": "notify_proc_stat_update", "params": [{**PROC, "cpu_temp": 45.0}]},
                 {"jsonrpc": "2.0", "method": "notify_proc_stat_update", "params": [{**PROC, "cpu_temp": 49.6}]}])

    asyncio.run(driver._listen(ws, ["print_stats", "motion_report", "bed_mesh"]))
    objects = ws.sent[0]["params"]["objects"]
    assert objects == {"print_stats": None, "motion_report": ["live_extruder_velocity"],
                       "bed_mesh": ["profile_name", "probed_matrix"]}
    assert driver.state.host == {"cpu_temp": 50, "mem_free_pct": 51}
    hosts = [h for h in published if h is not None]
    assert hosts.count({"cpu_temp": 44, "mem_free_pct": 51}) >= 1 and {"cpu_temp": 45, "mem_free_pct": 51} not in hosts


# --- Demo ----------------------------------------------------------------------------------------------------
def test_the_demo_klipper_printers_show_all_three():
    u1 = DemoPrinter(next(p for p in DEMO_PRINTERS if p["id"] == "demo-u1"), lambda s: None)
    u1.refresh()
    assert u1.state.bed_mesh["range_mm"] == 0.14 and u1.state.bed_mesh["points"] == 25
    assert u1.state.flow_mm3s and u1.state.flow_mm3s > 0          # it prints
    assert u1.state.host == {"cpu_temp": 47, "mem_free_pct": 51}
