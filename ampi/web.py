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
from . import colorimetry
from . import label as spool_label
from . import mcp as mcp_server
from . import backup, metrics, openspool, pairing, plugins, screen_signin, setup_api, spool_io, webpush
from .assistant import AIError
from .config import OWN_ROUTE_SECTIONS, THEME_NAMES, normalize_printer, restore_secrets
from .cost_presets import ECB_URL
from .gcode_check import MAX_BYTES
from .hub import CheckBlocked, Hub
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
WEB_DIR = Path(__file__).resolve().parent / "web"
COOKIE = "ampi_session"
PUBLIC_PATHS = {"/", "/api/login", "/api/logout", "/api/auth", "/manifest.webmanifest", "/favicon.svg", "/sw.js",
                "/api/signin-request", "/api/signin-request/poll", "/api/signin-request/cancel"}
PUBLIC_PREFIXES = ("/static/", "/vision/frame/")   # frames: random one-time addresses for the Obico ML API
SESSION_DAYS = 30          # a browser stays signed in this long after its last visit; the page renews it on start
# Sent with every answer. No foreign page may show AMPI in a frame and trick clicks on it, links to other sites do not
# tell them AMPI's address, and a file is only ever run as the type it is served as.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Content-Security-Policy": "frame-ancestors 'self'",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(self), microphone=(self), geolocation=(), payment=(), usb=()",
}
ACTIONS = ("pause", "resume", "cancel", "heaters_off", "set_temperature", "set_fan", "start_print",
           "reconnect", "disconnect", "emergency_stop", "jog", "home", "extrude", "set_speed", "set_light", "preheat", "set_z_offset",
           "set_auto_off", "set_slot", "skip_objects", "firmware_restart", "calibrate", "apply_calibration",
           "answer_prompt", "run_macro")   # of the device-panel actions the AI only gets the light (at once) and homing (to confirm)

HUB = web.AppKey("hub", Hub)
NETWORK = web.AppKey("network", bool)          # listening on the network, not only on this computer
GUARD = web.AppKey("token_guard", TokenGuard)  # slows down guessing a token
PAIRING = web.AppKey("pairing", pairing.Pairing)   # the code a phone signs in with (ADR 0006)
SCREEN_SIGNIN = web.AppKey("screen_signin", screen_signin.ScreenSignIn)   # signing in a screen (ADR 0008)
# GET requests a monitoring token must not make: the config holds keys, the account list shows e-mail addresses
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")   # what a web page may send to any server, and only reads
READ_ONLY_DENIED = {"/api/config", "/api/tts/voices", "/api/ai/chatgpt",
                    "/api/spools/export",     # the whole library with prices and notes: no monitoring download
                    "/api/backup", "/api/backups",     # all data of this AMPI, and what is kept of it
                    "/api/setup/check", "/api/setup/jobs",     # the setup assistant: for whoever sets AMPI up
                    "/api/cameras/local",     # the cameras on AMPI's computer: for whoever sets up a printer
                    "/api/pair",             # pairing a phone hands out sign-ins: full access only
                    "/api/signin-requests", "/api/signin-requests/approve", "/api/signin-requests/deny"}
READ_ONLY_DENIED_ENDS = ("/storage/download",)  # … nor these: the files on the printers stay with full access
# A phone signed in for monitoring may still get notifications: it manages its own push subscription (ADR 0006)
READ_ONLY_PUSH = "/api/push/devices"
# Tailscale Funnel sets this on every request that comes through it and removes client copies of it
# (tailscale ipn/ipnlocal/serve.go, addTailscaleIdentityHeaders), so it marks an internet request.
FUNNEL_HEADER = "Tailscale-Funnel-Request"
# The access level auth_middleware worked out for a request, once: "full", "read" or "" (handlers read only this)
LEVEL = web.RequestKey("ampi_level", str) if hasattr(web, "RequestKey") else "ampi_level"   # aiohttp < 3.12: a str
_REFUSED_ORIGINS: set[str] = set()     # foreign web pages already named in the log


def _session_value(token: str) -> str:
    return hashlib.sha256(f"ampi:{token}".encode()).hexdigest()


def _matches(request: web.Request, token: str) -> bool:
    cookie = request.cookies.get(COOKIE, "")
    if cookie and _same(cookie, _session_value(token)):
        return True
    header = request.headers.get("Authorization", "")
    return header.startswith("Bearer ") and _same(header[7:], token)


def _same(supplied: str, expected: str) -> bool:
    """Constant-time comparison; compare_digest refuses strings with characters beyond ASCII, so compare bytes."""
    return hmac.compare_digest(supplied.encode(), expected.encode())


def _client(request: web.Request) -> str:
    """Who is asking, for the token guard: the client's address; behind a proxy on this computer (tailscale serve, a
    reverse proxy) the address that proxy added last to X-Forwarded-For, as only that entry comes from the proxy. A
    proxy that sets none makes all its clients one; a program on this computer could name any address here, but it
    can read the configuration anyway."""
    remote = request.remote or ""
    if _loopback(remote):
        forwarded = request.headers.getall("X-Forwarded-For", ())
        last = forwarded[-1].split(",")[-1].strip() if forwarded else ""
        if last:
            return last
    return remote


