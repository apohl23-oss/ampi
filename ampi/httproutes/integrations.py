"""Integration routes: the Prometheus metrics, the MCP endpoint and testing a webhook."""

from __future__ import annotations

from aiohttp import web

from .. import metrics
from .. import mcp as mcp_server
from ..i18n import tr
from .access import _origin_allowed
from .keys import HUB, LEVEL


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


def add_endpoint_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/metrics", metrics_endpoint)
    r.add_route("*", "/mcp", mcp_endpoint)


def add_webhook_routes(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/webhooks/{id}/test", webhook_test)
