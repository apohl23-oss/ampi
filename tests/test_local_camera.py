"""Cameras on the computer AMPI runs on (ampi/local_camera.py): addresses that name the camera, the capture commands,
one shared capture with fallbacks, and how a printer and the settings page get the camera."""

import asyncio
import json
import sys
import textwrap
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import i18n, local_camera, setup_api, usb
from ampi.printers import create_driver
from ampi.printers.base import PrinterError
from ampi.web import create_app
from tests.test_setup import FULL, READ, demo_hub

CAMS = [{"device": "/dev/v4l/by-id/usb-Generic_USB_Camera_TEST0001-video-index0", "path": "/dev/video0",
         "name": "USB Camera", "vid": "0a10", "pid": "f183", "backend": "v4l2"},
        {"device": "/dev/v4l/by-id/usb-Generic_USB_Camera_TEST0002-video-index0", "path": "/dev/video2",
         "name": "USB Camera", "vid": "0a10", "pid": "f183", "backend": "v4l2"},
        {"device": "/dev/video4", "path": "/dev/video4", "name": "HD Pro Webcam C920", "vid": "046d", "pid": "082d",
         "backend": "v4l2"},
        {"device": "rpicam:0", "name": "Raspberry Pi Camera Module 3 (imx708)", "vid": "", "pid": "",
         "backend": "rpicam"}]

# A capture program: JPEG-like frames, each written in two halves (a frame may span two reads)
FAKE = textwrap.dedent("""
    import sys, time
    count, delay = int(sys.argv[1]), float(sys.argv[2])
    size = int(sys.argv[3]) if len(sys.argv) > 3 else 40
    for i in range(count):
        frame = b"\\xff\\xd8" + str(i).encode() + b"x" * size + b"\\xff\\xd9"
        sys.stdout.buffer.write(frame[:20]); sys.stdout.buffer.flush()
        sys.stdout.buffer.write(frame[20:]); sys.stdout.buffer.flush()
        time.sleep(delay)
""")
# An AVFoundation camera that takes only its mode's highest frame rate (25 at 1280x720) and names more modes when it
# refuses one than the error tail keeps
AVF = textwrap.dedent("""
    import sys, time
    args = sys.argv[1:]
    rate, size = args[args.index("-framerate") + 1], args[args.index("-video_size") + 1]
    if (size, rate) != ("1280x720", "25.000000"):
        sys.stderr.write("Selected framerate (%s) is not supported by the device.\\n" % rate)
        sys.stderr.write("Supported modes:\\n")
        for w, h in [(320, 240), (640, 480)] * 10:
            sys.stderr.write("  %dx%d@[15.000000 30.000000]fps\\n" % (w, h))
        sys.stderr.write("  1280x720@[5.000000 25.000000]fps\\n")
        for _ in range(12):
            sys.stderr.write("  2592x1944@[2.000000 2.000000]fps\\n")
        sys.stderr.write("Input/output error\\n")
        sys.exit(1)
    for i in range(100000):
        sys.stdout.buffer.write(b"\\xff\\xd8" + str(i).encode() + b"x" * 40 + b"\\xff\\xd9")
        sys.stdout.buffer.flush()
        time.sleep(0.02)
""")
BUSY = [sys.executable, "-c", "import sys; sys.stderr.write('[video4linux2,v4l2 @ 0x1] Cannot open video device "
        "/dev/v4l/by-id/usb-Generic_USB_Camera_TEST0001-video-index0: Device or resource busy\\n'); sys.exit(1)"]


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")
    local_camera.CAMERAS.clear()
    yield
    local_camera.CAMERAS.clear()


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(local_camera, "WARMUP_S", 0.2)
    monkeypatch.setattr(local_camera, "KEEP_S", 0.4)
    monkeypatch.setattr(local_camera, "FIRST_IMAGE_S", 10.0)


