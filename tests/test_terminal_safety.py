"""Tests for the pure G-code safety classifier (PLAN step 1).

Table: all 117 SPEC-safety section 8 cases with the ADR/S2/Q1/Q2 fixes
(#27 valueless param, #77 leading N, #104/#111/#113 printing refusals),
plus the pure-classifier X1-X41 cases enumerated in PLAN.md.
"""

import pytest

from ampi.extensions.terminal.safety import (
    REASON_KEYS, Caps, classify, classify_line, family_of, terminal_state,
)


def caps(**kw):
    return Caps(**kw)


def xor_checksum(text):
    value = 0
    for ch in text:
        value ^= ord(ch)
    return value


# (blob, family, state, caps_kwargs, level, klass, reason_key|None)
CASES = [
    ("M105", "marlin", "printing", {}, "allow", "read", None),  # 1
    ("m114", "marlin", "printing", {}, "allow", "read", None),  # 2
    ("  M119 ", "marlin", "printing", {}, "allow", "read", None),  # 3
    ("M105 ; temps", "marlin", "printing", {}, "allow", "read", None),  # 4
    ("G28", "marlin", "printing", {}, "refuse", "motion", None),  # 5
    ("G28 X", "marlin", "idle", {}, "warn", "motion", "safety.homing_disables_leveling"),  # 6
    ("G1 X10", "marlin", "idle", {}, "allow", "motion", None),  # 7
    ("G1 X10", "marlin", "paused", {}, "refuse", "motion", None),  # 8
    ("G29", "marlin", "idle", {}, "warn", "probe_level", "safety.g29_stores_settings"),  # 9
    ("G29 S2", "marlin", "idle", {}, "confirm", "probe_level", None),  # 10
    ("M48 P4", "klipper", "printing", {}, "refuse", "probe_level", None),  # 11
    ("M500", "marlin", "printing", {}, "refuse", "persistent_write", None),  # 12
    ("M500", "marlin", "idle", {}, "confirm", "persistent_write", None),  # 13
    ("M501", "marlin", "idle", {"has_stored_settings": False}, "confirm", "persistent_write",
     "safety.m501_no_stored_settings"),  # 14
    ("M501", "marlin", "idle", {"has_stored_settings": True}, "confirm", "persistent_write",
     "safety.m501_loads_stored"),  # 15
    ("M502", "marlin", "halted", {}, "confirm", "persistent_write", None),  # 16
    ("M503", "marlin", "printing", {}, "allow", "read", None),  # 17
    ("M503 C", "marlin", "printing", {}, "refuse", "sd_file", None),  # 18
    ("M211", "marlin", "printing", {}, "allow", "read", None),  # 19
    ("M211 S0", "marlin", "printing", {}, "refuse", "ram_write", None),  # 20
    ("M211 S0", "marlin", "idle", {}, "warn", "ram_write", None),  # 21
    ("M851", "marlin", "printing", {}, "allow", "read", None),  # 22
    ("M851 Z-1.2", "marlin", "printing", {}, "refuse", "ram_write", None),  # 23
    ("M420", "marlin", "printing", {}, "allow", "read", None),  # 24
    ("M420 S1 Z0.1", "marlin", "printing", {}, "refuse", "ram_write", None),  # 25
    ("M220 S100", "marlin", "printing", {}, "allow", "live_tune", None),  # 26
    ("M220 S", "marlin", "printing", {}, "refuse", "live_tune", "safety.valueless_write"),  # 27 S2 fix
    ("M221 S95", "klipper", "printing", {}, "allow", "live_tune", None),  # 28
    ("M106 P2 S128", "marlin", "printing", {}, "allow", "live_tune", None),  # 29
    ("M107", "reprap", "printing", {}, "allow", "live_tune", None),  # 30
    ("M104 S200", "marlin", "printing", {}, "refuse", "heat", None),  # 31
    ("M104 S200", "marlin", "idle", {}, "warn", "heat", None),  # 32
    ("M109 S200", "reprap", "paused", {}, "refuse", "heat", None),  # 33
    ("M303 S240", "marlin", "printing", {}, "refuse", "heat", None),  # 34
    ("M303 S240 U1", "marlin", "idle", {}, "confirm", "heat", None),  # 35
    ("M112", "marlin", "printing", {}, "allow", "emergency", "safety.emergency_no_parser"),  # 36
    ("M112", "marlin", "idle", {"emergency_parser": True}, "allow", "emergency", None),  # 37
    ("M112", "klipper", "printing", {}, "allow", "emergency", None),  # 38
    ("FIRMWARE_RESTART", "klipper", "printing", {}, "refuse", "firmware_restart", None),  # 39
    ("FIRMWARE_RESTART", "klipper", "halted", {}, "warn", "firmware_restart", None),  # 40
    ("SAVE_CONFIG", "klipper", "idle", {}, "confirm", "persistent_write", None),  # 41
    ("SAVE_CONFIG", "klipper", "paused", {}, "refuse", "persistent_write", None),  # 42
    ("BED_MESH_CALIBRATE PROFILE=default", "klipper", "idle", {}, "confirm", "probe_level", None),  # 43
    ("PROBE", "klipper", "idle", {}, "warn", "probe_level", None),  # 44
    ("QUERY_PROBE", "klipper", "printing", {}, "allow", "read", None),  # 45
    ("QUERY_ENDSTOPS", "klipper", "printing", {}, "allow", "read", None),  # 46
    ("GET_POSITION", "klipper", "printing", {}, "allow", "read", None),  # 47
    ("TURN_OFF_HEATERS", "klipper", "printing", {}, "allow", "live_tune", None),  # 48
    ("SET_HEATER_TEMPERATURE HEATER=extruder TARGET=0", "klipper", "printing", {}, "refuse", "heat", None),  # 49
    ("PID_CALIBRATE HEATER=extruder TARGET=240", "klipper", "idle", {}, "warn", "heat", None),  # 50
    ("MY_PRIME_MACRO", "klipper", "printing", {"klipper_commands": frozenset({"MY_PRIME_MACRO"})},
     "refuse", "unknown", "safety.unknown_command_printing"),  # 51
    ("MY_PRIME_MACRO", "klipper", "idle", {"klipper_commands": frozenset({"MY_PRIME_MACRO"})},
     "confirm", "unknown", "safety.macro_file"),  # 52
    ("MY_PRIME_MACRO", "klipper", "printing", {}, "refuse", "unknown", None),  # 53 caps None default
    ("RUN_SHELL_COMMAND CMD=echo", "klipper", "idle", {}, "refuse", "shell_command",
     "safety.shell_refused"),  # 54 ADR klass
    ("SDCARD_PRINT_FILE FILENAME=test.gcode", "klipper", "printing", {}, "refuse", "sd_file", None),  # 55
    ('M98 P"macros/printstart.g"', "reprap", "printing", {"rrf_macros": frozenset({"printstart"})},
     "refuse", "unknown", None),  # 56
    ('M98 P"macros/printstart.g"', "reprap", "idle", {"rrf_macros": frozenset({"printstart"})},
     "confirm", "unknown", "safety.macro_file"),  # 57
    ('M98 P"sys/config.g"', "reprap", "idle", {}, "confirm", "unknown", "safety.system_file"),  # 58
    ("M501", "reprap", "idle", {}, "confirm", "persistent_write", "safety.rrf_m501_file"),  # 59
    ("M500", "reprap", "printing", {}, "refuse", "persistent_write", None),  # 60
    ("M502", "reprap", "idle", {}, "warn", "ram_write", None),  # 61
    ("M122", "reprap", "printing", {}, "allow", "read", None),  # 62
    ("M552", "reprap", "idle", {}, "allow", "read", None),  # 63
    ("M552 S0", "reprap", "printing", {}, "refuse", "firmware_restart", None),  # 64
    ("M552 S0", "reprap", "idle", {}, "confirm", "firmware_restart", None),  # 65
    ("M997 S1", "reprap", "idle", {}, "confirm", "firmware_restart", None),  # 66
    ("M999", "marlin", "halted", {}, "warn", "firmware_restart", "safety.m999_restart"),  # 67
    ("M999", "reprap", "idle", {}, "confirm", "firmware_restart", None),  # 68
    ("M37 S1", "reprap", "printing", {}, "refuse", "live_tune", "safety.simulation"),  # 69
    ("M37 S1", "reprap", "idle", {}, "warn", "live_tune", "safety.simulation"),  # 70
    ("T1", "reprap", "printing", {}, "refuse", "motion", None),  # 71
    ("T0", "reprap", "idle", {}, "allow", "motion", None),  # 72
    ("G028", "marlin", "printing", {}, "refuse", "motion", None),  # 73
    ("M0500", "marlin", "idle", {}, "confirm", "persistent_write", None),  # 74
    ("G1.1 X10", "marlin", "idle", {}, "confirm", "unknown", None),  # 75
    ("G38.2 X10", "reprap", "idle", {}, "warn", "probe_level", None),  # 76
    (f"N42 M105*{xor_checksum('N42 M105')}", "marlin", "printing", {}, "refuse", "read",
     "safety.line_number"),  # 77 ADR: leading N refuses (overrides SPEC allow)
    (f"N42 M105*{xor_checksum('N42 M105') + 1}", "marlin", "printing", {}, "refuse", "read",
     "safety.checksum_mismatch"),  # 78
    ("M118 hello ; note", "marlin", "printing", {}, "allow", "live_tune", None),  # 79
    ("M118 AMPI-NODE-1", "marlin", "printing", {"marlin_1x_line_number": True}, "refuse", "live_tune",
     "safety.capital_n_1x"),  # 80
    ("M118 AMPI-NODE-1", "marlin", "printing", {"marlin_1x_line_number": False}, "allow", "live_tune", None),  # 81
    ("N7 G28", "marlin", "idle", {"marlin_1x_line_number": True}, "refuse", "motion", "safety.line_number"),  # 82
    ("M104 S200 G28", "marlin", "idle", {}, "confirm", "motion", None),  # 83
    ("M118 G28", "marlin", "printing", {}, "allow", "live_tune", None),  # 84
    ("M105\nG28", "marlin", "printing", {}, "refuse", "motion", "safety.paste_printing"),  # 85
    ("M105\nM114", "marlin", "printing", {}, "refuse", "read", "safety.paste_printing"),  # 86
    ("M105\nM114", "marlin", "idle", {}, "allow", "read", None),  # 87
    ("M28\nG1 X1", "reprap", "idle", {}, "refuse", "sd_file", "safety.card_write_stream"),  # 88
    ("\u041c105", "marlin", "idle", {}, "refuse", "unknown", "safety.non_ascii"),  # 89 Cyrillic look-alike
    ("M104 S200 (heat)", "reprap", "idle", {}, "warn", "heat", None),  # 90
    ("M104 S200 (heat)", "marlin", "idle", {}, "warn", "heat", "safety.unparsed_param"),  # 91
    ('M98 P"a;b.g"', "reprap", "idle", {}, "confirm", "unknown", None),  # 92
    ('M98 P"unclosed', "reprap", "idle", {}, "refuse", "unknown", "safety.unbalanced_quote"),  # 93
    ("", "marlin", "printing", {}, "allow", "read", None),  # 94a
    ("; only a comment", "marlin", "printing", {}, "allow", "read", None),  # 94b
    ("G1 X10", "marlin", "offline", {}, "refuse", "motion", "safety.offline"),  # 95
    ("M105", "klipper", "offline", {}, "refuse", "read", "safety.offline"),  # 96
    ("M112", "marlin", "offline", {}, "allow", "emergency", None),  # 97
    ("G1 X10", "marlin", "no-such-state", {}, "refuse", "motion", None),  # 98 unknown state = printing
    ("M105", "unknownfamily", "idle", {}, "refuse", "unknown", "safety.unknown_family"),  # 99
    ("M290 Z-0.2", "marlin", "printing", {}, "allow", "live_tune", None),  # 100
    ("M290 X1", "marlin", "printing", {}, "refuse", "motion", None),  # 101
    ("M400", "marlin", "printing", {}, "allow", "live_tune", None),  # 102
    ("M24", "marlin", "paused", {}, "refuse", "sd_file", None),  # 103
    ("M20", "marlin", "printing", {}, "refuse", "sd_file", "safety.sd_list_printing"),  # 104 Q1 fix
    ("M30 file.g", "marlin", "idle", {}, "confirm", "sd_file", None),  # 105
    ("M355 S1", "marlin", "printing", {}, "allow", "live_tune", None),  # 106
    ("SET_GCODE_OFFSET Z=0.1 MOVE=1", "klipper", "idle", {}, "allow", "motion", None),  # 107
    ("SET_GCODE_OFFSET Z=0.1", "klipper", "printing", {}, "refuse", "ram_write", None),  # 108
    ("M78", "marlin", "printing", {}, "refuse", "sd_file", None),  # 109
    ('M587 S"x" P"y"', "reprap", "idle", {}, "refuse", "credentials_refused", "safety.credentials_refused"),  # 110
    ("G4 S5", "marlin", "printing", {}, "refuse", "motion", None),  # 111 Q1 fix
    ("M213", "marlin", "idle", {}, "confirm", "unknown", None),  # 112
    ("M116", "reprap", "printing", {}, "refuse", "heat", None),  # 113 Q1 fix
    ("G90", "marlin", "printing", {}, "refuse", "ram_write", None),  # 114
    ("M201 S500", "marlin", "idle", {}, "warn", "ram_write", None),  # 115
    ("M876", "marlin", "printing", {}, "allow", "live_tune", "safety.continues_waiting_job"),  # 116 Q2
    ("M589 S1", "reprap", "idle", {}, "confirm", "unknown", None),  # 117
]


