"""Sign in with ChatGPT (OAuth 2.0 + PKCE + OIDC) and keep the tokens.

Implements OpenAI's "Sign in with ChatGPT" flow for open-source, locally run apps, so the user's own ChatGPT plan
can be used instead of a paid API key. Rules from the official documentation (developers.openai.com/siwc):
- First registration sends ``client_id=dynamic_agent_client``, ``agent_name_hint`` and the host's
  ``ext_agent_host_id``; the callback then returns the issued client id (like ``oaiapp_...``), which is saved and
  reused for later sign-ins. ``dynamic_agent_client`` is never saved and never used at the token endpoint.
- Callback on ``http://127.0.0.1:<port>/auth/callback`` (never ``localhost``), PKCE S256, no client secret.
- A refresh omits ``scope`` (that keeps the grant) and rotates the refresh token; refreshes of one profile are
  serialised across tasks and processes.
- A refresh error for an unusable refresh token clears the tokens but keeps the registration; network failures,
  timeouts and 5xx keep all tokens.
- Signing out revokes the refresh token at the discovery's revocation endpoint, then clears the local tokens.

Nothing in here logs tokens, codes, verifiers or authorization URLs.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import aiohttp
from aiohttp import web

from ampi.i18n import tr

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPES = ("resource.invoke", "chatgpt.tokens.use.direct")
CALLBACK_PATH = "/auth/callback"
DEFAULT_PORT = 1455
USAGE_URL = "https://chatgpt.com/settings/usage"

DYNAMIC_CLIENT_ID = "dynamic_agent_client"
AGENT_NAME_HINT = "AMPI"
TOKEN_FIELDS = ("access_token", "refresh_token", "id_token")
# "Unusable refresh token" errors from errors-and-recovery#refresh-errors: clear the tokens, keep the registration
TERMINAL_REFRESH_ERRORS = frozenset({
    "invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
    "refresh_token_invalidated", "refresh_token_reused",
})
EXPORT_FORMAT = "ampi-chatgpt-profile"
EXPORT_VERSION = 1
CACHE_MAX_AGE = 3600.0
REFRESH_MARGIN = 120.0
LOCK_RETRY_S = 0.2
LOCK_WAIT_S = 30.0
LOCK_STALE_S = 60.0
PROFILE_ID_PATTERN = "0123456789abcdef"


class AuthError(Exception):
    """message: user-readable text via tr(); code: short machine code or None; status: HTTP status or None."""

    def __init__(self, message: str, code: str | None = None, status: int | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


# ----------------------------------------------------------------------------------------------------------------
# storage helpers
# ----------------------------------------------------------------------------------------------------------------

def _ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def _write_json(path: Path, data: Any) -> None:
    """Atomic write: a temporary file created 0600 from the start, then renamed over the target."""
    _ensure_dir(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    text = json.dumps(data, ensure_ascii=False, indent=2)
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _under_issuer(url: Any, issuer: str) -> bool:
    """True when url is http(s) on the issuer itself (same scheme, host and port), nothing else."""
    if not isinstance(url, str) or not url:
        return False
    try:
        base, target = urlsplit(issuer), urlsplit(url)
        base_port = base.port or (443 if base.scheme == "https" else 80)
        target_port = target.port or (443 if target.scheme == "https" else 80)
    except ValueError:
        return False
    return (target.scheme == base.scheme and target.hostname == base.hostname and target_port == base_port
            and not target.username and not target.password)


def _epoch(value: Any) -> float | None:
    """Seconds since the epoch; values in milliseconds are converted."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number > 1e11:                      # e.g. 1766000000000 ms
        number /= 1000.0
    return number


def _is_unknown_keyid(exc: BaseException) -> bool:
    """Whether a verifier error means "this key id is not in the JWKS": ampi.oidc raises TokenError(code="unknown_kid")."""
    return getattr(exc, "code", None) == "unknown_kid"


def _valid_id(profile_id: Any) -> str | None:
    if isinstance(profile_id, str) and profile_id.startswith("p") and len(profile_id) in (6, 9, 33):
        if all(ch in PROFILE_ID_PATTERN for ch in profile_id[1:]):
            return profile_id
    return None


def _clean(value: str) -> str:
    """Shorten an OAuth error value to a few harmless characters before it goes into a message."""
    return "".join(ch for ch in value if ch.isalnum() or ch in "_- ")[:60] or "error"


def _callback_page(title: str, text: str) -> str:
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>"
            f"{html.escape(title)}</title></head><body><h1>{html.escape(title)}</h1>"
            f"<p>{html.escape(text)}</p></body></html>")