@pytest.fixture
def fake(tmp_path):
    script = tmp_path / "fake_capture.py"
    script.write_text(FAKE, encoding="utf-8")
    return lambda count=100000, delay=0.02, size=40: [sys.executable, str(script), str(count), str(delay), str(size)]


def counting(monkeypatch) -> list:
    """Counts the capture programs started."""
    started, real = [], asyncio.create_subprocess_exec

    async def spawn(*argv, **kwargs):
        started.append(argv)
        return await real(*argv, **kwargs)
    monkeypatch.setattr(local_camera.asyncio, "create_subprocess_exec", spawn)
    return started


def webcam(tools=("ffmpeg", None)) -> local_camera.LocalCamera:
    return local_camera.LocalCamera("usb:USB Camera", cameras=lambda: CAMS, tools=lambda: tools)


@pytest.fixture
def ways(monkeypatch):
    """Sets the capture commands commands() gives."""
    return lambda found: monkeypatch.setattr(local_camera, "commands", lambda cam, ffmpeg, rpicam: found)


# --- Addresses ------------------------------------------------------------------------------------------------------
def test_an_address_names_the_camera_and_holds_no_serial_number():
    addresses = [local_camera.address_for(c, CAMS) for c in CAMS]
    assert addresses == ["usb:USB Camera#1", "usb:USB Camera#2", "usb:HD Pro Webcam C920", "rpicam:0"]
    assert "TEST" not in json.dumps(addresses)
    for cam, address in zip(CAMS, addresses):
        assert local_camera.resolve(address, CAMS) is cam
    assert local_camera.resolve("usb:hd pro webcam c920", CAMS) is CAMS[2]       # as typed by hand
    assert local_camera.resolve("usb:USB Camera", CAMS) is CAMS[0]               # the first of the two
    assert local_camera.resolve("USB: HD Pro Webcam C920 ", CAMS) is CAMS[2]
    assert local_camera.resolve("usb:USB Camera#3", CAMS) is None
    assert local_camera.resolve("usb:Brio 4K", CAMS) is None                      # not plugged in
    assert local_camera.resolve("rpicam:1", CAMS) is None
    assert local_camera.resolve("http://192.168.1.50/webcam/?action=stream", CAMS) is None
    assert local_camera.resolve(f"usb:{CAMS[1]['device']}", CAMS) is CAMS[1]      # the device, for those who know it
    assert local_camera.is_local("USB:x") and local_camera.is_local(" rpicam:0")
    assert not local_camera.is_local("http://192.168.1.50/usb:x") and not local_camera.is_local(None)


def test_a_linux_device_the_list_leaves_out_is_taken_when_it_exists(monkeypatch):
    monkeypatch.setattr(local_camera.sys, "platform", "linux")
    same = lambda p: p                                                    # noqa: E731
    capture_card = local_camera.resolve("usb:/dev/video6", CAMS, exists=lambda p: p == "/dev/video6", realpath=same)
    assert capture_card["device"] == "/dev/video6" and capture_card["backend"] == "v4l2"
    assert local_camera.resolve("usb:/dev/video7", CAMS, exists=lambda p: False, realpath=same) is None
    assert local_camera.resolve("usb:/etc/passwd", CAMS, exists=lambda p: True, realpath=same) is None
    # a link to something else than a video device (a printer board's serial port: opening it restarts the board)
    board = {"/dev/v4l/by-id/usb-board-if00": "/dev/ttyUSB0"}
    assert local_camera.resolve("usb:/dev/v4l/by-id/usb-board-if00", CAMS, exists=lambda p: True,
                                realpath=lambda p: board.get(p, p)) is None
    assert local_camera.resolve("usb:/dev/v4l/by-id/../../ttyUSB0", CAMS, exists=lambda p: True, realpath=same) is None


