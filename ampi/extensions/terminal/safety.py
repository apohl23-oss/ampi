"""Pure G-code safety classifier for the manual terminal (no I/O, no clock).

Decides allow/warn/confirm/refuse, a safety class and the exact normalised
lines that may be sent. Reason keys are plain strings; the route translates
them (no translation calls here, F1). Fail-safe reading where the ADR is open.
"""

from dataclasses import dataclass
import re

UNKNOWN_FAMILY = "safety.unknown_family"
UNKNOWN_COMMAND_PRINTING = "safety.unknown_command_printing"
UNKNOWN_COMMAND_IDLE = "safety.unknown_command_idle"
MACRO_SHADOWED = "safety.macro_shadowed"
VALUELESS_WRITE = "safety.valueless_write"
UNPARSED_PARAM = "safety.unparsed_param"
SECOND_COMMAND = "safety.second_command"
CHECKSUM_MISMATCH = "safety.checksum_mismatch"
LINE_NUMBER = "safety.line_number"
CAPITAL_N_1X = "safety.capital_n_1x"
LINE_TOO_LONG = "safety.line_too_long"
NON_ASCII = "safety.non_ascii"
PASTE_PRINTING = "safety.paste_printing"
CARD_WRITE_STREAM = "safety.card_write_stream"
SHELL_REFUSED = "safety.shell_refused"
CREDENTIALS_REFUSED = "safety.credentials_refused"
M501_NO_STORED = "safety.m501_no_stored_settings"
M501_UNKNOWN = "safety.m501_unknown_settings"
EMERGENCY_NO_PARSER = "safety.emergency_no_parser"
EMERGENCY_UNCONFIRMED = "safety.emergency_unconfirmed"
CONTINUES_WAITING_JOB = "safety.continues_waiting_job"
SD_LIST_PRINTING = "safety.sd_list_printing"
LOCKED_OR_STALE = "safety.locked_or_stale"
OFFLINE = "safety.offline"
OK = "safety.ok"

MAX_BLOB_CHARS = 16384   # the most characters one classified blob may carry (safety.paste_too_large)

FAMILIES = ("marlin", "klipper", "reprap")
_LEVELS = {"allow": 0, "warn": 1, "confirm": 2, "refuse": 3}
_TEXT_GM = {"M117", "M118"}
_LONG_RUNNING = {"G28", "G29", "G30", "G32", "G4", "M48", "M109", "M190", "M303", "M600",
                 "BED_MESH_CALIBRATE", "PROBE_CALIBRATE", "PID_CALIBRATE", "QUAD_GANTRY_LEVEL",
                 "Z_TILT_ADJUST", "SCREWS_TILT_CALCULATE"}
_GM_RE = re.compile(r"^([A-Za-z])(\d+)(\.\d+)?(.*)$", re.S)
_WORD_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)(.*)$", re.S)
_SPACED_RE = re.compile(r"^[A-Za-z]\s+\d")
_LEAD_N_RE = re.compile(r"^[Nn]\s*\d+")


@dataclass(frozen=True)
class Caps:
    emergency_parser: bool = False
    marlin_1x_line_number: bool | None = None
    has_stored_settings: bool | None = None
    klipper_commands: frozenset[str] | None = None
    klipper_help_commands: frozenset[str] | None = None
    klipper_macros: frozenset[str] | None = None
    rrf_macros: frozenset[str] | None = None
    expect_extra_ok: bool = False
    max_line_length: int = 255


@dataclass(frozen=True)
class Verdict:
    level: str
    klass: str
    reason_key: str
    reason_params: tuple[tuple[str, str], ...]
    normalised_lines: tuple[str, ...]
    suggested_lines: tuple[str, ...]
    flags: frozenset[str]


def terminal_state(status: str, online: bool) -> str:
    """Map a PrinterState status to the classifier vocabulary (pure)."""
    if not online:
        return "offline"
    s = (status or "").strip().lower()
    mapping = {"printing": "printing", "paused": "paused", "standby": "idle", "idle": "idle",
               "complete": "idle", "cancelled": "idle", "canceled": "idle", "error": "halted",
               "halted": "halted", "shutdown": "halted", "stopped": "stopped", "offline": "offline"}
    return mapping.get(s, "unknown")


def family_of(kind: str) -> str:
    """Sole kind->family mapping; unmapped kinds give 'unknown' (refused)."""
    k = (kind or "").strip().lower()
    if k == "marlin":
        return "marlin"
    if k in ("klipper", "moonraker"):
        return "klipper"
    if k in ("reprap", "reprapfirmware", "rrf"):
        return "reprap"
    return "unknown"


def _verdict(level, klass, reason, normalised=(), suggested=(), flags=frozenset(), params=()):
    return Verdict(level, klass, reason, tuple(params), tuple(normalised), tuple(suggested), frozenset(flags))


def _generic_reason(klass, eff_state):
    word = {"printing": "printing", "paused": "paused", "idle": "idle", "halted": "halted",
            "stopped": "stopped", "offline": "offline"}.get(eff_state, "printing")
    return f"safety.{klass}_{word}"


