"""Signing in a screen from another device (ADR 0008): the request store, the routes, the security rules and
`ampi token --qr`."""

import argparse
import asyncio
import json
import urllib.error
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import pairing
from ampi.hub import Hub
from ampi.screen_signin import LIFETIME_S, ScreenSignIn
from ampi.web import GUARD, HUB, create_app
from tests.test_token_guard import Clock
from tests.web_scripts import browser_js

TOKENS = {"access_token": "full-token", "read_token": "read-token"}
URL = "http://localhost:8770"


def run(coro):
    return asyncio.run(coro)


def _app(tmp_path, **tokens):
    hub = Hub(tmp_path)
    hub.config.data["server"].update(TOKENS if not tokens else tokens)
    return create_app(hub)


async def _signed_in(app, token="full-token"):
    client = TestClient(TestServer(app))
    await client.start_server()
    if token:
        assert (await client.post("/api/login", json={"token": token})).status == 200
    return client


# --- the request store -----------------------------------------------------------------------------
def _looks_like_code(code):
    plain = code.replace("-", "")
    return len(code) == 9 and code[4] == "-" and set(plain) <= set(pairing.ALPHABET)


def test_create_gives_long_id_and_eight_char_code():
    store = ScreenSignIn(Clock())
    made = store.create("192.0.2.10")
    assert _looks_like_code(made["code"])
    assert len(made["id"]) >= 40 and made["id"] != made["code"]
    assert made["expires_in"] == LIFETIME_S == 300


def test_approve_then_collect_once_with_chosen_level():
    clock = Clock()
    store = ScreenSignIn(clock)
    made = store.create("192.0.2.10")
    assert store.approve(made["code"].lower().replace("-", " "), "read").level == "read"
    request, consumed = store.poll(made["id"])
    assert consumed and request.state == "approved" and request.level == "read"
    assert store.poll(made["id"]) == (None, False)          # single-use

    second = store.create("192.0.2.11")
    store.approve(second["code"], "full")
    request, _ = store.poll(second["id"])
    assert request.level == "full"


def test_wrong_cancelled_and_expired_codes_grant_nothing():
    clock = Clock()
    store = ScreenSignIn(clock)
    made = store.create("192.0.2.10")
    assert store.approve("AAAA-AAAA", "full") is None
    assert store.cancel("not-the-id") is False
    assert store.poll(made["id"])[0].state == "pending"      # a wrong cancel leaves it alive
    assert store.cancel(made["id"]) is True
    assert store.approve(made["code"], "full") is None

    old = store.create("192.0.2.10")
    clock.now += LIFETIME_S + 1
    assert store.approve(old["code"], "full") is None
    assert store.poll(old["id"]) == (None, False)


def test_limits_three_pending_and_one_per_client():
    store = ScreenSignIn(Clock())
    first = store.create("192.0.2.1")
    store.create("192.0.2.2")
    store.create("192.0.2.3")
    with pytest.raises(ValueError):
        store.create("192.0.2.4")
    again = store.create("192.0.2.1")                       # replaces its own pending request
    assert store.find_by_code(first["code"]) is None
    assert len(store.pending()) == 3
    with pytest.raises(ValueError):
        store.create("192.0.2.4")
    store.cancel(again["id"])
    assert store.create("192.0.2.4")["code"]


def test_denied_request_reports_denied_once():
    store = ScreenSignIn(Clock())
    made = store.create("192.0.2.10")
    assert store.deny(made["code"]) is True
    request, consumed = store.poll(made["id"])
    assert consumed and request.state == "denied"
    assert store.poll(made["id"]) == (None, False)


def test_request_id_is_compared_hashed():
    store = ScreenSignIn(Clock())
    made = store.create("192.0.2.10")
    assert made["id"] not in repr(store.__dict__)
    assert all(len(key) == 64 for key in store._by_idhash)
    assert store.poll(made["code"]) == (None, False)        # the code can never collect a session


