"""The setup routes for network cameras (ampi/setup_api.py): the ONVIF search, the streams of a camera and the
preview of its stream, in the demo and for real cameras, plus the login a settings form sends."""

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import config, local_camera, onvif, setup_api, sysinfo
from ampi.i18n import tr
from ampi.printers.base import PrinterError
from ampi.web import create_app
from tests.test_setup import FULL, READ, demo_hub

JPEG = b"\xff\xd8image\xff\xd9"

SAVED = {"id": "cam1", "name": "Cam", "type": "moonraker", "host": "192.168.1.50", "port": 80,
         "camera_url": "rtsp://192.0.2.60:554/s1", "camera_user": "bob", "camera_password": "geheim"}
PRINTER = {"id": "voron", "name": "Voron", "type": "moonraker", "host": "192.168.1.50", "port": 80}

MASK_ERROR = "Enter the camera's password again: the saved one belongs to another camera address."


def hub_with(tmp_path, monkeypatch, printers):
    hub = demo_hub(tmp_path, monkeypatch)
    hub.config.update({"printers": printers})
    return hub


# --- camera_login ---------------------------------------------------------------------------------------------------
def test_camera_login_takes_user_and_password_as_sent_cut_to_the_maximum():
    long = "x" * (config.MAX_CAMERA_LOGIN + 20)
    user, password = setup_api.camera_login({"user": "  admin  ", "password": "secret"}, [SAVED], "")
    assert (user, password) == ("admin", "secret")
    user, password = setup_api.camera_login({"user": f" {long} ", "password": long}, [], "")
    assert user == "x" * config.MAX_CAMERA_LOGIN
    assert password == "x" * config.MAX_CAMERA_LOGIN
    assert setup_api.camera_login({}, [], "") == ("", "")


def test_camera_login_restores_the_saved_password_for_the_same_host():
    data = {"user": " bob ", "password": config.MASK, "printer": "cam1"}
    # the ONVIF device address of the camera whose stream is saved
    assert setup_api.camera_login(data, [SAVED], "http://192.0.2.60/onvif/device_service") == ("bob", "geheim")
    # the host comparison ignores case and the stream's port
    saved = dict(SAVED, camera_url="rtsp://MyCam.local:554/s1")
    assert setup_api.camera_login(data, [saved], "http://mycam.local/onvif/device_service") == ("bob", "geheim")


@pytest.mark.parametrize("data, printers, address", [
    ({"password": config.MASK, "printer": "cam1"}, [SAVED], "http://192.0.2.61/onvif/device_service"),
    ({"password": config.MASK, "printer": "unknown"}, [SAVED], "http://192.0.2.60/onvif/device_service"),
    ({"password": config.MASK, "printer": "voron"}, [PRINTER], "http://192.0.2.60/onvif/device_service"),
    ({"password": config.MASK, "printer": "cam1"}, [SAVED], ""),
    ({"password": config.MASK, "printer": "cam1"}, [SAVED], "192.0.2.60"),
])
def test_camera_login_refuses_the_saved_password_for_another_camera(data, printers, address):
    # a bare host name names no host for urlsplit, so it is refused like an empty address
    with pytest.raises(ValueError) as caught:
        setup_api.camera_login(data, printers, address)
    assert str(caught.value) == tr(MASK_ERROR)


# --- demo_streams ---------------------------------------------------------------------------------------------------
def test_demo_streams_offers_the_two_demo_streams_with_the_sub_stream_chosen():
    streams = setup_api.demo_streams("http://192.0.2.60/onvif/device_service")
    assert [p["address"] for p in streams["profiles"]] == ["rtsp://192.0.2.60:554/stream1",
                                                           "rtsp://192.0.2.60:554/stream2"]
    assert all("path" not in p for p in streams["profiles"])
    assert streams["choice"] == "sub"


# --- The routes: a monitoring token only watches --------------------------------------------------------------------
def test_a_monitoring_token_may_not_search_stream_or_preview_network_cameras(tmp_path, monkeypatch):
    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            for path, body in (("/api/cameras/network/search", {}),
                               ("/api/cameras/network/streams", {"address": "192.0.2.60"}),
                               ("/api/cameras/network/preview", {"address": "rtsp://192.0.2.60:554/stream2"})):
                resp = await client.post(path, json=body, headers=READ)
                assert resp.status == 403, path
        hub.db.close()
    asyncio.run(scenario())


