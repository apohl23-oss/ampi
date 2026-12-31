"""Bambu Lab printers with two cameras (the SwapTek H3C): the cameras their live view can show, the switch between
them (as Bambu Studio's camera button sends it) and the check whether a second stream would show both at once."""

import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import diagnose
from ampi.hub import Hub
from ampi.model import PrinterState
from ampi.printers import NotSupported, PrinterError, bambu_liveview, create_driver
from ampi.printers.bambu import BambuPrinter, map_report
from ampi.web import create_app
from tests.test_server import add_fake_printer

FIXTURES = Path(__file__).parent / "fixtures" / "printers"
TWO = {"support_liveview_cams": [4, 5], "current_liveview": 4}


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("ipcam, expected", [
    ({"support_liveview_cams": [4, 5], "current_liveview": 5}, (["main", "birdseye"], "birdseye")),
    ({"support_liveview_cams": [5, 4], "current_liveview": 4}, (["birdseye", "main"], "main")),   # printer's order
    ({"support_liveview_cams": [4, 5]}, (["main", "birdseye"], "")),                # it does not say which
    ({"support_liveview_cams": [4, 5], "current_liveview": 9}, (["main", "birdseye"], "")),
    ({"support_liveview_cams": [4, 5], "current_liveview": True}, (["main", "birdseye"], "")),
    ({"support_liveview_cams": [4], "current_liveview": 4}, ([], "")),               # one camera: nothing to switch
    ({"support_liveview_cams": [4, 4]}, ([], "")),
    ({"support_liveview_cams": [4, True, "5", 7]}, ([], "")),                       # only known ids count
    ({"support_liveview_cams": "4,5"}, ([], "")),
    ({}, ([], "")),
])
def test_the_cameras_come_from_the_ipcam_block(ipcam, expected):
    assert bambu_liveview.views({"ipcam": ipcam}) == expected


def test_no_ipcam_block_means_one_camera():
    assert bambu_liveview.views({}) == ([], "")
    assert bambu_liveview.views({"ipcam": "disable"}) == ([], "")


def test_the_report_maps_the_cameras_onto_the_state():
    h3c = load("bambu-h3c-printing")
    store = copy.deepcopy(h3c["report"])
    store["ipcam"] = {**TWO, "rtsp_url": "rtsps://192.168.1.50/streaming/live/1"}
    state = PrinterState(id="h3c", name="H3C", kind="bambu")
    map_report(state, store, "h3c")
    assert (state.camera_views, state.camera_view) == (["main", "birdseye"], "main")
    assert state.to_dict()["camera_views"] == ["main", "birdseye"]          # what the page gets
    # A printer with one camera has nothing to switch
    assert diagnose.replay(load("bambu-x1c-ams")).camera_views == []


def test_a_replayed_report_keeps_the_cameras():
    report = load("bambu-h3c-printing")
    report["camera"] = {**report.get("camera", {}), **TWO}
    assert diagnose.replay(report).camera_views == ["main", "birdseye"]


def h3c(control: bool = False):
    printer = BambuPrinter({"id": "h3c", "name": "H3C", "type": "bambu", "serial": "S1", "model": "h3c", "control": control,
                            "host": "192.168.1.50", "access_code": "12345678"}, lambda s: None)
    sent = []

    def publish(topic, payload):
        sent.append((topic, json.loads(payload)))
        return SimpleNamespace(rc=0)
    printer._client = SimpleNamespace(publish=publish, subscribe=lambda *a: None)
    printer._connected = True
    return printer, sent


def test_the_switch_sends_bambu_studios_request_also_with_control_off():
    printer, sent = h3c(control=False)
    assert printer.state.can_control is False
    printer.state.camera_views = ["main", "birdseye"]
    asyncio.run(printer.select_camera("birdseye"))
    (topic, message), = sent
    assert topic == "device/S1/request"
    request = message["camera"]
    assert request.pop("sequence_id").isdigit()
    assert request == {"command": "change_liveview_cam_idx", "camera_id": 5, "peer_name": "studio", "version": 1}
    asyncio.run(printer.select_camera("main"))
    assert sent[1][1]["camera"]["camera_id"] == 4


