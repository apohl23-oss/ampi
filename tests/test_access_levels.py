"""Access levels end to end: the level auth_middleware works out is the one /mcp and /ws use, a monitoring token
gets no chat, pending actions or control tools, and no foreign web page reaches the WebSocket or /mcp or changes
anything."""

import asyncio

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from multidict import CIMultiDict

from ampi.hub import Hub
from ampi.web import create_app
from tests.test_integrations import camera_printer

FUNNEL = {"Tailscale-Funnel-Request": "?1"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
CALL = {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "pause_print", "arguments": {"printer": "U1"}}}
CONTROL = {"pause_print", "resume_print", "cancel_print", "heaters_off", "set_temperature", "preheat",
           "start_print", "skip_print_objects", "queue_file", "confirm_plate_clear", "set_slot"}


def _hub(tmp_path, access="", read="read-token", mcp="mcp-token"):
    hub = Hub(tmp_path)
    hub.config.data["server"].update(access_token=access, read_token=read, mcp_token=mcp)
    return hub


def _names(payload):
    return {t["name"] for t in payload["result"]["tools"]}


def _own(client) -> str:
    return f"http://{client.server.host}:{client.server.port}"


# --- /mcp: one level, worked out once ---------------------------------------------
def test_funnel_read_token_sees_no_control_tools_without_an_access_token(tmp_path):
    """Through Funnel, with no access token set: the monitoring token must not turn into full access at /mcp."""
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            camera_printer(hub)
            headers = {**FUNNEL, "Authorization": "Bearer read-token"}
            assert (await client.post("/mcp", json=INIT, headers=headers)).status == 200
            resp = await client.post("/mcp", json=LIST, headers=headers)
            names = _names(await resp.json())
            assert "get_printer_status" in names
            assert not names & CONTROL

    asyncio.run(scenario())


def test_funnel_read_token_cannot_call_a_control_tool(tmp_path):
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            camera_printer(hub)
            resp = await client.post("/mcp", json=CALL, headers={**FUNNEL, "Authorization": "Bearer read-token"})
            result = (await resp.json())["result"]
            assert result["isError"] is True
            assert not hub.pending

    asyncio.run(scenario())


def test_funnel_mcp_token_keeps_the_control_tools(tmp_path):
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            camera_printer(hub)
            headers = {**FUNNEL, "Authorization": "Bearer mcp-token"}
            names = _names(await (await client.post("/mcp", json=LIST, headers=headers)).json())
            assert CONTROL <= names
            result = (await (await client.post("/mcp", json=CALL, headers=headers)).json())["result"]
            assert result["isError"] is False and hub.pending      # a proposal that waits for a person in AMPI

    asyncio.run(scenario())


def test_tailnet_read_token_gets_read_tools_only(tmp_path):
    async def scenario():
        hub = _hub(tmp_path, access="full-token")
        async with TestClient(TestServer(create_app(hub))) as client:
            camera_printer(hub)
            headers = {"Authorization": "Bearer read-token"}
            names = _names(await (await client.post("/mcp", json=LIST, headers=headers)).json())
            assert "get_printer_status" in names and not names & CONTROL
            result = (await (await client.post("/mcp", json=CALL, headers=headers)).json())["result"]
            assert result["isError"] is True and not hub.pending

    asyncio.run(scenario())


# --- /ws: what a monitoring page gets ------------------------------------------------
def test_ws_hello_of_a_monitoring_page_has_no_chat_pending_or_spool_questions(tmp_path):
    async def scenario():
        hub = _hub(tmp_path, access="full-token")
        hub.chat_log.append({"role": "user", "text": "private chat"})
        async with TestClient(TestServer(create_app(hub))) as client:
            camera_printer(hub)
            await hub.propose("u1", "pause", {}, source="ai")
            ws = await client.ws_connect("/ws", headers={"Authorization": "Bearer read-token"})
            hello = await ws.receive_json()
            await ws.close()
            assert hello["type"] == "hello" and hello["states"]
            assert hello["chat"] == [] and hello["pending"] == [] and hello["spool_questions"] == []
            ws = await client.ws_connect("/ws", headers={"Authorization": "Bearer full-token"})
            hello = await ws.receive_json()
            await ws.close()
            assert hello["chat"] and hello["pending"]

    asyncio.run(scenario())


def test_broadcast_skips_private_messages_for_a_monitoring_page(tmp_path):
    async def scenario():
        hub = _hub(tmp_path, access="full-token")
        async with TestClient(TestServer(create_app(hub))) as client:
            reader = await client.ws_connect("/ws", headers={"Authorization": "Bearer read-token"})
            owner = await client.ws_connect("/ws", headers={"Authorization": "Bearer full-token"})
            await reader.receive_json()
            await owner.receive_json()
            sent = [{"type": "chat", "message": {"role": "user", "text": "private"}},
                    {"type": "pending", "pending": []},
                    {"type": "spool_questions", "questions": []},
                    {"type": "chat_reset"},
                    {"type": "say", "text": "answer", "kind": "chat"},
                    {"type": "something_new"},
                    {"type": "say", "text": "Print finished", "kind": "announce"},
                    {"type": "event", "event": {"text": "done"}}]
            for message in sent:
                await hub.broadcast(message)

            async def until_done(ws) -> list[dict]:
                """The messages up to the final event (the hub may send its own, e.g. printer states, between)."""
                got = []
                while not got or got[-1].get("event") != {"text": "done"}:
                    got.append(await ws.receive_json(timeout=2))
                return [m for m in got if m in sent]

            assert await until_done(reader) == sent[-2:]
            assert await until_done(owner) == sent
            await reader.close()
            await owner.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(("message", "shown"), [
    ({"type": "state"}, True), ({"type": "say", "kind": "announce"}, True), ({"type": "say", "kind": "chat"}, False),
    ({"type": "chat"}, False), ({"type": "pending"}, False), ({"type": "unknown"}, False)])