def _matrix(klass, eff_state):
    if eff_state == "offline":
        return "allow" if klass == "emergency" else "refuse"
    if eff_state == "stopped":
        if klass == "emergency":
            return "allow"
        if klass == "read":
            return "allow"
        return "refuse"  # exact Marlin M999 is raised to warn by the caller
    if eff_state in ("printing", "paused"):
        table = {"read": "allow", "live_tune": "allow", "heat": "refuse", "ram_write": "refuse",
                 "persistent_write": "refuse", "motion": "refuse", "probe_level": "refuse",
                 "sd_file": "refuse", "firmware_restart": "refuse", "emergency": "allow",
                 "unknown": "refuse", "shell_command": "refuse", "credentials_refused": "refuse"}
        return table.get(klass, "refuse")
    if eff_state == "halted":
        table = {"read": "allow", "live_tune": "warn", "heat": "warn", "ram_write": "warn",
                 "persistent_write": "confirm", "motion": "warn", "probe_level": "warn",
                 "sd_file": "refuse", "firmware_restart": "warn", "emergency": "allow",
                 "unknown": "refuse", "shell_command": "refuse", "credentials_refused": "refuse"}
        return table.get(klass, "refuse")
    # idle
    table = {"read": "allow", "live_tune": "allow", "heat": "warn", "ram_write": "warn",
             "persistent_write": "confirm", "motion": "allow", "probe_level": "warn",
             "sd_file": "warn", "firmware_restart": "confirm", "emergency": "allow",
             "unknown": "confirm", "shell_command": "refuse", "credentials_refused": "refuse"}
    return table.get(klass, "confirm")


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _raise(level, floor):
    return level if _LEVELS[level] >= _LEVELS[floor] else floor


_EXTRA_REASON_KEYS = (
    OK, "safety.emergency_parser_ok", "safety.m501_loads_stored", "safety.rrf_m501_file",
    "safety.m502_ram_only", "safety.m999_restart", "safety.macro_file", "safety.system_file",
    "safety.simulation", "safety.homing_disables_leveling", "safety.g29_stores_settings",
    "safety.unbalanced_quote", "safety.paste_too_large", "safety.emulation_change",
    "safety.klipper_save_config", "safety.klipper_restart",
)
_KLASSES = ("read", "live_tune", "heat", "ram_write", "persistent_write", "motion", "probe_level",
            "sd_file", "firmware_restart", "emergency", "unknown", "shell_command", "credentials_refused")


def _reachable_generic_reasons():
    # _generic_reason is only reached when the matrix level is not allow and no
    # special/offline reason overrode it; emergency/shell/credentials/unknown
    # always carry a special reason, read is allow except offline (overridden).
    out = set()
    for klass in _KLASSES:
        if klass in ("emergency", "shell_command", "credentials_refused", "unknown", "read"):
            continue
        for state in ("printing", "paused", "idle", "halted", "stopped"):
            if _matrix(klass, state) != "allow":
                out.add(f"safety.{klass}_{state}")
    # special-case upgrades can also reach the generic reason from an
    # allow-matrix state: TESTZ/ACCEPT/ABORT refuse live_tune while
    # printing/paused, M280/M401/M402/M410 warn motion while idle
    out |= {"safety.live_tune_printing", "safety.live_tune_paused", "safety.motion_idle"}
    return out


REASON_KEYS = frozenset(
    {UNKNOWN_FAMILY, UNKNOWN_COMMAND_PRINTING, UNKNOWN_COMMAND_IDLE, MACRO_SHADOWED, VALUELESS_WRITE,
     UNPARSED_PARAM, SECOND_COMMAND, CHECKSUM_MISMATCH, LINE_NUMBER, CAPITAL_N_1X, LINE_TOO_LONG,
     NON_ASCII, PASTE_PRINTING, CARD_WRITE_STREAM, SHELL_REFUSED, CREDENTIALS_REFUSED, M501_NO_STORED,
     M501_UNKNOWN, EMERGENCY_NO_PARSER, EMERGENCY_UNCONFIRMED, CONTINUES_WAITING_JOB, SD_LIST_PRINTING,
     LOCKED_OR_STALE, OFFLINE}
    | set(_EXTRA_REASON_KEYS) | _reachable_generic_reasons())


