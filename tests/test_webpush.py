"""Web Push (ADR 0006): the encryption matches RFC 8291's example to the byte and a browser could decrypt it, the
VAPID token verifies with AMPI's public key, only the browsers' push services are posted to, and the devices keep
their names and choices while the push services' answers keep the list clean."""

import asyncio
import json
import os
import stat
from types import SimpleNamespace

import pytest

pytest.importorskip("cryptography")

from cryptography.exceptions import InvalidSignature  # noqa: E402
from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402

from ampi import backup, webpush  # noqa: E402
from ampi.webpush import PushError, WebPush, b64u, unb64u  # noqa: E402

# RFC 8291 section 5 and appendix A
RFC_PLAINTEXT = b"When I grow up, I want to be a watermelon"
RFC_AS_PRIVATE = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"
RFC_AS_PUBLIC = "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8"
RFC_UA_PUBLIC = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
RFC_UA_PRIVATE = "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"
RFC_SALT = "DGv6ra1nlYgDCS1FRnbzlw"
RFC_AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
RFC_MESSAGE = ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
               "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
               "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")

FCM = "https://fcm.googleapis.com/fcm/send/abc123"


def decrypt(body: bytes, ua_key, auth_secret: bytes) -> bytes:
    """What the browser does with a push message (the receiving side of RFC 8291), written independently."""
    salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
    as_public = body[21:21 + idlen]
    assert rs == 4096 and idlen == 65
    ua_public = webpush.public_bytes(ua_key)
    shared = ua_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    ikm = webpush._hkdf(auth_secret, shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    cek = webpush._hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = webpush._hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, body[21 + idlen:], None)
    assert plain.endswith(b"\x02")                 # the delimiter of the last record, no padding after it
    return plain[:-1]


def subscription(endpoint: str = FCM):
    key = webpush.new_key()
    auth = os.urandom(16)
    sub = {"endpoint": endpoint, "keys": {"p256dh": b64u(webpush.public_bytes(key)), "auth": b64u(auth)}}
    return sub, key, auth


def printer(status="printing", prompt=None, alerts=()):
    state = {"status": status, "prompt": prompt, "alerts": list(alerts)}
    return SimpleNamespace(to_dict=lambda: state)


class Posts:
    """Stands in for the push service: records every request and answers with the next status."""

    def __init__(self, *statuses):
        self.statuses = list(statuses) or [201]
        self.calls = []

    async def __call__(self, endpoint, body, headers):
        self.calls.append((endpoint, body, headers))
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return status, "slow down" if status == 429 else ""


def make(tmp_path, states=None):
    hub = SimpleNamespace(data_dir=tmp_path, states=states or {})
    push = WebPush(hub)
    push._post = Posts()
    return push


# --- encryption and signature --------------------------------------------------------
def test_encryption_matches_the_example_of_rfc_8291_to_the_byte():
    as_key = webpush.key_from_b64(RFC_AS_PRIVATE)
    assert b64u(webpush.public_bytes(as_key)) == RFC_AS_PUBLIC
    body = webpush.encrypt(RFC_PLAINTEXT, unb64u(RFC_UA_PUBLIC), unb64u(RFC_AUTH),
                           salt=unb64u(RFC_SALT), as_key=as_key)
    assert b64u(body) == RFC_MESSAGE
    assert decrypt(body, webpush.key_from_b64(RFC_UA_PRIVATE), unb64u(RFC_AUTH)) == RFC_PLAINTEXT


def test_every_message_gets_a_fresh_key_and_salt_and_still_decrypts():
    sub, ua_key, auth = subscription()
    one = webpush.encrypt(b"hello", unb64u(sub["keys"]["p256dh"]), auth)
    two = webpush.encrypt(b"hello", unb64u(sub["keys"]["p256dh"]), auth)
    assert one[:16] != two[:16] and one[21:86] != two[21:86]
    assert decrypt(one, ua_key, auth) == decrypt(two, ua_key, auth) == b"hello"


def test_a_message_too_long_for_one_record_is_refused():
    sub, _, auth = subscription()
    webpush.encrypt(b"x" * webpush.MAX_PLAINTEXT, unb64u(sub["keys"]["p256dh"]), auth)
    with pytest.raises(PushError):
        webpush.encrypt(b"x" * (webpush.MAX_PLAINTEXT + 1), unb64u(sub["keys"]["p256dh"]), auth)


