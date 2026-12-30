"""The extension routes (ADR 0011): one dispatcher below /api/ext/{key}/ and one file server below /ext/{key}/.

aiohttp freezes an application's routes at start, so these two handlers are registered once and dispatch to
whichever extensions run now. The existing middlewares stay in front (sign-in, the origin check for writes,
the error JSON); this module adds the extension rules: a route needs full access unless it declares itself
read-only, files need full access, and a stopped extension answers a JSON 404.
"""

from __future__ import annotations

import inspect

from aiohttp import web

from ..i18n import tr
from .access import access_level
from .keys import HUB, SECURITY_HEADERS

def _error(text: str, status: int) -> web.Response:
    return web.json_response({"error": text}, status=status)


def _running(request: web.Request, key: str):
    hub = request.app[HUB]
    host = getattr(hub, "extensions", None)
    return host.get(key) if host is not None else None


async def extension_dispatch(request: web.Request) -> web.StreamResponse:
    """Every method below /api/ext/{key}/{tail:.*}: 404 JSON for an extension that is not running or a tail
    no route matches, 405 JSON for a wrong method (HEAD reaches a GET route only where HEAD is declared),
    204 for OPTIONS without CORS headers, 403 JSON unless full access or a read-only route with read access.
    A monitoring (read) request gets 404 for everything but a declared read-only route, so it cannot tell
    a running extension, a stopped one and a nonexistent one apart (ADR 0011: monitoring pages never
    learn that an extension runs)."""
    key = request.match_info.get("key", "")
    level = access_level(request)
    record = _running(request, key)
    if record is None:
        # the same body as "no such route": a monitoring request must not learn running from stopped
        text = tr("This extension has no such route.") if level == "read" else tr("This extension is not running.")
        return _error(text, 404)
    tail = request.match_info.get("tail", "")        # aiohttp already URL-decodes match values once
    path = "/" + tail
    matched = []                                       # (route, params) whose pattern matches, any method
    for route, pattern in record.routes:
        match = pattern.fullmatch(path)
        if match is not None:
            matched.append((route, dict(match.groupdict())))
    if not matched:
        return _error(tr("This extension has no such route."), 404)
    if request.method == "OPTIONS":
        return web.Response(status=204)
    found = next(((route, params) for route, params in matched
                  if route.method.upper() == request.method), None)
    if found is None:
        if level == "read":
            return _error(tr("This extension has no such route."), 404)
        return _error(tr("This extension does not have this route for this method."), 405)
    route, params = found
    if level == "read" and not route.read_only:
        return _error(tr("This extension has no such route."), 404)   # indistinguishable from absent
    if level != "full" and not (route.read_only and level == "read"):
        return _error(tr("This access token only allows monitoring."), 403)
    answer = route.handler(request, **params)
    if inspect.isawaitable(answer):
        answer = await answer
    if isinstance(answer, web.StreamResponse):
        return answer
    if isinstance(answer, dict):
        return web.json_response(answer)
    if answer is None:
        return web.Response(status=204)
    if isinstance(answer, (str, bytes)):
        return web.Response(body=answer)
    return web.json_response(answer)


def _plain(name: str) -> bool:
    """A plain file name: no path separators, no backslash, not '.' or '..'."""
    return bool(name) and name not in (".", "..") and "/" not in name and "\\" not in name and "\x00" not in name


async def extension_file(request: web.Request) -> web.StreamResponse:
    """GET /ext/{key}/{name}: only a plain name the running extension's page() lists, from its web/ folder,
    resolved inside it, no symlinks or non-regular files, JavaScript or CSS, full access only."""
    if access_level(request) != "full":      # before any lookup: a monitoring token learns nothing here
        return _error(tr("This access token only allows monitoring."), 403)
    key = request.match_info.get("key", "")
    record = _running(request, key)
    if record is None or record.page is None:
        return _error(tr("This extension is not running."), 404)
    name = request.match_info.get("name", "")         # decoded once by aiohttp, like the dispatch tail
    listed = {*record.page.scripts, *record.page.styles}
    if not _plain(name) or name not in listed or record.web_dir is None:
        return _error(tr("This extension has no such file."), 404)
    content_type = "text/javascript" if name.endswith(".js") else "text/css" if name.endswith(".css") else ""
    if not content_type:
        return _error(tr("This extension has no such file."), 404)
    base = record.web_dir
    candidate = base / name
    if candidate.is_symlink() or not candidate.is_file():
        return _error(tr("This extension has no such file."), 404)
    resolved = candidate.resolve()
    if resolved.parent != base.resolve() or not resolved.is_file():
        return _error(tr("This extension has no such file."), 404)
    body = resolved.read_bytes()
    return web.Response(body=body, content_type=content_type,
                        headers={"Cache-Control": "no-cache", **SECURITY_HEADERS})


def add_routes(app: web.Application) -> None:
    """The two extension handlers, registered once; dispatch follows the extensions running now."""
    app.router.add_route("*", "/api/ext/{key}/{tail:.*}", extension_dispatch)
    app.router.add_route("*", "/api/ext/{key}", extension_dispatch)     # no trailing slash: same JSON answers
    app.router.add_get("/ext/{key}/{name}", extension_file)
