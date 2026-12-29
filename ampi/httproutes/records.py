"""Maintenance, statistics and event-log routes."""

from __future__ import annotations

from aiohttp import web

from ..i18n import tr
from .keys import HUB


async def maintenance(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    return web.json_response({pid: {"name": s.name, **hub.maintenance.status(pid)} for pid, s in hub.states.items()})


async def maintenance_reset(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    hub.maintenance.reset(request.match_info["pid"], request.match_info["item"])
    return web.json_response(hub.maintenance.status(request.match_info["pid"]))


async def maintenance_items(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    items = await request.json()
    if not isinstance(items, list):
        raise ValueError(tr("A list is expected"))
    hub.maintenance.set_items(request.match_info["pid"], items)
    return web.json_response(hub.maintenance.status(request.match_info["pid"]))


async def stats(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    return web.json_response({"totals": hub.jobs.stats(), "recent": hub.jobs.recent(40)})


async def events(request: web.Request) -> web.Response:
    return web.json_response(list(request.app[HUB].events))


def add_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/maintenance", maintenance)
    r.add_post("/api/maintenance/{pid}/{item}/reset", maintenance_reset)
    r.add_put("/api/maintenance/{pid}/items", maintenance_items)
    r.add_get("/api/stats", stats)
    r.add_get("/api/events", events)