def test_the_switch_refuses_a_camera_the_printer_does_not_have():
    printer, sent = h3c()
    with pytest.raises(NotSupported):                    # one camera
        asyncio.run(printer.select_camera("birdseye"))
    printer.state.camera_views = ["main", "birdseye"]
    with pytest.raises(PrinterError):
        asyncio.run(printer.select_camera("chamber"))
    assert sent == []


def test_the_switch_needs_the_connection():
    printer, sent = h3c()
    printer.state.camera_views = ["main", "birdseye"]
    printer._connected = False
    with pytest.raises(PrinterError):
        asyncio.run(printer.select_camera("birdseye"))
    assert sent == []


def test_other_printers_have_one_camera(tmp_path):
    driver = add_fake_printer(Hub(tmp_path))
    with pytest.raises(NotSupported):
        asyncio.run(driver.select_camera("birdseye"))


# --- Second stream ------------------------------------------------------------------------------------------------

def test_the_second_stream_is_checked_only_with_two_rtsps_cameras(monkeypatch):
    seen = []

    async def delivers(ffmpeg, url, timeout=bambu_liveview.PROBE_TIMEOUT_S):
        seen.append(url)
        return True
    monkeypatch.setattr(bambu_liveview, "stream_delivers", delivers)
    printer, _ = h3c()
    printer._camera_mode = "rtsp"
    assert asyncio.run(printer.second_stream()) is None          # one camera: nothing to check
    printer.state.camera_views = ["main", "birdseye"]
    assert asyncio.run(printer.second_stream()) is True
    assert seen == ["rtsps://bblp:12345678@192.168.1.50:322/streaming/live/2"]
    assert printer._rtsp_url().endswith("/streaming/live/1")       # the live view keeps the first
    printer._camera_mode = "jpeg"
    assert asyncio.run(printer.second_stream()) is None


class FakeProc:
    def __init__(self, out: bytes, delay: float = 0.0):
        self.out, self.delay, self.returncode = out, delay, None

    async def communicate(self):
        await asyncio.sleep(self.delay)
        self.returncode = 0
        return self.out, b""

    def kill(self):
        self.returncode = -9

    async def wait(self):
        return self.returncode


@pytest.mark.parametrize("out, delay, expected", [
    (b"\xff\xd8\xff\xe0 jpeg", 0.0, True),
    (b"", 0.0, False),                          # the path gives no image
    (b"<html>", 0.0, False),
    (b"\xff\xd8 late", 1.0, False),             # not within the time
])
def test_stream_delivers(monkeypatch, out, delay, expected):
    args = []

    async def spawn(*argv, **kwargs):
        args.append(argv)
        return FakeProc(out, delay)
    monkeypatch.setattr(bambu_liveview.asyncio, "create_subprocess_exec", spawn)
    procs = []

    async def spawn_kept(*argv, **kwargs):
        procs.append(await spawn(*argv, **kwargs))
        return procs[-1]
    monkeypatch.setattr(bambu_liveview.asyncio, "create_subprocess_exec", spawn_kept)
    assert asyncio.run(bambu_liveview.stream_delivers("ffmpeg", "rtsps://x/streaming/live/2", timeout=0.2)) is expected
    assert args[0][0] == "ffmpeg" and "rtsps://x/streaming/live/2" in args[0]
    assert procs[0].returncode is not None                   # ffmpeg never outlives the check, also not on a timeout


def test_stream_delivers_without_ffmpeg(monkeypatch):
    async def spawn(*argv, **kwargs):
        raise FileNotFoundError("ffmpeg")
    monkeypatch.setattr(bambu_liveview.asyncio, "create_subprocess_exec", spawn)
    assert asyncio.run(bambu_liveview.stream_delivers("ffmpeg", "rtsps://x/streaming/live/2")) is False


