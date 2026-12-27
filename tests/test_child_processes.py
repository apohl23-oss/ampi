"""Helper programs AMPI starts (ffmpeg, ssh, PowerShell, git) get no console window on Windows and are reaped
(ampi.proc), and a failing camera feed backs off up to a maximum wait."""

import asyncio
from types import SimpleNamespace

import pytest

from ampi import camera as camera_module
from ampi import installer, proc, updater, voice
from ampi.printers import bambu

CREATE_NO_WINDOW = 0x08000000
JPEG = b"\xff\xd8frame\xff\xd9"


def on_windows(monkeypatch, platform: str = "win32") -> None:
    """ampi.proc sees this platform. Only its own view of sys is replaced: Python itself must stay on the real
    platform (shutil.which() calls Windows functions when sys.platform says win32, on Linux and macOS too)."""
    monkeypatch.setattr(proc, "sys", SimpleNamespace(platform=platform))


class FakeProcess:
    def __init__(self, out: bytes = b"", hang: bool = False):
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(out)
        self.stdout.feed_eof()
        self.stderr = asyncio.StreamReader()
        self.stderr.feed_eof()
        self.returncode = None
        self.killed = 0
        self.waited = False
        self.hang = hang

    def kill(self):
        self.killed += 1
        self.returncode = -9

    async def wait(self):
        self.waited = True
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    async def communicate(self, *args, **kwargs):
        if self.hang:
            await asyncio.sleep(3600)
        self.returncode = 0
        return JPEG, b""


def printer() -> bambu.BambuPrinter:
    p = bambu.BambuPrinter({"id": "x1", "name": "X1C", "serial": "S", "model": "x1c",
                            "host": "localhost", "access_code": "12345678"}, lambda state: None)
    p._camera_mode = "rtsp"
    p._ffmpeg = "ffmpeg"
    return p


def capture(monkeypatch, proc):
    calls = []

    async def fake_exec(*args, **kwargs):
        calls.append((args, kwargs))
        return proc

    monkeypatch.setattr(bambu.asyncio, "create_subprocess_exec", fake_exec)
    on_windows(monkeypatch)                              # the Windows branch is what matters
    return calls


def assert_no_window(kwargs):
    flags = kwargs.get("creationflags", 0)
    assert flags & CREATE_NO_WINDOW, (
        f"ffmpeg started without CREATE_NO_WINDOW on win32: creationflags={flags:#x}, kwargs={kwargs}")


def test_rtsp_frame_spawn_hides_the_console(monkeypatch):
    async def scenario():
        calls = capture(monkeypatch, FakeProcess())
        result = await printer()._rtsp_frame()
        assert result is not None
        assert len(calls) == 1
        assert_no_window(calls[0][1])

    asyncio.run(scenario())


def test_rtsp_frames_spawn_hides_the_console(monkeypatch):
    async def scenario():
        calls = capture(monkeypatch, FakeProcess(out=JPEG))
        gen = printer()._rtsp_frames(5)
        try:
            frame, kind = await anext(gen)
            assert frame == JPEG and kind == "image/jpeg"
        finally:
            await gen.aclose()
        assert len(calls) == 1
        assert_no_window(calls[0][1])

    asyncio.run(scenario())


def test_rtsp_frame_timeout_reaps_ffmpeg(monkeypatch):
    """On the 20 s timeout ffmpeg is killed and waited for, so no process is left behind."""
    async def scenario():
        proc = FakeProcess(hang=True)
        capture(monkeypatch, proc)

        async def immediate_timeout(awaitable, timeout):
            if hasattr(awaitable, "close"):
                awaitable.close()
            raise asyncio.TimeoutError

        monkeypatch.setattr(bambu.asyncio, "wait_for", immediate_timeout)
        assert await printer()._rtsp_frame() is None
        assert proc.killed == 1
        assert proc.waited, "ffmpeg was killed but never reaped (no await proc.wait())"

    asyncio.run(scenario())


# --- ampi.proc ------------------------------------------------------------------------------
def test_no_window_on_windows_and_none_elsewhere(monkeypatch):
    on_windows(monkeypatch)
    assert proc.no_window() == {"creationflags": CREATE_NO_WINDOW}
    on_windows(monkeypatch, "linux")
    assert proc.no_window() == {}
    on_windows(monkeypatch, "darwin")
    assert proc.no_window() == {}


def test_reap_kills_and_waits_for_a_running_child():
    async def scenario():
        running = FakeProcess()
        await proc.reap(running)
        assert running.killed == 1 and running.waited

        ended = FakeProcess()
        ended.returncode = 0
        await proc.reap(ended)
        assert ended.killed == 0 and ended.waited

        gone = FakeProcess()

        def no_such_process():
            raise ProcessLookupError

        gone.kill = no_such_process             # already ended between the check and the kill
        await proc.reap(gone)
        assert gone.waited

    asyncio.run(scenario())


