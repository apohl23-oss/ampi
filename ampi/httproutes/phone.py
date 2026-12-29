"""Phone routes: pairing a phone (ADR 0006) and its Web Push devices."""

from __future__ import annotations

import asyncio

from aiohttp import web

from .. import pairing, webpush
from ..i18n import tr
from .keys import HUB, PAIRING


# --- The phone: pairing and Web Push (ADR 0006) ------------------------------------------------
def _server_port(request: web.Request) -> int:
    """The port this AMPI listens on, as the connection of this request shows it."""
    sock = request.transport.get_extra_info("sockname") if request.transport else None
    try:
        return int(sock[1])
    except (TypeError, IndexError, ValueError):
        return 0


async def pair_info(request: web.Request) -> web.Response:
    """What the pairing dialog starts with: the address saved last, or the one `tailscale serve` gives this AMPI."""
    hub = request.app[HUB]
    server = hub.config.get("server") or {}
    saved = hub.push.phone_url
    found = "" if saved else await asyncio.to_thread(pairing.tailscale_url, _server_port(request))
    return web.json_response({"url": saved or found, "source": "saved" if saved else ("tailscale" if found else ""),
                              "sign_in": bool(server.get("access_token")), "read": bool(server.get("read_token")),
                              "qr": pairing.qr_available()})


async def pair_create(request: web.Request) -> web.Response:
    """A QR code for the phone: AMPI's address and, when AMPI asks for a sign-in, a code valid for 10 minutes."""
    hub = request.app[HUB]
    body = await request.json()
    body = body if isinstance(body, dict) else {}
    try:
        url = pairing.clean_url(body.get("url") or "")
    except ValueError:
        raise ValueError(tr("Enter the address at which the phone reaches AMPI, e.g. https://<computer>.<tailnet>.ts.net"))
    server = hub.config.get("server") or {}
    level = "read" if body.get("level") == "read" else "full"
    if level == "read" and not server.get("read_token"):
        raise ValueError(tr("Set a monitoring token first (Settings → Advanced)."))
    hub.push.set_phone_url(url)
    code = request.app[PAIRING].create(level) if server.get("access_token") else None
    target = pairing.link(url, code["code"] if code else None)
    return web.json_response({"url": url, "link": target, "qr": pairing.qr_svg(target), "level": level,
                              "code": code["code"] if code else "", "expires_in": code["expires_in"] if code else 0,
                              "https": url.startswith("https://")})


async def pair_cancel(request: web.Request) -> web.Response:
    request.app[PAIRING].cancel()
    return web.json_response({"ok": True})


async def push_info(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    reason = webpush.missing()
    return web.json_response({"available": not reason, "reason": reason,
                              "key": "" if reason else hub.push.public_key(), "devices": hub.push.devices()})


async def _push_body(request: web.Request) -> dict:
    if reason := webpush.missing():
        raise ValueError(reason)
    body = await request.json()
    return body if isinstance(body, dict) else {}


async def push_add(request: web.Request) -> web.Response:
    body = await _push_body(request)
    device = request.app[HUB].push.add(body.get("subscription"), label=str(body.get("label") or ""),
                                       events=str(body.get("events") or "important"),
                                       replaces=str(body.get("replaces") or ""))
    return web.json_response(device)


async def push_change(request: web.Request) -> web.Response:
    body = await _push_body(request)
    device = request.app[HUB].push.change(request.match_info["id"], label=body.get("label"), events=body.get("events"))
    return web.json_response(device)


async def push_remove(request: web.Request) -> web.Response:
    request.app[HUB].push.remove(request.match_info["id"])
    return web.json_response({"ok": True})


async def push_test(request: web.Request) -> web.Response:
    if reason := webpush.missing():
        raise ValueError(reason)
    ok, error = await request.app[HUB].push.test(request.match_info["id"])
    return web.json_response({"ok": ok, "error": error})


def add_pairing_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/pair", pair_info)
    r.add_post("/api/pair", pair_create)
    r.add_delete("/api/pair", pair_cancel)


def add_push_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/push", push_info)
    r.add_post("/api/push/devices", push_add)
    r.add_patch("/api/push/devices/{id}", push_change)
    r.add_delete("/api/push/devices/{id}", push_remove)
    r.add_post("/api/push/devices/{id}/test", push_test)
