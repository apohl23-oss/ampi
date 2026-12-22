"""Pairing a phone (ADR 0006): a QR code with AMPI's address and a short code that signs the phone in like the token
would, for ten minutes and three uses, only shown to full access; and the API a phone uses for its notifications."""

import asyncio
import json
import subprocess

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import __version__, pairing
from ampi.hub import Hub
from ampi.pairing import Pairing
from ampi.web import HUB, PAIRING, create_app
from tests.test_token_guard import Clock

TOKENS = {"access_token": "full-token", "read_token": "read-token"}
URL = "https://ampi.example.com"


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


# --- the code ------------------------------------------------------------------------
def test_a_code_signs_in_three_times_within_ten_minutes():
    clock = Clock()
    p = Pairing(clock)
    made = p.create("full")
    code = made["code"]
    assert made["expires_in"] == 600 and len(code) == 9 and code[4] == "-"
    assert set(code.replace("-", "")) <= set(pairing.ALPHABET)
    assert p.redeem(code.lower()) == "full"                       # typed on a phone: case and dash do not matter
    assert p.redeem(" " + code.replace("-", " ") + " ") == "full"
    assert p.redeem(code) == "full"
    assert p.redeem(code) == ""                                   # used up
    made = p.create("read")
    clock.now += 599
    assert p.redeem(made["code"]) == "read"
    clock.now += 1
    assert p.redeem(made["code"]) == ""                           # expired


def test_wrong_cancelled_and_replaced_codes_grant_nothing():
    p = Pairing(Clock())
    assert p.redeem("ABCD-EFGH") == ""
    first = p.create()["code"]
    assert p.redeem("") == "" and p.redeem(first[:-1]) == "" and p.redeem(first + "X") == ""
    second = p.create()["code"]
    assert p.redeem(first) == "" or first == second              # a new code replaces the old one
    p.cancel()
    assert p.redeem(second) == ""
    with pytest.raises(ValueError):
        p.create("admin")


def test_what_counts_as_the_form_of_a_code():
    assert pairing.looks_like_code("abcd-efgh") and pairing.looks_like_code("ABCDEFGH")
    assert not pairing.looks_like_code("full-token") and not pairing.looks_like_code("ABC")


# --- the address and the QR code -------------------------------------------------------
@pytest.mark.parametrize("given, clean", [
    ("https://Ampi.Example.com/", URL), (URL + ":443/x?y#z", URL), ("http://192.168.1.50:8770/", "http://192.168.1.50:8770"),
    ("http://localhost:80", "http://localhost"), ("https://[::1]:8770", "https://[::1]:8770")])
def test_addresses_for_the_phone_are_cleaned(given, clean):
    assert pairing.clean_url(given) == clean


@pytest.mark.parametrize("given", ["", "ampi.example.com", "ftp://x", "https://user:pw@x.example", "https://x:port", "javascript:alert(1)"])
def test_other_addresses_are_refused(given):
    with pytest.raises(ValueError):
        pairing.clean_url(given)


def test_the_qr_code_holds_the_address_and_the_code_after_the_hash():
    assert pairing.link(URL, "ABCD-EFGH") == URL + "/#pair=ABCDEFGH"
    assert pairing.link(URL, None) == URL + "/"
    if pairing.qr_available():
        svg = pairing.qr_svg(pairing.link(URL, "ABCD-EFGH"))
        assert svg.startswith("<svg") and "viewBox" in svg and "width=" not in svg.split(">", 1)[0]


def _status(web):
    return lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps({"Web": web}), "")


def test_the_address_tailscale_serve_gives_this_ampi(monkeypatch):
    monkeypatch.setattr(pairing.shutil, "which", lambda name: "tailscale")
    web = {"nas.example.com:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8770"}}},
           "nas.example.com:8443": {"Handlers": {"/": {"Proxy": "http://192.168.1.50:9119"}}},
           "nas.example.com:10000": {"Handlers": {"/": {"Proxy": "http://localhost:8771"}}}}
    assert pairing.tailscale_url(8770, run=_status(web)) == "https://nas.example.com"
    assert pairing.tailscale_url(8771, run=_status(web)) == "https://nas.example.com:10000"
    assert pairing.tailscale_url(9119, run=_status(web)) == ""     # forwards to another computer
    assert pairing.tailscale_url(8770, run=lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "denied")) == ""
    assert pairing.tailscale_url(8770, run=lambda *a, **k: subprocess.CompletedProcess(a, 0, "not json", "")) == ""

    def hangs(*a, **k):
        raise subprocess.TimeoutExpired(a, 4)
    assert pairing.tailscale_url(8770, run=hangs) == ""
    monkeypatch.setattr(pairing.shutil, "which", lambda name: None)
    assert pairing.tailscale_url(8770, run=_status(web)) == ""


# --- the web API ---------------------------------------------------------------------------
def test_the_service_worker_is_public_and_carries_the_version(tmp_path):
    async def scenario():
        client = await _signed_in(_app(tmp_path), token=None)
        resp = await client.get("/sw.js")
        assert resp.status == 200 and resp.content_type == "text/javascript"
        assert resp.headers["Cache-Control"] == "no-cache"
        text = await resp.text()
        assert f'"ampi-{__version__}"' in text and "__AMPI_VERSION__" not in text
        await client.close()

    run(scenario())


