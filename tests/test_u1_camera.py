"""Snapmaker U1 camera: AMPI wakes it, keeps it awake while someone watches and puts it back to sleep."""

import asyncio
import time
from email.utils import formatdate

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ampi.hub import Hub
from ampi.printers import moonraker
from ampi.printers.moonraker import MoonrakerPrinter
from ampi.web import create_app
from tests.test_server import add_fake_printer
from tests.test_plugin_vision import install_fake_vision

OLD = b"\xff\xd8old\xff\xd9"
FRESH = b"\xff\xd8fresh\xff\xd9"
U1_OBJECTS = ["print_stats", "webhooks", "toolhead", "heater_bed", "defect_detection", "print_task_config",
              "extruder", "extruder1", "extruder2", "extruder3"]


class FakeU1:
    """Moonraker of a U1 whose camera renews monitor.jpg only after camera.start_monitor."""

    def __init__(self, awake: bool = False, wakes: bool = True):
        self.awake, self.wakes = awake, wakes
        self.calls: list[str] = []
        self.taken = time.time() - 86400          # the last image is from yesterday
        self.app = web.Application()
        r = self.app.router
        r.add_get("/server/info", lambda req: web.json_response({"result": {"klippy_state": "ready"}}))
        r.add_get("/printer/objects/list", lambda req: web.json_response({"result": {"objects": U1_OBJECTS}}))
        r.add_get("/printer/objects/query",
                  lambda req: web.json_response({"result": {"status": {"configfile": {"settings": {}}}}}))
        r.add_get("/server/webcams/list", lambda req: web.json_response({"result": {"webcams": []}}))
        r.add_get("/server/files/camera/monitor.jpg", self.image)
        r.add_get("/websocket", self.websocket)

    async def image(self, request):
        now = time.time()
        if self.awake:
            self.taken = now
        return web.Response(body=FRESH if self.awake else OLD, content_type="image/jpeg",
                            headers={"Date": formatdate(now, usegmt=True),
                                     "Last-Modified": formatdate(self.taken, usegmt=True)})

    async def websocket(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            data = msg.json()
            method, reply = data["method"], {"jsonrpc": "2.0", "id": data["id"]}
            self.calls.append(method)
            if method == "printer.objects.subscribe":
                reply["result"] = {"status": {"print_stats": {"state": "standby"}, "webhooks": {"state": "ready"}}}
            elif method == "camera.start_monitor" and self.wakes:
                self.awake = True
                reply["result"] = {"state": "success", "url": "/files/camera/monitor.jpg"}
            elif method == "camera.stop_monitor":
                self.awake = False
                reply["result"] = {"state": "success"}
            else:
                reply["error"] = {"code": 500, "message": "camera service not running"}
            await ws.send_json(reply)
        return ws


async def connected_driver(server: TestServer) -> MoonrakerPrinter:
    driver = MoonrakerPrinter({"id": "u1", "name": "U1", "host": server.host, "port": server.port},
                              lambda state: None)
    await driver.start()
    for _ in range(200):
        if driver._ws is not None:
            return driver
        await asyncio.sleep(0.02)
    raise AssertionError("driver did not connect")


def test_sleeping_camera_is_woken_and_put_back_to_sleep(monkeypatch):
    monkeypatch.setattr(moonraker, "CAMERA_IDLE_S", 0.3)

    async def scenario():
        fake = FakeU1()
        async with TestServer(fake.app) as server:
            driver = await connected_driver(server)
            try:
                assert driver._monitor_camera                  # recognised as a U1, without a webcam entry
                body, _ = await driver.snapshot()
                assert body == FRESH and driver.stale_image_time is None
                await driver.snapshot()                        # within the keep-alive interval: no new call
                assert fake.calls.count("camera.start_monitor") == 1
                await asyncio.sleep(0.6)                       # nobody watching: back to sleep
                assert "camera.stop_monitor" in fake.calls and not fake.awake
            finally:
                await driver.stop()
    asyncio.run(scenario())


def test_camera_kept_running_by_another_app_is_left_alone(monkeypatch):
    monkeypatch.setattr(moonraker, "CAMERA_IDLE_S", 0.3)

    async def scenario():
        fake = FakeU1(awake=True)                              # e.g. the Snapmaker app shows the camera
        async with TestServer(fake.app) as server:
            driver = await connected_driver(server)
            try:
                body, _ = await driver.snapshot()
                assert body == FRESH
                await asyncio.sleep(0.6)
                assert "camera.stop_monitor" not in fake.calls and fake.awake
            finally:
                await driver.stop()
            assert "camera.stop_monitor" not in fake.calls     # not on shutdown either
    asyncio.run(scenario())


def test_camera_that_stays_asleep_reports_the_image_time():
    async def scenario():
        fake = FakeU1(wakes=False)
        async with TestServer(fake.app) as server:
            driver = await connected_driver(server)
            try:
                body, _ = await driver.snapshot()
                assert body == OLD and abs(driver.stale_image_time - fake.taken) < 1.5
                await driver.snapshot()                        # next attempt only after CAMERA_RETRY_S
                assert fake.calls.count("camera.start_monitor") == 1
            finally:
                await driver.stop()
    asyncio.run(scenario())


def test_old_image_is_marked_in_the_web_view_and_skipped_by_vision(tmp_path, monkeypatch):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)
            driver.state.camera = True
            taken = [1797100000.0]

            async def snapshot():
                driver.stale_image_time = taken[0]
                return OLD, "image/jpeg"
            driver.snapshot = snapshot
            resp = await client.get("/api/printers/u1/snapshot")
            assert resp.status == 200 and resp.headers["X-Image-Time"] == "1797100000"

            judged = []

            async def fake_ai(data, mime):
                judged.append(data)
                return {"failing": False, "confidence": 0.0}
            install_fake_vision(monkeypatch, fake_ai)
            result = await hub.vision.check("u1", alert=False)
            assert result.get("error") and not judged          # an old image is not judged

            taken[0] = None                                     # the camera is live again
            resp = await client.get("/api/printers/u1/snapshot")
            assert "X-Image-Time" not in resp.headers
    asyncio.run(scenario())


def test_homing_may_take_longer_than_other_gcode():
    driver = MoonrakerPrinter({"id": "u1", "name": "U1", "host": "localhost"}, lambda state: None)
    seen = {}

    async def fake_request(method, path, **kwargs):
        seen[kwargs["params"]["script"]] = kwargs["timeout"].total
        return {}
    driver._request = fake_request

    async def scenario():
        await driver.home()
        await driver.heaters_off()
    asyncio.run(scenario())
    assert seen == {"G28": moonraker.HOME_TIMEOUT_S, "TURN_OFF_HEATERS": moonraker.GCODE_TIMEOUT_S}