def _token_class(token, family, params, caps):
    """Return (klass, override_level|None, reason|None). params: GM letter->value|None;
    for word commands KEY->value plus bare words as keys with None."""
    p = params
    def has(*letters):
        return any(letter in p for letter in letters)
    # --- extended word commands (Klipper, recognised in other families too where pinned)
    if token == "RUN_SHELL_COMMAND":
        return ("shell_command", "refuse", SHELL_REFUSED)
    if token == "EMERGENCY_STOP" and family == "klipper":
        return ("emergency", "allow", None)
    if token == "SAVE_CONFIG":
        return ("persistent_write", None, None)
    if token in ("FIRMWARE_RESTART", "RESTART"):
        return ("firmware_restart", None, None)
    if token == "BED_MESH_CALIBRATE":
        return ("probe_level", "confirm" if has("PROFILE", "SAVE") else None, None)
    if token == "BED_MESH_PROFILE":
        if has("REMOVE"):
            return ("persistent_write", None, None)
        return ("ram_write", None, None)
    if token in ("PROBE", "PROBE_CALIBRATE", "PROBE_ACCURACY"):
        return ("probe_level", None, None)
    if token in ("QUERY_PROBE", "QUERY_ENDSTOPS", "GET_POSITION", "STATUS", "HELP"):
        return ("read", None, None)
    # Klipper's own mesh reports and gantry/tilt levelling; a macro of the same name is still unknown (shadowing
    # runs before this table), and other families never had these words
    if family == "klipper" and token in ("BED_MESH_OUTPUT", "BED_MESH_MAP"):
        return ("read", None, None)
    if family == "klipper" and token in ("QUAD_GANTRY_LEVEL", "Z_TILT_ADJUST", "SCREWS_TILT_CALCULATE"):
        return ("probe_level", None, None)
    if family == "klipper" and token == "BED_MESH_CLEAR":
        return ("ram_write", None, None)
    if token == "Z_OFFSET_APPLY_PROBE":
        return ("ram_write", None, None)
    if token == "SET_GCODE_OFFSET":
        if p.get("MOVE") not in (None, "") and (_num(p.get("MOVE")) or 0) != 0:
            return ("motion", None, None)
        return ("ram_write", None, None)
    if token == "SET_VELOCITY_LIMIT":
        return ("ram_write", None, None)
    if token == "SET_PRESSURE_ADVANCE":
        return ("ram_write", None, None) if p else ("read", None, None)
    if token == "SET_FAN_SPEED":
        return ("live_tune", None, None)
    if token == "SET_HEATER_TEMPERATURE":
        return ("heat", None, None)
    if token == "PID_CALIBRATE":
        return ("heat", None, None)
    if token == "TURN_OFF_HEATERS":
        return ("live_tune", None, None)
    if token == "SET_PRINT_STATS_INFO":
        return ("ram_write", None, None)
    if token == "RESPOND":
        return ("live_tune", None, None)
    if token in ("TESTZ", "ACCEPT", "ABORT"):
        return ("live_tune", None, None)
    if token.startswith("SDCARD_"):
        return ("sd_file", None, None)
    # --- G/M tokens
    if token == "M112":
        return ("emergency", "allow", None)
    if token == "M587":
        return ("credentials_refused", "refuse", CREDENTIALS_REFUSED)
    if token == "M20" and family in ("marlin", "reprap"):
        if p:
            return ("unknown", "refuse", UNPARSED_PARAM)
        return ("sd_file", None, None)  # state handled specially by caller (Q1)
    if token == "M503" and family == "marlin" and has("C"):
        return ("sd_file", None, None)
    if token == "M501":
        if family == "klipper":
            return ("ram_write", None, None)
        return ("persistent_write", None, None)
    if token == "M500":
        return ("ram_write", None, None) if family == "klipper" else ("persistent_write", None, None)
    if token == "M502":
        if family == "reprap":
            return ("ram_write", None, "safety.m502_ram_only")
        if family == "klipper":
            return ("ram_write", None, None)
        return ("persistent_write", None, None)
    if token == "M420":
        if family == "klipper":
            cmds = caps.klipper_commands
            if cmds is not None and "M420" not in {c.upper() for c in cmds}:
                return ("unknown", None, None)
            return ("ram_write", None, None)
        if has("S"):
            return ("ram_write", None, None)
        return ("read", None, None)
    if token == "M290":
        keys = {k for k in p if k != "_FILE"}
        if not keys:
            return ("read", None, None)
        z = _num(p.get("Z")) if keys == {"Z"} else None
        if z is not None and abs(z) <= 1:
            return ("live_tune", None, None)
        return ("motion", None, None)
    if token in ("M220", "M221"):
        return ("live_tune", None, None) if p else ("read", None, None)
    if token == "M211":
        return ("ram_write", None, None) if has("S") else ("read", None, None)
    if token == "M851":
        if family == "klipper":
            return ("ram_write", None, None) if p else ("read", None, None)
        return ("ram_write", None, None) if has("X", "Y", "Z") else ("read", None, None)
    if token == "M552" and family == "reprap":
        return ("firmware_restart", None, None) if p else ("read", None, None)
    if token == "M303":
        return ("heat", "confirm" if (p.get("U") not in (None, "") and (_num(p.get("U")) or 0) != 0) else None, None)
    if token == "M37" and family == "reprap":
        return ("live_tune", None, "safety.simulation")
    if token == "M99" and family in ("marlin", "reprap"):
        return ("sd_file", None, None)
    if token == "M43":
        return ("motion", None, None) if has("W") else ("read", None, None)
    if token == "M355":
        return ("live_tune", None, None) if p else ("read", None, None)
    if token in ("M301", "M304", "M900", "M111", "G31", "G92", "M421", "M422"):
        return ("ram_write", None, None) if p else ("read", None, None)
    if token == "M26" and family == "marlin":
        return ("ram_write", None, None) if has("S") else ("read", None, None)
    if token == "G80":
        return ("ram_write", None, None)
    if token == "G81":
        return ("read", None, None)
    if token == "G4":
        return ("motion", None, None)
    if token == "M116":
        return ("heat", None, None)
    if token in ("M108", "M876"):
        return ("live_tune", None, None)
    if token == "M503":
        return ("read", None, None)
    # --- plain tables
    if token in ("G0", "G1", "G2", "G3", "G28", "G42", "M17", "M18", "M84", "M280", "M401", "M402", "M410", "M600"):
        return ("motion", None, None)
    if token in ("G10", "G11"):
        if family == "reprap":
            return ("ram_write", None, None) if token == "G10" else ("live_tune", None, None)
        return ("motion", None, None)
    if token in ("G29", "G30", "G32", "M48", "M212"):
        return ("probe_level", None, None)
    if token in ("G38.2", "G38.3", "G38.4", "G38.5") and family == "reprap":
        return ("probe_level", None, None)
    if token in ("M104", "M109", "M140", "M190", "M141", "M191"):
        return ("heat", None, None)
    if token == "M568" and family == "reprap":
        return ("heat", None, None)
    if token in ("M105", "M114", "M115", "M119", "M27", "M31", "M504"):
        return ("read", None, None)
    if token == "M122" and family == "reprap":
        return ("read", None, None)
    if token == "M409" and family == "reprap":
        return ("read", None, None)
    if token in ("M106", "M107", "M117", "M118", "M73", "M300", "M400"):
        return ("live_tune", None, None)
    if token == "M120" and family == "reprap":
        return ("live_tune", None, None)
    if token in ("M0", "M1", "M21", "M22", "M23", "M24", "M25", "M524", "M30", "M32", "M928",
                 "M75", "M76", "M77", "M78"):
        if family == "klipper" and token not in ("M23", "M24"):
            return ("unknown", None, None)
        return ("sd_file", None, None)
    if token == "M124" and family == "reprap":
        return ("sd_file", None, None)
    if token == "M26" and family == "reprap":
        return ("sd_file", None, None)
    if token == "M29":
        return ("sd_file", None, None)
    if token in ("M997", "M999"):
        return ("firmware_restart", None, None)
    if token in ("M553", "M554", "M556", "M557", "M577", "M578") and family == "reprap":
        return ("firmware_restart", None, None)
    if token in ("G90", "G91", "M82", "M83", "M42", "M80", "M81", "M110"):
        if token == "M42" and not p:
            return ("read", None, None)
        return ("ram_write", None, None)
    if token[1:].isdigit() and token[0] == "M" and 201 <= int(token[1:]) <= 209:
        return ("ram_write", None, None) if p else ("read", None, None)
    if token == "M570" and family == "reprap":
        return ("ram_write", None, None)
    if token in ("M574", "M558", "M950", "M308", "M569", "M569.9", "M555"):
        lvl = "confirm" if family == "reprap" else None
        rsn = "safety.emulation_change" if token == "M555" else None
        return ("ram_write", lvl, rsn)
    if token in ("M563", "M564", "M565") and family == "reprap":
        return ("ram_write", None, None)
    if token == "M98" and family == "reprap":
        return ("unknown", None, None)
    if token.startswith("T") and token[1:].replace(".", "", 1).isdigit() and family in ("reprap", "klipper"):
        return ("motion", None, None)
    return ("unknown", None, None)