def _loopback(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback     # ::ffff:127.0.0.1 too


def _public(request: web.Request) -> bool:
    return request.path in PUBLIC_PATHS or request.path.startswith(PUBLIC_PREFIXES)


def _offered(request: web.Request) -> str:
    """The credentials a request brings – its session cookie and its Authorization header – as one string."""
    cookie, header = request.cookies.get(COOKIE, ""), request.headers.get("Authorization", "")
    return f"{cookie}\n{header}" if cookie or header else ""


def _checks_token(request: web.Request) -> bool:
    """The paths whose answer depends on the token a request brings (the page, its files and the sign-in form do not;
    the sign-in form checks its own token)."""
    return request.path == "/api/auth" or not _public(request)


def _signs_in(request: web.Request) -> bool:
    """Whether a token has to match here; without an access token everything local is open, and then any
    credential "passes" – it must not be remembered as a right one."""
    return bool((request.app[HUB].config.get("server") or {}).get("access_token"))


def _too_many(wait: float) -> web.Response:
    seconds = max(1, math.ceil(wait))
    return web.json_response({"error": tr("Too many wrong access tokens. Try again in {seconds} s.", seconds=seconds)},
                             status=429, headers={"Retry-After": str(seconds)})


def _https(request: web.Request) -> bool:
    """Whether the page runs on HTTPS. Behind tailscale serve or a reverse proxy AMPI itself only sees HTTP, but the
    browser names the page in Origin (sign-in) or Referer (page start), and proxies set X-Forwarded-Proto."""
    headers = request.headers
    return (request.secure or headers.get("X-Forwarded-Proto", "").lower() == "https"
            or headers.get("Origin", "").startswith("https://") or headers.get("Referer", "").startswith("https://"))


def _set_session(request: web.Request, response: web.StreamResponse, token: str) -> None:
    response.set_cookie(COOKIE, _session_value(token), max_age=SESSION_DAYS * 86400, httponly=True,
                        samesite="Strict", secure=_https(request))


def _from_funnel(request: web.Request) -> bool:
    """Tailscale Funnel marks every request it forwards from the internet; it deletes client copies of the header."""
    return FUNNEL_HEADER in request.headers


def access_level(request: web.Request) -> str:
    """ "full", "read" (monitoring token) or "" (not signed in). Without an access token everything is open."""
    server = request.app[HUB].config.get("server") or {}
    full, read = server.get("access_token") or "", server.get("read_token") or ""
    if not full or _matches(request, full):
        return "full"
    return "read" if read and _matches(request, read) else ""


def _mcp_level(request: web.Request) -> str:
    """The access level at /mcp: the MCP token (server.mcp_token, for AI clients) counts like the access token there.
    It is no sign-in anywhere else, so it lives here and not in access_level()."""
    level = access_level(request)
    if level:
        return level
    token = (request.app[HUB].config.get("server") or {}).get("mcp_token") or ""
    return "full" if token and _matches(request, token) else ""


def _internet_level(request: web.Request) -> str:
    """The access level of a request from the internet (Funnel): a token must really match. "No access token means
    open" holds only inside the tailnet, so an empty token never counts here."""
    server = request.app[HUB].config.get("server") or {}
    full, read, mcp = (server.get(key) or "" for key in ("access_token", "read_token", "mcp_token"))
    if (full and _matches(request, full)) or (mcp and _matches(request, mcp)):
        return "full"
    return "read" if read and _matches(request, read) else ""


def _origin_allowed(request: web.Request) -> bool:
    """A browser names the page that opens a connection in Origin. A foreign web page must not use the browser of
    someone who has AMPI open to reach it (its WebSocket and /mcp): only AMPI's own address counts, as the browser
    asked for it (Host), as a reverse proxy passed it on (X-Forwarded-Host, which a page cannot set) or as listed in
    server.allowed_origins. A request without Origin does not come from a web page."""
    origin = request.headers.get("Origin")
    if not origin:
        return True
    netloc = urlparse(origin).netloc.lower()
    forwarded = (h for value in request.headers.getall("X-Forwarded-Host", ()) for h in value.split(","))
    hosts = {request.host.lower(), *(h.strip().lower() for h in forwarded)}
    extra = (request.app[HUB].config.get("server") or {}).get("allowed_origins") or []
    if isinstance(extra, list):
        hosts.update((urlparse(str(o)).netloc or str(o).strip()).lower() for o in extra)
    if netloc and netloc in hosts:
        return True
    if origin not in _REFUSED_ORIGINS and len(_REFUSED_ORIGINS) < 50:     # once per page, a loop cannot flood the log
        _REFUSED_ORIGINS.add(origin)
        log.warning("Refused a connection to %s from the web page %s; if AMPI runs behind a reverse proxy, add that "
                    "address to server.allowed_origins", request.path, origin[:100])
    return False


def _read_only_allowed(request: web.Request) -> bool:
    if request.path == "/mcp":          # the MCP server itself only offers read tools to a monitoring token
        return True
    if request.path == READ_ONLY_PUSH or request.path.startswith(READ_ONLY_PUSH + "/"):
        return True
    return (request.method in ("GET", "HEAD") and request.path not in READ_ONLY_DENIED
            and not request.path.endswith(READ_ONLY_DENIED_ENDS))


@web.middleware
async def auth_middleware(request: web.Request, handler):
    # A foreign web page in the same browser must not change anything here: without an access token everything local
    # is open, and a plain form or fetch() from another site would heat a printer. Reading stays as it was (a foreign
    # page cannot read the answers), and /mcp answers in JSON-RPC itself.
    if request.method not in SAFE_METHODS and request.path != "/mcp" and not _origin_allowed(request):
        return web.json_response({"error": "Origin not allowed"}, status=403)
    # An internet request (Tailscale Funnel) reaches the MCP server and nothing else: the page, the API and the
    # camera stay in the tailnet. The header can only take rights away, so a client faking it gains nothing.
    funnel = _from_funnel(request)
    if funnel and request.path != "/mcp":
        return web.Response(status=404)
    guard, client = request.app[GUARD], _client(request)
    offered = _offered(request) if _checks_token(request) else ""
    if offered and (wait := guard.wait(client, offered)):
        return _too_many(wait)            # checked before the token, so waiting cannot be skipped by guessing on
    if funnel:
        server = request.app[HUB].config.get("server") or {}
        if not (server.get("access_token") or server.get("mcp_token")):
            return web.json_response({"error": tr(
                "AMPI has no access token. Set one before you make the MCP server reachable from the internet.")},
                status=403)
        level = _internet_level(request)    # access, monitoring or MCP token, never "open"
        if not level:
            if offered:
                guard.failed(client, offered)
            return web.json_response({"error": tr("Login required")}, status=401)
        if offered:
            guard.valid(offered)            # a token really matched: it never waits behind someone's guessing
        if level == "read" and not _read_only_allowed(request):
            return web.json_response({"error": tr("This access token only allows monitoring.")}, status=403)
        request[LEVEL] = level
        return await handler(request)
    if _public(request):
        return await handler(request)
    level = _mcp_level(request) if request.path == "/mcp" else access_level(request)
    request[LEVEL] = level
    if level and offered and _signs_in(request):
        guard.valid(offered)
    if level == "full" or (level == "read" and _read_only_allowed(request)):
        return await handler(request)
    if level == "read":
        return web.json_response({"error": tr("This access token only allows monitoring.")}, status=403)
    if offered:
        guard.failed(client, offered)
    return web.json_response({"error": tr("Login required")}, status=401)


@web.middleware
async def error_middleware(request: web.Request, handler):
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except CheckBlocked as exc:          # the UI offers to print anyway
        return web.json_response({"error": str(exc), "code": exc.code}, status=409)
    except (PrinterError, VoiceError, ValueError, KeyError) as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except AIError as exc:
        return web.json_response({"error": str(exc)}, status=502)
    except TimeoutError:                 # a printer that answered too slowly; its message would be empty
        log.warning("Timeout at %s", request.path)
        return web.json_response({"error": tr("The printer did not answer in time. The command may still be "
                                              "running – check the printer.")}, status=504)
    except Exception as exc:
        log.exception("Unexpected error at %s", request.path)
        return web.json_response({"error": tr("Internal error: {error}", error=exc)}, status=500)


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


async def printer_action(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    data = await request.json()
    action = data.get("action")
    if action not in ACTIONS:
        raise ValueError(tr("Unknown action: {action}", action=action))
    accept = data.get("accept_thermal_risk", False)
    if not isinstance(accept, bool):
        raise ValueError(tr("accept_thermal_risk must be true or false."))
    result = await hub.perform(request.match_info["pid"], action, data.get("params") or {}, source="user",
                               accept_thermal_risk=accept)
    return web.json_response({"ok": True, "message": result})


async def printer_lock(request: web.Request) -> web.Response:
    """Locks or unlocks a printer: {"locked": true, "reason": "…"} or {"locked": false}. Locked, AMPI does not heat,
    move or start it (policy.py); pause, cancel, heaters off and the emergency stop keep working."""
    data = await request.json()
    if not isinstance(data, dict) or not isinstance(data.get("locked"), bool):
        raise ValueError(tr("Send “locked”: true to lock the printer or false to unlock it."))
    lock = await request.app[HUB].set_lock(request.match_info["pid"], data["locked"], str(data.get("reason") or ""))
    return web.json_response({"ok": True, "locked": lock})


async def job_report(request: web.Request) -> web.Response:
    """The AI watcher's report on a finished print."""
    report = request.app[HUB].db.job_report(request.match_info["uid"])
    if report is None:
        return web.json_response({"error": tr("There is no report on this print.")}, status=404)
    return web.json_response(report)


async def emergency_stop(request: web.Request) -> web.Response:
    """The emergency stop button: every printer at once (a monitoring token is refused like any POST)."""
    data = await request.json() if request.can_read_body else {}
    return web.json_response(await request.app[HUB].emergency_stop(hard=bool((data or {}).get("hard"))))


async def lightshow_start(request: web.Request) -> web.Response:
    """The light show: optional {"bpm": number}; answers at once which printers take part."""
    body = await request.json() if request.can_read_body else None
    result = await request.app[HUB].lightshow.start((body or {}).get("bpm"))
    return web.json_response({"ok": True, **result})


async def lightshow_stop(request: web.Request) -> web.Response:
    """Ends the light show and waits until every light is back as it was."""
    await request.app[HUB].lightshow.stop()
    return web.json_response({"ok": True})


async def lightshow_settings(request: web.Request) -> web.Response:
    """Tempo, the second of the music at which the lights start, music earlier or later, length."""
    return web.json_response(request.app[HUB].lightshow.save_settings(await request.json()))


async def lightshow_music(request: web.Request) -> web.StreamResponse:
    """The user's music for the light show (with ranges, which Safari needs for audio)."""
    found = request.app[HUB].lightshow.music_file()
    if found is None:
        raise web.HTTPNotFound()
    path, kind = found
    return web.FileResponse(path, headers={"Content-Type": kind, "Cache-Control": "private, max-age=86400"})


async def lightshow_music_upload(request: web.Request) -> web.Response:
    """The raw file in the body, its name as a query parameter; replaces the music there was."""
    data = await request.read()
    return web.json_response(await request.app[HUB].lightshow.save_music(data, request.query.get("name", "")))


async def lightshow_music_delete(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].lightshow.remove_music())


async def preheat_plan(request: web.Request) -> web.Response:
    """What a preheat with these settings would do, without heating: for the button's preview.

    A printer that is not idle is the normal case when the control tab opens, so it answers
    200 with available=False and the reason instead of an error (the automated idle rule lives
    in preheat_unavailable(), shared with make_plan()). Real errors (unknown printer, bad
    material) still raise and become 4xx via the error middleware.
    """
    hub = request.app[HUB]
    state = hub.driver(request.match_info["pid"]).state
    if reason := preheat_unavailable(state):
        return web.json_response({"available": False, "reason": reason})
    plan = make_plan(state, hub.materials, await request.json())
    return web.json_response({"available": True, "description": plan.description, "material": plan.material,
                              "profile": plan.profile["name"], "soak_min": round(plan.soak_s / 60),
                              "soak_available_min": plan.soak_available_min})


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
def _flag(request: web.Request, name: str) -> bool:
    return request.query.get(name, "") in ("1", "true", "yes")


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


# --- Colour measurement -----------------------------------------------------
MEASURE_REFLECTANCE = (0.18, 0.9)      # 18 % grey card by default, a white card at 0.9
MAX_CATALOGUE_BYTES = 1024 * 1024
CATALOGUE_TYPES = ("text/csv", "application/json", "text/plain", "application/octet-stream",
                   "application/vnd.ms-excel")      # Windows names a .csv so where Excel is installed


def _point(name: str, text: str) -> tuple[float, float]:
    try:
        x, y = (float(part) for part in (text or "").split(","))
    except ValueError:
        x = y = -1.0
    if not (0 <= x <= 1 and 0 <= y <= 1):
        what = tr("the grey card") if name == "card" else tr("the filament")
        raise ValueError(tr("Tap the photo for {what} again.", what=what))
    return x, y


async def colour_measure(request: web.Request) -> web.Response:
    """Photo in the body (as for the label); where the grey card and the filament are as query parameters. The Pillow
    work runs in an executor: a 10 MB photo would otherwise hold up every other request."""
    hub = request.app[HUB]
    if request.content_type not in spool_label.IMAGE_TYPES:
        raise ValueError(tr("Send the photo as JPEG, PNG or WebP."))
    data = await request.read()
    if not data or len(data) > spool_label.MAX_IMAGE_BYTES:
        raise ValueError(tr("The photo is empty or larger than 10 MB."))
    card = _point("card", request.query.get("card", ""))
    spot = _point("spot", request.query.get("spot", ""))
    try:
        reflectance = float(request.query.get("reflectance", MEASURE_REFLECTANCE[0]))
    except ValueError:
        raise ValueError(tr("The reflectance of the card must lie between 0.05 and 0.95.")) from None
    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, colorimetry.measure, data, card, spot, reflectance)
    catalogue = await loop.run_in_executor(None, hub.colours.load)
    found = colorimetry.nearest(catalogue.entries, result["lab"]) if catalogue.loaded else None
    return web.json_response({**result, "nearest": found, "catalogue": catalogue.name if catalogue.loaded else None})


