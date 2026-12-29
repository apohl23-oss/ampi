"""Print-queue routes: adding a print for a printer, the queue, removing, moving and retrying an entry."""

from __future__ import annotations

import json

from aiohttp import web

from ..i18n import tr
from .keys import HUB


async def queue_list(request: web.Request) -> web.Response:
    return web.json_response(request.app[HUB].queue_overview())


async def queue_add(request: web.Request) -> web.Response:
    """Adds a file to a printer's queue: the raw file in the body; name, copies, leveling (on unless "0"), flow_cali
    (off unless "1"), reference (e.g. an order number) and the filament → slot mapping (JSON) as query parameters.
    Checked now and before every copy."""
    data = await request.read()
    query = request.query
    try:
        mapping = json.loads(query.get("mapping") or "{}")
    except ValueError:
        mapping = None
    if not isinstance(mapping, dict):
        raise ValueError(tr("The head assignment could not be read."))
    entry = await request.app[HUB].enqueue(
        request.match_info["pid"], query.get("name", ""), data, copies=query.get("copies", "1"), mapping=mapping,
        leveling=query.get("leveling", "1") != "0", reference=query.get("reference", ""),
        flow_cali=query.get("flow_cali") == "1")
    return web.json_response({"entry": entry, "message": tr("Queued: “{file}”, {copies} ×.", file=entry["file"],
                                                            copies=entry["copies"])})


def _entry_id(request: web.Request) -> int:
    try:
        return int(request.match_info["qid"])
    except ValueError:
        raise ValueError(tr("This queue entry does not exist (any more).")) from None


async def queue_delete(request: web.Request) -> web.Response:
    return web.json_response({"entry": request.app[HUB].queue_remove(_entry_id(request))})


async def queue_move(request: web.Request) -> web.Response:
    step = -1 if request.query.get("step") == "-1" else 1
    return web.json_response({"entry": request.app[HUB].queue_move(_entry_id(request), step)})


async def queue_retry(request: web.Request) -> web.Response:
    return web.json_response({"entry": await request.app[HUB].queue_retry(_entry_id(request))})


def add_printer_routes(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/printers/{pid}/queue", queue_add)


def add_queue_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/queue", queue_list)
    r.add_delete("/api/queue/{qid}", queue_delete)
    r.add_post("/api/queue/{qid}/move", queue_move)
    r.add_post("/api/queue/{qid}/retry", queue_retry)
