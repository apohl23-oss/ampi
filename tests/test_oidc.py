"""Tests for the pure-Python RS256 ID token verification in ``ampi.oidc``.

The tests sign their own tokens with embedded test keys, so no network and no crypto library is needed.
"""

import base64
import hashlib
import json

import pytest

from ampi.oidc import TokenError, b64url_decode, decode_and_verify_id_token, verify_rs256
from ampi.openai_oauth import _is_unknown_keyid

ISSUER = "https://auth.example.test"
AUDIENCE = "ampi-test-client"
NONCE = "nonce-7f3a"
NOW = 1_800_000_000.0

# Test-only keys, generated for this test; they sign nothing real. Miller-Rabin probable primes, e = 65537,
# d = pow(e, -1, phi). The first pair is the good 2048-bit key, the second a different 2048-bit key for the
# wrong-key case, the third a 1024-bit key for the too-short case.
N1 = int(
    "bc7480eb88a518e455def5f416988170e03d1d091ddcfacf7ab525a5aaa4718d"
    "f9409e83c1bf4554910b5a567fa5e5ec4fd4ee9848441a95efcce25d07b748bf"
    "d8a7eaeb6f54ba81c4546371e4c7334554c7bf2c498912497ebd6b8dfbe8e2be"
    "249de73d94b20b9957901728421eb405f194b769944ebfad33f397dae81ee4da"
    "07be6a0494d4ae17e142a9f1e4279aadbe26339b3bbc8043e53ecc394dc8a35f"
    "353aea4ac03efebf89f93124b473e3f4ca486e40dbdf0e4344b826038af3c5d6"
    "48a4037a46c08d19dbcc131ed3c90069b68762d4d1236fe5064c0945948b2cf7"
    "8990ae6564569c4eb9d14d85c2d743800f3482206525179b01cd0a9ffcfc3231",
    16,
)
E1 = int(
    "010001",
    16,
)
D1 = int(
    "6c97a58213672f04c4068a2b70a9c84cc6a9f085445405a270ced936b131b8cd"
    "5a8745d01e609d0eb1d59ce4a301718fce20a0abd758870946f904a71ebf1a88"
    "91cb90aec1a44d2461814f1c5dfbfb2b44432581db8dc49fdd0c4161bb7ae2cd"
    "364456ef4133a743611582828c372cfd0fcbe6344c656445e5ddc3ef3c3a311c"
    "04950dd8cf9a37ee3b18fa9626fc1f0ffdd0b10409d19b1153fe4c7348b0ef9e"
    "2b99ee161be361413885bc25cd8abfb6388a46af2cc47f28b5044aaee185d5c3"
    "f06771d5bd0abe70ebcc0536441a8df8622643acbdd0da2d6bbe20075bfda440"
    "96f10aebcf9757d592aa66742984aec4b15d85cacf7061870e85078bde898001",
    16,
)
N2 = int(
    "90bcb5fde2b0255c1ba567e4210b6576041d7cdf6b6bbcd8e978832cb196e6ec"
    "ff3b778dae15a1b839b6bd00f67c7da198dbd2aa017ad1a1b323f7c283e25cb0"
    "48bf9b2b7de6deab38e710b006c9c3153cd1af7956b2afa000d7ce4676ab5e1c"
    "9a5f93bcb3c1f964bc3528048cca7cbb272485970d3e4b750a69e6df137de2ef"
    "001ce063c4c627dd43b0333b7f23c7c5eba7aaac49e77fe4b0d2c90b77ea2b7e"
    "23ac8a41dd854749f33819e6adc7d7a0e763878b47e161966d918b43bcec959f"
    "941b4444133238b6649c5b9ab797aea57bbc85eca0de1cf7f4e3156217c3e985"
    "51e11ec75a9bc67545f0e03a43057bdb5f04eef5b0d74d8a91dac518316f3e53",
    16,
)
E2 = int(
    "010001",
    16,
)
D2 = int(
    "1cf6460c89a1e9b7e6a85083abc1160a6984650a67fa650d9a9a4cd552abf985"
    "8f051d4532828d9bc9a0b16d51e5535654ba180b80c44cd2688058018a566f69"
    "af04f84dd9a1ab08e4180894d0a6eaec83010a75e34d5a2b503fdebce6de1fb4"
    "e5871e8ef2016ca025b11552e3c158f8323af2a86933fff169a60b56b415caa4"
    "ef026322072e40c7d5c572310802681712904380e2650e4454dbc6c7f780c521"
    "7494c6535a89ebaa275f3c088639ce4f07707b15d8ae4639ee540d99e8d021a6"
    "a45fc9184a775b8b56c34a02c1ce593dbcd9f3fe652df3a71c9648a9e2912788"
    "d927efc3da3c1894e9c160cee2b93b11c142cba7c35a11608ec678fb524fb6d1",
    16,
)
N3 = int(
    "ccfcef65694828a5400ea41c715b26f09e0137685da94f6093c90793a0e6d1dc"
    "f5cce7b4d00a833733845436093c4b7c58a962383c5bc88db00410d1f9fadbe0"
    "c83d8ac42a9cc662d8a40ffe22f2848c4bd00740d2347ce3941da4912ea5d234"
    "22ff3a73ad14318cc67a098f19f96779add4eb83734ef5ce8ed03f573c9c9171",
    16,
)
E3 = int(
    "010001",
    16,
)
D3 = int(
    "31a8444608cf162991eefa0a79db5eff83074068e3e793f70d55f1a3eda27ccc"
    "4e2f292240138bdddf78fafd6c175321f8487026b75874a8fe2ebdf45fde494d"
    "2756cbe11d71858d45fc4efa3205e2ba889864ef17ab9e7469441664ca3e767c"
    "1c7464709e0ea8ad6b6d4f067d1dfb94c5ff689187ecfcf7e43b320a8f699001",
    16,
)