def test_two_linux_cameras_with_one_name_are_told_apart_by_their_port():
    ports = ["/dev/v4l/by-path/pci-0000:00:14.0-usb-0:1:1.0-video-index0",
             "/dev/v4l/by-path/pci-0000:00:14.0-usb-0:2:1.0-video-index0"]
    cams = [dict(CAMS[0], bypath=ports[0]), dict(CAMS[1], bypath=ports[1]), CAMS[2]]
    addresses = [local_camera.address_for(c, cams) for c in cams]
    assert addresses == [f"usb:{ports[0]}", f"usb:{ports[1]}", "usb:HD Pro Webcam C920"]
    assert "TEST" not in json.dumps(addresses)                           # the port, not the serial number
    assert local_camera.resolve(addresses[1], cams) is cams[1]


def test_two_macos_cameras_with_one_name_are_told_apart_by_their_number():
    text = ("[AVFoundation indev @ 0x1] AVFoundation video devices:\n"
            "[AVFoundation indev @ 0x1] [0] USB Camera\n"
            "[AVFoundation indev @ 0x1] [1] USB Camera\n"
            "[AVFoundation indev @ 0x1] [2] 2K Webcam\n"
            "[AVFoundation indev @ 0x1] [3] Capture screen 0\n"
            "[AVFoundation indev @ 0x1] AVFoundation audio devices:\n")
    cams = usb.parse_avfoundation(text)
    assert [local_camera.address_for(c, cams) for c in cams] == ["usb:USB Camera#1", "usb:USB Camera#2",
                                                                 "usb:2K Webcam"]
    (_, argv), = local_camera.commands(local_camera.resolve("usb:USB Camera#2", cams), "ffmpeg", None)
    assert argv[argv.index("-i") + 1] == "1:none"                       # not the first camera with that name
    (_, argv), = local_camera.commands(cams[2], "ffmpeg", None)
    assert argv[argv.index("-i") + 1] == "2:none"                       # "2K Webcam:none" would be device 2
    assert local_camera.commands({"device": "2K Webcam", "backend": "avfoundation"}, "ffmpeg", None) == []
    assert [c["by_index"] for c in cams] == [True, True, True]


def test_a_macos_camera_with_a_name_of_its_own_is_taken_by_its_name():
    """A number taken a moment after the list can name another device when a camera is unplugged in between (the
    screens come after the cameras): the name, where it says which camera it is."""
    text = ("[AVFoundation indev @ 0x1] AVFoundation video devices:\n"
            "[AVFoundation indev @ 0x1] [0] FaceTime HD Camera\n"
            "[AVFoundation indev @ 0x1] [1] Capture screen 0\n"
            "[AVFoundation indev @ 0x1] AVFoundation audio devices:\n")
    (cam,) = usb.parse_avfoundation(text)
    assert cam["index"] == "0" and cam["by_index"] is False
    (_, argv), = local_camera.commands(cam, "ffmpeg", None)
    assert argv[argv.index("-i") + 1] == "FaceTime HD Camera:none"


def test_names_that_differ_in_case_or_end_in_a_number_sign():
    upper, lower = dict(CAMS[2], name="USB Camera"), dict(CAMS[2], device="/dev/video6", name="USB camera")
    cams = [upper, lower]
    addresses = [local_camera.address_for(c, cams) for c in cams]
    assert addresses == ["usb:USB Camera#1", "usb:USB camera#2"]          # as resolve() sees them: one name
    assert [local_camera.resolve(a, cams) for a in addresses] == cams
    assert local_camera._key(addresses[0]) != local_camera._key(addresses[1])
    assert local_camera._key("usb:USB Camera #2") == local_camera._key("usb:usb camera#2")    # one capture
    assert local_camera.resolve("usb:USB camera # 2", cams) is lower                    # typed with spaces
    own = [dict(CAMS[2], name="Cam #2")]                                   # a product name with "#2" in it
    assert local_camera.address_for(own[0], own) == "usb:Cam #2"
    assert local_camera.resolve("usb:Cam #2", own) is own[0] and not local_camera.shared_name(own[0], own)
    assert local_camera.shared_name(upper, cams) and not local_camera.shared_name(CAMS[2], CAMS)
    pnp = "@device_pnp_\\\\?\\usb#vid_046d&pid_082d&mi_00#7&1a2b#{65e8773d}\\global"
    dshow = [{"device": "HD Pro Webcam C920", "name": "HD Pro Webcam C920", "backend": "dshow", "alt": pnp}]
    assert local_camera.resolve(f"usb:{pnp}", dshow) is dshow[0]          # its PnP name, typed by hand


