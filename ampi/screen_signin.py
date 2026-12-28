"""Signing in a screen (ADR 0008): the reverse of phone pairing. The unsigned screen asks for a sign-in, a signed-in
device with full access approves by a short code, and only the screen that asked - holding the long random request id -
can collect the session.

The short code identifies the request to the approver; it can never collect a session. The request id is stored only as
its SHA-256 hash and compared in constant time. Requests live in memory, expire after five minutes, are single-use and
limited to three pending server-wide and one per client. Wrong codes count against the same guard as wrong tokens.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

from .pairing import ALPHABET, LENGTH, display, normalize

LIFETIME_S = 300          # five minutes
MAX_PENDING = 3           # concurrent pending requests server-wide
ID_BYTES = 32             # secrets.token_urlsafe(32): the collect secret, never shown and never in a QR


@dataclass
class _Request:
    id_hash: str          # sha256 hex digest of the request id; the raw id is never stored
    code: str             # normalized 8-char value from ALPHABET
    client: str           # address of the screen that asked, shown to the approver
    created: float
    expires: float
    state: str            # "pending" | "approved" | "denied"
    level: str = ""       # "" until approval, then "full" | "read"


def _id_hash(raw: str) -> str:
    return hashlib.sha256(str(raw).encode()).hexdigest()


class ScreenSignIn:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._by_code: dict[str, _Request] = {}     # keyed by normalized code
        self._by_idhash: dict[str, _Request] = {}

    def _drop(self, request: _Request) -> None:
        self._by_code.pop(request.code, None)
        self._by_idhash.pop(request.id_hash, None)

    def _purge(self) -> None:
        now = self._clock()
        for request in [r for r in self._by_code.values() if r.expires <= now]:
            self._drop(request)

    def _find(self, raw_id: str) -> _Request | None:
        digest = _id_hash(raw_id)
        for stored, request in self._by_idhash.items():
            if hmac.compare_digest(stored, digest):
                return request
        return None

    def create(self, client: str) -> dict:
        """A new request for this screen; replaces that client's own pending request."""
        self._purge()
        for old in [r for r in self._by_code.values() if r.client == client and r.state == "pending"]:
            self._drop(old)
        pending = sum(1 for r in self._by_code.values() if r.state == "pending")
        if pending >= MAX_PENDING:
            raise ValueError("busy")
        code = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
        while code in self._by_code:
            code = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
        raw_id = secrets.token_urlsafe(ID_BYTES)
        now = self._clock()
        request = _Request(_id_hash(raw_id), code, str(client), now, now + LIFETIME_S, "pending")
        self._by_code[code] = request
        self._by_idhash[request.id_hash] = request
        return {"id": raw_id, "code": display(code), "expires_in": LIFETIME_S}

    def find_by_code(self, supplied: str) -> _Request | None:
        """The live request this code belongs to, any state; None for a wrong or expired code."""
        self._purge()
        code = normalize(supplied)
        for stored, request in self._by_code.items():
            if hmac.compare_digest(stored.encode(), code.encode()):
                return request
        return None

    def approve(self, code: str, level: str) -> _Request | None:
        """Pending only; records the chosen level. The token is resolved at collection time."""
        if level not in ("full", "read"):
            raise ValueError(level)
        self._purge()
        request = self.find_by_code(code)
        if request is None or request.state != "pending":
            return None
        request.state = "approved"
        request.level = level
        return request

    def deny(self, code: str) -> bool:
        """Pending only; keeps a denied tombstone so the screen can show 'denied' once."""
        self._purge()
        request = self.find_by_code(code)
        if request is None or request.state != "pending":
            return False
        request.state = "denied"
        return True

    def poll(self, request_id: str) -> tuple[_Request | None, bool]:
        """(request, consumed). A pending request stays; approved and denied are popped before answering."""
        self._purge()
        request = self._find(request_id)
        if request is None:
            return None, False
        if request.state == "pending":
            return request, False
        self._drop(request)
        return request, True

    def cancel(self, request_id: str) -> bool:
        """Deletes the request with this id; a wrong id changes nothing."""
        self._purge()
        request = self._find(request_id)
        if request is None:
            return False
        self._drop(request)
        return True

    def pending(self) -> list[dict]:
        """What the approver sees: code, client address and seconds left - never request ids."""
        self._purge()
        now = self._clock()
        return [{"code": display(r.code), "client": r.client, "expires_in": int(max(0, r.expires - now))}
                for r in self._by_code.values() if r.state == "pending"]
