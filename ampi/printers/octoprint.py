"""Driver for printers running OctoPrint, over its HTTP API (polling, no WebSocket).

Clean-room implementation from OctoPrint's public API documentation: ``GET /api/version`` identifies the
host, ``GET /api/printer`` + ``GET /api/job`` give the state, files are uploaded to ``/api/files/local``
and started with the file command, pause/resume/cancel go to ``/api/job``. Pairing uses the Application
Keys plugin endpoints; AMPI never grants a key itself (that confirmation happens in OctoPrint's UI).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from urllib.parse import quote, urljoin, urlsplit

import aiohttp

from .. import __version__
from ..i18n import N_, tr, tr_marked
from ..model import ACTIVE, Heater, PrinterState, status_label
from .base import GCODE_ONLY, NotSupported, PrinterDriver, PrinterError, fetch_snapshot, url_frames

log = logging.getLogger(__name__)

UPLOAD_TIMEOUT_S = 900        # a 100 MB file over a slow WLAN, as in the Moonraker driver
API_VERSION = "2.0.0"         # sent as X-OctoPrint-Api-Version on every request
AUTH_TEXT = N_("Sign-in failed: check the API key.")
READ_ONLY_TEXT = N_("This API key may not control the printer.")
NO_CAMERA_TEXT = N_("This printer has no camera AMPI can use.")


class _AuthFailed(Exception):
    """The API key was refused (401/403); run() reports it as the state message instead of going offline silently."""


def _num(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _time(value) -> float | None:
    number = _num(value)
    return number if number is not None and number >= 0 else None


# AMPI's accepted cancel counts for the end of the print within this time (OctoPrint ends a cancel in seconds)
CANCEL_WINDOW_S = 120.0


# --- Pure mapping: payloads -> PrinterState (unit-testable without HTTP) -------------------------

def map_status(printer: dict, job: dict, previous: str = "") -> tuple[str, str, str]:
    """(status, message, error) from /api/printer's state.flags, per the documented precedence.

    flags closedOrError/error -> error; cancelling -> unknown (neither an end nor a start: the monitor compares the
    next known status with the last one, as for Marlin, B15); pausing -> unknown too (a resume pressed while
    pausing goes back to printing without a pause, and printing -> busy -> printing would count as a new print);
    printing -> printing; paused -> paused;
    operational but not ready (heating, homing, ...) -> busy; operational and ready -> standby. When the
    flags carry no usable answer the job's state string is the fallback, and a string AMPI does not know
    becomes busy with the text kept verbatim -- never a status outside model.STATUSES.
    """
    state = printer.get("state") if isinstance(printer.get("state"), dict) else {}
    flags = state.get("flags") if isinstance(state.get("flags"), dict) else {}
    text = str(state.get("text") or "")
    job_error = str(job.get("error") or "") if isinstance(job, dict) else ""
    if flags:
        if flags.get("closedOrError") or flags.get("error"):
            return "error", text or job_error, text or job_error
        if flags.get("cancelling"):
            return "unknown", text, ""
        if flags.get("paused"):
            return "paused", "", ""
        if flags.get("pausing"):
            return "unknown", text, ""
        if flags.get("printing"):
            return "printing", "", ""
        if flags.get("operational"):
            return ("standby", "", "") if flags.get("ready") else ("busy", text, "")
        # inconclusive flags (partial/proxied payload): fall through to the job state below,
        # never keep the previous status forever -- only then to busy
    word = str(job.get("state") or "") if isinstance(job, dict) else ""
    known = {"Printing": "printing", "Paused": "paused", "Operational": "standby",
             "Cancelling": "unknown", "Pausing": "unknown", "Error": "error", "Offline": "error"}
    if word in known:
        return known[word], text or job_error, (text or job_error) if known[word] == "error" else ""
    return "busy", word or text, ""


def _heaters(printer: dict) -> list[Heater]:
    """temperature.tool0..toolN and temperature.bed -> heaters; a null target (heater off) becomes 0.0 and
    every heater is read-only in AMPI (settable=False), so the UI never offers editing a 0 target."""
    temperature = printer.get("temperature") if isinstance(printer.get("temperature"), dict) else {}
    heaters: list[Heater] = []
    tools = []
    for key, value in temperature.items():
        if key.startswith("tool") and key[4:].isdigit() and isinstance(value, dict):
            tools.append((int(key[4:]), value))
    for index, value in sorted(tools):
        label = tr("Head {n}", n=index + 1) if len(tools) > 1 else tr("Nozzle")
        heaters.append(Heater(f"tool{index}", label, "nozzle", _num(value.get("actual")),
                              _num(value.get("target")) or 0.0, settable=False))
    bed = temperature.get("bed")
    if isinstance(bed, dict):
        heaters.append(Heater("bed", tr("Bed"), "bed", _num(bed.get("actual")),
                              _num(bed.get("target")) or 0.0, settable=False))
    return heaters


def _job_file(job: dict) -> dict:
    file = job.get("file") if isinstance(job, dict) else None
    return file if isinstance(file, dict) else {}


def apply_state(state: PrinterState, printer: dict, job: dict, *, previous_status: str = "",
                had_job: bool = False, not_operational: bool = False, cancel_requested: bool = False) -> None:
    """Fills a PrinterState from one /api/printer + /api/job pair. Pure: no I/O, no publishing.

    not_operational: /api/printer answered 409 (printer not operational): keep the previous status for
    this poll (busy when no job is running), with the not-operational message.
    cancel_requested: AMPI sent a cancel that OctoPrint accepted, and its end has not been reported yet.

    OctoPrint's API has no cancelled state: after a cancel it is operational and ready, as after a finished
    print. The ready state of a job is therefore cancelled (for one poll) after cancelling, after a pause (a
    paused print cannot finish) or after AMPI's own cancel, and complete only after printing.
    """
    status, message, error = map_status(printer, job, previous_status)
    file = _job_file(job)
    if not_operational:
        status = previous_status if previous_status and previous_status != "offline" else "busy"
        if status != "busy" and previous_status not in ACTIVE and not file:
            status = "busy"
        message, error = tr("The printer is not operational."), ""
    elif status == "standby" and had_job and (cancel_requested or previous_status in ("unknown", "paused")):
        status = "cancelled"          # one publish cycle, like complete below
    elif status == "standby" and previous_status == "printing" and had_job:
        status = "complete"           # one publish cycle, then the next poll reports standby again
    state.status = status
    state.message = message
    state.error = error
    state.filename = str(file.get("display") or file.get("name") or "")
    progress = job.get("progress") if isinstance(job.get("progress"), dict) else {}
    completion = _num(progress.get("completion"))     # percent 0..100, confirmed live on OctoPrint 2.0.3 (Q3)
    if status == "complete":
        state.progress = 1.0
    elif completion is not None:
        state.progress = min(1.0, max(0.0, completion / 100.0))
    else:
        state.progress = None
    if status in ACTIVE or status == "complete":
        state.elapsed_s = _time(progress.get("printTime"))
        state.remaining_s = 0.0 if status == "complete" else _time(progress.get("printTimeLeft"))
    else:
        state.elapsed_s = state.remaining_s = None
    state.heaters = _heaters(printer)
    state.active_tool = ""
    state.fans = []


def camera_urls(settings: dict) -> tuple[str | None, str | None]:
    """(stream, snapshot) from a /api/settings payload, read defensively: the webcam provider list first
    (compat.stream/compat.snapshot, then plain stream/snapshot), then the classic webcam.stream/snapshot.
    Restricted values come back null/[] and simply mean: no camera."""
    webcam = settings.get("webcam") if isinstance(settings, dict) else None
    if not isinstance(webcam, dict):
        return None, None
    webcams = webcam.get("webcams")
    if isinstance(webcams, list) and webcams and isinstance(webcams[0], dict):
        entry = webcams[0]
        compat = entry.get("compat") if isinstance(entry.get("compat"), dict) else {}
        stream = compat.get("stream") or entry.get("stream")
        snapshot = compat.get("snapshot") or entry.get("snapshot")
        if stream or snapshot:
            return (str(stream) if stream else None), (str(snapshot) if snapshot else None)
    stream = webcam.get("stream") or webcam.get("streamUrl")
    snapshot = webcam.get("snapshot") or webcam.get("snapshotUrl")
    return (str(stream) if stream else None), (str(snapshot) if snapshot else None)


# --- Application Keys pairing (called by a setup route; never grants anything itself) ------------

def _pair_headers() -> dict:
    return {"User-Agent": f"AMPI/{__version__}", "X-OctoPrint-Api-Version": API_VERSION}


async def probe_appkeys(base: str) -> bool:
    """True when the host answers the Application Keys probe with 204 (pairing available)."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10),
                                         headers=_pair_headers()) as session:
            async with session.get(base + "/plugin/appkeys/probe", allow_redirects=False) as resp:
                return resp.status == 204
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return False


