"""HTTP and WebSocket interface for the browser UI."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import mimetypes
import os
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlparse

from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType, web

from . import __version__, camera_advisor, costs, i18n
from . import label as spool_label
from . import mcp as mcp_server
from . import backup, metrics, openspool, pairing, plugins, screen_signin, setup_api, spool_io, webpush
from .assistant import AIError
from .config import OWN_ROUTE_SECTIONS, THEME_NAMES, normalize_printer, restore_secrets
from .cost_presets import ECB_URL
from .gcode_check import MAX_BYTES
from .hub import CheckBlocked, Hub
from .httproutes import access, ai, backups, cameras, colour, core, filament, lightshow, page, printerfiles, printers, queue, records, updates
from .httproutes.access import (_checks_token, _client, _from_funnel, _https, _internet_level, _loopback, _matches,
    _mcp_level, _offered, _origin_allowed, _public, _read_only_allowed, _same, _session_value, _set_session, _signs_in,
    _too_many, access_level, auth_middleware, error_middleware)
from .httproutes.ai import (_chatgpt_error, _json_body, _start_chatgpt_attempt, ai_models, ai_test, audio, chat,
    chat_reset, chatgpt_login_cancel, chatgpt_login_start, chatgpt_logout, chatgpt_status, pending_confirm,
    pending_reject, stt, tts_test, tts_voices, undo_setting)
from .httproutes.backups import backup_download, backup_list, backup_restore
from .httproutes.cameras import (STREAM_BOUNDARY, camera_check, camera_reference, image, printer_snapshot,
    printer_stream, vision_frame, vision_test)
from .httproutes.core import _flag, _upload, attachment
from .httproutes.filament import (_library, catalog_search, materials, read_spool_label, spool_archive, spool_create,
    spool_openspool_payload, spool_openspool_read, spool_question, spool_update, spool_weigh, spools_export,
    spools_import, spools_list)
from .httproutes.keys import (ACTIONS, COOKIE, FUNNEL_HEADER, GUARD, HUB, LEVEL, NETWORK, PAIRING,
                              PUBLIC_PATHS, PUBLIC_PREFIXES, READ_ONLY_DENIED, READ_ONLY_DENIED_ENDS,
                              READ_ONLY_PUSH, SAFE_METHODS, SCREEN_SIGNIN, SECURITY_HEADERS, SESSION_DAYS,
                              WEB_DIR, _REFUSED_ORIGINS)
from .httproutes.lightshow import (lightshow_music, lightshow_music_delete, lightshow_music_upload, lightshow_settings,
    lightshow_start, lightshow_stop)
from .httproutes.page import favicon, index, index_file, manifest, service_worker
from .httproutes.printerfiles import (gcode_analyze, gcode_review, printer_calibrations, printer_file_analyze,
    printer_files, printer_macros, printer_report, printer_slots, printer_thumbnail, storage_delete, storage_download,
    storage_list, storage_settings)
from .httproutes.printers import (emergency_stop, job_report, plate_clear, preheat_plan, printer_action, printer_lock,
    printer_send)
from .httproutes.queue import _entry_id, queue_add, queue_delete, queue_list, queue_move, queue_retry
from .httproutes.records import events, maintenance, maintenance_items, maintenance_reset, stats
from .httproutes.updates import update_apply, update_check, update_status
from .i18n import tr
from .materials import DEFAULT_HOLD_MIN, DEFAULT_MATERIALS
from .model import ACTIVE
from .preheat import make_plan, preheat_unavailable
from .printers import PrinterError
from .printers.probe import check_connection
from .spoolman_db import ATTRIBUTION, CatalogError
from .spools import SIZES, TYPICAL_TARE
from .token_guard import TokenGuard
from .storage import write_json
from .voice import VoiceError, list_voices, synthesize, transcribe

log = logging.getLogger(__name__)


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


async def websocket(request: web.Request) -> web.WebSocketResponse:
    hub = request.app[HUB]
    if not _origin_allowed(request):
        return web.json_response({"error": "Origin not allowed"}, status=403)
    level = request.get(LEVEL, "read")       # a monitoring token gets no chat, no pending actions, no spool questions
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    hub.clients[ws] = level
    try:
        await ws.send_json(hub.hello(level))
        async for msg in ws:
            if msg.type == WSMsgType.TEXT and msg.data == "ping":
                await ws.send_str("pong")
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        hub.clients.pop(ws, None)
    return ws


async def get_state(request: web.Request) -> web.Response:
    return web.json_response([s.to_dict() for s in request.app[HUB].states.values()])


def config_answer(hub, full_revision: bool = False) -> dict:
    """The settings as the page gets them: secrets masked, plus the revision it sends back when it saves.
    The local ``ampi config`` CLI additionally gets ``_revision_full`` (own-route sections included),
    so its save of such a section can be refused as stale; browsers never see or send it."""
    answer = {**hub.config.public(), "_revision": hub.config.revision}
    if full_revision:
        answer["_revision_full"] = hub.config.revision_full
    return answer


async def get_config(request: web.Request) -> web.Response:
    cli = request.headers.get("X-AMPI-Config-CLI") == "1"
    return web.json_response(config_answer(request.app[HUB], full_revision=cli))


async def get_plugins(request: web.Request) -> web.Response:
    return web.json_response(request.app[HUB].plugins_overview())


async def put_plugin(request: web.Request) -> web.Response:
    try:
        data = await request.json()
    except ValueError:
        raise ValueError(tr("Invalid plugin setting")) from None
    # {"enabled": bool} and/or {"runtime": "process" | "inprocess"}
    if (not isinstance(data, dict) or not data or not set(data) <= {"enabled", "runtime"}
            or ("enabled" in data and not isinstance(data["enabled"], bool))
            or ("runtime" in data and data["runtime"] not in plugins.RUNTIMES)):
        raise ValueError(tr("Invalid plugin setting"))
    return web.json_response(await request.app[HUB].set_plugin(
        request.match_info["id"], enabled=data.get("enabled"), runtime=data.get("runtime")))


async def rescan_plugins(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].rescan_plugins())


async def put_config(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    data = await request.json()
    if not isinstance(data, dict):
        raise ValueError(tr("Invalid configuration"))
    revision = data.pop("_revision", None)          # a script that sends none saves as before
    revision_full = data.pop("_revision_full", None)
    # Storage and building blocks change only through their own routes -- except for a local `ampi config`
    # save (full access, ``X-AMPI-Config-CLI`` header), which must be able to set e.g. ``setup.done``.
    # Browsers never send that header, and a foreign page cannot add a custom header without a CORS
    # preflight the origin check above already refuses.
    config_cli = request.headers.get("X-AMPI-Config-CLI") == "1" and request.get(LEVEL) == "full"
    stale = (revision is not None and revision != hub.config.revision) or \
        (config_cli and revision_full is not None and revision_full != hub.config.revision_full)
    if stale:
        return web.json_response({"error": tr(
            "The settings were changed elsewhere in the meantime (another browser, a voice command or a script). "
            "Load them again before saving, so nothing is overwritten."), "code": "config_changed"}, status=409)
    if not config_cli:                  # storage and building blocks change only through their own routes
        for section in OWN_ROUTE_SECTIONS:
            data.pop(section, None)
    # The thermal risk is never accepted through general settings (ADR 0007), not even by a local `ampi config`
    # save: such a save keeps the value already saved, so only a user Start/Resume confirmation (Hub.perform) can
    # change it.
    for printer in data.get("printers") or []:
        if isinstance(printer, dict):
            saved = hub.config.printer(str(printer.get("id") or "")) or {}
            printer["thermal_risk_accepted"] = bool(saved.get("thermal_risk_accepted", False))
    server = data.get("server") if isinstance(data.get("server"), dict) else None
    if server is not None:
        token, read = server.get("access_token", ""), server.get("read_token", "")
        if request.app[NETWORK] and not token:
            raise ValueError(tr("AMPI is reachable on the network, so it needs an access token."))
        if read and token and read == token and read != "********":
            raise ValueError(tr("The monitoring token must differ from the access token."))
    hub.config.update(data)
    i18n.set_language(hub.config.get("general", "language"))
    hub.assistant.reset()
    await hub.reload_printers()
    await hub.broadcast({"type": "client", "client": hub.client_config()})
    asyncio.get_running_loop().create_task(hub.probe_ai())     # AI switched on or off: check it answers
    return web.json_response(config_answer(hub, full_revision=config_cli))


async def try_printer(request: web.Request) -> web.Response:
    """Tries a printer entry as it stands in the settings form, before it is saved. Masked secrets ("********")
    come from the saved entry with the same id, so an unchanged access code need not be typed again."""
    hub = request.app[HUB]
    data = await request.json()
    if not isinstance(data, dict):
        raise ValueError(tr("Invalid configuration"))
    saved = hub.config.printer(str(data.get("id") or "")) or {}
    cfg = normalize_printer(restore_secrets(data, saved), set())
    return web.json_response(await check_connection(cfg))


async def set_language(request: web.Request) -> web.Response:
    """Switches the server language: {"language": "de" | "en" | "auto"}."""
    data = await request.json()
    setting = str(data.get("language", "")).strip().lower() if isinstance(data, dict) else ""
    if setting not in (*i18n.SUPPORTED, "auto"):
        raise ValueError(tr("Unknown language: {language}", language=setting))
    return web.json_response(await request.app[HUB].set_language(setting))


async def catalog_update(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    try:
        async with ClientSession(headers={"User-Agent": f"AMPI/{__version__}"}) as session:
            count = await hub.catalog.update(session)
    except CatalogError as exc:
        raise PrinterError(tr("The filament catalogue could not be loaded: {error}", error=exc)) from exc
    return web.json_response({"ok": True, "count": count})


async def costs_info(request: web.Request) -> web.Response:
    return web.json_response(request.app[HUB].cost_info())


async def costs_demo(request: web.Request) -> web.Response:
    """The demo prices of a currency (?currency=USD), for the settings page to load; nothing is saved."""
    return web.json_response(costs.demo_settings(request.query.get("currency", "EUR")))


async def costs_rates(request: web.Request) -> web.Response:
    """Today's euro reference rates of the European Central Bank, only when the user asks; nothing is saved."""
    try:
        async with ClientSession(headers={"User-Agent": f"AMPI/{__version__}"},
                                 timeout=ClientTimeout(total=20)) as session:
            async with session.get(ECB_URL) as resp:
                resp.raise_for_status()
                text = await resp.text()
    except (ClientError, asyncio.TimeoutError) as exc:
        raise PrinterError(tr("The exchange rates could not be loaded: {error}", error=str(exc) or type(exc).__name__)) \
            from exc
    return web.json_response(costs.parse_ecb(text))


