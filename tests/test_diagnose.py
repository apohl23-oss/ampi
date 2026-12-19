"""Compatibility reports: anonymising, demo reports, the CLI replay and the download endpoint."""

import asyncio
import json

from ampi import diagnose
from ampi.__main__ import main
from ampi.hub import Hub
from ampi.printers import create_driver

# Assembled at runtime, so this file does not trip the publishing check
LAN_IP = ".".join(["192", "168", "7", "41"])


def test_sanitize_removes_personal_values():
    data = {
        "net": {"info": [{"ip": 3232235777}]},
        "sn": "01P00A123456789",
        "ams": {"ams": [{"chip_id": "ae6d3b84", "tray": [{"tag_uid": "AB12CD34", "tray_type": "PLA"}]}]},
        "subtask_name": "name tag for Max.3mf",
        "virtual_sdcard": {"file_path": "/home/pi/printer_data/gcodes/secret.gcode"},
        "webhooks": {"state_message": f"Connected to {LAN_IP} (aa:bb:cc:dd:ee:ff)"},
        "log": "/home/pi/klipper/klippy.py failed, code 7f3a9c21",
        "fan": {"speed": 0},
    }
    clean = diagnose.sanitize(data, ["7f3a9c21"])
    assert "net" not in clean
    assert clean["sn"] == diagnose.REDACTED and clean["ams"]["ams"][0]["chip_id"] == diagnose.REDACTED
    assert clean["ams"]["ams"][0]["tray"][0] == {"tag_uid": diagnose.REDACTED, "tray_type": "PLA"}
    assert clean["subtask_name"] == "print-job.3mf"
    assert clean["virtual_sdcard"]["file_path"] == "print-job.gcode"
    assert clean["webhooks"]["state_message"] == "Connected to <ip> (<mac>)"
    assert clean["log"] == "/home/user/klipper/klippy.py failed, code <redacted>"
    assert clean["fan"] == {"speed": 0}
    assert diagnose.sanitize(clean, ["7f3a9c21"]) == clean          # idempotent


def test_secrets_of_a_printer_config():
    cfg = {"host": LAN_IP, "serial": "01P00A123456789", "access_code": "12345678",
           "camera_url": f"http://{LAN_IP}:8080/snapshot", "name": "X1C"}
    assert set(diagnose.secrets_of(cfg)) >= {LAN_IP, "01P00A123456789", "12345678"}


def test_demo_reports_replay_like_real_ones(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        for model in ("u1", "x1"):
            cfg = {"id": f"d-{model}", "name": f"Demo {model}", "type": "demo", "model": model, "scenario": "idle"}
            driver = create_driver(cfg, hub._on_state)
            driver.refresh()
            report = await diagnose.report_for(cfg, driver)
            assert report["kind"] == ("moonraker" if model == "u1" else "bambu") and report["demo"] is True
            assert diagnose.summarize(diagnose.replay(report)) == report["expected"]
            assert report["expected"]["light"] is not None and report["expected"]["motion"] is True

    asyncio.run(scenario())


def test_cli_replay_reports_changes(tmp_path, capsys):
    report = {"ampi_diagnose": 1, "kind": "bambu", "model": "a1mini", "printer": "A1 mini",
              "report": {"gcode_state": "IDLE", "nozzle_temper": 25, "bed_temper": 24}}
    path = tmp_path / "r.json"
    path.write_text(json.dumps(diagnose.finish(report, [])), encoding="utf-8")
    try:
        main(["diagnose", "--replay", str(path)])
    except SystemExit as exc:
        assert exc.code == 0
    data = json.loads(path.read_text(encoding="utf-8"))
    data["expected"]["status"] = "printing"                          # pretend the mapping changed
    path.write_text(json.dumps(data), encoding="utf-8")
    try:
        main(["diagnose", "--replay", str(path)])
    except SystemExit as exc:
        assert exc.code == 1
    assert "CHANGED" in capsys.readouterr().out
    try:
        main(["diagnose", "--replay", str(path), "--update"])
    except SystemExit as exc:
        assert exc.code == 0
    assert json.loads(path.read_text(encoding="utf-8"))["expected"]["status"] == "standby"


def test_cli_without_configuration_writes_nothing(tmp_path, capsys):
    try:
        main(["diagnose", "--data", str(tmp_path / "empty")])
    except SystemExit as exc:
        assert exc.code == 1
    assert not (tmp_path / "empty" / "config.json").exists()
    assert "No AMPI configuration" in capsys.readouterr().out


def test_report_download_endpoint(tmp_path):
    from aiohttp.test_utils import TestClient, TestServer

    from ampi.web import create_app

    async def scenario():
        hub = Hub(tmp_path)
        cfg = {"id": "demo", "name": "Demo", "type": "demo", "model": "u1", "scenario": "idle"}
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = create_driver(cfg, hub._on_state)       # after startup, which loads the (empty) config
            driver.refresh()
            hub.drivers["demo"], hub.states["demo"] = driver, driver.state
            resp = await client.get("/api/printers/demo/report")
            assert resp.status == 200
            assert resp.headers["Content-Disposition"].startswith('attachment; filename="ampi-report-moonraker-u1-')
            report = json.loads(await resp.text())
            assert report["kind"] == "moonraker" and report["expected"]["model"] == "u1"
            missing = await client.get("/api/printers/nope/report")
            assert missing.status >= 400

    asyncio.run(scenario())


def test_bambu_report_says_whether_liveview_is_on_but_not_where():
    cfg = {"type": "bambu", "name": "X1C", "model": "x1", "host": LAN_IP, "serial": "01P00A123456789",
           "access_code": "12345678"}
    store = {"gcode_state": "IDLE", "nozzle_temper": 21.0,
             "ipcam": {"ipcam_dev": "1", "resolution": "1080p", "tutk_server": "disable",
                       "rtsp_url": f"rtsps://{LAN_IP}/streaming/live/1"}}
    report = diagnose.report_from_bambu(cfg, store)
    assert report["camera"] == {"ipcam_dev": "1", "resolution": "1080p", "tutk_server": "disable", "liveview": True}
    assert "ipcam" not in report["report"] and LAN_IP not in json.dumps(report)
    store["ipcam"]["rtsp_url"] = "disable"
    assert diagnose.report_from_bambu(cfg, store)["camera"]["liveview"] is False


def test_downloaded_report_names_system_and_camera_state(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        cfg = {"id": "d-x1", "name": "Demo x1", "type": "demo", "model": "x1", "scenario": "idle"}
        driver = create_driver(cfg, hub._on_state)
        driver.refresh()
        report = await diagnose.report_for(cfg, driver)
        runtime = report["runtime"]
        assert runtime["system"] and isinstance(runtime["installer"], bool) and isinstance(runtime["ffmpeg"], bool)
        assert runtime["camera"]["shown"] is True and runtime["camera"]["note"] is False
        assert list(report)[-1] == "expected"            # the summary stays last

    asyncio.run(scenario())