@pytest.mark.parametrize("case", CASES, ids=[str(i) for i in range(1, len(CASES) + 1)])
def test_spec_cases(case):
    blob, family, state, kw, level, klass, reason = case
    verdict = classify(blob, family, state, caps(**kw))
    assert verdict.level == level, blob
    assert verdict.klass == klass, blob
    if reason is not None:
        assert verdict.reason_key == reason, blob
    if level == "refuse":
        assert verdict.normalised_lines == ()
    if level == "allow" and blob.strip() and not blob.lstrip().startswith(";"):
        assert verdict.normalised_lines != () or blob == ""


def test_case_count():
    assert len(CASES) == 118  # 117 numbered cases; #94 split into two entries


# --- X1-X41 pure-classifier cases (PLAN step 1 enumeration) ---

X_CASES = [
    # X1 valueless params trigger the write class, never allow/read while printing
    ("M211 S", "marlin", "printing", "refuse", "ram_write", "safety.valueless_write"),
    ("M420 S", "marlin", "printing", "refuse", "ram_write", "safety.valueless_write"),
    ("M851 Z", "marlin", "printing", "refuse", "ram_write", "safety.valueless_write"),
    ("M206 X", "marlin", "printing", "refuse", "ram_write", "safety.valueless_write"),
    ("M220 S", "marlin", "printing", "refuse", "live_tune", "safety.valueless_write"),
    # X2 glued params never allow
    ("M211S0", "marlin", "printing", "refuse", "unknown", "safety.unparsed_param"),
    ("M104S200", "marlin", "printing", "refuse", "unknown", "safety.unparsed_param"),
    # X3 lowercase second command
    ("m220 s110 g28", "marlin", "printing", "refuse", "motion", "safety.second_command"),
    # glued second command splits at the glue point, not the param token start
    ("M104 S200G28", "marlin", "printing", "refuse", "motion", "safety.second_command"),
    ("M104 S200G28", "marlin", "idle", "confirm", "motion", "safety.second_command"),
    # X4 bare extended second command, idle -> confirm (strictest part)
    ("M106 S255 SAVE_CONFIG", "klipper", "idle", "confirm", "persistent_write", None),
    # X5 glued extended word
    ("M105FIRMWARE_RESTART", "klipper", "printing", "refuse", "firmware_restart", "safety.unparsed_param"),
    # X6 case/tab variants of refuse-always/restart commands
    ("save_config", "klipper", "printing", "refuse", "persistent_write", None),
    ("\tSAVE_CONFIG ", "klipper", "printing", "refuse", "persistent_write", None),
    ("firmware_restart", "klipper", "printing", "refuse", "firmware_restart", None),
    # X7/X8/X9 refuse-always canonical forms
    ("run_shell_command CMD=echo x", "klipper", "idle", "refuse", "shell_command", "safety.shell_refused"),
    ('m587 S"x" P"y"', "reprap", "idle", "refuse", "credentials_refused", "safety.credentials_refused"),
    ('M587S"x"', "reprap", "idle", "refuse", "credentials_refused", "safety.credentials_refused"),
    ("\tM587 S1", "reprap", "idle", "refuse", "credentials_refused", "safety.credentials_refused"),
    # X11 lowercase line-number prefix (X10 covered by case 77 shape below)
    ("n42 g28", "marlin", "printing", "refuse", "motion", "safety.line_number"),
    # X12 invalid checksum shapes
    ("M105*", "marlin", "idle", "refuse", "read", "safety.checksum_mismatch"),
    ("M105*1*2", "marlin", "idle", "refuse", "read", "safety.checksum_mismatch"),
    ("M105 *12", "marlin", "idle", "refuse", "read", "safety.checksum_mismatch"),
    # X13 pinned refuse: checksum-like text on a text command
    ("M118 a*99", "marlin", "printing", "refuse", "live_tune", "safety.checksum_mismatch"),
    # X24 tool change canonical forms
    ("T0", "reprap", "printing", "refuse", "motion", None),
    ("T01", "reprap", "printing", "refuse", "motion", None),
    ("t1", "reprap", "printing", "refuse", "motion", None),
    ("G1X10", "marlin", "printing", "refuse", "unknown", "safety.unparsed_param"),
    # X25 RRF paren/quote second-command forms (bench-gated pin)
    ("M104 S200(G28)", "reprap", "printing", "refuse", "heat", "safety.unparsed_param"),
    ("M104 S200 (x) G28", "reprap", "printing", "refuse", "motion", "safety.second_command"),
    ("M98 P'a;b.g'", "reprap", "printing", "refuse", "unknown", None),
    ('M98 P"a.g" G28', "reprap", "printing", "refuse", "motion", "safety.second_command"),
    # X29 quoted text is not a command
    ('RESPOND MSG="G28 X0"', "klipper", "printing", "allow", "live_tune", None),
    # X30 MOVE=01 upgrades to motion
    ("SET_GCODE_OFFSET Z=0.1 MOVE=01", "klipper", "printing", "refuse", "motion", None),
    # X35 M20 with junk params refuses in every state
    ("M20 X", "marlin", "printing", "refuse", "unknown", "safety.unparsed_param"),
    ("M20 S1", "marlin", "printing", "refuse", "unknown", "safety.unparsed_param"),
    # X39 M99 is sd_file, never live_tune
    ("M99", "reprap", "printing", "refuse", "sd_file", None),
    ("M99", "reprap", "idle", "warn", "sd_file", None),
    # X40 semicolon comment hides nothing on either side
    ("G28;M105", "marlin", "printing", "refuse", "motion", None),
    ("M105;G28", "marlin", "printing", "allow", "read", None),
    # X41 spaced token never allowed
    ("G 28", "marlin", "printing", "refuse", "unknown", "safety.unparsed_param"),
    ("M 500", "marlin", "printing", "refuse", "unknown", "safety.unparsed_param"),
    # Q9 M290 bound
    ("M290 Z1", "marlin", "printing", "allow", "live_tune", None),
    ("M290 Z1.5", "marlin", "printing", "refuse", "motion", None),
    ("M290 Z-1", "marlin", "printing", "allow", "live_tune", None),
]


