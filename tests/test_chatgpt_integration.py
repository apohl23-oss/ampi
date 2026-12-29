"""ChatGPT plan wired into AMPI: server start, config, web API, CLI, diagnose exclusion.

Web API and CLI run against a temporary data folder with a fake ChatGPTAuth (no network, no real tokens)."""

from __future__ import annotations

import asyncio
import json
import logging
import stat

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import openai_oauth
from ampi import web as web_module
from ampi.config import normalize_provider
from ampi.hub import Hub
from ampi.openai_oauth import AuthError
from ampi.web import READ_ONLY_DENIED, create_app

FAKE_PROFILE = {
    "id": "p12ab34cd", "client_id": "oaiapp_test", "issuer": openai_oauth.ISSUER, "sub": "user-123",
    "email": "user@example.invalid", "name": "Test User", "scopes": list(openai_oauth.PLAN_SCOPES),
    "access_token": "access-secret-value", "refresh_token": "refresh-secret-value", "id_token": "id-secret-value",
    "expires_at": 4102444800, "earliest_refresh_at": None, "redirect_uri": "http://127.0.0.1:1455/auth/callback",
    "created": 1766000000, "updated": 1766000000,
}


def export_text(profile: dict | None = None) -> str:
    return json.dumps({"format": openai_oauth.EXPORT_FORMAT, "version": openai_oauth.EXPORT_VERSION,
                       "profile": profile or FAKE_PROFILE})


# --- Web API ------------------------------------------------------------------
class FakeAttempt:
    """One pending sign-in: the browser address, and wait() that ends when the test says so."""

    def __init__(self, url: str, profile_id: str | None) -> None:
        self.url = url
        self.profile_id = profile_id
        self.done = False
        self.cancelled = False
        self.outcome: asyncio.Future = asyncio.get_running_loop().create_future()

    def cancel(self) -> None:
        self.cancelled = True
        if not self.outcome.done():
            self.outcome.set_exception(AuthError("ChatGPT sign-in was cancelled.", "cancelled"))
        self.done = True

    def finish(self, result: str | None = None, error: AuthError | None = None) -> None:
        self.done = True
        if error is not None:
            self.outcome.set_exception(error)
        else:
            self.outcome.set_result(result or "p99ff00aa")

    async def wait(self) -> str:
        return await self.outcome


class FakeAuth:
    def __init__(self, tmp_path) -> None:
        self.folder = tmp_path / "auth" / "chatgpt"
        self.profiles_list: list[dict] = []
        self.attempts: list[FakeAttempt] = []
        self.start_error: AuthError | None = None
        self.logout_error: AuthError | None = None
        self.revoked = True
        self.ports: list[int] = []
        self.logouts: list[str] = []

    def profiles(self) -> list[dict]:
        return list(self.profiles_list)

    def profile(self, profile_id: str) -> dict | None:
        return next((p for p in self.profiles_list if p["id"] == profile_id), None)

    async def start_login(self, profile_id: str | None = None, *, port: int = openai_oauth.DEFAULT_PORT):
        if self.start_error is not None:
            raise self.start_error
        self.ports.append(port)
        # a distinctive "URL" with a query string: it must reach the browser and nothing else
        attempt = FakeAttempt(f"https://auth.example.invalid/authorize?state=secret-state-{len(self.attempts)}",
                              profile_id)
        self.attempts.append(attempt)
        return attempt

    async def logout(self, profile_id: str) -> bool:
        if self.logout_error is not None:
            raise self.logout_error
        self.logouts.append(profile_id)
        return self.revoked


@pytest.fixture
def fake_auth(tmp_path, monkeypatch):
    """The ChatGPT account store replaced by a fake; the Hub's configure() call keeps it in place."""
    auth = FakeAuth(tmp_path)

    def configure(_folder):
        openai_oauth._manager = auth
        return auth

    monkeypatch.setattr(openai_oauth, "_manager", auth)
    monkeypatch.setattr(openai_oauth, "configure", configure)
    return auth


