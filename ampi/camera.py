"""Live camera: one connection to a printer's camera while anyone watches, its images handed to every viewer."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import AsyncIterator, Callable

from .printers.base import PrinterDriver

log = logging.getLogger(__name__)

FEED_IDLE_S = 10        # last viewer gone: keep the camera connection this long (reopening the view is instant)
FEED_RESTART_S = 3      # frames() ended or failed: first wait before starting it again while someone watches
FEED_RESTART_MAX_S = 60  # the wait doubles after every attempt that brought no image, up to this
LATEST_MAX_AGE_S = 3    # a snapshot request gets the running feed's newest image when it is at most this old
VIEWER_CHECK_S = 5      # no image this long: check whether the viewer is still connected

# Marks the end of a feed in a viewer queue (an image is a (body, content_type) tuple)
_END = object()


async def _cancel_and_wait(task: asyncio.Task) -> None:
    """Cancels a task and waits until it has ended. Its own cancellation and errors are swallowed; a cancellation of
    the caller is passed on."""
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
    except Exception:
        pass


class CameraFeed:
    """One printer's live camera: a single connection to the camera while anyone watches, its images handed to
    every viewer."""

    def __init__(self, driver_for: Callable[[], PrinterDriver | None], fps_for: Callable[[], float]):
        self._driver_for = driver_for
        self._fps_for = fps_for
        self._viewers: set[asyncio.Queue] = set()
        self._latest: tuple[bytes, str, float] | None = None   # (body, content_type, time.monotonic())
        self._task: asyncio.Task | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._driver: PrinterDriver | None = None     # the driver the producer reads from

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def latest(self, max_age: float = LATEST_MAX_AGE_S) -> tuple[bytes, str] | None:
        """The newest image of the running feed, unless it is older than max_age seconds."""
        if not self.running or self._latest is None:
            return None
        body, kind, at = self._latest
        if time.monotonic() - at > max_age:
            return None
        return body, kind

    def newest(self) -> tuple[bytes, str, float] | None:
        """The running feed's newest image however old, with its wall-clock time (a camera that serves one client
        only must not get a second connection while the feed holds it)."""
        if not self.running or self._latest is None:
            return None
        body, kind, at = self._latest
        return body, kind, time.time() - (time.monotonic() - at)

    async def watch(self, alive: Callable[[], bool] | None = None) -> AsyncIterator[tuple[bytes, str]]:
        """The live images, the newest first when the feed is running. Ends when the feed stops, or when alive()
        says the viewer is gone (checked while no image comes, e.g. a camera that sends nothing)."""
        queue: asyncio.Queue = asyncio.Queue(maxsize=1)
        self._viewers.add(queue)
        self._cancel_idle()
        if not self.running:
            self._task = asyncio.create_task(self._produce(), name="camera-feed")
        try:
            fresh = self.latest()
            if fresh is not None:
                yield fresh
            while True:
                # asyncio.wait instead of wait_for: on Python 3.11 wait_for can swallow the viewer's cancellation
                # when an image arrives at the same moment, and the stream handler would then never end. A get that
                # is cancelled here leaves its image in the queue.
                getter = asyncio.ensure_future(queue.get())
                try:
                    done, _ = await asyncio.wait((getter,), timeout=VIEWER_CHECK_S)
                finally:
                    if not getter.done():
                        getter.cancel()
                if not done:
                    if alive is not None and not alive():
                        return
                    continue
                item = getter.result()
                if item is _END:
                    return
                yield item
        finally:
            self._viewers.discard(queue)
            if not self._viewers:
                self._schedule_idle()

    async def stop(self) -> None:
        """Ends the feed: the producer stops, every watch() ends, latest() answers nothing."""
        self._cancel_idle()
        task = self._task
        if task is not None:
            await _cancel_and_wait(task)
        if self._task is task:            # a viewer may have started a new producer meanwhile: keep that one
            self._task = None
        self._latest = None
        for queue in list(self._viewers):
            self._put(queue, _END)

    async def restart(self) -> None:
        """The printers were reloaded: a feed whose driver was replaced connects again through the new one. The
        viewers stay (a browser does not notice the end of an MJPEG stream, its image would just freeze)."""
        task = self._task
        if task is None or task.done() or self._driver_for() is self._driver:
            return
        await _cancel_and_wait(task)
        if self._task is task:
            self._task = None
            self._latest = None
        if self.running:                  # a new viewer already started a producer with the new driver
            return
        if self._viewers:
            self._task = asyncio.create_task(self._produce(), name="camera-feed")
        else:
            self._cancel_idle()

    # --- Producer -----------------------------------------------------
    def _put(self, queue: asyncio.Queue, item) -> None:
        while True:                       # a slow viewer always gets the newest image
            try:
                queue.put_nowait(item)
                return
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass

    def _schedule_idle(self) -> None:
        self._cancel_idle()
        if not self._viewers and self.running:
            loop = asyncio.get_running_loop()
            self._idle = loop.call_later(FEED_IDLE_S, self._idle_expired)

    def _idle_expired(self) -> None:
        self._idle = None
        if not self._viewers:
            asyncio.get_running_loop().create_task(self._stop_if_idle())

    async def _stop_if_idle(self) -> None:
        """Closes the camera after the last viewer left. Unlike stop() it ends no viewer: one who came back while
        the camera was being closed gets a new producer."""
        task = self._task
        if self._viewers or task is None:  # somebody came back between the timer and this task
            return
        await _cancel_and_wait(task)
        if self._task is task:
            self._task = None
            self._latest = None
        if self._viewers and not self.running:
            self._task = asyncio.create_task(self._produce(), name="camera-feed")

    def _cancel_idle(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    async def _produce(self) -> None:
        failed = False
        delay = FEED_RESTART_S
        while self._viewers:
            driver = self._driver = self._driver_for()
            if driver is None:            # the printer is gone (e.g. settings reload): the feed ends
                for queue in list(self._viewers):
                    self._put(queue, _END)
                break
            try:
                fps = self._fps_for()
            except Exception:
                fps = 5.0
            gen = driver.frames(fps)
            try:
                async for body, kind in gen:
                    failed = False
                    delay = FEED_RESTART_S             # an image resets the wait
                    self._latest = (body, kind, time.monotonic())
                    for queue in list(self._viewers):
                        self._put(queue, (body, kind))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not failed:            # once, not on every retry
                    failed = True
                    name = getattr(getattr(driver, "state", None), "name", "") or getattr(driver, "cfg", {}).get(
                        "id", "")
                    log.info("%s: camera feed ended: %s", name, exc)
            finally:
                aclose = getattr(gen, "aclose", None)
                if aclose is not None:
                    try:
                        await aclose()
                    except Exception:
                        pass
            if not self._viewers:
                break
            await asyncio.sleep(delay)
            delay = min(delay * 2, FEED_RESTART_MAX_S)


class CameraFeeds:
    """The live cameras of all printers, one feed per printer."""

    def __init__(self, hub):
        self.hub = hub
        self._feeds: dict[str, CameraFeed] = {}

    def feed(self, printer_id) -> CameraFeed:
        feed = self._feeds.get(printer_id)
        if feed is None:
            hub = self.hub
            feed = CameraFeed(lambda: hub.drivers.get(printer_id), lambda: self._fps(hub))
            self._feeds[printer_id] = feed
        return feed

    @staticmethod
    def _fps(hub) -> float:
        try:
            fps = float(hub.config.get("camera", "live_fps", default=5))
        except (AttributeError, KeyError, TypeError, ValueError):
            fps = 5.0
        return min(15.0, max(1.0, fps))

    def latest(self, printer_id) -> tuple[bytes, str] | None:
        feed = self._feeds.get(printer_id)
        return feed.latest() if feed is not None else None

    def running(self, printer_id) -> bool:
        feed = self._feeds.get(printer_id)
        return feed is not None and feed.running

    def newest(self, printer_id) -> tuple[bytes, str, float] | None:
        feed = self._feeds.get(printer_id)
        return feed.newest() if feed is not None else None

    async def restart(self) -> None:
        """After a reload of the printers: feeds whose driver was replaced connect again, feeds of removed printers
        that nobody watches are dropped."""
        for pid, feed in list(self._feeds.items()):
            await feed.restart()
            if self.hub.drivers.get(pid) is None and not feed.running and not feed._viewers:
                self._feeds.pop(pid, None)

    async def stop(self, printer_id: str | None = None) -> None:
        """Stops one feed or (printer_id None) all of them."""
        ids = [printer_id] if printer_id is not None else list(self._feeds)
        for pid in ids:
            feed = self._feeds.get(pid)
            if feed is not None:
                await feed.stop()