def test_visible_for_a_monitoring_level(message, shown):
    assert Hub.visible(message, "read") is shown
    assert Hub.visible(message, "full") is True


# --- Origin: no foreign web page ----------------------------------------------------------
def test_ws_refuses_a_foreign_web_page_also_without_any_token(tmp_path):
    """Without tokens AMPI is open on this computer, so a foreign page in the same browser must not read along."""
    async def scenario():
        hub = _hub(tmp_path, read="", mcp="")
        async with TestClient(TestServer(create_app(hub))) as client:
            with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
                await client.ws_connect("/ws", headers={"Origin": "http://evil.example"})
            assert refused.value.status == 403
            ws = await client.ws_connect("/ws", headers={"Origin": _own(client)})
            assert (await ws.receive_json())["type"] == "hello"
            await ws.close()
            ws = await client.ws_connect("/ws")                       # no Origin: not a web page
            assert (await ws.receive_json())["type"] == "hello"
            await ws.close()
            with pytest.raises(aiohttp.WSServerHandshakeError):       # sandboxed frames and file pages say "null"
                await client.ws_connect("/ws", headers={"Origin": "null"})

    asyncio.run(scenario())


def test_no_foreign_web_page_changes_anything_also_without_any_token(tmp_path):
    """A form or fetch() on another site is sent with the browser's access: every request that changes something
    is refused when it comes from a foreign page, the page's own requests and programs without Origin are not."""
    async def scenario():
        hub = _hub(tmp_path, read="", mcp="")
        async with TestClient(TestServer(create_app(hub))) as client:
            spool = {"vendor": "Sunlu", "material": "PLA"}
            for origin in ("http://evil.example", "null"):
                foreign = {"Origin": origin}
                assert (await client.post("/api/spools", json=spool, headers=foreign)).status == 403
                assert (await client.post("/api/login", data="token=x", headers=foreign)).status == 403
            assert hub.spools.list() == []
            created = await (await client.post("/api/spools", json=spool, headers={"Origin": _own(client)})).json()
            assert (await client.post("/api/spools", json=spool)).status == 200          # curl, Home Assistant
            path = f"/api/spools/{created['id']}"
            assert (await client.delete(path, headers={"Origin": "http://evil.example"})).status == 403
            assert (await client.put(path, json={"notes": "x"}, headers={"Origin": "http://evil.example"})
                    ).status == 403
            assert len(hub.spools.list()) == 2
            assert (await client.get("/api/spools", headers={"Origin": "http://evil.example"})).status == 200
            proxied = {"Origin": "https://ampi.example.org", "X-Forwarded-Host": "ampi.example.org"}
            assert (await client.post("/api/spools", json=spool, headers=proxied)).status == 200

    asyncio.run(scenario())


def test_ws_accepts_the_address_a_reverse_proxy_names(tmp_path):
    async def scenario():
        hub = _hub(tmp_path, read="", mcp="")
        async with TestClient(TestServer(create_app(hub))) as client:
            ws = await client.ws_connect("/ws", headers={"Origin": "https://ampi.example.org",
                                                         "X-Forwarded-Host": "ampi.example.org"})
            assert (await ws.receive_json())["type"] == "hello"
            await ws.close()
            proxied = [("Origin", "https://AMPI.Example.org"),          # host names ignore upper and lower case,
                       ("X-Forwarded-Host", "first.example.org"),       # and a proxy chain may send the header twice
                       ("X-Forwarded-Host", "ampi.example.ORG")]
            ws = await client.ws_connect("/ws", headers=CIMultiDict(proxied))
            assert (await ws.receive_json())["type"] == "hello"
            await ws.close()
            hub.config.data["server"]["allowed_origins"] = ["https://printers.example.net"]
            ws = await client.ws_connect("/ws", headers={"Origin": "https://printers.example.net"})
            assert (await ws.receive_json())["type"] == "hello"
            await ws.close()
            with pytest.raises(aiohttp.WSServerHandshakeError):
                await client.ws_connect("/ws", headers={"Origin": "https://other.example.net"})

    asyncio.run(scenario())


def test_mcp_uses_the_same_origin_rule(tmp_path):
    async def scenario():
        hub = _hub(tmp_path, access="full-token")
        async with TestClient(TestServer(create_app(hub))) as client:
            headers = {"Authorization": "Bearer full-token"}
            assert (await client.post("/mcp", json=INIT, headers={**headers, "Origin": "http://evil.example"})
                    ).status == 403
            assert (await client.post("/mcp", json=INIT, headers={**headers, "Origin": _own(client)})).status == 200
            hub.config.data["server"]["allowed_origins"] = ["https://claude.example"]
            assert (await client.post("/mcp", json=INIT, headers={**headers, "Origin": "https://claude.example"})
                    ).status == 200

    asyncio.run(scenario())
