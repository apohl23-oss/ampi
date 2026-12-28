"""``ampi config get/set``: show or change one setting, also while AMPI runs.

The running server holds the configuration in memory and writes it back on its next save, so editing
``config.json`` by hand underneath it would be silently overwritten. This module therefore asks the
running AMPI first (through ``GET``/``PUT /api/config``) and only touches the file directly when
nothing answers at the address at all (connection failure/timeout before any server answer).
Once a server answered, an error ends with a non-zero exit and "not saved" -- never a direct
file change underneath it. A ``set`` sends only the requested section, so it changes nothing
but the requested key. Secrets are masked everywhere unless ``--show-secrets`` is given, and a
save through the server never clobbers them: the server restores masked placeholders itself
(``config.restore_secrets``).

Exit codes: 0 = ok, 1 = runtime problem (no such key, config file missing, server refused or kept
changing the settings), 2 = usage error (bad key, unknown section, value does not fit the setting).
Only the requested value (or ``key = value`` for ``set``) goes to stdout; messages go to stderr.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .config import DEFAULTS, MASK, OWN_ROUTE_SECTIONS, SECRET_KEYS, Config, mask_secrets

_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*\Z")
TIMEOUT_S = 2


def parse_value(text: str) -> Any:
    """JSON first (``true``/``false``/numbers/``null``/``[...]``/``{...}``), else the raw string."""
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return text


def split_key(key: str) -> list[str]:
    """Validate and split a dotted key: segments are ``[A-Za-z0-9_][A-Za-z0-9_-]*`` (printer and
    profile ids work). The first segment must be a known ``DEFAULTS`` section, because the config
    update silently drops unknown top-level keys and a silently dropped value is worse than an error."""
    if not key:
        raise ValueError(f"empty key: {key!r}")
    parts = key.split(".")
    for part in parts:
        if not _SEGMENT.match(part):
            raise ValueError(f"invalid key {key!r}: segment {part!r} must start with a letter, digit "
                             "or underscore and then contain only letters, digits, underscores and hyphens")
    if parts[0] not in DEFAULTS:
        raise ValueError(f"unknown section {parts[0]!r} in key {key!r}: AMPI has no settings under {parts[0]!r}")
    return parts


def get_value(data: dict, parts: list[str]) -> Any:
    """Walk dicts; a numeric segment indexes a list (``printers.0.name``). Missing -> KeyError."""
    cur: Any = data
    for part in parts:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise KeyError(".".join(parts))
    return cur


def _fits(old: Any, new: Any, part: str, key: str) -> None:
    if isinstance(old, (dict, list)) != isinstance(new, (dict, list)) and old is not None:
        raise ValueError(f"{key!r}: cannot replace the {'section' if isinstance(old, (dict, list)) else 'value'} "
                         f"at {part!r} with a {'value' if isinstance(old, (dict, list)) else 'section'}")


def set_value(data: dict, parts: list[str], value: Any) -> None:
    """Set a dotted key, creating dicts for missing dict segments. A numeric segment requires an
    existing list entry; a scalar cannot be overwritten by a section or vice versa."""
    key = ".".join(parts)
    cur: Any = data
    for part in parts[:-1]:
        if isinstance(cur, dict):
            if part not in cur:
                cur[part] = {}
            cur = cur[part]
        elif isinstance(cur, list):
            if not part.isdigit() or int(part) >= len(cur):
                raise ValueError(f"no such entry {part!r} in key {key!r}")
            cur = cur[int(part)]
        else:
            raise ValueError(f"{key!r}: {part!r} is inside a value, not a section")
    last = parts[-1]
    if isinstance(cur, dict):
        if last in cur:
            _fits(cur[last], value, last, key)
        cur[last] = value
    elif isinstance(cur, list):
        if not last.isdigit() or int(last) >= len(cur):
            raise ValueError(f"no such entry {last!r} in key {key!r}")
        _fits(cur[int(last)], value, last, key)
        cur[int(last)] = value
    else:
        raise ValueError(f"{key!r}: {last!r} is inside a value, not a section")


def contains_secret(value: Any) -> bool:
    if isinstance(value, dict):
        return any((k in SECRET_KEYS and bool(v)) or contains_secret(v) for k, v in value.items())
    if isinstance(value, list):
        return any(contains_secret(v) for v in value)
    return False


def is_secret(parts: list[str], value: Any, *, from_server_masked: bool = False) -> bool:
    return (bool(parts) and parts[-1] in SECRET_KEYS) or value == MASK or contains_secret(value) \
        or (from_server_masked and is_secret(parts, value))


def show(value: Any, parts: list[str], show_secrets: bool, masked_by_server: bool = False) -> str:
    """The value as JSON text (machine-readable for scripts); secrets become ``MASK`` unless asked."""
    if show_secrets:
        return json.dumps(value, ensure_ascii=False)
    if parts and parts[-1] in SECRET_KEYS:
        return json.dumps(MASK if value else value, ensure_ascii=False)
    if value == MASK or contains_secret(value):
        return json.dumps(mask_secrets(value), ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False)


class CorruptConfigError(ValueError):
    """The local config file is not readable JSON: report it, never repair or replace it."""


def load_local(path) -> Config:
    """Load the local config file read-only; raises FileNotFoundError when there is none and
    CorruptConfigError when the file is not a JSON object. The strict parse comes first, so a
    truncated file is left exactly as it is (``Config``/``read_json`` would move a broken file
    aside and write defaults -- acceptable for the server, never for this CLI, least of all for
    a ``get``). The ``Config`` is built with ``create=False`` so loading changes nothing."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise CorruptConfigError(f"{path} is not valid JSON ({exc}); left unchanged -- fix or restore it by hand") from exc
    if not isinstance(raw, dict):
        raise CorruptConfigError(f"{path} does not hold a JSON object; left unchanged -- fix or restore it by hand")
    return Config(path, create=False)