def same_origin_url(base: str, raw) -> str | None:
    """Resolves a network-supplied URL (the pairing confirmation page, the pairing poll address) against the
    printer's base (prefix-aware) and returns it only when it is http/https on exactly that origin; anything
    else (foreign origin, other scheme, userinfo, empty) yields None: the UI offers no link instead of a
    phishing one, and AMPI's server never sends a pairing poll to another host."""
    if not isinstance(raw, str) or not raw.strip() or any(ord(c) < 32 or c.isspace() for c in raw.strip()):
        return None
    raw = raw.strip()
    try:
        prefix = urlsplit(base).path.rstrip("/")
        if raw.startswith(("http://", "https://")):
            candidate = raw
        elif raw.startswith("//"):
            candidate = urlsplit(base).scheme + ":" + raw
        elif raw.startswith("/"):
            path = raw
            if prefix and path != prefix and not path.startswith(prefix + "/"):
                path = prefix + path
            candidate = urljoin(base + "/", path)
        else:
            candidate = urljoin(base + "/", raw)
        got, want = urlsplit(candidate), urlsplit(base)
        def eff(u):
            return u.port or (443 if u.scheme.lower() == "https" else 80)
        if got.scheme.lower() not in ("http", "https") or got.username or got.password:
            return None
        if (got.scheme.lower() != want.scheme.lower() or (got.hostname or "").lower() != (want.hostname or "").lower()
                or eff(got) != eff(want)):
            return None
        return candidate
    except ValueError:
        return None


