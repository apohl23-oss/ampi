"""Colour measurement and colour catalogue routes."""

from __future__ import annotations

import asyncio

from aiohttp import web

from .. import colorimetry
from .. import label as spool_label
from ..i18n import tr
from .keys import HUB


# --- Colour measurement -----------------------------------------------------
MEASURE_REFLECTANCE = (0.18, 0.9)      # 18 % grey card by default, a white card at 0.9
MAX_CATALOGUE_BYTES = 1024 * 1024
CATALOGUE_TYPES = ("text/csv", "application/json", "text/plain", "application/octet-stream",
                   "application/vnd.ms-excel")      # Windows names a .csv so where Excel is installed


def _point(name: str, text: str) -> tuple[float, float]:
    try:
        x, y = (float(part) for part in (text or "").split(","))
    except ValueError:
        x = y = -1.0
    if not (0 <= x <= 1 and 0 <= y <= 1):
        what = tr("the grey card") if name == "card" else tr("the filament")
        raise ValueError(tr("Tap the photo for {what} again.", what=what))
    return x, y


async def colour_measure(request: web.Request) -> web.Response:
    """Photo in the body (as for the label); where the grey card and the filament are as query parameters. The Pillow
    work runs in an executor: a 10 MB photo would otherwise hold up every other request."""
    hub = request.app[HUB]
    if request.content_type not in spool_label.IMAGE_TYPES:
        raise ValueError(tr("Send the photo as JPEG, PNG or WebP."))
    data = await request.read()
    if not data or len(data) > spool_label.MAX_IMAGE_BYTES:
        raise ValueError(tr("The photo is empty or larger than 10 MB."))
    card = _point("card", request.query.get("card", ""))
    spot = _point("spot", request.query.get("spot", ""))
    try:
        reflectance = float(request.query.get("reflectance", MEASURE_REFLECTANCE[0]))
    except ValueError:
        raise ValueError(tr("The reflectance of the card must lie between 0.05 and 0.95.")) from None
    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, colorimetry.measure, data, card, spot, reflectance)
    catalogue = await loop.run_in_executor(None, hub.colours.load)
    found = colorimetry.nearest(catalogue.entries, result["lab"]) if catalogue.loaded else None
    return web.json_response({**result, "nearest": found, "catalogue": catalogue.name if catalogue.loaded else None})


async def colour_catalogue_get(request: web.Request) -> web.Response:
    catalogue = await asyncio.get_running_loop().run_in_executor(None, request.app[HUB].colours.load)
    return web.json_response({"name": catalogue.name or None, "count": catalogue.count()})


async def colour_catalogue_put(request: web.Request) -> web.Response:
    """The user's colour catalogue as text in the body, its file name as a query parameter."""
    hub = request.app[HUB]
    name = request.query.get("name", "")[-200:]
    if request.content_type not in CATALOGUE_TYPES and not request.content_type.endswith(("+json", "csv")):
        raise ValueError(tr("Send the colour catalogue as CSV or JSON."))
    if request.content_length and request.content_length > MAX_CATALOGUE_BYTES:
        raise ValueError(tr("The colour catalogue is larger than 1 MB."))
    data = await request.read()
    if not data:
        raise ValueError(tr("The file is empty."))
    if len(data) > MAX_CATALOGUE_BYTES:
        raise ValueError(tr("The colour catalogue is larger than 1 MB."))
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(tr("The colour catalogue must be UTF-8 text.")) from None
    loop = asyncio.get_running_loop()
    try:
        entries, skipped = await loop.run_in_executor(None, colorimetry.parse_catalogue, text)
    except colorimetry.ColourError as exc:          # a text for the user, not the English source of a known error
        raise ValueError(str(exc)) from None
    await loop.run_in_executor(None, hub.colours.save, name or "colour-catalogue.csv", entries)
    return web.json_response({"name": hub.colours.name, "count": len(entries), "skipped": skipped})


async def colour_catalogue_delete(request: web.Request) -> web.Response:
    await asyncio.get_running_loop().run_in_executor(None, request.app[HUB].colours.remove)
    return web.json_response({"ok": True})

def add_routes(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/colour/measure", colour_measure)
    r.add_get("/api/colour/catalogue", colour_catalogue_get)
    r.add_put("/api/colour/catalogue", colour_catalogue_put)
    r.add_delete("/api/colour/catalogue", colour_catalogue_delete)