def test_the_vapid_token_verifies_with_ampis_public_key():
    key = webpush.new_key()
    header = webpush.vapid(FCM, key, now=1_000_000)
    assert header.startswith("vapid t=")
    token, k = header[len("vapid t="):].split(", k=")
    assert k == b64u(webpush.public_bytes(key))
    head, claims, signature = token.split(".")
    assert json.loads(unb64u(head)) == {"typ": "JWT", "alg": "ES256"}
    assert json.loads(unb64u(claims)) == {"aud": "https://fcm.googleapis.com", "exp": 1_000_000 + webpush.TOKEN_S,
                                          "sub": webpush.SUBJECT}
    raw = unb64u(signature)
    assert len(raw) == 64                          # r and s, 32 bytes each (JWS), not DER
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(k))
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    public.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    with pytest.raises(InvalidSignature):
        public.verify(der, f"{head}.{claims}x".encode(), ec.ECDSA(hashes.SHA256()))
    assert webpush.TOKEN_S <= 24 * 3600            # RFC 8292: at most a day


@pytest.mark.parametrize("endpoint", [
    FCM, "https://web.push.apple.com/QGuQyavXutnMH3", "https://updates.push.services.mozilla.com/wpush/v2/gAAA",
    "https://wns2-par02p.notify.windows.com/w/?token=BQYAAA", "https://fcm.googleapis.com:443/fcm/send/x"])
def test_the_push_services_of_the_browsers_are_allowed(endpoint):
    assert webpush.endpoint_allowed(endpoint)


@pytest.mark.parametrize("endpoint", [
    "http://fcm.googleapis.com/fcm/send/x", "https://fcm.googleapis.com.example.com/x", "https://evilfcm.googleapis.com/x",
    "https://user:pw@fcm.googleapis.com/x", "https://fcm.googleapis.com:8443/x", "https://localhost/x",
    "https://192.168.1.50/x", "https://[::1]/x", "ftp://web.push.apple.com/x", "", "not a url", "https://:99999/x"])
def test_any_other_address_is_refused(endpoint):
    assert not webpush.endpoint_allowed(endpoint)


def test_topics_follow_rfc_8030():
    topic = webpush._topic("u1")
    assert len(topic) <= 32 and set(topic) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert topic == webpush._topic("u1") != webpush._topic("x1c")


def test_choices_of_events_are_the_webhook_presets():
    assert webpush.wants({"events": "important"}, "print_error")
    assert not webpush.wants({"events": "important"}, "print_paused")
    assert webpush.wants({"events": "jobs"}, "print_paused")
    assert not webpush.wants({"events": "jobs"}, "vision_alert")
    assert webpush.wants({"events": "all"}, "anything")
    assert webpush.wants({}, "print_finished")                   # important by default


# --- devices ---------------------------------------------------------------------------
def test_a_device_is_kept_without_showing_its_keys(tmp_path):
    push = make(tmp_path)
    sub, _, _ = subscription()
    device = push.add(sub, label="iPhone", events="jobs")
    assert device["label"] == "iPhone" and device["events"] == "jobs" and device["service"] == "fcm.googleapis.com"
    assert set(device) == {"id", "label", "events", "service", "created", "last_ok", "last_error"}
    saved = json.loads(push.path.read_text(encoding="utf-8"))
    assert saved["devices"][0]["p256dh"] == sub["keys"]["p256dh"] and saved["key"]
    assert push.path == tmp_path / "auth" / "webpush" / "state.json"
    if os.name != "nt":
        assert stat.S_IMODE(push.path.stat().st_mode) == 0o600


def test_the_key_pair_is_made_once_and_kept(tmp_path):
    first = make(tmp_path).public_key()
    assert len(unb64u(first)) == 65 and first == make(tmp_path).public_key()


def test_switching_on_again_in_the_same_browser_keeps_the_device(tmp_path):
    push = make(tmp_path)
    sub, _, _ = subscription()
    one = push.add(sub, label="Android", events="important")
    two = push.add(sub, label="Android · Chrome", events="all")
    assert one["id"] == two["id"] and len(push.devices()) == 1
    assert two["label"] == "Android · Chrome" and two["events"] == "all"