def test_the_server_start_uses_auth_chatgpt_of_the_data_folder(tmp_path):
    Hub(tmp_path)
    manager = openai_oauth.manager()
    assert manager.folder == tmp_path / "auth" / "chatgpt"
    assert manager.profiles() == []


def test_status_lists_profiles_and_login_state(tmp_path, fake_auth):
    fake_auth.profiles_list = [{"id": "p12ab34cd", "email": "user@example.invalid", "plan_usage": True,
                                "signed_in": True}]

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.get("/api/ai/chatgpt")
            data = await resp.json()
            assert resp.status == 200
            assert data == {"profiles": fake_auth.profiles_list,
                            "login": {"active": False, "profile": None, "result": None, "error": None},
                            "usage_url": openai_oauth.USAGE_URL}

    asyncio.run(scenario())


def test_login_returns_the_url_and_records_the_result(tmp_path, fake_auth):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/ai/chatgpt/login", json={})
            data = await resp.json()
            assert resp.status == 200 and list(data) == ["url"]
            assert data["url"].startswith("https://auth.example.invalid/authorize?state=")
            assert fake_auth.ports == [openai_oauth.DEFAULT_PORT]
            await asyncio.sleep(0)
            state = await (await client.get("/api/ai/chatgpt")).json()
            assert state["login"] == {"active": True, "profile": None, "result": None, "error": None}

            fake_auth.attempts[0].finish("p99ff00aa")
            await asyncio.sleep(0.05)
            state = await (await client.get("/api/ai/chatgpt")).json()
            assert state["login"] == {"active": False, "profile": None, "result": "p99ff00aa", "error": None}
            # the finished sign-in shows up without a restart: the fake list is read again on every call
            fake_auth.profiles_list.append({"id": "p99ff00aa", "email": "user@example.invalid", "plan_usage": True,
                                            "signed_in": True})
            state = await (await client.get("/api/ai/chatgpt")).json()
            assert [p["id"] for p in state["profiles"]] == ["p99ff00aa"]

    asyncio.run(scenario())


def test_login_stores_the_error_text_of_a_failed_attempt(tmp_path, fake_auth):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/ai/chatgpt/login", json={"profile": "p12ab34cd"})
            assert resp.status == 200
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            fake_auth.attempts[0].finish(error=AuthError("ChatGPT sign-in was declined.", "denied"))
            await asyncio.sleep(0.05)
            state = await (await client.get("/api/ai/chatgpt")).json()
            assert state["login"] == {"active": False, "profile": None, "result": None,
                                      "error": "ChatGPT sign-in was declined."}

    asyncio.run(scenario())


def test_a_second_login_cancels_the_first_and_cancel_ends_the_attempt(tmp_path, fake_auth):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            await client.post("/api/ai/chatgpt/login", json={})
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            state = await (await client.get("/api/ai/chatgpt")).json()
            assert state["login"]["active"] is True
            await client.post("/api/ai/chatgpt/login", json={})
            await asyncio.sleep(0.05)
            assert fake_auth.attempts[0].cancelled and not fake_auth.attempts[1].cancelled
            state = await (await client.get("/api/ai/chatgpt")).json()
            assert state["login"]["active"] is True                     # the second attempt is still running
            resp = await client.post("/api/ai/chatgpt/cancel", json={})
            data = await resp.json()
            assert resp.status == 200 and data["cancelled"] is True
            assert fake_auth.attempts[1].cancelled
            await asyncio.sleep(0.05)
            state = await (await client.get("/api/ai/chatgpt")).json()
            assert state["login"]["active"] is False and state["login"]["error"]
            assert "cancelled" in state["login"]["error"] or "abgebrochen" in state["login"]["error"]

    asyncio.run(scenario())