# --- The routes in the demo -----------------------------------------------------------------------------------------
def test_the_network_camera_routes_in_the_demo(tmp_path, monkeypatch):
    # no no_sleep here: setup_api.asyncio is the asyncio module itself, patching its sleep stalls the test client

    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            found = await (await client.post("/api/cameras/network/search", json={}, headers=FULL)).json()
            assert found["cameras"] == setup_api.DEMO_CAMERAS and found["container"] is False

            resp = await client.post("/api/cameras/network/streams", json={"address": "192.0.2.60"}, headers=FULL)
            assert resp.status == 200
            assert await resp.json() == setup_api.demo_streams("http://192.0.2.60/onvif/device_service")

            resp = await client.post("/api/cameras/network/preview",
                                     json={"address": "rtsp://192.0.2.60:554/stream2"}, headers=FULL)
            # the demo printer's drawn picture, in its own format (the page shows any image)
            assert resp.status == 200 and resp.content_type.startswith("image/")
            assert resp.headers["Cache-Control"] == "no-store"
            assert await resp.read()
        hub.db.close()
    asyncio.run(scenario())


# --- The search outside the demo ------------------------------------------------------------------------------------
def test_the_search_outside_the_demo_asks_onvif(tmp_path, monkeypatch):
    found_cameras = [{"name": "Print room", "hardware": "Demo IP Camera", "host": "192.0.2.60",
                      "xaddr": "http://192.0.2.60/onvif/device_service"}]
    calls = []

    async def find():
        calls.append(True)
        return found_cameras

    async def scenario():
        hub = hub_with(tmp_path, monkeypatch, [PRINTER])
        monkeypatch.setattr(sysinfo, "in_container", lambda: False)
        monkeypatch.setattr(onvif, "find_cameras", find)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/cameras/network/search", json={}, headers=FULL)
            assert resp.status == 200
            body = await resp.json()
            assert body["cameras"] == found_cameras and body["container"] is False
        hub.db.close()
    asyncio.run(scenario())
    assert calls == [True]


def test_the_search_in_a_container_does_not_ask_the_network(tmp_path, monkeypatch):
    calls = []

    async def find():
        calls.append(True)
        return [{"name": "must not be asked"}]

    async def scenario():
        hub = hub_with(tmp_path, monkeypatch, [PRINTER])
        monkeypatch.setattr(sysinfo, "in_container", lambda: True)
        monkeypatch.setattr(onvif, "find_cameras", find)
        async with TestClient(TestServer(create_app(hub))) as client:
            body = await (await client.post("/api/cameras/network/search", json={}, headers=FULL)).json()
            assert body == {"cameras": [], "container": True}
        hub.db.close()
    asyncio.run(scenario())
    assert calls == []


def test_a_broken_search_costs_only_the_list(tmp_path, monkeypatch):
    async def broken():
        raise RuntimeError("network is down")

    async def scenario():
        hub = hub_with(tmp_path, monkeypatch, [PRINTER])
        monkeypatch.setattr(sysinfo, "in_container", lambda: False)
        monkeypatch.setattr(onvif, "find_cameras", broken)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/cameras/network/search", json={}, headers=FULL)
            assert resp.status == 200
            assert await resp.json() == {"cameras": [], "container": False}
        hub.db.close()
    asyncio.run(scenario())


# --- The streams outside the demo -----------------------------------------------------------------------------------
def _recording_read_streams(monkeypatch, result=None, error=None):
    calls = []

    async def read_streams(xaddr, user="", password=""):
        calls.append((xaddr, user, password))
        if error is not None:
            raise error
        return result if result is not None else {"profiles": [{"token": "main", "address": "rtsp://192.0.2.60:554/s1"}],
                                                   "choice": "main"}
    monkeypatch.setattr(onvif, "read_streams", read_streams)
    return calls


