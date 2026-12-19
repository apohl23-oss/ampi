"""Live camera: frames helpers, the shared feed per printer and the MJPEG stream endpoint."""

import asyncio
import time

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ampi import camera as camera_module
from ampi import web as web_module
from ampi.camera import CameraFeed, CameraFeeds
from ampi.config import normalize_camera
from ampi.hub import Hub
from ampi.printers.base import poll_frames, split_jpegs, url_frames
from ampi.web import create_app
from tests.test_server import add_fake_printer

JPEG = b"\xff\xd8" + b"image" * 4 + b"\xff\xd9"


def fast(monkeypatch):
    monkeypatch.setattr(camera_module, "FEED_IDLE_S", 0.2)
    monkeypatch.setattr(camera_module, "FEED_RESTART_S", 0.1)


# --- Frames helpers -------------------------------------------------------------------------
def test_split_jpegs_keeps_the_unfinished_rest():
    buffer = b"--frame\r\n" + JPEG[:6]
    frames, rest = split_jpegs(buffer)
    assert frames == [] and rest == JPEG[:6]                 # from the SOI marker on
    frames, rest = split_jpegs(rest + JPEG[6:] + b"\xff")    # the rest completes in the next piece
    assert frames == [JPEG] and rest == b"\xff"              # a lone trailing 0xFF is kept
    frames, rest = split_jpegs(b"\xff\xd8" + b"x" * (4_000_000 + 10))
    assert frames == [] and rest == b""                      # oversize rest dropped
    two = JPEG + b"\r\n--frame\r\n" + JPEG
    frames, rest = split_jpegs(two)
    assert frames == [JPEG, JPEG] and rest == b""


def test_poll_frames_yields_new_images_once_and_waits_after_failures(monkeypatch):
    waited = []
    real_sleep = asyncio.sleep

    async def sleep(value):
        waited.append(value)
        await real_sleep(0)

    monkeypatch.setattr("ampi.printers.base.FRAME_RETRY_S", 2.0)
    monkeypatch.setattr("ampi.printers.base.asyncio.sleep", sleep)
    shots = iter([(JPEG, "image/jpeg"), (JPEG, "image/jpeg"), None, RuntimeError("x"), (JPEG + b"2", "image/jpeg")])

    async def fetch():
        shot = next(shots)
        if isinstance(shot, Exception):
            raise shot
        return shot

    async def scenario():
        out = []
        gen = poll_frames(fetch, 1000)
        try:
            async for frame in gen:
                out.append(frame)
                if len(out) == 2:
                    break
        finally:
            await gen.aclose()
        return out

    out = asyncio.run(scenario())
    assert out == [(JPEG, "image/jpeg"), (JPEG + b"2", "image/jpeg")]
    retries = [w for w in waited if w == 2.0]                # FRAME_RETRY_S after None and after the exception
    assert len(retries) == 2


# --- url_frames -----------------------------------------------------------------------------
def test_url_frames_drops_images_beyond_fps_and_reads_whole_jpegs():
    async def stream(request):
        resp = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame"})
        await resp.prepare(request)
        for _ in range(6):
            await resp.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + JPEG + b"\r\n")
        await resp.write_eof()
        return resp

    async def scenario():
        app = web.Application()
        app.router.add_get("/stream", stream)
        server = TestServer(app)
        await server.start_server()
        try:
            async with __import__("aiohttp").ClientSession() as session:
                out = []
                async for frame in url_frames(session, str(server.make_url("/stream")), 2):
                    out.append(frame)
                return out
        finally:
            await server.close()

    out = asyncio.run(scenario())
    assert 1 <= len(out) <= 4                                # 6 parts fast, at 2 fps
    assert all(body == JPEG and kind == "image/jpeg" for body, kind in out)


