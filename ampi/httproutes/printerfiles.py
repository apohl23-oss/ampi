"""Printer file routes.

The file list, thumbnails, macros, calibrations, slots, the printer's storage, the diagnosis report and the G-code
checks.
"""

from __future__ import annotations

import logging
import mimetypes

from aiohttp import web

from ..i18n import tr
from ..printers import PrinterError
from .core import attachment
from .keys import HUB

log = logging.getLogger("ampi.web")      # logs under the name it had in ampi.web


async def printer_files(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].list_files(request.match_info["pid"]))


async def printer_macros(request: web.Request) -> web.Response:
    """The macros the printer offers (ADR 0005): [{"id", "label"}]."""
    return web.json_response(await request.app[HUB].list_macros(request.match_info["pid"]))


async def printer_calibrations(request: web.Request) -> web.Response:
    """The calibration results AMPI kept for the printer, failed ones too, newest first (ADR 0004)."""
    return web.json_response(request.app[HUB].calibrations.history(request.match_info["pid"]))


async def printer_thumbnail(request: web.Request) -> web.Response:
    """Preview image of a file on the printer (?file=…), or of the running print without a file name."""
    driver = request.app[HUB].driver(request.match_info["pid"])
    name = request.query.get("file", "")
    if len(name) > 255 or not driver.state.can_thumbnail:
        return web.json_response({"error": tr("No preview available")}, status=404)
    try:
        result = await driver.thumbnail(name)
    except Exception as exc:
        log.debug("Preview failed: %s", exc)
        result = None
    if not result:
        return web.json_response({"error": tr("No preview available")}, status=404)
    body, content_type = result
    return web.Response(body=body, content_type=content_type, headers={"Cache-Control": "private, max-age=300"})


async def printer_slots(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].slot_choices(request.match_info["pid"]))


async def storage_list(request: web.Request) -> web.Response:
    """The files in the printer's storage folders (FTPS; takes a few seconds)."""
    return web.json_response(await request.app[HUB].storage_overview(request.match_info["pid"]))


async def storage_delete(request: web.Request) -> web.Response:
    """Deletes files in the printer's storage: {"paths": ["/cache/a.gcode", …]} as listed by storage_list."""
    data = await request.json()
    if not isinstance(data, dict) or not isinstance(data.get("paths"), list):
        raise ValueError(tr("No files chosen."))
    deleted = await request.app[HUB].delete_storage(request.match_info["pid"], data["paths"])
    return web.json_response({"ok": True, "deleted": deleted})


async def storage_download(request: web.Request) -> web.StreamResponse:
    """One file of the printer's storage as a download (?path=/cache/a.gcode.3mf as storage_list gave it), passed on
    while it comes from the printer. A transfer that breaks off closes the connection, so the browser reports the
    download as failed instead of keeping half a file."""
    name, size, blocks = await request.app[HUB].storage_file(request.match_info["pid"], request.query.get("path", ""))
    if request.query.get("check"):         # the browser looks first, so a missing file shows a message
        await blocks.aclose()
        return web.json_response({"ok": True, "name": name, "size": size})
    resp = web.StreamResponse(headers={"Content-Disposition": attachment(name), "Cache-Control": "no-store"})
    resp.content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if size is not None:
        resp.content_length = size
    try:
        await resp.prepare(request)
        async for block in blocks:
            await resp.write(block)
        await resp.write_eof()
    except Exception as exc:                 # after prepare() there is no other answer than closing
        log.info("Download of %s broken off: %s", name, exc)
        if request.transport is not None:
            request.transport.close()
    finally:
        await blocks.aclose()
    return resp


async def storage_settings(request: web.Request) -> web.Response:
    """Changes how AMPI tidies up the printer's storage: {"own_uploads": bool, "cache_days": int}."""
    settings = request.app[HUB].set_storage_settings(request.match_info["pid"], await request.json())
    return web.json_response({"ok": True, "settings": settings})


async def printer_report(request: web.Request) -> web.Response:
    """Anonymised compatibility report of one printer as a download (see ampi/diagnose.py)."""
    from .. import diagnose

    driver = request.app[HUB].driver(request.match_info["pid"])
    try:
        report = await diagnose.report_for(driver.cfg, driver)
    except (PrinterError, ValueError):
        raise
    except Exception as exc:
        raise PrinterError(tr("The report could not be created: {error}", error=exc)) from exc
    return web.Response(text=diagnose.dumps(report), content_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{diagnose.download_name(report)}"',
                                 "Cache-Control": "no-store"})


async def gcode_analyze(request: web.Request) -> web.Response:
    """Raw file in the body (no multipart); name and target printer as query parameters."""
    data = await request.read()
    if not data:
        raise ValueError(tr("No file received."))
    hub = request.app[HUB]
    report = await hub.analyze_gcode(data, request.query.get("name", "upload.gcode"), request.query.get("printer", ""))
    return web.json_response(hub.with_cost(report))


async def printer_file_analyze(request: web.Request) -> web.Response:
    data = await request.json()
    hub = request.app[HUB]
    report = await hub.analyze_printer_file(request.match_info["pid"], str(data.get("file", "")))
    return web.json_response(hub.with_cost(report))


async def gcode_review(request: web.Request) -> web.Response:
    report = await request.json()
    if not isinstance(report, dict) or "findings" not in report:
        raise ValueError(tr("A check report is expected."))
    return web.json_response(await request.app[HUB].review_gcode(report))


def add_file_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/printers/{pid}/files", printer_files)
    r.add_get("/api/printers/{pid}/thumbnail", printer_thumbnail)
    r.add_get("/api/printers/{pid}/macros", printer_macros)
    r.add_get("/api/printers/{pid}/calibrations", printer_calibrations)
    r.add_get("/api/printers/{pid}/slots", printer_slots)
    r.add_get("/api/printers/{pid}/storage", storage_list)
    r.add_post("/api/printers/{pid}/storage/delete", storage_delete)
    r.add_get("/api/printers/{pid}/storage/download", storage_download)
    r.add_put("/api/printers/{pid}/storage/settings", storage_settings)


def add_report_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/printers/{pid}/report", printer_report)


def add_gcode_routes(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/gcode/analyze", gcode_analyze)
    r.add_post("/api/printers/{pid}/files/analyze", printer_file_analyze)
    r.add_post("/api/gcode/review", gcode_review)
