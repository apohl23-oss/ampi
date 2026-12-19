"""OpenID Connect ID token verification for "Sign in with ChatGPT", with the standard library only.

OpenAI's discovery document lists ``RS256`` as the only ID token algorithm and publishes the signing keys as a JWKS.
AMPI may not add a dependency (no PyJWT, no cryptography), so RSASSA-PKCS1-v1_5 with SHA-256 is verified here as
RFC 8017 describes: ``m = pow(s, e, n)`` and an exact comparison of the whole encoded message. There is no parsing
of the decrypted block, because parsing it is where signature forgery bugs live. Only verification, never signing.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
from typing import Any

__all__ = ["TokenError", "decode_and_verify_id_token", "verify_rs256", "b64url_decode"]

# DER prefix of DigestInfo for SHA-256 (RFC 8017, section 9.2, note 1)
SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
MIN_MODULUS_BITS = 2048
B64URL_RE = re.compile(r"[A-Za-z0-9_-]*")


class TokenError(Exception):
    """An ID token that must not be trusted. The message is a short English reason for the log (no token parts).

    ``code`` is a machine-readable reason where a caller must react to it: ``"unknown_kid"`` means the token names a
    key id the JWKS does not hold, so the issuer may have rotated its keys and the JWKS should be fetched again.
    """

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def _is_number(value: Any) -> bool:
    """True for int/float but not for bool; ``True`` is an ``int`` in Python and must not count as a timestamp."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def b64url_decode(text: str) -> bytes:
    """Decode base64url without padding (RFC 7515). Raises TokenError on invalid input."""
    if not isinstance(text, str) or not B64URL_RE.fullmatch(text) or len(text) % 4 == 1:
        raise TokenError("invalid base64url")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise TokenError("invalid base64url") from None


def _int_from_b64url(text: Any) -> int:
    """A JWK integer member (``n``, ``e``) as an int; unsigned big-endian, as RFC 7518 requires."""
    if not isinstance(text, str) or not text:
        raise TokenError("invalid key")
    return int.from_bytes(b64url_decode(text), "big")


def verify_rs256(signing_input: bytes, signature: bytes, n: int, e: int) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017, 8.2.2). False, never an exception, for anything that does not match."""
    try:
        k = (n.bit_length() + 7) // 8
        if k == 0 or len(signature) != k:
            return False
        s = int.from_bytes(signature, "big")
        if s >= n:
            return False
        digest = hashlib.sha256(signing_input).digest()
        ps_len = k - len(SHA256_DIGEST_INFO) - len(digest) - 3
        if ps_len < 8:
            return False
        expected = b"\x00\x01" + b"\xff" * ps_len + b"\x00" + SHA256_DIGEST_INFO + digest
        # A leading zero byte from the serialization must not hide a wrong value; compare the whole string.
        actual = pow(s, e, n).to_bytes(k, "big")
        return hmac.compare_digest(actual, expected)
    except (TypeError, ValueError):
        return False


def _json_object(raw: bytes, what: str) -> dict:
    """Decode a base64url JSON object part; duplicates of a member are rejected because parsers disagree on them."""
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (UnicodeDecodeError, ValueError):
        raise TokenError(f"{what} is not JSON") from None
    if not isinstance(value, dict):
        raise TokenError(f"{what} is not a JSON object")
    return value


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate member {key!r}")
        out[key] = value
    return out


def _eligible_keys(jwks: Any) -> list[dict]:
    """JWKS keys that may carry an RS256 signature (RFC 7517): RSA, for signatures, with RS256 if an alg is given."""
    if not isinstance(jwks, dict):
        raise TokenError("invalid JWKS")
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        raise TokenError("invalid JWKS")
    eligible = [
        key for key in keys
        if isinstance(key, dict) and key.get("kty") == "RSA"
        and key.get("use", "sig") == "sig"
        and key.get("alg", "RS256") == "RS256"
    ]
    if not eligible:
        raise TokenError("no usable key")
    return eligible


def _check_key_shape(key: dict) -> tuple[int, int]:
    """Return (n, e) of a key or raise for one too weak for an ID token signature."""
    n = _int_from_b64url(key.get("n"))
    e = _int_from_b64url(key.get("e"))
    if n.bit_length() < MIN_MODULUS_BITS:
        raise TokenError("key too short")
    if e < 3 or e % 2 == 0:
        raise TokenError("invalid exponent")
    return n, e


def decode_and_verify_id_token(token: str, jwks: dict, *, issuer: str, audience: str, nonce: str, now: float,
                               leeway: float = 120.0) -> dict:
    """Verify an RS256 ID token against the JWKS and its expected claims; return the claims or raise TokenError."""
    if not isinstance(token, str):
        raise TokenError("token is not a string")
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenError("token does not have three parts")
    header_b64, payload_b64, signature_b64 = parts
    header = _json_object(b64url_decode(header_b64), "header")
    claims = _json_object(b64url_decode(payload_b64), "payload")
    if header.get("alg") != "RS256":
        raise TokenError("unsupported algorithm")
    if "crit" in header:
        raise TokenError("unsupported critical header")
    signature = b64url_decode(signature_b64)
    # the signature covers the received bytes, not a re-encoded form of the JSON
    _verify_signed(f"{header_b64}.{payload_b64}".encode("ascii"), header, signature, _eligible_keys(jwks))

    if claims.get("iss") != issuer:
        raise TokenError("wrong issuer")
    aud = claims.get("aud")
    aud_ok = isinstance(aud, str) and aud == audience or isinstance(aud, list) and audience in aud
    if not aud_ok:
        raise TokenError("wrong audience")
    exp = claims.get("exp")
    if not _is_number(exp) or not exp > now - leeway:
        raise TokenError("token expired")
    iat = claims.get("iat")
    if not _is_number(iat) or not iat <= now + leeway:
        raise TokenError("token issued in the future")
    claim_nonce = claims.get("nonce")
    if not isinstance(claim_nonce, str) or not hmac.compare_digest(claim_nonce, nonce):
        raise TokenError("nonce mismatch")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise TokenError("missing subject")
    return claims


def _verify_signed(signing_input: bytes, header: dict, signature: bytes, keys: list[dict]) -> None:
    """Raise TokenError unless exactly one usable key verifies (or the kid-selected key verifies)."""
    kid = header.get("kid")
    if kid is not None:
        if not isinstance(kid, str):
            raise TokenError("invalid key id")
        matches = [key for key in keys if key.get("kid") == kid]
        if not matches:
            raise TokenError("unknown key id", code="unknown_kid")
        for key in matches:
            n, e = _check_key_shape(key)
            if verify_rs256(signing_input, signature, n, e):
                return
        raise TokenError("bad signature")
    verified = 0
    for key in keys:
        n, e = _check_key_shape(key)
        if verify_rs256(signing_input, signature, n, e):
            verified += 1
    if verified != 1:
        raise TokenError("bad signature")