def test_url_frames_polls_a_snapshot_url():
    images = [JPEG, JPEG + b"b"]
    calls = []

    async def snap(request):
        calls.append(1)
        return web.Response(body=images[len(calls) - 1], content_type="image/jpeg")

    async def scenario():
        app = web.Application()
        app.router.add_get("/snap", snap)
        server = TestServer(app)
        await server.start_server()
        try:
            async with __import__("aiohttp").ClientSession() as session:
                out = []
                async for frame in url_frames(session, str(server.make_url("/snap")), 50):
                    out.append(frame)
                    if len(out) == 2:
                        break
                return out
        finally:
            await server.close()

    out = asyncio.run(scenario())
    assert [body for body, _ in out] == images and len(calls) == 2


# --- CameraFeed -----------------------------------------------------------------------------
class SlowCamera:
    """A driver whose frames() counts its starts and yields fresh images until stop()."""

    def __init__(self, fail=False):
        self.calls = 0
        self.closed = False
        self.fail = fail

    async def frames(self, fps):
        self.calls += 1
        try:
            if self.fail:
                raise RuntimeError("camera error")
            while True:
                yield JPEG + b"x" * (int(time.monotonic() * 1000) % 7) + bytes([self.calls]), "image/jpeg"
                await asyncio.sleep(0.01)
        finally:
            self.closed = True


def test_feed_shares_one_connection_and_stops_when_idle(monkeypatch):
    fast(monkeypatch)

    async def scenario():
        driver = SlowCamera()
        feed = CameraFeed(lambda: driver, lambda: 5)
        assert feed.latest() is None and not feed.running
        got = {"a": [], "b": []}
        newest_then = {}

        async def viewer(name, count):
            async for frame in feed.watch():
                if not got[name]:
                    newest_then[name] = feed.latest()    # the feed's newest image when this viewer got its first
                got[name].append(frame)
                if len(got[name]) >= count:
                    return

        a = asyncio.create_task(viewer("a", 3))
        await asyncio.sleep(0.05)                    # a starts the producer
        assert feed.running and feed.latest() is not None
        b = asyncio.create_task(viewer("b", 3))
        await asyncio.gather(a, b)
        assert driver.calls == 1                     # one frames() call for both viewers
        # b got the newest image at once, not an older one (the camera may have sent a newer one before b ran)
        assert got["a"] and got["b"] and got["b"][0] == newest_then["b"]
        await asyncio.sleep(0.4)                     # FEED_IDLE_S passed
        assert not feed.running and feed.latest() is None and driver.closed

    asyncio.run(scenario())


def test_feed_restarts_a_failing_frames(monkeypatch):
    fast(monkeypatch)

    async def scenario():
        driver = SlowCamera(fail=True)

        async def viewer():
            async for _ in feed.watch():
                return "frame"

        feed = CameraFeed(lambda: driver, lambda: 5)
        task = asyncio.create_task(viewer())
        await asyncio.sleep(0.35)
        assert driver.calls >= 2                     # restarted after FEED_RESTART_S
        assert driver.closed
        await feed.stop()
        assert await task is None                    # stop() ends every watch()
        assert not feed.running

    asyncio.run(scenario())


def test_feed_stop_ends_watches_and_closes_frames(monkeypatch):
    async def scenario():
        driver = SlowCamera()
        feed = CameraFeed(lambda: driver, lambda: 5)
        ended = []

        async def viewer():
            async for _ in feed.watch():
                pass
            ended.append(1)

        tasks = [asyncio.create_task(viewer()) for _ in range(2)]
        await asyncio.sleep(0.05)
        await feed.stop()
        await asyncio.wait_for(asyncio.gather(*tasks), 1)
        assert ended == [1, 1] and driver.closed and feed.latest() is None
        assert driver.calls == 1

    asyncio.run(scenario())


class SilentCamera:
    """A camera that sends nothing (asleep or broken): only the viewer check can end a closed view."""

    def __init__(self):
        self.closed = False

    async def frames(self, fps):
        try:
            await asyncio.sleep(3600)
            yield JPEG, "image/jpeg"
        finally:
            self.closed = True


