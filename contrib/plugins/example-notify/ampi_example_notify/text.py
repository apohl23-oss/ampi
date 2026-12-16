"""The notification format: one line of plain text per event.

AMPI calls ``build`` for every event a webhook with the format "example-text" sends. In its own process the block
sees only its own settings: the webhook's id, name, format, events and secret, and the fields from plugin.json –
never the webhook's address, which AMPI keeps and posts to.
"""

import logging

log = logging.getLogger(__name__)          # lines logged here appear in AMPI's log, under the block's id


def build(hook: dict, record: dict, state: dict | None = None) -> tuple[bytes, dict]:
    prefix = str(hook.get("prefix") or "").strip()
    parts = [prefix] if prefix else []
    printer = record.get("printer_name") or record.get("printer_id") or ""
    parts.append(f"{printer}: {record.get('text', '')}" if printer else str(record.get("text", "")))
    if hook.get("with_progress", True) and state and state.get("status") == "printing":
        progress = state.get("progress")
        if isinstance(progress, (int, float)):
            parts.append(f"({progress * 100:.0f} %)")
    line = " ".join(parts)
    log.debug("sending %d characters", len(line))
    return line.encode("utf-8"), {"Content-Type": "text/plain; charset=utf-8"}
