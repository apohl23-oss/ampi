"""Live camera frames of the drivers (frames()): one connection per camera, fast tests without a printer."""

import asyncio
import struct
import time

import pytest

from ampi.i18n import tr_marked
from ampi.printers import bambu, base, flashforge, moonraker, reprap
from ampi.printers.bambu import BambuPrinter
from ampi.printers.flashforge import FlashForgePrinter
from ampi.printers.moonraker import MoonrakerPrinter
from ampi.printers.reprap import RepRapPrinter


def jpeg(tag: bytes) -> bytes:
    return b"\xff\xd8" + tag + b"\xff\xd9"


def packet(frame: bytes) -> bytes:
    return struct.pack("<IIII", len(frame), 0, 0, 0) + frame


class FakeWriter:
    def __init__(self):
        self.written = b""
        self.closed = False

    def write(self, data):
        self.written += data

    async def drain(self):
        pass

    def close(self):
        self.closed = True


def feed(reader: asyncio.StreamReader, data: bytes) -> None:
    reader.feed_data(data)
    reader.feed_eof()


# --- Bambu -----------------------------------------------------------------
FRAMES = [jpeg(b"one"), jpeg(b"two"), jpeg(b"three")]


class FakeClock:
    """Clock for the frame rate: when a frame is read, the time jumps to its arrival."""

    def __init__(self, start: float, arrivals: tuple):
        self.t, self.arrivals = start, list(arrivals)

    def __call__(self) -> float:
        return self.t

    def frame_read(self) -> None:
        if self.arrivals:
            self.t += self.arrivals.pop(0)


class ArrivalReader(asyncio.StreamReader):
    """A stream reader that moves the clock on with every frame read (16-byte header + image)."""

    def __init__(self, clock):
        super().__init__()
        self.clock = clock

    async def readexactly(self, n: int) -> bytes:
        data = await super().readexactly(n)
        if n != 16:
            self.clock.frame_read()
        return data


def bambu_driver(monkeypatch, mode: str = "jpeg", arrival: tuple = (0.0, 0.0, 0.0)):
    printer = BambuPrinter({"id": "a1", "name": "A1 mini", "serial": "S", "model": "a1mini",
                            "host": "localhost", "access_code": "12345678"}, lambda state: None)
    printer._camera_mode = mode
    opened = []
    now = time.monotonic()

    async def fake_open(host, port, ssl=None):
        reader = ArrivalReader(clock)
        feed(reader, b"".join(packet(f) for f in FRAMES))
        writer = FakeWriter()
        opened.append(writer)
        return reader, writer

    monkeypatch.setattr(bambu.asyncio, "open_connection", fake_open)
    # the frames arrive one after another: the camera writes about one a second
    clock = FakeClock(now, arrival)
    monkeypatch.setattr(bambu, "_frame_clock", clock)
    return printer, opened, clock


def test_bambu_jpeg_frames_share_one_connection(monkeypatch):
    async def scenario():
        printer, opened, _clock = bambu_driver(monkeypatch, arrival=(0.0, 0.002, 0.002))   # more than 1/1000 s apart
        got = [body async for body, kind in printer.frames(fps=1000)]
        assert got == FRAMES
        assert len(opened) == 1                          # one connection, one login
        assert opened[0].written.startswith(struct.pack("<IIII", 0x40, 0x3000, 0, 0))
        assert b"bblp" in opened[0].written and b"12345678" in opened[0].written
        assert opened[0].closed
    asyncio.run(scenario())


def test_bambu_jpeg_frames_drop_frames_that_come_too_early(monkeypatch):
    async def scenario():
        printer, opened, _clock = bambu_driver(monkeypatch, arrival=(0.0, 0.0, 0.8))
        gen = printer.frames(fps=2)                      # 0.5 s apart
        first = await anext(gen)
        second = await anext(gen)                        # waits for the third: the second was dropped
        assert first[0] == FRAMES[0]
        assert second[0] == FRAMES[2]                    # the second arrived too early
        async def read_next():                           # the viewer waits for the fourth frame
            return await gen.__anext__()
        task = asyncio.ensure_future(read_next())
        await asyncio.sleep(0.05)
        task.cancel()                                    # the viewer stops: GeneratorExit into the generator
        try:
            await task
        except (asyncio.CancelledError, StopAsyncIteration):
            pass
        assert opened[0].closed
    asyncio.run(scenario())


