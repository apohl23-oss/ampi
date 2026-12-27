"""Cameras plugged into the computer AMPI runs on, as a printer's camera: a USB webcam (camera address
"usb:<name>") or the camera module of a Raspberry Pi ("rpicam:<number>").

One capture process per camera while anyone needs its images (the live view, a snapshot, the print check), its
JPEG images shared by all of them; it ends a while after the last one. Most webcams send MJPEG themselves, which
is passed on as it is (hardly any CPU, even on a Raspberry Pi); for the others ffmpeg makes the JPEGs. The address
names the camera, not its socket or serial number: it survives plugging the camera into another port and puts no
serial number into the settings. ffmpeg and rpicam-vid run as programs of their own; no library is linked."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import sys
import time
from collections import deque
from typing import AsyncIterator, Awaitable, Callable

from . import usb
from .camera import _cancel_and_wait
from .discovery import clean
from .i18n import N_, tr, tr_marked
from .printers.base import PrinterError, split_jpegs
from .proc import no_window, reap

log = logging.getLogger(__name__)

SCHEMES = ("usb:", "rpicam:")
WIDTH, HEIGHT = 1280, 720
FPS = 10                # asked of the camera; the live view takes at most camera.live_fps of it
ENCODE_FPS = 5          # a camera without MJPEG: ffmpeg encodes, and fewer images spare a Raspberry Pi
WARMUP_S = 1.0          # a webcam sets its exposure after it starts: its first images are often dark
FIRST_IMAGE_S = 12.0    # a capture that brings no image in this time failed
STALL_S = 20.0          # a running capture that brings no image this long has stalled
KEEP_S = 20.0           # no viewer and no snapshot for this long: the capture ends (the camera's light goes out)
FRESH_S = 2.0           # a snapshot takes the running capture's newest image when it is at most this old
MAX_ADDRESS = 200
NO_IMAGE = "no image in time"       # put in the error tail for explain() (macOS: no access looks like this);
STALLED = "the camera stalled"      # never shown: the user reads a translated text instead (_last_error)

FFMPEG_NOTE = N_("The camera on this computer needs ffmpeg. Install it (Windows: winget install Gyan.FFmpeg, "
                 "macOS: brew install ffmpeg, Linux: the ffmpeg package) and restart AMPI.")
RPICAM_NOTE = N_("The camera module needs rpicam-apps (Raspberry Pi OS: sudo apt install rpicam-apps). Install it "
                 "and restart AMPI.")

_NUMBER = re.compile(r"\s*#\s*(\d{1,2})$")      # the n-th of several cameras with one name
_MODE = re.compile(r"(\d+)x(\d+)@\[([\d.]+)\s+([\d.]+)\]fps")


def is_local(address) -> bool:
    """Whether a camera address names a camera on this computer rather than one in the network."""
    return str(address or "").strip().lower().startswith(SCHEMES)


def address_for(cam: dict, cams: list[dict]) -> str:
    """The camera address for one of usb.cameras(): rpicam:<number> for a camera module, usb:<name> for a webcam.
    When several webcams have that name: on Linux the camera's name by its USB port (/dev/v4l/by-path/…, no serial
    number in it), elsewhere #<n> in the list's order (which can change when they are plugged in again: shared_name
    in listing() lets the page say so)."""
    if cam.get("backend") == "rpicam":
        return str(cam.get("device") or "")
    same = _same_name(cam, cams)
    if len(same) > 1:
        if cam.get("bypath"):
            return f"usb:{cam['bypath']}"
        number = next((i for i, c in enumerate(same) if c is cam), None)      # by identity: two entries can be equal
        return f"usb:{cam.get('name')}#{(same.index(cam) if number is None else number) + 1}"
    return f"usb:{cam.get('name')}"


def _same_name(cam: dict, cams: list[dict]) -> list[dict]:
    """The webcams with cam's name (its case does not count, as in resolve())."""
    name = str(cam.get("name") or "").lower()
    return [c for c in cams if c.get("backend") != "rpicam" and str(c.get("name") or "").lower() == name]


def shared_name(cam: dict, cams: list[dict]) -> bool:
    """Whether cam's address counts among cameras with one name (#<n>: can swap when they are plugged in again)."""
    return cam.get("backend") != "rpicam" and not cam.get("bypath") and len(_same_name(cam, cams)) > 1