@pytest.mark.parametrize("blob,family,state,level,klass,reason", X_CASES)
def test_x_cases(blob, family, state, level, klass, reason):
    verdict = classify(blob, family, state, Caps(marlin_1x_line_number=False))
    assert verdict.level == level, blob
    assert verdict.klass == klass, blob
    if reason is not None:
        assert verdict.reason_key == reason, blob


def test_glued_second_command_idle_normalised_split():
    verdict = classify("M104 S200G28", "marlin", "idle", Caps())
    assert verdict.normalised_lines == ("M104 S200", "G28")
    verdict = classify("M106 S255SAVE_CONFIG", "klipper", "idle", Caps())
    assert (verdict.level, verdict.klass) == ("confirm", "persistent_write")
    assert verdict.normalised_lines == ("M106 S255", "SAVE_CONFIG")


def test_leading_line_number_refuses_across_second_command_split():
    verdict = classify("N7 M105 G28", "marlin", "idle", Caps())
    assert (verdict.level, verdict.klass, verdict.reason_key) == ("refuse", "motion", "safety.line_number")
    assert verdict.suggested_lines == ("M105", "G28")


def test_refuse_always_tokens_as_second_command():
    verdict = classify("M105 M587 S1", "reprap", "idle", Caps())
    assert (verdict.level, verdict.reason_key) == ("refuse", "safety.credentials_refused")
    verdict = classify("M105 RUN_SHELL_COMMAND CMD=x", "klipper", "idle", Caps())
    assert (verdict.level, verdict.reason_key) == ("refuse", "safety.shell_refused")


