"""Pairing a phone (ADR 0006): AMPI shows a QR code with its address and a short code; the phone opens the address,
signs in with the code and stays signed in like after typing the access token.

The code stands in for the token, so it never shows the token itself: whoever photographs the screen holds a code
that is gone ten minutes later. It works a few times within that window, because a phone may need it twice – in the
browser that opened the QR code and in the web app added to the home screen, which keeps its own cookies on iOS.
Wrong codes count against the same guard as wrong tokens (web.login).
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse

from .proc import no_window

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"     # no I/1 or O/0: read from a screen and typed on a phone
LENGTH = 8                                         # 40 bits; guessing is slowed down by the token guard as well
LIFETIME_S = 600
USES = 3
LEVELS = ("full", "read")


@dataclass
class _Code:
    value: str
    level: str
    expires: float
    uses: int


def normalize(supplied: str) -> str:
    """What a person may type: lower case, spaces and the dash of the display form are fine."""
    return "".join(ch for ch in str(supplied).upper() if ch.isalnum())


def looks_like_code(text: str) -> bool:
    """Whether what someone typed has the form of a pairing code (only for a clearer message, never for access)."""
    return len(str(text).strip()) <= LENGTH + 1 and len(normalize(text)) == LENGTH


def display(code: str) -> str:
    return f"{code[:4]}-{code[4:]}"


class Pairing:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._code: _Code | None = None

    def create(self, level: str = "full") -> dict:
        """A new code; it replaces the one shown before."""
        if level not in LEVELS:
            raise ValueError(level)
        value = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
        self._code = _Code(value, level, self._clock() + LIFETIME_S, USES)
        return {"code": display(value), "level": level, "expires_in": LIFETIME_S}

    def cancel(self) -> None:
        self._code = None

    def redeem(self, supplied: str) -> str:
        """The access level the code grants ("full" or "read"), or "" for a wrong, used up or expired one."""
        code = self._code
        if code is None:
            return ""
        if self._clock() >= code.expires or code.uses <= 0:
            self._code = None
            return ""
        if not hmac.compare_digest(normalize(supplied).encode(), code.value.encode()):
            return ""
        code.uses -= 1
        if code.uses <= 0:
            self._code = None
        return code.level


# --- The address for the phone ----------------------------------------------------------------
def clean_url(url: str) -> str:
    """scheme://host[:port] of an address the phone can open; raises ValueError for anything else."""
    parsed = urlparse(str(url).strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError(url)
    port = parsed.port                       # ValueError for a port that is no number
    default = 443 if parsed.scheme == "https" else 80
    host = parsed.hostname if ":" not in parsed.hostname else f"[{parsed.hostname}]"
    return f"{parsed.scheme}://{host}" + (f":{port}" if port and port != default else "")


def link(url: str, code: str | None, name: str = "pair") -> str:
    """What the QR code holds: the address, and the code after # (a fragment never reaches a server or a log)."""
    return f"{url}/#{name}={code.replace('-', '')}" if code else f"{url}/"


def qr_available() -> bool:
    try:
        import segno  # noqa: F401
    except ImportError:
        return False
    return True


def qr_svg(text: str) -> str:
    """The QR code as SVG, made here (segno, no service on the internet); "" when segno is missing."""
    try:
        import segno
    except ImportError:
        return ""
    return segno.make(text, error="m").svg_inline(scale=6, border=3, dark="#000", light="#fff", omitsize=True)


def _local(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def tailscale_url(port: int, run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> str:
    """The HTTPS address `tailscale serve` gives this AMPI, or "": a web handler for "/" that forwards to this
    computer at AMPI's port. Read only (`tailscale serve status --json`), a few seconds at most."""
    exe = shutil.which("tailscale")
    if not exe:
        return ""
    try:
        done = run([exe, "serve", "status", "--json"], capture_output=True, text=True, timeout=4, **no_window())
        status = json.loads(done.stdout or "{}") if done.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    for hostport, conf in (status.get("Web") or {}).items() if isinstance(status, dict) else ():
        handler = ((conf or {}).get("Handlers") or {}).get("/") or {}
        target = urlparse(str(handler.get("Proxy") or ""))
        try:
            target_port = target.port
        except ValueError:
            continue
        if target.hostname and _local(target.hostname) and target_port == port:
            host, _, served = str(hostport).rpartition(":")
            return f"https://{host}" + ("" if served in ("", "443") else f":{served}")
    return ""
