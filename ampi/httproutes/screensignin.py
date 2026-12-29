"""Screen sign-in routes (ADR 0008): a screen asks to be signed in, a signed-in device approves or denies it."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

from aiohttp import web

from .. import pairing
from ..i18n import tr
from .access import _client, _https, _set_session, _too_many
from .keys import GUARD, HUB, LEVEL, SCREEN_SIGNIN


def _own_signin_host(request: web.Request, hostname: str) -> bool:
    """Whether ``hostname`` is an address of this AMPI: the host the request came in on (behind a reverse proxy the
    only address that works, and in no list of local addresses), a loopback name or address, or one of this
    computer's own addresses. This keeps AMPI from drawing QR codes for other sites. It is no security boundary:
    the Host header comes from the very screen that shows the QR, and a hostile screen can draw any QR code anyway.
    The defence is the approval page (ADR 0008, threat model)."""
    host = str(hostname or "").rstrip(".").lower()
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        if ipaddress.ip_address(host).is_loopback:
            return True
    except ValueError:
        pass
    own: set[str] = set()
    try:
        parsed = urlparse(f"//{request.host or ''}")
        if parsed.hostname:
            own.add(parsed.hostname.rstrip(".").lower())
    except ValueError:
        pass
    sock = request.transport.get_extra_info("sockname") if request.transport else None
    if sock:
        own.add(str(sock[0]).strip("[]").rstrip(".").lower())
    from .. import discovery
    own.update(str(address).rstrip(".").lower() for address in discovery.local_addresses())
    return host in own


def _full_only(request: web.Request) -> web.Response | None:
    """Approving a screen hands out a sign-in: only full access may do it (the middleware also refuses read)."""
    if request.get(LEVEL, "") != "full":
        return web.json_response({"error": tr("Only full access can sign in a screen.")}, status=403)
    return None


async def signin_request_create(request: web.Request) -> web.Response:
    """The unsigned screen asks for a sign-in: a long id for itself, a short code + QR for the approver."""
    hub = request.app[HUB]
    server = hub.config.get("server") or {}
    if not server.get("access_token"):
        return web.json_response({"error": tr(
            "AMPI has no access token, so a screen cannot sign in from another device.")}, status=404)
    body = await request.json()
    body = body if isinstance(body, dict) else {}
    raw_url = body.get("url") or f"{'https' if _https(request) else 'http'}://{request.host}"
    try:
        url = pairing.clean_url(raw_url)
    except ValueError:
        raise ValueError(tr("Enter the address at which the phone reaches AMPI, e.g. "
                            "https://<computer>.<tailnet>.ts.net")) from None
    if body.get("url") and not _own_signin_host(request, urlparse(url).hostname or ""):
        raise ValueError(tr("The sign-in link must point to this AMPI, not to another address."))
    try:
        made = request.app[SCREEN_SIGNIN].create(_client(request))
    except ValueError:
        return web.json_response({"error": tr("Too many sign-in requests. Try again later.")}, status=409)
    link = pairing.link(url, made["code"], "signin")
    return web.json_response({"id": made["id"], "code": made["code"], "expires_in": made["expires_in"],
                              "link": link, "qr": pairing.qr_svg(link)})


async def signin_request_poll(request: web.Request) -> web.Response:
    """The screen waits; once approved, the session cookie is set like after a login and the request is gone."""
    body = await request.json()
    request_id = str(body.get("id") or "") if isinstance(body, dict) else ""
    found, _consumed = request.app[SCREEN_SIGNIN].poll(request_id)
    if found is None:
        return web.json_response({"status": "expired"})
    if found.state == "pending":
        return web.json_response({"status": "pending"})
    if found.state == "denied":
        return web.json_response({"status": "denied"})
    server = request.app[HUB].config.get("server") or {}
    token = (server.get("access_token") if found.level == "full" else server.get("read_token")) or ""
    if not token:
        return web.json_response({"status": "expired"})
    resp = web.json_response({"status": "approved", "level": found.level})
    _set_session(request, resp, token)
    return resp


async def signin_request_cancel(request: web.Request) -> web.Response:
    body = await request.json()
    request.app[SCREEN_SIGNIN].cancel(str(body.get("id") or "") if isinstance(body, dict) else "")
    return web.json_response({"ok": True})


async def signin_requests_list(request: web.Request) -> web.Response:
    if denied := _full_only(request):
        return denied
    server = request.app[HUB].config.get("server") or {}
    return web.json_response({"requests": request.app[SCREEN_SIGNIN].pending(),
                              "read": bool(server.get("read_token"))})


async def signin_request_approve(request: web.Request) -> web.Response:
    if denied := _full_only(request):
        return denied
    hub = request.app[HUB]
    body = await request.json()
    body = body if isinstance(body, dict) else {}
    code = pairing.normalize(str(body.get("code") or ""))
    guard, client = request.app[GUARD], _client(request)
    if wait := guard.wait(client, code):
        return _too_many(wait)
    level = body.get("level")
    if level not in pairing.LEVELS:
        raise ValueError(tr("Unknown access level: {level}", level=level))
    if level == "read" and not (hub.config.get("server") or {}).get("read_token"):
        raise ValueError(tr("Set a monitoring token first (Settings → Advanced)."))
    store = request.app[SCREEN_SIGNIN]
    found = store.find_by_code(code)
    if found is None:
        guard.failed(client, code)
        return web.json_response({"error": tr("This code is wrong or has expired.")}, status=401)
    if store.approve(code, level) is None:
        guard.failed(client, code)
        return web.json_response({"error": tr("This sign-in request is no longer valid.")}, status=401)
    guard.succeeded(client)
    return web.json_response({"ok": True, "level": level, "client": found.client})


async def signin_request_deny(request: web.Request) -> web.Response:
    if denied := _full_only(request):
        return denied
    body = await request.json()
    body = body if isinstance(body, dict) else {}
    code = pairing.normalize(str(body.get("code") or ""))
    guard, client = request.app[GUARD], _client(request)
    if wait := guard.wait(client, code):
        return _too_many(wait)
    store = request.app[SCREEN_SIGNIN]
    found = store.find_by_code(code)
    if found is None:
        guard.failed(client, code)
        return web.json_response({"error": tr("This code is wrong or has expired.")}, status=401)
    if not store.deny(code):
        guard.failed(client, code)
        return web.json_response({"error": tr("This sign-in request is no longer valid.")}, status=401)
    guard.succeeded(client)
    return web.json_response({"ok": True})


def add_routes(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/signin-request", signin_request_create)
    r.add_post("/api/signin-request/poll", signin_request_poll)
    r.add_post("/api/signin-request/cancel", signin_request_cancel)
    r.add_get("/api/signin-requests", signin_requests_list)
    r.add_post("/api/signin-requests/approve", signin_request_approve)
    r.add_post("/api/signin-requests/deny", signin_request_deny)
