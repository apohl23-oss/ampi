"""Helpers the route modules share: reading an upload, naming a download, a yes/no query flag."""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import quote

from aiohttp import web

from .. import backup
from ..i18n import tr


def _flag(request: web.Request, name: str) -> bool:
    return request.query.get(name, "") in ("1", "true", "yes")


async def _upload(request: web.Request, folder: Path) -> Path:
    """The body as a file in folder, read in pieces up to backup.MAX_UPLOAD."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f".upload-{os.urandom(6).hex()}.zip"
    size = 0
    try:
        with path.open("wb") as fh:
            async for chunk in request.content.iter_chunked(256 * 1024):
                size += len(chunk)
                if size > backup.MAX_UPLOAD:
                    raise ValueError(tr("The file is larger than {size} MB.", size=backup.MAX_UPLOAD // (1024 * 1024)))
                fh.write(chunk)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def attachment(name: str) -> str:
    """Content-Disposition for a download: the name as it is (RFC 5987) and a plain fallback for old browsers."""
    plain = re.sub(r'[^A-Za-z0-9._ -]', "_", name) or "download"
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"