# --- Commands -------------------------------------------------------------------------------------------------------
def test_the_camera_s_own_mjpeg_is_passed_on_first_then_ffmpeg_encodes():
    ways = local_camera.commands(CAMS[0], "ffmpeg", None)
    assert [mode for mode, _ in ways] == ["copy", "encode"]
    copy = ways[0][1]
    assert copy[copy.index("-input_format") + 1] == "mjpeg" and "mjpeg2jpeg" in copy and copy[-1] == "-"
    assert copy[copy.index("-i") + 1] == CAMS[0]["device"]
    assert "-c:v" in ways[1][1] and ways[1][1][ways[1][1].index("-c:v") + 1] == "mjpeg"


def test_windows_and_macos_capture_by_name():
    dshow = {"device": "HD Pro Webcam C920", "name": "HD Pro Webcam C920", "backend": "dshow"}
    ways = local_camera.commands(dshow, "ffmpeg.exe", None)
    assert [m for m, _ in ways] == ["copy", "copy", "encode", "encode"]
    assert all("video=HD Pro Webcam C920" in argv for _, argv in ways)
    pnp = dict(dshow, device="@device_pnp_\\\\?\\usb#vid_046d&pid_082d&mi_00#7&1a2b#{65e8773d}\\global")
    assert local_camera.commands(pnp, "ffmpeg.exe", None)                      # the "\\?\" holds no audio part
    assert local_camera.commands(dict(dshow, device="Cam:audio=Mic"), "ffmpeg.exe", None) == []
    by_pnp = local_camera.commands(dict(dshow, device="Cam: Front", alt=pnp["device"]), "ffmpeg.exe", None)
    assert by_pnp and all(f"video={pnp['device']}" in argv for _, argv in by_pnp)    # a ":" in the name
    avf = {"device": "USB Camera", "name": "USB Camera", "backend": "avfoundation"}
    (mode, argv), = local_camera.commands(avf, "ffmpeg", None)
    assert mode == "encode" and "USB Camera:none" in argv and argv[argv.index("-framerate") + 1] == "30"


def test_the_camera_module_and_missing_programs():
    (mode, argv), = local_camera.commands({"device": "rpicam:1", "backend": "rpicam"}, None, "/usr/bin/rpicam-vid")
    assert mode == "copy" and argv[0] == "/usr/bin/rpicam-vid" and argv[argv.index("--camera") + 1] == "1"
    assert local_camera.commands({"device": "rpicam:0", "backend": "rpicam"}, "ffmpeg", None) == []
    assert local_camera.commands(CAMS[0], None, "/usr/bin/rpicam-vid") == []


def test_avfoundation_gets_a_mode_the_camera_named():
    refused = ("[avfoundation @ 0x1] Selected framerate (30.000000) is not supported by the device.\n"
               "[avfoundation @ 0x1] Supported modes:\n"
               "[avfoundation @ 0x1]   640x480@[15.000000 30.000000]fps\n"
               "[avfoundation @ 0x1]   1280x720@[5.000000 25.000000]fps\n"
               "[avfoundation @ 0x1]   2592x1944@[2.000000 2.000000]fps\n")
    assert local_camera.avfoundation_mode(refused) == ("1280x720", "25.000000")
    assert local_camera.avfoundation_mode("  640x480@[15.000000 30.000000]fps") == ("640x480", "30.000000")
    assert local_camera.avfoundation_mode("Input/output error") is None


