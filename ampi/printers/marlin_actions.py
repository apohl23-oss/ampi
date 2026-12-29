"""Pure classification of Marlin ``//action:`` lines (stage C, B11): category + text, no I/O."""

from __future__ import annotations

from ..i18n import tr

DISPLAY = "display"
STATUS = "status"
IMPORTANT = "important"
OTHER = "other"

_STATUS_HEADS = {"start", "pause", "paused", "resume", "resumed", "cancel", "stop", "stopped",
                 "ready", "not_ready", "kill"}
_IMPORTANT_HEADS = {"out_of_filament", "filament_runout", "probe_failed", "disconnect"}


def _important_text(head: str) -> str:
    if head == "probe_failed":
        return tr("The printer reports a failed probe measurement.")
    if head == "disconnect":
        return tr("The printer asked the host to disconnect.")
    return tr("The printer reports a filament runout.")


def classify_action(verb: str) -> tuple[str, str]:
    """(category, text) for one action verb (the part after ``//action:``).

    display:      ``notification ...`` -- the printer's display text follows the verb.
    status:       print-state words (prompt_* stay with the prompt handling; classified status).
    important:    runout / probe failure / disconnect, with a plain user text.
    other:        anything else; text is the verb itself.
    """
    text = " ".join(str(verb or "").split())
    if not text:
        return OTHER, ""
    head = text.split(None, 1)[0].lower()
    if head == "notification":
        return DISPLAY, text[len("notification"):].strip()
    if head.startswith("prompt_") or head in _STATUS_HEADS:
        return STATUS, text
    if head in _IMPORTANT_HEADS:
        return IMPORTANT, _important_text(head)
    return OTHER, text