async def costs_estimate(request: web.Request) -> web.Response:
    """Print costs of a checked report again, with another quantity, currency or markup ({report, quantity,
    currency, overrides})."""
    data = await request.json()
    report = data.get("report") if isinstance(data, dict) else None
    if not isinstance(report, dict) or not isinstance(report.get("tools") or [], list):
        raise ValueError(tr("A check report is expected."))
    currency = data.get("currency")
    return web.json_response(request.app[HUB].cost_estimate(
        report, data.get("quantity", 1), currency if isinstance(currency, str) else None, data.get("overrides")))


async def metrics_endpoint(request: web.Request) -> web.Response:
    return web.Response(text=metrics.render(request.app[HUB]), content_type="text/plain",
                        headers={"X-Content-Type-Version": "0.0.4"})


async def mcp_endpoint(request: web.Request) -> web.Response:
    """MCP over Streamable HTTP: one JSON-RPC message per POST, answered as plain JSON (no SSE stream)."""
    if request.method != "POST":
        return web.Response(status=405, headers={"Allow": "POST"})
    if not _origin_allowed(request):
        return web.json_response({"jsonrpc": "2.0", "id": None,
                                  "error": {"code": -32600, "message": "Origin not allowed"}}, status=403)
    try:
        message = await request.json()
    except ValueError:
        return web.json_response({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                                 status=400)
    # The level auth_middleware worked out, never a second time with other rules: through Tailscale Funnel a
    # monitoring token stays a monitoring token even when no access token is set.
    status, body = await mcp_server.handle(request.app[HUB], message, request.get(LEVEL, ""),
                                           request.headers.get("MCP-Protocol-Version", ""))
    return web.json_response(body, status=status) if body is not None else web.Response(status=status)


async def webhook_test(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    hook = next((w for w in hub.config.get("webhooks") or [] if w["id"] == request.match_info["id"]), None)
    if hook is None:
        raise ValueError(tr("Unknown webhook – save the settings first."))
    record = {"printer_id": "", "printer_name": "AMPI", "kind": "test", "severity": "info",
              "text": tr("Test message from AMPI"), "action": "none"}
    ok = await hub.webhooks.send(hook, record)
    status = hub.webhooks.status.get(hook["id"]) or {}
    return web.json_response({"ok": ok, "error": status.get("error", "")})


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


# --- Signing in a screen (ADR 0008) --------------------------------------------------------------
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
    from . import discovery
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


def create_app(hub: Hub, network: bool = False) -> web.Application:
    app = web.Application(middlewares=[error_middleware, auth_middleware], client_max_size=MAX_BYTES + 1024 * 1024)
    app[HUB] = hub
    app[NETWORK] = network
    app[GUARD] = TokenGuard()
    app[PAIRING] = pairing.Pairing()
    app[SCREEN_SIGNIN] = screen_signin.ScreenSignIn()
    # With X-Content-Type-Options: nosniff a browser runs app.js only if it comes as JavaScript; aiohttp before 3.10
    # took the type from the Windows registry, where other programs sometimes enter text/plain for .js
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    r = app.router
    page.add_routes(app)
    r.add_get("/ws", websocket)
    r.add_get("/api/auth", auth_status)
    r.add_post("/api/login", login)
    r.add_post("/api/logout", logout)
    r.add_get("/api/state", get_state)
    r.add_get("/api/config", get_config)
    r.add_put("/api/config", put_config)
    r.add_get("/api/plugins", get_plugins)
    r.add_put("/api/plugins/{id}", put_plugin)
    r.add_post("/api/plugins/rescan", rescan_plugins)
    r.add_post("/api/language", set_language)
    r.add_post("/api/printer-test", try_printer)
    printers.add_control_routes(app)
    lightshow.add_routes(app)
    printers.add_job_routes(app)
    queue.add_printer_routes(app)
    printers.add_plate_routes(app)
    queue.add_queue_routes(app)
    printers.add_preheat_routes(app)
    filament.add_library_routes(app)
    colour.add_routes(app)
    filament.add_tag_routes(app)
    backups.add_routes(app)
    updates.add_routes(app)
    filament.add_spool_routes(app)
    r.add_post("/api/catalog/update", catalog_update)
    printerfiles.add_file_routes(app)
    cameras.add_stream_routes(app)
    printerfiles.add_report_routes(app)
    ai.add_routes(app)
    records.add_routes(app)
    printerfiles.add_gcode_routes(app)
    r.add_get("/api/costs", costs_info)
    r.add_get("/api/costs/demo", costs_demo)
    r.add_post("/api/costs/rates", costs_rates)
    r.add_post("/api/costs/estimate", costs_estimate)
    cameras.add_image_routes(app)
    r.add_get("/metrics", metrics_endpoint)
    r.add_route("*", "/mcp", mcp_endpoint)
    cameras.add_vision_routes(app)
    r.add_post("/api/webhooks/{id}/test", webhook_test)
    r.add_get("/api/pair", pair_info)
    r.add_post("/api/pair", pair_create)
    r.add_delete("/api/pair", pair_cancel)
    r.add_post("/api/signin-request", signin_request_create)
    r.add_post("/api/signin-request/poll", signin_request_poll)
    r.add_post("/api/signin-request/cancel", signin_request_cancel)
    r.add_get("/api/signin-requests", signin_requests_list)
    r.add_post("/api/signin-requests/approve", signin_request_approve)
    r.add_post("/api/signin-requests/deny", signin_request_deny)
    r.add_get("/api/push", push_info)
    r.add_post("/api/push/devices", push_add)
    r.add_patch("/api/push/devices/{id}", push_change)
    r.add_delete("/api/push/devices/{id}", push_remove)
    r.add_post("/api/push/devices/{id}/test", push_test)
    setup_api.add_routes(app, HUB)

    async def on_startup(app: web.Application) -> None:
        await app[HUB].start()

    async def on_cleanup(app: web.Application) -> None:
        await app[HUB].stop()

    async def on_shutdown(app: web.Application) -> None:
        # Long-lived stream handlers would otherwise hold the stop: end every feed, so each stream returns
        await app[HUB].cameras.stop()

    async def response_headers(request: web.Request, response: web.StreamResponse) -> None:
        # Otherwise the browser keeps a stale app.js from its cache after an update
        if request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    app.on_cleanup.append(on_cleanup)
    app.on_response_prepare.append(response_headers)
    return app
