"""Update routes: the update status, a check for a new version and applying it."""

from __future__ import annotations

from aiohttp import web

from .keys import HUB


# --- Updates ----------------------------------------------------------------
async def update_status(request: web.Request) -> web.Response:
    return web.json_response(request.app[HUB].updater.status)


async def update_check(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].updater.check())


async def update_apply(request: web.Request) -> web.Response:
    """Installs the update and restarts AMPI (a monitoring token never gets here: POST needs full access)."""
    return web.json_response({"message": await request.app[HUB].updater.apply()})


def add_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/update", update_status)
    r.add_post("/api/update/check", update_check)
    r.add_post("/api/update/apply", update_apply)