def test_a_closed_view_is_noticed_while_the_camera_sends_nothing(monkeypatch):
    fast(monkeypatch)
    monkeypatch.setattr(camera_module, "VIEWER_CHECK_S", 0.05)

    async def scenario():
        driver = SilentCamera()
        feed = CameraFeed(lambda: driver, lambda: 5)
        connected = {"yes": True}

        async def viewer():
            async for _ in feed.watch(lambda: connected["yes"]):
                pass

        task = asyncio.create_task(viewer())
        await asyncio.sleep(0.12)
        assert not task.done() and feed.running        # still watching: no image, but connected
        connected["yes"] = False                         # the browser closed the view
        await asyncio.wait_for(task, 1)
        await asyncio.sleep(0.4)                         # FEED_IDLE_S passed: no endless polling of the camera
        assert not feed.running and driver.closed

    asyncio.run(scenario())


def test_a_reload_reconnects_a_replaced_driver_and_keeps_the_viewers(monkeypatch):
    fast(monkeypatch)

    async def scenario():
        old, new = SlowCamera(), SlowCamera()
        current = {"driver": old}
        feed = CameraFeed(lambda: current["driver"], lambda: 5)
        got = []

        async def viewer():
            async for frame in feed.watch():
                got.append(frame)

        task = asyncio.create_task(viewer())
        await asyncio.sleep(0.05)
        await feed.restart()                         # same driver: nothing happens
        assert old.calls == 1 and not old.closed
        current["driver"] = new                      # the reload replaced the driver
        await feed.restart()
        await asyncio.sleep(0.05)
        assert old.closed and new.calls == 1
        assert not task.done() and got               # the viewer is still there and gets images
        before = len(got)
        await asyncio.sleep(0.05)
        assert len(got) > before
        current["driver"] = None                     # the printer was removed: the viewers end
        await feed.restart()
        await asyncio.wait_for(task, 1)
        await feed.stop()

    asyncio.run(scenario())


def test_feeds_read_the_fps_from_the_config(tmp_path):
    from types import SimpleNamespace
    from ampi.config import Config

    hub = Hub(tmp_path)
    cam = CameraFeeds(hub)
    assert cam._fps(hub) == 5 and cam.latest("nope") is None
    assert CameraFeeds._fps(SimpleNamespace(config=Config(tmp_path / "c2") )) == 5
    data = hub.config.data
    data["camera"] = {"live_fps": 9}
    assert cam._fps(hub) == 9                     # read afresh every start
    assert CameraFeeds._fps(SimpleNamespace()) == 5.0


# --- Web ------------------------------------------------------------------------------------
class StreamDriver:
    pass


def _live_driver(hub, image=JPEG):
    driver = add_fake_printer(hub)
    driver.state.camera = True

    async def frames(fps):
        while True:
            yield image, "image/jpeg"
            await asyncio.sleep(0.01)

    async def snapshot():
        raise AssertionError("snapshot() must not be called while a feed runs")

    driver.frames = frames
    driver.snapshot = snapshot
    return driver


def test_stream_endpoint_sends_the_first_part_and_unregisters(tmp_path, monkeypatch):
    fast(monkeypatch)

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = _live_driver(hub)
            feed = hub.cameras.feed("u1")
            unknown = await client.get("/api/printers/other/stream")     # KeyError: the error middleware
            assert unknown.status in (400, 404) and (await unknown.json())["error"]
            resp = await client.get("/api/printers/u1/stream")
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "multipart/x-mixed-replace; boundary=ampiframe"
            assert resp.headers["Cache-Control"] == "no-store"
            part = await resp.content.readuntil(b"\r\n--ampiframe\r\n")
            assert JPEG in part and b"Content-Length: %d" % len(JPEG) in part
            resp.close()
            for _ in range(100):
                if not feed._viewers:
                    break
                await asyncio.sleep(0.01)
            assert feed._viewers == set()
            assert hub.cameras.latest("u1") is not None     # the idle feed keeps its newest image for a moment
            # no image at all: the endpoint answers with the existing catalogue text
            await hub.cameras.stop()
            shot = await client.get("/api/printers/u1/snapshot")
            assert shot.status == 404 and (await shot.json())["error"]
        await hub.cameras.stop()

    asyncio.run(scenario())