def test_the_streams_need_a_home_network_address(tmp_path, monkeypatch):
    async def scenario():
        hub = hub_with(tmp_path, monkeypatch, [PRINTER])
        calls = _recording_read_streams(monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/cameras/network/streams", json={"address": ""}, headers=FULL)
            assert resp.status == 400
            assert (await resp.json())["error"] == tr("Enter the camera's IP address, e.g. 192.168.1.50.")

            resp = await client.post("/api/cameras/network/streams", json={"address": "8.8.8.8"}, headers=FULL)
            assert resp.status == 400
            assert (await resp.json())["error"] == tr("AMPI only asks cameras in the home network.")
        hub.db.close()
        assert calls == []
    asyncio.run(scenario())


def test_the_streams_are_read_with_the_login_from_the_form(tmp_path, monkeypatch):
    async def scenario():
        hub = hub_with(tmp_path, monkeypatch, [PRINTER])
        calls = _recording_read_streams(monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/cameras/network/streams",
                                     json={"address": "192.0.2.60", "user": " admin ", "password": "secret"},
                                     headers=FULL)
            assert resp.status == 200
            assert (await resp.json())["choice"] == "main"
        hub.db.close()
        assert calls == [("http://192.0.2.60/onvif/device_service", "admin", "secret")]
    asyncio.run(scenario())


def test_the_streams_take_the_saved_password_only_for_its_own_camera(tmp_path, monkeypatch):
    async def scenario():
        hub = hub_with(tmp_path, monkeypatch, [SAVED])
        calls = _recording_read_streams(monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/cameras/network/streams",
                                     json={"address": "192.0.2.60", "user": "bob",
                                           "password": config.MASK, "printer": "cam1"}, headers=FULL)
            assert resp.status == 200
            resp = await client.post("/api/cameras/network/streams",
                                     json={"address": "192.0.2.61", "user": "bob",
                                           "password": config.MASK, "printer": "cam1"}, headers=FULL)
            assert resp.status == 400
            assert (await resp.json())["error"] == tr(MASK_ERROR)
        hub.db.close()
        assert calls == [("http://192.0.2.60/onvif/device_service", "bob", "geheim")]
    asyncio.run(scenario())


def test_a_camera_that_refuses_its_streams_says_so(tmp_path, monkeypatch):
    async def scenario():
        hub = hub_with(tmp_path, monkeypatch, [PRINTER])
        _recording_read_streams(monkeypatch, error=onvif.OnvifError("x"))
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/cameras/network/streams", json={"address": "192.0.2.60"}, headers=FULL)
            assert resp.status == 400
            assert (await resp.json())["error"] == "x"
        hub.db.close()
    asyncio.run(scenario())


# --- The preview outside the demo -----------------------------------------------------------------------------------
@pytest.mark.parametrize("address", ["usb:USB Camera", "http://192.0.2.60/x", "rtsp://8.8.8.8/x", ""])
def test_the_preview_shows_only_a_home_network_stream(tmp_path, monkeypatch, address):
    async def scenario():
        hub = hub_with(tmp_path, monkeypatch, [PRINTER])
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/cameras/network/preview", json={"address": address}, headers=FULL)
            assert resp.status == 400
            assert (await resp.json())["error"] == tr(
                "Only the stream of a network camera in the home network (rtsp:// or rtsps://) can be shown here.")
        hub.db.close()
    asyncio.run(scenario())


def test_the_preview_captures_with_the_login_and_the_saved_password_for_MASK(tmp_path, monkeypatch):
    seen = []

    class Camera:
        async def capture_one(self):
            return JPEG

    def camera(address, user="", password=""):
        seen.append((address, user, password))
        return Camera()

    async def scenario():
        hub = hub_with(tmp_path, monkeypatch, [SAVED])
        monkeypatch.setattr(local_camera, "camera", camera)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/cameras/network/preview",
                                     json={"address": "rtsp://192.0.2.60:554/s1", "user": " bob ",
                                           "password": config.MASK, "printer": "cam1"}, headers=FULL)
            assert resp.status == 200 and resp.content_type.startswith("image/jpeg")
            assert resp.headers["Cache-Control"] == "no-store"
            assert await resp.read() == JPEG
        hub.db.close()
    asyncio.run(scenario())
    assert seen == [("rtsp://192.0.2.60:554/s1", "bob", "geheim")]


def test_a_preview_without_a_picture_is_a_404_with_the_reason(tmp_path, monkeypatch):
    class Gone:
        async def capture_one(self):
            raise PrinterError("kein Bild")

    async def scenario():
        hub = hub_with(tmp_path, monkeypatch, [PRINTER])
        monkeypatch.setattr(local_camera, "camera", lambda address, user="", password="": Gone())
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/cameras/network/preview",
                                     json={"address": "rtsp://192.0.2.60:554/s1"}, headers=FULL)
            assert resp.status == 404
            assert (await resp.json())["error"] == "kein Bild"
        hub.db.close()
    asyncio.run(scenario())


def test_the_local_preview_still_refuses_a_network_address(tmp_path, monkeypatch):
    async def scenario():
        hub = hub_with(tmp_path, monkeypatch, [PRINTER])
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/cameras/local/preview",
                                     json={"address": "rtsp://192.0.2.60:554/s1"}, headers=FULL)
            assert resp.status == 400
        hub.db.close()
    asyncio.run(scenario())