def test_auth_errors_answer_with_json_and_status(tmp_path, fake_auth):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            fake_auth.start_error = AuthError("Port 1455 is already in use.", "port_in_use")
            resp = await client.post("/api/ai/chatgpt/login", json={})
            assert resp.status == 400 and await resp.json() == {"error": "Port 1455 is already in use."}

            fake_auth.start_error = AuthError("ChatGPT sign-in is not set up.", "not_configured", 503)
            resp = await client.post("/api/ai/chatgpt/login", json={})
            assert resp.status == 503 and await resp.json() == {"error": "ChatGPT sign-in is not set up."}
            fake_auth.start_error = None

            fake_auth.logout_error = AuthError("Unknown ChatGPT profile.", "unknown_profile")
            resp = await client.post("/api/ai/chatgpt/logout", json={"profile": "p00000000"})
            assert resp.status == 400 and await resp.json() == {"error": "Unknown ChatGPT profile."}
            fake_auth.logout_error = None

            resp = await client.post("/api/ai/chatgpt/logout", json={"profile": 7})
            assert resp.status == 400 and "error" in await resp.json()
            resp = await client.post("/api/ai/chatgpt/logout", data=b"not json")
            assert resp.status == 400
            resp = await client.post("/api/ai/chatgpt/login", json={"profile": 7})
            assert resp.status == 400 and "error" in await resp.json()

            saved = openai_oauth._manager
            try:
                openai_oauth._manager = None        # what manager() raises before the server configured it
                resp = await client.get("/api/ai/chatgpt")
                assert resp.status == 400 and (await resp.json())["error"]
            finally:
                openai_oauth._manager = saved

    asyncio.run(scenario())


def test_logout_reports_the_revocation(tmp_path, fake_auth):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/ai/chatgpt/logout", json={"profile": "p12ab34cd"})
            assert resp.status == 200 and await resp.json() == {"revoked": True}
            fake_auth.revoked = False
            resp = await client.post("/api/ai/chatgpt/logout", json={"profile": "p12ab34cd"})
            assert await resp.json() == {"revoked": False}
            assert fake_auth.logouts == ["p12ab34cd", "p12ab34cd"]

    asyncio.run(scenario())


def test_two_quick_sign_ins_do_not_collide_on_the_port(tmp_path, fake_auth):
    """Two clicks within the discovery fetch: the second waits for the first start, then cancels it."""
    original = fake_auth.start_login

    async def slow_start(profile_id=None, *, port=openai_oauth.DEFAULT_PORT):
        if any(not a.done for a in fake_auth.attempts):
            raise AuthError("The port is in use.", "port_in_use")      # what a second listener on 1455 would get
        await asyncio.sleep(0.05)                                     # the discovery fetch
        return await original(profile_id, port=port)

    fake_auth.start_login = slow_start

    async def scenario():
        hub = Hub(tmp_path)
        urls = await asyncio.gather(hub.start_chatgpt_login(), hub.start_chatgpt_login())
        assert len(urls) == 2 and len(fake_auth.attempts) == 2
        assert fake_auth.attempts[0].cancelled and not fake_auth.attempts[1].cancelled
        assert hub.cancel_chatgpt_login() is True
        await asyncio.sleep(0.05)

    asyncio.run(scenario())


def test_the_real_manager_attempt_is_started_and_cancelled_in_the_background(tmp_path, monkeypatch):
    """The Hub's own sign-in methods with the real ChatGPTAuth: discovery faked, nothing goes to the network."""
    from ampi.openai_oauth import ChatGPTAuth

    async def discovery(self):
        return {"authorization_endpoint": f"{self.issuer}/authorize", "token_endpoint": f"{self.issuer}/token"}

    monkeypatch.setattr(ChatGPTAuth, "_fetch_discovery", discovery)
    # a free port, as in test_openai_oauth.py: two suites at once (or a sign-in on this computer) hold 1455
    monkeypatch.setattr(openai_oauth, "DEFAULT_PORT", 0)

    async def scenario():
        hub = Hub(tmp_path)
        url = await hub.start_chatgpt_login(None)
        assert url.startswith(f"{openai_oauth.ISSUER}/authorize?") and "state=" in url
        assert hub.chatgpt_login_status()["active"] is True
        assert hub.chatgpt_login_status()["profile"] is None
        hub.cancel_chatgpt_login()
        await asyncio.sleep(0.05)
        status = hub.chatgpt_login_status()
        assert status["active"] is False and status["result"] is None and status["error"]
        assert hub.cancel_chatgpt_login() is False

    asyncio.run(scenario())