def test_emergency_reason_by_family():
    assert classify("M112", "marlin", "printing", Caps()).reason_key == "safety.emergency_no_parser"
    assert classify("M112", "klipper", "printing", Caps()).reason_key == "safety.emergency_unconfirmed"
    assert classify("M112", "reprap", "printing", Caps()).reason_key == "safety.emergency_unconfirmed"
    assert classify("M112", "klipper", "printing", Caps(emergency_parser=True)).reason_key == \
        "safety.emergency_parser_ok"


def test_paste_with_emergency_line_keeps_other_klass():
    verdict = classify("M105\nM112", "marlin", "printing", Caps())
    assert (verdict.level, verdict.klass, verdict.reason_key) == ("refuse", "read", "safety.paste_printing")


def test_x10_valid_checksum_with_line_number_refuses():
    line = f"N42G28*{xor_checksum('N42G28')}"
    verdict = classify(line, "marlin", "printing", Caps())
    assert (verdict.level, verdict.klass, verdict.reason_key) == ("refuse", "motion", "safety.line_number")
    assert verdict.normalised_lines == ()
    assert verdict.suggested_lines == ("G28",)


def test_x14_capital_n_unknown_caps_refuses():
    verdict = classify("M118 AMPI-NODE-1", "marlin", "printing", Caps(marlin_1x_line_number=None))
    assert (verdict.level, verdict.reason_key) == ("refuse", "safety.capital_n_1x")
    assert verdict.suggested_lines == ("M118 AMPI-node-1",)


def test_x15_capital_n_in_comment_only_allows():
    verdict = classify("M105 ; NOTE", "marlin", "printing", Caps(marlin_1x_line_number=True))
    assert (verdict.level, verdict.klass) == ("allow", "read")
    assert verdict.normalised_lines == ("M105",)