# --- the routes ------------------------------------------------------------------------------------
def test_screen_creates_request_without_any_sign_in(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        screen = await _signed_in(app, token=None)
        resp = await screen.post("/api/signin-request", json={"url": URL})
        assert resp.status == 200
        body = await resp.json()
        assert _looks_like_code(body["code"]) and len(body["id"]) >= 40
        assert body["link"] == URL + "/#signin=" + body["code"].replace("-", "")
        assert body["id"] not in body["link"] and body["id"] not in body["qr"]
        text = json.dumps(body)
        assert "full-token" not in text and "read-token" not in text
        assert not pairing.qr_available() or body["qr"].startswith("<svg")
        await screen.close()

    run(scenario())


def test_screen_signin_qr_target_is_only_this_ampi(tmp_path, monkeypatch):
    async def scenario():
        from ampi import discovery
        app = _app(tmp_path)
        screen = await _signed_in(app, token=None)
        host = await _signed_in(app)
        rejected = [
            "https://attacker.example",
            "http://192.0.2.10:8770",
        ]
        for target in rejected:
            resp = await screen.post("/api/signin-request", json={"url": target})
            assert resp.status == 400
            assert target.split("/")[-1] not in await resp.text()
        listed = await (await host.get("/api/signin-requests")).json()
        assert listed["requests"] == []                       # nothing was created for a foreign host

        # The Host the browser used is accepted on purpose: behind a reverse proxy it is the only working address,
        # and only the asking screen sees the answer (ADR 0008, threat model: the QR target is no boundary)
        by_host = await screen.post("/api/signin-request", json={"url": "https://ampi.example.com"},
                                    headers={"Host": "ampi.example.com"})
        assert by_host.status == 200
        made = await by_host.json()
        assert made["link"] == "https://ampi.example.com/#signin=" + made["code"].replace("-", "")

        with monkeypatch.context() as patch:
            patch.setattr(discovery, "local_addresses", lambda: ["192.168.1.50"])
            by_address = await screen.post("/api/signin-request", json={"url": "http://192.168.1.50:8770"})
            assert by_address.status == 200
            body = await by_address.json()
            assert body["link"].startswith("http://192.168.1.50:8770/#signin=")

        default = await screen.post("/api/signin-request", json={})
        assert default.status == 200
        assert (await default.json())["link"].startswith("http://127.0.0.1:")
        await host.close()
        await screen.close()

    run(scenario())


def test_no_access_token_means_no_screen_signin(tmp_path):
    async def scenario():
        app = _app(tmp_path, access_token="", read_token="")
        screen = await _signed_in(app, token=None)
        resp = await screen.post("/api/signin-request", json={"url": URL})
        assert resp.status == 404
        await screen.close()

    run(scenario())


def test_poll_pending_sets_no_cookie_then_approved_sets_session(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        screen = await _signed_in(app, token=None)
        host = await _signed_in(app)
        made = await (await screen.post("/api/signin-request", json={"url": URL})).json()
        pending = await screen.post("/api/signin-request/poll", json={"id": made["id"]})
        assert pending.status == 200 and await pending.json() == {"status": "pending"}
        assert "ampi_session" not in pending.cookies
        resp = await host.post("/api/signin-requests/approve", json={"code": made["code"], "level": "full"})
        assert resp.status == 200
        approved = await screen.post("/api/signin-request/poll", json={"id": made["id"]})
        assert approved.status == 200
        assert await approved.json() == {"status": "approved", "level": "full"}
        assert "ampi_session" in approved.cookies
        assert (await screen.get("/api/state")).status == 200
        again = await screen.post("/api/signin-request/poll", json={"id": made["id"]})
        assert await again.json() == {"status": "expired"}
        assert "ampi_session" not in again.cookies
        await host.close()
        await screen.close()

    run(scenario())


def test_monitoring_level_cookie_is_read_only(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        screen = await _signed_in(app, token=None)
        host = await _signed_in(app)
        made = await (await screen.post("/api/signin-request", json={"url": URL})).json()
        assert (await host.post("/api/signin-requests/approve",
                                json={"code": made["code"], "level": "read"})).status == 200
        polled = await screen.post("/api/signin-request/poll", json={"id": made["id"]})
        assert await polled.json() == {"status": "approved", "level": "read"}
        assert "ampi_session" in polled.cookies
        assert (await screen.get("/api/state")).status == 200
        assert (await screen.get("/api/config")).status == 403
        await host.close()
        await screen.close()

    run(scenario())


def test_monitoring_token_may_not_approve_or_list(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        screen = await _signed_in(app, token=None)
        made = await (await screen.post("/api/signin-request", json={"url": URL})).json()
        reader = await _signed_in(app, token="read-token")
        assert (await reader.get("/api/signin-requests")).status == 403
        assert (await reader.post("/api/signin-requests/approve",
                                  json={"code": made["code"], "level": "full"})).status == 403
        assert (await reader.post("/api/signin-requests/deny", json={"code": made["code"]})).status == 403
        # the request was not approved by any of that
        polled = await screen.post("/api/signin-request/poll", json={"id": made["id"]})
        assert await polled.json() == {"status": "pending"}
        await reader.close()
        await screen.close()

    run(scenario())


def test_wrong_approval_code_counts_against_guard(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        host = await _signed_in(app)
        statuses = []
        for i in range(8):
            resp = await host.post("/api/signin-requests/approve",
                                   json={"code": f"AAAAAAA{i}", "level": "full"})
            statuses.append(resp.status)
        assert 401 in statuses and 429 in statuses
        assert app[GUARD].wait("127.0.0.1", "ZZZZ-ZZZZ") >= 0
        await host.close()

    run(scenario())


def test_approve_read_without_read_token_is_400(tmp_path):
    async def scenario():
        app = _app(tmp_path, access_token="full-token", read_token="")
        screen = await _signed_in(app, token=None)
        host = await _signed_in(app)
        made = await (await screen.post("/api/signin-request", json={"url": URL})).json()
        read = await host.post("/api/signin-requests/approve", json={"code": made["code"], "level": "read"})
        assert read.status == 400
        listed = await (await host.get("/api/signin-requests")).json()
        assert [r["code"] for r in listed["requests"]] == [made["code"]] and listed["read"] is False
        assert (await host.post("/api/signin-requests/approve",
                                json={"code": made["code"], "level": "full"})).status == 200
        await host.close()
        await screen.close()

    run(scenario())


def test_approve_rejects_unknown_levels_as_400(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        screen = await _signed_in(app, token=None)
        host = await _signed_in(app)
        made = await (await screen.post("/api/signin-request", json={"url": URL})).json()
        for body in ({"code": made["code"], "level": "full-access"}, {"code": made["code"], "level": "FULL"},
                     {"code": made["code"], "level": ""}, {"code": made["code"], "level": None},
                     {"code": made["code"]}):
            resp = await host.post("/api/signin-requests/approve", json=body)
            assert resp.status == 400, body
        still = await screen.post("/api/signin-request/poll", json={"id": made["id"]})
        assert await still.json() == {"status": "pending"}
        assert (await host.post("/api/signin-requests/approve",
                                json={"code": made["code"], "level": "full"})).status == 200
        await host.close()
        await screen.close()

    run(scenario())


def test_list_shows_client_and_code_but_no_ids(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        screen = await _signed_in(app, token=None)
        host = await _signed_in(app)
        made = await (await screen.post("/api/signin-request", json={"url": URL})).json()
        listed = await (await host.get("/api/signin-requests")).json()
        assert listed["read"] is True
        entry = listed["requests"][0]
        assert entry["code"] == made["code"] and entry["client"] and entry["expires_in"] <= 300
        assert "id" not in entry and made["id"] not in json.dumps(listed)
        await host.close()
        await screen.close()

    run(scenario())


def test_deny_tells_the_screen_once_and_cancel_always_answers_ok(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        screen = await _signed_in(app, token=None)
        host = await _signed_in(app)
        made = await (await screen.post("/api/signin-request", json={"url": URL})).json()
        assert (await host.post("/api/signin-requests/deny", json={"code": made["code"]})).status == 200
        denied = await screen.post("/api/signin-request/poll", json={"id": made["id"]})
        assert await denied.json() == {"status": "denied"} and "ampi_session" not in denied.cookies
        expired = await screen.post("/api/signin-request/poll", json={"id": made["id"]})
        assert await expired.json() == {"status": "expired"}
        assert await (await screen.post("/api/signin-request/cancel", json={"id": "nope"})).json() == {"ok": True}
        await host.close()
        await screen.close()

    run(scenario())


# --- `ampi token --qr` -----------------------------------------------------------------------------
class _FakeResponse:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._data


def _qr_args(tmp_path, **extra):
    base = {"data": str(tmp_path), "url": "http://127.0.0.1:8770", "address": "http://192.168.1.50:8770"}
    base.update(extra)
    return argparse.Namespace(**base)


def test_token_qr_uses_server_code_and_never_prints_token(tmp_path, monkeypatch, capsys):
    from ampi.__main__ import show_token_qr

    (tmp_path / "config.json").write_text(json.dumps({"server": {"access_token": "full-token"}}), encoding="utf-8")
    monkeypatch.setattr(pairing, "qr_available", lambda: False)
    seen = {}

    def opener(request, timeout=None):
        if request.full_url.endswith("/api/auth"):
            seen["probe_url"] = request.full_url
            seen["probe_auth"] = request.get_header("Authorization")
            return _FakeResponse({"version": "0.0-test", "required": True})
        seen["url"] = request.full_url
        seen["auth"] = request.get_header("Authorization")
        seen["body"] = json.loads(request.data.decode())
        return _FakeResponse({"code": "ABCD-EFGH", "link": URL + "/#pair=ABCDEFGH"})

    lines = []
    rc = show_token_qr(_qr_args(tmp_path), opener=opener, printer=lines.append)
    assert rc == 0
    output = "\n".join(lines)
    assert "ABCD-EFGH" in output and URL + "/#pair=ABCDEFGH" in output
    assert "full-token" not in output
    assert seen["probe_url"] == "http://127.0.0.1:8770/api/auth"
    assert seen["probe_auth"] is None                 # identity is checked without sending the token
    assert seen["url"] == "http://127.0.0.1:8770/api/pair"
    assert seen["auth"] == "Bearer full-token"
    assert seen["body"] == {"url": "http://192.168.1.50:8770", "level": "full"}
    assert "segno" in output                    # says how to get the QR when segno is missing


def test_token_qr_reports_a_server_that_does_not_run(tmp_path, monkeypatch, capsys):
    from ampi.__main__ import show_token_qr

    (tmp_path / "config.json").write_text(json.dumps({"server": {"access_token": "full-token"}}), encoding="utf-8")
    lines = []

    def opener(request, timeout=None):
        raise urllib.error.URLError("connection refused")

    rc = show_token_qr(_qr_args(tmp_path), opener=opener, printer=lines.append)
    err = capsys.readouterr().err
    assert rc == 1
    assert "not reachable at http://127.0.0.1:8770" in err
    assert "ABCD-EFGH" not in err and "ABCD-EFGH" not in "\n".join(lines)
    assert "full-token" not in err


def test_token_qr_sends_nothing_to_a_server_that_is_not_ampi(tmp_path, monkeypatch, capsys):
    from ampi.__main__ import show_token_qr

    (tmp_path / "config.json").write_text(json.dumps({"server": {"access_token": "full-token"}}), encoding="utf-8")
    seen = []

    def opener(request, timeout=None):
        seen.append((request.full_url, request.get_header("Authorization")))
        return _FakeResponse({"ok": True, "required": False})       # a server without AMPI's version field

    lines = []
    rc = show_token_qr(_qr_args(tmp_path), opener=opener, printer=lines.append)
    err = capsys.readouterr().err
    assert rc == 1
    assert seen == [("http://127.0.0.1:8770/api/auth", None)]       # /api/pair was never called, no token sent
    assert "did not identify as AMPI" in err
    assert "full-token" not in err and "full-token" not in "\n".join(lines)


def test_token_qr_needs_an_access_token(tmp_path):
    from ampi.__main__ import show_token_qr

    (tmp_path / "config.json").write_text(json.dumps({"server": {"access_token": ""}}), encoding="utf-8")
    lines = []

    def opener(request, timeout=None):
        raise AssertionError("must not call the server without a token")

    assert show_token_qr(_qr_args(tmp_path), opener=opener, printer=lines.append) == 1
    assert "No access token" in "\n".join(lines)


# --- browser markup and code -----------------------------------------------------------------------
def test_browser_side_has_the_screen_signin_block_and_opt_out():
    root = Path(__file__).resolve().parents[1] / "ampi" / "web"
    page = (root / "index.html").read_text(encoding="utf-8")
    js = browser_js()
    for name in ("screen-signin", "screen-signin-qr", "screen-signin-line", "screen-signin-code",
                 "screen-signin-status", "screen-signin-start", "screen-signin-cancel"):
        assert f'id="{name}"' in page
    assert "No keyboard here? Sign in from another device." in page
    for name in ("screenSignInStart", "screenSignInPoll", "screenSignInStop", "screenApproveDialog",
                 "renderScreenApprovals", "signinFromLink", "finishLogin"):
        assert f"function {name}" in js
    assert "#signin=" in js
    assert "noLogin" in js and "!noLogin" in js
    assert 'api("/api/signin-requests/approve"' in js
    assert "SCREEN_SIGNIN.polling" in js and "if (!id || SCREEN_SIGNIN.polling) return;" in js
    assert "SCREEN_SIGNIN.polling = true;" in js and "SCREEN_SIGNIN.polling = false;" in js
    assert "function findSigninRequest" in js and "function renderScreenApprovalDetails" in js
    assert "screenApprove(code.value" not in js                 # approval needs loaded client details first
    assert "Sign in the screen at {client}?" in js
    assert "disabled: !state.level" in js                       # explicit level before confirming
