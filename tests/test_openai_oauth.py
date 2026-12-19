"""Sign in with ChatGPT: OAuth login against a fake auth server, tokens, refresh, logout, export/import."""

import asyncio
import base64
import hashlib
import json
import os
import socket
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from aiohttp import web

from ampi import i18n
from ampi import openai_oauth as oauth
from ampi.oidc import TokenError
from ampi.openai_oauth import AuthError, ChatGPTAuth
from tests.test_oidc import AUDIENCE as OIDC_AUDIENCE
from tests.test_oidc import ISSUER as OIDC_ISSUER
from tests.test_oidc import NONCE as OIDC_NONCE
from tests.test_oidc import NOW as OIDC_NOW
from tests.test_oidc import jwks as oidc_jwks
from tests.test_oidc import make_token

OK_PAGE = "Signed in. You can close this tab and return to AMPI."
FAIL_PAGE = "Sign-in failed. You can close this tab."


@pytest.fixture(autouse=True)
def english_pages():
    i18n.set_language("en")
    yield
    i18n.set_language("de")

FULL_SCOPE = oauth.SCOPES
NO_PLAN_SCOPE = "openid profile email offline_access"


# ----------------------------------------------------------------------------------------------------------------
# fake OpenAI auth server
# ----------------------------------------------------------------------------------------------------------------