def test_a_renewed_subscription_keeps_id_name_and_events(tmp_path):
    push = make(tmp_path)
    old, _, _ = subscription()
    device = push.add(old, label="iPhone", events="jobs")
    new, _, _ = subscription("https://web.push.apple.com/renewed")
    renewed = push.add(new, replaces=old["endpoint"])           # what the service worker sends, without a name
    assert renewed["id"] == device["id"] and renewed["label"] == "iPhone" and renewed["events"] == "jobs"
    assert renewed["service"] == "web.push.apple.com" and len(push.devices()) == 1


def test_bad_subscriptions_are_refused(tmp_path):
    push = make(tmp_path)
    sub, _, _ = subscription("https://example.com/push")
    with pytest.raises(PushError):
        push.add(sub)
    sub, _, _ = subscription()
    for keys in ({}, {"p256dh": sub["keys"]["p256dh"]}, {"p256dh": "AAAA", "auth": sub["keys"]["auth"]},
                 {"p256dh": sub["keys"]["p256dh"], "auth": "AAAA"}, {"p256dh": "%%%", "auth": "%%%"}):
        with pytest.raises(PushError):
            push.add({**sub, "keys": keys})
    with pytest.raises(PushError):
        push.add("no dict")
    assert push.devices() == []


def test_at_most_twenty_devices(tmp_path):
    push = make(tmp_path)
    for i in range(webpush.MAX_DEVICES):
        push.add(subscription(f"{FCM}/{i}")[0])
    with pytest.raises(PushError):
        push.add(subscription(f"{FCM}/one-more")[0])


def test_changing_and_removing_devices(tmp_path):
    push = make(tmp_path)
    device = push.add(subscription()[0], label="Tablet")
    assert push.change(device["id"], label="  Werkstatt  ", events="all")["label"] == "Werkstatt"
    assert push.change(device["id"], label="")["label"] == "Werkstatt"          # never empty
    with pytest.raises(PushError):
        push.change(device["id"], events="everything")
    with pytest.raises(PushError):
        push.change("nope", label="x")
    push.remove(device["id"])
    assert push.devices() == []
    with pytest.raises(PushError):
        push.remove(device["id"])


def test_an_unreadable_state_file_starts_without_devices(tmp_path):
    path = tmp_path / "auth" / "webpush" / "state.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    push = make(tmp_path)
    assert push.devices() == [] and push.public_key()


def test_the_state_goes_only_into_backups_with_secrets(tmp_path):
    push = make(tmp_path)
    push.add(subscription()[0])
    assert "auth/webpush/state.json" in backup._members(tmp_path, secrets=True)
    assert "auth/webpush/state.json" not in backup._members(tmp_path, secrets=False)


# --- sending ---------------------------------------------------------------------------
def test_a_message_reaches_the_browser_encrypted_and_signed(tmp_path):
    push = make(tmp_path, {"u1": printer("paused"), "x1c": printer()})
    sub, ua_key, auth = subscription()
    device = push.add(sub)
    record = {"printer_id": "u1", "printer_name": "U1", "kind": "print_error", "text": "Nozzle clog", "ts": 1700000000}
    ok, error = asyncio.run(push.send(push._data()["devices"][0], push.message(record)))
    assert ok and error == ""
    endpoint, body, headers = push._post.calls[0]
    assert endpoint == FCM
    shown = json.loads(decrypt(body, ua_key, auth))
    assert shown == {"title": "U1", "body": "Nozzle clog", "tag": "ampi:u1:print_error", "printer": "u1",
                     "url": "/?printer=u1#control", "urgent": True, "badge": 1, "time": 1700000000}
    assert headers["Content-Encoding"] == "aes128gcm" and headers["TTL"] == str(webpush.TTL_S)
    assert headers["Urgency"] == "high" and "Topic" not in headers
    assert headers["Authorization"].endswith("k=" + push.public_key())
    assert push.devices()[0]["last_ok"] and push.devices()[0]["id"] == device["id"]


def test_a_subscription_the_push_service_dropped_is_removed(tmp_path):
    for status in (404, 410):
        push = make(tmp_path / str(status))
        push._post = Posts(status)
        push.add(subscription()[0])
        ok, error = asyncio.run(push.send(push._data()["devices"][0], {"body": "x"}))
        assert not ok and error.startswith(f"HTTP {status}") and push.devices() == []