_PARAM_SENSITIVE = {"M211", "M420", "M851", "M220", "M221", "M355", "M301", "M304", "M900",
                    "M111", "G31", "G92", "M206", "M290", "M26"}


def _strip_comment(line, family):
    out = []
    inq = False
    i = 0
    track_quotes = family != "marlin"
    while i < len(line):
        c = line[i]
        if track_quotes and c == '"':
            inq = not inq
            out.append(c)
            i += 1
            continue
        if not inq and c == ";":
            break
        if family == "reprap" and not inq and c == "(" and (i == 0 or line[i - 1] in " \t"):
            j = line.find(")", i + 1)
            if j == -1:
                out.append(line[i:])
                break
            out.append(" ")
            i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out), inq


def _bad_char(line):
    return any((ord(c) < 0x20 and c != "\t") or ord(c) > 0x7E for c in line)


def _peek_token(line):
    m = _GM_RE.match(line)
    if m and line and line[0].upper() in "GMT":
        return m.group(1).upper() + str(int(m.group(2))) + (m.group(3) or "")
    w = _WORD_RE.match(line)
    return w.group(1).upper() if w else ""


_NUM_RE = r"[+-]?(\d+(\.\d*)?|\.\d+)"


def _parse_gm_params(rest, family="marlin"):
    """Return (params, missing, junk, repeat, quote_bad, bad_number). A repeated
    letter is junk; an empty quoted value counts as valueless; anything glued
    after a closing quote is quote_bad (reprap rule, item B-2). Values glued
    to a letter must match the strict number grammar (reprap: colon lists);
    exponent/hex/nan/inf/two-dot/{...} values set bad_number (Follow-up 2)."""
    params = {}
    missing = False
    junk = False
    repeat = False
    quote_bad = False
    bad_number = False
    seen = set()
    num_re = re.compile(_NUM_RE)
    colon_re = re.compile(_NUM_RE + "(:" + _NUM_RE + ")*")
    for tok in rest.split():
        low = tok.lower()
        if "/" in tok or low.endswith((".g", ".gcode", ".txt")):
            params.setdefault("_FILE", tok)
            continue
        i = 0
        while i < len(tok):
            c = tok[i]
            if c == "{":
                bad_number = True
                j = tok.find("}", i + 1)
                i = len(tok) if j == -1 else j + 1
                continue
            if not c.isalpha():
                junk = True
                break
            letter = c.upper()
            if letter in seen:
                repeat = True
            seen.add(letter)
            i += 1
            if i < len(tok) and tok[i] == '"':
                j = tok.find('"', i + 1)
                if j == -1:
                    junk = True
                    params[letter] = tok[i + 1:] or None
                    i = len(tok)
                else:
                    inner = tok[i + 1:j]
                    params[letter] = inner if inner != "" else None
                    if params[letter] is None:
                        missing = True
                    i = j + 1
                    if i < len(tok):
                        quote_bad = True
                continue
            if i < len(tok) and tok[i] == "{":
                bad_number = True
                j = tok.find("}", i + 1)
                j = len(tok) if j == -1 else j + 1
                params[letter] = tok[i:j]
                i = j
                continue
            start = i
            while i < len(tok) and (tok[i].isdigit() or tok[i] in ".-+"
                                    or (family == "reprap" and tok[i] == ":")):
                i += 1
            val = tok[start:i]
            if i < len(tok) and tok[i] == ":":  # colon list off reprap
                bad_number = True
                while i < len(tok) and (tok[i].isdigit() or tok[i] in ".-+:"):
                    i += 1
                params[letter] = tok[start:i]
                continue
            if i < len(tok) and tok[i].isalpha():
                nxt = tok[i]
                is_hex0 = val.lstrip("+-") not in ("",) and set(val.lstrip("+-")) == {"0"}
                if val == "" or nxt in "eE" or (nxt in "xX" and is_hex0):
                    bad_number = True
                    j = i
                    while j < len(tok) and (tok[j].isalnum() or tok[j] in "+-"):
                        j += 1
                    params[letter] = tok[start:j] or None
                    if params[letter] is None:
                        missing = True
                    i = j
                    continue
            if val in ("", "-", "+", "."):
                params[letter] = None
                missing = True
            else:
                ok = colon_re.fullmatch(val) if family == "reprap" else num_re.fullmatch(val)
                if not ok:
                    bad_number = True
                params[letter] = val
    return params, missing, junk, repeat, quote_bad, bad_number