def _ok_page() -> str:
    """The callback page for a completed sign-in (translated when the page is shown)."""
    return _callback_page(tr("Signed in"), tr("Signed in. You can close this tab and return to AMPI."))


def _fail_page() -> str:
    """The callback page for a failed or repeated callback (translated when the page is shown)."""
    return _callback_page(tr("Sign-in failed"), tr("Sign-in failed. You can close this tab."))


# ----------------------------------------------------------------------------------------------------------------
# login attempt
# ----------------------------------------------------------------------------------------------------------------

class LoginAttempt:
    """One pending sign-in: the browser URL, the loopback listener and the outcome of the callback."""

    def __init__(self, auth: ChatGPTAuth, *, url: str, redirect_uri: str, profile_id: str | None,
                 state: str, nonce: str, verifier: str, expected_client_id: str,
                 timeout_s: float) -> None:
        self.url = url
        self.redirect_uri = redirect_uri
        self.profile_id = profile_id
        self._auth = auth
        self._state = state
        self._nonce = nonce
        self._verifier = verifier
        self._expected_client_id = expected_client_id
        self._timeout_s = timeout_s
        self._loop: asyncio.AbstractEventLoop | None = None
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._wait: asyncio.Task[str] | None = None
        self._done = asyncio.Event()
        self._result: str | None = None
        self._error: BaseException | None = None
        self._answered = False
        self._closed = False
        self._timer: asyncio.TimerHandle | None = None

    # -- public API -------------------------------------------------------------------------------

    @property
    def done(self) -> bool:
        return self._done.is_set()

    def cancel(self) -> None:
        self._close_now()
        self._finish(AuthError(tr("ChatGPT sign-in was cancelled."), "cancelled"))

    async def wait(self) -> str:
        # Always through _run: it also cleans up the listener of an attempt that already ended (cancel or timeout
        # before anyone waited), so the loopback port is free for the next sign-in.
        if self._wait is None:
            self._wait = asyncio.ensure_future(self._run())
        return await asyncio.shield(self._wait)

    # -- internals --------------------------------------------------------------------------------

    async def _start(self) -> None:
        """Starts the loopback listener; the caller already set the redirect URI."""
        self._loop = asyncio.get_running_loop()
        app = web.Application()
        app.router.add_get(CALLBACK_PATH, self._handle)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        port = int(urlsplit(self.redirect_uri).port or 0)
        self._site = web.TCPSite(self._runner, "127.0.0.1", port)
        await self._site.start()
        if port == 0:
            # the operating system picked a free port; read it back from the listening socket
            sock = self._site._server.sockets[0]
            self.redirect_uri = f"http://127.0.0.1:{sock.getsockname()[1]}{CALLBACK_PATH}"

    async def _run(self) -> str:
        try:
            await self._done.wait()
        finally:
            timer, self._timer = self._timer, None
            if timer is not None:
                timer.cancel()
            self._closed = True
            await self._stop_listener()
        if self._result is not None:
            return self._result
        raise self._error or AuthError(tr("ChatGPT sign-in failed."), "failed")

    def _finish(self, error: BaseException | None = None, result: str | None = None) -> None:
        if self._done.is_set():
            return
        if error is not None:
            self._error = error
        else:
            self._result = result
        self._done.set()
        if self._wait is None and self._loop is not None and not self._loop.is_closed():
            # nobody waits (yet): finish the cleanup anyway; a later wait() picks up this task and its outcome
            self._wait = self._loop.create_task(self._run())
            self._wait.add_done_callback(lambda task: task.cancelled() or task.exception())

    def _close_now(self) -> None:
        """Close the listening socket at once; the waiting task finishes the cleanup on its next step."""
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()                      # a later timeout must not fire
        site = self._site
        if site is None or self._closed:
            return
        self._closed = True
        server = getattr(site, "_server", None)  # the asyncio server behind the site
        if server is not None:
            try:
                server.close()                  # closes the listening socket now; the runner cleanup follows
            except Exception:                   # pragma: no cover - best effort
                pass

    async def _stop_listener(self) -> None:
        """Close the listening socket and finish the runner (also called after the socket was closed early)."""
        site = self._site
        if site is not None:
            self._site = None
            try:
                await site.stop()
            except Exception:          # pragma: no cover - best effort
                pass
        runner = self._runner
        if runner is not None:
            try:
                await runner.cleanup()
            except Exception:          # pragma: no cover - best effort
                pass

    def _respond(self, page: str, status: int = 200) -> web.Response:
        return web.Response(status=status, text=page, content_type="text/html", charset="utf-8")

    async def _handle(self, request: web.Request) -> web.Response:
        query = dict(parse_qsl(request.query_string, keep_blank_values=True))
        if self._done.is_set() or self._answered:
            return self._respond(_fail_page())
        self._answered = True

        def fail(code: str, message: str, status: int | None = None) -> None:
            self._finish(AuthError(message, code, status))

        error = query.get("error")
        if error:
            if error == "access_denied":
                fail("denied", tr("ChatGPT sign-in was declined."))
            else:
                fail("error", tr("ChatGPT sign-in failed ({error}).", error=_clean(error)))
            return self._respond(_fail_page())
        if not hmac.compare_digest(query.get("state", ""), self._state):
            fail("state", tr("The ChatGPT sign-in response did not belong to this attempt."))
            return self._respond(_fail_page())
        client_id = query.get("client_id")
        if self.profile_id is None:
            if not client_id or client_id == DYNAMIC_CLIENT_ID:
                fail("client_id", tr("The ChatGPT registration did not return a client id."))
                return self._respond(_fail_page())
            issued = client_id
        else:
            if client_id is not None and client_id != self._expected_client_id:
                fail("client_id", tr("The ChatGPT sign-in returned a different client id."))
                return self._respond(_fail_page())
            issued = self._expected_client_id
        code = query.get("code")
        if not code:
            fail("callback", tr("The ChatGPT sign-in response had no authorization code."))
            return self._respond(_fail_page())
        try:
            await asyncio.shield(self._auth._complete(self, code, issued))
        except AuthError as exc:
            fail(exc.code or "failed", exc.message, exc.status)
            return self._respond(_fail_page())
        except Exception:          # noqa: BLE001 - never leak internals to the browser
            fail("failed", tr("ChatGPT sign-in failed."))
            return self._respond(_fail_page())
        return self._respond(_ok_page())


