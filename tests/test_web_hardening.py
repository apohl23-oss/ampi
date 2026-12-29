"""Server hardening end to end: guessing a token gets slower, the session cookie lasts 30 days from the last visit and
is Secure on HTTPS, signing out removes it, every answer carries the security headers, and each access level reaches
exactly its paths."""

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi.hub import Hub
from ampi.token_guard import FREE, TokenGuard
from ampi.web import COOKIE, GUARD, SECURITY_HEADERS, create_app
from tests.test_token_guard import Clock
from tests.web_scripts import WEB_DIR, browser_script_paths

TOKENS = {"access_token": "full-token", "read_token": "read-token", "mcp_token": "mcp-token"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}


def _app(tmp_path, clock=None, **tokens):
    hub = Hub(tmp_path)
    hub.config.data["server"].update(tokens or TOKENS)
    app = create_app(hub)
    if clock:
        app[GUARD] = TokenGuard(clock)
    return app


def _cookie_header(resp) -> str:
    return next(v for v in resp.headers.getall("Set-Cookie") if v.startswith(COOKIE + "="))


def run(coro):
    asyncio.run(coro)


# --- guessing a token ---------------------------------------------------------------
def test_sign_in_waits_after_too_many_different_wrong_tokens(tmp_path):
    async def scenario():
        clock = Clock()
        async with TestClient(TestServer(_app(tmp_path, clock))) as client:
            for i in range(FREE + 1):
                assert (await client.post("/api/login", json={"token": f"guess-{i}"})).status == 401
            resp = await client.post("/api/login", json={"token": "full-token"})
            assert resp.status == 429                      # even the right token waits: no guessing on
            assert resp.headers["Retry-After"] == "1"
            assert "1 s" in (await resp.json())["error"]         # in either language
            clock.now += 1
            assert (await client.post("/api/login", json={"token": "full-token"})).status == 200
            assert (await client.post("/api/login", json={"token": "guess-new"})).status == 401   # cleared again

    run(scenario())


def test_the_same_wrong_token_never_locks_anybody_out(tmp_path):
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path, Clock()))) as client:
            for _ in range(3 * FREE):
                assert (await client.post("/api/login", json={"token": "old-token"})).status == 401
                resp = await client.get("/api/state", headers={"Authorization": "Bearer old-dashboard-token"})
                assert resp.status == 401
            assert (await client.post("/api/login", json={"token": "full-token"})).status == 200

    run(scenario())


@pytest.mark.parametrize("path", ["/api/state", "/api/auth", "/mcp"])
def test_guessing_with_a_header_or_cookie_counts_too(tmp_path, path):
    """Every way a token is checked counts: the API, the sign-in status and the MCP server."""
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path, Clock()))) as client:
            for i in range(FREE + 1):
                if i % 2:
                    client.session.cookie_jar.update_cookies({COOKIE: f"cookie-{i}"})
                    headers = {}
                else:
                    client.session.cookie_jar.clear()
                    headers = {"Authorization": f"Bearer guess-{i}"}
                if path == "/mcp":
                    await client.post(path, json=INIT, headers=headers)
                else:
                    await client.get(path, headers=headers)
            client.session.cookie_jar.clear()
            resp = await client.get("/api/state", headers={"Authorization": "Bearer full-token"})
            assert resp.status == 429

    run(scenario())


def test_clients_behind_a_local_proxy_are_counted_apart(tmp_path):
    """tailscale serve forwards every client from 127.0.0.1 and names it in X-Forwarded-For."""
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path, Clock()))) as client:
            for i in range(FREE + 1):
                await client.post("/api/login", json={"token": f"guess-{i}"},
                                  headers={"X-Forwarded-For": "203.0.113.9"})
            blocked = await client.post("/api/login", json={"token": "full-token"},
                                        headers={"X-Forwarded-For": "203.0.113.9"})
            assert blocked.status == 429
            other = await client.post("/api/login", json={"token": "full-token"},
                                      headers={"X-Forwarded-For": "203.0.113.7"})
            assert other.status == 200

    run(scenario())


def test_a_signed_in_browser_keeps_working_while_someone_behind_the_same_proxy_guesses(tmp_path):
    """A reverse proxy without X-Forwarded-For makes all its clients one address."""
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path, Clock()))) as client:
            jar = client.session.cookie_jar
            await client.post("/api/login", json={"token": "full-token"})
            assert (await client.get("/api/state")).status == 200        # the cookie passed a check
            session = {c.key: c.value for c in jar}
            jar.clear()
            for i in range(FREE + 2):                                     # someone else, same address, guesses
                await client.get("/api/state", headers={"Authorization": f"Bearer guess-{i}"})
            assert (await client.get("/api/state", headers={"Authorization": "Bearer full-token"})).status == 429
            jar.update_cookies(session)
            assert (await client.get("/api/state")).status == 200        # the signed-in browser does not wait

    run(scenario())


def test_without_an_access_token_nothing_is_remembered_as_right(tmp_path):
    """Locally everything is open then, so any credential "passes"; it must not skip the wait once a token is set."""
    async def scenario():
        app = _app(tmp_path, Clock(), access_token="", read_token="", mcp_token="")
        async with TestClient(TestServer(app)) as client:
            assert (await client.get("/api/state", headers={"Authorization": "Bearer pre-seeded"})).status == 200
            assert not app[GUARD]._good

    run(scenario())