def _split_outside_quotes(text):
    tokens = []
    cur = []
    inq = False
    for c in text:
        if c == '"':
            inq = not inq
            cur.append(c)
        elif c in " \t" and not inq:
            if cur:
                tokens.append("".join(cur))
                cur = []
        else:
            cur.append(c)
    if cur:
        tokens.append("".join(cur))
    return tokens


def _refuse_always_in_line(line):
    """First refuse-always bare-word token after the main command, or None.
    Returns (klass, reason). Quoted tokens are not bare words. Runs before the
    checksum check so a trailing '*' cannot mask it (B-9/B-1)."""
    toks = _split_outside_quotes(line)
    if toks and re.fullmatch(r"[Nn]\d+", toks[0]):
        toks = toks[1:]
    for tok in toks[1:]:
        if tok.startswith('"'):
            continue
        up = tok.upper()
        if re.match(r"RUN_SHELL_COMMAND([^A-Z0-9_]|$)", up):
            return ("shell_command", SHELL_REFUSED)
        m = re.match(r"M(\d+)(?=\D|$)", up)
        if m:
            if int(m.group(1)) == 587:
                return ("credentials_refused", CREDENTIALS_REFUSED)
            if int(m.group(1)) == 28:
                return ("sd_file", CARD_WRITE_STREAM)
    return None


def _parse_word_params(rest):
    params = {}
    junk = False
    for tok in rest.split():
        if "=" in tok:
            key, _, val = tok.partition("=")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                junk = True
            params[key.upper()] = val.strip('"') if val != "" else None
        else:
            junk = True
    return params, junk


