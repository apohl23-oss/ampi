"""Camera routes.

Snapshots and the live stream of a printer, stored images, and the frames, tests and checks of the camera
monitoring.
"""

from __future__ import annotations

import logging
import re

from aiohttp import web

from .. import camera_advisor
from ..i18n import tr
from .keys import HUB

log = logging.getLogger("ampi.web")      # logs under the name it had in ampi.web


async def printer_snapshot(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    pid = request.match_info["pid"]
    driver = hub.driver(pid)
    live = hub.cameras.latest(pid)       # a running live feed: no second connection to the camera
    if live:
        body, content_type = live
        return web.Response(body=body, content_type=content_type.split(";")[0], headers={"Cache-Control": "no-store"})
    if hub.cameras.running(pid):         # the feed holds the camera (some serve one client only): its last image
        old = hub.cameras.newest(pid)
        if not old:
            return web.json_response({"error": tr("No camera image available")}, status=404)
        body, content_type, taken = old
        return web.Response(body=body, content_type=content_type.split(";")[0],
                            headers={"Cache-Control": "no-store", "X-Image-Time": f"{taken:.0f}"})
    try:
        result = await driver.snapshot()
    except Exception as exc:
        log.debug("Camera image failed: %s", exc)
        result = None
    if not result:
        return web.json_response({"error": tr("No camera image available")}, status=404)
    body, content_type = result
    headers = {"Cache-Control": "no-store"}
    if driver.stale_image_time:              # old image (camera asleep): the UI shows from when
        headers["X-Image-Time"] = f"{driver.stale_image_time:.0f}"
    return web.Response(body=body, content_type=content_type.split(";")[0], headers=headers)


async def camera_view(request: web.Request) -> web.Response:
    """Shows another camera of a printer with two (POST /api/printers/{pid}/camera-view, {"view": "birdseye"}).
    Looking is no control of the printer: it works with control switched off, and only a read-only token is
    refused (by the access check, as every POST)."""
    hub = request.app[HUB]
    pid = request.match_info["pid"]
    driver = hub.drivers.get(pid)
    if driver is None or pid not in hub.states:
        return web.json_response({"error": tr("Printer unknown or disabled.")}, status=404)
    try:
        body = await request.json()
    except Exception:
        body = None
    view = body.get("view") if isinstance(body, dict) else None
    if not isinstance(view, str) or not view:
        raise ValueError(tr("Send “view”: the camera to show."))
    await driver.select_camera(view)
    return web.json_response({"ok": True, "view": view})


STREAM_BOUNDARY = "ampiframe"


async def printer_stream(request: web.Request) -> web.StreamResponse:
    """The live camera of a printer as an MJPEG stream (multipart/x-mixed-replace), fed by one shared camera
    connection per printer."""
    hub = request.app[HUB]
    pid = request.match_info["pid"]
    driver = hub.driver(pid)
    if not driver.state.camera:
        return web.json_response({"error": tr("No camera image available")}, status=404)
    resp = web.StreamResponse(status=200, headers={
        "Content-Type": f"multipart/x-mixed-replace; boundary={STREAM_BOUNDARY}",
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
    })
    await resp.prepare(request)

    def alive() -> bool:                      # a closed view is noticed even while the camera sends nothing
        return request.transport is not None and not request.transport.is_closing()

    try:
        async for body, kind in hub.cameras.feed(pid).watch(alive):
            part = (f"--{STREAM_BOUNDARY}\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n\r\n"
                    .encode("latin-1") + body + b"\r\n")
            await resp.write(part)
    except (ConnectionResetError, ConnectionError):
        pass                                  # the client is gone; watch() unregisters it in its finally
    return resp


async def image(request: web.Request) -> web.FileResponse:
    name = request.match_info["name"]
    path = request.app[HUB].image_dir / name
    if not (name.endswith((".jpg", ".png")) and re.fullmatch(r"[\w.-]+", name)) or not path.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Cache-Control": "max-age=86400"})


async def vision_frame(request: web.Request) -> web.Response:
    frame = request.app[HUB].vision.frame(request.match_info["token"])
    if frame is None:
        raise web.HTTPNotFound()
    return web.Response(body=frame[0], content_type=frame[1], headers={"Cache-Control": "no-store"})


async def vision_test(request: web.Request) -> web.Response:
    """One check of the current camera image, without alarm – for setting up the image recognition."""
    return web.json_response(await request.app[HUB].vision.check(request.match_info["pid"], alert=False))


async def camera_check(request: web.Request) -> web.Response:
    """One placement check of a printer's camera image (POST /api/printers/{pid}/camera-check)."""
    hub = request.app[HUB]
    pid = request.match_info["pid"]
    if pid not in hub.drivers or pid not in hub.states:
        return web.json_response({"error": tr("Printer unknown or disabled.")}, status=404)
    try:
        body = await request.json()
    except Exception:
        body = None
    save_reference = not (isinstance(body, dict) and body.get("save_reference") is False)
    try:
        result = await hub.vision.check_camera_image(pid, save_reference)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response(result)


async def camera_reference(request: web.Request) -> web.Response:
    """The reference image saved by a passed placement check (GET .../camera-reference)."""
    hub = request.app[HUB]
    pid = request.match_info["pid"]
    if pid not in hub.drivers or pid not in hub.states:
        return web.json_response({"error": tr("No reference image saved for this printer.")}, status=404)
    path = camera_advisor.reference_file(hub.data_dir, pid)
    if path is not None:
        content_type = "image/png" if path.suffix == ".png" else "image/jpeg"
        return web.Response(body=path.read_bytes(), content_type=content_type,
                            headers={"Cache-Control": "no-store"})
    return web.json_response({"error": tr("No reference image saved for this printer.")}, status=404)


def add_stream_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/printers/{pid}/snapshot", printer_snapshot)
    r.add_get("/api/printers/{pid}/stream", printer_stream)
    r.add_post("/api/printers/{pid}/camera-view", camera_view)


def add_image_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/images/{name}", image)


def add_vision_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/vision/frame/{token}", vision_frame)
    r.add_post("/api/vision/{pid}/test", vision_test)
    r.add_post("/api/printers/{pid}/camera-check", camera_check)
    r.add_get("/api/printers/{pid}/camera-reference", camera_reference)