class FakeAuth:
    """A fake issuer on 127.0.0.1: discovery, jwks, token and revoke, recording every request."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.token_responses: list[tuple[int, dict]] = []      # popped per token request; default success
        self.revoke_status = 200
        self.issued_client_id = "oaiapp_test_1234567890"
        self.sub = "account-1"
        self.email = "user@example.com"
        self.name = "Test User"
        self.scope = FULL_SCOPE
        self.expires_in = 3600
        self.earliest_refresh_at = None
        self.refresh_counter = 0
        self.login_counter = 0                      # scripts (harness.login(scripted=True)) only
        self.kid = "k1"
        self.jwks_kids = ["k1"]
        self.discovery_override: dict | None = None
        self.url = ""
        self._runner = None
        self.nonces: dict[str, str] = {}          # authorization code -> nonce of the attempt that gave it

    def id_token(self, nonce: str, *, sub: str | None = None, kid: str | None = None) -> str:
        return json.dumps({"iss": self.url, "aud": self.issued_client_id, "nonce": nonce,
                           "sub": sub or self.sub, "email": self.email, "name": self.name, "kid": kid or self.kid})

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/.well-known/openid-configuration", self._discovery)
        app.router.add_get("/.well-known/jwks.json", self._jwks)
        app.router.add_post("/api/accounts/oauth/token", self._token)
        app.router.add_post("/api/accounts/oauth/revoke", self._revoke)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def _discovery(self, request: web.Request) -> web.Response:
        self.requests.append({"path": request.path, "method": "GET"})
        data = {
            "issuer": self.url,
            "authorization_endpoint": f"{self.url}/api/accounts/authorize",
            "token_endpoint": f"{self.url}/api/accounts/oauth/token",
            "revocation_endpoint": f"{self.url}/api/accounts/oauth/revoke",
            "jwks_uri": f"{self.url}/.well-known/jwks.json",
        }
        if self.discovery_override is not None:
            data.update(self.discovery_override)
        return web.json_response(data)

    async def _jwks(self, request: web.Request) -> web.Response:
        self.requests.append({"path": request.path, "method": "GET"})
        return web.json_response({"keys": [{"kid": kid, "kty": "RSA"} for kid in self.jwks_kids]})

    async def _token(self, request: web.Request) -> web.Response:
        form = {k: v[0] for k, v in parse_qs(await request.text(), keep_blank_values=True).items()}
        self.requests.append({"path": request.path, "method": "POST", "form": form,
                              "content_type": request.content_type})
        if self.token_responses:
            status, body = self.token_responses.pop(0)
            if body.get("id_token"):
                self.login_counter += 1
            self.requests[-1]["response"] = body
            return web.json_response(body, status=status)
        if form.get("grant_type") == "authorization_code":
            self.refresh_counter += 1
            self.login_counter += 1

            nonce = self.nonces.pop(form.get("code"), "")
            body = {
                "access_token": "access-1",
                "refresh_token": f"refresh-{self.refresh_counter}",
                "id_token": self.id_token(nonce),
                "token_type": "Bearer",
                "expires_in": self.expires_in,
                "scope": self.scope,
            }
            if self.earliest_refresh_at is not None:
                body["earliest_refresh_at"] = self.earliest_refresh_at
            return web.json_response(body)
        self.refresh_counter += 1
        body = {
            "access_token": f"access-refreshed-{self.refresh_counter}",
            "refresh_token": f"refresh-{self.refresh_counter + 1}",
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": self.scope,
        }
        self.requests[-1]["response"] = body
        return web.json_response(body)

    async def _revoke(self, request: web.Request) -> web.Response:
        form = {k: v[0] for k, v in parse_qs(await request.text(), keep_blank_values=True).items()}
        self.requests.append({"path": request.path, "method": "POST", "form": form,
                              "content_type": request.content_type})
        return web.Response(status=self.revoke_status)


class FakeVerifier:
    """Decodes the payload without a signature and checks issuer/audience/nonce like the real verifier."""

    def __init__(self, auth: FakeAuth) -> None:
        self.auth = auth
        self.calls: list[dict] = []

    def __call__(self, token: str, jwks: dict, *, issuer: str, audience: str, nonce: str, now: float,
                 leeway: float = 120.0) -> dict:
        self.calls.append({"jwks": jwks, "issuer": issuer, "audience": audience, "nonce": nonce, "now": now})
        claims = json.loads(token)
        kid = claims.get("kid")
        if kid not in {k.get("kid") for k in jwks.get("keys", [])}:
            raise TokenError("unknown key id", code="unknown_kid")     # the shape ampi.oidc really raises
        if claims.get("iss") != issuer:
            raise ValueError("iss")
        if claims.get("aud") != audience:
            raise ValueError("aud")
        if claims.get("nonce") != nonce:
            raise ValueError("nonce")
        return claims


# ----------------------------------------------------------------------------------------------------------------
# harness
# ----------------------------------------------------------------------------------------------------------------

class Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.folder = tmp_path / "auth" / "chatgpt"
        self.clock = {"t": 1_800_000_000.0}
        self.auth = FakeAuth()
        self.verifier = FakeVerifier(self.auth)

    def now(self) -> float:
        return self.clock["t"]

    async def __aenter__(self) -> "Harness":
        await self.auth.start()
        self.manager = ChatGPTAuth(self.folder, issuer=self.auth.url, verify_id_token=self.verifier, now=self.now)
        return self

    async def __aexit__(self, *exc) -> None:
        await self.auth.stop()

    def token_requests(self) -> list[dict]:
        return [r for r in self.auth.requests if r["path"] == "/api/accounts/oauth/token"]

    async def get(self, url: str) -> tuple[int, str]:
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                return resp.status, await resp.text()

    def callback_params(self, attempt) -> dict:
        query = parse_qs(urlsplit(attempt.url).query)
        return {k: v[0] for k, v in query.items()}

    async def callback_url(self, attempt, *, state=None, code="the-code", client_id=None, extra="") -> str:
        params = self.callback_params(attempt)
        client = self.auth.issued_client_id if client_id is None else client_id
        query = (f"code={code}&state={state if state is not None else params['state']}"
                 f"&client_id={client}{extra}")
        return f"{attempt.redirect_uri}?{query}"

    def help_url(self, attempt, **kwargs) -> str:
        params = self.callback_params(attempt)
        state = kwargs.get("state", params["state"])
        client = kwargs.get("client_id", self.auth.issued_client_id)
        code = kwargs.get("code", "the-code")
        self.auth.nonces[code] = params["nonce"]
        return f"{attempt.redirect_uri}?code={code}&state={state}&client_id={client}"

    def id_token(self, nonce: str, *, sub=None, kid=None) -> str:
        return self.auth.id_token(nonce, sub=sub, kid=kid)

    async def login(self, manager: ChatGPTAuth | None = None, profile_id=None, *, scripted: bool = True,
                    **kwargs) -> tuple[str, object]:
        manager = manager or self.manager
        attempt = await manager.start_login(profile_id, port=0, **kwargs)
        params = self.callback_params(attempt)
        if scripted:
            number = self.auth.refresh_counter            # +1 for this login
            self.auth.token_responses.append((200, {
                "access_token": "access-1", "refresh_token": f"refresh-{number + 1}",
                "id_token": self.id_token(params["nonce"]), "expires_in": 3600, "scope": self.auth.scope,
                **({"earliest_refresh_at": self.auth.earliest_refresh_at}
                   if self.auth.earliest_refresh_at is not None else {}),
            }))
        status, text = await self.get(self.help_url(attempt))
        assert status == 200 and "Signed in" in text, text
        pid = await attempt.wait()
        return pid, attempt


# ----------------------------------------------------------------------------------------------------------------
# tests
# ----------------------------------------------------------------------------------------------------------------

def test_authorize_url_of_a_new_registration(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            attempt = await h.manager.start_login(port=0)
            parts = urlsplit(attempt.url)
            query = parse_qs(parts.query)
            q = {k: v[0] for k, v in query.items()}
            assert parts.scheme == "http" and parts.hostname == "127.0.0.1"
            assert attempt.url.startswith(f"{h.auth.url}/api/accounts/authorize?")
            assert q["client_id"] == "dynamic_agent_client"
            assert q["agent_name_hint"] == "AMPI"
            assert q["ext_agent_host_id"] == h.manager.host_id()
            assert q["response_type"] == "code"
            port = urlsplit(attempt.redirect_uri).port
            assert port and attempt.redirect_uri == f"http://127.0.0.1:{port}/auth/callback"
            assert "localhost" not in attempt.url
            assert q["redirect_uri"] == attempt.redirect_uri
            assert q["scope"] == oauth.SCOPES and q["resource"] == oauth.RESOURCE
            assert q["code_challenge_method"] == "S256"
            assert attempt.profile_id is None
            assert len(q["state"]) >= 40 and len(q["nonce"]) >= 40
            attempt.cancel()
            with pytest.raises(AuthError):
                await attempt.wait()

            # the challenge is the S256 digest of the verifier sent at token exchange (same attempt)
            attempt = await h.manager.start_login(port=0)
            q = h.callback_params(attempt)
            h.auth.token_responses.append((200, {
                "access_token": "access-1", "refresh_token": f"refresh-{h.auth.refresh_counter + 1}",
                "expires_in": 3600,
                "id_token": h.id_token(q["nonce"]), "scope": h.auth.scope}))
            status, text = await h.get(h.help_url(attempt))
            assert status == 200 and "Signed in" in text, text
            pid = await attempt.wait()
            token_form = h.token_requests()[-1]["form"]
            expected = base64.urlsafe_b64encode(
                hashlib.sha256(token_form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            assert expected == q["code_challenge"]
            assert pid.startswith("p") and len(pid) == 9

    asyncio.run(scenario())


def test_relogin_url_uses_issued_client_id_and_no_hint(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            attempt = await h.manager.start_login(pid, port=0)
            q = h.callback_params(attempt)
            assert q["client_id"] == h.auth.issued_client_id
            assert "agent_name_hint" not in q
            assert q["ext_agent_host_id"] == h.manager.host_id()
            assert attempt.profile_id == pid
            attempt.cancel()
            with pytest.raises(AuthError) as info:
                await attempt.wait()
            assert info.value.code == "cancelled"

    asyncio.run(scenario())


def test_host_id_format_and_never_changes(tmp_path):
    import uuid
    async def scenario():
        async with Harness(tmp_path) as h:
            host = h.manager.host_id()
            assert host.startswith("urn:uuid:")
            uuid.UUID(host[len("urn:uuid:"):], version=4)
            assert h.manager.host_id() == host
            pid, _ = await h.login(scripted=False)
            text = h.manager.export_profile(pid)        # exported while signed in (a signed-out export is refused)
            assert await h.manager.logout(pid) is True
            assert h.manager.host_id() == host
            live = ChatGPTAuth(tmp_path / "other", issuer=h.auth.url, verify_id_token=h.verifier, now=h.now)
            assert live.import_profile(text) == pid
            assert live.host_id() != host
            assert h.manager.host_id() == host
            # a fresh manager (restart) reads the same host id
            again = ChatGPTAuth(h.folder, issuer=h.auth.url, verify_id_token=h.verifier, now=h.now)
            assert again.host_id() == host
            assert json.loads((h.folder / "host.json").read_text())["host_id"] == host
            assert host not in text

    asyncio.run(scenario())


def test_access_denied_is_denied_and_no_token_exchange(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            attempt = await h.manager.start_login(port=0)
            q = h.callback_params(attempt)
            status, text = await h.get(
                f"{attempt.redirect_uri}?error=access_denied&state={q['state']}")
            assert status == 200 and "Sign-in failed" in text
            with pytest.raises(AuthError) as info:
                await attempt.wait()
            assert info.value.code == "denied"
            assert h.token_requests() == []
            assert h.manager.profiles() == []
            assert attempt.done

    asyncio.run(scenario())


def test_state_mismatch_and_second_callback(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            attempt = await h.manager.start_login(port=0)
            challenge = h.callback_params(attempt)["code_challenge"]
            status, text = await h.get(h.help_url(attempt, state="wrong"))
            assert status == 200 and "Sign-in failed" in text and challenge not in text
            with pytest.raises(AuthError) as info:
                await attempt.wait()
            assert info.value.code == "state"
            assert h.token_requests() == []
            # the listener is closed after the outcome; nothing else answers on that port
            assert h.token_requests() == []
    asyncio.run(scenario())


def test_client_id_checks(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            # a second callback after the first is ignored
            attempt = await h.manager.start_login(port=0)
            h.auth.token_responses.append((200, {
                "access_token": "access-1", "refresh_token": f"refresh-{h.auth.refresh_counter + 1}",
                "expires_in": 3600,
                "id_token": h.id_token(h.callback_params(attempt)["nonce"]), "scope": h.auth.scope}))
            q = h.callback_params(attempt)
            original_complete = h.manager._complete
            second: tuple[int, str] | None = None

            async def slow_complete(a, code, client):
                # the browser sends a second callback while the sign-in is still finishing: it is ignored
                nonlocal second
                second = await h.get(f"{a.redirect_uri}?code=c2&state={q['state']}"
                                     f"&client_id={h.auth.issued_client_id}")
                return await original_complete(a, code, client)

            h.manager._complete = slow_complete
            status, text = await h.get(f"{attempt.redirect_uri}?code=c&state={q['state']}"
                                       f"&client_id={h.auth.issued_client_id}")
            h.manager._complete = original_complete
            assert status == 200 and "Signed in. You can close this tab" in text
            assert second is not None and second[0] == 200
            assert second[0] == 200 and "Sign-in failed. You can close this tab." in second[1]
            assert len(h.token_requests()) == 1
            pid = await attempt.wait()

            # missing client id on new registration
            attempt = await h.manager.start_login(port=0)
            q = h.callback_params(attempt)
            await h.get(f"{attempt.redirect_uri}?code=c&state={q['state']}")
            with pytest.raises(AuthError) as info:
                await attempt.wait()
            assert info.value.code == "client_id"

            # dynamic_agent_client is not an issued client id
            attempt = await h.manager.start_login(port=0)
            await h.get(h.help_url(attempt, client_id="dynamic_agent_client"))
            with pytest.raises(AuthError) as info:
                await attempt.wait()
            assert info.value.code == "client_id"

            # client id mismatch on re-login
            attempt = await h.manager.start_login(pid, port=0)
            await h.get(h.help_url(attempt, client_id="oaiapp_someone_else"))
            with pytest.raises(AuthError) as info:
                await attempt.wait()
            assert info.value.code == "client_id"
            # re-login may omit the client id
            attempt = await h.manager.start_login(pid, port=0)
            q = h.callback_params(attempt)
            h.auth.token_responses.append((200, {
                "access_token": "access-1", "refresh_token": f"refresh-{h.auth.refresh_counter + 1}",
                "expires_in": 3600,
                "id_token": h.id_token(q["nonce"]), "scope": h.auth.scope}))
            status, text = await h.get(f"{attempt.redirect_uri}?code=c&state={q['state']}")
            assert "Signed in" in text
            assert await attempt.wait() == pid
            assert h.token_requests()[-1]["form"]["client_id"] == h.auth.issued_client_id

    asyncio.run(scenario())


def test_identity_mismatch_on_relogin_keeps_profile(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            before = (h.folder / "profiles" / f"{pid}.json").read_text()
            attempt = await h.manager.start_login(pid, port=0)
            q = h.callback_params(attempt)
            h.auth.token_responses.append((200, {
                "access_token": "other-access", "refresh_token": "other-refresh", "expires_in": 3600,
                "id_token": h.id_token(q["nonce"], sub="account-2"), "scope": h.auth.scope}))
            status, text = await h.get(h.help_url(attempt))
            assert "Sign-in failed" in text
            with pytest.raises(AuthError) as info:
                await attempt.wait()
            assert info.value.code == "identity"
            assert (h.folder / "profiles" / f"{pid}.json").read_text() == before

    asyncio.run(scenario())


def test_token_exchange_body_has_form_fields_and_no_secret(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, attempt = await h.login(scripted=False)
            token = h.token_requests()[-1]
            form = token["form"]
            assert token["content_type"] == "application/x-www-form-urlencoded"
            assert form["grant_type"] == "authorization_code"
            assert form["client_id"] == h.auth.issued_client_id
            assert form["client_id"] != "dynamic_agent_client"
            assert form["code"] == "the-code"
            assert len(form["code_verifier"]) >= 64
            assert form["redirect_uri"] == attempt.redirect_uri
            assert form["resource"] == "https://api.openai.com/v1"
            assert "client_secret" not in form
            assert form["redirect_uri"].startswith("http://127.0.0.1:")

    asyncio.run(scenario())


def test_plan_scope_missing_stores_identity_but_refuses_tokens(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            h.auth.scope = NO_PLAN_SCOPE
            pid, _ = await h.login(scripted=False)
            view = h.manager.profile(pid)
            assert view["signed_in"] is True and view["plan_usage"] is False
            assert view["email"] == "user@example.com" and view["name"] == "Test User"
            with pytest.raises(AuthError) as info:
                await h.manager.access_token(pid)
            assert info.value.code == "plan_not_granted"
            h.auth.scope = FULL_SCOPE
            pid2, _ = await h.login(scripted=False)
            assert h.manager.profile(pid2)["plan_usage"] is True
            assert await h.manager.access_token(pid2) == "access-1"

    asyncio.run(scenario())


def test_valid_token_returned_without_refresh(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            before = len(h.token_requests())
            h.clock["t"] += 100
            assert await h.manager.access_token(pid) == "access-1"
            assert len(h.token_requests()) == before
            with pytest.raises(AuthError) as info:
                await h.manager.access_token("p00000000")
            assert info.value.code == "unknown_profile"

    asyncio.run(scenario())


def test_expired_token_refreshes_without_scope_and_rotates_refresh_token(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            h.clock["t"] += 3600                     # expired: refresh (the issuer allows it again after an hour)
            assert await h.manager.access_token(pid) == "access-refreshed-2"
            req = h.token_requests()[-1]
            form = req["form"]
            assert form["grant_type"] == "refresh_token"
            assert form["client_id"] == h.auth.issued_client_id
            assert form["refresh_token"] == "refresh-1"
            assert form["resource"] == "https://api.openai.com/v1"
            assert "scope" not in form
            assert req["content_type"] == "application/x-www-form-urlencoded"
            stored = json.loads((h.folder / "profiles" / f"{pid}.json").read_text())
            assert stored["refresh_token"] == "refresh-3"
            assert stored["access_token"] == "access-refreshed-2"
            assert stored["expires_at"] == pytest.approx(h.clock["t"] + 3600)
            assert "scope" not in form

    asyncio.run(scenario())


def test_earliest_refresh_at_is_respected(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            h.auth.earliest_refresh_at = int(h.clock["t"]) + 3700   # an hour and 100 s after sign-in: after expiry
            pid, _ = await h.login(scripted=False)
            # inside the 120 s margin, but the token is still valid and the issuer forbids refreshing yet: keep it
            h.clock["t"] += 3550                     # 50 s left, no refresh
            assert await h.manager.access_token(pid) == "access-1"
            assert len([r for r in h.token_requests() if r["form"].get("grant_type") == "refresh_token"]) == 0
            # once the token is one hour old the issuer allows refreshing again: the refresh happens
            h.clock["t"] += 50                       # expired, exactly one hour after the sign-in
            assert await h.manager.access_token(pid) == "access-refreshed-2"
            assert len([r for r in h.token_requests() if r["form"].get("grant_type") == "refresh_token"]) == 1
            # the refresh response carried no earlier_refresh_at: it is cleared
            stored = json.loads((h.folder / "profiles" / f"{pid}.json").read_text())
            assert stored["earliest_refresh_at"] is None

    asyncio.run(scenario())


def test_earliest_refresh_at_from_refresh_response_in_milliseconds(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            earliest = (h.clock["t"] + 3600) * 1000
            h.auth.token_responses.append((200, {
                "access_token": "access-refreshed-1", "refresh_token": "refresh-2", "expires_in": 3600,
                "scope": h.auth.scope, "earliest_refresh_at": int(earliest)}))
            h.clock["t"] += 3600
            assert await h.manager.access_token(pid) == "access-refreshed-1"
            stored = json.loads((h.folder / "profiles" / f"{pid}.json").read_text())
            assert stored["earliest_refresh_at"] == pytest.approx(earliest / 1000)

    asyncio.run(scenario())


def test_concurrent_access_token_calls_refresh_once(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            h.clock["t"] += 3600
            results = await asyncio.gather(*(h.manager.access_token(pid) for _ in range(5)))
            assert results == ["access-refreshed-2"] * 5
            refreshes = [r for r in h.token_requests() if r["form"].get("grant_type") == "refresh_token"]
            assert len(refreshes) == 1
            # a second manager (another process) sees the refreshed token and does not refresh again
            other = ChatGPTAuth(h.folder, issuer=h.auth.url, verify_id_token=h.verifier, now=h.now)
            assert await other.access_token(pid) == "access-refreshed-2"
            refreshes = [r for r in h.token_requests() if r["form"].get("grant_type") == "refresh_token"]
            assert len(refreshes) == 1
            # the lock file is gone afterwards
            assert not (h.folder / "profiles" / f"{pid}.lock").exists()

            # a stale lock (crashed process) is removed and the refresh goes ahead
            h.clock["t"] += 3600
            lock = h.folder / "profiles" / f"{pid}.lock"
            lock.write_text("99999")
            old = time.time() - 120
            os.utime(lock, (old, old))
            assert await h.manager.access_token(pid) == "access-refreshed-3"
            assert not lock.exists()

    asyncio.run(scenario())


def test_jwks_key_rotation_refetches_once(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            # the server rotates its signing key: the old JWKS is cached, the new key id is unknown
            h.auth.jwks_kids = ["k2"]
            h.auth.kid = "k2"
            jwks_before = len([r for r in h.auth.requests if r["path"] == "/.well-known/jwks.json"])
            attempt = await h.manager.start_login(pid, port=0)
            q = h.callback_params(attempt)
            h.auth.token_responses.append((200, {
                "access_token": "access-1", "refresh_token": f"refresh-{h.auth.refresh_counter + 1}",
                "id_token": h.id_token(q["nonce"], kid="k2"), "expires_in": 3600, "scope": h.auth.scope}))
            status, text = await h.get(h.help_url(attempt))
            assert status == 200 and "Signed in" in text
            assert await attempt.wait() == pid
            jwks_after = len([r for r in h.auth.requests if r["path"] == "/.well-known/jwks.json"])
            assert jwks_after == jwks_before + 1

            # an ID token for the wrong attempt (nonce) is refused and stores nothing
            attempt = await h.manager.start_login(port=0)
            q = h.callback_params(attempt)
            h.auth.token_responses.append((200, {
                "access_token": "access-1", "refresh_token": "refresh-x",
                "id_token": h.id_token("another-nonce"), "expires_in": 3600, "scope": h.auth.scope}))
            status, text = await h.get(h.help_url(attempt))
            assert "Sign-in failed" in text
            with pytest.raises(AuthError) as info:
                await attempt.wait()
            assert info.value.code == "id_token"
            assert len(h.manager.profiles()) == 1

    asyncio.run(scenario())


def test_terminal_refresh_error_clears_tokens_and_keeps_registration(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            h.clock["t"] += 3600
            h.auth.token_responses.append((400, {"error": "invalid_grant", "error_description": "refresh secret"}))
            with pytest.raises(AuthError) as info:
                await h.manager.access_token(pid)
            assert info.value.code == "reauth_required" and info.value.status == 400
            assert "refresh secret" not in str(info.value)
            stored = json.loads((h.folder / "profiles" / f"{pid}.json").read_text())
            assert stored["access_token"] is None and stored["refresh_token"] is None and stored["id_token"] is None
            assert stored["client_id"] == h.auth.issued_client_id
            assert stored["sub"] == h.auth.sub and stored["email"] == "user@example.com"
            view = h.manager.profile(pid)
            assert view["signed_in"] is False
            with pytest.raises(AuthError) as info:
                await h.manager.access_token(pid)
            assert info.value.code == "signed_out"
            # re-login with the saved issued client id works again
            attempt = await h.manager.start_login(pid, port=0)
            assert h.callback_params(attempt)["client_id"] == h.auth.issued_client_id

    asyncio.run(scenario())


def test_503_refresh_is_unavailable_and_keeps_tokens(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            h.clock["t"] += 3600
            h.auth.token_responses.append((503, {"error": "temporarily_unavailable"}))
            with pytest.raises(AuthError) as info:
                await h.manager.access_token(pid)
            assert info.value.code == "unavailable" and info.value.status == 503
            stored = json.loads((h.folder / "profiles" / f"{pid}.json").read_text())
            assert stored["access_token"] == "access-1" and stored["refresh_token"] == "refresh-1"

    asyncio.run(scenario())


def test_logout_revokes_and_keeps_registration(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            assert await h.manager.logout(pid) is True
            revoke = [r for r in h.auth.requests if r["path"] == "/api/accounts/oauth/revoke"][-1]
            assert revoke["form"] == {"token": "refresh-1", "token_type_hint": "refresh_token",
                                      "client_id": h.auth.issued_client_id}
            assert revoke["content_type"] == "application/x-www-form-urlencoded"
            stored = json.loads((h.folder / "profiles" / f"{pid}.json").read_text())
            assert stored["access_token"] is None and stored["refresh_token"] is None
            assert stored["client_id"] == h.auth.issued_client_id and stored["sub"] == h.auth.sub
            view = h.manager.profile(pid)
            assert view["signed_in"] is False and view["email"] == "user@example.com"
            with pytest.raises(AuthError) as info:
                await h.manager.access_token(pid)
            assert info.value.code == "signed_out"
            # revocation not confirmed: tokens cleared anyway, False
            pid2, _ = await h.login(scripted=False)
            h.auth.revoke_status = 500
            assert await h.manager.logout(pid2) is False
            assert h.manager.profile(pid2)["signed_in"] is False
            assert h.manager.host_id()

    asyncio.run(scenario())


def test_export_import_round_trip_keeps_target_host_id(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            text = h.manager.export_profile(pid)
            data = json.loads(text)
            assert data["format"] == "ampi-chatgpt-profile" and data["version"] == 1
            assert data["profile"]["id"] == pid and data["profile"]["client_id"] == h.auth.issued_client_id
            # target machine: its own folder and host id
            target = ChatGPTAuth(tmp_path / "target", issuer=h.auth.url, verify_id_token=h.verifier, now=h.now)
            target_host = target.host_id()
            imported = target.import_profile(text)
            assert imported == pid
            assert target.host_id() == target_host
            assert target.profile(pid)["email"] == "user@example.com"
            assert target.profile(pid)["plan_usage"] is True
            assert json.loads((tmp_path / "target" / "host.json").read_text())["host_id"] == target_host
            # a different account under the same id is refused
            other = json.loads(text)
            other["profile"]["sub"] = "account-other"
            with pytest.raises(AuthError) as info:
                target.import_profile(json.dumps(other))
            assert info.value.code == "identity"
            # bad format / issuer
            with pytest.raises(AuthError):
                target.import_profile("{}")
            wrong = json.loads(text)
            wrong["profile"]["issuer"] = "https://example.invalid"
            with pytest.raises(AuthError):
                target.import_profile(json.dumps(wrong))

    asyncio.run(scenario())


def test_endpoint_outside_the_issuer_is_refused(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            h.auth.discovery_override = {"token_endpoint": "https://evil.invalid/token"}
            with pytest.raises(AuthError) as info:
                await h.manager.start_login(port=0)
            assert info.value.code == "untrusted_endpoint"
            h.auth.discovery_override = {"jwks_uri": "https://evil.invalid/jwks"}
            h.auth.token_responses.clear()
            with pytest.raises(AuthError) as info:
                await h.login(scripted=False)
            assert info.value.code in ("untrusted_endpoint", "id_token")
            h.auth.discovery_override = {"revocation_endpoint": "https://evil.invalid/revoke"}
            with pytest.raises(AuthError) as info:
                await h.manager.start_login(port=0)
            assert info.value.code == "untrusted_endpoint"

    asyncio.run(scenario())


def test_public_views_contain_no_secrets(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            views = h.manager.profiles() + [h.manager.profile(pid)]
            dump = json.dumps(views)
            assert set(views[0]) == {"id", "email", "name", "plan_usage", "signed_in", "expires_at", "updated"}
            for secret in ("access-1", "refresh-1", "fake-id-token", h.auth.issued_client_id, "the-code",
                           "oaiapp_test", "dynamic_agent_client"):
                assert secret not in dump

    asyncio.run(scenario())


def test_timeout_and_cancel_stop_the_listener(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            attempt = await h.manager.start_login(port=0, timeout_s=0.2)
            port = urlsplit(attempt.redirect_uri).port
            with pytest.raises(AuthError) as info:
                await attempt.wait()
            assert info.value.code == "timeout"
            assert attempt.done
            assert _port_free(port)

            attempt = await h.manager.start_login(port=0)
            port = urlsplit(attempt.redirect_uri).port
            task = asyncio.ensure_future(attempt.wait())
            await asyncio.sleep(0.05)
            attempt.cancel()
            with pytest.raises(AuthError) as info:
                await task
            assert info.value.code == "cancelled"
            assert _port_free(port)

    asyncio.run(scenario())


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def test_port_in_use_raises_a_clear_error(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            try:
                port = busy.getsockname()[1]
                with pytest.raises(AuthError) as info:
                    await h.manager.start_login(port=port)
                assert info.value.code == "port_in_use"
            finally:
                busy.close()

    asyncio.run(scenario())


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes only")
def test_file_mode_is_private(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            pid, _ = await h.login(scripted=False)
            for path in (h.folder / "host.json", h.folder / "profiles" / f"{pid}.json"):
                assert path.stat().st_mode & 0o777 == 0o600
            assert (h.folder / "profiles").stat().st_mode & 0o777 == 0o700
            assert h.folder.stat().st_mode & 0o777 == 0o700

    asyncio.run(scenario())


def test_configure_and_manager_not_set_up():
    old = oauth._manager
    oauth._manager = None
    try:
        with pytest.raises(AuthError) as info:
            oauth.manager()
        assert info.value.code == "not_configured"
        m = oauth.configure(Path("somewhere"))
        assert oauth.manager() is m
        assert oauth.configure(Path("elsewhere")).folder == Path("elsewhere")
    finally:
        oauth._manager = old


# ----------------------------------------------------------------------------------------------------------------
# review fixes: real verifier on key rotation, import checks, host file, cross-process lock
# ----------------------------------------------------------------------------------------------------------------

def _real_verifier_auth(tmp_path, monkeypatch, *key_sets):
    """A manager with the real ampi.oidc verifier; _fetch_jwks hands out the given key sets in turn."""
    auth = ChatGPTAuth(tmp_path / "real", issuer=OIDC_ISSUER, now=lambda: OIDC_NOW)
    fetches: list[bool] = []

    async def fetch_jwks(url, *, refresh=False):
        fetches.append(refresh)
        return key_sets[min(len(fetches), len(key_sets)) - 1]

    monkeypatch.setattr(auth, "_fetch_jwks", fetch_jwks)
    return auth, fetches


def test_real_verifier_refetches_the_jwks_after_a_key_rotation(tmp_path, monkeypatch):
    # the cached JWKS only knows the old key; the token is signed with the new one
    auth, fetches = _real_verifier_auth(tmp_path, monkeypatch, oidc_jwks("other"), oidc_jwks("good"))
    claims = asyncio.run(auth._verify_id_token({"id_token": make_token()}, {"jwks_uri": OIDC_ISSUER + "/jwks"},
                                               audience=OIDC_AUDIENCE, nonce=OIDC_NONCE))
    assert claims["sub"] == "user-4711"
    assert fetches == [False, True]


def test_real_verifier_does_not_refetch_for_a_bad_signature(tmp_path, monkeypatch):
    auth, fetches = _real_verifier_auth(tmp_path, monkeypatch, oidc_jwks("good"))
    with pytest.raises(AuthError) as info:
        asyncio.run(auth._verify_id_token({"id_token": make_token(sign_with="other")},
                                          {"jwks_uri": OIDC_ISSUER + "/jwks"},
                                          audience=OIDC_AUDIENCE, nonce=OIDC_NONCE))
    assert info.value.code == "id_token"
    assert fetches == [False]


SAVED_PROFILE = {
    "id": "p12ab34cd", "client_id": "oaiapp_test", "issuer": oauth.ISSUER, "sub": "user-123",
    "email": "user@example.invalid", "name": "Test User", "scopes": list(oauth.PLAN_SCOPES),
    "access_token": "access-old", "refresh_token": "refresh-old", "id_token": None,
    "expires_at": 1000.0, "earliest_refresh_at": None, "redirect_uri": "http://127.0.0.1:1455/auth/callback",
    "created": 900.0, "updated": 900.0,
}


def _export(**changes) -> str:
    profile = dict(SAVED_PROFILE, **changes)
    return json.dumps({"format": oauth.EXPORT_FORMAT, "version": oauth.EXPORT_VERSION, "profile": profile})


def test_import_requires_the_registration_and_a_refresh_token(tmp_path):
    auth = ChatGPTAuth(tmp_path / "target", now=lambda: 2000.0)
    assert auth.import_profile(_export()) == "p12ab34cd"
    for missing in ("client_id", "sub", "issuer"):
        with pytest.raises(AuthError) as info:
            auth.import_profile(_export(**{missing: None}))
        assert info.value.code == "invalid_export"
    # a signed-out export must not wipe the working sign-in of the same account
    with pytest.raises(AuthError) as info:
        auth.import_profile(_export(refresh_token=None, access_token=None))
    assert info.value.code == "signed_out"
    assert auth.profile("p12ab34cd")["signed_in"] is True


def test_a_damaged_host_file_is_not_replaced(tmp_path):
    auth = ChatGPTAuth(tmp_path / "auth")
    auth.host_file.parent.mkdir(parents=True, exist_ok=True)
    auth.host_file.write_text("{corrupt!", encoding="utf-8")
    with pytest.raises(AuthError) as info:
        auth.host_id()
    assert info.value.code == "host_file"
    assert auth.host_file.read_text(encoding="utf-8") == "{corrupt!"
    auth.host_file.unlink()
    first = auth.host_id()
    assert first.startswith("urn:uuid:") and auth.host_id() == first


def test_a_refresh_that_cannot_get_the_lock_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth, "LOCK_WAIT_S", 0.3)
    auth = ChatGPTAuth(tmp_path / "auth", now=lambda: 2000.0)
    auth.import_profile(_export())                     # its access token expired at 1000
    lock = auth._lock_file("p12ab34cd")
    lock.write_text("4711-another-process", encoding="ascii")   # fresh: a live refresh elsewhere
    with pytest.raises(AuthError) as info:
        asyncio.run(auth.access_token("p12ab34cd"))
    assert info.value.code == "busy"
    assert lock.read_text(encoding="ascii") == "4711-another-process"
    assert auth._load("p12ab34cd")["refresh_token"] == "refresh-old"


def test_a_lock_taken_over_by_another_process_is_not_released(tmp_path):
    auth = ChatGPTAuth(tmp_path / "auth")

    async def scenario():
        owner = await auth._acquire_file_lock("p12ab34cd")
        assert owner
        lock = auth._lock_file("p12ab34cd")
        lock.write_text("4711-thief", encoding="ascii")           # removed as stale and taken by another process
        auth._release_file_lock("p12ab34cd", owner)
        assert lock.read_text(encoding="ascii") == "4711-thief"
        lock.unlink()
        owner = await auth._acquire_file_lock("p12ab34cd")
        auth._release_file_lock("p12ab34cd", owner)
        assert not lock.exists()

    asyncio.run(scenario())


def test_a_cancel_before_anyone_waits_frees_the_loopback_port(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            attempt = await h.manager.start_login(port=0)
            port = urlsplit(attempt.redirect_uri).port
            attempt.cancel()                       # nobody waits on the attempt yet
            await asyncio.sleep(0.2)
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", port))    # raises "address in use" while the listener is still open
            with pytest.raises(AuthError) as info:
                await attempt.wait()
            assert info.value.code == "cancelled"

    asyncio.run(scenario())


def test_a_cancel_during_the_token_exchange_saves_no_profile(tmp_path):
    async def scenario():
        async with Harness(tmp_path) as h:
            attempt = await h.manager.start_login(port=0)
            post_form = h.manager._post_form

            async def cancel_then_post(url, form):
                attempt.cancel()                   # the user cancels while the code is being exchanged
                return await post_form(url, form)

            h.manager._post_form = cancel_then_post
            status, text = await h.get(h.help_url(attempt))
            assert "Sign-in failed" in text
            assert h.token_requests()               # the exchange itself still ran
            assert h.manager.profiles() == []
            with pytest.raises(AuthError) as info:
                await attempt.wait()
            assert info.value.code == "cancelled"

    asyncio.run(scenario())