async def request_appkey(base: str, app_id: str = "AMPI") -> dict:
    """Asks OctoPrint for a pairing request: {"poll_url", "token", "auth_dialog"}.

    The user is not named (any OctoPrint user may grant), and the decision endpoint is never called --
    confirming the request is the OctoPrint UI's job. The granted key is never logged.
    """
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10),
                                     headers=_pair_headers()) as session:
        async with session.post(base + "/plugin/appkeys/request", json={"app": app_id},
                                allow_redirects=False) as resp:
            try:
                data = await resp.json(content_type=None)
            except Exception:
                data = {}
            if resp.status != 201:
                raise PrinterError(tr("Printer reported error {status}: {detail}", status=resp.status,
                                      detail=resp.reason or ""))
            auth_dialog = data.get("auth_dialog") if isinstance(data, dict) else None
            poll_url = same_origin_url(base, resp.headers.get("Location"))
            if not poll_url:          # fail closed: the poll goes nowhere but to this printer
                raise PrinterError(tr("OctoPrint gave no usable address to wait for the approval."))
            return {"poll_url": poll_url,
                    "token": str(data.get("app_token") or "") if isinstance(data, dict) else "",
                    "auth_dialog": same_origin_url(base, auth_dialog)}


async def poll_appkey_once(base: str, poll_url: str) -> tuple[str, str | None]:
    """One pairing poll: ('pending', None) on 202, ('granted', key) on 200 with a non-empty key,
    ('denied', None) on 404; PrinterError on anything else. A 200 without a key is denied, never ''."""
    url = same_origin_url(base, poll_url)      # again here: a stash from older code was not checked
    if not url:
        raise PrinterError(tr("OctoPrint gave no usable address to wait for the approval."))
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10),
                                     headers=_pair_headers()) as session:
        async with session.get(url, allow_redirects=False) as resp:
            if resp.status == 200:
                data = await resp.json(content_type=None)
                key = str(data.get("api_key") or "") if isinstance(data, dict) else ""
                return ("granted", key) if key else ("denied", None)
            if resp.status == 404:
                return "denied", None
            if resp.status != 202:
                raise PrinterError(tr("Printer reported error {status}: {detail}", status=resp.status,
                                      detail=resp.reason or ""))
            return "pending", None