def test_snapshot_comes_from_the_running_feed(tmp_path, monkeypatch):
    fast(monkeypatch)

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            _live_driver(hub)
            resp = await client.get("/api/printers/u1/stream")
            assert resp.status == 200
            await resp.content.readuntil(b"\r\n--ampiframe\r\n")
            for _ in range(100):
                if hub.cameras.latest("u1"):
                    break
                await asyncio.sleep(0.01)
            shot = await client.get("/api/printers/u1/snapshot")
            assert shot.status == 200 and await shot.read() == JPEG and "X-Image-Time" not in shot.headers
            resp.close()
        await hub.cameras.stop()

    asyncio.run(scenario())


def test_stream_without_camera_is_404(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            add_fake_printer(hub)
            resp = await client.get("/api/printers/u1/stream")
            assert resp.status == 404 and "error" in await resp.json()

    asyncio.run(scenario())


def test_snapshot_handler_uses_the_feed():
    async def scenario():
        from types import SimpleNamespace
        class NoSnapshot:
            async def snapshot(self):
                raise AssertionError("driver.snapshot() must not be used")

        hub = SimpleNamespace(config={"camera": {"live_fps": 5}}, driver=lambda pid: NoSnapshot())
        hub.cameras = CameraFeeds(hub)
        feed = hub.cameras.feed("u1")
        feed._latest = (JPEG, "image/jpeg", time.monotonic())
        feed._task = asyncio.create_task(asyncio.sleep(10))
        request = SimpleNamespace(app={web_module.HUB: hub}, match_info={"pid": "u1"})
        resp = await web_module.printer_snapshot(request)
        assert resp.body == JPEG and resp.content_type == "image/jpeg" and "X-Image-Time" not in resp.headers
        await feed.stop()

    asyncio.run(scenario())


# --- Setting --------------------------------------------------------------------------------
def test_normalize_camera():
    assert normalize_camera({"live_fps": 0})["live_fps"] == 1
    assert normalize_camera({"live_fps": 99})["live_fps"] == 15
    assert normalize_camera({"live_fps": "x"})["live_fps"] == 5
    assert normalize_camera({})["live_fps"] == 5
    assert normalize_camera({"live_fps": "7"})["live_fps"] == 7


# --- Review follow-ups ----------------------------------------------------------------------
def test_url_frames_does_not_send_the_first_snapshot_twice():
    calls = []

    async def snap(request):
        calls.append(1)
        body = JPEG if len(calls) < 3 else JPEG + b"new"
        return web.Response(body=body, content_type="image/jpeg")

    async def scenario():
        app = web.Application()
        app.router.add_get("/snap", snap)
        server = TestServer(app)
        await server.start_server()
        try:
            async with __import__("aiohttp").ClientSession() as session:
                out = []
                async for frame in url_frames(session, str(server.make_url("/snap")), 50):
                    out.append(frame[0])
                    if len(out) == 2:
                        break
                return out
        finally:
            await server.close()

    assert asyncio.run(scenario()) == [JPEG, JPEG + b"new"]


def test_a_reload_keeps_a_producer_that_a_new_viewer_started_meanwhile(monkeypatch):
    fast(monkeypatch)

    async def scenario():
        old, new = SlowCamera(), SlowCamera()
        current = {"driver": old}
        feed = CameraFeed(lambda: current["driver"], lambda: 5)
        viewer = asyncio.create_task(_consume(feed))
        await asyncio.sleep(0.05)
        current["driver"] = new
        started = {}

        def new_viewer_joins(_task):          # runs after the old producer ended, before restart() resumes
            feed._viewers.add(asyncio.Queue(maxsize=1))
            started["task"] = feed._task = asyncio.create_task(feed._produce())

        feed._task.add_done_callback(new_viewer_joins)
        await feed.restart()
        assert feed._task is started["task"]  # not replaced by a second producer
        await asyncio.sleep(0.05)
        assert new.calls == 1                 # one connection through the new driver
        await feed.stop()
        viewer.cancel()

    asyncio.run(scenario())


async def _consume(feed):
    async for _ in feed.watch():
        pass


def test_a_viewer_who_returns_while_the_camera_closes_keeps_watching(monkeypatch):
    fast(monkeypatch)

    async def scenario():
        driver = SlowCamera()
        feed = CameraFeed(lambda: driver, lambda: 5)
        first = asyncio.create_task(_consume(feed))
        await asyncio.sleep(0.05)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        assert not feed._viewers and feed.running
        old_task = feed._task
        got = []

        async def returning_viewer():
            async for frame in feed.watch():
                got.append(frame)

        back = {}
        old_task.add_done_callback(lambda _t: back.setdefault("task", asyncio.ensure_future(returning_viewer())))
        await feed._stop_if_idle()            # the idle timer fired: the camera closes
        await asyncio.sleep(0.1)
        assert not back["task"].done() and got  # the returning viewer was not ended and gets images
        await feed.stop()
        await asyncio.wait_for(back["task"], 1)

    asyncio.run(scenario())


def test_stop_passes_on_its_own_cancellation():
    async def scenario():
        class Stubborn:
            async def frames(self, fps):
                try:
                    while True:
                        yield JPEG, "image/jpeg"
                        await asyncio.sleep(0.01)
                finally:
                    await asyncio.sleep(0.2)  # closing the camera takes a while

        feed = CameraFeed(lambda: Stubborn(), lambda: 5)
        viewer = asyncio.create_task(_consume(feed))
        await asyncio.sleep(0.05)
        stopper = asyncio.create_task(feed.stop())
        await asyncio.sleep(0.05)
        stopper.cancel()                      # e.g. a shutdown timeout
        try:
            await stopper
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("the cancellation of stop() was swallowed")
        await feed.stop()
        viewer.cancel()
        await asyncio.gather(viewer, return_exceptions=True)

    asyncio.run(scenario())


def test_snapshot_never_opens_a_second_connection_while_the_feed_runs():
    async def scenario():
        from types import SimpleNamespace

        class NoSnapshot:
            stale_image_time = 0

            async def snapshot(self):
                raise AssertionError("driver.snapshot() must not be used while the feed holds the camera")

        hub = SimpleNamespace(config={"camera": {"live_fps": 5}}, driver=lambda pid: NoSnapshot())
        hub.cameras = CameraFeeds(hub)
        feed = hub.cameras.feed("u1")
        feed._task = asyncio.create_task(asyncio.sleep(10))
        request = SimpleNamespace(app={web_module.HUB: hub}, match_info={"pid": "u1"})
        resp = await web_module.printer_snapshot(request)      # running, no image yet
        assert resp.status == 404
        feed._latest = (JPEG, "image/jpeg", time.monotonic() - 30)
        resp = await web_module.printer_snapshot(request)      # running, image 30 s old
        taken = float(resp.headers["X-Image-Time"])
        assert resp.body == JPEG and abs(time.time() - 30 - taken) < 2
        await feed.stop()

    asyncio.run(scenario())


def test_feeds_of_removed_printers_are_dropped_after_a_reload():
    async def scenario():
        from types import SimpleNamespace
        hub = SimpleNamespace(config={}, drivers={})
        feeds = CameraFeeds(hub)
        feeds.feed("gone")
        await feeds.restart()
        assert "gone" not in feeds._feeds

    asyncio.run(scenario())