def test_the_report_keeps_the_cameras_and_says_whether_a_second_stream_delivers(monkeypatch):
    async def delivers(ffmpeg, url, timeout=bambu_liveview.PROBE_TIMEOUT_S):
        return False
    monkeypatch.setattr(bambu_liveview, "stream_delivers", delivers)
    printer, _ = h3c()
    printer._camera_mode = "rtsp"
    store = copy.deepcopy(load("bambu-h3c-printing")["report"])
    store["ipcam"] = {**TWO, "ipcam_dev": "1", "rtsp_url": "rtsps://192.168.1.50/streaming/live/1"}
    printer._store = store
    map_report(printer.state, store, "h3c")
    report = asyncio.run(diagnose.report_for(printer.cfg, printer))
    assert report["camera"]["support_liveview_cams"] == [4, 5] and report["camera"]["current_liveview"] == 4
    assert report["runtime"]["camera"]["second_stream"] is False
    text = json.dumps(report)
    assert "192.168.1.50" not in text and "12345678" not in text
    # One camera: the report has no second_stream at all
    store["ipcam"] = {"ipcam_dev": "1"}
    map_report(printer.state, store, "h3c")
    assert "second_stream" not in asyncio.run(diagnose.report_for(printer.cfg, printer))["runtime"]["camera"]


# --- Demo and route -----------------------------------------------------------------------------------------------

def demo(hub, **extra):
    cfg = {"id": "d-x1", "name": "Demo", "type": "demo", "model": "x1", "scenario": "printing", **extra}
    driver = create_driver(cfg, hub._on_state)
    driver.refresh()
    hub.drivers[cfg["id"]] = driver
    hub.states[cfg["id"]] = driver.state
    return driver


def test_a_demo_printer_with_two_cameras_switches(tmp_path):
    driver = demo(Hub(tmp_path), cameras=2)
    assert (driver.state.camera_views, driver.state.camera_view) == (["main", "birdseye"], "main")
    main = asyncio.run(driver.snapshot())[0]
    asyncio.run(driver.select_camera("birdseye"))
    assert driver.state.camera_view == "birdseye"
    assert asyncio.run(driver.snapshot())[0] != main                 # the other camera shows another picture
    plain = demo(Hub(tmp_path / "b"))
    assert plain.state.camera_views == []
    assert demo(Hub(tmp_path / "c"), cameras=2, camera=False).state.camera_views == []    # no camera, nothing to switch
    with pytest.raises(NotSupported):
        asyncio.run(plain.select_camera("birdseye"))


def test_the_route_switches_the_camera(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = demo(hub, cameras=2)                 # after the start, which loads the configured printers
            resp = await client.post("/api/printers/d-x1/camera-view", json={"view": "birdseye"})
            assert resp.status == 200 and (await resp.json())["view"] == "birdseye"
            assert driver.state.camera_view == "birdseye"
            resp = await client.post("/api/printers/d-x1/camera-view", json={"view": "chamber"})
            assert resp.status == 400
            resp = await client.post("/api/printers/d-x1/camera-view", json={})
            assert resp.status == 400
            resp = await client.post("/api/printers/nope/camera-view", json={"view": "main"})
            assert resp.status == 404
    asyncio.run(scenario())


def test_the_route_works_with_control_off(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = demo(hub, cameras=2)
            driver.state.can_control = False
            resp = await client.post("/api/printers/d-x1/camera-view", json={"view": "birdseye"})
            assert resp.status == 200
    asyncio.run(scenario())


@pytest.mark.parametrize("value, kept", [(2, True), (1, False), (True, False), ("2", False), (None, False)])
def test_the_demo_setting_for_two_cameras_survives_the_config_check(value, kept):
    from ampi import config
    stored = config.normalize_printer({"id": "d", "name": "D", "type": "demo", "model": "x1", "cameras": value}, set())
    assert ("cameras" in stored) is kept