def test_x16_cr_only_and_blank_line_paste_printing_refuses():
    assert classify("M105\rG28", "marlin", "printing", Caps()).level == "refuse"
    verdict = classify("M105\n\nM114", "marlin", "printing", Caps())
    assert (verdict.level, verdict.reason_key) == ("refuse", "safety.paste_printing")


def test_x17_comment_only_second_line_ignored():
    verdict = classify("M105\n; comment only", "marlin", "printing", Caps())
    assert verdict.level == "allow"
    assert verdict.normalised_lines == ("M105",)


def test_x18_empty_and_comment_only_are_noops():
    for blob in ("; comment", "   ", "\t"):
        verdict = classify(blob, "marlin", "printing", Caps())
        assert (verdict.level, verdict.klass, verdict.normalised_lines) == ("allow", "read", ())


def test_x21_emergency_only_as_exact_single_line():
    caps1 = Caps()
    for blob in ("M112\nG28", "M105 M112", "M112 G28"):
        assert classify(blob, "marlin", "printing", caps1).level == "refuse" or \
            classify(blob, "marlin", "printing", caps1).klass != "emergency"
        assert classify(blob, "marlin", "printing", caps1).normalised_lines == ()
    exact = classify("M112", "marlin", "printing", caps1)
    assert (exact.level, exact.klass) == ("allow", "emergency")


def test_x23_m108_continuation_and_locked_refusal():
    for state in ("paused", "printing"):
        verdict = classify("M108", "marlin", state, Caps())
        assert (verdict.level, verdict.reason_key) == ("allow", "safety.continues_waiting_job")
        locked = classify("M108", "marlin", state, Caps(), locked=True)
        assert (locked.level, locked.reason_key) == ("refuse", "safety.locked_or_stale")


def test_x26_any_line_m28_refuses_blob():
    for blob in (" M28 f.g", ";c\nM28 f.g", "M105\nM28 f.g\nG1 X1", "M028 f.g"):
        verdict = classify(blob, "marlin", "idle", Caps())
        assert (verdict.level, verdict.reason_key) == ("refuse", "safety.card_write_stream"), blob


def test_x27_overlong_raw_line_refuses_before_classification():
    for blob in ("G1 X" + "1" * 300, "M118 " + "x" * 300):
        verdict = classify(blob, "marlin", "idle", Caps())
        assert (verdict.level, verdict.reason_key) == ("refuse", "safety.line_too_long")
        assert verdict.normalised_lines == ()


def test_x28_control_and_lookalike_chars_refuse():
    for blob in ("\x00M105", "M105\u200b", "M104 \u0421200"):
        verdict = classify(blob, "marlin", "printing", Caps())
        assert (verdict.level, verdict.reason_key) == ("refuse", "safety.non_ascii"), repr(blob)


def test_x31_stale_and_locked_inputs_refuse():
    assert classify("G28", "marlin", "idle", Caps(), stale=True).reason_key == "safety.locked_or_stale"
    assert classify("G28", "marlin", "idle", Caps(), locked=True).level == "refuse"
    assert classify("M105", "marlin", "idle", Caps(), locked=True).level == "allow"  # reads stay


def test_x34_klipper_macro_shadowing():
    verdict = classify("M106 S255", "klipper", "printing", Caps(klipper_macros=frozenset({"M106"})))
    assert (verdict.level, verdict.klass, verdict.reason_key) == ("refuse", "unknown", "safety.macro_shadowed")


@pytest.mark.parametrize("blob,state,level,klass", [
    ("BED_MESH_OUTPUT", "printing", "allow", "read"),
    ("BED_MESH_OUTPUT PGP=1", "paused", "allow", "read"),
    ("BED_MESH_MAP", "printing", "allow", "read"),
    ("QUAD_GANTRY_LEVEL", "idle", "warn", "probe_level"),
    ("QUAD_GANTRY_LEVEL RETRIES=5", "printing", "refuse", "probe_level"),
    ("Z_TILT_ADJUST", "idle", "warn", "probe_level"),
    ("SCREWS_TILT_CALCULATE", "paused", "refuse", "probe_level"),
    ("BED_MESH_CLEAR", "idle", "warn", "ram_write"),
    ("BED_MESH_CLEAR", "printing", "refuse", "ram_write"),
])
def test_klipper_mesh_reports_and_gantry_levelling_are_known(blob, state, level, klass):
    verdict = classify(blob, "klipper", state, Caps())
    assert (verdict.level, verdict.klass) == (level, klass)


@pytest.mark.parametrize("blob", ["QUAD_GANTRY_LEVEL", "Z_TILT_ADJUST", "SCREWS_TILT_CALCULATE"])
def test_klipper_levelling_words_are_long_running(blob):
    assert "long_running" in classify(blob, "klipper", "idle", Caps()).flags


def test_klipper_levelling_words_stay_unknown_as_macros_and_elsewhere():
    # A macro of the same name runs its own body: a read word that a macro shadows is refused while printing
    shadowed = classify("BED_MESH_OUTPUT", "klipper", "printing", Caps(klipper_macros=frozenset({"BED_MESH_OUTPUT"})))
    assert (shadowed.level, shadowed.klass, shadowed.reason_key) == ("refuse", "unknown", "safety.macro_shadowed")
    for family in ("marlin", "reprap"):
        assert classify("QUAD_GANTRY_LEVEL", family, "idle", Caps()).klass == "unknown"
        assert classify("BED_MESH_OUTPUT", family, "printing", Caps()).level == "refuse"


