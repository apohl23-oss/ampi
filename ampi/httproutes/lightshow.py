"""Light-show routes: starting and stopping a show, its settings and its music."""

from __future__ import annotations

from aiohttp import web

from .keys import HUB


async def lightshow_start(request: web.Request) -> web.Response:
    """The light show: optional {"bpm": number}; answers at once which printers take part."""
    body = await request.json() if request.can_read_body else None
    result = await request.app[HUB].lightshow.start((body or {}).get("bpm"))
    return web.json_response({"ok": True, **result})


async def lightshow_stop(request: web.Request) -> web.Response:
    """Ends the light show and waits until every light is back as it was."""
    await request.app[HUB].lightshow.stop()
    return web.json_response({"ok": True})


async def lightshow_settings(request: web.Request) -> web.Response:
    """Tempo, the second of the music at which the lights start, music earlier or later, length."""
    return web.json_response(request.app[HUB].lightshow.save_settings(await request.json()))


async def lightshow_music(request: web.Request) -> web.StreamResponse:
    """The user's music for the light show (with ranges, which Safari needs for audio)."""
    found = request.app[HUB].lightshow.music_file()
    if found is None:
        raise web.HTTPNotFound()
    path, kind = found
    return web.FileResponse(path, headers={"Content-Type": kind, "Cache-Control": "private, max-age=86400"})


async def lightshow_music_upload(request: web.Request) -> web.Response:
    """The raw file in the body, its name as a query parameter; replaces the music there was."""
    data = await request.read()
    return web.json_response(await request.app[HUB].lightshow.save_music(data, request.query.get("name", "")))


async def lightshow_music_delete(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].lightshow.remove_music())


def add_routes(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/lightshow/start", lightshow_start)
    r.add_post("/api/lightshow/stop", lightshow_stop)
    r.add_post("/api/lightshow/settings", lightshow_settings)
    r.add_get("/api/lightshow/music", lightshow_music)
    r.add_post("/api/lightshow/music", lightshow_music_upload)
    r.add_delete("/api/lightshow/music", lightshow_music_delete)