async def poll_appkey(base: str, poll_url: str, *, timeout_s: float = 180.0, sleep=asyncio.sleep) -> str | None:
    """Polls the pairing URL about once a second: 202 = still waiting, 200 = granted (returns the API
    key), 404 = denied or timed out on the OctoPrint side (returns None). Raises after timeout_s."""
    started = time.monotonic()
    while True:
        state, key = await poll_appkey_once(base, poll_url)
        if state != "pending":
            return key
        if time.monotonic() - started >= timeout_s:
            raise PrinterError(tr("Pairing expired: please start again."))
        await sleep(1)


# --- The driver ------------------------------------------------------------------------------------

class OctoPrintPrinter(PrinterDriver):
    kind = "octoprint"

    def __init__(self, cfg: dict, on_update):
        super().__init__(cfg, on_update)
        host, port = cfg["host"], int(cfg.get("port") or 80)
        netloc = host if port == 80 else f"{host}:{port}"
        self.path = (cfg.get("path") or "").rstrip("/")        # "" or "/prefix", never a trailing slash
        self.base = f"http://{netloc}{self.path}"
        self._session: aiohttp.ClientSession | None = None
        self._stream_url: str | None = None
        self._snapshot_url: str | None = None
        self._version: dict = {}
        self._last: tuple[dict, dict] | None = None
        self._had_job = False
        self._cancel_sent_at: float | None = None     # when OctoPrint accepted AMPI's cancel (monotonic)
        self._published: dict | None = None
        self._published_at = 0.0

    @property
    def _headers(self) -> dict:
        key = self.cfg.get("api_key")
        headers = {"X-OctoPrint-Api-Version": API_VERSION}
        if key:
            headers["X-Api-Key"] = key
        return headers

    def _same_origin(self, url: str) -> bool:
        """True only for the printer's own origin: scheme + host + effective port (80/443 by scheme)."""
        try:
            a, b = urlsplit(url), urlsplit(self.base)
            def eff(u):
                return u.port or (443 if u.scheme.lower() == "https" else 80)
            return (a.scheme.lower() == b.scheme.lower() and (a.hostname or "").lower() == (b.hostname or "").lower()
                    and eff(a) == eff(b))
        except ValueError:
            return False

    def _camera_headers(self, url: str) -> dict:
        """The API key only to the printer's own origin (never in the URL itself)."""
        return self._headers if self._same_origin(url) else {}

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15),
                                                  headers={"User-Agent": f"AMPI/{__version__}"})
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _request(self, method: str, path: str, *, json_body=None, timeout: float = 15,
                       handled: tuple[int, ...] = ()) -> tuple[int, dict | None]:
        """(status, parsed JSON or None). Statuses in `handled` are returned for the caller to deal with;
        any other >= 400 (and every 5xx) raises PrinterError -- status and reason only, never the body
        (it must not echo a server text back after an error, and it never contains the key)."""
        session = await self._ensure_session()
        async with session.request(method, self.base + path, headers=self._headers, json=json_body,
                                   allow_redirects=False,
                                   timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            try:
                data = await resp.json(content_type=None)
            except Exception:
                data = None
            if resp.status >= 300 and resp.status not in handled:
                raise PrinterError(tr("Printer reported error {status}: {detail}", status=resp.status,
                                      detail=resp.reason or ""))
            return resp.status, data if isinstance(data, dict) else None

    # --- Connection and polling --------------------------------------------------------------------

    async def run(self) -> None:
        await self._ensure_session()
        status, data = await self._request("GET", "/api/version", handled=(401, 403))
        if status in (401, 403):
            self.set_offline(tr_marked(AUTH_TEXT))
            return
        if not str((data or {}).get("text") or "").startswith("OctoPrint"):
            self.set_offline(tr("This does not look like an OctoPrint printer."))
            return
        self._version = data or {}
        await self._detect_camera()
        self.state.can_upload = True
        self.state.can_list_files = False
        self.state.can_control = True
        try:
            while True:
                await self._poll_once()
                interval = 2.0 if self.state.status in (*ACTIVE, "unknown") else 5.0
                await asyncio.sleep(interval)
        except _AuthFailed:
            self.set_offline(tr_marked(AUTH_TEXT))

    async def _poll_once(self) -> None:
        """One poll: GET /api/job, then GET /api/printer; publishes on change (and as a 30 s heartbeat)."""
        job_status, job = await self._request("GET", "/api/job", timeout=10, handled=(401, 403))
        if job_status in (401, 403):
            raise _AuthFailed
        printer_status, printer = await self._request("GET", "/api/printer", timeout=10, handled=(401, 403, 409))
        if printer_status in (401, 403):
            raise _AuthFailed
        job = job or {}
        not_operational = printer_status == 409
        printer = printer or {}
        self._last = (printer, job)
        previous = self.state.status
        cancel = self._cancel_sent_at is not None and time.monotonic() - self._cancel_sent_at < CANCEL_WINDOW_S
        apply_state(self.state, printer, job, previous_status=previous, had_job=self._had_job,
                    not_operational=not_operational, cancel_requested=cancel)
        if self.state.status == "cancelled" or not cancel:
            self._cancel_sent_at = None          # reported (or too old to belong to this print)
        file = _job_file(job)
        progress = job.get("progress") if isinstance(job.get("progress"), dict) else {}
        # OctoPrint 2.0.3 reports file.name == null while printing (E2E), so latch job activity from
        # the mapped ACTIVE status / previous status / completion / job state, not the filename alone.
        self._had_job = bool(self.state.status in (*ACTIVE, "unknown") or previous in ACTIVE or file.get("name")
                             or file.get("display") or _num(progress.get("completion")) is not None
                             or str(job.get("state") or "") in ("Printing", "Paused", "Pausing", "Cancelling"))
        self.state.online = True
        snapshot = dataclasses.asdict(self.state)
        snapshot.pop("updated", None)
        now = time.monotonic()
        if snapshot != self._published or now - self._published_at >= 30:
            self._published, self._published_at = snapshot, now
            self.publish()

    def refresh(self) -> None:
        if self.state.status in ("complete", "cancelled"):
            return      # the end report is one publish cycle; a refresh must not undo it
        if self._last:
            printer, job = self._last
            apply_state(self.state, printer, job, previous_status=self.state.status, had_job=self._had_job)

    # --- Camera --------------------------------------------------------------------------------------

    def _resolve(self, url: str) -> str:
        if url.startswith("http"):
            return url
        if self.path and url.startswith("/") and not url.startswith(self.path + "/") and url != self.path:
            url = self.path + url      # accept both forms behind a path prefix
        return urljoin(self.base + "/", url)

    async def _detect_camera(self) -> None:
        override = self.cfg.get("camera_url") or ""
        if override:
            self._stream_url = self._snapshot_url = override
            self.state.camera = True
            return
        try:
            status, data = await self._request("GET", "/api/settings", handled=(401, 403, 404))
            stream, snapshot = camera_urls(data or {}) if status == 200 else (None, None)
            self._stream_url = self._resolve(stream) if stream else None
            self._snapshot_url = self._resolve(snapshot) if snapshot else None
        except Exception:
            log.debug("%s: camera probe failed; continuing without a camera", self.state.name)
            self._stream_url = self._snapshot_url = None
        self.state.camera = bool(self._stream_url or self._snapshot_url)
        self.state.camera_note = "" if self.state.camera else tr_marked(NO_CAMERA_TEXT)

    async def snapshot(self) -> tuple[bytes, str] | None:
        url = self._snapshot_url or self._stream_url
        if not url:
            return None
        session = await self._ensure_session()
        return await fetch_snapshot(session, url, headers=self._camera_headers(url), allow_redirects=False,
                                    timeout=aiohttp.ClientTimeout(total=10))

    async def frames(self, fps: float):
        if self._stream_url:
            session = await self._ensure_session()
            async for frame in url_frames(session, self._stream_url, fps, allow_redirects=False,
                                          headers=self._camera_headers(self._stream_url)):
                yield frame
            return
        async for frame in super().frames(fps):
            yield frame

    # --- Commands ------------------------------------------------------------------------------------

    async def _job_command(self, body: dict, action: str) -> None:
        status, _ = await self._request("POST", "/api/job", json_body=body, handled=(401, 403, 409))
        if status in (401, 403):
            raise PrinterError(tr_marked(READ_ONLY_TEXT))
        if status == 409:
            raise PrinterError(tr("The printer cannot {action} right now: it is {status}.",
                                  action=action, status=status_label(self.state.status)))
        if status != 204:
            raise PrinterError(tr("Printer reported error {status}: {detail}", status=status,
                                  detail=f"HTTP {status}"))

    async def pause(self) -> None:
        await self._job_command({"command": "pause", "action": "pause"}, tr("pause"))

    async def resume(self) -> None:
        await self._job_command({"command": "pause", "action": "resume"}, tr("resume"))

    async def cancel(self) -> None:
        await self._job_command({"command": "cancel"}, tr("cancel"))
        self._cancel_sent_at = time.monotonic()  # its end is a cancel even if the cancelling flag goes unseen

    async def set_temperature(self, heater_id: str, target: float) -> None:
        raise NotSupported(tr("This printer's heaters cannot be set from AMPI."))

    async def set_fan(self, fan_id: str, speed: float) -> None:
        raise NotSupported(tr("This printer's fan cannot be set from AMPI."))

    async def heaters_off(self) -> None:
        raise NotSupported(tr("This printer's heaters cannot be set from AMPI."))

    # --- Upload and start ------------------------------------------------------------------------------

    async def upload(self, filename: str, data: bytes) -> None:
        """Stores a file on the printer (POST /api/files/local, not selected, not started)."""
        if not filename.lower().endswith(".gcode"):
            raise PrinterError(tr_marked(GCODE_ONLY))
        if "/" in filename or "\\" in filename or any(ord(c) < 32 for c in filename):
            raise PrinterError(tr("The file name is not valid."))
        form = aiohttp.FormData(quote_fields=False)
        form.add_field("file", data, filename=filename, content_type="application/octet-stream")
        form.add_field("select", "false")
        form.add_field("print", "false")
        session = await self._ensure_session()
        started = time.monotonic()
        log.info("%s: sending %s (%d KB)", self.state.name, filename, len(data) // 1024)
        try:
            async with session.post(self.base + "/api/files/local", data=form, headers=self._headers,
                                    allow_redirects=False,
                                    timeout=aiohttp.ClientTimeout(total=UPLOAD_TIMEOUT_S)) as resp:
                if resp.status in (200, 201):
                    pass
                elif resp.status in (400, 415):
                    raise PrinterError(tr("The printer did not accept this file. It must be a G-code file."))
                elif resp.status == 404:
                    raise PrinterError(tr("The printer does not know this storage."))
                elif resp.status in (401, 403):
                    raise PrinterError(tr_marked(READ_ONLY_TEXT))
                elif resp.status == 409:
                    raise PrinterError(tr("The printer is busy right now; the file was not sent."))
                else:
                    raise PrinterError(tr("Printer reported error {status}: {detail}", status=resp.status,
                                          detail=resp.reason or ""))
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise PrinterError(tr("The file could not be sent: {error}", error=exc or type(exc).__name__)) from exc
        log.info("%s: %s sent in %.1f s", self.state.name, filename, time.monotonic() - started)

    async def start_print(self, filename: str, mappings=None, leveling: bool = False,
                          plate: int | None = None, flow_cali: bool = False) -> None:
        """Selects a stored file and starts it (POST /api/files/local/<name> with print: true)."""
        if self.state.status in ACTIVE:
            raise PrinterError(tr("The printer is already printing."))
        if "/" in filename or "\\" in filename or any(ord(c) < 32 for c in filename):
            raise PrinterError(tr("The file name is not valid."))
        status, _ = await self._request("POST", f"/api/files/local/{quote(filename, safe='')}",
                                        json_body={"command": "select", "print": True}, handled=(401, 403, 409))
        if status in (401, 403):
            raise PrinterError(tr_marked(READ_ONLY_TEXT))
        if status == 409:
            raise PrinterError(tr("The printer cannot start the print right now."))
        if status != 204:
            raise PrinterError(tr("Printer reported error {status}: {detail}", status=status,
                                  detail=f"HTTP {status}"))
