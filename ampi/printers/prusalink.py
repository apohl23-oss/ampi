"""Driver for printers running PrusaLink, over its modern ``/api/v1/*`` HTTP API (polling, no push).

Clean-room implementation from PrusaLink's published API/OpenAPI documentation: ``GET /api/v1/info``
identifies the host, ``GET /api/v1/status`` gives the state, files are uploaded with a raw ``PUT`` to
``/api/v1/files/{storage}/{name}`` and started with a ``POST`` to the same path, pause/resume/cancel
address ``/api/v1/job/{id}``. Every ``/api/v1/*`` call uses HTTP Digest (the ``maker`` user on Buddy
printers; the password is the code shown on the printer) -- an ``X-Api-Key`` is never sent on the v1
tier, and the legacy OctoPrint-shaped tier is not used at all in phase 8a (a printer whose firmware
only offers the older upload path gets no upload).
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import secrets
import time
from urllib.parse import quote, urlsplit

import aiohttp

from .. import __version__
from ..i18n import N_, tr, tr_marked
from ..model import ACTIVE, Heater, PrinterState, status_label
from .base import GCODE_ONLY, NotSupported, PrinterDriver, PrinterError

log = logging.getLogger(__name__)

UPLOAD_TIMEOUT_S = 900        # a large file over a slow WLAN, as in the Moonraker driver
AUTH_TEXT = N_("Sign-in failed: check the user name and password.")
CONTROL_TEXT = N_("These sign-in details may not control the printer.")
WRONG_TYPE_TEXT = N_("This does not look like a PrusaLink printer.")
NO_CAMERA_TEXT = N_("This printer has no camera AMPI can use.")
UPLOAD_UNSUPPORTED_TEXT = N_("This printer cannot upload files (its firmware needs the older upload path).")
NO_JOB_TEXT = N_("No print is running on this printer.")


class _AuthFailed(Exception):
    """Digest was refused twice; run() reports it as the state message instead of going offline silently."""


def _num(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _time(value) -> float | None:
    number = _num(value)
    return number if number is not None and number >= 0 else None


# --- HTTP Digest (RFC 7616, MD5 and SHA-256) ---------------------------------------------------------------

def _hash(algorithm: str, text: str) -> str:
    raw = str(algorithm or "MD5").upper()
    base = raw[:-5] if raw.endswith("-SESS") else raw      # SHA-256-SESS hashes like SHA-256 (sess folds into HA1)
    name = base.replace("-", "")
    if name == "SHA256":
        return hashlib.sha256(text.encode()).hexdigest()
    if name == "MD5":
        return hashlib.md5(text.encode()).hexdigest()
    raise ValueError(f"Unsupported Digest algorithm: {algorithm}")


def digest_header(method: str, uri: str, username: str, password: str, challenge: dict, nc: int,
                  cnonce: str) -> str:
    """The ``Authorization: Digest ...`` value for one request. Pure function (known-vector testable).

    ``challenge`` carries realm/nonce and optionally qop, algorithm and opaque. A ``-sess`` algorithm
    folds the client nonce into HA1, as RFC 7616 requires. Without a qop the legacy RFC 2069 form
    (no nc/cnonce/response fields beyond uri) is used.
    """
    realm, nonce = str(challenge.get("realm") or ""), str(challenge.get("nonce") or "")
    algorithm = str(challenge.get("algorithm") or "MD5")
    ha1 = _hash(algorithm, f"{username}:{realm}:{password}")
    if algorithm.upper().endswith("-SESS"):
        ha1 = _hash(algorithm, f"{ha1}:{nonce}:{cnonce}")
    ha2 = _hash(algorithm, f"{method.upper()}:{uri}")
    qop = str(challenge.get("qop") or "")
    fields = [f'username="{username}"', f'realm="{realm}"', f'nonce="{nonce}"', f'uri="{uri}"',
              f'response="{_hash(algorithm, f"{ha1}:{nonce}:{ha2}")}"']
    if qop:
        chosen = "auth" if "auth" in qop.split(",") else qop.split(",")[0].strip()
        fields += [f'qop={chosen}', f'nc={nc:08x}', f'cnonce="{cnonce}"',
                   f'response="{_hash(algorithm, f"{ha1}:{nonce}:{nc:08x}:{cnonce}:{chosen}:{ha2}")}"']
        fields.pop(4)                                       # the no-qop response above is replaced
    if challenge.get("algorithm"):
        fields.append(f'algorithm={algorithm}')
    if challenge.get("opaque"):
        fields.append(f'opaque="{challenge["opaque"]}"')
    return "Digest " + ", ".join(fields)


def parse_challenge(header: str) -> dict:
    """Parses a ``WWW-Authenticate: Digest ...`` header into a dict; {} when it is not a Digest challenge."""
    if not header or not header.strip().lower().startswith("digest"):
        return {}
    rest = header.strip()[len("Digest"):].strip()
    out: dict = {}
    parts, current, quoted = [], "", False
    for char in rest:
        if char == '"':
            quoted = not quoted
        if char == "," and not quoted:
            parts.append(current)
            current = ""
        else:
            current += char
    parts.append(current)
    for part in parts:
        if "=" in part:
            key, value = part.split("=", 1)
            out[key.strip().lower()] = value.strip().strip('"')
    return out


# --- Pure mapping: payloads -> PrinterState (unit-testable without HTTP) -----------------------------------

STATUS_MAP = {"IDLE": "standby", "READY": "standby", "BUSY": "busy", "PRINTING": "printing",
              "PAUSED": "paused", "FINISHED": "complete", "STOPPED": "cancelled", "ERROR": "error",
              "ATTENTION": "busy"}        # ATTENTION needs the user (runout, MMU, dialog); AMPI has no such status


def map_status(printer: dict) -> tuple[str, str, str]:
    """(status, message, error) from ``printer.state`` of /api/v1/status. Unknown values become busy with
    the word kept verbatim -- never a status outside model.STATUSES."""
    printer = printer if isinstance(printer, dict) else {}
    word = str(printer.get("state") or "")
    status_printer = printer.get("status_printer") if isinstance(printer.get("status_printer"), dict) else {}
    note = str(status_printer.get("message") or "")
    status = STATUS_MAP.get(word)
    if status is None:
        return "busy", word or note, ""
    if status == "error":
        return status, note, note
    if word == "ATTENTION":
        return status, note or tr("The printer needs attention."), ""
    return status, note if status == "busy" else "", ""


def looks_like_prusalink(version: dict) -> bool:
    """The modern /api/version shape: ``api``/``version``/``printer``/``firmware`` -- never the legacy
    OctoPrint-shaped fields (``server``/``original``)."""
    if not isinstance(version, dict):
        return False
    return bool(version.get("api") and version.get("printer") and version.get("firmware"))


def choose_storage(storage_list) -> str | None:
    """The writable print storage segment (no leading/trailing slash): the first available, not read-only
    entry, LOCAL before USB before SDCARD. Never a guessed literal -- the segment comes from the printer."""
    entries = [e for e in (storage_list or []) if isinstance(e, dict) and e.get("available") and not e.get("read_only")]
    for kind in ("LOCAL", "USB", "SDCARD"):
        for entry in entries:
            if str(entry.get("type") or "").upper() == kind:
                segment = str(entry.get("path") or "").strip("/")
                if segment:
                    return segment
    return None


def _job_file(job: dict) -> dict:
    file = job.get("file") if isinstance(job, dict) else None
    return file if isinstance(file, dict) else {}


def apply_state(state: PrinterState, payload: dict, job: dict | None = None, *, previous_status: str = "",
                finished_seen: bool = False) -> None:
    """Fills a PrinterState from one /api/v1/status payload (plus the /api/v1/job payload when fetched).

    The status payload's job has no file fields, so the filename comes from the job payload and may lag
    one poll; axis positions are not mapped (x/y exist only when the printer is not moving).
    A multi-tool printer (XL) still reports a single nozzle here -- v1 has no per-tool telemetry.
    """
    payload = payload if isinstance(payload, dict) else {}
    printer = payload.get("printer") if isinstance(payload.get("printer"), dict) else {}
    status, message, error = map_status(printer)
    if status == "complete" and (previous_status == "complete" or finished_seen):
        status, message, error = "standby", "", ""        # complete is reported for one publish cycle only
    state.status, state.message, state.error = status, message, error
    status_job = payload.get("job") if isinstance(payload.get("job"), dict) else {}
    file = _job_file(job or {})
    state.filename = str(file.get("display_name") or file.get("name") or state.filename or "")
    if not status_job and status not in ACTIVE and status != "complete":
        state.filename = str(file.get("display_name") or file.get("name") or "")
    # current progress/times always from this poll's status job; the fetched job only fills gaps
    source = dict(status_job)
    if isinstance(job, dict):
        for key in ("progress", "time_printing", "time_remaining"):
            if source.get(key) is None and job.get(key) is not None:
                source[key] = job[key]
    progress = _num(source.get("progress"))               # percent 0..100
    if status == "complete":
        state.progress = 1.0
    elif progress is not None:
        state.progress = min(1.0, max(0.0, progress / 100.0))
    else:
        state.progress = None
    if status in ACTIVE or status == "complete":
        state.elapsed_s = _time(source.get("time_printing"))
        state.remaining_s = 0.0 if status == "complete" else _time(source.get("time_remaining"))
    else:
        state.elapsed_s = state.remaining_s = None
    heaters: list[Heater] = []
    if _num(printer.get("temp_nozzle")) is not None or _num(printer.get("target_nozzle")) is not None:
        heaters.append(Heater("tool0", tr("Nozzle"), "nozzle", _num(printer.get("temp_nozzle")),
                              _num(printer.get("target_nozzle")) or 0.0, settable=False))
    if _num(printer.get("temp_bed")) is not None or _num(printer.get("target_bed")) is not None:
        heaters.append(Heater("bed", tr("Bed"), "bed", _num(printer.get("temp_bed")),
                              _num(printer.get("target_bed")) or 0.0, settable=False))
    state.heaters = heaters                               # read-only in AMPI: v1 has no setpoint endpoints
    state.active_tool = ""
    state.fans = []
    storage = payload.get("storage") if isinstance(payload.get("storage"), dict) else {}
    free = _num(storage.get("free_space"))
    state.disk_free_gb = round(free / 1e9, 2) if free is not None and free >= 0 else None
    state.position = None


# --- The driver --------------------------------------------------------------------------------------------

class PrusaLinkPrinter(PrinterDriver):
    kind = "prusalink"

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        host, port = cfg["host"], int(cfg.get("port") or 80)
        netloc = host if port == 80 else f"{host}:{port}"
        self.base = f"http://{netloc}"
        self.username = str(cfg.get("username") or "maker")
        self.password = str(cfg.get("password") or "")
        self.serial = str(cfg.get("serial") or "").strip()   # stored for de-duplication, filled from /api/v1/info
        self._session: aiohttp.ClientSession | None = None
        self._challenge: dict = {}
        self._nc = 0
        self._storage: str | None = None
        self._can_put = False
        self._job_id: int | None = None
        self._camera_id: str | None = None
        self._last_snapshot: tuple[bytes, str] | None = None
        self._last: dict | None = None
        self._last_job: dict | None = None
        self._finished_seen = False
        self._published: dict | None = None
        self._published_at = 0.0

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15),
                                                  headers={"User-Agent": f"AMPI/{__version__}",
                                                           "Accept": "application/json"})
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    def _same_host(self, url: str) -> bool:
        """True only for the printer's own origin: scheme + host + effective port."""
        try:
            a, b = urlsplit(url), urlsplit(self.base)
            def eff(u):
                return u.port or (443 if u.scheme.lower() == "https" else 80)
            return (a.scheme.lower() == b.scheme.lower() and (a.hostname or "").lower() == (b.hostname or "").lower()
                    and eff(a) == eff(b))
        except ValueError:
            return False

    async def _raw(self, method: str, url: str, *, data=None, headers: dict | None = None,
                   timeout: float = 15) -> tuple[int, dict, bytes]:
        """One request with Digest: a cached (or freshly challenged) login, retried once on a 401 with a
        new challenge; a second 401 raises _AuthFailed. The password never reaches a log line."""
        session = await self._ensure_session()
        base_headers = dict(headers or {})
        for attempt in range(2):
            send_headers = dict(base_headers)
            if self._challenge and self._same_host(url):
                self._nc += 1
                uri = urlsplit(url).path or "/"
                if urlsplit(url).query:
                    uri += "?" + urlsplit(url).query
                send_headers["Authorization"] = digest_header(method, uri, self.username, self.password,
                                                              self._challenge, self._nc,
                                                              secrets.token_hex(8))
            async with session.request(method, url, data=data, headers=send_headers,
                                       timeout=aiohttp.ClientTimeout(total=timeout),
                                       allow_redirects=False) as resp:
                body = await resp.read()
                if resp.status == 401 and attempt == 0:
                    challenge = parse_challenge(resp.headers.get("WWW-Authenticate", ""))
                    if challenge:
                        self._challenge, self._nc = challenge, 0
                        continue
                if resp.status == 401 and attempt == 1:
                    self._challenge = {}
                    raise _AuthFailed
                if resp.status == 401:
                    raise _AuthFailed          # 401 without a Digest challenge: never a silent success
                return resp.status, dict(resp.headers), body
        raise _AuthFailed                                 # pragma: no cover - loop always returns or raises

    async def _request(self, method: str, path: str, *, json_body=None, data=None, extra: dict | None = None,
                       timeout: float = 15, handled: tuple[int, ...] = ()) -> tuple[int, object]:
        """(status, parsed JSON or None). Statuses in `handled` are returned for the caller; any other
        >= 400 raises PrinterError with the server's error `title` only (never a body wholesale)."""
        headers = dict(extra or {})
        if json_body is not None:
            headers.setdefault("Content-Type", "application/json")
            data = json.dumps(json_body).encode()
        status, _resp_headers, body = await self._raw(method, self.base + path, data=data, headers=headers,
                                                      timeout=timeout)
        parsed: object = None
        if body:
            try:
                parsed = json.loads(body)
            except ValueError:
                parsed = None
        if status >= 400 and status not in handled:
            detail = ""
            if isinstance(parsed, dict):
                detail = str(parsed.get("title") or parsed.get("code") or "")
            raise PrinterError(tr("Printer reported error {status}: {detail}",
                                  status=status, detail=detail or f"HTTP {status}"))
        return status, parsed

    # --- Connection and polling ----------------------------------------------------------------------------

    async def run(self) -> None:
        await self._ensure_session()
        try:
            status, info = await self._request("GET", "/api/v1/info", handled=(401,))
            if not isinstance(info, dict) or not str(info.get("serial") or ""):
                self.set_offline(tr_marked(WRONG_TYPE_TEXT))
                return
            self.serial = str(info["serial"])             # durable correlator, kept for de-duplication
            nozzle = _num(info.get("nozzle_diameter"))
            if nozzle is not None and nozzle > 0:
                self.state.nozzle_diameter = nozzle       # passed through; min_extrusion_temp is not used
            log.info("%s: PrusaLink %s at %s", self.state.name, info.get("name") or "", info.get("hostname") or "")
            status, version = await self._request("GET", "/api/version", handled=(401,))
            if not looks_like_prusalink(version if isinstance(version, dict) else {}):
                self.set_offline(tr_marked(WRONG_TYPE_TEXT))
                return
            capabilities = version.get("capabilities") if isinstance(version.get("capabilities"), dict) else {}
            self._can_put = capabilities.get("upload-by-put") is True
            await self._resolve_storage()
            await self._detect_camera()
            self.state.can_upload = self._can_put and self._storage is not None
            self.state.upload_note = "" if self.state.can_upload else tr_marked(UPLOAD_UNSUPPORTED_TEXT)
            self.state.can_list_files = False
            self.state.can_control = True
            while True:
                await self._poll_once()
                interval = 2.0 if self.state.status in ACTIVE else 5.0
                await asyncio.sleep(interval)
        except _AuthFailed:
            self.set_offline(tr_marked(AUTH_TEXT))

    async def _resolve_storage(self) -> str | None:
        status, data = await self._request("GET", "/api/v1/storage", handled=(401, 404))
        entries = data.get("storage_list") if isinstance(data, dict) else None
        self._storage = choose_storage(entries) if status == 200 else None
        return self._storage

    async def _poll_once(self) -> None:
        """One poll: GET /api/v1/status; the job payload is fetched only when one is running but its file
        is not known yet (or right after a start). Publishes on change (and as a 30 s heartbeat)."""
        status, payload = await self._request("GET", "/api/v1/status", timeout=10, handled=(401,))
        if not isinstance(payload, dict):
            payload = {}
        self._last = payload
        status_job = payload.get("job") if isinstance(payload.get("job"), dict) else {}
        job_id = status_job.get("id")
        if isinstance(job_id, int) and not isinstance(job_id, bool):
            if self._job_id is not None and job_id != self._job_id:
                self._last_job = None                     # a new print: its file comes with the next job fetch
                self.state.filename = ""                  # never the previous print's name for the new job
            self._job_id = job_id
        else:
            # No usable current id (missing/invalid, even in a non-empty progress-only job object):
            # never reuse an earlier job's id or file for display or for a pause/resume/cancel.
            self._job_id = None
            self._last_job = None
        camera = payload.get("camera") if isinstance(payload.get("camera"), dict) else {}
        if camera.get("id"):
            self._camera_id = str(camera["id"])
        mapped, _msg, _err = map_status(payload.get("printer") if isinstance(payload.get("printer"), dict) else {})
        if mapped in ACTIVE:
            self._finished_seen = False
        raw_word = str((payload.get("printer") or {}).get("state") or "") if isinstance(payload.get("printer"), dict) else ""
        job = self._last_job
        if mapped in ACTIVE and (self._job_id is None or not _job_file(job or {})):
            fetched = await self._fetch_job(keep_on_204=True)
            if fetched is not None:
                job = fetched
        previous = self.state.status
        apply_state(self.state, payload, job, previous_status=previous, finished_seen=self._finished_seen)
        if raw_word == "FINISHED" and self.state.status == "complete":
            self._finished_seen = True
        if self._job_id is None:
            self.state.filename = ""
        self.state.online = True
        snapshot = dataclasses.asdict(self.state)
        snapshot.pop("updated", None)
        now = time.monotonic()
        if snapshot != self._published or now - self._published_at >= 30:
            self._published, self._published_at = snapshot, now
            self.publish()

    async def _fetch_job(self, *, keep_on_204: bool = False) -> dict | None:
        """GET /api/v1/job: the payload (with file + id), or None on 204 (no job)."""
        status, data = await self._request("GET", "/api/v1/job", timeout=10, handled=(204, 401))
        if status == 204 or not isinstance(data, dict):
            if not keep_on_204:
                self._job_id = None
                self._last_job = None
            return None
        self._last_job = data
        job_id = data.get("id")
        if isinstance(job_id, int) and not isinstance(job_id, bool):
            self._job_id = job_id
        else:
            self._job_id = None                            # a fetched payload without an id grants no command target
        return data

    def refresh(self) -> None:
        if self.state.status == "complete":
            return      # the complete report is one publish cycle; a refresh must not cancel it
        if self._last:
            apply_state(self.state, self._last, self._last_job, previous_status=self.state.status,
                        finished_seen=self._finished_seen)

    # --- Camera (snapshot only; v1 has no stream) -----------------------------------------------------------

    async def _detect_camera(self) -> None:
        override = self.cfg.get("camera_url") or ""
        if override:
            self.state.camera = True
            return
        try:
            status, data = await self._request("GET", "/api/v1/cameras", handled=(401, 403, 404, 503))
        except Exception:
            log.debug("%s: camera probe failed; continuing without a camera", self.state.name)
            status, data = 0, None
        if status == 200 and isinstance(data, list) and data:
            ids = [str(e["camera_id"]) for e in data if isinstance(e, dict) and e.get("camera_id")]
            if ids:
                self._camera_id = self._camera_id if self._camera_id in ids else ids[0]
                self.state.camera = True
                self.state.camera_note = ""
                return
        self.state.camera = False
        self.state.camera_note = tr_marked(NO_CAMERA_TEXT)

    async def snapshot(self) -> tuple[bytes, str] | None:
        override = self.cfg.get("camera_url") or ""
        if override:
            url = override
            if url.startswith("/"):
                url = self.base + url
            # foreign origins are fetched without credentials (_raw only signs same-origin URLs)
            try:
                status, _headers, body = await self._raw("GET", url, timeout=10)
            except _AuthFailed:
                return None
            except Exception:
                return None
            if status == 200 and body:
                self._last_snapshot = (body, "image/png")
                return self._last_snapshot
            return None
        path = f"/api/v1/cameras/{quote(self._camera_id, safe='')}/snap" if self._camera_id else "/api/v1/cameras/snap"
        try:
            status, headers, body = await self._raw("GET", self.base + path, timeout=10)
        except _AuthFailed:
            return None
        if status == 200 and body:
            kind = (headers.get("Content-Type") or "image/png").split(";")[0]
            self._last_snapshot = (body, kind)
            return self._last_snapshot
        if status == 304:
            return self._last_snapshot
        return None                                       # 204 = no image yet, 403/503 = no camera

    # --- Commands --------------------------------------------------------------------------------------------

    async def _ensure_job_id(self) -> int:
        if self._job_id is None:
            await self._fetch_job(keep_on_204=True)
        if self._job_id is None:
            raise PrinterError(tr_marked(NO_JOB_TEXT))
        return self._job_id

    async def _job_command(self, suffix: str, method: str, action: str) -> None:
        job_id = await self._ensure_job_id()
        try:
            status, _data = await self._request(method, f"/api/v1/job/{job_id}/{suffix}" if suffix else f"/api/v1/job/{job_id}",
                                                handled=(401, 403, 404, 409))
        except _AuthFailed:
            raise PrinterError(tr_marked(AUTH_TEXT)) from None
        if status == 401:
            raise PrinterError(tr_marked(AUTH_TEXT))
        if status == 403:
            raise PrinterError(tr_marked(CONTROL_TEXT))
        if status in (404, 409):
            try:
                await self._fetch_job()                   # so the next command can succeed
            except _AuthFailed:
                raise PrinterError(tr_marked(AUTH_TEXT)) from None
            raise PrinterError(tr("The printer cannot {action} right now: it is {status}.",
                                  action=action, status=status_label(self.state.status)))
        if status != 204:
            raise PrinterError(tr("Printer reported error {status}: {detail}", status=status,
                                  detail=f"HTTP {status}"))

    async def pause(self) -> None:
        await self._job_command("pause", "PUT", tr("pause"))

    async def resume(self) -> None:
        await self._job_command("resume", "PUT", tr("resume"))

    async def cancel(self) -> None:
        await self._job_command("", "DELETE", tr("cancel"))

    async def set_temperature(self, heater_id: str, target: float) -> None:
        raise NotSupported(tr("This printer's heaters cannot be set from AMPI."))

    async def set_fan(self, fan_id: str, speed: float) -> None:
        raise NotSupported(tr("This printer's fan cannot be set from AMPI."))

    async def heaters_off(self) -> None:
        raise NotSupported(tr("This printer's heaters cannot be set from AMPI."))

    # --- Upload and start --------------------------------------------------------------------------------------

    def _file_path(self, storage: str, filename: str) -> str:
        return f"/api/v1/files/{storage}/{quote(filename, safe='')}"

    async def upload(self, filename: str, data: bytes) -> None:
        """Raw PUT of the checked file (Print-After-Upload: ?0); the hub starts it in a second step."""
        if not self._can_put:
            raise NotSupported(tr_marked(UPLOAD_UNSUPPORTED_TEXT))
        if not filename.lower().endswith((".gcode", ".bgcode")):
            raise PrinterError(tr_marked(GCODE_ONLY))
        if "/" in filename or "\\" in filename or any(ord(c) < 32 for c in filename):
            raise PrinterError(tr("The file name is not valid."))
        storage = self._storage or await self._resolve_storage()
        if storage is None:
            raise PrinterError(tr("The printer does not know this storage."))
        headers = {"Content-Type": "application/octet-stream", "Overwrite": "?1",
                   "Print-After-Upload": "?0"}
        started = time.monotonic()
        log.info("%s: sending %s (%d KB)", self.state.name, filename, len(data) // 1024)
        try:
            status, _headers, _body = await self._raw("PUT", self.base + self._file_path(storage, filename),
                                                      data=data, headers=headers, timeout=UPLOAD_TIMEOUT_S)
            if status == 404:
                storage = await self._resolve_storage()    # unknown storage: re-resolve once, retry once
                if storage is None:
                    raise PrinterError(tr("The printer does not know this storage."))
                status, _headers, _body = await self._raw("PUT", self.base + self._file_path(storage, filename),
                                                          data=data, headers=headers, timeout=UPLOAD_TIMEOUT_S)
        except _AuthFailed:
            raise PrinterError(tr_marked(AUTH_TEXT)) from None
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise PrinterError(tr("The file could not be sent: {error}", error=exc or type(exc).__name__)) from exc
        if status == 201:
            pass
        elif status == 409:
            raise PrinterError(tr("The printer is busy right now; the file was not sent."))
        elif status == 403:
            raise PrinterError(tr_marked(CONTROL_TEXT))
        elif status == 404:
            raise PrinterError(tr("The printer does not know this storage."))
        else:
            raise PrinterError(tr("Printer reported error {status}: {detail}", status=status,
                                  detail=f"HTTP {status}"))
        log.info("%s: %s sent in %.1f s", self.state.name, filename, time.monotonic() - started)

    async def start_print(self, filename: str, mappings=None, leveling: bool = False,
                          plate: int | None = None, flow_cali: bool = False) -> None:
        """Starts a stored file (POST /api/v1/files/{storage}/{name}, body ignored)."""
        if self.state.status in ACTIVE:
            raise PrinterError(tr("The printer is already printing."))
        if "/" in filename or "\\" in filename or any(ord(c) < 32 for c in filename):
            raise PrinterError(tr("The file name is not valid."))
        storage = self._storage or await self._resolve_storage()
        if storage is None:
            raise PrinterError(tr("The printer does not know this storage."))
        try:
            status, _data = await self._request("POST", self._file_path(storage, filename),
                                                handled=(403, 404, 409))
        except _AuthFailed:
            raise PrinterError(tr_marked(AUTH_TEXT)) from None
        if status == 403:
            raise PrinterError(tr_marked(CONTROL_TEXT))
        if status == 409:
            raise PrinterError(tr("The printer cannot start the print right now."))
        if status == 404:
            raise PrinterError(tr("The printer does not know this storage."))
        if status != 204:
            raise PrinterError(tr("Printer reported error {status}: {detail}", status=status,
                                  detail=f"HTTP {status}"))
        self._finished_seen = False
        await self._fetch_job()                      # learn the new job.id for pause/resume/cancel