async def colour_catalogue_get(request: web.Request) -> web.Response:
    catalogue = await asyncio.get_running_loop().run_in_executor(None, request.app[HUB].colours.load)
    return web.json_response({"name": catalogue.name or None, "count": catalogue.count()})


async def colour_catalogue_put(request: web.Request) -> web.Response:
    """The user's colour catalogue as text in the body, its file name as a query parameter."""
    hub = request.app[HUB]
    name = request.query.get("name", "")[-200:]
    if request.content_type not in CATALOGUE_TYPES and not request.content_type.endswith(("+json", "csv")):
        raise ValueError(tr("Send the colour catalogue as CSV or JSON."))
    if request.content_length and request.content_length > MAX_CATALOGUE_BYTES:
        raise ValueError(tr("The colour catalogue is larger than 1 MB."))
    data = await request.read()
    if not data:
        raise ValueError(tr("The file is empty."))
    if len(data) > MAX_CATALOGUE_BYTES:
        raise ValueError(tr("The colour catalogue is larger than 1 MB."))
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(tr("The colour catalogue must be UTF-8 text.")) from None
    loop = asyncio.get_running_loop()
    try:
        entries, skipped = await loop.run_in_executor(None, colorimetry.parse_catalogue, text)
    except colorimetry.ColourError as exc:          # a text for the user, not the English source of a known error
        raise ValueError(str(exc)) from None
    await loop.run_in_executor(None, hub.colours.save, name or "colour-catalogue.csv", entries)
    return web.json_response({"name": hub.colours.name, "count": len(entries), "skipped": skipped})


