"""State routes: the WebSocket the page listens on and the state as one answer."""

from __future__ import annotations

from aiohttp import WSMsgType, web

from .access import _origin_allowed
from .keys import HUB, LEVEL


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


def add_socket_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/ws", websocket)


def add_state_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/state", get_state)