def _find_second(line, token, rest_off, family):
    """Return split index in line for a second command, or None. Quoted text is ignored."""
    scan = re.sub(r'"[^"]*"', lambda m: '"' + " " * (len(m.group(0)) - 2) + '"', line)
    rest = scan[rest_off:]
    for m in re.finditer(r"\S+", rest):
        tok = m.group(0)
        start = rest_off + m.start()
        if re.match(r"^[GMTgmt]\d", tok):
            return start
        glue = re.search(r"(?<=\d)[GMTgmt]\d", tok[1:]) or re.search(r"(?<=\d)[A-Za-z_]{3,}", tok[1:])
        if glue:
            return start + 1 + glue.start()
        # bare extended words only: underscore words or long pure-alpha words.
        # Param-like tokens (X1e3, S0x10, Znan) never split here; the strict
        # number parser refuses them as unparsed instead (Follow-up 2).
        if "=" not in tok and (("_" in tok and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", tok))
                                or (tok.isalpha() and len(tok) >= 5)):
            return start
    return None


def _classify_one(line, family, eff_state, caps, stale, locked):
    flags = set()
    line = line.strip()
    if not line:
        return _verdict("allow", "read", OK)
    if _bad_char(line):
        return _verdict("refuse", "unknown", NON_ASCII)
    clean, unbalanced = _strip_comment(line, family)
    clean = clean.strip()
    if not clean:
        return _verdict("allow", "read", OK)
    if unbalanced and family == "reprap":
        return _verdict("refuse", "unknown", "safety.unbalanced_quote")
    line = clean
    # --- refuse-always bare words anywhere after the main command, before the
    # checksum check, so a trailing '*' cannot mask them (B-9/B-1)
    hit = _refuse_always_in_line(line)
    if hit is not None:
        return _verdict("refuse", hit[0], hit[1], flags=flags)
    # --- checksum (only one trailing validated *digits, never on text commands)
    peek = _peek_token(re.sub(r"^[Nn]\s*\d+\s*", "", line)) if _LEAD_N_RE.match(line) else _peek_token(line)
    star_in_braces = False
    _depth = 0
    for _ch in line:
        if _ch == "{":
            _depth += 1
        elif _ch == "}":
            _depth = max(0, _depth - 1)
        elif _ch == "*" and _depth > 0:
            star_in_braces = True
    if star_in_braces and (peek in _TEXT_GM or peek == "RESPOND"):
        # X13: any '*' on a text command refuses as checksum, braces included
        tklass = _token_class(peek, family, {}, caps)[0] if peek else "unknown"
        return _verdict("refuse", tklass, CHECKSUM_MISMATCH, flags=flags)
    if "*" in line and not star_in_braces:  # '{...}': refused later as unparsed (FU3)
        tklass = _token_class(peek, family, {}, caps)[0] if peek else "unknown"
        shape_ok = (line.count("*") == 1 and re.search(r"\*\d+$", line)
                    and not re.search(r"\s\*", line) and peek not in _TEXT_GM and peek != "RESPOND")
        if not shape_ok:
            return _verdict("refuse", tklass, CHECKSUM_MISMATCH, flags=flags)
        pre, _, digits = line.rpartition("*")
        xorsum = 0
        for ch in pre:
            xorsum ^= ord(ch)
        if xorsum != int(digits):
            return _verdict("refuse", tklass, CHECKSUM_MISMATCH, flags=flags)
        line = pre.rstrip()
        flags.add("had_checksum")
    # --- leading line number: refuse, suggest the stripped line
    lead_n = bool(_LEAD_N_RE.match(line))
    if lead_n:
        line = re.sub(r"^[Nn]\s*\d+\s*", "", line)
        if not line:
            return _verdict("refuse", "unknown", LINE_NUMBER)
    if _SPACED_RE.match(line):
        return _verdict("refuse", "unknown", UNPARSED_PARAM, flags=flags)
    if line.startswith("{%") or line.startswith("{#"):
        reason = UNKNOWN_COMMAND_IDLE if eff_state == "idle" else UNKNOWN_COMMAND_PRINTING
        return _verdict("refuse", "unknown", reason, flags=flags)
    # --- token parse
    gm = _GM_RE.match(line) if line[0].upper() in "GMT" else None
    if gm:
        token = gm.group(1).upper() + str(int(gm.group(2))) + (gm.group(3) or "")
        rest = gm.group(4)
        rest_off = gm.start(4)
        is_gm = True
    else:
        wm = _WORD_RE.match(line)
        if not wm:
            return _verdict("refuse", "unknown", UNPARSED_PARAM, flags=flags)
        token = wm.group(1).upper()
        rest = wm.group(2)
        rest_off = wm.start(2)
        is_gm = False
    # --- refuse-always canonical tokens first (before glued/macro handling)
    if token == "RUN_SHELL_COMMAND":
        return _verdict("refuse", "shell_command", SHELL_REFUSED, flags=flags)
    if token == "M587":
        return _verdict("refuse", "credentials_refused", CREDENTIALS_REFUSED, flags=flags)
    if token == "M28":
        return _verdict("refuse", "sd_file", CARD_WRITE_STREAM, flags=flags)
    glued = bool(rest) and not rest[0].isspace()
    exact_emergency = (token == "M112" or (token == "EMERGENCY_STOP" and family == "klipper")) \
        and not rest.strip()
    # --- macro shadowing (except the exact emergency line); deferred so the
    # locked/stale and leading-N checks can still refuse stricter (A-F5)
    shadow = False
    if family == "klipper" and caps.klipper_macros:
        shadow = token.upper() in {c.upper() for c in caps.klipper_macros}
    if family == "reprap" and caps.rrf_macros:
        shadow = shadow or token.upper() in {c.upper() for c in caps.rrf_macros}
    if glued:
        gtoken = _peek_token(rest)
        gklass = _token_class(gtoken, family, {}, caps)[0] if gtoken else "unknown"
        if gklass == "read":
            gklass = "unknown"
        return _verdict("refuse", gklass, UNPARSED_PARAM,
                        flags=flags, params=(("command", token),))
    is_text = token in _TEXT_GM
    if token == "RESPOND" and family == "klipper":
        for tok in _split_outside_quotes(rest):
            _key, _sep, _val = tok.partition("=")
            _quoted_ok = '"' not in _val or (_val.startswith('"') and _val.endswith('"') and len(_val) >= 2)
            if _sep and _key.upper() in ("MSG", "TYPE", "PREFIX") and _quoted_ok:
                continue
            if tok.upper().startswith("RUN_SHELL_COMMAND"):
                return _verdict("refuse", "shell_command", SECOND_COMMAND, flags=flags)
            gtok = _peek_token(tok)
            tklass = _token_class(gtok, family, {}, caps)[0] if gtok else "unknown"
            return _verdict("refuse", tklass if tklass != "read" else "unknown",
                            SECOND_COMMAND, flags=flags)
    # --- second command in one line (before parameter parsing)
    if not is_text:
        split_at = _find_second(line, token, rest_off, family)
        if split_at is not None and split_at > rest_off:
            part_a = line[:split_at].strip()
            part_b = line[split_at:].strip()
            va = _classify_one(part_a, family, eff_state, caps, stale, locked)
            vb = _classify_one(part_b, family, eff_state, caps, stale, locked)
            parts = [va, vb]
            for v in parts:
                if v.reason_key == CARD_WRITE_STREAM:
                    return _verdict("refuse", "sd_file", CARD_WRITE_STREAM, flags=flags)
            allflags = set(flags) | va.flags | vb.flags
            worst = max(parts, key=lambda v: _LEVELS[v.level])
            _prio = ["sd_file", "motion", "probe_level", "firmware_restart", "persistent_write",
                     "heat", "ram_write", "live_tune", "read", "unknown", "emergency"]
            kpart = max(parts, key=lambda v: -_prio.index(v.klass) if v.klass in _prio else 0)
            if lead_n:
                suggested = va.normalised_lines + vb.normalised_lines
                return _verdict("refuse", kpart.klass, LINE_NUMBER, suggested=suggested, flags=allflags)
            if eff_state != "idle":
                return _verdict("refuse", kpart.klass, SECOND_COMMAND, flags=allflags)
            lvl = "confirm" if _LEVELS[worst.level] < _LEVELS["confirm"] else worst.level
            normalised = va.normalised_lines + vb.normalised_lines
            return _verdict(lvl, kpart.klass, worst.reason_key if worst.level == lvl else SECOND_COMMAND,
                            normalised if lvl != "refuse" else (), flags=allflags)
    # --- parameters (text commands take free text)
    repeat = False
    quote_bad = False
    bad_number = False
    if is_text:
        params, missing, junk = {}, False, False
    elif is_gm:
        params, missing, junk, repeat, quote_bad, bad_number = _parse_gm_params(rest, family)
    elif token == "RESPOND":
        params, _junk = _parse_word_params(rest)
        junk = False  # token shape already validated above (quoted values may hold spaces)
        missing = any(v is None for v in params.values())
    else:
        params, junk = _parse_word_params(rest)
        missing = any(v is None for v in params.values())
    if missing:
        flags.add("missing_value")
    # normalised candidate (canonical token + rest as typed, stripped)
    candidate = token + (" " + rest.strip() if rest.strip() else "")
    if caps.expect_extra_ok:
        flags.add("expect_extra_ok")
    if token in _LONG_RUNNING:
        flags.add("long_running")
    # --- class + level
    klass, override, special_reason = _token_class(token, family, params, caps)
    reason = special_reason
    if shadow and not exact_emergency:
        klass, override, reason = "unknown", None, MACRO_SHADOWED
    if repeat or bad_number or star_in_braces or (quote_bad and family == "reprap"):
        return _verdict("refuse", klass, UNPARSED_PARAM, flags=flags)
    if is_gm and family in ("marlin", "klipper") and '"' in line:
        return _verdict("refuse", klass, UNPARSED_PARAM, flags=flags)
    # capital-N trap on Marlin 1.x (True or unknown/None), scanned on the normalised line
    if family == "marlin" and caps.marlin_1x_line_number is not False and "N" in candidate \
            and not (token == "EMERGENCY_STOP" and family != "klipper"):
        suggested = ()
        if token in _TEXT_GM:
            off = candidate.find(" ")
            if off != -1:
                head, text = candidate[:off], candidate[off:]
                parts = re.split(r"([ \t\-]+)", text)
                parts = [seg.lower() if "N" in seg else seg for seg in parts]
                suggested = (head + "".join(parts),)
        return _verdict("refuse", klass, CAPITAL_N_1X, suggested=suggested, flags=flags,
                        params=(("line", candidate),))
    if lead_n:
        suggested = (candidate,)
        return _verdict("refuse", klass, LINE_NUMBER, suggested=suggested, flags=flags)
    if token == "M20" and family in ("marlin", "reprap"):
        if junk:
            return _verdict("refuse", "unknown", UNPARSED_PARAM, flags=flags)
        if not params:
            if eff_state in ("printing", "paused"):
                return _verdict("refuse", "sd_file", SD_LIST_PRINTING, flags=flags)
            if eff_state == "idle":
                return _verdict("allow", "read", OK, normalised=(candidate,), flags=flags)
    level = _raise(_matrix(klass, eff_state), override) if override else _matrix(klass, eff_state)
    if eff_state == "stopped" and token == "M999" and family == "marlin" and not params and not junk:
        level, reason = "warn", "safety.m999_restart"
    if token == "G28" and eff_state == "idle":
        level, reason = "warn", "safety.homing_disables_leveling"
    if token == "G29" and family == "marlin" and eff_state == "idle":
        if "S" in params:
            level = "confirm"
        else:
            level, reason = "warn", "safety.g29_stores_settings"
    # Where Klipper's SAVE_CONFIG and restarts may run (idle, halted), the confirmation says what they do: both
    # restart Klipper, which would end a print (a macro of the same name keeps its own reason)
    if family == "klipper" and eff_state in ("idle", "halted") and not (shadow and not exact_emergency):
        if token == "SAVE_CONFIG":
            reason = "safety.klipper_save_config"
        elif token in ("FIRMWARE_RESTART", "RESTART"):
            reason = "safety.klipper_restart"
    if token in ("M280", "M401", "M402", "M410") and eff_state == "idle":
        level = "warn"
    if token in ("M30", "M928") and eff_state == "idle":
        level = "confirm"
    if token in ("TESTZ", "ACCEPT", "ABORT") and eff_state in ("printing", "paused"):
        level = "refuse"
    if token == "M37" and family == "reprap":
        if eff_state in ("printing", "paused"):
            level = "refuse"
        elif eff_state == "idle":
            level = "warn"
    if token == "M501" and family == "marlin":
        reason = (M501_NO_STORED if caps.has_stored_settings is False
                  else M501_UNKNOWN if caps.has_stored_settings is None else "safety.m501_loads_stored")
    if token == "M501" and family == "reprap":
        reason = "safety.rrf_m501_file"
    if token == "M999" and family == "marlin":
        flags.add("expect_extra_ok")
        if eff_state == "halted":
            reason = "safety.m999_restart"
    if token in ("M108", "M876") and eff_state in ("printing", "paused"):
        level, reason = "allow", CONTINUES_WAITING_JOB
        flags.add("continues_waiting_job")
    if klass == "emergency":
        if rest.strip() or junk:
            return _verdict("refuse", klass, UNPARSED_PARAM, flags=flags)
        level = "allow"
        if caps.emergency_parser:
            reason = "safety.emergency_parser_ok"
        elif family == "marlin":
            reason = EMERGENCY_NO_PARSER
        else:  # Klipper/RRF stop is not parser-based; the outcome stays unconfirmed
            reason = EMERGENCY_UNCONFIRMED
    if klass == "unknown":
        known_to_fw = bool(family == "klipper" and caps.klipper_commands
                           and token in {c.upper() for c in caps.klipper_commands})
        is_macro_file = known_to_fw or (token == "M98" and family == "reprap")
        if reason is None and eff_state == "idle" and token == "M98" and family == "reprap":
            path = str(params.get("_FILE") or params.get("P") or "").strip('"')
            path = path[1:].strip('"') if path[:1].upper() == "P" else path
            segs = path.replace("\\", "/").lower().strip('"').split("/")
            base = segs[-1] if segs else ""
            stem = base[:-2] if base.endswith(".g") else base
            if "sys" in segs:
                reason = "safety.system_file"
            elif caps.rrf_macros and stem in {c.lower() for c in caps.rrf_macros}:
                reason = "safety.macro_file"
            else:
                reason = "safety.macro_file" if is_macro_file else UNKNOWN_COMMAND_IDLE
        elif eff_state == "idle":
            if reason is None:
                reason = "safety.macro_file" if known_to_fw else UNKNOWN_COMMAND_IDLE
            if token == "M98" and reason == UNKNOWN_COMMAND_IDLE:
                reason = "safety.macro_file"
        elif reason is None:
            reason = UNKNOWN_COMMAND_PRINTING
    # unparsed-token upgrade (non-text lines)
    if junk and not is_text:
        if eff_state in ("printing", "paused", "halted", "stopped", "offline"):
            return _verdict("refuse", klass, UNPARSED_PARAM, flags=flags)
        level = _raise(level, "warn")
        reason = UNPARSED_PARAM
    # valueless-parameter upgrade: presence of the letter triggered the write class
    sensitive = token in _PARAM_SENSITIVE or (token[1:].isdigit() and token[0] == "M" and 201 <= int(token[1:]) <= 209)
    if missing and sensitive and klass != "read":
        if eff_state in ("printing", "paused"):
            return _verdict("refuse", klass, VALUELESS_WRITE, flags=flags)
        if eff_state == "idle" and level == "allow":
            level, reason = "warn", VALUELESS_WRITE
    # locked / stale inputs
    if klass != "emergency":
        if locked and (token in ("M108", "M876") or klass not in ("read", "live_tune")):
            return _verdict("refuse", klass, LOCKED_OR_STALE, flags=flags)
        if stale and klass in ("heat", "ram_write", "persistent_write", "motion", "probe_level",
                               "sd_file", "firmware_restart", "unknown"):
            return _verdict("refuse", klass, LOCKED_OR_STALE, flags=flags)
    if eff_state == "offline" and klass != "emergency":
        return _verdict("refuse", klass, OFFLINE, flags=flags)
    if reason is None:
        reason = OK if level == "allow" else _generic_reason(klass, eff_state)
    params_out = (("command", token),) if klass == "unknown" else ()
    return _verdict(level, klass, reason, normalised=(candidate,) if level != "refuse" else (),
                    flags=flags, params=params_out)


def classify(blob, family, state, caps, *, stale=False, locked=False):
    """Classify a blob (str or iterable of lines). Strictest part wins."""
    if family not in FAMILIES:
        return _verdict("refuse", "unknown", UNKNOWN_FAMILY)
    eff_state = state if state in ("printing", "paused", "idle", "halted", "stopped", "offline") else "printing"
    if isinstance(blob, str):
        raw_lines = re.split(r"\r\n|\r|\n", blob)
        total_chars = len(blob)
    else:
        raw_lines = [str(item) for item in blob]
        total_chars = sum(len(item) for item in raw_lines)
    if len(raw_lines) > 200 or total_chars > MAX_BLOB_CHARS:
        return _verdict("refuse", "unknown", "safety.paste_too_large", flags={"paste"})
    for raw in raw_lines:
        if len(raw) > caps.max_line_length:
            return _verdict("refuse", "unknown", LINE_TOO_LONG)
    parts = []
    for raw in raw_lines:
        clean, _unbalanced = _strip_comment(raw.strip(), family) if not _bad_char(raw) else (raw, False)
        if not clean.strip():
            continue
        parts.append(_classify_one(raw, family, eff_state, caps, stale, locked))
    if not parts:
        return _verdict("allow", "read", OK)
    flags = set()
    for v in parts:
        flags |= v.flags
    if len(parts) > 1:
        flags.add("paste")
    priority = ["shell_command", "credentials_refused", "sd_file", "motion", "probe_level",
                "firmware_restart", "persistent_write", "heat", "ram_write", "live_tune", "read",
                "unknown", "emergency"]
    def rank(v):
        return (_LEVELS[v.level], -priority.index(v.klass) if v.klass in priority else 0)
    worst = max(parts, key=rank)
    # card-write stream anywhere in the blob refuses the whole blob
    for v in parts:
        if v.reason_key == CARD_WRITE_STREAM:
            return _verdict("refuse", "sd_file", CARD_WRITE_STREAM, flags=flags)
    if len(parts) > 1 and eff_state in ("printing", "paused"):
        if any(v.reason_key in (SHELL_REFUSED, CREDENTIALS_REFUSED) for v in parts):
            return _verdict(worst.level, worst.klass, worst.reason_key, flags=flags, params=worst.reason_params)
        return _verdict("refuse", worst.klass, PASTE_PRINTING, flags=flags)
    if worst.level == "refuse":
        suggested = tuple(s for v in parts for s in v.suggested_lines)
        return _verdict("refuse", worst.klass, worst.reason_key, suggested=suggested,
                        flags=flags, params=worst.reason_params)
    normalised = tuple(s for v in parts for s in v.normalised_lines)
    return _verdict(worst.level, worst.klass, worst.reason_key, normalised=normalised,
                    flags=flags, params=worst.reason_params)


def classify_line(line, family, state, caps, *, stale=False, locked=False):
    """Classify one line (delegates to classify; multi-line input gets blob rules)."""
    return classify(line, family, state, caps, stale=stale, locked=locked)
