"""Demo mode: simulated printers go through the real mapping functions; demo files exercise the G-code check."""

import asyncio
import json

from ampi.config import Config
from ampi.gcode_check import analyze
from ampi.hub import Hub
from ampi.printers import create_driver
from ampi.printers.demo import DEMO_FILES, DEMO_PRINTERS, demo_gcode, seed


def test_seed_writes_printers_and_events(tmp_path):
    seed(tmp_path)
    printers = Config(tmp_path / "config.json").data["printers"]
    assert [p["type"] for p in printers] == ["demo"] * 4
    assert {p["scenario"] for p in printers} == {"printing", "alert", "idle"}
    events = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e["kind"] == "printer_alert" for e in events)


def test_demo_printers_look_like_real_ones():
    states = {}
    for cfg in json.loads(json.dumps(DEMO_PRINTERS)):      # a copy, as the config would hand it over
        driver = create_driver(cfg, lambda s: None)
        driver.refresh()
        states[cfg["id"]] = driver.state
    u1 = states["demo-u1"]
    assert u1.status == "printing" and [h.label for h in u1.heaters][:4] == ["Kopf 1", "Kopf 2", "Kopf 3", "Kopf 4"]
    assert u1.detection["Spaghetti"] is True and u1.active_tool == "Kopf 2"
    x1 = states["demo-x1c"]
    assert x1.status == "printing" and len(x1.filaments) == 4 and x1.filaments[0].label == "AMS 1 · 1"
    alert = states["demo-a1mini"]
    assert alert.status == "paused" and alert.alerts and alert.alerts[0].level == "critical"
    assert states["demo-a1mini-2"].status == "standby"


def test_demo_files_trigger_different_findings():
    target = {"name": "Snapmaker U1", "kind": "moonraker", "model": "u1", "nozzles": 4}
    verdicts = {name: analyze(demo_gcode(name), name, target) for name in DEMO_FILES}
    assert verdicts["gearbox_housing_PETG.gcode"]["verdict"] == "ok", verdicts["gearbox_housing_PETG.gcode"]["findings"]
    assert {f["code"] for f in verdicts["lamp_shade_PLA.gcode"]["findings"]} >= {"flow", "no_fan"}
    assert "wrong_printer" in {f["code"] for f in verdicts["bracket_A1mini_profile.gcode"]["findings"]}


def test_demo_commands_change_the_simulation(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = create_driver({"id": "d", "name": "Demo", "type": "demo", "model": "u1", "scenario": "printing"},
                               hub._on_state)
        hub.drivers["d"], hub.states["d"] = driver, driver.state
        await hub.perform("d", "pause", {})
        assert driver.state.status == "paused"
        await hub.perform("d", "resume", {})
        assert driver.state.status == "printing"
        files = await hub.list_files("d")
        report = await hub.analyze_printer_file("d", files[0]["name"])
        assert report["target"] == "Demo"

    asyncio.run(scenario())
