"""Page routes: the start page, its manifest, icon and service worker, and the static files."""

from __future__ import annotations

from aiohttp import web

from .. import __version__, i18n
from ..config import THEME_NAMES
from .keys import HUB, WEB_DIR


async def index(request: web.Request) -> web.Response:
    """The page carries AMPI's language from the start, so a browser does not offer to translate it."""
    page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    page = page.replace('<html lang="en"', f'<html lang="{i18n.get_language()}"', 1)
    theme = (request.app[HUB].config.get("web") or {}).get("theme") or ""
    if theme in THEME_NAMES:                      # validated again: config data is not trusted here
        page = page.replace('data-theme-default=""', f'data-theme-default="{theme}"', 1)
    return web.Response(text=page, content_type="text/html", headers={"Cache-Control": "no-cache"})


async def index_file(request: web.Request) -> web.StreamResponse:
    """The page file is also reachable through the static folder, but only "/" carries AMPI's language."""
    raise web.HTTPFound("/")


async def manifest(request: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB_DIR / "manifest.webmanifest")


async def favicon(request: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB_DIR / "favicon.svg")


async def service_worker(request: web.Request) -> web.Response:
    """The service worker from the root, so its scope is the whole page; its cache carries AMPI's version."""
    script = (WEB_DIR / "sw.js").read_text(encoding="utf-8").replace("__AMPI_VERSION__", __version__)
    return web.Response(text=script, content_type="text/javascript", headers={"Cache-Control": "no-cache"})


def add_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/", index)
    r.add_get("/manifest.webmanifest", manifest)
    r.add_get("/favicon.svg", favicon)
    r.add_get("/sw.js", service_worker)
    r.add_get("/static/index.html", index_file)
    r.add_static("/static/", WEB_DIR, append_version=True)
