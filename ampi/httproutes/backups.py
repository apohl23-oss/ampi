"""Backup routes: downloading a backup, the list of automatic ones, restoring one."""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import time

from aiohttp import web

from .. import backup
from ..i18n import tr
from ..model import ACTIVE
from .core import _flag, _upload, attachment
from .keys import HUB

log = logging.getLogger("ampi.web")      # logs under the name it had in ampi.web


# --- Backup and restore (backup.py) --------------------------------------------
async def backup_download(request: web.Request) -> web.StreamResponse:
    """A backup of all data without secrets, as a download: the web UI never hands out access codes, keys or
    tokens (`ampi backup` on the computer itself writes one with them). Built in a file first, so a failure is an
    error message and not half a download."""
    hub = request.app[HUB]
    loop = asyncio.get_running_loop()
    tmp = hub.data_dir / backup.BACKUP_DIR / f".download-{os.urandom(6).hex()}.zip"
    try:
        await loop.run_in_executor(None, functools.partial(backup.create, hub.data_dir, tmp, secrets=False,
                                                           reason="download"))
        name = f"ampi-backup-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        resp = web.StreamResponse(headers={"Content-Disposition": attachment(name), "Cache-Control": "no-store"})
        resp.content_type = "application/zip"
        resp.content_length = tmp.stat().st_size
        await resp.prepare(request)
        try:
            with tmp.open("rb") as fh:
                while block := await loop.run_in_executor(None, fh.read, 256 * 1024):
                    await resp.write(block)
            await resp.write_eof()
        except Exception as exc:             # after prepare() there is no other answer than closing
            log.info("Download of the backup broken off: %s", exc)
            if request.transport is not None:
                request.transport.close()
        return resp
    finally:
        tmp.unlink(missing_ok=True)


async def backup_list(request: web.Request) -> web.Response:
    """The automatic backups AMPI keeps (before updates and restores), newest first."""
    hub = request.app[HUB]
    items = await asyncio.get_running_loop().run_in_executor(None, backup.list_auto, hub.data_dir)
    return web.json_response({"backups": items, "keep": backup.KEEP_AUTO})


async def backup_restore(request: web.Request) -> web.Response:
    """Restores a backup sent in the body, or an automatic one (?auto=name). ?dry_run=1 only checks it and says
    what it holds. Otherwise AMPI leaves it for its next start and restarts: the restore runs before anything
    opens the data, after a backup of the state before. Never while a printer prints or preheats."""
    hub = request.app[HUB]
    loop = asyncio.get_running_loop()
    name = request.query.get("auto")
    path = backup.auto_path(hub.data_dir, name) if name else await _upload(request, hub.data_dir / backup.BACKUP_DIR)
    try:
        answer = backup.describe(await loop.run_in_executor(None, backup.inspect, path))
        if _flag(request, "dry_run"):
            return web.json_response({**answer, "dry_run": True})
        busy = [s.name for s in hub.states.values() if s.status in ACTIVE]
        if busy:
            raise ValueError(tr("Not while {names} is printing. Restore the backup after the print.",
                                names=", ".join(busy)))
        if hub.preheater.active:
            raise ValueError(tr("Not while a printer is preheating."))
        await loop.run_in_executor(None, functools.partial(backup.stage, hub.data_dir, path, move=not name))
        hub.updater.restart_soon()
        return web.json_response({**answer, "message": tr(
            "AMPI starts again and restores the backup first; the page reloads by itself.")})
    finally:
        if not name:
            path.unlink(missing_ok=True)


def add_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/backup", backup_download)
    r.add_get("/api/backups", backup_list)
    r.add_post("/api/backup/restore", backup_restore)