def resolve(address: str, cams: list[dict], exists: Callable[[str], bool] = os.path.exists,
            realpath: Callable[[str], str] = os.path.realpath) -> dict | None:
    """The camera an address names among those plugged in now, or None. A webcam is named by its name (#<n> for
    the n-th of several with that name) or, for those who know it, by its device as ffmpeg takes it: /dev/video0
    or /dev/v4l/by-id/… on Linux (also one the list leaves out, such as a capture card), @device_pnp_… on Windows."""
    scheme, _, rest = str(address or "").strip().partition(":")
    rest = rest.strip()
    if scheme.lower() == "rpicam":
        return next((c for c in cams if c.get("backend") == "rpicam" and c.get("device") == f"rpicam:{rest}"), None)
    if scheme.lower() != "usb" or not rest:
        return None
    webcams = [c for c in cams if c.get("backend") != "rpicam"]
    whole = [c for c in webcams if str(c.get("name") or "").lower() == rest.lower()]
    if len(whole) == 1:                         # a name that itself ends in "#2"
        return whole[0]
    name, number = rest, 1
    numbered = re.fullmatch(r"(.*?)\s*#\s*(\d{1,2})", rest)
    if numbered:
        name, number = numbered.group(1), int(numbered.group(2))
    same = [c for c in webcams if str(c.get("name") or "").lower() == name.lower()]
    if 0 < number <= len(same):
        return same[number - 1]
    direct = next((c for c in webcams if rest in (c.get("device"), c.get("path"), c.get("bypath"), c.get("alt"))),
                  None)
    if direct is not None:
        return direct
    # a device the list leaves out: only a video device (a link pointing elsewhere, say at a printer board's serial
    # port, would let ffmpeg open that and restart the board)
    if sys.platform.startswith("linux") and ".." not in rest \
            and re.fullmatch(r"/dev/(?:video\d+|v4l/by-(?:id|path)/\S+)", rest) and exists(rest) \
            and re.fullmatch(r"/dev/video\d+", realpath(rest)):
        return {"device": rest, "path": rest, "name": rest, "vid": "", "pid": "", "backend": "v4l2"}
    return None


