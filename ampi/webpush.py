"""Web Push from AMPI itself (ADR 0006): messages on phones and desktops while AMPI's page is closed.

A browser that switches notifications on gets an address at its push service (Apple, Google, Mozilla, Microsoft)
and two keys of its own. AMPI encrypts each message for that browser (RFC 8291, content coding aes128gcm of
RFC 8188), signs the request with its own key pair (VAPID, RFC 8292) and posts it there (RFC 8030); the push
service forwards it without being able to read it. No account and no relay: the key pair is made here, once.

The state – AMPI's private key and the devices – lives in data/auth/webpush/state.json, readable by the owner only,
and goes into backups with secrets (backup.SECRET_FOLDERS). Sending runs in the background and never blocks or
fails AMPI, like the webhooks, whose presets (important, jobs, all) a device chooses from.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import struct
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import aiohttp

from . import webhooks
from .i18n import tr
from .storage import write_json

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger(__name__)

# The push services of the browsers; a subscription elsewhere would let any signed-in page make AMPI post anywhere
ENDPOINT_HOSTS = ("push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")
SUBJECT = "https://github.com/apohl23-oss/ampi"     # the contact the push services see (VAPID "sub")
MAX_DEVICES = 20
TTL_S = 4 * 3600                 # a message a phone could not get within 4 hours is no news any more
TOKEN_S = 12 * 3600              # VAPID tokens may last at most 24 hours
RECORD_SIZE = 4096
HEADER_SIZE = 16 + 4 + 1 + 65    # salt, record size, key id length, AMPI's public key
MAX_PLAINTEXT = RECORD_SIZE - HEADER_SIZE - 16 - 1     # what fits in one record of 4096 bytes with tag and padding
URGENT = {"print_error", "printer_alert", "vision_alert", "temp_limit"}
JOB_EVENTS = webhooks.PRESETS["jobs"] - URGENT     # only these may replace an undelivered older message (Topic)
LABEL_MAX = 60
OK_STATUS = (200, 201, 202)
GONE_STATUS = (404, 410)         # the browser dropped the subscription


class PushError(ValueError):
    """A request AMPI refuses (shown to the user), e.g. an address that is no push service."""


# --- Encoding and keys -----------------------------------------------------------------
def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    text = str(text).strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def missing() -> str:
    """Why Web Push cannot work in this installation ("" when it can)."""
    try:
        import cryptography.hazmat.primitives.ciphers.aead  # noqa: F401
    except ImportError:
        return tr("Web Push needs the Python package cryptography. Install AMPI again or run: pip install cryptography")
    return ""


def _ec():
    from cryptography.hazmat.primitives.asymmetric import ec
    return ec


def new_key():
    ec = _ec()
    return ec.generate_private_key(ec.SECP256R1())


def key_from_b64(text: str):
    ec = _ec()
    return ec.derive_private_key(int.from_bytes(unb64u(text), "big"), ec.SECP256R1())


def key_to_b64(key) -> str:
    return b64u(key.private_numbers().private_value.to_bytes(32, "big"))


def public_bytes(key) -> bytes:
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    return key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def encrypt(plaintext: bytes, ua_public: bytes, auth_secret: bytes, *, salt: bytes | None = None,
            as_key=None) -> bytes:
    """The body of a push message (RFC 8291 section 3, one record). salt and as_key are only given in tests."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    ec = _ec()
    if len(plaintext) > MAX_PLAINTEXT:
        raise PushError("message too long")
    as_key = as_key or new_key()
    salt = salt or os.urandom(16)
    as_public = public_bytes(as_key)
    shared = as_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public))
    ikm = _hkdf(auth_secret, shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    sealed = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)     # 0x02: the last (and only) record
    return salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public + sealed


def vapid(endpoint: str, key, now: float | None = None, subject: str = SUBJECT) -> str:
    """The Authorization header of RFC 8292: a JWT (ES256) for the push service's origin, and AMPI's public key."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    ec = _ec()
    parsed = urlparse(endpoint)
    compact = {"separators": (",", ":")}
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, **compact).encode())
    claims = {"aud": f"{parsed.scheme}://{parsed.netloc}", "exp": int(now if now is not None else time.time()) + TOKEN_S,
              "sub": subject}
    body = b64u(json.dumps(claims, **compact).encode())
    r, s = decode_dss_signature(key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
    signature = b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={head}.{body}.{signature}, k={b64u(public_bytes(key))}"


def endpoint_allowed(endpoint: str) -> bool:
    try:
        parsed = urlparse(str(endpoint))
        port = parsed.port
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username or parsed.password or port not in (None, 443) or not host:
        return False
    return any(host == h or host.endswith("." + h) for h in ENDPOINT_HOSTS)


def needs_attention(state: dict) -> bool:
    """A printer a person should look at: the app badge counts these."""
    critical = any((a or {}).get("level") == "critical" for a in state.get("alerts") or [])
    return state.get("status") in ("error", "paused") or bool(state.get("prompt")) or critical


def wants(device: dict, kind: str) -> bool:
    """Whether a device's choice of events (the webhook presets) takes this event."""
    preset = webhooks.PRESETS.get(device.get("events") or "important", webhooks.PRESETS["important"])
    return preset is None or kind in preset