def test_the_login_url_and_tokens_never_reach_the_log(tmp_path, fake_auth, caplog):
    async def scenario():
        hub = Hub(tmp_path)
        with caplog.at_level(logging.DEBUG):
            async with TestClient(TestServer(create_app(hub))) as client:
                await client.post("/api/ai/chatgpt/login", json={})
                await asyncio.sleep(0)
                fake_auth.attempts[0].finish("p99ff00aa")
                await asyncio.sleep(0.05)
                await client.post("/api/ai/chatgpt/logout", json={"profile": "p12ab34cd"})

    asyncio.run(scenario())
    text = caplog.text
    assert "secret-state" not in text and "auth.example.invalid" not in text
    assert "secret-value" not in text


def test_the_monitoring_token_cannot_read_the_chatgpt_accounts(tmp_path, fake_auth):
    assert "/api/ai/chatgpt" in READ_ONLY_DENIED

    async def scenario():
        hub = Hub(tmp_path)
        hub.config.update({"server": {"access_token": "full-token-123", "read_token": "read-token-456"}})
        async with TestClient(TestServer(create_app(hub))) as client:
            read = {"Authorization": "Bearer read-token-456"}
            full = {"Authorization": "Bearer full-token-123"}
            assert (await client.get("/api/ai/chatgpt", headers=read)).status == 403
            assert (await client.get("/api/ai/chatgpt", headers=full)).status == 200
            assert (await client.post("/api/ai/chatgpt/login", json={}, headers=read)).status == 403
            assert (await client.post("/api/ai/chatgpt/logout", json={"profile": "p12ab34cd"},
                                      headers=read)).status == 403

    asyncio.run(scenario())


# --- Config -------------------------------------------------------------------
def test_the_chatgpt_plan_provider_keeps_its_two_fields():
    provider = normalize_provider({"kind": "chatgpt_plan", "profile": " p12ab34cd ", "model": " gpt-5.1 ",
                                   "api_key": "sk-x", "base_url": "http://localhost:1/v1"}, set())
    assert provider == {"id": provider["id"], "name": "ChatGPT", "kind": "chatgpt_plan", "enabled": True,
                        "profile": "p12ab34cd", "model": "gpt-5.1"}


# --- CLI ----------------------------------------------------------------------
def test_cli_import_and_status(tmp_path, monkeypatch, capsys):
    from ampi.__main__ import main

    data = tmp_path / "data"
    export = tmp_path / "chatgpt.json"
    export.write_text(export_text(), encoding="utf-8")

    with pytest.raises(SystemExit) as code:
        main(["auth", "chatgpt", "status", "--data", str(data)])
    assert code.value.code == 1
    assert "No ChatGPT account is saved" in capsys.readouterr().out

    with pytest.raises(SystemExit) as code:
        main(["auth", "chatgpt", "import", str(export), "--data", str(data)])
    assert code.value.code == 0
    out = capsys.readouterr().out
    assert "p12ab34cd" in out and "user@example.invalid" in out
    assert "secret-value" not in out
    saved = data / "auth" / "chatgpt" / "profiles" / "p12ab34cd.json"
    assert saved.is_file()
    assert saved.read_text(encoding="utf-8").count("refresh-secret-value") == 1

    with pytest.raises(SystemExit) as code:
        main(["auth", "chatgpt", "status", "--data", str(data)])
    assert code.value.code == 0
    out = capsys.readouterr().out
    assert "p12ab34cd" in out and "user@example.invalid" in out and "plan usage allowed" in out
    assert "secret-value" not in out