def test_error_lines_lose_the_device_and_say_what_they_mean(monkeypatch):
    line = ("[video4linux2,v4l2 @ 0x1] Cannot open video device "
            "/dev/v4l/by-id/usb-Generic_USB_Camera_TEST0001-video-index0: Device or resource busy")
    scrubbed = local_camera._scrub(line, CAMS[0])
    assert "TEST0001" not in scrubbed and scrubbed.startswith("Cannot open video device")
    assert "TEST" not in local_camera._scrub("open /dev/v4l/by-path/pci-TEST9-usb-0:1:1.0-video-index0", {})
    monkeypatch.setattr(local_camera.sys, "platform", "linux")      # macOS explains a missing permission otherwise
    assert "Close it" in local_camera.explain([line])
    assert "group video" in local_camera.explain(["Cannot open video device /dev/video0: Permission denied"])
    monkeypatch.setattr(local_camera.sys, "platform", "darwin")
    assert "Privacy & Security" in local_camera.explain(["Failed to create AV capture input device: Cannot use X"])
    assert "Privacy & Security" in local_camera.explain(["Overriding selected pixel format", "no image in time"])
    assert local_camera.explain(["Input/output error"]) == ""


# --- Capture --------------------------------------------------------------------------------------------------------
def test_a_snapshot_starts_the_camera_waits_for_its_exposure_and_lets_it_go_again(quick, fake, ways, monkeypatch):
    started = counting(monkeypatch)
    ways([("copy", fake())])
    cam = webcam()

    async def scenario():
        t = time.monotonic()
        body = await cam.capture_one()
        assert body.startswith(b"\xff\xd8") and body.endswith(b"\xff\xd9")
        assert time.monotonic() - t >= local_camera.WARMUP_S          # not one of the dark first images
        assert await cam.snapshot() and len(started) == 1             # the running capture serves the next one
        assert cam.mode == "copy" and cam.info() == {"mode": "local-usb", "capture": "copy", "running": True,
                                                     "error": ""}
        await asyncio.sleep(local_camera.KEEP_S + 0.6)
        assert not cam.capturing                                      # nobody needs it: the camera is off again
    asyncio.run(scenario())


def test_the_live_view_and_snapshots_share_one_capture(quick, fake, ways, monkeypatch):
    started = counting(monkeypatch)
    ways([("copy", fake())])
    cam = webcam()

    async def scenario():
        gen = cam.frames(10)
        t, bodies = time.monotonic(), []
        async for body, kind in gen:
            assert kind == "image/jpeg"
            bodies.append(body)
            if len(bodies) == 2:
                assert await cam.snapshot()                           # the print check while somebody watches
            if len(bodies) == 5:
                break
        await gen.aclose()
        assert time.monotonic() - t >= 0.4                            # at most 10 a second
        assert len(set(bodies)) == 5 and len(started) == 1
        await cam.stop()
        assert not cam.capturing
    asyncio.run(scenario())


def test_a_way_that_brings_no_image_makes_room_for_the_next(quick, fake, ways, monkeypatch):
    started = counting(monkeypatch)
    ways([("copy", [sys.executable, "-c", "pass"]), ("encode", fake())])
    cam = webcam()

    async def scenario():
        assert await cam.capture_one()
        assert cam.mode == "encode" and len(started) == 2
        await cam.stop()
        assert await cam.capture_one()                                # the next start begins with what worked
        assert len(started) == 3 and started[-1] == tuple(fake())
        await cam.stop()
    asyncio.run(scenario())


def test_a_camera_in_use_says_so_without_its_device(quick, ways):
    ways([("copy", BUSY), ("encode", BUSY)])
    cam = webcam()

    async def scenario():
        assert await cam.snapshot() is None
        assert "Another program uses the camera" in cam.error and "TEST" not in json.dumps(cam.info())
        with pytest.raises(PrinterError, match="Another program"):
            await cam.capture_one()
    asyncio.run(scenario())