def test_bambu_snapshot_still_returns_one_jpeg(monkeypatch):
    async def scenario():
        printer, opened, _clock = bambu_driver(monkeypatch)
        body, kind = await printer.snapshot()
        assert body == FRAMES[0] and kind == "image/jpeg"
        assert opened[0].closed
    asyncio.run(scenario())


class FakeProcess:
    def __init__(self, data: bytes):
        self.stdout = asyncio.StreamReader()
        feed(self.stdout, data)
        self.returncode = None
        self.killed = 0
        self.waited = False

    def kill(self):
        self.killed += 1
        self.returncode = -9

    async def wait(self):
        self.waited = True
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def bambu_rtsp(monkeypatch) -> tuple[BambuPrinter, list]:
    printer = BambuPrinter({"id": "x1", "name": "X1C", "serial": "S", "model": "x1c",
                            "host": "localhost", "access_code": "12345678"}, lambda state: None)
    printer._camera_mode = "rtsp"
    calls = []

    async def fake_exec(*args, **kwargs):
        proc = FakeProcess(jpeg(b"a") + jpeg(b"b") + b"\xff\xd8incomplete")   # ffmpeg runs on
        calls.append((args, proc))
        return proc

    monkeypatch.setattr(bambu.asyncio, "create_subprocess_exec", fake_exec)
    return printer, calls


def test_bambu_rtsp_frames_come_from_one_ffmpeg(monkeypatch):
    async def scenario():
        printer, calls = bambu_rtsp(monkeypatch)
        got = [body async for body, kind in printer.frames(fps=5)]
        assert got == [jpeg(b"a"), jpeg(b"b")]            # the incomplete last one is dropped
        args, proc = calls[0]
        assert "-r" in args and args[args.index("-r") + 1] == "5"
        assert "image2pipe" in args and "-c:v" in args and "mjpeg" in args
        assert proc.waited                                       # ffmpeg ended: waited for, too
    asyncio.run(scenario())


def test_bambu_rtsp_process_is_released_when_the_viewer_stops(monkeypatch):
    async def scenario():
        printer, calls = bambu_rtsp(monkeypatch)
        seen = []

        async def watch():
            async for body, _ in printer.frames(fps=5):
                seen.append(body)
                await asyncio.sleep(1)                   # the viewer is slow: the generator waits for it

        task = asyncio.create_task(watch())
        while not seen:
            await asyncio.sleep(0)
        task.cancel()                                    # the viewer stops after the first frame
        try:
            await task
        except asyncio.CancelledError:
            pass

        assert seen == [jpeg(b"a")]
        for _ in range(10):                              # the generator's finally runs after the task ended
            if calls[0][1].waited:
                break
            await asyncio.sleep(0)
        proc = calls[0][1]
        assert proc.killed == 1 and proc.waited          # ffmpeg killed and waited for
    asyncio.run(scenario())


# --- FlashForge and RepRap -------------------------------------------------
def fake_url_frames(calls, frames=(jpeg(b"f"),)):
    async def fake(session, url, fps, **kwargs):
        calls.append((url, fps, kwargs))
        for frame in frames:
            yield frame, "image/jpeg"
    return fake


def test_flashforge_frames_use_the_camera_address(monkeypatch):
    async def scenario():
        printer = FlashForgePrinter({"id": "c5", "name": "C5", "type": "flashforge", "host": "192.168.1.50",
                                     "serial": "S", "access_code": "c"}, lambda state: None)
        calls = []
        monkeypatch.setattr(flashforge, "url_frames", fake_url_frames(calls))
        got = [body async for body, _ in printer.frames(fps=5)]
        assert got == [jpeg(b"f")]
        assert calls[0][0] == "http://192.168.1.50:8080/?action=stream"
        assert calls[0][1] == 5
        await printer.close()
    asyncio.run(scenario())


