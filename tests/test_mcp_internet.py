"""Internet requests through Tailscale Funnel reach only /mcp, and the MCP token opens only /mcp."""

import asyncio

from aiohttp.test_utils import TestClient, TestServer

from ampi import __main__ as cli
from ampi.hub import Hub
from ampi.web import create_app
from tests.web_scripts import WEB_DIR, browser_script_paths

FUNNEL = {"Tailscale-Funnel-Request": "?1"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
BEARER = lambda token: {"Authorization": f"Bearer {token}"}   # noqa: E731


def _hub(tmp_path, access="full-token", read="read-token", mcp="mcp-token"):
    hub = Hub(tmp_path)
    hub.config.data["server"].update(access_token=access, read_token=read, mcp_token=mcp)
    return hub


def test_funnel_requests_reach_only_mcp(tmp_path):
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            paths = ["/", "/api/state", *("/static/" + p.relative_to(WEB_DIR).as_posix() for p in browser_script_paths()),
                     "/api/login", "/api/auth", "/manifest.webmanifest",
                     "/metrics", "/vision/frame/x"]
            for path in paths:
                for token in (None, "mcp-token", "full-token"):
                    headers = {**FUNNEL, **(BEARER(token) if token else {})}
                    resp = await client.get(path, headers=headers) if path != "/api/login" \
                        else await client.post(path, json={"token": "full-token"}, headers=headers)
                    assert resp.status == 404, (path, token, resp.status)
                    assert "AMPI" not in await resp.text()

            # /mcp itself: every token AMPI knows, in the tailnet and through the funnel
            for token, level in (("mcp-token", "full"), ("full-token", "full"), ("read-token", "read")):
                for headers in ({**FUNNEL, **BEARER(token)}, BEARER(token)):
                    resp = await client.post("/mcp", json=INIT, headers=headers)
                    assert resp.status == 200, (token, headers)
                    resp = await client.post("/mcp", json=LIST, headers=headers)
                    names = {t["name"] for t in (await resp.json())["result"]["tools"]}
                    assert "get_printer_status" in names
                    assert ("start_print" in names) == (level == "full")
            for headers in ({**FUNNEL}, {**FUNNEL, **BEARER("wrong")}):
                resp = await client.post("/mcp", json=INIT, headers=headers)
                assert resp.status == 401
            resp = await client.get("/mcp", headers={**FUNNEL, **BEARER("mcp-token")})
            assert resp.status == 405 and resp.headers["Allow"] == "POST"
            resp = await client.delete("/mcp", headers={**FUNNEL, **BEARER("mcp-token")})
            assert resp.status == 405

    asyncio.run(scenario())


def test_funnel_without_any_token_is_refused(tmp_path):
    async def scenario():
        hub = _hub(tmp_path, access="", read="", mcp="")
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/mcp", json=INIT, headers=FUNNEL)
            assert resp.status == 403
            assert "MCP" in (await resp.json())["error"]          # says what is missing, in the page's language
            # without the header the open-on-this-computer behaviour stays
            assert (await client.post("/mcp", json=INIT)).status == 200

    asyncio.run(scenario())


def test_mcp_token_works_only_at_mcp(tmp_path):
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            mcp = BEARER("mcp-token")
            assert (await client.post("/mcp", json=INIT, headers=mcp)).status == 200
            for path in ("/api/state", "/api/config"):
                assert (await client.get(path, headers=mcp)).status == 401
            assert (await client.get("/api/state", headers=BEARER("full-token"))).status == 200
            assert (await client.get("/api/config", headers=BEARER("full-token"))).status == 200
            assert (await client.get("/api/state", headers=BEARER("read-token"))).status == 200
            assert (await client.get("/api/config", headers=BEARER("read-token"))).status == 403
            # the MCP token is no login for the page either
            resp = await client.post("/api/login", json={"token": "mcp-token"})
            assert resp.status == 401
            resp = await client.post("/api/login", json={"token": "full-token"})
            assert resp.status == 200 and (await resp.json())["level"] == "full"
            status = await (await client.get("/api/auth")).json()
            assert status["required"] is True

    asyncio.run(scenario())


def test_an_mcp_token_alone_leaves_the_page_open_and_asks_for_no_sign_in(tmp_path):
    async def scenario():
        hub = _hub(tmp_path, access="", read="")
        async with TestClient(TestServer(create_app(hub))) as client:
            status = await (await client.get("/api/auth")).json()
            assert status["required"] is False and status["level"] == "full"
            assert (await client.get("/api/state")).status == 200
            # in the tailnet an open page means an open /mcp; from the internet (Funnel) only the MCP token gets in
            assert (await client.post("/mcp", json=INIT)).status == 200
            assert (await client.post("/mcp", json=INIT, headers=FUNNEL)).status == 401
            assert (await client.post("/mcp", json=INIT, headers={**FUNNEL, **BEARER("mcp-token")})).status == 200

    asyncio.run(scenario())


def test_config_masks_the_mcp_token_and_keeps_it_on_save(tmp_path):
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            headers = BEARER("full-token")
            config = await (await client.get("/api/config", headers=headers)).json()
            assert config["server"]["mcp_token"] == "********"
            resp = await client.put("/api/config", json=config, headers=headers)
            assert resp.status == 200, await resp.text()
            assert (await resp.json())["server"]["mcp_token"] == "********"
            assert hub.config.get("server", "mcp_token") == "mcp-token"
            assert (await client.post("/mcp", json=INIT, headers=BEARER("mcp-token"))).status == 200

    asyncio.run(scenario())


def test_cli_creates_and_keeps_the_mcp_token(tmp_path, capsys, monkeypatch):
    # "ampi token --data" sets AMPI_DATA for its process; restore it so later tests do not read this config
    monkeypatch.delenv("AMPI_DATA", raising=False)
    hub = _hub(tmp_path, access="full-token", mcp="")
    hub.config.update({"server": {"access_token": "full-token", "read_token": "", "mcp_token": ""}})
    assert hub.config.get("server", "mcp_token") == ""        # the default, kept by the config normaliser
    args = cli.build_parser().parse_args(["token", "--mcp", "--data", str(tmp_path)])
    assert args.mcp and args.data == str(tmp_path)
    assert cli.show_mcp_token(args) == 0
    created = capsys.readouterr().out.strip().splitlines()[-1]
    assert created.startswith("MCP token:")
    token = created.split(":", 1)[1].strip()
    assert len(token) >= 32 and Hub(tmp_path).config.get("server", "mcp_token") == token
    assert Hub(tmp_path).config.get("server", "access_token") == "full-token"
    assert cli.show_mcp_token(args) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == f"MCP token:        {token}"
    # "ampi token" still shows the access token only
    assert cli.show_token(args) == 0
    out = capsys.readouterr().out
    assert "Access token:" in out and "mcp" not in out.lower()