def test_the_live_view_ends_when_the_camera_stops_sending(quick, fake, ways):
    ways([("copy", fake(count=6, delay=0.1))])           # images past the warm-up, then it ends
    cam = webcam()

    async def scenario():
        got = 0
        with pytest.raises(PrinterError):
            async for _ in cam.frames(15):
                got += 1
        assert got >= 1                                                # camera.py starts it again later
        assert "stopped sending" in cam.error                         # and the page says why there is no image
    asyncio.run(scenario())


def test_a_camera_that_sent_big_images_is_let_go_all_the_same(quick, fake, ways):
    """When the camera goes off, its pipe may hold more than the reader's limit and be paused: from Python 3.12 on
    wait() only returns once the pipe has ended, so reap() has to read it empty (else the camera stays on for good)."""
    ways([("copy", fake(delay=0.05, size=300_000))])
    cam = webcam()

    async def scenario():
        assert await cam.capture_one()
        deadline = time.monotonic() + local_camera.KEEP_S + 8
        while cam.capturing and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        assert not cam.capturing
        assert await cam.capture_one()                                 # and it can be started again
        await cam.stop()
    asyncio.run(scenario())


def test_an_avfoundation_camera_keeps_the_mode_it_took(quick, tmp_path, ways, monkeypatch):
    script = tmp_path / "avf.py"
    script.write_text(AVF, encoding="utf-8")
    started = counting(monkeypatch)
    ways([("encode", [sys.executable, str(script), "-f", "avfoundation", "-framerate", "30", "-video_size",
                      "1280x720", "-i", "0:none"])])
    cam = local_camera.LocalCamera("usb:USB Camera", tools=lambda: ("ffmpeg", None), cameras=lambda: [
        {"device": "USB Camera", "name": "USB Camera", "backend": "avfoundation", "index": "0"}])

    async def scenario():
        assert await cam.capture_one()                                 # refused, then the mode the camera named
        assert len(started) == 2 and "25.000000" in started[-1]
        await cam.stop()
        assert await cam.capture_one() and len(started) == 3          # the next start takes that mode at once
        await cam.stop()
    asyncio.run(scenario())


def test_a_preview_s_camera_is_forgotten_when_it_stops_and_spellings_share_one(quick, fake, ways):
    ways([("copy", fake())])

    async def scenario():
        cam = local_camera.camera("usb:USB Camera")
        assert local_camera.camera(" USB:usb camera") is cam            # one capture, however it is written
        cam._list, cam._find_tools = (lambda: CAMS), (lambda: ("ffmpeg", None))
        assert await cam.capture_one()
        await cam.stop()
        assert not local_camera.CAMERAS                                 # no printer uses it
    asyncio.run(scenario())


def test_a_stop_that_comes_while_the_capture_ends_still_ends_the_program(quick, fake, ways, monkeypatch):
    """A cancellation that reaches the capture while it lets go of its error pipe must not skip killing the program
    (it would keep the camera, or a printer's RTSP stream, until AMPI exits)."""
    ways([("copy", fake())])
    procs, real_spawn, real_tail = [], asyncio.create_subprocess_exec, local_camera._keep_tail
    cam = webcam()

    async def spawn(*argv, **kwargs):
        procs.append(await real_spawn(*argv, **kwargs))
        return procs[-1]

    async def tail(stream, lines, modes=None):
        try:
            await real_tail(stream, lines, modes)
        except asyncio.CancelledError:                   # stop() arriving just then
            asyncio.get_running_loop().call_soon(cam._task.cancel)
            raise
    monkeypatch.setattr(local_camera.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(local_camera, "_keep_tail", tail)

    async def scenario():
        assert await cam.capture_one()
        while cam.capturing:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)
        alive = procs[-1].returncode is None
        if alive:
            procs[-1].kill()
        assert not alive
    asyncio.run(scenario())