KEYS = {
    "good": (N1, E1, D1),
    "other": (N2, E2, D2),
    "short": (N3, E3, D3),
}

SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def b64url(data: bytes) -> str:
    """base64url without padding (RFC 7515)."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_int(value: int) -> str:
    """A JWK integer member (RFC 7518): unsigned big-endian, at least one byte, base64url."""
    return b64url(value.to_bytes((value.bit_length() + 7) // 8 or 1, "big"))


def sign(signing_input: bytes, which: str = "good") -> bytes:
    """RSASSA-PKCS1-v1_5 with SHA-256: build EM and raise it to d (RFC 8017, section 8.2.1)."""
    n, e, d = KEYS[which]
    k = (n.bit_length() + 7) // 8
    digest = hashlib.sha256(signing_input).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(SHA256_DIGEST_INFO) - len(digest) - 3) + b"\x00" + SHA256_DIGEST_INFO + digest
    return pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")


def make_token(claims=None, header=None, which="good", sign_with=None, tamper=None, drop=()) -> str:
    """Build a signed token; ``drop`` removes claims first, ``tamper`` replaces one of the three parts after signing."""
    head = {"alg": "RS256", "kid": "kid-good", "typ": "JWT"}
    head.update(header or {})
    body = {"iss": ISSUER, "aud": AUDIENCE, "sub": "user-4711", "nonce": NONCE, "iat": NOW - 10, "exp": NOW + 600}
    body.update(claims or {})
    for name in drop:
        body.pop(name)
    header_b64 = b64url(json.dumps(head).encode())
    payload_b64 = b64url(json.dumps(body).encode())
    signature = sign(f"{header_b64}.{payload_b64}".encode("ascii"), sign_with or which)
    parts = [header_b64, payload_b64, b64url(signature)]
    if tamper is not None:
        parts[tamper[0]] = tamper[1]
    return ".".join(parts)


def jwks(*keys: str, extra=None) -> dict:
    """A JWKS with the named test keys; the ``short`` key never gets a kid of the good one."""
    out = []
    for name in keys:
        n, e, _ = KEYS[name]
        key = {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": f"kid-{name}", "n": b64url_int(n),
               "e": b64url_int(e)}
        if name == "short":
            key.pop("alg", None)
        out.append(key)
    return {"keys": out + list(extra or [])}


def verify(token: str, keys: dict | None = None, **overrides) -> dict:
    kwargs = {"issuer": ISSUER, "audience": AUDIENCE, "nonce": NONCE, "now": NOW}
    kwargs.update(overrides)
    return decode_and_verify_id_token(token, jwks("good") if keys is None else keys, **kwargs)


def test_a_valid_token_passes_and_returns_its_claims():
    claims = verify(make_token())
    assert claims["sub"] == "user-4711"
    assert claims["iss"] == ISSUER
    assert claims["aud"] == AUDIENCE


def test_a_tampered_payload_is_rejected():
    payload = b64url(json.dumps({"iss": ISSUER, "aud": AUDIENCE, "sub": "someone-else", "nonce": NONCE,
                                 "iat": NOW - 10, "exp": NOW + 600}).encode())
    with pytest.raises(TokenError):
        verify(make_token(tamper=(1, payload)))


def test_a_tampered_signature_byte_is_rejected():
    token = make_token()
    raw = bytearray(b64url_decode(token.rsplit(".", 1)[1]))
    raw[10] ^= 0x01
    with pytest.raises(TokenError):
        verify(make_token(tamper=(2, b64url(bytes(raw)))))


def test_a_signature_of_the_wrong_length_is_rejected():
    raw = b64url_decode(make_token().rsplit(".", 1)[1])[:-1]
    with pytest.raises(TokenError):
        verify(make_token(tamper=(2, b64url(raw))))


def test_a_signature_from_another_key_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(sign_with="other"))


def test_an_unknown_kid_is_rejected():
    with pytest.raises(TokenError, match="unknown key id") as info:
        verify(make_token(header={"kid": "kid-somewhere-else"}))
    # the sign-in layer refetches the JWKS on exactly this error (key rotation), so the code is part of the contract
    assert info.value.code == "unknown_kid"
    assert _is_unknown_keyid(info.value)


def test_a_bad_signature_is_not_mistaken_for_an_unknown_kid():
    with pytest.raises(TokenError) as info:
        verify(make_token(sign_with="other"))
    assert info.value.code is None
    assert not _is_unknown_keyid(info.value)


def test_without_a_kid_the_single_matching_key_is_used():
    assert verify(make_token(header={"kid": None}), jwks("good"))["sub"] == "user-4711"


def test_without_a_kid_only_one_of_two_keys_verifies():
    # the "other" key cannot verify the signature, so exactly one eligible key matches
    assert verify(make_token(header={"kid": None}), jwks("good", "other"))["sub"] == "user-4711"


def test_without_a_kid_and_no_matching_key_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(header={"kid": None}, sign_with="other"), jwks("good"))


def test_without_a_kid_the_same_key_twice_is_ambiguous():
    with pytest.raises(TokenError):
        verify(make_token(header={"kid": None}), jwks("good", extra=[jwks("good")["keys"][0]]))


def test_alg_none_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(header={"alg": "none"}))


def test_alg_hs256_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(header={"alg": "HS256"}))


def test_a_crit_header_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(header={"crit": ["exp"]}))


def test_a_wrong_issuer_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(claims={"iss": "https://evil.example.test"}))


def test_a_wrong_audience_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(claims={"aud": "another-client"}))


def test_an_audience_list_containing_the_audience_passes():
    assert verify(make_token(claims={"aud": ["other", AUDIENCE]}))["aud"] == ["other", AUDIENCE]


def test_an_expired_token_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(claims={"exp": NOW - 600}))


def test_an_exp_just_inside_the_leeway_passes():
    assert verify(make_token(claims={"exp": NOW - 119}))["exp"] == NOW - 119


def test_an_iat_far_in_the_future_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(claims={"iat": NOW + 3600}))


def test_a_nonce_mismatch_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(claims={"nonce": "another-nonce"}))


def test_a_missing_nonce_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(drop=("nonce",)))


def test_an_empty_sub_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(claims={"sub": ""}))


@pytest.mark.parametrize("bad", ["1800000600", True, None])
def test_a_non_numeric_exp_is_rejected(bad):
    with pytest.raises(TokenError):
        verify(make_token(claims={"exp": bad}))


def test_a_boolean_iat_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(claims={"iat": True}))


def test_a_1024_bit_key_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(which="short"), jwks("short"))


def test_verify_rs256_returns_false_for_s_at_or_above_n():
    n, e, _ = KEYS["good"]
    k = (n.bit_length() + 7) // 8
    assert verify_rs256(b"x", n.to_bytes(k, "big"), n, e) is False
    assert verify_rs256(b"x", (n + 5).to_bytes(k + 1, "big")[-k:], n, e) is False


def test_verify_rs256_accepts_a_good_signature_and_rejects_another_message():
    n, e, _ = KEYS["good"]
    short_n, short_e, _ = KEYS["short"]
    signature = sign(b"message")
    assert verify_rs256(b"message", signature, n, e) is True
    assert verify_rs256(b"other", signature, n, e) is False
    assert verify_rs256(b"message", signature[:-1], n, e) is False
    assert verify_rs256(b"message", sign(b"text", "short"), short_n, short_e) is False


def test_malformed_base64_is_rejected():
    with pytest.raises(TokenError):
        b64url_decode("a*b")
    with pytest.raises(TokenError):
        b64url_decode("A")
    token = make_token()
    with pytest.raises(TokenError):
        verify(make_token(tamper=(1, "%%%notbase64%%%")))


def test_a_token_with_two_parts_is_rejected():
    with pytest.raises(TokenError):
        verify(".".join(make_token().split(".")[:2]))

def test_a_key_for_encryption_or_another_algorithm_is_not_eligible():
    keys = jwks("good")
    keys["keys"][0]["use"] = "enc"
    with pytest.raises(TokenError):
        verify(make_token(), keys)
    keys = jwks("good")
    keys["keys"][0]["alg"] = "PS256"
    with pytest.raises(TokenError):
        verify(make_token(), keys)


def test_a_header_without_alg_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(header={"alg": None}))


def test_a_short_selected_key_is_rejected_even_if_the_kid_matches():
    with pytest.raises(TokenError):
        verify(make_token(header={"kid": "kid-short"}, which="short"), jwks("good", "short"))


def test_an_even_or_small_exponent_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(), {"keys": [dict(jwks("good")["keys"][0], e=b64url_int(65536))]})
    with pytest.raises(TokenError):
        verify(make_token(), {"keys": [dict(jwks("good")["keys"][0], e=b64url_int(1))]})


def test_an_empty_jwks_is_rejected():
    with pytest.raises(TokenError):
        verify(make_token(), {"keys": []})