@pytest.mark.parametrize("blob,state,level,reason", [
    ("SAVE_CONFIG", "idle", "confirm", "safety.klipper_save_config"),
    ("SAVE_CONFIG", "halted", "confirm", "safety.klipper_save_config"),
    ("SAVE_CONFIG", "printing", "refuse", "safety.persistent_write_printing"),
    ("FIRMWARE_RESTART", "idle", "confirm", "safety.klipper_restart"),
    ("FIRMWARE_RESTART", "halted", "warn", "safety.klipper_restart"),
    ("RESTART", "idle", "confirm", "safety.klipper_restart"),
    ("FIRMWARE_RESTART", "paused", "refuse", "safety.firmware_restart_paused"),
])
def test_klipper_save_config_and_restart_say_they_restart_klipper(blob, state, level, reason):
    verdict = classify(blob, "klipper", state, Caps())
    assert (verdict.level, verdict.reason_key) == (level, reason)


def test_klipper_restart_reason_leaves_macros_and_other_families_alone():
    shadowed = classify("SAVE_CONFIG", "klipper", "idle", Caps(klipper_macros=frozenset({"SAVE_CONFIG"})))
    assert shadowed.reason_key == "safety.macro_shadowed"
    assert classify("M500", "marlin", "idle", Caps()).reason_key == "safety.persistent_write_idle"


def test_x38_m999_sets_expect_extra_ok_flag():
    verdict = classify("M999", "marlin", "idle", Caps())
    assert "expect_extra_ok" in verdict.flags


def test_valid_checksum_is_stripped_and_flagged():
    line = f"M105*{xor_checksum('M105')}"
    verdict = classify(line, "marlin", "printing", Caps())
    assert (verdict.level, verdict.normalised_lines) == ("allow", ("M105",))
    assert "had_checksum" in verdict.flags


def test_capital_n_suggestion_reclassifies_allow():
    verdict = classify("M118 AMPI-NODE-1", "marlin", "printing", Caps(marlin_1x_line_number=True))
    again = classify(verdict.suggested_lines[0], "marlin", "printing", Caps(marlin_1x_line_number=True))
    assert (again.level, again.klass) == ("allow", "live_tune")


def test_normalised_lines_idempotent_for_allow_cases():
    for blob, family, state, kw, level, klass, _reason in CASES:
        if level != "allow":
            continue
        verdict = classify(blob, family, state, caps(**kw))
        if not verdict.normalised_lines:
            continue
        again = classify("\n".join(verdict.normalised_lines), family, state, caps(**kw))
        assert again.level == "allow", blob
        assert again.klass == klass, blob
        assert again.normalised_lines == verdict.normalised_lines, blob


def test_family_of_and_terminal_state():
    assert family_of("marlin") == "marlin"
    assert family_of("moonraker") == "klipper"
    assert family_of("klipper") == "klipper"
    assert family_of("reprap") == "reprap"
    assert family_of("bambu") == "unknown"
    assert terminal_state("printing", True) == "printing"
    assert terminal_state("paused", True) == "paused"
    assert terminal_state("standby", True) == "idle"
    assert terminal_state("complete", True) == "idle"
    assert terminal_state("error", True) == "halted"
    assert terminal_state("busy", True) == "unknown"
    assert terminal_state("whatever", True) == "unknown"
    assert terminal_state("printing", False) == "offline"
    assert terminal_state("offline", True) == "offline"
    # stopped state is reachable and classifier-honoured (reads + M999 only)
    assert terminal_state("stopped", True) == "stopped"
    assert classify("M105", "marlin", "stopped", Caps()).level == "allow"
    assert classify("G28", "marlin", "stopped", Caps()).level == "refuse"
    assert classify("M999", "marlin", "stopped", Caps()).level == "warn"


def test_purity_no_io_imports():
    import ast
    import ampi.extensions.terminal.safety as module
    tree = ast.parse(open(module.__file__, encoding="utf-8").read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"dataclasses", "re"}
    import re as _re
    source = open(module.__file__, encoding="utf-8").read()
    assert not _re.search(r"(?<![A-Za-z_])tr\s*\(", source)
    assert not _re.search(r"\b(time|socket|os|sys)\.", source)
    assert not _re.search(r"(?<![A-Za-z_])open\s*\(", source)


# --- FOLLOWUP-1 regression tests (one per item) ---

F1_CASES = [
    ("M303 S240 U1", "marlin"), ("BED_MESH_CALIBRATE PROFILE=default", "klipper"),
    ('M574 P"due.e0" S1', "reprap"), ("M569.9 S1", "reprap"), ("M555 P2", "reprap"),
]


def test_f1_override_raises_matrix_never_replaces():
    for blob, fam in F1_CASES:
        for state in ("printing", "paused", "stopped"):
            assert classify(blob, fam, state, Caps()).level == "refuse", (blob, state)
        assert classify(blob, fam, "idle", Caps()).level == "confirm", blob


def test_f2_stopped_only_exact_marlin_m999_warns():
    assert classify("M999", "marlin", "stopped", Caps()).level == "warn"
    for blob, fam in [("M997 S1", "marlin"), ("FIRMWARE_RESTART", "klipper"),
                      ("RESTART", "klipper"), ("M552 S1", "reprap"), ("M999 S1", "marlin")]:
        assert classify(blob, fam, "stopped", Caps()).level == "refuse", blob


def test_f3_rrf_bare_m20_refuses_while_printing():
    for state in ("printing", "paused"):
        v = classify("M20", "reprap", state, Caps())
        assert (v.level, v.klass, v.reason_key) == ("refuse", "sd_file", "safety.sd_list_printing")
    v = classify("M20", "reprap", "idle", Caps())
    assert (v.level, v.klass) == ("allow", "read")


def test_f4_repeated_param_letter_is_junk_and_m290_exact_z():
    for state in ("printing", "idle"):
        v = classify("M104 S200 S100", "marlin", state, Caps())
        assert (v.level, v.reason_key) == ("refuse", "safety.unparsed_param")
    assert classify("M290 Z0.5", "marlin", "printing", Caps()).level == "allow"
    for blob in ("M290 Z0.5 E100", "M290 Z0.5 S1", "M290 Z2", "M290 X0.5"):
        v = classify(blob, "marlin", "printing", Caps())
        assert (v.level, v.klass) == ("refuse", "motion"), blob