def test_other_failures_keep_the_device_and_show_the_error(tmp_path):
    push = make(tmp_path)
    push._post = Posts(429)
    push.add(subscription()[0])
    ok, error = asyncio.run(push.send(push._data()["devices"][0], {"body": "x"}))
    assert not ok and push.devices()[0]["last_error"] == "HTTP 429: slow down"

    async def broken(*_):
        raise OSError("network down")
    push._post = broken
    asyncio.run(push.send(push._data()["devices"][0], {"body": "x"}))
    assert push.devices()[0]["last_error"] == "network down"
    push._post = Posts(201)
    asyncio.run(push.send(push._data()["devices"][0], {"body": "x"}))
    assert push.devices()[0]["last_error"] == "" and push.devices()[0]["last_ok"]


def test_a_long_text_is_shortened_to_fit_one_record(tmp_path):
    push = make(tmp_path)
    data = push._fit({"title": "U1", "body": "ä" * 5000, "tag": "t"})
    assert len(data) <= webpush.MAX_PLAINTEXT
    assert json.loads(data)["body"].endswith("…")
    assert push._fit({"title": "U1", "body": "short"}) == json.dumps({"title": "U1", "body": "short"}).encode()


def test_dispatch_sends_each_event_to_the_devices_that_want_it(tmp_path):
    push = make(tmp_path, {"u1": printer()})
    push.add(subscription(f"{FCM}/important")[0], events="important")
    push.add(subscription(f"{FCM}/jobs")[0], events="jobs")

    async def scenario(record):
        push._post.calls.clear()
        push.dispatch(record)
        await asyncio.gather(*push._tasks)
        return {endpoint.rsplit("/", 1)[1]: headers for endpoint, _, headers in push._post.calls}

    paused = asyncio.run(scenario({"printer_id": "u1", "kind": "print_paused", "text": "Paused"}))
    assert set(paused) == {"jobs"}
    finished = asyncio.run(scenario({"printer_id": "u1", "kind": "print_finished", "text": "Done"}))
    assert set(finished) == {"important", "jobs"}
    assert finished["jobs"]["Topic"] == webpush._topic("u1") and finished["jobs"]["Urgency"] == "normal"
    alert = asyncio.run(scenario({"printer_id": "u1", "kind": "vision_alert", "text": "Spaghetti"}))
    assert set(alert) == {"important"} and "Topic" not in alert["important"]
    assert alert["important"]["Urgency"] == "high"
    assert asyncio.run(scenario({"printer_id": "u1", "kind": "print_finished", "text": "Old", "catch_up": True})) == {}


def test_dispatch_never_raises(tmp_path):
    push = make(tmp_path)
    push.add(subscription()[0])
    push.dispatch({"printer_id": "u1", "kind": "print_error"})       # no running loop: logged, not raised


def test_the_badge_counts_printers_that_need_someone(tmp_path):
    states = {"a": printer("error"), "b": printer("paused"), "c": printer(prompt={"text": "?"}),
              "d": printer(alerts=[{"level": "critical"}]), "e": printer(alerts=[{"level": "warn"}]),
              "f": printer("complete")}
    message = make(tmp_path, states).message({"printer_id": "gone", "kind": "print_finished"})
    assert message["badge"] == 4 and message["url"] == "/" and message["tag"] == "ampi:gone:job"


def test_the_test_message(tmp_path):
    push = make(tmp_path)
    sub, ua_key, auth = subscription()
    device = push.add(sub)
    assert asyncio.run(push.test(device["id"])) == (True, "")
    shown = json.loads(decrypt(push._post.calls[0][1], ua_key, auth))
    assert shown["tag"] == "ampi:test" and shown["body"]
    with pytest.raises(PushError):
        asyncio.run(push.test("nope"))


def test_no_notification_is_titled_ampi(tmp_path):
    """iOS writes "from AMPI" under every notification of the web app: a title "AMPI" stood there twice ("AMPI / from
    AMPI"). The test message and an event without a printer name get titles of their own."""
    push = make(tmp_path)
    sub, ua_key, auth = subscription()
    device = push.add(sub)
    asyncio.run(push.test(device["id"]))
    test_title = json.loads(decrypt(push._post.calls[0][1], ua_key, auth))["title"]
    nameless = push.message({"printer_id": "gone", "kind": "print_finished"})["title"]
    assert test_title and nameless and "AMPI" not in (test_title, nameless)
    assert push.message({"printer_id": "u1", "printer_name": "U1", "kind": "print_finished"})["title"] == "U1"
