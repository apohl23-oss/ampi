"""HTTP API of the manual G-code terminal (ADR 0010 section 4, ADR 0011).

Every handler checks full access itself again (the dispatcher already requires it for
non-read-only routes) and answers 403 otherwise. Sends go only through the service
chokepoint; this module adds body limits, HTTP mapping, translated reason texts and
the Marlin settings backup on top of it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

from aiohttp import web

from ...i18n import tr
from ...storage import slugify
from ...httproutes.access import access_level
from ...httproutes.keys import HUB, SECURITY_HEADERS
from ..host import Route
from .log import clean_text
from .safety import MAX_BLOB_CHARS, CREDENTIALS_REFUSED, SHELL_REFUSED, CARD_WRITE_STREAM
from .texts import REASON_TEXTS, reason_text

#: The classifier accepts at most MAX_BLOB_CHARS characters in a blob
#: (safety.paste_too_large, the one constant in safety.py); a JSON body may escape
#: each character, so the byte cap is a generous multiple of that cap instead of a
#: second, competing limit.
_MAX_BLOB_CHARS = MAX_BLOB_CHARS
_MAX_BODY_BYTES = _MAX_BLOB_CHARS * 6 + 2048
_MAX_ENTRIES_LIMIT = 500
_MAX_HISTORY_LIMIT = 500
_BACKUP_NAME_RE = re.compile(r"^marlin-settings-[0-9]{8}-[0-9]{6}\.txt$")
_BACKUP_WAIT_S = 30.0
_SETTINGS_CLIENT = "settings-backup"
_WINDOWS_DEVICES = frozenset({"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)),
                              *(f"lpt{n}" for n in range(1, 10))})
_REFUSED_ECHO_KEYS = frozenset({CREDENTIALS_REFUSED, SHELL_REFUSED, CARD_WRITE_STREAM})


def _forbidden() -> web.Response:
    return web.json_response({"error": tr("This access token only allows monitoring.")}, status=403)


def _bad_request(text: str) -> web.Response:
    return web.json_response({"error": text}, status=400)


def _not_found(text: str) -> web.Response:
    return web.json_response({"error": text}, status=404)


def _client_key(request: web.Request) -> str:
    """Stable per-client rate-limit key from the identity the access middleware
    resolved: the configured access token (hashed) when this request holds full
    access through it, else the connection address. A client-supplied header or
    cookie value is never trusted for this, so rotating credentials cannot shed
    the rate limit."""
    server = request.app[HUB].config.get("server") or {}
    token = server.get("access_token") or ""
    if token and access_level(request) == "full":
        return "token:" + hashlib.sha256(token.encode()).hexdigest()
    return "remote:" + (request.remote or "")


def _parse_int(raw: str | None, default: int, name: str) -> int:
    if raw is None:
        return default
    if not re.fullmatch(r"[+-]?\d+", raw.strip()):
        raise ValueError(name)
    return int(raw.strip(), 10)


def _parse_bool(raw: str | None, default: bool, name: str) -> bool:
    if raw is None:
        return default
    low = raw.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise ValueError(name)


def _bounded_query(request: web.Request, name: str, default: int, maximum: int,
                   minimum: int = 0) -> int:
    value = _parse_int(request.query.get(name), default, name)
    if value < minimum:
        raise ValueError(name)
    return min(value, maximum)


async def _read_capped(request: web.Request) -> bytes | None:
    """The request body, or None once it passes the byte cap. A declared length over
    the cap is refused unread; a streamed body is abandoned as soon as it passes."""
    length = request.headers.get("Content-Length", "")
    try:
        if length and int(length) > _MAX_BODY_BYTES:
            return None
    except ValueError:
        pass
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in request.content.iter_chunked(64 * 1024):
            total += len(chunk)
            if total > _MAX_BODY_BYTES:
                return None
            chunks.append(chunk)
    except web.HTTPRequestEntityTooLarge:
        return None        # aiohttp's own payload limit trips before ours on streamed bodies
    return b"".join(chunks)


async def _json_body(request: web.Request):
    """(blob, confirm) from a send/classify body, or a 400 response. The byte cap is
    enforced on the raw body before any parsing."""
    raw = await _read_capped(request)
    if raw is None:
        return _bad_request(tr("This text is too large."))
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return _bad_request(tr("The body must be JSON."))
    if not isinstance(data, dict):
        return _bad_request(tr("The body must be a JSON object."))
    blob: Any = None
    if "line" in data:
        if not isinstance(data["line"], str):
            return _bad_request(tr("The line must be a string."))
        blob = data["line"]
    if "lines" in data:
        lines = data["lines"]
        if isinstance(lines, str):
            blob = lines
        elif isinstance(lines, list) and all(isinstance(item, str) for item in lines):
            blob = lines
        else:
            return _bad_request(tr("The lines must be a string or a list of strings."))
    if blob is None:
        return _bad_request(tr("The body needs a line."))
    confirm = data.get("confirm", False)
    if not isinstance(confirm, bool):
        return _bad_request(tr("The confirm flag must be true or false."))
    return blob, confirm


def _verdict_json(verdict: Any) -> dict:
    """The verdict shape of the API. A refused credential/shell/card-write line is
    never echoed back, whatever the classifier produced."""
    reason_key = getattr(verdict, "reason_key", "") or ""
    suppressed = reason_key in _REFUSED_ECHO_KEYS
    return {
        "level": getattr(verdict, "level", "") or "",
        "klass": getattr(verdict, "klass", "") or "",
        "reason_key": reason_key,
        "reason": reason_text(reason_key, getattr(verdict, "reason_params", ())),
        "reason_params": dict(getattr(verdict, "reason_params", ()) or ()),
        "normalised_lines": [] if suppressed else list(getattr(verdict, "normalised_lines", ()) or ()),
        "suggested_lines": [] if suppressed else list(getattr(verdict, "suggested_lines", ()) or ()),
        "flags": sorted(getattr(verdict, "flags", ()) or ()),
    }


def _slug(pid: str) -> str:
    """Filesystem-safe folder slug of a printer id, also safe against Windows
    reserved device names (CON, NUL, COM1 ... are compared case-insensitively)."""
    slug = slugify(pid or "", "printer")[:80].strip("-") or "printer"
    if slug.split(".")[0].rstrip(" ").lower() in _WINDOWS_DEVICES:
        slug = "printer-" + slug
    return slug


class SettingsUnavailableError(Exception):
    """The settings path failed the symlink/containment check inside the write thread."""


def _write_backup_sync(folder: Path, stamp, body: str, guard=None) -> str:
    """Create the printer's settings folder, reserve a same-second-safe final name with
    O_EXCL, write the text to a uniquely named `.part` sibling (a name the download
    pattern never matches), fsync it and os.replace it onto the final name. The guard
    (symlink/containment check) runs again in this thread before mkdir and again before
    the temp file is created, since the route's check predates the M503 wait. On any
    failure both the temp file and the reserved final name are removed."""
    if guard is not None and guard():
        raise SettingsUnavailableError
    folder.mkdir(parents=True, exist_ok=True)
    moment = stamp
    while True:
        name = f"marlin-settings-{moment.strftime('%Y%m%d-%H%M%S')}.txt"
        target = folder / name
        try:
            fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            moment = moment.fromtimestamp(moment.timestamp() + 1)   # same second: next name
            continue
        os.close(fd)        # reserved atomically; the text replaces it below
        break
    temp = None
    try:
        if guard is not None and guard():
            raise SettingsUnavailableError
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        for _attempt in range(10):
            candidate = folder / f".{name}.{secrets.token_hex(4)}.part"
            try:
                temp_fd = os.open(candidate, flags)
            except FileExistsError:
                continue
            temp = candidate
            break
        if temp is None:
            raise OSError("no unique temporary name available")
        with os.fdopen(temp_fd, "wb") as handle:
            handle.write(body.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except BaseException:
        for path in (temp, target):
            if path is None:
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    return name


class TerminalRoutes:
    """Bound handlers for one running extension instance."""

    def __init__(self, extension: Any) -> None:
        self._extension = extension

    @property
    def _ctx(self):
        return self._extension.ctx

    def _service(self):
        return getattr(self._extension, "service", None)

    def _guard(self, request: web.Request):
        """A 403 response when the caller has not full access (or no service), else None."""
        if access_level(request) != "full":
            return _forbidden()
        if self._service() is None:
            return _not_found(tr("This extension is not running."))
        return None

    async def descriptor(self, request: web.Request, pid: str, **_params):
        denied = self._guard(request)
        if denied is not None:
            return denied
        payload = self._service().terminal_descriptor(pid)
        note = payload.get("note") or ""
        payload["note_text"] = reason_text(note) if note else ""
        return web.json_response(payload)

    async def classify(self, request: web.Request, pid: str, **_params):
        denied = self._guard(request)
        if denied is not None:
            return denied
        service = self._service()
        parsed = await _json_body(request)
        if isinstance(parsed, web.Response):
            return parsed
        if self._service() is not service:
            return _not_found(tr("This extension is not running."))
        blob, _confirm = parsed
        verdict = service.classify_terminal(pid, blob)
        return web.json_response(_verdict_json(verdict))

    async def send(self, request: web.Request, pid: str, **_params):
        denied = self._guard(request)
        if denied is not None:
            return denied
        service = self._service()
        parsed = await _json_body(request)
        if isinstance(parsed, web.Response):
            return parsed
        blob, confirm = parsed
        if self._service() is not service:
            return _not_found(tr("This extension is not running."))
        result = await service.send_terminal(pid, blob, confirm=confirm,
                                             client=_client_key(request))
        status = result.get("status", "")
        verdict = _verdict_json(result["verdict"]) if result.get("verdict") is not None else None
        if status == "accepted":
            return web.json_response({"status": status,
                                      "command_id": result.get("command_id", ""),
                                      "command_ids": list(result.get("command_ids") or ()),
                                      "verdict": verdict}, status=202)
        if status == "done":
            return web.json_response({"status": status, "command_ids": [], "verdict": verdict})
        error_key = result.get("error") or ""
        reason = reason_text(error_key) if error_key in REASON_TEXTS else ""
        if status == "busy":
            return web.json_response({"error": error_key or "terminal.busy", "reason": reason,
                                      "status": status, "verdict": verdict}, status=409)
        if status == "needs_confirm":
            return web.json_response({"status": status, "verdict": verdict}, status=409)
        if status == "rate_limited":
            return web.json_response({"error": error_key or "terminal.rate_limited", "reason": reason,
                                      "status": status, "verdict": verdict}, status=429)
        return web.json_response({"error": error_key or "terminal.unavailable", "reason": reason,
                                  "status": status or "refused", "verdict": verdict}, status=403)

    async def command(self, request: web.Request, pid: str, command_id: str = "", **_params):
        denied = self._guard(request)
        if denied is not None:
            return denied
        record = self._service().terminal_command(pid, command_id)
        if record is None:
            return _not_found(tr("This terminal command is unknown."))
        payload = dict(record)
        error = payload.get("error") or ""
        payload["error_text"] = reason_text(error) if error in REASON_TEXTS else ""
        if error in REASON_TEXTS:
            payload["reason"] = payload["error_text"]
        return web.json_response(payload)

    async def entries(self, request: web.Request, pid: str, **_params):
        denied = self._guard(request)
        if denied is not None:
            return denied
        try:
            since_seq = _parse_int(request.query.get("since_seq"), 0, "since_seq")
            if since_seq < 0:
                raise ValueError("since_seq")
            limit = _bounded_query(request, "limit", 200, _MAX_ENTRIES_LIMIT, minimum=1)
            include_ampi = _parse_bool(request.query.get("include_ampi"), True, "include_ampi")
        except ValueError as exc:
            return _bad_request(tr("The query parameter '{name}' is not valid.", name=str(exc)))
        payload = self._service().terminal_entries(pid, since_seq=since_seq,
                                                   include_ampi=include_ampi, limit=limit)
        out_entries = []
        for entry in payload.get("entries") or ():
            item = dict(entry)
            text = item.get("text") or ""
            if item.get("direction") == "system" and text in REASON_TEXTS:
                item["reason_key"] = text
                item["reason"] = reason_text(text)
                item["text_translated"] = item["reason"]
            out_entries.append(item)
        return web.json_response({"entries": out_entries,
                                  "next_seq": payload.get("next_seq", since_seq),
                                  "epoch": payload.get("epoch", ""),
                                  "history": payload.get("history") or []})

    async def history(self, request: web.Request, pid: str, **_params):
        denied = self._guard(request)
        if denied is not None:
            return denied
        try:
            limit = _bounded_query(request, "limit", 50, _MAX_HISTORY_LIMIT, minimum=1)
        except ValueError as exc:
            return _bad_request(tr("The query parameter '{name}' is not valid.", name=str(exc)))
        lines = self._service().history.recent_lines(pid, limit)
        return web.json_response({"lines": lines, "history": lines})

    def _folder(self, pid: str) -> Path:
        return Path(self._ctx.data_dir) / "settings" / _slug(pid)

    def _unsafe_settings_path(self, pid: str, file_name: str = "") -> bool:
        """Whether any existing component below the extension data dir (settings/,
        settings/<slug>/, the file) is a symlink, or a resolved target escapes the
        resolved settings root. Checked before mkdir/write and before download."""
        root = Path(self._ctx.data_dir) / "settings"
        folder = root / _slug(pid)
        parts = [root, folder] + ([folder / file_name] if file_name else [])
        if any(part.is_symlink() for part in parts):
            return True
        resolved_root = root.resolve()
        return any(not part.resolve().is_relative_to(resolved_root) for part in parts)

    async def settings_backup(self, request: web.Request, pid: str, **_params):
        denied = self._guard(request)
        if denied is not None:
            return denied
        service = self._service()
        descriptor = service.terminal_descriptor(pid)
        if not descriptor.get("available") or descriptor.get("family") != "marlin":
            key = "terminal.settings_backup_unsupported"
            return web.json_response({"error": key, "reason": reason_text(key)}, status=409)
        if self._unsafe_settings_path(pid):
            key = "terminal.settings_unavailable"
            return web.json_response({"error": key, "reason": reason_text(key)}, status=409)
        result = await service.send_terminal(pid, "M503", confirm=False, client=_SETTINGS_CLIENT)
        status = result.get("status", "")
        if status != "accepted":
            verdict = _verdict_json(result["verdict"]) if result.get("verdict") is not None else None
            code = {"busy": 409, "needs_confirm": 409, "rate_limited": 429}.get(status, 403)
            error_key = result.get("error") or "terminal.unavailable"
            return web.json_response({"error": error_key,
                                      "reason": reason_text(error_key) if error_key in REASON_TEXTS else "",
                                      "status": status, "verdict": verdict}, status=code)
        command_ids = list(result.get("command_ids") or ())
        record = None
        if command_ids:
            record = await service.await_command(pid, command_ids[0], timeout=_BACKUP_WAIT_S)
        if record is None or record.get("state") != "done" or record.get("outcome") != "ok":
            error = (record or {}).get("error") or "terminal.timeout"
            return web.json_response({"error": error,
                                      "reason": reason_text(error) if error in REASON_TEXTS else "",
                                      "status": "timeout" if record is None else "failed"}, status=409)
        hub = getattr(self._ctx, "hub", None)
        driver = getattr(hub, "drivers", {}).get(pid) if hub is not None else None
        state = getattr(driver, "state", None)
        # the header is line-based comments: a name or id with a line break or control
        # character must not inject lines or escapes into the file
        printer_name = clean_text(getattr(state, "name", "") or pid)
        safe_pid = clean_text(pid)
        stamp = datetime.now()
        header = [
            f"; AMPI terminal settings backup for {printer_name} ({safe_pid})",
            f"; Saved: {stamp.strftime('%Y-%m-%d %H:%M:%S')}",
            f"; Firmware family: {clean_text(descriptor.get('family', ''))}",
            f"; Transport: {clean_text(descriptor.get('transport', ''))}",
            f"; Max line length: {clean_text(descriptor.get('max_line_length', ''))}",
        ]
        body = "\n".join(header + [str(line) for line in (record.get("lines") or ())]) + "\n"
        try:
            name = await asyncio.to_thread(_write_backup_sync, self._folder(pid), stamp, body,
                                           lambda: self._unsafe_settings_path(pid))
        except SettingsUnavailableError:
            key = "terminal.settings_unavailable"
            return web.json_response({"error": key, "reason": reason_text(key)}, status=409)
        return web.json_response({"file": name}, status=201)

    async def settings_download(self, request: web.Request, pid: str, file_name: str = "", **_params):
        denied = self._guard(request)
        if denied is not None:
            return denied
        if not _BACKUP_NAME_RE.fullmatch(file_name or ""):
            return _not_found(tr("This settings backup is unknown."))
        if self._unsafe_settings_path(pid, file_name):
            return _not_found(tr("This settings backup is unknown."))
        folder = self._folder(pid)
        candidate = folder / file_name
        if not candidate.is_file():
            return _not_found(tr("This settings backup is unknown."))
        resolved_folder = folder.resolve()
        resolved = candidate.resolve()
        if resolved.parent != resolved_folder or not resolved.is_file():
            return _not_found(tr("This settings backup is unknown."))
        if self._unsafe_settings_path(pid, file_name):   # re-check right before reading
            return _not_found(tr("This settings backup is unknown."))
        if resolved.stat().st_size == 0:   # an O_EXCL reservation whose write never landed
            return _not_found(tr("This settings backup is unknown."))
        body = await asyncio.to_thread(resolved.read_bytes)
        return web.Response(body=body, content_type="text/plain", charset="utf-8",
                            headers={"Content-Disposition": f'attachment; filename="{file_name}"',
                                     "Cache-Control": "no-cache", **SECURITY_HEADERS})


def routes(extension: Any) -> list[Route]:
    """The terminal routes below /api/ext/terminal/; none is read-only."""
    handler = TerminalRoutes(extension)
    return [
        Route("GET", "/printers/{pid}/terminal/descriptor", handler.descriptor),
        Route("POST", "/printers/{pid}/terminal/classify", handler.classify),
        Route("POST", "/printers/{pid}/terminal", handler.send),
        Route("GET", "/printers/{pid}/terminal/commands/{command_id}", handler.command),
        Route("GET", "/printers/{pid}/terminal", handler.entries),
        Route("GET", "/printers/{pid}/terminal/history", handler.history),
        Route("POST", "/printers/{pid}/terminal/settings-backup", handler.settings_backup),
        Route("GET", "/printers/{pid}/terminal/settings-backup/{file_name}", handler.settings_download),
    ]