@pytest.mark.parametrize("body", [[1, 2], {"token": None}, {"token": ""}, {}])
def test_sign_in_without_a_token_is_wrong_not_an_error_and_no_guess(tmp_path, body):
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path, Clock()))) as client:
            for _ in range(FREE + 2):
                assert (await client.post("/api/login", json=body)).status == 401
            assert (await client.post("/api/login", json={"token": "full-token"})).status == 200

    run(scenario())


def test_a_token_with_umlauts_is_wrong_not_an_error(tmp_path):
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path, Clock()))) as client:
            assert (await client.post("/api/login", json={"token": "Zugangsschlüssel"})).status == 401

    run(scenario())


# --- the session cookie ---------------------------------------------------------------
def test_session_cookie_lasts_30_days_and_is_secure_on_https(tmp_path):
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path))) as client:
            plain = _cookie_header(await client.post("/api/login", json={"token": "full-token"}))
            assert "Max-Age=2592000" in plain and "HttpOnly" in plain and "SameSite=Strict" in plain
            assert "Secure" not in plain
            own = f"https://{client.server.host}:{client.server.port}"     # the page on HTTPS, e.g. tailscale serve
            https = await client.post("/api/login", json={"token": "full-token"}, headers={"Origin": own})
            assert "Secure" in _cookie_header(https)
            proxied = await client.post("/api/login", json={"token": "full-token"},
                                        headers={"X-Forwarded-Proto": "https"})
            assert "Secure" in _cookie_header(proxied)

    run(scenario())


def test_the_page_start_renews_a_valid_session_only(tmp_path):
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path))) as client:
            assert "Set-Cookie" not in (await client.get("/api/auth")).headers
            await client.post("/api/login", json={"token": "read-token"})
            resp = await client.get("/api/auth")
            assert (await resp.json())["level"] == "read"
            assert "Max-Age=2592000" in _cookie_header(resp)
            assert "Secure" not in _cookie_header(resp)
            own = f"https://{client.server.host}:{client.server.port}/"   # the page start sends no Origin, a Referer
            assert "Secure" in _cookie_header(await client.get("/api/auth", headers={"Referer": own}))

    run(scenario())


def test_sign_out_removes_the_session(tmp_path):
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path))) as client:
            await client.post("/api/login", json={"token": "read-token"})
            assert (await (await client.get("/api/auth")).json())["ok"] is True
            resp = await client.post("/api/logout")     # also with a monitoring token, which may not POST otherwise
            assert resp.status == 200
            assert (await (await client.get("/api/auth")).json())["ok"] is False
            assert (await client.get("/api/state")).status == 401

    run(scenario())


def test_a_foreign_web_page_cannot_sign_anybody_out(tmp_path):
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path))) as client:
            resp = await client.post("/api/logout", headers={"Origin": "https://evil.example"})
            assert resp.status == 403

    run(scenario())


# --- security headers -----------------------------------------------------------------
@pytest.mark.parametrize("path", ["/", *("/static/" + p.relative_to(WEB_DIR).as_posix() for p in browser_script_paths()), "/api/auth", "/api/state"])
def test_every_answer_carries_the_security_headers(tmp_path, path):
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path))) as client:
            resp = await client.get(path)               # /api/state: a 401 from the middleware gets them too
            for name, value in SECURITY_HEADERS.items():
                assert resp.headers.get(name) == value, name
            if path.endswith(".js"):
                # nosniff runs it only as a JavaScript type; Python 3.11 names the older one
                assert resp.content_type in ("text/javascript", "application/javascript")

    run(scenario())


# --- who reaches what -------------------------------------------------------------------
PATHS = [   # method, path, body; harmless with an empty hub
    ("GET", "/api/state", None),
    ("GET", "/api/spools", None),
    ("GET", "/api/queue", None),
    ("GET", "/api/maintenance", None),
    ("GET", "/api/config", None),
    ("GET", "/api/spools/export", None),
    ("GET", "/api/printers/none/storage/download?path=x", None),
    ("POST", "/api/emergency-stop", {}),
    ("POST", "/api/spools", {}),
    ("POST", "/mcp", INIT),
]
READ_DENIED = {"/api/config", "/api/spools/export", "/api/printers/none/storage/download?path=x"}


def _expected(level: str, method: str, path: str) -> str:
    if path == "/mcp":
        return "in" if level in ("full", "read", "mcp") else "login"
    if level == "full":
        return "in"
    if level == "read":
        return "denied" if method != "GET" or path in READ_DENIED else "in"
    return "login"                      # nobody, and the MCP token, which signs in at /mcp only


@pytest.mark.parametrize("level,token", [("none", ""), ("read", "read-token"), ("full", "full-token"),
                                         ("mcp", "mcp-token")])
def test_access_matrix(tmp_path, level, token):
    async def scenario():
        async with TestClient(TestServer(_app(tmp_path, Clock()))) as client:
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            got = {}
            for method, path, body in PATHS:
                resp = await client.request(method, path, json=body, headers=headers)
                got[path] = {401: "login", 403: "denied"}.get(resp.status, "in")
                assert resp.status != 429
            assert got == {path: _expected(level, method, path) for method, path, _ in PATHS}

    run(scenario())


@pytest.mark.parametrize("address,loopback", [("127.0.0.1", True), ("::1", True), ("::ffff:127.0.0.1", True),
                                              ("192.168.1.50", False), ("", False), ("not-an-address", False)])
def test_loopback_addresses(address, loopback):
    from ampi.web import _loopback
    assert _loopback(address) is loopback
