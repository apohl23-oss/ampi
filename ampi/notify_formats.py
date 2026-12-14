"""The notification formats AMPI ships as built-in building blocks of kind ``notify``.

Every format is a callable ``build(hook, record, state=None) -> (body, headers)``: the request body as UTF-8 bytes
and the HTTP headers (with ``Content-Type``). ``hook`` is the normalized webhook entry, ``record`` the event as a
plain dict and ``state`` an optional printer state snapshot. The functions are pure and never touch the network.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timezone

from . import __version__

NTFY_PRIORITY = {"critical": "urgent", "warn": "high", "info": "default"}


def build_json(hook: dict, record: dict, state: dict | None = None) -> tuple[bytes, dict]:
    """AMPI's own JSON body, optionally signed with HMAC-SHA256 in ``X-AMPI-Signature``."""
    text = str(record.get("text") or "")
    ts = float(record.get("ts") or time.time())
    payload = {
        "source": "ampi", "version": __version__, "event": record.get("kind"), "severity": record.get("severity"),
        "printer_id": record.get("printer_id"), "printer": record.get("printer_name"), "text": text,
        "time": datetime.fromtimestamp(ts, timezone.utc).isoformat(), "ts": ts,
    }
    if record.get("job"):                   # the print it belongs to: start, end and alerts share it
        payload["job"] = record["job"]
    if record.get("queue"):                 # print queue: entry, file, reference (e.g. an order), copy of copies
        payload["queue"] = record["queue"]
    if state:
        payload["state"] = {k: state.get(k) for k in ("status", "filename", "progress", "remaining_s", "elapsed_s")}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": f"AMPI/{__version__}"}
    if hook.get("secret"):
        digest = hmac.new(str(hook["secret"]).encode("utf-8"), body, hashlib.sha256).hexdigest()
        headers["X-AMPI-Signature"] = f"sha256={digest}"
    return body, headers


def build_ntfy(hook: dict, record: dict, state: dict | None = None) -> tuple[bytes, dict]:
    """The plain text body ntfy shows, with title, priority and tags as headers."""
    del state
    text = str(record.get("text") or "")
    headers = {"Title": f"AMPI – {record.get('printer_name') or ''}".strip(" –"),
               "Priority": NTFY_PRIORITY.get(record.get("severity"), "default"), "Tags": "printer"}
    return text.encode("utf-8"), {"Content-Type": "text/plain; charset=utf-8", **headers}


def build_discord(hook: dict, record: dict, state: dict | None = None) -> tuple[bytes, dict]:
    """Discord's webhook body: the event text under ``content``."""
    del hook, state
    return (json.dumps({"content": str(record.get("text") or "")}, ensure_ascii=False).encode("utf-8"),
            {"Content-Type": "application/json"})


def build_slack(hook: dict, record: dict, state: dict | None = None) -> tuple[bytes, dict]:
    """Slack's incoming webhook body: the event text under ``text``."""
    del hook, state
    return (json.dumps({"text": str(record.get("text") or "")}, ensure_ascii=False).encode("utf-8"),
            {"Content-Type": "application/json"})