def _ffmpeg_base(ffmpeg: str) -> list[str]:
    return [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error"]


# The camera's own MJPEG, passed on: mjpeg2jpeg adds the Huffman tables many webcams leave out (a browser or an
# image model would not decode such a frame).
_COPY = ["-an", "-c:v", "copy", "-bsf:v", "mjpeg2jpeg", "-f", "mjpeg", "-"]


def _encode(scale: bool = False) -> list[str]:
    chain = f"fps={ENCODE_FPS}" + (f",scale='min({WIDTH},iw)':-2" if scale else "")
    return ["-an", "-vf", chain, "-c:v", "mjpeg", "-q:v", "5", "-f", "mjpeg", "-"]


def commands(cam: dict, ffmpeg: str | None, rpicam: str | None) -> list[tuple[str, list[str]]]:
    """The ways to capture a camera, best first: (mode, argv). "copy" passes the camera's MJPEG on, "encode" lets
    ffmpeg make JPEGs of its raw images. Empty when the program for it is missing."""
    backend, device = cam.get("backend"), str(cam.get("device") or "")
    size = f"{WIDTH}x{HEIGHT}"
    if backend == "rpicam":
        if not rpicam:
            return []
        number = device.partition(":")[2] or "0"
        return [("copy", [rpicam, "-n", "-t", "0", "--codec", "mjpeg", "--width", str(WIDTH), "--height",
                          str(HEIGHT), "--framerate", str(FPS), "--quality", "80", "--camera", number, "-o", "-"])]
    if not ffmpeg or not device:
        return []
    base = _ffmpeg_base(ffmpeg)
    if backend == "v4l2":
        v4l = [*base, "-f", "v4l2"]
        return [("copy", [*v4l, "-input_format", "mjpeg", "-video_size", size, "-framerate", str(FPS),
                          "-i", device, *_COPY]),
                ("encode", [*v4l, "-video_size", size, "-i", device, *_encode()])]
    if backend == "dshow":
        if not _dshow_ok(device):              # ffmpeg reads a ":" as the start of the audio part
            alt = str(cam.get("alt") or "")
            if not (alt.lower().startswith("@device_pnp_") and _dshow_ok(alt)):
                return []
            device = alt                       # the same camera by its PnP name
        dshow = [*base, "-f", "dshow", "-rtbufsize", "64M"]
        video = f"video={device}"
        return [("copy", [*dshow, "-vcodec", "mjpeg", "-video_size", size, "-i", video, *_COPY]),
                ("copy", [*dshow, "-vcodec", "mjpeg", "-i", video, *_COPY]),
                ("encode", [*dshow, "-video_size", size, "-i", video, *_encode()]),
                ("encode", [*dshow, "-i", video, *_encode(scale=True)])]
    if backend == "avfoundation":
        # by its name; by its number in the list only where usb.parse_avfoundation() says the name cannot do
        # (ffmpeg reads "2K Webcam" as device 2, maybe a screen, and of several with one name it takes the first).
        # usb.cameras() runs right before every start, so the number is current
        index = str(cam.get("index") or "")
        if cam.get("by_index") and index.isdigit():
            source = f"{index}:none"
        elif ":" in device or '"' in device or device[:1].isdigit():
            return []
        else:
            source = f"{device}:none"
        # AVFoundation hands out raw images only; it takes a frame rate only when it is a mode's highest
        return [("encode", [*base, "-f", "avfoundation", "-framerate", "30", "-video_size", size,
                            "-i", source, *_encode()])]
    return []


def _dshow_ok(device: str) -> bool:
    return '"' not in device and ":" not in device.replace("\\\\?\\", "")


def _with_mode(argv: list[str], mode: tuple[str, str]) -> list[str]:
    """An avfoundation command with another (size, frame rate)."""
    size, rate = mode
    argv = list(argv)
    argv[argv.index("-framerate") + 1], argv[argv.index("-video_size") + 1] = rate, size
    return argv


def avfoundation_mode(errors: str) -> tuple[str, str] | None:
    """From ffmpeg's "Supported modes" after a refused mode: (size, frame rate) of the mode that comes closest to
    1280×720, no larger than 1920×1080, with the highest frame rate it names (AVFoundation takes only that one)."""
    modes = [(int(w), int(h), top) for w, h, _low, top in _MODE.findall(errors)]
    if not modes:
        return None
    fitting = [m for m in modes if m[0] * m[1] <= 1920 * 1080] or modes

    def score(mode):
        return abs(mode[0] * mode[1] - WIDTH * HEIGHT), -float(mode[2])
    width, height, rate = min(fitting, key=score)
    return f"{width}x{height}", rate


def _scrub(line: str, cam: dict) -> str:
    """An error line of the capture program for the report: without the camera's name and device (a Linux device
    name holds the serial number)."""
    text = usb._LOG_PREFIX.sub("", line)
    for value in sorted({str(cam.get(k) or "") for k in ("device", "path", "name")} - {""}, key=len, reverse=True):
        text = text.replace(value, "…")
    text = re.sub(r"/dev/\S+", "/dev/…", text)
    text = re.sub(r"@device_\S+", "@device_…", text)
    return clean(text, 200)


def _last_error(tail, cam: dict) -> str:
    """The capture program's last error line for a message, without AMPI's own markers (NO_IMAGE, STALLED)."""
    line = next((line for line in reversed(tail) if line not in (NO_IMAGE, STALLED)), "")
    return _scrub(line, cam) if line else ""


def explain(lines: list[str]) -> str:
    """What the capture program's last error lines mean for the user, or "" when they say nothing known."""
    text = " ".join(lines).lower()
    if "busy" in text or "already in use" in text or "in use by" in text:
        return tr("Another program uses the camera (a video call, OBS, a second AMPI?). Close it; the image then "
                  "comes back by itself.")
    # macOS gives a program without camera access an empty stream rather than an error: no image in time
    if sys.platform == "darwin" and ("not authorized" in text or "permission" in text or "cannot use" in text
                                     or NO_IMAGE in text):
        return tr("macOS does not let AMPI use the camera: allow it under System Settings → Privacy & Security → "
                  "Camera for the program that runs AMPI. A service in the background only sees the camera while "
                  "its user is the one signed in at the screen.")
    if "permission denied" in text:
        return tr("AMPI may not open the camera: the user who runs AMPI needs to be in the group video (see the "
                  "system check).")
    return ""


async def _within(aw: Awaitable, timeout: float):
    """The result of aw, or None after timeout seconds. asyncio.wait rather than wait_for: on Python 3.11 wait_for
    can swallow a cancellation that comes at the same moment as the result (see camera.py)."""
    task = asyncio.ensure_future(aw)
    try:
        done, _ = await asyncio.wait((task,), timeout=timeout)
    finally:
        if not task.done():
            task.cancel()
    return task.result() if done else None


async def _keep_tail(stream, tail: deque, modes: list[str] | None = None) -> None:
    """Reads a program's error output to its end, keeping the last lines (an unread pipe would block it) and, in
    modes, the modes a camera names when it refuses one (often more lines than the tail keeps)."""
    while line := await stream.readline():
        if text := line.decode("utf-8", "replace").strip():
            tail.append(text)
            if modes is not None and len(modes) < 200 and _MODE.search(text):
                modes.append(text)


def _list_cameras() -> list[dict]:
    return usb.cameras()[0]


def _tools() -> tuple[str | None, str | None]:
    from .printers.bambu import find_ffmpeg          # here: importing the printer package at the top would loop

    return find_ffmpeg(), shutil.which("rpicam-vid") or shutil.which("libcamera-vid")


class LocalCamera:
    """One camera on this computer: a capture process while anyone needs images, the newest image shared."""

    def __init__(self, address: str, cameras: Callable[[], list[dict]] | None = None,
                 tools: Callable[[], tuple[str | None, str | None]] | None = None):
        self.address = address.strip()
        self.error = ""           # why the camera gave no image last: for the page and the report, no device names
        self.mode = ""            # "copy" or "encode": how the last capture that brought images ran
        self._list, self._find_tools = cameras, tools     # None: the real ones (looked up when used)
        self._task: asyncio.Task | None = None
        self._pulse: asyncio.Event | None = None    # set (and replaced) on every new image and when a capture ends
        self._latest: tuple[bytes, float] | None = None    # (jpeg, time.monotonic())
        self._seq = 0
        self._warm_at = 0.0       # time.monotonic() from which this capture's images count
        self._viewers = 0
        self._used = 0.0          # time.monotonic() of the last snapshot or viewer
        self._good = 0            # the command that brought images last: tried first next time
        self._avf_mode: tuple[str, str] | None = None     # (size, frame rate) an AVFoundation camera took
        self._modes: list[str] = []                       # the modes the last refused command named
        self.pinned = False       # a printer's camera (attach): stays in CAMERAS; a preview's goes when it stops
        self._idle_end = False    # the last capture went off because nobody needed it
        self._waiting = 0         # snapshots waiting for an image: they keep the capture on, as viewers do

    @property
    def scheme(self) -> str:
        return self.address.partition(":")[0].lower()

    @property
    def capturing(self) -> bool:
        return self._task is not None and not self._task.done()

    def _tools(self) -> tuple[str | None, str | None]:
        return (self._find_tools or _tools)()

    def missing_tool(self) -> str:
        """Why this camera cannot be used on this computer at all ("" when it can): the program is missing."""
        ffmpeg, rpicam = self._tools()
        if self.scheme == "rpicam":
            return "" if rpicam else tr_marked(RPICAM_NOTE)
        return "" if ffmpeg else tr_marked(FFMPEG_NOTE)

    def info(self) -> dict:
        """For the report: how AMPI reaches the camera and why it last failed (no name, no device)."""
        return {"mode": "local-" + self.scheme, "capture": self.mode, "running": self.capturing, "error": self.error}

    # --- Consumers --------------------------------------------------------------------------------------------
    async def capture_one(self) -> bytes:
        """One current image (after the warm-up of a camera that was off). PrinterError says why there is none."""
        self._used = time.monotonic()
        latest = self._latest
        if (latest is not None and self.capturing and time.monotonic() - latest[1] <= FRESH_S
                and time.monotonic() >= self._warm_at):
            return latest[0]
        self._start()
        try:
            _, body = await self._next(self._seq, FIRST_IMAGE_S + WARMUP_S)
        finally:
            self._used = time.monotonic()
        return body

    async def snapshot(self) -> tuple[bytes, str] | None:
        """A driver's snapshot(): one current image, None when the camera gives none."""
        try:
            return await self.capture_one(), "image/jpeg"
        except PrinterError as exc:
            log.debug("Camera on this computer: %s", exc)
            return None

    async def frames(self, fps: float) -> AsyncIterator[tuple[bytes, str]]:
        """A driver's frames(): the images one after another, at most fps a second. Ends with PrinterError when the
        capture ends (camera unplugged, taken by another program): the live view then starts it again later."""
        interval = 1 / max(0.2, float(fps))
        self._viewers += 1
        try:
            self._start()
            seen, sent = 0, 0.0
            while True:
                wait = interval - (time.monotonic() - sent)
                if wait > 0:
                    await asyncio.sleep(wait)
                seen, body = await self._next(seen, STALL_S if seen else FIRST_IMAGE_S + WARMUP_S)
                sent = time.monotonic()
                yield body, "image/jpeg"
        finally:
            self._viewers -= 1
            self._used = time.monotonic()

    async def stop(self) -> None:
        """Ends the capture now (AMPI stops)."""
        task = self._task
        if task is not None and not task.done():
            await _cancel_and_wait(task)

    async def _next(self, seen: int, timeout: float) -> tuple[int, bytes]:
        """The newest usable image after number seen; PrinterError when the capture ends or brings none in time."""
        deadline = time.monotonic() + timeout
        self._waiting += 1
        try:
            return await self._wait_next(seen, deadline)
        finally:
            self._waiting -= 1

    async def _wait_next(self, seen: int, deadline: float) -> tuple[int, bytes]:
        while True:
            latest = self._latest
            if latest is not None and self._seq > seen and time.monotonic() >= self._warm_at:
                return self._seq, latest[0]
            if not self.capturing:
                if self._idle_end and not self.error:      # it went off for want of use just as this one came
                    self._start()
                    continue
                raise PrinterError(self.error or tr("The camera on this computer sends no images."))
            left = deadline - time.monotonic()
            if left <= 0:
                raise PrinterError(tr("The camera on this computer sent no image in time."))
            pulse = self._pulse
            if pulse is not None:
                await _within(pulse.wait(), left)

    # --- Capture ----------------------------------------------------------------------------------------------
    def _start(self) -> None:
        if not self.capturing:
            self._idle_end = False
            CAMERAS.setdefault(_key(self.address), self)    # again, when _forget() dropped it a moment ago
            self._pulse = asyncio.Event()
            self._task = asyncio.get_running_loop().create_task(self._capture(), name="local-camera")

    def _wake(self) -> None:
        pulse, self._pulse = self._pulse, asyncio.Event()
        if pulse is not None:
            pulse.set()

    async def _capture(self) -> None:
        try:
            await self._capture_with_fallbacks()
        except asyncio.CancelledError:
            raise
        except Exception as exc:              # a capture that fails oddly costs the image, not the caller
            log.info("Camera on this computer failed: %s", exc)
            self.error = tr("The camera on this computer sends no images.")
        finally:
            self._latest = None
            self._wake()                      # waiting viewers and snapshots see the end
            if not self.pinned and not self._viewers and not self._waiting:
                _forget(self)

    async def _capture_with_fallbacks(self) -> None:
        note = self.missing_tool()
        if note:
            self.error = note
            return
        cam = resolve(self.address, await asyncio.to_thread(self._list or _list_cameras))
        if cam is None:
            self.error = tr("The camera is not plugged in (or the system does not list it). Plug it in and choose it "
                            "again in the printer's settings.")
            return
        ffmpeg, rpicam = self._tools()
        ways = commands(cam, ffmpeg, rpicam)
        if not ways:
            self.error = tr("AMPI cannot capture this camera.")
            return
        avf = cam.get("backend") == "avfoundation"
        if avf and self._avf_mode is not None:       # the mode the camera took last time, straight away
            ways = [(mode, _with_mode(argv, self._avf_mode)) for mode, argv in ways]
        order = list(range(self._good, len(ways))) + list(range(self._good))
        tail: list[str] = []
        for index in order:
            mode, argv = ways[index]
            delivered, tail, ended = await self._run(argv, mode, index)
            if not delivered and avf:
                fitting = avfoundation_mode("\n".join(self._modes + tail))
                if fitting is not None:          # the camera named the modes it has: capture with one of them
                    delivered, tail, ended = await self._run(_with_mode(argv, fitting), mode, index, took=fitting)
            if delivered:
                if ended:                        # it stopped sending by itself (unplugged, taken by another program)
                    meaning, last = explain(tail), _last_error(tail, cam)
                    self.error = meaning or (tr("The camera stopped sending images ({error}).", error=last) if last
                                             else tr("The camera stopped sending images."))
                    log.info("Camera on this computer stopped: %s", " | ".join(_scrub(line, cam) for line in tail[-3:]))
                return
        meaning = explain(tail)
        last = _last_error(tail, cam)
        self.error = meaning or (tr("The camera could not be started: {error}", error=last) if last
                                 else tr("The camera on this computer sent no image in time.") if NO_IMAGE in tail
                                 else tr("The camera on this computer sends no images."))
        log.info("Camera on this computer: %s", " | ".join(_scrub(line, cam) for line in tail[-3:]))

    async def _run(self, argv: list[str], mode: str, index: int,
                   took: tuple[str, str] | None = None) -> tuple[bool, list[str], bool]:
        """One capture program (commands()[index]): its images into _latest until nobody needs them any more.
        (whether it brought images, its last error lines, whether it ended by itself rather than being let go).
        took: the AVFoundation mode it captures with, kept once it brings an image (it may be stopped before it
        returns)."""
        proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                    **no_window())
        tail: deque[str] = deque(maxlen=12)
        self._modes = []
        reader = asyncio.create_task(_keep_tail(proc.stderr, tail, self._modes))
        delivered = False
        try:
            buffer = b""
            while True:
                if delivered and not self._viewers and not self._waiting and time.monotonic() - self._used > KEEP_S:
                    self._idle_end = True              # a snapshot that comes now starts it again (_next)
                    return True, list(tail), False     # nobody needs images any more: the camera goes off
                chunk = await _within(proc.stdout.read(65536), STALL_S if delivered else FIRST_IMAGE_S)
                if chunk is None:                      # no data in time: stalled, or still waiting for the camera
                    tail.append(STALLED if delivered else NO_IMAGE)
                    return delivered, list(tail), True
                if not chunk:                          # the program ended
                    await _within(reader, 1)
                    return delivered, list(tail), True
                images, buffer = split_jpegs(buffer + chunk)
                if images:
                    now = time.monotonic()
                    if not delivered:
                        delivered, self.error, self.mode, self._good = True, "", mode, index
                        if took is not None:
                            self._avf_mode = took
                        self._warm_at = now + WARMUP_S
                    self._seq += 1
                    self._latest = (images[-1], now)
                    self._wake()
        finally:
            reader.cancel()
            await reap(proc)        # kills before its first await (a cancel here cannot skip that), reads pipes empty