def test_cli_import_rejects_a_bad_file(tmp_path, capsys):
    from ampi.__main__ import main

    data = tmp_path / "data"
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    with pytest.raises(SystemExit) as code:
        main(["auth", "chatgpt", "import", str(bad), "--data", str(data)])
    assert code.value.code == 1
    assert "Import failed" in capsys.readouterr().out
    with pytest.raises(SystemExit) as code:
        main(["auth", "chatgpt", "import", str(tmp_path / "missing.json"), "--data", str(data)])
    assert code.value.code == 1
    assert "Cannot read" in capsys.readouterr().out


def test_cli_logout_signs_the_account_out(tmp_path, capsys, monkeypatch):
    from ampi.__main__ import main
    from ampi.openai_oauth import ChatGPTAuth

    data = tmp_path / "data"
    export = tmp_path / "chatgpt.json"
    export.write_text(export_text(), encoding="utf-8")
    with pytest.raises(SystemExit):
        main(["auth", "chatgpt", "import", str(export), "--data", str(data)])
    capsys.readouterr()

    async def no_revocation(self):
        raise AuthError("ChatGPT sign-in is currently unavailable.", "unavailable")

    # no network to the issuer: the refresh token cannot be revoked, the local tokens are cleared all the same
    monkeypatch.setattr(ChatGPTAuth, "_fetch_discovery", no_revocation)
    with pytest.raises(SystemExit) as code:
        main(["auth", "chatgpt", "logout", "p12ab34cd", "--data", str(data)])
    assert code.value.code == 0
    assert "Signed out p12ab34cd" in capsys.readouterr().out
    with pytest.raises(SystemExit) as code:
        main(["auth", "chatgpt", "status", "--data", str(data)])
    assert "signed out" in capsys.readouterr().out
    with pytest.raises(SystemExit) as code:
        main(["auth", "chatgpt", "logout", "p00000000", "--data", str(data)])
    assert code.value.code == 1


def test_a_profile_copied_in_while_running_is_seen_without_restart(tmp_path):
    """The CLI imports into the data folder while the server runs: the manager reads its files every time."""
    folder = tmp_path / "auth" / "chatgpt"
    server_auth = openai_oauth.ChatGPTAuth(folder)
    assert server_auth.profiles() == []
    cli_auth = openai_oauth.ChatGPTAuth(folder)
    profile_id = cli_auth.import_profile(export_text())
    assert [p["id"] for p in server_auth.profiles()] == [profile_id]
    token = asyncio.run(server_auth.access_token(profile_id))
    assert token == "access-secret-value"            # the token is valid until 2100: no refresh needed
    exported = json.loads(server_auth.export_profile(profile_id))
    assert exported["profile"]["id"] == profile_id and exported["profile"]["refresh_token"] == "refresh-secret-value"
    assert server_auth.profile(profile_id)["plan_usage"] is True


# --- Diagnose and exports never include the accounts ----------------------------
def test_diagnose_and_config_never_include_the_chatgpt_accounts(tmp_path):
    from ampi import diagnose

    (tmp_path / "auth" / "chatgpt" / "profiles").mkdir(parents=True)
    (tmp_path / "auth" / "chatgpt" / "profiles" / "p12ab34cd.json").write_text(json.dumps(FAKE_PROFILE),
                                                                                encoding="utf-8")
    (tmp_path / "auth" / "chatgpt" / "host.json").write_text(json.dumps({"host_id": "urn:uuid:x"}), encoding="utf-8")
    hub = Hub(tmp_path)
    public = json.dumps(hub.config.public())
    assert "refresh-secret-value" not in public and "access-secret-value" not in public
    assert "id-secret-value" not in public
    # the diagnose sanitizer removes tokens and e-mail addresses if they ever came by
    cleaned = diagnose.sanitize({"access_token": "access-secret-value", "refresh_token": "r",
                                 "email": "user@example.invalid", "id_token": "id-secret-value"})
    assert "access-secret-value" not in json.dumps(cleaned)
    assert "user@example.invalid" not in json.dumps(cleaned)
    assert "id-secret-value" not in json.dumps(cleaned)
    # the diagnose module never reads the data folder or the auth folder
    import inspect
    source = inspect.getsource(diagnose)
    assert "auth" not in source and "data_dir" not in source and "chatgpt" not in source