def _read_json(resp) -> Any:
    raw = resp.read()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw) if raw else {}


def _error_text(exc: urllib.error.HTTPError) -> str:
    try:
        body = json.loads(exc.read().decode("utf-8"))
        return str(body.get("error") or exc.code) if isinstance(body, dict) else str(exc.code)
    except Exception:
        return str(exc.code)


def _request(url: str, opener, token: str = "", data: bytes | None = None,
             extra_headers: dict | None = None, method: str | None = None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if data is not None:
        headers["Content-Type"] = "application/json"
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method=method or ("POST" if data is not None else "GET"))
    return opener(req, timeout=TIMEOUT_S)


def _probe(url: str, token: str, opener) -> tuple[str, dict | None]:
    """``("up", config)``, ``("down", None)``, ``("locked", None)`` or ``("error", None)``.

    Only a connection failure or timeout *before any server answer* is ``down`` -- the one case
    where file mode is allowed. Once something answered (an HTTP status, a readable body, even
    garbage), a failure is ``error`` and never falls back to editing the file underneath a
    running AMPI. ``locked`` means a server answered but does not accept the local token
    (a different data folder?) -- also never ``down``.

    The token is sent only after ``/api/auth`` answered with AMPI's own JSON (its ``version``
    field): whatever else listens at the address must not receive it."""
    base = url.rstrip("/")
    try:
        with _request(f"{base}/api/auth", opener) as resp:   # public, no credentials sent
            auth = _read_json(resp)
    except urllib.error.HTTPError:
        return "error", None          # something answered -- not "down"
    except (urllib.error.URLError, OSError, TimeoutError):
        return "down", None           # nobody answered: connection refused, timeout, ...
    except ValueError:
        return "error", None          # answered, but not JSON
    if not isinstance(auth, dict) or not auth.get("version"):
        return "error", None          # not AMPI: never send the token there
    try:
        with _request(f"{base}/api/config", opener, token,
                      extra_headers={"X-AMPI-Config-CLI": "1"}) as resp:
            data = _read_json(resp)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return "locked", None
        return "error", None
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return "error", None          # AMPI answered above, so this is not "before any answer"
    return ("up", data) if isinstance(data, dict) else ("error", None)


def server_up(url: str, token: str, opener=urllib.request.urlopen, timeout: float = TIMEOUT_S) -> dict | None:
    """The running AMPI's (masked) config, or None when nothing answers at ``url``."""
    global TIMEOUT_S
    old, TIMEOUT_S = TIMEOUT_S, timeout
    try:
        state, data = _probe(url, token, opener)
    finally:
        TIMEOUT_S = old
    return data if state == "up" else None


def _put_config(url: str, token: str, doc: dict, opener) -> dict:
    body = json.dumps(doc, ensure_ascii=False).encode("utf-8")
    with _request(f"{url.rstrip('/')}/api/config", opener, token, data=body,
                  extra_headers={"X-AMPI-Config-CLI": "1"}, method="PUT") as resp:
        data = _read_json(resp)
    return data if isinstance(data, dict) else {}


def _data_folder(args) -> Path:
    if getattr(args, "data", None):
        return Path(args.data)
    from .storage import data_dir
    return data_dir()


def _local_token(config: Config) -> str:
    server = config.data.get("server") or {}
    return str(server.get("access_token") or server.get("read_token") or "")


def _locked(url: str, path: Path) -> int:
    print(f"AMPI at {url} does not accept the token from {path} (different data folder?)", file=sys.stderr)
    return 1


def _server_error(url: str, for_set: bool = False) -> int:
    print(f"AMPI at {url} answered but returned an error or no valid AMPI answer"
          + ("; the setting was not saved" if for_set else "")
          + " (not falling back to the file; check the server, then try again)", file=sys.stderr)
    return 1