def test_reprap_without_camera_yields_nothing(monkeypatch):
    async def scenario():
        printer = RepRapPrinter({"id": "duet", "name": "Duet", "type": "reprap", "host": "localhost"},
                                lambda state: None)
        calls = []
        monkeypatch.setattr(reprap, "url_frames", fake_url_frames(calls))
        assert [f async for f in printer.frames(fps=5)] == []
        assert calls == []
        await printer.close()
    asyncio.run(scenario())


def test_reprap_frames_use_the_camera_url(monkeypatch):
    async def scenario():
        printer = RepRapPrinter({"id": "duet", "name": "Duet", "type": "reprap", "host": "localhost",
                                 "camera_url": "http://localhost:8080/stream"}, lambda state: None)
        calls = []
        monkeypatch.setattr(reprap, "url_frames", fake_url_frames(calls))
        got = [body async for body, _ in printer.frames(fps=5)]
        assert got == [jpeg(b"f")]
        assert calls[0][0] == "http://localhost:8080/stream"
        await printer.close()
    asyncio.run(scenario())


# --- Moonraker -------------------------------------------------------------
def moonraker_driver(cams: list[dict], monkeypatch, calls: list) -> MoonrakerPrinter:
    printer = MoonrakerPrinter({"id": "k1", "name": "K1", "host": "localhost"}, lambda state: None)
    printer.base = "http://localhost:7125"

    async def fake_request(method, path, **kwargs):
        if path.startswith("/server/webcams/list"):
            return {"result": {"webcams": cams}}
        return {"result": []}

    monkeypatch.setattr(printer, "_request", fake_request)
    monkeypatch.setattr(moonraker, "url_frames", fake_url_frames(calls))
    return printer


def test_moonraker_stream_uses_the_webcam_stream_and_its_fps(monkeypatch):
    async def scenario():
        calls = []
        cams = [{"service": "mjpegstreamer", "snapshot_url": "/webcam/?action=snapshot",
                 "stream_url": "/webcam/?action=stream", "target_fps": 3}]
        printer = moonraker_driver(cams, monkeypatch, calls)
        await printer._detect_camera()
        got = [body async for body, _ in printer.frames(fps=5)]
        assert got == [jpeg(b"f")]
        assert calls[0][0] == "http://localhost:7125/webcam/?action=stream"
        assert calls[0][1] == 3                          # capped by the webcam's target_fps
        await printer.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("cam", [
    {"service": "mjpegstreamer-adaptive", "snapshot_url": "/webcam/?action=snapshot",
     "stream_url": "/webcam/?action=stream", "target_fps": 3},
    {"service": "mjpegstreamer", "snapshot_url": "/webcam/?action=snapshot"},
])
def test_moonraker_webcam_without_stream_polls_snapshots(monkeypatch, cam):
    async def scenario():
        calls = []
        printer = moonraker_driver([cam], monkeypatch, calls)
        await printer._detect_camera()
        assert printer._stream_url is None
        polls = []

        async def fake_snapshot():
            polls.append(1)
            return None                                  # no image: poll_frames waits before asking again
        monkeypatch.setattr(printer, "snapshot", fake_snapshot)
        monkeypatch.setattr(base, "FRAME_RETRY_S", 0.01)
        gen = printer.frames(fps=5)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anext(gen), timeout=0.1)
        await gen.aclose()
        assert polls and calls == []
        await printer.close()
    asyncio.run(scenario())


# --- Bambu RTSPS: why there is no image -------------------------------------
class FailingProcess:
    """ffmpeg that ends without an image and says why on stderr."""

    def __init__(self, err: bytes):
        self.err = err
        self.returncode = 1

    async def communicate(self):
        return b"", self.err

    async def wait(self):
        return self.returncode


def rtsp_printer(**cfg) -> BambuPrinter:
    return BambuPrinter({"id": "x1", "name": "X1C", "serial": "S", "model": "x1c", "host": "192.168.1.50",
                         "access_code": "12345678", **cfg}, lambda state: None)