async def colour_catalogue_delete(request: web.Request) -> web.Response:
    await asyncio.get_running_loop().run_in_executor(None, request.app[HUB].colours.remove)
    return web.json_response({"ok": True})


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


# --- Updates ----------------------------------------------------------------
async def update_status(request: web.Request) -> web.Response:
    return web.json_response(request.app[HUB].updater.status)


async def update_check(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].updater.check())


async def update_apply(request: web.Request) -> web.Response:
    """Installs the update and restarts AMPI (a monitoring token never gets here: POST needs full access)."""
    return web.json_response({"message": await request.app[HUB].updater.apply()})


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
        async with ClientSession(headers={"User-Agent": f"AMPI/{__version__}"}) as session:
            count = await hub.catalog.update(session)
    except CatalogError as exc:
        raise PrinterError(tr("The filament catalogue could not be loaded: {error}", error=exc)) from exc
    return web.json_response({"ok": True, "count": count})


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


def attachment(name: str) -> str:
    """Content-Disposition for a download: the name as it is (RFC 5987) and a plain fallback for old browsers."""
    plain = re.sub(r'[^A-Za-z0-9._ -]', "_", name) or "download"
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"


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
    from . import diagnose

    driver = request.app[HUB].driver(request.match_info["pid"])
    try:
        report = await diagnose.report_for(driver.cfg, driver)
    except (PrinterError, ValueError):
        raise
    except Exception as exc:
        raise PrinterError(tr("The report could not be created: {error}", error=exc)) from exc
    return web.Response(text=diagnose.dumps(report), content_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{diagnose.file_name(report)}"',
                                 "Cache-Control": "no-store"})


