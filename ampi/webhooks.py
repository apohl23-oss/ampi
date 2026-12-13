"""Outgoing webhooks: AMPI posts its events to other services (Home Assistant, ntfy, Discord, Slack, own scripts).

Every event that appears in AMPI's event list can be sent; each webhook chooses a preset (important events, print
jobs only, everything). Delivery runs in the background and never blocks or fails AMPI itself. JSON webhooks with a
secret carry an HMAC-SHA256 signature of the body in X-AMPI-Signature, so the receiver can check the sender.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import aiohttp

from . import __version__

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger(__name__)

FORMATS = ("json", "ntfy", "discord", "slack")
PRESETS = {
    "important": {"print_started", "print_finished", "print_cancelled", "print_error", "printer_alert",
                  "vision_alert", "printer_offline", "temp_limit", "preheat_ready", "queue_next", "queue_done",
                  "queue_failed"},
    "jobs": {"print_started", "print_finished", "print_paused", "print_resumed", "print_cancelled", "print_error",
             "preheat_ready", "preheat_end", "queue_added", "queue_started", "queue_next", "queue_done",
             "queue_failed"},
    "all": None,
}
NTFY_PRIORITY = {"critical": "urgent", "warn": "high", "info": "default"}


def wants(hook: dict, kind: str) -> bool:
    if not hook.get("enabled", True) or not hook.get("url"):
        return False
    preset = PRESETS.get(hook.get("events") or "important", PRESETS["important"])
    return preset is None or kind in preset


def build(hook: dict, record: dict, state: dict | None = None) -> tuple[bytes, dict]:
    """Body and headers of one delivery in the webhook's format."""
    text = str(record.get("text") or "")
    fmt = hook.get("format") if hook.get("format") in FORMATS else "json"
    if fmt == "ntfy":
        headers = {"Title": f"AMPI – {record.get('printer_name') or ''}".strip(" –"),
                   "Priority": NTFY_PRIORITY.get(record.get("severity"), "default"), "Tags": "printer"}
        return text.encode("utf-8"), {"Content-Type": "text/plain; charset=utf-8", **headers}
    if fmt in ("discord", "slack"):
        key = "content" if fmt == "discord" else "text"
        return json.dumps({key: text}, ensure_ascii=False).encode("utf-8"), {"Content-Type": "application/json"}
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


class Webhooks:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.status: dict[str, dict] = {}      # last delivery per webhook: ok, time, error

    def dispatch(self, record: dict) -> None:
        """Sends an event to every matching webhook in the background."""
        state = self.hub.states.get(record.get("printer_id") or "")
        snapshot = state.to_dict() if state is not None else None
        for hook in self.hub.config.get("webhooks") or []:
            if wants(hook, str(record.get("kind") or "")):
                asyncio.get_running_loop().create_task(self.send(hook, record, snapshot))

    async def send(self, hook: dict, record: dict, state: dict | None = None) -> bool:
        body, headers = build(hook, record, state)
        error = ""
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                async with session.post(hook["url"], data=body, headers=headers) as resp:
                    if resp.status >= 400:
                        error = f"HTTP {resp.status}"
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            error = str(exc) or type(exc).__name__
        self.status[hook.get("id", "")] = {"ok": not error, "time": time.time(), "error": error}
        if error:
            log.info("Webhook %s failed: %s", hook.get("name") or hook.get("id"), error)
        return not error
