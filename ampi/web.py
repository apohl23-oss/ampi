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
from .httproutes import access, ai, auth, backups, cameras, colour, core, filament, lightshow, page, phone, printerfiles, printers, queue, records, screensignin, settings, state, updates
from .httproutes.access import (_checks_token, _client, _from_funnel, _https, _internet_level, _loopback, _matches,
    _mcp_level, _offered, _origin_allowed, _public, _read_only_allowed, _same, _session_value, _set_session, _signs_in,
    _too_many, access_level, auth_middleware, error_middleware)
from .httproutes.ai import (_chatgpt_error, _json_body, _start_chatgpt_attempt, ai_models, ai_test, audio, chat,
    chat_reset, chatgpt_login_cancel, chatgpt_login_start, chatgpt_logout, chatgpt_status, pending_confirm,
    pending_reject, stt, tts_test, tts_voices, undo_setting)
from .httproutes.auth import auth_status, login, logout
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
from .httproutes.phone import (_push_body, _server_port, pair_cancel, pair_create, pair_info, push_add, push_change,
    push_info, push_remove, push_test)
from .httproutes.printerfiles import (gcode_analyze, gcode_review, printer_calibrations, printer_file_analyze,
    printer_files, printer_macros, printer_report, printer_slots, printer_thumbnail, storage_delete, storage_download,
    storage_list, storage_settings)
from .httproutes.printers import (emergency_stop, job_report, plate_clear, preheat_plan, printer_action, printer_lock,
    printer_send)
from .httproutes.queue import _entry_id, queue_add, queue_delete, queue_list, queue_move, queue_retry
from .httproutes.records import events, maintenance, maintenance_items, maintenance_reset, stats
from .httproutes.screensignin import (_full_only, _own_signin_host, signin_request_approve, signin_request_cancel,
    signin_request_create, signin_request_deny, signin_request_poll, signin_requests_list)
from .httproutes.settings import (config_answer, get_config, get_plugins, put_config, put_plugin, rescan_plugins,
    set_language, try_printer)
from .httproutes.state import get_state, websocket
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


# --- Signing in a screen (ADR 0008) --------------------------------------------------------------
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
    state.add_socket_routes(app)
    auth.add_routes(app)
    state.add_state_routes(app)
    settings.add_routes(app)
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
    phone.add_pairing_routes(app)
    screensignin.add_routes(app)
    phone.add_push_routes(app)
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