def test_a_snapshot_that_comes_as_the_camera_goes_off_gets_an_image(quick, fake, ways, monkeypatch):
    ways([("copy", fake())])
    monkeypatch.setattr(local_camera, "FRESH_S", -1.0)          # no shortcut through the newest image
    real_reap, ending = local_camera.reap, asyncio.Event()

    async def slow_reap(proc):                                   # a program that takes its time to end
        ending.set()
        await asyncio.sleep(0.5)
        await real_reap(proc)
    monkeypatch.setattr(local_camera, "reap", slow_reap)
    cam = webcam()

    async def scenario():
        assert await cam.capture_one()
        await ending.wait()                                      # the camera goes off for want of use
        assert await cam.capture_one()                           # and starts again for this one
        await cam.stop()
    asyncio.run(scenario())


def test_a_camera_that_stalls_or_never_sends_says_so_in_plain_words(quick, ways, monkeypatch):
    monkeypatch.setattr(local_camera, "STALL_S", 0.5)
    monkeypatch.setattr(local_camera, "FIRST_IMAGE_S", 0.5)
    frames_then_quiet = [sys.executable, "-c", "import sys, time\nfor i in range(8):\n"
                         "    sys.stdout.buffer.write(b'\\xff\\xd8' + bytes([65 + i]) * 40 + b'\\xff\\xd9')\n"
                         "    sys.stdout.buffer.flush(); time.sleep(0.05)\ntime.sleep(30)"]
    quiet = [sys.executable, "-c", "import time; time.sleep(30)"]

    async def ended(cam):
        # The capture names the reason once it has let its program go, which a busy machine may take a moment for;
        # the viewer's own wait can run out first, and that only costs the log line its reason (camera.py)
        deadline = time.monotonic() + 10
        while cam.capturing and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        assert not cam.capturing

    async def scenario():
        ways([("copy", frames_then_quiet)])
        cam = webcam()
        with pytest.raises(PrinterError):
            async for _ in cam.frames(15):
                pass
        await ended(cam)
        assert cam.error == "The camera stopped sending images."          # not AMPI's own marker
        ways([("copy", quiet)])
        cam = webcam()
        assert await cam.snapshot() is None
        await ended(cam)
        # macOS gives a program without camera access no error, only no images: there that is what it says
        assert cam.error == (local_camera.explain([local_camera.NO_IMAGE])
                             or "The camera on this computer sent no image in time.")
    asyncio.run(scenario())


def test_a_camera_that_is_gone_or_has_no_program(quick):
    async def scenario():
        gone = local_camera.LocalCamera("usb:Brio 4K", cameras=lambda: CAMS, tools=lambda: ("ffmpeg", None))
        assert await gone.snapshot() is None and "not plugged in" in gone.error
        bare = local_camera.LocalCamera("usb:USB Camera", cameras=lambda: CAMS, tools=lambda: (None, None))
        assert await bare.snapshot() is None and "needs ffmpeg" in bare.error
        module = local_camera.LocalCamera("rpicam:0", cameras=lambda: CAMS, tools=lambda: ("ffmpeg", None))
        assert "rpicam-apps" in module.missing_tool()
    asyncio.run(scenario())


# --- A printer's camera ---------------------------------------------------------------------------------------------
def moonraker(camera_url: str, states: list):
    cfg = {"id": "voron", "name": "Voron", "type": "moonraker", "host": "192.168.1.50", "port": 80,
           "camera_url": camera_url}
    return create_driver(cfg, states.append)


