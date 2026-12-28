"""One rule book for every command AMPI sends to a printer, whoever asks: a button, the AI, an MCP client, a spoken
"yes", the print queue or an automatic reaction.

Commands that make a printer safer – pause, cancel, heaters off, a target of 0 °C, the emergency stop – are never held
back here: not by a lock, not by old data, not by the printer's state. A printer that cannot be reached does not hear
them, and the caller says so; refusing to send them would only take the last means away.

Commands that add risk – heating, moving, starting or resuming a print, confirming the plate clear (which lets the
print queue start the next copy) – need a printer that AMPI reaches, whose data is fresh and that nobody has locked.
Everything else (light, fans, speed mode, filament slots, auto-off) is limited only by the printer's own checks.

The rules are plain code with fixed limits: no setting, no AI answer and no file can change them."""

from __future__ import annotations

from .i18n import tr
from .model import ACTIVE, PrinterState
from .printers.base import PrinterError

STALE_S = 300.0     # data older than this does not clear a printer for heating, moving or starting

SAFE = "safe"       # lowers the risk: never refused here
HEAT, MOVE, START = "heat", "move", "start"
LINK = "link"       # opens a manual connection (Marlin USB): needs no online/fresh printer, still a risk (reset)
MOTION = ("jog", "home", "extrude", "set_z_offset")


def _target(params: dict) -> float | None:
    try:
        return float(params.get("target", 0))
    except (TypeError, ValueError):
        return None                               # not a number: the driver's own check refuses it


def risk(action: str, params: dict | None = None) -> str:
    """What a command does to the risk: SAFE, HEAT, MOVE, START, or "" (neither, e.g. light or fan)."""
    params = params or {}
    if action in ("pause", "cancel", "heaters_off", "emergency_stop"):
        return SAFE
    if action == "reconnect":
        return LINK
    if action == "set_temperature":
        return SAFE if _target(params) == 0 else HEAT
    if action in ("preheat", "calibrate", "run_macro"):    # a calibration heats and moves; a macro may do anything
        return HEAT
    if action == "answer_prompt":            # an answer lets a waiting macro go on – unless it cancels it
        return SAFE if params.get("answer") == "cancel" else MOVE
    if action in MOTION:
        return MOVE
    if action in ("start_print", "resume", "plate_clear"):
        return START
    return ""


def refusal(state: PrinterState, action: str, params: dict | None = None, *, lock: dict | None, now: float) -> str:
    """Why the rules hold this command back, or "" when they let it pass. lock: the printer's lock, if any
    ({"reason": …, "since": …}); now: the current time (time.time())."""
    kind = risk(action, params)
    if kind in ("", SAFE):
        return ""
    name = state.name
    if kind == LINK:
        if not state.can_control:
            return state.control_note or tr("{name}: AMPI cannot control this printer.", name=name)
        if lock is not None:
            reason = str(lock.get("reason") or "").strip()
            if reason:
                return tr("{name} is locked ({reason}): AMPI does not connect it until it is unlocked.",
                          name=name, reason=reason)
            return tr("{name} is locked: AMPI does not connect it until it is unlocked.", name=name)
        return ""
    if lock is not None:
        reason = str(lock.get("reason") or "").strip()
        if reason:
            return tr("{name} is locked ({reason}): AMPI does not heat, move or start it until it is unlocked.",
                      name=name, reason=reason)
        return tr("{name} is locked: AMPI does not heat, move or start it until it is unlocked.", name=name)
    if not state.online or state.status == "offline":
        return tr("{name} is not reachable: AMPI does not heat, move or start it.", name=name)
    # updated is set by every report of a driver (PrinterDriver.publish); 0 = nothing reported through it yet
    if state.updated and now - state.updated > STALE_S:
        return tr("{name} has sent no data for {minutes} min: AMPI does not heat, move or start it until fresh data "
                  "arrives.", name=name, minutes=max(1, round((now - state.updated) / 60)))
    if action == "start_print" and (state.status in ACTIVE or state.status == "busy" or state.calibration):
        return tr("{name}: a print is running or the printer is busy; nothing was started.", name=name)
    if action == "resume" and state.status != "paused":
        return tr("{name}: there is no paused print to resume.", name=name)
    return ""


def check(state: PrinterState, action: str, params: dict | None = None, *, lock: dict | None, now: float) -> None:
    """Raises PrinterError when the rules hold this command back (see refusal)."""
    reason = refusal(state, action, params, lock=lock, now=now)
    if reason:
        raise PrinterError(reason)


def stale(state: PrinterState, now: float) -> bool:
    """Whether the printer's data is too old to clear it for heating, moving or starting."""
    return bool(state.online and state.updated and now - state.updated > STALE_S)