def test_f5_shadow_does_not_preempt_locked_stale_or_line_number():
    mc = Caps(klipper_macros=frozenset({"M106", "MY_MACRO"}))
    v = classify("M106 S255", "klipper", "idle", mc, locked=True)
    assert (v.level, v.reason_key) == ("refuse", "safety.locked_or_stale")
    v = classify("MY_MACRO", "klipper", "idle", mc, stale=True)
    assert (v.level, v.reason_key) == ("refuse", "safety.locked_or_stale")
    v = classify("N42 M106 S255", "klipper", "idle", mc)
    assert (v.level, v.reason_key) == ("refuse", "safety.line_number")
    v = classify("M106 S255", "klipper", "printing", mc)
    assert (v.level, v.reason_key) == ("refuse", "safety.macro_shadowed")


def test_f6_respond_params_and_refuse_always_bare_words():
    v = classify('RESPOND MSG="hi" RUN_SHELL_COMMAND CMD=echo', "klipper", "printing", Caps())
    assert (v.level, v.klass) == ("refuse", "shell_command")
    v = classify('RESPOND MSG="hi" G28', "klipper", "printing", Caps())
    assert (v.level, v.klass, v.reason_key) == ("refuse", "motion", "safety.second_command")
    assert classify('RESPOND TYPE=error MSG="G28 X0"', "klipper", "printing", Caps()).level == "allow"
    assert classify("M118 M28", "marlin", "printing", Caps()).reason_key == "safety.card_write_stream"
    assert classify("M118 RUN_SHELL_COMMAND", "marlin", "idle", Caps()).level == "refuse"
    # quoted bare word is not a bare word (reprap: marlin refuses any quote, item 7)
    assert classify('M118 "M28"', "reprap", "printing", Caps()).level == "allow"


def test_f7_quote_rules_by_family():
    assert classify('M220 S""', "marlin", "printing", Caps()).level == "refuse"
    assert classify('M106 S"x"', "klipper", "printing", Caps()).level == "refuse"
    assert classify('M104 S"x"G28', "reprap", "printing", Caps()).level == "refuse"
    v = classify('M290 Z""', "reprap", "printing", Caps())
    assert (v.level, v.klass) == ("refuse", "motion")
    assert "missing_value" in v.flags
    assert classify('M98 P"a.g"', "reprap", "idle", Caps()).level == "confirm"


def test_f8_m20_junk_without_params_refuses():
    for state in ("printing", "idle"):
        v = classify("M20 (foo)", "marlin", state, Caps())
        assert (v.level, v.reason_key) == ("refuse", "safety.unparsed_param"), state
    # on reprap "(foo)" is a paren comment, so bare-M20 rules apply instead
    v = classify("M20 (foo)", "reprap", "printing", Caps())
    assert (v.level, v.reason_key) == ("refuse", "safety.sd_list_printing")
    assert classify("M20 (foo)", "reprap", "idle", Caps()).level == "allow"


def test_f9_rrf_macro_shadowing():
    c = Caps(rrf_macros=frozenset({"m106"}))
    v = classify("M106 S255", "reprap", "printing", c)
    assert (v.level, v.klass, v.reason_key) == ("refuse", "unknown", "safety.macro_shadowed")
    v = classify("M106 S255", "reprap", "idle", c)
    assert (v.level, v.klass, v.reason_key) == ("confirm", "unknown", "safety.macro_shadowed")


def test_f10_refuse_always_before_checksum():
    v = classify("M105 RUN_SHELL_COMMAND CMD=echo *", "klipper", "idle", Caps())
    assert (v.level, v.klass, v.reason_key) == ("refuse", "shell_command", "safety.shell_refused")
    v = classify("M105 M587 S1 *", "reprap", "idle", Caps())
    assert (v.level, v.klass, v.reason_key) == ("refuse", "credentials_refused", "safety.credentials_refused")


def test_f11_glued_klass_from_second_token_never_read():
    v = classify("M105FIRMWARE_RESTART", "klipper", "printing", Caps())
    assert (v.level, v.klass) == ("refuse", "firmware_restart")
    v = classify("M211S0", "marlin", "printing", Caps())
    assert (v.level, v.klass) == ("refuse", "unknown")


def test_f12_emergency_stop_word_is_klipper_only():
    for fam in ("marlin", "reprap"):
        for kw in ({}, {"marlin_1x_line_number": False}):
            v = classify("EMERGENCY_STOP", fam, "printing", Caps(**kw))
            assert (v.level, v.klass) == ("refuse", "unknown"), (fam, kw)
            assert v.reason_key != "safety.capital_n_1x"
    assert classify("EMERGENCY_STOP", "klipper", "printing", Caps()).klass == "emergency"
    assert classify("M112", "marlin", "printing", Caps()).klass == "emergency"


def test_f13_ram_write_refuses_while_paused():
    for blob in ("M211 S0", "G90", "M851 Z1"):
        v = classify(blob, "marlin", "paused", Caps())
        assert (v.level, v.klass) == ("refuse", "ram_write"), blob