def test_a_phone_signs_in_with_the_code_from_the_qr_code(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        host = await _signed_in(app)
        resp = await host.post("/api/pair", json={"url": URL + "/", "level": "full"})
        assert resp.status == 200
        made = await resp.json()
        assert made["url"] == URL and made["https"] and made["level"] == "full"
        assert made["link"] == URL + "/#pair=" + made["code"].replace("-", "")
        assert "full-token" not in json.dumps(made)                 # never the token itself
        assert not pairing.qr_available() or made["qr"].startswith("<svg")
        assert app[HUB].push.phone_url == URL                        # offered again next time
        info = await (await host.get("/api/pair")).json()
        assert info["url"] == URL and info["source"] == "saved" and info["sign_in"] and info["read"]

        phone = await _signed_in(app, token=None)
        assert (await phone.get("/api/state")).status == 401
        resp = await phone.post("/api/login", json={"token": made["code"].lower()})
        assert resp.status == 200 and await resp.json() == {"ok": True, "level": "full", "paired": True}
        assert (await phone.get("/api/state")).status == 200
        await host.close()
        await phone.close()

    run(scenario())


def test_a_code_for_monitoring_signs_in_for_monitoring_only(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        host = await _signed_in(app)
        code = (await (await host.post("/api/pair", json={"url": URL, "level": "read"})).json())["code"]
        phone = await _signed_in(app, token=None)
        assert (await (await phone.post("/api/login", json={"token": code})).json())["level"] == "read"
        assert (await phone.get("/api/state")).status == 200
        assert (await phone.put("/api/config", json={})).status == 403
        assert (await phone.get("/api/pair")).status == 403          # no pairing from a monitoring sign-in
        assert (await phone.post("/api/pair", json={"url": URL})).status == 403
        # … but its own notifications: the request reaches the handler (and fails there for the bad subscription)
        resp = await phone.post("/api/push/devices", json={"subscription": {}})
        assert resp.status == 400
        assert (await phone.get("/api/push")).status == 200
        await host.close()
        await phone.close()

    run(scenario())


def test_pairing_needs_a_sign_in_and_full_access(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        stranger = await _signed_in(app, token=None)
        assert (await stranger.post("/api/pair", json={"url": URL})).status == 401
        assert (await stranger.get("/api/push")).status == 401
        reader = await _signed_in(app, token="read-token")
        assert (await reader.post("/api/pair", json={"url": URL})).status == 403
        await stranger.close()
        await reader.close()

    run(scenario())


def test_bad_requests_for_a_qr_code(tmp_path):
    async def scenario():
        app = _app(tmp_path, access_token="full-token", read_token="")
        host = await _signed_in(app)
        assert (await host.post("/api/pair", json={"url": "ampi.example"})).status == 400
        assert (await host.post("/api/pair", json={"url": URL, "level": "read"})).status == 400   # no monitoring token
        await host.close()

    run(scenario())


def test_closing_the_dialog_ends_the_code_and_a_wrong_code_says_so(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        host = await _signed_in(app)
        code = (await (await host.post("/api/pair", json={"url": URL})).json())["code"]
        assert (await host.delete("/api/pair")).status == 200
        phone = await _signed_in(app, token=None)
        wrong_code = await phone.post("/api/login", json={"token": code})
        wrong_token = await phone.post("/api/login", json={"token": "some-old-token"})
        assert wrong_code.status == wrong_token.status == 401
        assert (await wrong_code.json())["error"] != (await wrong_token.json())["error"]
        await host.close()
        await phone.close()

    run(scenario())


def test_without_a_sign_in_the_qr_code_holds_only_the_address(tmp_path):
    async def scenario():
        app = _app(tmp_path, access_token="", read_token="")
        host = await _signed_in(app, token=None)
        made = await (await host.post("/api/pair", json={"url": "http://192.168.1.50:8770"})).json()
        assert made["code"] == "" and made["link"] == "http://192.168.1.50:8770/" and not made["https"]
        assert app[PAIRING].redeem("anything") == ""
        await host.close()

    run(scenario())


def test_the_dialog_offers_the_address_tailscale_serve_gives(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(pairing, "tailscale_url", lambda port: seen.append(port) or "https://nas.example.com")

    async def scenario():
        host = await _signed_in(_app(tmp_path))
        info = await (await host.get("/api/pair")).json()
        assert info["url"] == "https://nas.example.com" and info["source"] == "tailscale"
        assert seen == [host.server.port]
        await host.close()

    run(scenario())


def test_a_device_through_the_api(tmp_path):
    pytest.importorskip("cryptography")
    from tests.test_webpush import Posts, subscription

    async def scenario():
        app = _app(tmp_path)
        app[HUB].push._post = Posts(201)
        host = await _signed_in(app)
        info = await (await host.get("/api/push")).json()
        assert info["available"] and info["reason"] == "" and info["devices"] == [] and len(info["key"]) == 87
        sub = subscription()[0]
        resp = await host.post("/api/push/devices", json={"subscription": sub, "label": "iPhone", "events": "jobs"})
        device = await resp.json()
        assert resp.status == 200 and device["label"] == "iPhone" and device["events"] == "jobs"
        resp = await host.patch(f"/api/push/devices/{device['id']}", json={"events": "all"})
        assert (await resp.json())["events"] == "all"
        assert await (await host.post(f"/api/push/devices/{device['id']}/test")).json() == {"ok": True, "error": ""}
        assert (await host.patch("/api/push/devices/nope", json={"label": "x"})).status == 400
        assert (await host.delete(f"/api/push/devices/{device['id']}")).status == 200
        assert (await (await host.get("/api/push")).json())["devices"] == []
        await host.close()

    run(scenario())