def _topic(printer_id: str) -> str:
    """RFC 8030 Topic: at most 32 characters of the URL-safe base64 alphabet."""
    return b64u(hashlib.sha256(f"ampi:{printer_id}".encode()).digest()[:24])


# --- Devices ---------------------------------------------------------------------------
class WebPush:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.path: Path = hub.data_dir / "auth" / "webpush" / "state.json"
        self._state: dict[str, Any] | None = None
        self._key = None
        self._tasks: set[asyncio.Task] = set()

    # state file
    def _data(self) -> dict[str, Any]:
        if self._state is None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                data = {}
            except (OSError, ValueError) as exc:
                log.warning("Web Push state unreadable (%s); starting without devices", exc)
                data = {}
            data = data if isinstance(data, dict) else {}
            devices = data.get("devices")
            data["devices"] = [d for d in devices if isinstance(d, dict)] if isinstance(devices, list) else []
            self._state = data
        return self._state

    def _save(self) -> None:
        write_json(self.path, self._data(), private=True)

    def key(self):
        """AMPI's key pair, made on first use."""
        if self._key is None:
            data = self._data()
            if data.get("key"):
                try:
                    self._key = key_from_b64(data["key"])
                except ValueError:
                    log.warning("Web Push key unreadable: making a new one (devices must switch on again)")
            if self._key is None:
                self._key = new_key()
                data.update(key=key_to_b64(self._key), devices=[])
                self._save()
        return self._key

    def public_key(self) -> str:
        return b64u(public_bytes(self.key()))

    @property
    def phone_url(self) -> str:
        return str(self._data().get("phone_url") or "")

    def set_phone_url(self, url: str) -> None:
        if url != self.phone_url:
            self._data()["phone_url"] = url
            self._save()

    # devices
    def devices(self) -> list[dict]:
        """The devices as the settings show them: without keys, the address only as its push service."""
        return [{"id": d.get("id"), "label": d.get("label") or "", "events": d.get("events") or "important",
                 "service": urlparse(str(d.get("endpoint") or "")).hostname or "",
                 "created": d.get("created"), "last_ok": d.get("last_ok"), "last_error": d.get("last_error") or ""}
                for d in self._data()["devices"]]

    def _find(self, device_id: str) -> dict:
        device = next((d for d in self._data()["devices"] if d.get("id") == device_id), None)
        if device is None:
            raise PushError(tr("Unknown device."))
        return device

    def add(self, subscription: Any, label: str = "", events: str = "important", replaces: str = "") -> dict:
        """Adds a browser's subscription (PushSubscription.toJSON()), or renews one: the same address, or the one a
        browser replaced (pushsubscriptionchange), keeps its id, name and events."""
        sub = subscription if isinstance(subscription, dict) else {}
        keys = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
        endpoint = str(sub.get("endpoint") or "")
        if not endpoint_allowed(endpoint):
            raise PushError(tr("This is not the address of a push service AMPI sends to."))
        try:
            p256dh, auth = unb64u(keys.get("p256dh") or ""), unb64u(keys.get("auth") or "")
        except (ValueError, TypeError):
            p256dh = auth = b""
        if len(p256dh) != 65 or p256dh[0] != 4 or len(auth) != 16:
            raise PushError(tr("The browser sent incomplete keys."))
        if events not in webhooks.PRESETS:
            events = "important"
        self.key()                                   # the devices belong to this key pair
        devices = self._data()["devices"]
        device = next((d for d in devices if d.get("endpoint") in (endpoint, replaces) and d.get("endpoint")), None)
        if device is None:
            if len(devices) >= MAX_DEVICES:
                raise PushError(tr("AMPI sends to at most {n} devices. Remove one first.", n=MAX_DEVICES))
            device = {"id": secrets.token_hex(6), "label": str(label or "")[:LABEL_MAX] or tr("Device"),
                      "events": events, "created": time.time(), "last_ok": None, "last_error": ""}
            devices.append(device)
        elif not replaces:                   # switched on again in the same browser: its choice now counts
            device.update(label=str(label or device.get("label") or "")[:LABEL_MAX], events=events)
        device.update(endpoint=endpoint, p256dh=b64u(p256dh), auth=b64u(auth))
        self._save()
        return next(d for d in self.devices() if d["id"] == device["id"])

    def change(self, device_id: str, label: str | None = None, events: str | None = None) -> dict:
        device = self._find(device_id)
        if label is not None:
            device["label"] = str(label).strip()[:LABEL_MAX] or device.get("label") or tr("Device")
        if events is not None:
            if events not in webhooks.PRESETS:
                raise PushError(tr("Unknown choice of events."))
            device["events"] = events
        self._save()
        return next(d for d in self.devices() if d["id"] == device_id)

    def remove(self, device_id: str) -> None:
        device = self._find(device_id)
        self._data()["devices"].remove(device)
        self._save()

    # messages
    def message(self, record: dict) -> dict:
        """What the service worker shows for an event of AMPI's event list. The title never is "AMPI": iOS writes
        "from AMPI" under every notification of the web app, so the name would stand there twice."""
        pid = str(record.get("printer_id") or "")
        kind = str(record.get("kind") or "")
        urgent = kind in URGENT or record.get("severity") == "critical"
        states = [s.to_dict() for s in self.hub.states.values()]
        return {"title": record.get("printer_name") or tr("Notification"), "body": str(record.get("text") or ""),
                "tag": f"ampi:{pid}:{kind}" if urgent else f"ampi:{pid}:job", "printer": pid,
                "url": f"/?printer={pid}#control" if pid in self.hub.states else "/", "urgent": urgent,
                "badge": sum(needs_attention(s) for s in states), "time": int(record.get("ts") or time.time())}

    def dispatch(self, record: dict) -> None:
        """Sends an event to every device that wants it, in the background. Never raises: a push problem must not
        stop the event that caused it."""
        try:
            if record.get("catch_up"):       # old news after a restart: in the event list, not on every phone
                return
            kind = str(record.get("kind") or "")
            targets = [d for d in self._data()["devices"] if wants(d, kind)]
            if not targets or missing():
                return
            message = self.message(record)
            topic = _topic(message["printer"]) if kind in JOB_EVENTS and message["printer"] else ""
            loop = asyncio.get_running_loop()
            for device in targets:
                task = loop.create_task(self.send(device, message, topic=topic))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        except Exception:
            log.exception("Web Push: event not sent")

    def _fit(self, message: dict) -> bytes:
        """The message as JSON, its text shortened until it fits into one record."""
        data = json.dumps(message, ensure_ascii=False).encode()
        body = message.get("body") or ""
        while len(data) > MAX_PLAINTEXT and body:
            body = body[: max(0, len(body) - max(16, (len(data) - MAX_PLAINTEXT)))]
            data = json.dumps({**message, "body": body.rstrip() + "…"}, ensure_ascii=False).encode()
        return data

    async def send(self, device: dict, message: dict, topic: str = "") -> tuple[bool, str]:
        error = ""
        status = 0
        try:
            body = encrypt(self._fit(message), unb64u(device["p256dh"]), unb64u(device["auth"]))
            headers = {"Authorization": vapid(device["endpoint"], self.key()), "Content-Encoding": "aes128gcm",
                       "Content-Type": "application/octet-stream", "TTL": str(TTL_S),
                       "Urgency": "high" if message.get("urgent") else "normal"}
            if topic:
                headers["Topic"] = topic
            status, text = await self._post(device["endpoint"], body, headers)
            if status not in OK_STATUS:
                error = f"HTTP {status}" + (f": {text[:120]}" if text else "")
        except Exception as exc:          # network trouble, a broken key: reported per device, never raised
            error = str(exc) or type(exc).__name__
        current = next((d for d in self._data()["devices"] if d.get("id") == device.get("id")), None)
        if current is not None:
            if status in GONE_STATUS:
                self._data()["devices"].remove(current)
                log.info("Web Push: %s unsubscribed at its push service, removed", current.get("label"))
            elif error:
                current["last_error"] = error
                log.info("Web Push to %s failed: %s", current.get("label"), error)
            else:
                current.update(last_ok=time.time(), last_error="")
            self._save()
        return not error, error

    async def _post(self, endpoint: str, body: bytes, headers: dict) -> tuple[int, str]:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.post(endpoint, data=body, headers=headers, allow_redirects=False) as resp:
                return resp.status, (await resp.text(errors="replace")).strip() if resp.status >= 400 else ""

    async def test(self, device_id: str) -> tuple[bool, str]:
        device = self._find(device_id)
        message = {"title": tr("Test notification"), "body": tr("Notifications on this device work."),
                   "tag": "ampi:test", "printer": "", "url": "/", "urgent": False,
                   "badge": sum(needs_attention(s.to_dict()) for s in self.hub.states.values()),
                   "time": int(time.time())}
        return await self.send(device, message)
