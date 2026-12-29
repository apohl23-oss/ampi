"""Sign-in routes: whether and how this browser is signed in, signing in with the access token and signing out."""

from __future__ import annotations

from aiohttp import web

from .. import __version__, i18n, pairing
from ..i18n import tr
from .access import _client, _offered, _same, _session_value, _set_session, _too_many, access_level
from .keys import COOKIE, GUARD, HUB, PAIRING


async def auth_status(request: web.Request) -> web.Response:
    level = access_level(request)
    server = request.app[HUB].config.get("server") or {}
    required = bool(server.get("access_token"))
    if required and (offered := _offered(request)):
        guard = request.app[GUARD]
        if level:
            guard.valid(offered)
        else:
            guard.failed(_client(request), offered)     # it answers whether a token fits: a guess
    # Only a page token makes the page ask for a sign-in; the MCP token signs in nowhere but /mcp.
    resp = web.json_response({"required": required, "ok": bool(level), "level": level, "version": __version__,
                              "language": i18n.get_language()})
    cookie = request.cookies.get(COOKIE, "")
    for key in ("access_token", "read_token") if required and cookie else ():
        token = server.get(key) or ""
        if token and _same(cookie, _session_value(token)):
            _set_session(request, resp, token)    # the page asks on every start: a browser in use stays signed in
            break
    return resp


async def login(request: web.Request) -> web.Response:
    server = request.app[HUB].config.get("server") or {}
    body = await request.json()
    supplied = str(body.get("token") or "") if isinstance(body, dict) else ""
    if not supplied:                                # nothing to check, and no guess
        return web.json_response({"error": tr("Wrong access token")}, status=401)
    guard, client = request.app[GUARD], _client(request)
    if wait := guard.wait(client, supplied):
        return _too_many(wait)
    for level in ("access_token", "read_token"):
        token = server.get(level) or ""
        if token and _same(supplied, token):
            guard.succeeded(client)
            resp = web.json_response({"ok": True, "level": "full" if level == "access_token" else "read"})
            _set_session(request, resp, token)
            return resp
    # A pairing code from the QR code stands in for the token it was made for (ADR 0006)
    granted = request.app[PAIRING].redeem(supplied)
    token = (server.get("access_token" if granted == "full" else "read_token") or "") if granted else ""
    if token:
        guard.succeeded(client)
        resp = web.json_response({"ok": True, "level": granted, "paired": True})
        _set_session(request, resp, token)
        return resp
    guard.failed(client, supplied)
    if pairing.looks_like_code(supplied):
        return web.json_response({"error": tr("This code is wrong or has expired. Show a new QR code in AMPI's settings.")}, status=401)
    return web.json_response({"error": tr("Wrong access token")}, status=401)


async def logout(request: web.Request) -> web.Response:
    """Signs this browser out: its session cookie goes. The token itself stays valid everywhere else."""
    resp = web.json_response({"ok": True})
    resp.del_cookie(COOKIE)
    return resp


def add_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/auth", auth_status)
    r.add_post("/api/login", login)
    r.add_post("/api/logout", logout)
