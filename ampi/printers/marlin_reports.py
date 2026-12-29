"""Pure poll-plan and unsolicited-report decisions for the Marlin driver (stage A, DECISIONS-A 11).

No port, loop or driver state is owned here: helpers take the driver's flags (and the clock reading) and
return a decision, so the poll plan can be read and tested as one table. The driver applies the decision.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..marlin_protocol import DONE_PRINTING_LINE

# Poll / autoreport cadence (DECISIONS-A 10). TEMP_POLL_S, POS_POLL_S and M27_POLL_S live in the driver
# as they did before; these helpers receive the base intervals so the table stays in one place below.
SD_REPORT_STALE_S = 8.0          # 2 * SD_AUTOREPORT_S (3 s) + 2 s
TEMP_REPORT_STALE_S = 8.0        # no T: line for longer than this while M155 is on -> M105 fallback
TEMP_POLL_PRINTING_S = 5.0

# Unsolicited M27 decisions.
APPLY = "apply"                  # apply like a polled M27 (_application_m27)
PROGRESS_ONLY = "progress_only"  # control sequence in flight: progress + stamp only, never decide
STAMP_ONLY = "stamp_only"        # byte-0 (selected only): stamp only, never activate a print
IGNORE = "ignore"


@dataclass(frozen=True)
class ReportFlags:
    temp_autoreport_on: bool = False
    sd_autoreport_on: bool = False
    sd_print_active: bool = False
    job_state_unknown: bool = False


def print_known(flags: ReportFlags) -> bool:
    return flags.sd_print_active or flags.job_state_unknown


def temp_poll_interval(flags: ReportFlags, temp_poll_s: float, now: float,
                       last_temp_report_at: float | None) -> float | None:
    """None = skip (temperature autoreport on and still reporting); else the M105 interval.
    If the autoreport flag is on but no T: line arrived for over TEMP_REPORT_STALE_S, fall
    back to M105 polls at the normal interval until a T: line arrives again (the flag itself
    is never cleared by this, and M155 S0 is never sent)."""
    if flags.temp_autoreport_on and last_temp_report_at is not None \
            and now - last_temp_report_at <= TEMP_REPORT_STALE_S:
        return None
    return TEMP_POLL_PRINTING_S if print_known(flags) else temp_poll_s


def pos_poll_interval(flags: ReportFlags, pos_poll_s: float) -> float | None:
    """None = skip: no M114 while a print is known or its state is unknown."""
    return None if print_known(flags) else pos_poll_s


def m27_poll_due(flags: ReportFlags, now: float, last_sd_report_at: float | None,
                 m27_due_now: bool) -> bool:
    """Whether an M27 poll runs now (poll plan, DECISIONS-A 7): without SD autoreport every due tick
    while a print is known/unknown; with it only as the stale fallback (or forced by a
    Done-printing line), never otherwise, and never while no print is known."""
    if not print_known(flags):
        return False
    if not flags.sd_autoreport_on:
        return True
    if m27_due_now or last_sd_report_at is None:
        return True
    return now - last_sd_report_at >= SD_REPORT_STALE_S


def unsolicited_m27_decision(*, printing: bool, current_bytes: int | None,
                             sd_print_active: bool, job_state_unknown: bool,
                             control_intent: str) -> str:
    """What an unsolicited SD report may do (DECISIONS-A 8).

    During a control sequence (a control intent is set) the report must not decide: the confirming
    M27 does. Outside a control sequence an unknown state (the seed-M27 retry after Connect) does
    let the report decide.
    """
    if control_intent:
        # Any non-empty intent alone means a control sequence is deciding (DECISIONS-A 8);
        # do not depend on the unknown flag also being set.
        return PROGRESS_ONLY
    if printing:
        if current_bytes or sd_print_active:
            return APPLY
        return STAMP_ONLY
    if sd_print_active or job_state_unknown:
        # A known print ends; a seed-retry unknown is decided too (DECISIONS-A 8: outside a
        # control sequence an unsolicited report may decide the unknown state).
        return APPLY
    return IGNORE


def parse_m27_c(line: str) -> str | None:
    """The current file from an ``M27 C`` answer (stage C, B12): ``Current file: (no file)`` gives
    None; with a file the line is ``Current file: <8.3 name> <long name>`` and the long name (the
    rest of the line) wins when present."""
    text = " ".join(str(line or "").split())
    prefix = "current file:"
    if not text.lower().startswith(prefix):
        return None
    rest = text[len(prefix):].strip()
    if not rest or rest.lower() in ("(no file)", "(none)", "none"):
        return None
    parts = rest.split(None, 1)
    if len(parts) == 2 and parts[1].strip():
        return parts[1].strip()
    return parts[0]


def is_done_printing(line: str) -> bool:
    """Marlin's print-end line is ``Done printing file`` without a period (VERIFY 5); a trailing
    period is tolerated so either shape is recognised."""
    return (line or "").strip().rstrip(".") == DONE_PRINTING_LINE
