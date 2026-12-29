"""Stage-B control-command texts and markers (DECISIONS-B B1/B3): pause/resume/cancel that wait for the
ordinary slot, a 15 s caller budget, and the emergency-parser cancel with resynchronisation. The driver
keeps the task/lock ownership; this module only owns the wording (one complete sentence per kind, no
{action} placeholder) so marlin.py does not grow."""

from __future__ import annotations

from ..i18n import tr


class Superseded(Exception):
    """An ordinary command ended as superseded by an emergency-parser cancel (its reply will never come)."""


def sent_text(kind: str, name: str) -> str:
    if kind == "pause":
        return tr("{name}: pause sent – the printer pauses when its current command ends; AMPI shows it once the printer confirms.", name=name)
    if kind == "resume":
        return tr("{name}: resume sent – the printer resumes when its current command ends; AMPI shows it once the printer confirms.", name=name)
    return tr("{name}: cancel sent – the printer stops the print when its current command ends; AMPI shows it once the printer confirms.", name=name)


def queued_text(kind: str, name: str) -> str:
    if kind == "pause":
        return tr("{name}: pause queued – the printer is still busy with a long command (for example heating); AMPI sends the pause as soon as it has finished.", name=name)
    if kind == "resume":
        return tr("{name}: resume queued – the printer is still busy with a long command; AMPI sends the resume as soon as it has finished.", name=name)
    return tr("{name}: cancel queued – the printer is still busy with a long command; AMPI sends the cancel as soon as it has finished.", name=name)


def refused_text(kind: str, name: str, active_kind: str = "") -> str:
    """R1-R4: a control operation is already running (a second cancel always gets R4)."""
    if kind == "cancel" and active_kind == "cancel":
        return tr("{name}: a cancel is already in progress.", name=name)
    if kind == "pause":
        return tr("{name}: the pause was not sent – AMPI is still carrying out the previous control command.", name=name)
    if kind == "resume":
        return tr("{name}: the resume was not sent – AMPI is still carrying out the previous control command.", name=name)
    return tr("{name}: the cancel was not sent – AMPI is still carrying out the previous control command.", name=name)


def superseded_text(kind: str, name: str) -> str:
    if kind == "pause":
        return tr("{name}: the pause was replaced by the cancel.", name=name)
    if kind == "resume":
        return tr("{name}: the resume was replaced by the cancel.", name=name)
    raise ValueError(f"a cancel is never superseded (kind={kind!r})")


def unconfirmed_text(kind: str, name: str, error: str) -> str:
    if kind == "pause":
        return tr("{name}: the pause was sent but not confirmed – {error} Check the printer at its display.", name=name, error=error)
    if kind == "resume":
        return tr("{name}: the resume was sent but not confirmed – {error} Check the printer at its display.", name=name, error=error)
    return tr("{name}: the cancel was sent but not confirmed – {error} Check the printer at its display.", name=name, error=error)


def no_print_text(kind: str, name: str) -> str:
    if kind == "pause":
        return tr("{name}: no SD print is running – nothing was paused.", name=name)
    if kind == "resume":
        return tr("{name}: there is no started SD print to resume – nothing was resumed.", name=name)
    return tr("{name}: no SD print is running – nothing was cancelled.", name=name)


def lost_reply_text(name: str) -> str:
    return tr("{name}: cancel (M524) was not confirmed in time (lost reply); the print may have been cancelled. The connection was closed; check the printer at its display and connect again explicitly.", name=name)


def resync_lost_text(name: str) -> str:
    return tr("{name}: cancel (M524) was written, so the print was probably cancelled, but AMPI could not resynchronise with the printer and closed the connection. Check the printer at its display and connect again explicitly.", name=name)


def write_timeout_text(name: str) -> str:
    return tr("{name}: cancel was not sent – AMPI could not write to the printer in time; the print goes on. Stop it at the printer's display or power switch.", name=name)


def write_failed_text(name: str, error: str) -> str:
    return tr("{name}: writing the cancel to the printer failed: {error} The print may still run; check the printer at its display.", name=name, error=error)


COMMANDS = {"pause": "M25", "resume": "M24", "cancel": "M524"}
RESYNC_QUIET_S = 3.0
RESYNC_MAX_MARKERS = 5
