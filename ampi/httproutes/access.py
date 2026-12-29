"""Access control: sessions and tokens, access levels, the origin and read-only checks, and the two middlewares."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import math
from urllib.parse import urlparse

from aiohttp import web

from ..assistant import AIError
from ..hub import CheckBlocked
from ..i18n import tr
from ..printers import PrinterError
from ..voice import VoiceError
from .keys import (COOKIE, FUNNEL_HEADER, GUARD, HUB, LEVEL, PUBLIC_PATHS, PUBLIC_PREFIXES, READ_ONLY_DENIED,
    READ_ONLY_DENIED_ENDS, READ_ONLY_PUSH, SAFE_METHODS, SESSION_DAYS, _REFUSED_ORIGINS)

log = logging.getLogger("ampi.web")      # logs under the name it had in ampi.web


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