def test_f14_reason_keys_cover_every_emitted_key():
    emitted = set()
    for blob, fam, state, kw, *_rest in CASES:
        emitted.add(classify(blob, fam, state, caps(**kw)).reason_key)
    for blob, fam, state, *_rest in X_CASES:
        emitted.add(classify(blob, fam, state, Caps(marlin_1x_line_number=False)).reason_key)
    for blob, fam in F1_CASES:
        for state in ("printing", "paused", "idle", "halted", "stopped", "offline"):
            emitted.add(classify(blob, fam, state, Caps()).reason_key)
    emitted.add(classify("M999", "marlin", "stopped", Caps()).reason_key)
    emitted.add(classify("M106", "marlin", "halted", Caps()).reason_key)
    # generic reasons reached only via special-case level upgrades
    emitted.add(classify("TESTZ", "klipper", "printing", Caps()).reason_key)
    emitted.add(classify("TESTZ", "klipper", "paused", Caps()).reason_key)
    emitted.add(classify("M280", "marlin", "idle", Caps()).reason_key)
    for fam, blob, state, *_r in F2_CASES:
        emitted.add(classify(blob, fam, state, Caps()).reason_key)
    assert emitted <= REASON_KEYS, emitted - REASON_KEYS
    assert isinstance(REASON_KEYS, frozenset)


# --- FOLLOWUP-2 regression tests (strict number grammar, probe3 cases) ---

F2_CASES = [
    ("marlin", "G1 X1e3", "idle", "refuse", "motion", "safety.unparsed_param"),
    ("marlin", "M104 S2e2", "idle", "refuse", "heat", "safety.unparsed_param"),
    ("marlin", "M106 S0x10", "idle", "refuse", "live_tune", "safety.unparsed_param"),
    ("marlin", "M220 S1E3", "printing", "refuse", "live_tune", "safety.unparsed_param"),
    ("marlin", "M220 S1.5.0", "printing", "refuse", "live_tune", "safety.unparsed_param"),
    ("marlin", "M220 S150e", "printing", "refuse", "live_tune", "safety.unparsed_param"),
    ("marlin", "M290 Z1e3", "printing", "refuse", None, "safety.unparsed_param"),
    ("marlin", "M290 Znan", "idle", "refuse", None, "safety.unparsed_param"),
    ("marlin", "M290 Zinf", "idle", "refuse", None, "safety.unparsed_param"),
    ("marlin", "G1 X10.5.3", "idle", "refuse", "motion", "safety.unparsed_param"),
    ("klipper", "G1 X1e3", "idle", "refuse", "motion", "safety.unparsed_param"),
    ("reprap", "G1 X1e3", "idle", "refuse", "motion", "safety.unparsed_param"),
    ("reprap", "M220 S{2*100}", "printing", "refuse", "live_tune", "safety.unparsed_param"),
    ("marlin", "M220 S150", "printing", "allow", "live_tune", None),
    ("marlin", "M104 S+215", "idle", "warn", "heat", None),
    ("marlin", "M851 Z-1.5", "idle", "warn", "ram_write", None),
    ("marlin", "M290 Z.5", "printing", "allow", "live_tune", None),
    ("marlin", "G1 X10 Y20.5 F3000", "idle", "allow", "motion", None),
    ("marlin", "M106 S-1", "printing", "allow", "live_tune", None),
    ("klipper", "SET_FAN_SPEED FAN=aux SPEED=0.5", "printing", "allow", "live_tune", None),
    ("klipper", 'RESPOND MSG="a" TYPE=echo', "printing", "allow", "live_tune", None),
    ("marlin", "M117 Druck 50%", "printing", "allow", "live_tune", None),
    ("marlin", "M105 G28", "idle", "confirm", "motion", "safety.second_command"),
]


@pytest.mark.parametrize("fam,blob,state,level,klass,reason", F2_CASES)
def test_f2_strict_number_grammar(fam, blob, state, level, klass, reason):
    v = classify(blob, fam, state, Caps())
    assert v.level == level, blob
    if klass is not None:
        assert v.klass == klass, blob
    if reason is not None:
        assert v.reason_key == reason, blob


def test_f2_colon_lists_only_on_reprap():
    for blob in ("M92 X80:80", "M906 E800:800"):
        v = classify(blob, "reprap", "idle", Caps())
        assert v.reason_key != "safety.unparsed_param", blob
        v = classify(blob, "marlin", "idle", Caps())
        assert (v.level, v.reason_key) == ("refuse", "safety.unparsed_param"), blob
    assert classify("M569 P0.1 S1", "reprap", "idle", Caps()).level == "confirm"
    assert classify("M106 P0 S0.5", "reprap", "printing", Caps()).level == "allow"


# --- FOLLOWUP-3 regression tests (no stray '*' reaches the firmware) ---

F3_CASES = [
    ("marlin", "printing", "M117 {1*2}", "safety.checksum_mismatch"),
    ("marlin", "printing", "M118 {x*5}", "safety.checksum_mismatch"),
    ("klipper", "printing", "M117 {*}", "safety.checksum_mismatch"),
    ("reprap", "idle", 'M117 "a{*}b"', "safety.checksum_mismatch"),
    ("reprap", "idle", "RESPOND MSG={*}", "safety.checksum_mismatch"),
    ("reprap", "idle", "M105 {*12}", "safety.unparsed_param"),
    ("reprap", "printing", "M220 S{2*100}", "safety.unparsed_param"),
    ("reprap", "idle", "G1 X{1}*45", None),
    ("klipper", "idle", 'RESPOND MSG="{*}"', "safety.checksum_mismatch"),
]


@pytest.mark.parametrize("fam,state,blob,reason", F3_CASES)
def test_f3_star_in_braces_always_refuses(fam, state, blob, reason):
    v = classify(blob, fam, state, Caps())
    assert v.level == "refuse", blob
    assert v.normalised_lines == (), blob
    if reason is not None:
        assert v.reason_key == reason, blob


def test_f3_validated_trailing_checksum_still_accepted():
    v = classify(f"M105*{xor_checksum('M105')}", "marlin", "idle", Caps())
    assert (v.level, v.normalised_lines) == ("allow", ("M105",))


def test_classify_line_matches_classify():
    assert classify_line("G28", "marlin", "printing", Caps()) == classify("G28", "marlin", "printing", Caps())
    assert classify_line("M105", "marlin", "printing", Caps()).normalised_lines == ("M105",)