def test_a_printer_with_a_usb_camera_gets_its_images_and_says_it_has_a_camera(monkeypatch):
    monkeypatch.setattr(local_camera, "_tools", lambda: ("ffmpeg", None))
    states: list = []
    driver = moonraker("usb:USB Camera", states)
    cam = local_camera.camera("usb:usb camera")
    assert cam.pinned and driver.snapshot == cam.snapshot and driver.frames == cam.frames
    assert driver.camera_info() == {"mode": "local-usb", "capture": "", "running": False, "error": ""}
    assert driver.state.camera
    driver.state.camera = False                    # what the driver itself would make of the address
    driver.publish()
    assert states[-1].camera and states[-1].camera_note == ""
    assert moonraker("usb:USB Camera", []).snapshot == cam.snapshot     # a second printer: the same capture


def test_without_ffmpeg_the_printer_says_why_there_is_no_image(monkeypatch):
    monkeypatch.setattr(local_camera, "_tools", lambda: (None, None))
    states: list = []
    driver = moonraker("usb:USB Camera", states)
    driver.publish()
    assert not states[-1].camera and "needs ffmpeg" in states[-1].camera_note


def test_a_camera_in_the_network_stays_with_the_driver():
    driver = moonraker("http://192.168.1.50/webcam/?action=stream", [])
    assert not local_camera.CAMERAS
    assert "snapshot" not in vars(driver) and "frames" not in vars(driver)    # the driver's own methods


# --- The settings page ----------------------------------------------------------------------------------------------
def test_the_camera_routes_in_the_demo(tmp_path, monkeypatch):
    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            found = await (await client.get("/api/cameras/local", headers=FULL)).json()
            assert found["cameras"][0]["address"] == "usb:USB Camera" and "device" not in found["cameras"][0]
            resp = await client.post("/api/cameras/local/preview", json={"address": "usb:USB Camera"}, headers=FULL)
            assert resp.status == 200 and resp.content_type.startswith("image/")
            resp = await client.post("/api/cameras/local/preview",
                                     json={"address": "http://192.168.1.50/snapshot.jpg"}, headers=FULL)
            assert resp.status == 400                         # nothing in the network is fetched from here
            assert (await client.get("/api/cameras/local", headers=READ)).status == 403
            resp = await client.post("/api/cameras/local/preview", json={"address": "usb:USB Camera"}, headers=READ)
            assert resp.status == 403
        hub.db.close()
    asyncio.run(scenario())


def test_the_preview_takes_the_camera_on_this_computer(tmp_path, monkeypatch):
    class Camera:
        async def capture_one(self):
            return b"\xff\xd8image\xff\xd9"

    class Gone:
        async def capture_one(self):
            raise PrinterError("The camera is not plugged in.")

    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        monkeypatch.setattr(setup_api, "demo", lambda hub: False)
        monkeypatch.setattr(local_camera, "camera", lambda address: Camera() if "C920" in address else Gone())
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/cameras/local/preview", json={"address": "usb:HD Pro Webcam C920"},
                                     headers=FULL)
            assert await resp.read() == b"\xff\xd8image\xff\xd9"
            resp = await client.post("/api/cameras/local/preview", json={"address": "usb:Brio"}, headers=FULL)
            assert resp.status == 404 and "not plugged in" in (await resp.json())["error"]
        hub.db.close()
    asyncio.run(scenario())


def test_the_list_for_the_settings_has_addresses_but_no_devices(monkeypatch):
    monkeypatch.setattr(local_camera.usb, "cameras", lambda: (CAMS, True))
    monkeypatch.setattr(local_camera, "_tools", lambda: (None, "/usr/bin/rpicam-vid"))
    found = local_camera.listing()
    assert [c["address"] for c in found["cameras"]] == ["usb:USB Camera#1", "usb:USB Camera#2",
                                                        "usb:HD Pro Webcam C920", "rpicam:0"]
    assert [c["shared_name"] for c in found["cameras"]] == [True, True, False, False]
    assert "TEST" not in json.dumps(found) and "/dev/" not in json.dumps(found)
    assert "needs ffmpeg" in found["note"]