async def printer_snapshot(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    pid = request.match_info["pid"]
    driver = hub.driver(pid)
    live = hub.cameras.latest(pid)       # a running live feed: no second connection to the camera
    if live:
        body, content_type = live
        return web.Response(body=body, content_type=content_type.split(";")[0], headers={"Cache-Control": "no-store"})
    if hub.cameras.running(pid):         # the feed holds the camera (some serve one client only): its last image
        old = hub.cameras.newest(pid)
        if not old:
            return web.json_response({"error": tr("No camera image available")}, status=404)
        body, content_type, taken = old
        return web.Response(body=body, content_type=content_type.split(";")[0],
                            headers={"Cache-Control": "no-store", "X-Image-Time": f"{taken:.0f}"})
    try:
        result = await driver.snapshot()
    except Exception as exc:
        log.debug("Camera image failed: %s", exc)
        result = None
    if not result:
        return web.json_response({"error": tr("No camera image available")}, status=404)
    body, content_type = result
    headers = {"Cache-Control": "no-store"}
    if driver.stale_image_time:              # old image (camera asleep): the UI shows from when
        headers["X-Image-Time"] = f"{driver.stale_image_time:.0f}"
    return web.Response(body=body, content_type=content_type.split(";")[0], headers=headers)


STREAM_BOUNDARY = "ampiframe"


async def printer_stream(request: web.Request) -> web.StreamResponse:
    """The live camera of a printer as an MJPEG stream (multipart/x-mixed-replace), fed by one shared camera
    connection per printer."""
    hub = request.app[HUB]
    pid = request.match_info["pid"]
    driver = hub.driver(pid)
    if not driver.state.camera:
        return web.json_response({"error": tr("No camera image available")}, status=404)
    resp = web.StreamResponse(status=200, headers={
        "Content-Type": f"multipart/x-mixed-replace; boundary={STREAM_BOUNDARY}",
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
    })
    await resp.prepare(request)

    def alive() -> bool:                      # a closed view is noticed even while the camera sends nothing
        return request.transport is not None and not request.transport.is_closing()

    try:
        async for body, kind in hub.cameras.feed(pid).watch(alive):
            part = (f"--{STREAM_BOUNDARY}\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n\r\n"
                    .encode("latin-1") + body + b"\r\n")
            await resp.write(part)
    except (ConnectionResetError, ConnectionError):
        pass                                  # the client is gone; watch() unregisters it in its finally
    return resp


async def chat(request: web.Request) -> web.Response:
    data = await request.json()
    text = str(data.get("text", "")).strip()
    if not text:
        raise ValueError(tr("Empty message"))
    answer = await request.app[HUB].chat(text, speak=bool(data.get("speak", True)))
    return web.json_response(answer)


async def chat_reset(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    hub.assistant.reset()
    hub.chat_log.clear()
    await hub.broadcast({"type": "chat_reset"})
    return web.json_response({"ok": True})


async def pending_confirm(request: web.Request) -> web.Response:
    result = await request.app[HUB].confirm(request.match_info["id"])
    return web.json_response({"message": result})


async def pending_reject(request: web.Request) -> web.Response:
    request.app[HUB].reject(request.match_info["id"])
    return web.json_response({"ok": True})


async def undo_setting(request: web.Request) -> web.Response:
    """Puts a printer setting back that the assistant changed (propose_setting_fix) within the last ten minutes."""
    return web.json_response({"message": await request.app[HUB].undo_setting(request.match_info["id"])})


async def stt(request: web.Request) -> web.Response:
    body = await request.read()
    text = await transcribe(request.app[HUB].config.get("stt"), body)
    return web.json_response({"text": text})


async def tts_test(request: web.Request) -> web.Response:
    data = await request.json()
    text = str(data.get("text") or tr("Hello, this is AMPI. Speech output is working."))
    result = await synthesize(request.app[HUB].config.get("tts"), text)
    if result is None:
        return web.json_response({"browser": True, "text": text})
    body, content_type = result
    return web.Response(body=body, content_type=content_type)


async def tts_voices(request: web.Request) -> web.Response:
    """The voices of the saved speech output (ElevenLabs: those of the account), for the voice field."""
    return web.json_response(await list_voices(request.app[HUB].config.get("tts")))


async def audio(request: web.Request) -> web.Response:
    item = request.app[HUB].audio.get(request.match_info["id"])
    if item is None:
        raise web.HTTPNotFound()
    body, content_type = item
    return web.Response(body=body, content_type=content_type, headers={"Cache-Control": "max-age=3600"})


async def ai_models(request: web.Request) -> web.Response:
    provider = request.query.get("provider", "")
    return web.json_response(await request.app[HUB].assistant.list_models(provider))


async def ai_test(request: web.Request) -> web.Response:
    provider = request.query.get("provider", "")
    return web.json_response(await request.app[HUB].assistant.test(provider))


def _chatgpt_error(exc) -> web.Response:
    """AuthError from openai_oauth as {"error": message}: 400, or the status the error carries."""
    status = exc.status if isinstance(exc.status, int) and 400 <= exc.status < 600 else 400
    return web.json_response({"error": exc.message}, status=status)


async def _json_body(request: web.Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def chatgpt_status(request: web.Request) -> web.Response:
    """The saved ChatGPT accounts (e-mail, plan usage) for the settings page. Never carries tokens."""
    from . import openai_oauth

    try:
        auth = openai_oauth.manager()
    except openai_oauth.AuthError as exc:
        return _chatgpt_error(exc)
    hub = request.app[HUB]
    if hasattr(hub, "chatgpt_login_status"):
        login = hub.chatgpt_login_status()
    else:
        current = getattr(hub, "chatgpt_login", None)
        login = ({"active": not current.get("done"), "profile": current.get("profile") if not current.get("done")
                  else None, "result": current.get("result"), "error": current.get("error")}
                 if isinstance(current, dict) else {"active": False, "profile": None, "result": None, "error": None})
    return web.json_response({"profiles": auth.profiles(), "login": login, "usage_url": openai_oauth.USAGE_URL})


async def chatgpt_login_start(request: web.Request) -> web.Response:
    """Opens the sign-in on this host and returns the address for the browser. The address is not logged."""
    from . import openai_oauth

    data = await _json_body(request)
    profile = data.get("profile")
    if profile is not None and not isinstance(profile, str):
        raise ValueError(tr("Invalid ChatGPT profile."))
    hub = request.app[HUB]
    try:
        if hasattr(hub, "start_chatgpt_login"):
            url = await hub.start_chatgpt_login(profile or None)
        else:       # a hub that only supplies the manager (a simple test double): keep the attempt here
            url = await _start_chatgpt_attempt(hub, profile or None)
    except openai_oauth.AuthError as exc:
        return _chatgpt_error(exc)
    return web.json_response({"url": url})


def _start_chatgpt_attempt(hub, profile_id: str | None) -> object:
    """Fallback for a hub without the sign-in methods: one attempt, its outcome kept on the hub."""
    from . import openai_oauth

    async def run() -> str:
        attempt = await openai_oauth.manager().start_login(profile_id, port=openai_oauth.DEFAULT_PORT)
        record = {"attempt": attempt, "task": asyncio.current_task(), "done": False, "profile": profile_id,
                  "result": None, "error": None}
        hub.chatgpt_login = record
        try:
            record["result"] = await attempt.wait()
        except openai_oauth.AuthError as exc:
            record["error"] = exc.message
        except asyncio.CancelledError:
            attempt.cancel()
            record["error"] = tr("ChatGPT sign-in was cancelled.")
            raise
        finally:
            record["done"] = True
        return record["result"]

    return run()


async def chatgpt_login_cancel(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    if hasattr(hub, "cancel_chatgpt_login"):
        cancelled = hub.cancel_chatgpt_login()
    else:           # a hub that only supplies the manager: end the attempt this process keeps for it
        current = getattr(hub, "chatgpt_login", None)
        cancelled = False
        if isinstance(current, dict) and current.get("attempt") is not None and not current.get("done"):
            current["attempt"].cancel()
            cancelled = True
    return web.json_response({"cancelled": cancelled, "login": hub.chatgpt_login_status()
                              if hasattr(hub, "chatgpt_login_status") else {"active": False}})


async def chatgpt_logout(request: web.Request) -> web.Response:
    from . import openai_oauth

    data = await _json_body(request)
    profile = data.get("profile")
    if not isinstance(profile, str) or not profile.strip():
        raise ValueError(tr("Invalid ChatGPT profile."))
    hub = request.app[HUB]
    try:
        if hasattr(hub, "chatgpt_logout"):
            return web.json_response(await hub.chatgpt_logout(profile))
        return web.json_response({"revoked": bool(await openai_oauth.manager().logout(profile.strip()))})
    except openai_oauth.AuthError as exc:
        return _chatgpt_error(exc)


async def maintenance(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    return web.json_response({pid: {"name": s.name, **hub.maintenance.status(pid)} for pid, s in hub.states.items()})


async def maintenance_reset(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    hub.maintenance.reset(request.match_info["pid"], request.match_info["item"])
    return web.json_response(hub.maintenance.status(request.match_info["pid"]))


async def maintenance_items(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    items = await request.json()
    if not isinstance(items, list):
        raise ValueError(tr("A list is expected"))
    hub.maintenance.set_items(request.match_info["pid"], items)
    return web.json_response(hub.maintenance.status(request.match_info["pid"]))


async def stats(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    return web.json_response({"totals": hub.jobs.stats(), "recent": hub.jobs.recent(40)})


async def events(request: web.Request) -> web.Response:
    return web.json_response(list(request.app[HUB].events))


async def gcode_analyze(request: web.Request) -> web.Response:
    """Raw file in the body (no multipart); name and target printer as query parameters."""
    data = await request.read()
    if not data:
        raise ValueError(tr("No file received."))
    hub = request.app[HUB]
    report = await hub.analyze_gcode(data, request.query.get("name", "upload.gcode"), request.query.get("printer", ""))
    return web.json_response(hub.with_cost(report))


async def printer_send(request: web.Request) -> web.Response:
    """Sends a file to the printer: the raw file in the body; name, start, leveling (on unless "0"), flow_cali (off
    unless "1"), force and the filament → slot mapping ({"0": 3, …} as JSON) as query parameters. Checked by the hub
    like every print start."""
    data = await request.read()
    query = request.query
    try:
        mapping = json.loads(query.get("mapping") or "{}")
    except ValueError:
        mapping = None
    if not isinstance(mapping, dict):
        raise ValueError(tr("The head assignment could not be read."))
    message = await request.app[HUB].send_file(
        request.match_info["pid"], query.get("name", ""), data, start=query.get("start", "1") == "1",
        mapping=mapping, leveling=query.get("leveling", "1") != "0", force=query.get("force") == "1",
        flow_cali=query.get("flow_cali") == "1")
    return web.json_response({"message": message})


async def queue_list(request: web.Request) -> web.Response:
    return web.json_response(request.app[HUB].queue_overview())


async def queue_add(request: web.Request) -> web.Response:
    """Adds a file to a printer's queue: the raw file in the body; name, copies, leveling (on unless "0"), flow_cali
    (off unless "1"), reference (e.g. an order number) and the filament → slot mapping (JSON) as query parameters.
    Checked now and before every copy."""
    data = await request.read()
    query = request.query
    try:
        mapping = json.loads(query.get("mapping") or "{}")
    except ValueError:
        mapping = None
    if not isinstance(mapping, dict):
        raise ValueError(tr("The head assignment could not be read."))
    entry = await request.app[HUB].enqueue(
        request.match_info["pid"], query.get("name", ""), data, copies=query.get("copies", "1"), mapping=mapping,
        leveling=query.get("leveling", "1") != "0", reference=query.get("reference", ""),
        flow_cali=query.get("flow_cali") == "1")
    return web.json_response({"entry": entry, "message": tr("Queued: “{file}”, {copies} ×.", file=entry["file"],
                                                            copies=entry["copies"])})


def _entry_id(request: web.Request) -> int:
    try:
        return int(request.match_info["qid"])
    except ValueError:
        raise ValueError(tr("This queue entry does not exist (any more).")) from None


async def queue_delete(request: web.Request) -> web.Response:
    return web.json_response({"entry": request.app[HUB].queue_remove(_entry_id(request))})


async def queue_move(request: web.Request) -> web.Response:
    step = -1 if request.query.get("step") == "-1" else 1
    return web.json_response({"entry": request.app[HUB].queue_move(_entry_id(request), step)})


async def queue_retry(request: web.Request) -> web.Response:
    return web.json_response({"entry": await request.app[HUB].queue_retry(_entry_id(request))})


async def plate_clear(request: web.Request) -> web.Response:
    message = await request.app[HUB].confirm_plate_clear(request.match_info["pid"])
    return web.json_response({"ok": True, "message": message})


async def printer_file_analyze(request: web.Request) -> web.Response:
    data = await request.json()
    hub = request.app[HUB]
    report = await hub.analyze_printer_file(request.match_info["pid"], str(data.get("file", "")))
    return web.json_response(hub.with_cost(report))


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


async def gcode_review(request: web.Request) -> web.Response:
    report = await request.json()
    if not isinstance(report, dict) or "findings" not in report:
        raise ValueError(tr("A check report is expected."))
    return web.json_response(await request.app[HUB].review_gcode(report))


async def image(request: web.Request) -> web.FileResponse:
    name = request.match_info["name"]
    path = request.app[HUB].image_dir / name
    if not (name.endswith((".jpg", ".png")) and re.fullmatch(r"[\w.-]+", name)) or not path.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Cache-Control": "max-age=86400"})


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


async def vision_frame(request: web.Request) -> web.Response:
    frame = request.app[HUB].vision.frame(request.match_info["token"])
    if frame is None:
        raise web.HTTPNotFound()
    return web.Response(body=frame[0], content_type=frame[1], headers={"Cache-Control": "no-store"})


async def vision_test(request: web.Request) -> web.Response:
    """One check of the current camera image, without alarm – for setting up the image recognition."""
    return web.json_response(await request.app[HUB].vision.check(request.match_info["pid"], alert=False))


async def camera_check(request: web.Request) -> web.Response:
    """One placement check of a printer's camera image (POST /api/printers/{pid}/camera-check)."""
    hub = request.app[HUB]
    pid = request.match_info["pid"]
    if pid not in hub.drivers or pid not in hub.states:
        return web.json_response({"error": tr("Printer unknown or disabled.")}, status=404)
    try:
        body = await request.json()
    except Exception:
        body = None
    save_reference = not (isinstance(body, dict) and body.get("save_reference") is False)
    try:
        result = await hub.vision.check_camera_image(pid, save_reference)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response(result)


async def camera_reference(request: web.Request) -> web.Response:
    """The reference image saved by a passed placement check (GET .../camera-reference)."""
    hub = request.app[HUB]
    pid = request.match_info["pid"]
    if pid not in hub.drivers or pid not in hub.states:
        return web.json_response({"error": tr("No reference image saved for this printer.")}, status=404)
    path = camera_advisor.reference_file(hub.data_dir, pid)
    if path is not None:
        content_type = "image/png" if path.suffix == ".png" else "image/jpeg"
        return web.Response(body=path.read_bytes(), content_type=content_type,
                            headers={"Cache-Control": "no-store"})
    return web.json_response({"error": tr("No reference image saved for this printer.")}, status=404)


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
    r.add_get("/", index)
    r.add_get("/manifest.webmanifest", manifest)
    r.add_get("/favicon.svg", favicon)
    r.add_get("/sw.js", service_worker)
    r.add_get("/static/index.html", index_file)
    r.add_static("/static/", WEB_DIR, append_version=True)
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
    r.add_post("/api/printers/{pid}/action", printer_action)
    r.add_post("/api/emergency-stop", emergency_stop)
    r.add_post("/api/lightshow/start", lightshow_start)
    r.add_post("/api/lightshow/stop", lightshow_stop)
    r.add_post("/api/lightshow/settings", lightshow_settings)
    r.add_get("/api/lightshow/music", lightshow_music)
    r.add_post("/api/lightshow/music", lightshow_music_upload)
    r.add_delete("/api/lightshow/music", lightshow_music_delete)
    r.add_get("/api/jobs/{uid}/report", job_report)
    r.add_post("/api/printers/{pid}/send", printer_send)
    r.add_post("/api/printers/{pid}/queue", queue_add)
    r.add_post("/api/printers/{pid}/plate-clear", plate_clear)
    r.add_post("/api/printers/{pid}/lock", printer_lock)
    r.add_get("/api/queue", queue_list)
    r.add_delete("/api/queue/{qid}", queue_delete)
    r.add_post("/api/queue/{qid}/move", queue_move)
    r.add_post("/api/queue/{qid}/retry", queue_retry)
    r.add_post("/api/printers/{pid}/preheat-plan", preheat_plan)
    r.add_get("/api/materials", materials)
    r.add_get("/api/spools", spools_list)
    r.add_post("/api/spools", spool_create)
    r.add_get("/api/spools/export", spools_export)
    r.add_post("/api/spools/import", spools_import)
    r.add_post("/api/spools/label", read_spool_label)
    r.add_post("/api/colour/measure", colour_measure)
    r.add_get("/api/colour/catalogue", colour_catalogue_get)
    r.add_put("/api/colour/catalogue", colour_catalogue_put)
    r.add_delete("/api/colour/catalogue", colour_catalogue_delete)
    r.add_post("/api/spools/question", spool_question)
    r.add_post("/api/spools/openspool", spool_openspool_read)
    r.add_get("/api/spools/{sid}/openspool", spool_openspool_payload)
    r.add_get("/api/backup", backup_download)
    r.add_get("/api/backups", backup_list)
    r.add_post("/api/backup/restore", backup_restore)
    r.add_get("/api/update", update_status)
    r.add_post("/api/update/check", update_check)
    r.add_post("/api/update/apply", update_apply)
    r.add_put("/api/spools/{sid}", spool_update)
    r.add_post("/api/spools/{sid}/weigh", spool_weigh)
    r.add_delete("/api/spools/{sid}", spool_archive)
    r.add_get("/api/catalog", catalog_search)
    r.add_post("/api/catalog/update", catalog_update)
    r.add_get("/api/printers/{pid}/files", printer_files)
    r.add_get("/api/printers/{pid}/thumbnail", printer_thumbnail)
    r.add_get("/api/printers/{pid}/macros", printer_macros)
    r.add_get("/api/printers/{pid}/calibrations", printer_calibrations)
    r.add_get("/api/printers/{pid}/slots", printer_slots)
    r.add_get("/api/printers/{pid}/storage", storage_list)
    r.add_post("/api/printers/{pid}/storage/delete", storage_delete)
    r.add_get("/api/printers/{pid}/storage/download", storage_download)
    r.add_put("/api/printers/{pid}/storage/settings", storage_settings)
    r.add_get("/api/printers/{pid}/snapshot", printer_snapshot)
    r.add_get("/api/printers/{pid}/stream", printer_stream)
    r.add_get("/api/printers/{pid}/report", printer_report)
    r.add_post("/api/chat", chat)
    r.add_post("/api/chat/reset", chat_reset)
    r.add_post("/api/pending/{id}/confirm", pending_confirm)
    r.add_post("/api/pending/{id}/reject", pending_reject)
    r.add_post("/api/undo/{id}", undo_setting)
    r.add_post("/api/stt", stt)
    r.add_post("/api/tts", tts_test)
    r.add_get("/api/tts/voices", tts_voices)
    r.add_get("/api/audio/{id}", audio)
    r.add_get("/api/ai/models", ai_models)
    r.add_post("/api/ai/test", ai_test)
    r.add_get("/api/ai/chatgpt", chatgpt_status)
    r.add_post("/api/ai/chatgpt/login", chatgpt_login_start)
    r.add_post("/api/ai/chatgpt/cancel", chatgpt_login_cancel)
    r.add_post("/api/ai/chatgpt/logout", chatgpt_logout)
    r.add_get("/api/maintenance", maintenance)
    r.add_post("/api/maintenance/{pid}/{item}/reset", maintenance_reset)
    r.add_put("/api/maintenance/{pid}/items", maintenance_items)
    r.add_get("/api/stats", stats)
    r.add_get("/api/events", events)
    r.add_post("/api/gcode/analyze", gcode_analyze)
    r.add_post("/api/printers/{pid}/files/analyze", printer_file_analyze)
    r.add_post("/api/gcode/review", gcode_review)
    r.add_get("/api/costs", costs_info)
    r.add_get("/api/costs/demo", costs_demo)
    r.add_post("/api/costs/rates", costs_rates)
    r.add_post("/api/costs/estimate", costs_estimate)
    r.add_get("/api/images/{name}", image)
    r.add_get("/metrics", metrics_endpoint)
    r.add_route("*", "/mcp", mcp_endpoint)
    r.add_get("/vision/frame/{token}", vision_frame)
    r.add_post("/api/vision/{pid}/test", vision_test)
    r.add_post("/api/printers/{pid}/camera-check", camera_check)
    r.add_get("/api/printers/{pid}/camera-reference", camera_reference)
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
