"""Filament routes.

The materials, the spool library with export and import, OpenSpool tags, label reading, the catalogue search and its update.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime

import aiohttp
from aiohttp import web

from .. import __version__, i18n, openspool, spool_io
from .. import label as spool_label
from ..hub import Hub
from ..i18n import tr
from ..materials import DEFAULT_HOLD_MIN, DEFAULT_MATERIALS
from ..printers import PrinterError
from ..spoolman_db import ATTRIBUTION, CatalogError
from ..spools import SIZES, TYPICAL_TARE
from ..storage import write_json
from .core import _flag, attachment
from .keys import HUB


async def materials(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    return web.json_response({"profiles": hub.materials, "defaults": DEFAULT_MATERIALS,
                              "hold_min": hub.config.get("materials", "hold_min", default=DEFAULT_HOLD_MIN)})


# --- Filament library -----------------------------------------------------
async def spools_list(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    archived = request.query.get("archived") == "1"
    return web.json_response({"spools": hub.spools.list(archived=archived), "sizes": list(SIZES),
                              "typical_tare": {str(k): v for k, v in TYPICAL_TARE.items()}})


async def spool_create(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    spool = hub.spools.create(hub.priced_spool(await request.json()))
    hub.spools_changed()
    return web.json_response(spool)


async def spool_update(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    spool = hub.spools.update(int(request.match_info["sid"]), hub.priced_spool(await request.json()))
    hub.spools_changed()
    return web.json_response(spool)


async def spool_weigh(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    data = await request.json()
    spool = hub.spools.weigh(int(request.match_info["sid"]), float(data.get("gross")))
    hub.spools_changed()
    return web.json_response(spool)


async def spool_question(request: web.Request) -> web.Response:
    """Answer to "which spool is it?" after a spool without an RFID tag went into a tray: spool_id, or null for none."""
    data = await request.json()
    await request.app[HUB].spool_watch.answer(str(data.get("printer_id") or ""), str(data.get("slot") or ""),
                                              data.get("spool_id"))
    return web.json_response({"ok": True})


async def spool_archive(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    hub.spools.archive(int(request.match_info["sid"]))
    hub.spools_changed()
    return web.json_response({"ok": True})


# --- Filament library: export and import -----------------------------------
def _library(hub: Hub, *, archived: bool, assignments: bool, tags: bool, materials: bool) -> dict:
    spools = hub.spools.list() + (hub.spools.list(archived=True) if archived else [])
    return spool_io.export_library(spools, hub.config.get("materials", default={}) if materials else None,
                                   app_version=__version__,
                                   exported=datetime.now().astimezone().isoformat(timespec="seconds"),
                                   assignments=assignments, tags=tags)


async def spools_export(request: web.Request) -> web.Response:
    """The filament library as a file: JSON to import again (optionally with archived spools, printer slots, RFID
    tags and material profiles), or CSV for a spreadsheet. Full access only: it holds prices and notes."""
    doc = _library(request.app[HUB], archived=_flag(request, "archived"), assignments=_flag(request, "assignments"),
                   tags=_flag(request, "tags"), materials=_flag(request, "materials"))
    day = time.strftime("%Y-%m-%d")
    if request.query.get("format") == "csv":               # German spreadsheets expect ";" and a decimal comma
        body = spool_io.to_csv(doc, decimal_comma=i18n.get_language() == "de")
        return web.Response(body=body, content_type="text/csv", charset="utf-8",
                            headers={"Content-Disposition": attachment(f"ampi-filament-{day}.csv")})
    body = json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8")
    return web.Response(body=body, content_type="application/json", charset="utf-8",
                        headers={"Content-Disposition": attachment(f"ampi-filament-{day}.json")})


async def spools_import(request: web.Request) -> web.Response:
    """Imports a filament library file sent as the body. Query: mode (add, merge, replace), assignments, tags,
    materials (1 = take them from the file) and dry_run (1 = only tell what would happen). Nothing is written
    unless every entry could be read; "replace" saves the whole library to the data folder first."""
    hub = request.app[HUB]
    too_big = tr("The file is larger than {size} MB.", size=spool_io.MAX_BYTES // (1024 * 1024))
    if request.content_length and request.content_length > spool_io.MAX_BYTES:
        raise ValueError(too_big)
    raw = bytearray()                   # read in pieces: a body without Content-Length stops at the limit too
    async for chunk in request.content.iter_chunked(64 * 1024):
        raw += chunk
        if len(raw) > spool_io.MAX_BYTES:
            raise ValueError(too_big)
    raw = bytes(raw)
    doc = await asyncio.get_running_loop().run_in_executor(None, spool_io.parse, raw)
    plan = spool_io.plan_import(
        doc, existing=hub.spools.list() + hub.spools.list(archived=True),
        printers={str(p.get("id")) for p in hub.config.get("printers", default=[]) or [] if isinstance(p, dict)}
        | set(hub.drivers),
        materials=hub.config.get("materials", default={}), mode=request.query.get("mode", "add"),
        assignments=_flag(request, "assignments"), tags=_flag(request, "tags"),
        with_materials=_flag(request, "materials"),
        currency=(hub.config.get("costs") or {}).get("currency") or "EUR")
    answer = plan.summary()
    if _flag(request, "dry_run"):
        return web.json_response({**answer, "dry_run": True})
    if plan.replace:                    # the library as it was, complete, so a wrong file costs nothing
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = hub.data_dir / "backups" / f"filament-{stamp}.json"
        number = 1
        while backup.exists():          # a second replace in the same second keeps the first backup
            number += 1
            backup = backup.with_name(f"filament-{stamp}-{number}.json")
        write_json(backup, _library(hub, archived=True, assignments=True, tags=True, materials=True), private=True)
        answer["backup"] = str(backup)
    # Profiles first: writing them twice changes nothing, so if the spools fail, the same import can simply run again
    if plan.materials is not None:
        hub.config.update({"materials": plan.materials})
    hub.spools.apply_import(plan.creates, plan.updates, plan.replace)
    hub.spools_changed()
    return web.json_response(answer)


async def spool_openspool_read(request: web.Request) -> web.Response:
    """The JSON object of an OpenSpool tag (read by Web NFC in the phone): the spool it describes and similar ones."""
    hub = request.app[HUB]
    parsed = openspool.parse(await request.json())
    return web.json_response({**parsed, "matches": openspool.matches(hub.spools.list(), parsed)})


async def spool_openspool_payload(request: web.Request) -> web.Response:
    """The OpenSpool object for a library spool: what Web NFC writes onto a blank NTAG215/216 tag."""
    hub = request.app[HUB]
    return web.json_response(openspool.payload(hub.spools.get(int(request.match_info["sid"])), hub.materials))


async def read_spool_label(request: web.Request) -> web.Response:
    """Photo of a spool label in the body: the AI reads it, the catalogue adds matching entries. Not stored."""
    hub = request.app[HUB]
    if request.content_type not in spool_label.IMAGE_TYPES:
        raise ValueError(tr("Send the photo as JPEG, PNG or WebP."))
    data = await request.read()
    if not data or len(data) > spool_label.MAX_IMAGE_BYTES:
        raise ValueError(tr("The photo is empty or larger than 10 MB."))
    if not hub.catalog.loaded:               # the cached download, if there is one (6 MB: not in the event loop)
        await asyncio.get_running_loop().run_in_executor(None, hub.catalog.load)
    label, provider = await spool_label.read_label(hub.assistant, data, request.content_type)
    found = spool_label.match(hub.catalog, label) if hub.catalog.loaded and label["readable"] else \
        {"manufacturer": "", "matches": [], "best": None}
    return web.json_response({"label": label, "provider": provider, "catalog": hub.catalog.loaded, **found})


async def catalog_search(request: web.Request) -> web.Response:
    catalog = request.app[HUB].catalog
    if not catalog.loaded:                   # the cached download, if there is one (6 MB: not in the event loop)
        await asyncio.get_running_loop().run_in_executor(None, catalog.load)
    results = catalog.search(request.query.get("q", ""), request.query.get("material", ""), limit=40)         if catalog.loaded else []
    return web.json_response({"loaded": catalog.loaded, "count": catalog.count, "age": catalog.age(),
                              "attribution": ATTRIBUTION, "results": results})


async def catalog_update(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    try:
        async with aiohttp.ClientSession(headers={"User-Agent": f"AMPI/{__version__}"}) as session:
            count = await hub.catalog.update(session)
    except CatalogError as exc:
        raise PrinterError(tr("The filament catalogue could not be loaded: {error}", error=exc)) from exc
    return web.json_response({"ok": True, "count": count})


def add_library_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/materials", materials)
    r.add_get("/api/spools", spools_list)
    r.add_post("/api/spools", spool_create)
    r.add_get("/api/spools/export", spools_export)
    r.add_post("/api/spools/import", spools_import)
    r.add_post("/api/spools/label", read_spool_label)


def add_tag_routes(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/spools/question", spool_question)
    r.add_post("/api/spools/openspool", spool_openspool_read)
    r.add_get("/api/spools/{sid}/openspool", spool_openspool_payload)


def add_spool_routes(app: web.Application) -> None:
    r = app.router
    r.add_put("/api/spools/{sid}", spool_update)
    r.add_post("/api/spools/{sid}/weigh", spool_weigh)
    r.add_delete("/api/spools/{sid}", spool_archive)
    r.add_get("/api/catalog", catalog_search)
    r.add_post("/api/catalog/update", catalog_update)