def test_reap_reads_away_what_a_child_left_in_its_pipes():
    """A child that wrote more than the reader's limit while nobody read: its pipe is paused, and from Python 3.12
    on wait() only returns once every pipe has ended. reap() reads them empty, so it does not hang."""
    import sys

    async def scenario():
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import sys, time\nwhile True:\n    sys.stdout.buffer.write(b'x' * 300000)\n"
            "    sys.stdout.buffer.flush()\n    sys.stderr.write('y' * 1000)\n    time.sleep(0.01)",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        await child.stdout.read(10)
        await asyncio.sleep(0.5)                # the buffer fills up and the pipe is paused
        await asyncio.wait_for(proc.reap(child), 10)
        assert child.returncode is not None

    asyncio.run(scenario())


# --- ssh (voice) -----------------------------------------------------------------------------
def test_run_ssh_timeout_reaps_the_child(monkeypatch):
    on_windows(monkeypatch)
    proc_ = None
    calls = []

    async def fake_exec(*args, **kwargs):
        nonlocal proc_
        calls.append((args, kwargs))
        proc_ = FakeProcess()
        return proc_

    async def immediate_timeout(awaitable, timeout):
        if hasattr(awaitable, "close"):
            awaitable.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(voice.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(voice.asyncio, "wait_for", immediate_timeout)
    with pytest.raises(voice.VoiceError):
        asyncio.run(voice.run_ssh({"host": "user@192.168.1.50"}, "afplay", b"", 5))
    assert_no_window(calls[0][1])
    assert proc_.killed == 1 and proc_.waited, "ssh was killed but never reaped"


def test_run_ssh_is_reaped_when_the_caller_gives_up(monkeypatch):
    """An announcement that is cancelled (a newer one, AMPI shutting down) must not leave ssh running."""
    started = []

    async def fake_exec(*args, **kwargs):
        started.append(FakeProcess(hang=True))        # created inside the event loop (StreamReader needs one)
        return started[-1]

    monkeypatch.setattr(voice.asyncio, "create_subprocess_exec", fake_exec)

    async def scenario():
        task = asyncio.create_task(voice.run_ssh({"host": "user@192.168.1.50"}, "tts", b"", 60))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert started[0].killed == 1 and started[0].waited


# --- PowerShell and git/pip (installer, updater) ---------------------------------------------
def record_run(monkeypatch, module):
    calls = []

    def fake_run(*args, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(returncode=0, stdout="Desktop\r\n", stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    on_windows(monkeypatch)
    return calls


def test_installer_desktop_dir_asks_powershell_without_a_window(monkeypatch):
    calls = record_run(monkeypatch, installer)
    assert installer._win_desktop_dir().name == "Desktop"
    assert len(calls) == 1
    assert_no_window(calls[0])


def test_installer_shortcut_asks_powershell_without_a_window(monkeypatch, tmp_path):
    calls = record_run(monkeypatch, installer)
    monkeypatch.setattr(installer, "_win_icon", lambda: "")
    installer._win_shortcut(tmp_path / "AMPI.lnk", ["serve"], "AMPI")
    assert len(calls) == 1
    assert_no_window(calls[0])


def test_updater_run_starts_git_without_a_window(monkeypatch):
    calls = record_run(monkeypatch, updater)
    assert updater.run(["git", "rev-parse", "HEAD"]) == "Desktop"
    assert len(calls) == 1
    assert_no_window(calls[0])


# --- CameraFeed backoff ----------------------------------------------------------------------
class FeedStopped(Exception):
    """Raised by the recorder instead of a real sleep to end the producer like feed.stop() would."""


def failing_feed(monkeypatch, script):
    """A CameraFeed with one viewer whose frames() follows script: "fail" raises, "image" yields one image. The
    sleeps are recorded only (no real wait); after the seventh one the viewer is gone, so the producer ends."""
    slept = []
    real_sleep = asyncio.sleep

    class Scripted:
        def __init__(self):
            self.calls = 0

        async def frames(self, fps):
            self.calls += 1
            action = script.pop(0) if len(script) > 1 else script[0]
            if action == "fail":
                raise RuntimeError("camera gone")
            yield JPEG, "image/jpeg"
            await real_sleep(0)               # an image, then the camera sends nothing

    driver = Scripted()
    feed = camera_module.CameraFeed(lambda: driver, lambda: 5)
    feed._viewers.add(asyncio.Queue(maxsize=1))     # someone watches

    async def record_sleep(delay):
        slept.append(delay)
        if len(slept) >= 7:
            feed._viewers.clear()             # stands in for feed.stop() after the seventh wait
            raise FeedStopped

    monkeypatch.setattr(camera_module.asyncio, "sleep", record_sleep)
    return feed, slept


def test_camera_feed_backoff_doubles_up_to_the_maximum(monkeypatch):
    async def scenario():
        feed, slept = failing_feed(monkeypatch, ["fail"])
        with pytest.raises(FeedStopped):
            await feed._produce()
        assert slept == [3, 6, 12, 24, 48, 60, 60]

    asyncio.run(scenario())


def test_camera_feed_an_image_resets_the_wait(monkeypatch):
    async def scenario():
        feed, slept = failing_feed(monkeypatch, ["fail", "fail", "image", "fail"])
        with pytest.raises(FeedStopped):
            await feed._produce()
        assert slept == [3, 6, 3, 6, 12, 24, 48]

    asyncio.run(scenario())