def _get(args, parts, config: Config, path: Path, url: str, opener) -> int:
    state, server_data = _probe(url, _local_token(config), opener)
    if state == "locked":
        return _locked(url, path)
    if state == "error":
        return _server_error(url)
    if state == "down":
        print(f"No AMPI at {url}; reading {path} directly. (if AMPI runs elsewhere, use --url)", file=sys.stderr)
        source = config.data
    else:
        source = {k: v for k, v in (server_data or {}).items() if k not in ("_revision", "_revision_full")}
    try:
        value = get_value(source, parts)
    except KeyError:
        print(f"no such key: {'.'.join(parts)}", file=sys.stderr)
        return 1
    if state == "up" and getattr(args, "show_secrets", False) and is_secret(parts, value):
        try:    # the server masked it; the local file of this machine still holds the real secret
            value = get_value(config.data, parts)
        except KeyError:
            pass
        print(show(value, parts, True), end="\n")
        return 0
    print(show(value, parts, getattr(args, "show_secrets", False), masked_by_server=state == "up"))
    return 0


def _set_server(parts, value, url: str, token: str, opener, key: str, show_secrets: bool, server_data: dict) -> int:
    """Save through the running server. The server already answered the probe, so every failure
    from here on is an error (non-zero, "not saved") -- never a fall-back to editing the file
    underneath it. The PUT carries only the requested top-level section (plus its revision),
    so a set changes nothing but the requested key: stale copies of unrelated sections, above
    all the own-route ones, are never sent. An own-route target additionally sends
    ``_revision_full``, which covers those sections too."""
    retried = False
    while True:
        if retried:
            state, server_data = _probe(url, token, opener)
            if state == "locked":
                print(f"AMPI at {url} does not accept the token (different data folder?); the setting was not saved",
                      file=sys.stderr)
                return 1
            if state != "up" or server_data is None:
                return _server_error(url, for_set=True)
        full = {k: copy.deepcopy(v) for k, v in server_data.items()}
        revision = full.pop("_revision", None)
        revision_full = full.pop("_revision_full", None)
        try:
            set_value(full, parts, copy.deepcopy(value))
        except ValueError as exc:
            print(f"{key}: {exc}", file=sys.stderr)
            return 2
        doc = {parts[0]: full[parts[0]]}       # only the requested section goes over the wire
        if parts[0] in OWN_ROUTE_SECTIONS:
            if revision_full is not None:
                doc["_revision_full"] = revision_full
        elif revision is not None:
            doc["_revision"] = revision
        try:
            answer = _put_config(url, token, doc, opener)
        except urllib.error.HTTPError as exc:
            message = _error_text(exc)
            if exc.code == 409 and not retried:
                retried = True
                continue
            if exc.code in (401, 403):
                print(f"AMPI at {url} does not accept the token (different data folder?); the setting was not saved",
                      file=sys.stderr)
                return 1
            print(f"{message}; the setting was not saved", file=sys.stderr)
            return 1
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            return _server_error(url, for_set=True)
        try:
            stored = get_value({k: v for k, v in answer.items() if k not in ("_revision", "_revision_full")}, parts)
        except KeyError:
            print(f"{key}: the key is not present after saving (normalized away or unknown); the setting was not saved",
                  file=sys.stderr)
            return 1
        print(f"{key} = {show(value if show_secrets else stored, parts, show_secrets)}")
        return 0


def main(args, opener=urllib.request.urlopen) -> int:
    """Run ``config get``/``config set`` for a parsed ``ampi config`` namespace; returns the exit code."""
    key = getattr(args, "key", "") or ""
    url = (getattr(args, "url", None)
           or f"http://127.0.0.1:{os.environ.get('AMPI_PORT', '8770')}").rstrip("/")
    show_secrets = bool(getattr(args, "show_secrets", False))
    command = getattr(args, "config_command", None) or getattr(args, "command", None)
    try:
        parts = split_key(key)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    folder = _data_folder(args)
    path = folder / "config.json"
    try:
        config = load_local(path)
    except FileNotFoundError:
        print(f"No AMPI configuration in {folder}. Use --data.", file=sys.stderr)
        return 1
    except CorruptConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if command == "get":
        return _get(args, parts, config, path, url, opener)
    if command != "set":
        print(f"unknown config command: {command!r}", file=sys.stderr)
        return 2
    value = parse_value(getattr(args, "value", "") or "")
    state, server_data = _probe(url, _local_token(config), opener)
    if state == "locked":
        return _locked(url, path)
    if state == "error":
        return _server_error(url, for_set=True)
    if state == "up":       # the server answered the probe: from here on there is no file fall-back
        return _set_server(parts, value, url, _local_token(config), opener, key, show_secrets, server_data)
    print(f"No AMPI at {url}; changing {path} directly. (if AMPI runs elsewhere, use --url)", file=sys.stderr)
    data = copy.deepcopy(config.data)
    try:
        set_value(data, parts, value)
    except ValueError as exc:
        print(f"{key}: {exc}", file=sys.stderr)
        return 2
    config.update({parts[0]: data[parts[0]]})
    try:
        stored = get_value(config.data, parts)
    except KeyError:
        print(f"{key}: the key is not present after saving (normalized away or unknown); the setting was not saved",
              file=sys.stderr)
        return 1
    print(f"{key} = {show(stored, parts, show_secrets)}")
    return 0