CAMERAS: dict[str, LocalCamera] = {}


def _key(address: str) -> str:
    """One key for the ways of writing an address (the name's case does not count, a device path's does)."""
    scheme, sep, rest = str(address or "").strip()[:MAX_ADDRESS].partition(":")
    rest = rest.strip()
    if rest.startswith(("/", "@")):
        return f"{scheme.lower()}{sep}{rest}"
    name = _NUMBER.sub(r"#\1", rest).lower()       # "Cam #2", "Cam#2" and "Cam # 2" share one capture
    return f"{scheme.lower()}{sep}{name}"


def camera(address: str) -> LocalCamera:
    """The camera for an address, the same object for every driver that names it (one capture for all)."""
    key = _key(address)
    cam = CAMERAS.get(key)
    if cam is None:
        cam = CAMERAS[key] = LocalCamera(str(address or "").strip()[:MAX_ADDRESS])
    return cam


def _forget(cam: LocalCamera) -> None:
    """Drops a camera no printer uses (a preview's) once its capture has ended."""
    for key, value in list(CAMERAS.items()):
        if value is cam:
            del CAMERAS[key]


def attach(driver) -> None:
    """Makes the camera on this computer that a printer's camera address names ("usb:…", "rpicam:…") that
    printer's camera: snapshot(), frames() and camera_info() come from it, whatever the driver does with its own
    camera, and every state the driver reports says whether the camera can be used. printers.create_driver calls
    it for every new driver, the drivers of building blocks included."""
    address = str(driver.cfg.get("camera_url") or "")
    if not is_local(address) or driver.kind == "demo":     # a demo printer keeps its drawn picture
        return
    cam = camera(address)
    cam.pinned = True
    note = cam.missing_tool()
    driver.snapshot = cam.snapshot
    driver.frames = cam.frames
    driver.camera_info = cam.info
    forward = driver.on_update

    def on_update(state) -> None:
        state.camera, state.camera_note = not note, note
        forward(state)
    driver.on_update = on_update
    driver.state.camera, driver.state.camera_note = not note, note


def listing() -> dict:
    """The cameras on this computer for the settings: {"cameras": [{name, address, backend, vid, pid}], "listed",
    "note"}, without devices (a Linux device name holds the serial number)."""
    cams, listed = usb.cameras()
    ffmpeg, rpicam = _tools()
    note = "" if ffmpeg else tr_marked(FFMPEG_NOTE)
    found = []
    for c in cams:
        address = address_for(c, cams)
        found.append({"name": c.get("name", ""), "address": address, "backend": c.get("backend", ""),
                      "vid": c.get("vid", ""), "pid": c.get("pid", ""),
                      "shared_name": shared_name(c, cams)})
    return {"cameras": found, "listed": listed, "note": note}


async def stop_all() -> None:
    for cam in list(CAMERAS.values()):
        await cam.stop()