def test_liveview_is_read_from_the_ipcam_block():
    assert bambu.liveview({"ipcam": {"rtsp_url": "disable"}}) is False
    assert bambu.liveview({"ipcam": {"rtsp_url": "rtsps://192.168.1.50/streaming/live/1"}}) is True
    assert bambu.liveview({"ipcam": {"ipcam_dev": "1"}}) is None and bambu.liveview({}) is None


def test_switched_off_liveview_hides_the_camera_with_a_note():
    printer = rtsp_printer()
    printer._camera_mode = "rtsp"
    printer._store = {"ipcam": {"rtsp_url": "disable"}}
    printer._map_camera()
    assert printer.state.camera is False and printer.state.camera_note == tr_marked(bambu.LIVEVIEW_NOTE)
    printer._store = {"ipcam": {"rtsp_url": "rtsps://192.168.1.50/streaming/live/1"}}   # switched on at the printer
    printer._map_camera()
    assert printer.state.camera is True and printer.state.camera_note == ""
    printer._store = {}                                  # a printer that does not say: try the stream
    printer._map_camera()
    assert printer.state.camera is True


def test_missing_ffmpeg_is_said_instead_of_hiding_the_camera():
    printer = rtsp_printer()
    printer._camera_mode = ""
    printer._map_camera()
    assert printer.state.camera is False and printer.state.camera_note == tr_marked(bambu.FFMPEG_NOTE)
    a1 = BambuPrinter({"id": "a1", "name": "A1", "serial": "S", "model": "a1mini", "host": "192.168.1.50",
                       "access_code": "12345678"}, lambda state: None)
    a1._map_camera()                                     # port 6000: no ffmpeg needed
    assert a1.state.camera is True and a1.state.camera_note == ""


def test_ffmpeg_errors_are_kept_without_code_or_address(monkeypatch, caplog):
    printer = rtsp_printer()
    printer._camera_mode = "rtsp"
    err = (b"rtsps://bblp:12345678@192.168.1.50:322/streaming/live/1: Connection refused\n"
           b"Error opening input file rtsps://bblp:12345678@192.168.1.50:322/streaming/live/1.\n")

    async def fake_exec(*args, **kwargs):
        assert kwargs["stderr"] == asyncio.subprocess.PIPE
        return FailingProcess(err)

    monkeypatch.setattr(bambu.asyncio, "create_subprocess_exec", fake_exec)
    with caplog.at_level("WARNING"):
        assert asyncio.run(printer.snapshot()) is None
        asyncio.run(printer.snapshot())                  # the same reason again: logged once
    assert printer.camera_error == "Error opening input file rtsps://<printer>."
    logged = [r.getMessage() for r in caplog.records if "camera" in r.getMessage()]
    assert len(logged) == 1
    assert all("12345678" not in m and "192.168.1.50" not in m for m in logged + [printer.camera_error])
    info = printer.camera_info()
    assert info["mode"] == "rtsp" and info["error"] == printer.camera_error


def test_rtsp_stream_keeps_the_reason_when_ffmpeg_gives_up(monkeypatch):
    async def scenario():
        printer = rtsp_printer()
        printer._camera_mode = "rtsp"

        async def fake_exec(*args, **kwargs):
            proc = FakeProcess(b"")                      # no image at all
            proc.stderr = asyncio.StreamReader()
            feed(proc.stderr, b"rtsps://bblp:12345678@192.168.1.50:322/streaming/live/1: 401 Unauthorized\n")
            return proc

        monkeypatch.setattr(bambu.asyncio, "create_subprocess_exec", fake_exec)
        assert [f async for f in printer.frames(fps=5)] == []
        assert printer.camera_error == "rtsps://<printer>: 401 Unauthorized"
    asyncio.run(scenario())


def test_ffmpeg_is_found_beside_the_program(monkeypatch, tmp_path):
    exe = tmp_path / ("ffmpeg.exe" if bambu.os.name == "nt" else "ffmpeg")
    exe.write_bytes(b"")
    monkeypatch.setattr(bambu.shutil, "which", lambda name: None)
    monkeypatch.setattr(bambu.sys, "executable", str(tmp_path / "ampi.exe"))
    assert bambu.find_ffmpeg() == str(exe)