# ----------------------------------------------------------------------------------------------------------------
# manager
# ----------------------------------------------------------------------------------------------------------------

class ChatGPTAuth:
    """Stores the ChatGPT registrations in a folder and runs sign-in, refresh and sign-out against the issuer."""

    def __init__(self, folder: Path, *, issuer: str = ISSUER, verify_id_token=None, now=time.time,
                 http_timeout: float = 30.0) -> None:
        self.folder = Path(folder)
        self.issuer = issuer.rstrip("/")
        self._verify = verify_id_token
        self._now = now
        self.http_timeout = http_timeout
        self._discovery: dict | None = None
        self._discovery_at = 0.0
        self._jwks: dict | None = None
        self._jwks_at = 0.0
        self._jwks_url: str | None = None
        self._attempt: LoginAttempt | None = None
        self._locks: dict[str, asyncio.Lock] = {}

    # -- paths ------------------------------------------------------------------------------------

    @property
    def host_file(self) -> Path:
        return self.folder / "host.json"

    @property
    def profiles_folder(self) -> Path:
        return self.folder / "profiles"

    def _profile_file(self, profile_id: str) -> Path | None:
        pid = _valid_id(profile_id)
        return self.profiles_folder / f"{pid}.json" if pid else None

    def _verify_fn(self) -> Callable[..., dict]:
        if self._verify is None:
            from ampi.oidc import decode_and_verify_id_token      # lazy: written by another worker
            self._verify = decode_and_verify_id_token
        return self._verify

    # -- host id ----------------------------------------------------------------------------------

    def host_id(self) -> str:
        """The stable host id of this installation ("urn:uuid:<uuid4>"), created once and never overwritten.

        An existing host.json that cannot be read is not replaced: a new id would break the issuer's continuity for
        this computer, so the error asks the user to restore or delete the file.
        """
        data = _read_json(self.host_file)
        if isinstance(data, dict) and isinstance(data.get("host_id"), str) and data["host_id"].startswith("urn:uuid:"):
            return data["host_id"]
        if self.host_file.exists():
            raise AuthError(tr("The file host.json in the ChatGPT sign-in folder is damaged. Restore it from a "
                               "backup or delete it so AMPI creates a new one."), "host_file")
        value = f"urn:uuid:{uuid.uuid4()}"
        _write_json(self.host_file, {"host_id": value})
        return value

    # -- public views -----------------------------------------------------------------------------

    @staticmethod
    def _public(profile: dict) -> dict:
        scopes = profile.get("scopes") or []
        return {
            "id": profile.get("id"),
            "email": profile.get("email"),
            "name": profile.get("name"),
            "plan_usage": all(scope in scopes for scope in PLAN_SCOPES),
            "signed_in": bool(profile.get("refresh_token") or profile.get("access_token")),
            "expires_at": profile.get("expires_at"),
            "updated": profile.get("updated"),
        }

    def profiles(self) -> list[dict]:
        """The saved accounts, read from the folder every time (a profile imported by the CLI shows up at once)."""
        if not self.profiles_folder.is_dir():
            return []
        result = []
        for path in sorted(self.profiles_folder.glob("p*.json")):
            data = _read_json(path)
            if isinstance(data, dict) and data.get("id") == path.stem:
                result.append(self._public(data))
        result.sort(key=lambda p: p.get("updated") or 0)
        return result

    def profile(self, profile_id: str) -> dict | None:
        path = self._profile_file(profile_id)
        if path is None:
            return None
        data = _read_json(path)
        if not isinstance(data, dict) or data.get("id") != path.stem:
            return None
        return self._public(data)

    def _load(self, profile_id: str) -> dict | None:
        path = self._profile_file(profile_id)
        if path is None:
            return None
        data = _read_json(path)
        if not isinstance(data, dict) or data.get("id") != path.stem:
            return None
        return data

    def _store(self, profile: dict) -> None:
        path = self._profile_file(str(profile["id"]))
        if path is None:
            raise AuthError(tr("Unknown ChatGPT profile."), "unknown_profile")
        _write_json(path, profile)

    # -- HTTP to the issuer -----------------------------------------------------------------------

    async def _fetch_discovery(self) -> dict:
        if self._discovery is not None and self._now() - self._discovery_at < CACHE_MAX_AGE:
            return self._discovery
        url = f"{self.issuer}/.well-known/openid-configuration"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.http_timeout)) as session:
                async with session.get(url) as resp:
                    if resp.status != 200:
                        raise AuthError(tr("ChatGPT sign-in is currently unavailable."), "unavailable", resp.status)
                    data = await resp.json(content_type=None)
        except AuthError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            raise AuthError(tr("ChatGPT sign-in is currently unavailable."), "unavailable") from exc
        if not isinstance(data, dict):
            raise AuthError(tr("ChatGPT sign-in is currently unavailable."), "unavailable")
        for key in ("authorization_endpoint", "token_endpoint"):
            if not _under_issuer(data.get(key), self.issuer):
                raise AuthError(tr("The ChatGPT sign-in address is not trusted."), "untrusted_endpoint")
        if "jwks_uri" in data and not _under_issuer(data.get("jwks_uri"), self.issuer):
            raise AuthError(tr("The ChatGPT sign-in address is not trusted."), "untrusted_endpoint")
        if "revocation_endpoint" in data and data["revocation_endpoint"] is not None \
                and not _under_issuer(data.get("revocation_endpoint"), self.issuer):
            raise AuthError(tr("The ChatGPT sign-in address is not trusted."), "untrusted_endpoint")
        self._discovery = data
        self._discovery_at = self._now()
        return data

    async def _fetch_jwks(self, url: str, *, refresh: bool = False) -> dict:
        if not _under_issuer(url, self.issuer):
            raise AuthError(tr("The ChatGPT sign-in address is not trusted."), "untrusted_endpoint")
        if not refresh and self._jwks is not None and self._jwks_url == url \
                and self._now() - self._jwks_at < CACHE_MAX_AGE:
            return self._jwks
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.http_timeout)) as session:
                async with session.get(url) as resp:
                    if resp.status != 200:
                        raise AuthError(tr("ChatGPT sign-in is currently unavailable."), "unavailable", resp.status)
                    data = await resp.json(content_type=None)
        except AuthError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            raise AuthError(tr("ChatGPT sign-in is currently unavailable."), "unavailable") from exc
        if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
            raise AuthError(tr("ChatGPT sign-in is currently unavailable."), "unavailable")
        self._jwks = data
        self._jwks_url = url
        self._jwks_at = self._now()
        return data

    async def _post_form(self, url: str, form: dict[str, str]) -> tuple[int, Any]:
        """POST a form; returns (status, parsed JSON or None). Network problems raise aiohttp errors."""
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.http_timeout)) as session:
            async with session.post(url, data=form) as resp:
                text = await resp.text()
                try:
                    body = json.loads(text) if text else None
                except ValueError:
                    body = None
                return resp.status, body

    @staticmethod
    def _oauth_error(body: Any) -> str | None:
        if isinstance(body, dict) and isinstance(body.get("error"), str):
            return _clean(body["error"])
        return None

    # -- login ------------------------------------------------------------------------------------

    async def start_login(self, profile_id: str | None = None, *, port: int = DEFAULT_PORT,
                          timeout_s: float = 600.0) -> LoginAttempt:
        if self._attempt is not None and not self._attempt.done:
            self._attempt.cancel()
            await self._attempt._stop_listener()
        stored: dict | None = None
        if profile_id is not None:
            stored = self._load(profile_id)
            if stored is None:
                raise AuthError(tr("Unknown ChatGPT profile."), "unknown_profile")
            if not stored.get("client_id"):
                raise AuthError(tr("This ChatGPT profile has no saved client id. Please register again."),
                                "unknown_profile")
            client_id = stored["client_id"]
        else:
            client_id = DYNAMIC_CLIENT_ID

        discovery = await self._fetch_discovery()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        attempt = LoginAttempt(self, url="", redirect_uri=f"http://127.0.0.1:{port}{CALLBACK_PATH}",
                               profile_id=profile_id, state=state, nonce=nonce, verifier=verifier,
                               expected_client_id=client_id if profile_id is not None else "", timeout_s=timeout_s)
        try:
            await attempt._start()
        except OSError as exc:
            if attempt._runner is not None:
                await attempt._runner.cleanup()
            raise AuthError(tr("Port {port} is already in use. Close the other program or choose another port.",
                               port=port), "port_in_use") from exc
        params: list[tuple[str, str]] = [
            ("client_id", client_id),
            ("ext_agent_host_id", self.host_id()),
            ("response_type", "code"),
            ("redirect_uri", attempt.redirect_uri),
            ("scope", SCOPES),
            ("resource", RESOURCE),
            ("state", state),
            ("nonce", nonce),
            ("code_challenge_method", "S256"),
            ("code_challenge", _pkce_challenge(verifier)),
        ]
        if profile_id is None:
            params.insert(1, ("agent_name_hint", AGENT_NAME_HINT))
        endpoint = discovery["authorization_endpoint"]
        attempt.url = f"{endpoint}?{urlencode(params)}"
        self._attempt = attempt
        if timeout_s and timeout_s > 0:
            # The clock starts now, so a browser that never comes back still closes the listener (also when the
            # caller waits only much later, or never).
            attempt._timer = asyncio.get_running_loop().call_later(timeout_s, self._on_timeout, attempt)
        return attempt

    @staticmethod
    def _on_timeout(attempt: LoginAttempt) -> None:
        attempt._close_now()
        attempt._finish(AuthError(tr("The ChatGPT sign-in timed out. Please try again."), "timeout"))

    async def _complete(self, attempt: LoginAttempt, code: str, client_id: str) -> None:
        """Token exchange, ID-token verification and storing the profile."""
        discovery = await self._fetch_discovery()
        form = {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": attempt._verifier,
            "redirect_uri": attempt.redirect_uri,
            "resource": RESOURCE,
        }
        try:
            status, body = await self._post_form(discovery["token_endpoint"], form)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            raise AuthError(tr("ChatGPT sign-in is currently unavailable."), "unavailable") from exc
        if status != 200 or not isinstance(body, dict) or not body.get("access_token"):
            error = self._oauth_error(body)
            message = (tr("ChatGPT sign-in failed ({error}).", error=error) if error
                       else tr("The ChatGPT sign-in could not be completed."))
            raise AuthError(message, "token", status)

        claims = await self._verify_id_token(body, discovery, audience=client_id, nonce=attempt._nonce)
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise AuthError(tr("The ChatGPT sign-in returned an unusable identity."), "id_token")

        existing = self._load(attempt.profile_id) if attempt.profile_id else None
        if attempt.profile_id is not None:
            if existing is None:
                raise AuthError(tr("Unknown ChatGPT profile."), "unknown_profile")
            if existing.get("sub") != sub:
                # sign-in docs, section 4: "confirm the new ID token's verified identity matches the selected
                # account before replacing credentials"
                raise AuthError(tr("A different ChatGPT account was chosen. The account was not changed."), "identity")
            if existing.get("client_id") != client_id:
                raise AuthError(tr("The ChatGPT sign-in returned a different client id."), "client_id")
            profile_id = attempt.profile_id
            created = existing.get("created", self._now())
        else:
            profile_id = None
            created = self._now()

        scopes = str(body.get("scope") or "").split()
        expires_in = body.get("expires_in")
        now = float(self._now())
        try:
            expires_at = now + float(expires_in if expires_in is not None else 3600)
        except (TypeError, ValueError):
            expires_at = now + 3600.0
        earliest = _epoch(body.get("earliest_refresh_at"))
        profile = {
            "id": profile_id,
            "client_id": client_id,
            "issuer": self.issuer,
            "sub": sub,
            "email": claims.get("email") or (existing or {}).get("email"),
            "name": claims.get("name") or (existing or {}).get("name"),
            "scopes": scopes,
            "access_token": body.get("access_token"),
            "refresh_token": body.get("refresh_token"),
            "id_token": body.get("id_token"),
            "expires_at": expires_at,
            "earliest_refresh_at": earliest,
            "redirect_uri": attempt.redirect_uri,
            "created": created,
            "updated": now,
        }
        if profile_id is None:
            for _ in range(20):
                candidate = "p" + secrets.token_hex(4)
                if not (self.profiles_folder / f"{candidate}.json").exists():
                    profile["id"] = candidate
                    break
            else:                           # pragma: no cover
                raise AuthError(tr("ChatGPT sign-in failed."), "failed")
        if attempt.done:
            # cancelled or timed out while the tokens were exchanged: the user no longer expects this sign-in
            raise AuthError(tr("ChatGPT sign-in was cancelled."), "cancelled")
        self._store(profile)
        attempt._finish(result=str(profile["id"]))

    async def _verify_id_token(self, body: dict, discovery: dict, *, audience: str, nonce: str) -> dict:
        id_token = body.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise AuthError(tr("The ChatGPT sign-in returned no valid ID token."), "id_token")
        verify = self._verify_fn()
        jwks_url = discovery.get("jwks_uri")
        jwks = await self._fetch_jwks(jwks_url)          # refuses a jwks_uri outside the issuer
        # On an unknown key id the JWKS is fetched once more (it may have been rotated).
        for attempt_no in range(2):
            try:
                claims = verify(id_token, jwks, issuer=self.issuer, audience=audience, nonce=nonce,
                                now=float(self._now()))
                if not isinstance(claims, dict):
                    raise ValueError("claims")
                return claims
            except Exception as exc:          # TokenError from ampi.oidc, or any verifier failure
                if attempt_no == 0 and _is_unknown_keyid(exc):
                    jwks = await self._fetch_jwks(jwks_url, refresh=True)
                    continue
                raise AuthError(tr("The ChatGPT sign-in returned an invalid ID token."), "id_token") from exc
        raise AuthError(tr("The ChatGPT sign-in returned an invalid ID token."), "id_token")  # pragma: no cover

    # -- tokens -----------------------------------------------------------------------------------

    def _lock_for(self, profile_id: str) -> asyncio.Lock:
        lock = self._locks.get(profile_id)
        if lock is None:
            lock = self._locks[profile_id] = asyncio.Lock()
        return lock

    def _lock_file(self, profile_id: str) -> Path:
        return self.profiles_folder / f"{profile_id}.lock"

    async def _acquire_file_lock(self, profile_id: str) -> str | None:
        """Cross-process lock: create the file with O_EXCL, retry every 0.2 s up to 30 s, remove stale locks.

        Returns the owner mark written into the file (needed to release it), or None when the lock was not
        acquired. A lock counts as stale when its file was not touched for LOCK_STALE_S; the holder touches it
        before each network call, so a slow but live refresh keeps its lock.
        """
        _ensure_dir(self.profiles_folder)
        path = self._lock_file(profile_id)
        owner = f"{os.getpid()}-{secrets.token_hex(8)}"
        deadline = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                try:
                    os.write(fd, owner.encode("ascii"))
                finally:
                    os.close(fd)
                return owner
            except FileExistsError:
                try:
                    age = time.time() - path.stat().st_mtime
                    if age > LOCK_STALE_S:
                        path.unlink()                  # a crashed process left it behind
                        continue
                except FileNotFoundError:
                    continue
                except OSError:
                    pass
            except OSError:
                return None
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(LOCK_RETRY_S)

    def _touch_file_lock(self, profile_id: str, owner: str | None) -> None:
        """Mark a held lock as alive before a network call (a lock untouched for LOCK_STALE_S counts as stale)."""
        if owner is None:
            return
        try:
            os.utime(self._lock_file(profile_id))
        except OSError:
            pass

    def _release_file_lock(self, profile_id: str, owner: str | None) -> None:
        """Remove the lock only while it is still ours: a lock taken over as stale belongs to another process."""
        if owner is None:
            return
        path = self._lock_file(profile_id)
        try:
            if path.read_text(encoding="ascii") == owner:
                path.unlink()
        except (OSError, UnicodeDecodeError):
            pass

    async def access_token(self, profile_id: str) -> str:
        profile = self._load(profile_id)
        if profile is None:
            raise AuthError(tr("Unknown ChatGPT profile."), "unknown_profile")
        if not profile.get("access_token") and not profile.get("refresh_token"):
            raise AuthError(tr("Not signed in to ChatGPT."), "signed_out")
        if not all(scope in (profile.get("scopes") or []) for scope in PLAN_SCOPES):
            raise AuthError(tr("ChatGPT plan usage was not allowed for this account."), "plan_not_granted")
        now = float(self._now())
        expires_at = profile.get("expires_at")
        if profile.get("access_token") and expires_at is not None and now < float(expires_at) - REFRESH_MARGIN:
            return profile["access_token"]
        if profile.get("access_token") and expires_at is not None and now < float(expires_at):
            # Still valid for a short while: refresh only once the issuer allows it.
            earliest = profile.get("earliest_refresh_at")
            if earliest is None or now < float(earliest):
                return profile["access_token"]
        return await self._refresh(profile_id)

    async def _refresh(self, profile_id: str) -> str:
        async with self._lock_for(profile_id):
            owner = await self._acquire_file_lock(profile_id)
            try:
                # Re-read: another task or process may have refreshed in the meantime.
                profile = self._load(profile_id)
                if profile is None:
                    raise AuthError(tr("Unknown ChatGPT profile."), "unknown_profile")
                now = float(self._now())
                expires_at = profile.get("expires_at")
                if profile.get("access_token") and expires_at is not None and now < float(expires_at):
                    # Another task or process refreshed already: use its token. A token that is still valid but
                    # before earliest_refresh_at is also kept: "never earlier ... unless the token has expired".
                    earliest = profile.get("earliest_refresh_at")
                    if now < float(expires_at) - REFRESH_MARGIN or earliest is None or now < float(earliest):
                        return profile["access_token"]
                if not profile.get("refresh_token"):
                    raise AuthError(tr("Not signed in to ChatGPT."), "signed_out")
                if owner is None:
                    # Another process holds the lock (or the folder takes no lock file). Refreshing anyway could
                    # spend the same single-use refresh token twice, and the loser would sign the account out.
                    raise AuthError(tr("ChatGPT is currently unavailable. Please try again later."), "busy")
                self._touch_file_lock(profile_id, owner)
                discovery = await self._fetch_discovery()
                self._touch_file_lock(profile_id, owner)
                form = {
                    "grant_type": "refresh_token",
                    "client_id": profile["client_id"],
                    "refresh_token": profile["refresh_token"],
                    "resource": RESOURCE,
                }
                try:
                    status, body = await self._post_form(discovery["token_endpoint"], form)
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                    raise AuthError(tr("ChatGPT is currently unavailable. Please try again later."),
                                    "unavailable") from exc
                if status >= 500:
                    raise AuthError(tr("ChatGPT is currently unavailable. Please try again later."),
                                    "unavailable", status)
                if status != 200 or not isinstance(body, dict) or not body.get("access_token"):
                    error = self._oauth_error(body)
                    if status in (400, 401) and error in TERMINAL_REFRESH_ERRORS:
                        # "Clear unusable tokens and repeat OAuth with the saved issued client ID."
                        for field in TOKEN_FIELDS:
                            profile[field] = None
                        profile["expires_at"] = None
                        profile["earliest_refresh_at"] = None
                        profile["updated"] = now
                        self._store(profile)
                        raise AuthError(tr("The ChatGPT sign-in has expired. Please sign in again."),
                                        "reauth_required", status)
                    raise AuthError(tr("ChatGPT sign-in could not be refreshed."), "refresh_failed", status)
                expires_in = body.get("expires_in")
                try:
                    expires_at = now + float(expires_in if expires_in is not None else 3600)
                except (TypeError, ValueError):
                    expires_at = now + 3600.0
                profile["access_token"] = body["access_token"]
                if body.get("refresh_token"):
                    profile["refresh_token"] = body["refresh_token"]
                if body.get("id_token"):
                    profile["id_token"] = body["id_token"]
                if body.get("scope"):
                    profile["scopes"] = str(body["scope"]).split()
                profile["expires_at"] = expires_at
                profile["earliest_refresh_at"] = _epoch(body.get("earliest_refresh_at"))
                profile["updated"] = now
                self._store(profile)
                return profile["access_token"]
            finally:
                self._release_file_lock(profile_id, owner)

    # -- logout -----------------------------------------------------------------------------------

    async def logout(self, profile_id: str) -> bool:
        profile = self._load(profile_id)
        if profile is None:
            raise AuthError(tr("Unknown ChatGPT profile."), "unknown_profile")
        revoked = False
        refresh_token = profile.get("refresh_token")
        if refresh_token:
            try:
                discovery = await self._fetch_discovery()
                endpoint = discovery.get("revocation_endpoint")
                if _under_issuer(endpoint, self.issuer):
                    async with self._lock_for(profile_id):
                        owner = await self._acquire_file_lock(profile_id)
                        try:
                            status, _ = await self._post_form(endpoint, {
                                "token": refresh_token,
                                "token_type_hint": "refresh_token",
                                "client_id": profile.get("client_id", ""),
                            })
                            revoked = status == 200
                        finally:
                            self._release_file_lock(profile_id, owner)
            except (AuthError, aiohttp.ClientError, asyncio.TimeoutError, OSError):
                revoked = False
        async with self._lock_for(profile_id):
            current = self._load(profile_id) or profile
            for field in TOKEN_FIELDS:
                current[field] = None
            current["expires_at"] = None
            current["earliest_refresh_at"] = None
            current["updated"] = float(self._now())
            self._store(current)
        return revoked

    # -- export / import --------------------------------------------------------------------------

    def export_profile(self, profile_id: str) -> str:
        """Export a sign-in as JSON text, to import it on another machine (e.g. a headless server).

        After the export the importing machine owns the token refreshes: this machine must not use the profile
        any more (sign it out locally without revoking, or remove its profile file). The export carries no host id.
        """
        profile = self._load(profile_id)
        if profile is None:
            raise AuthError(tr("Unknown ChatGPT profile."), "unknown_profile")
        payload = {"format": EXPORT_FORMAT, "version": EXPORT_VERSION, "profile": profile}
        return json.dumps(payload, ensure_ascii=False)

    def import_profile(self, text: str) -> str:
        try:
            data = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise AuthError(tr("The ChatGPT sign-in export is not valid."), "invalid_export") from exc
        if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT:
            raise AuthError(tr("The ChatGPT sign-in export is not valid."), "invalid_export")
        if data.get("version") != EXPORT_VERSION:
            raise AuthError(tr("The ChatGPT sign-in export has an unsupported version."), "invalid_export")
        source = data.get("profile")
        if not isinstance(source, dict):
            raise AuthError(tr("The ChatGPT sign-in export is not valid."), "invalid_export")
        for field in ("id", "sub", "issuer", "client_id"):
            value = source.get(field)
            if not isinstance(value, str) or not value:
                raise AuthError(tr("The ChatGPT sign-in export is not valid."), "invalid_export")
        if not isinstance(source.get("refresh_token"), str) or not source["refresh_token"]:
            # A signed-out export must not replace a working sign-in of the same account with empty tokens.
            raise AuthError(tr("The exported ChatGPT account is signed out. Sign in again with: "
                               "ampi auth chatgpt login --export FILE"), "signed_out")
        if source["issuer"].rstrip("/") != self.issuer:
            raise AuthError(tr("The ChatGPT sign-in export belongs to a different sign-in service."),
                            "issuer_mismatch")
        profile_id = _valid_id(source["id"])
        if profile_id is None:
            profile_id = "p" + secrets.token_hex(4)
        existing = self._load(profile_id)
        if existing is not None and existing.get("sub") != source["sub"]:
            raise AuthError(tr("A different ChatGPT account is already saved under this profile."), "identity")
        now = float(self._now())
        profile = {
            "id": profile_id,
            "client_id": source.get("client_id"),
            "issuer": self.issuer,
            "sub": source["sub"],
            "email": source.get("email"),
            "name": source.get("name"),
            "scopes": list(source.get("scopes") or []) if isinstance(source.get("scopes"), list) else [],
            "access_token": source.get("access_token"),
            "refresh_token": source["refresh_token"],
            "id_token": source.get("id_token"),
            "expires_at": _epoch(source.get("expires_at")),
            "earliest_refresh_at": _epoch(source.get("earliest_refresh_at")),
            "redirect_uri": source.get("redirect_uri"),
            "created": _epoch(source.get("created")) or now,
            "updated": now,
        }
        self._store(profile)
        return profile_id


# ----------------------------------------------------------------------------------------------------------------
# configured manager
# ----------------------------------------------------------------------------------------------------------------

_manager: ChatGPTAuth | None = None


def configure(folder: Path) -> ChatGPTAuth:
    global _manager
    _manager = ChatGPTAuth(folder)
    return _manager


def manager() -> ChatGPTAuth:
    if _manager is None:
        raise AuthError(tr("ChatGPT sign-in is not set up."), "not_configured")
    return _manager
