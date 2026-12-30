"""Pure Marlin protocol layer (ampi/marlin_protocol.py, ADR 0007 stage 1): line classification, the reply-matching
state machine, error classification and the M20/M27/M114/M105 parsers -- no serial port, no event loop. Also the
usb.py changes of the ADR: parse_m115 caps/area and the tri-state _held_elsewhere()."""

import pytest

from ampi import i18n, marlin_protocol as mp
from ampi import usb


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


# -- line classification --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line,kind", [
    ("ok", mp.OK), ("ok P15 B3", mp.OK), ("ok T:210.0 /200.0 B:60.0 /60.0", mp.OK),
    ("echo:busy: processing", mp.BUSY), ("echo:busy: paused for user", mp.BUSY),
    ("echo:Marlin 2.1.2.5", mp.ECHO), ("Error:Unknown command", mp.ERROR),
    ("//action:paused", mp.ACTION), ("prompt_begin", mp.PROMPT),
    ("//action:prompt_text:Filament?", mp.PROMPT), ("T:25.0 /0.0 B:24.0 /0.0", mp.TEMPERATURE),
    ("Printer halted. kill() called!", mp.HALT), ("Begin file list", mp.OTHER), ("", mp.OTHER),
])
def test_line_classification(line, kind):
    assert mp.classify_line(line).kind == kind


def test_ok_counts_and_temperatures_are_parsed_but_plain():
    parsed = mp.classify_line("ok P15 B3")
    assert (parsed.planner, parsed.buffer) == (15, 3)          # parsed only as plain ok; never a window
    temps = mp.parse_m105("ok T:210.5 /200 B:60 /0")
    assert (temps.hotend, temps.hotend_target, temps.bed, temps.bed_target) == (210.5, 200.0, 60.0, 0.0)
    assert mp.parse_m105("T:25.0 /0.0").bed is None and mp.parse_m105("garbage") is None


# -- reply-matching state machine -----------------------------------------------------------------------------------

def _machine(state=mp.WAIT_OK):
    sm = mp.ReplyStateMachine()
    if state != mp.IDLE:
        sm.begin("M105", now=0.0)
    return sm


def test_ok_in_idle_and_halted_owns_nothing():
    sm = _machine(mp.IDLE)
    assert sm.feed("ok").outcome == "noise_ok" and sm.pending is None
    sm.begin("M112", now=0.0)
    sm.emergency_halt()
    assert sm.state == mp.HALTED and sm.feed("ok").outcome == "drained"


def test_unknown_command_then_ok_completes_once_with_that_error_and_never_early_for_a_later_command():
    for line in ("Error:Unknown command", 'echo:Unknown command: "M524"'):
        sm = _machine()
        seen = sm.feed(line)
        assert seen.outcome == "error_seen" and seen.completed_command is None and sm.state == mp.ERROR_SEEN \
            and sm.feed("echo:some info").outcome == "ignored"          # informational echo completes nothing
        done = sm.feed("ok")
        assert done.completed_command == "M105" and "Unknown command" in done.error and sm.state == mp.IDLE
        assert sm.feed("ok").outcome == "noise_ok"                     # resolved once: nothing left to release
        sm.begin("M20", now=1.0)
        assert sm.feed("T:1 /0").completed_command is None             # the old error does not complete M20 early
        assert sm.feed("ok").completed_command == "M20"
        assert sm.feed("ok").outcome == "noise_ok"                       # resolved once, a later ok owns nothing


def test_informational_lines_never_complete_a_command():
    sm = _machine()
    for line in ("echo:hello", "T:1 /0 B:1 /0", "//action:paused", "prompt_begin", "echo:busy: processing",
                 "SD printing byte 1/2", "Begin file list"):
        result = sm.feed(line, now=1.0)
        assert result.completed_command is None and sm.pending == "M105"
    assert sm.feed("ok").completed_command == "M105"


@pytest.mark.parametrize("line", ["Printer halted. kill() called!", "Error:Heating failed",
                                  "Error:Thermal runaway", "Error:MAXTEMP triggered", "Error:MINTEMP triggered",
                                  "Error:something unmatched", ": Extruder switched off. MINTEMP triggered !",
                                  "echo:E0 HEATING FAILED"])
def test_fatal_and_thermal_errors_halt_at_once(line):
    sm = _machine()
    result = sm.feed(line)
    assert result.outcome == "halted" and sm.state == mp.HALTED and result.completed_command == "M105"
    assert sm.feed("ok").outcome == "drained"                          # a late ok owns nothing in HALTED


# Bench catalogue of 2026-12-31 (two Marlin 2.1 boards, report commands only): data lines that carry a thermal word.
@pytest.mark.parametrize("line", [
    "Config:Extr.1:MaxTemp:275",                                       # M360
    "MAXTEMP~1.GCO 120",                                               # M20
    "MAXTEMP~1.GCO 120 0x28210800 maxtemp-probe.gcode",                # M20 L T
    "echo:mintemp check passed",                                       # M118 E1 text
    "  M301 P22.20 I1.08 D114.00 ; heating failed last time",          # a report line with a host's comment
])
def test_data_lines_with_a_thermal_word_never_halt(line):
    assert mp.classify_error(line) is None
    sm = _machine()
    assert sm.feed(line).outcome == "ignored" and sm.state == mp.WAIT_OK
    done = sm.feed("ok")
    assert done.outcome == "completed" and done.completed_command == "M105" and done.error is None


def test_fan_speed_error_is_a_warning_that_neither_halts_nor_fails_the_command():
    # Marlin's fan tachometer check (fancheck.cpp): idle it only switches that hotend's heater off and carries on.
    info = mp.classify_error("Error:Fan speed E0")
    assert info is not None and info.kind == mp.ERR_WARNING and not info.fatal
    sm = _machine()
    assert sm.feed("Error:Fan speed E0").outcome == "ignored" and sm.state == mp.WAIT_OK
    assert sm.feed("//action:notification Fan speed fault").outcome == "ignored"
    done = sm.feed("ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0")
    assert done.outcome == "completed" and done.completed_command == "M105" and done.error is None
    idle = mp.ReplyStateMachine()
    assert idle.feed("Error:Fan speed E0").outcome == "ignored" and idle.state == mp.IDLE
    # Printing hot, Marlin calls kill() after the same line: the halt line still stops at once.
    hot = _machine()
    hot.feed("Error:Fan speed E0")
    assert hot.feed("Error:Printer halted. kill() called!").outcome == "halted" and hot.state == mp.HALTED


def test_only_busy_resets_inactivity_and_plain_t_never_does():
    # Stage A: busy keeps resetting inactivity AND carries an ordinary command past 60 s (D2),
    # up to the 20 min cap; a plain T: line still never resets anything.
    sm = _machine()
    sm.feed("echo:busy: processing", now=9.0)
    sm.feed("T:1 /0", now=18.0)                                        # T: does not reset inactivity
    assert sm.check_deadline(19.1).outcome == "deadline" and sm.state == mp.HALTED
    sm = _machine()
    for t in range(5, 65, 5):
        sm.feed("echo:busy: processing", now=float(t))
    assert sm.check_deadline(61.0) is None                             # carried past 60 s by keep-alives


def test_busy_keepalives_carry_past_60s_but_never_past_the_20min_cap():
    sm = _machine()
    for t in range(5, 1205, 5):
        sm.feed("echo:busy: processing", now=float(t))
        if t == 1195:
            assert sm.check_deadline(1199.0) is None
    result = sm.check_deadline(1201.0)
    assert result.outcome == "deadline" and result.completed_command == "M105" and sm.state == mp.HALTED


def test_silent_command_still_dies_at_inactivity_and_without_busy_at_60s():
    sm = _machine()
    assert sm.check_deadline(10.1).outcome == "deadline"               # no busy ever: inactivity
    sm = _machine()
    sm.feed("echo:busy: processing", now=5.0)
    assert sm.check_deadline(15.1).outcome == "deadline"              # busy then silence: inactivity at +10 s


def test_m115_allow_long_false_keeps_the_60s_rule():
    sm = mp.ReplyStateMachine()
    sm.begin("M115", now=0.0, allow_long=False)
    for t in range(5, 65, 5):
        sm.feed("echo:busy: processing", now=float(t))
    assert sm.check_deadline(60.1).outcome == "deadline"               # dies at 60 s despite busy lines


def test_w_heat_wait_line_counts_as_keepalive_only_while_pending():
    sm = _machine()
    sm.feed("T:25.00 /200.00 B:25.00 /0.00 @:0 B@:0 W:?", now=9.0)
    assert sm.check_deadline(19.0) is None and sm.busy_recent(19.0)
    sm.feed("T:25.00 /200.00 B:25.00 /0.00 @:0 B@:0 W:12", now=18.0)
    assert sm.check_deadline(28.0) is None and sm.last_busy_at == 18.0
    idle = mp.ReplyStateMachine()
    idle.feed("T:25.00 /200.00 B:25.00 /0.00 W:?", now=9.0)
    assert idle.last_busy_at is None                                   # no pending command: no keep-alive
    plain = _machine()
    plain.feed("T:25.00 /200.00 B:25.00 /0.00 @:0 B@:0", now=9.0)      # plain T: never counts
    assert plain.check_deadline(19.1).outcome == "deadline" and plain.last_busy_at is None


def test_begin_resets_the_previous_commands_keepalive():
    sm = _machine()
    sm.feed("echo:busy: processing", now=5.0)
    assert sm.feed("ok", now=6.0).completed_command == "M105"
    sm.begin("M105", now=10.0)
    assert sm.last_busy_at is None and not sm.busy_recent(10.0)        # never inherited


def test_w_field_is_parsed_as_raw_text_including_question_mark():
    assert mp.parse_temperatures("T:25 /200 B:25 /0 W:?").heat_wait == "?"
    assert mp.parse_temperatures("T:25 /200 B:25 /0 W:12").heat_wait == "12"
    assert mp.parse_temperatures("T:25 /200 B:25 /0").heat_wait is None
    assert mp.parse_m105("ok T:25 /200 B:25 /0 W:12.50").heat_wait == "12.50"


def test_error_seen_command_is_not_carried_past_60s_by_keepalives():
    sm = _machine()
    assert sm.feed('echo:Unknown command: "M105"', now=1.0).outcome == "error_seen"
    for t in range(5, 65, 5):
        sm.feed("echo:busy: processing", now=float(t))
    result = sm.check_deadline(60.1)
    assert result.outcome == "deadline" and result.completed_command == "M105"  # ERROR_SEEN: 60 s again (F4)


def test_plain_lines_every_few_seconds_never_extend_a_command():
    sm = _machine()
    for t in range(3, 60, 3):
        sm.feed("T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0", now=float(t))
        sm.feed("echo:still here", now=float(t))
        assert sm.last_busy_at is None                    # never a keep-alive, throughout
    result = sm.check_deadline(60.1)
    assert result is not None and result.outcome == "deadline" and sm.last_busy_at is None
    # Inactivity (10 s) necessarily fires long before 60 s on this traffic; the point is no
    # extension: a fresh machine fed the same lines is already dead at 10.1 s.
    sm2 = _machine()
    sm2.feed("T:25.00 /0.00 B:25.00 /0.00", now=3.0)
    sm2.feed("echo:still here", now=6.0)
    assert sm2.check_deadline(10.1).outcome == "deadline" and sm2.last_busy_at is None


def test_temp_poll_falls_back_to_m105_when_autoreport_goes_stale():
    from ampi.printers import marlin_reports as mr
    on = mr.ReportFlags(temp_autoreport_on=True)
    assert mr.temp_poll_interval(on, 2.0, now=10.0, last_temp_report_at=9.0) is None      # fresh: skip
    assert mr.temp_poll_interval(on, 2.0, now=20.0, last_temp_report_at=9.0) == 2.0       # stale: poll again
    assert mr.temp_poll_interval(on, 2.0, now=20.0, last_temp_report_at=None) == 2.0       # never arrived: poll
    printing = mr.ReportFlags(temp_autoreport_on=True, sd_print_active=True)
    assert mr.temp_poll_interval(printing, 2.0, now=20.0, last_temp_report_at=9.0) == 5.0  # printing interval
    assert mr.temp_poll_interval(mr.ReportFlags(), 2.0, now=20.0, last_temp_report_at=9.0) == 2.0


def test_control_intent_alone_yields_progress_only():
    from ampi.printers import marlin_reports as mr
    kw = dict(printing=True, current_bytes=100, sd_print_active=True, job_state_unknown=False)
    assert mr.unsolicited_m27_decision(control_intent="pause", **kw) == mr.PROGRESS_ONLY
    assert mr.unsolicited_m27_decision(control_intent="", **kw) == mr.APPLY
    kw2 = dict(printing=False, current_bytes=None, sd_print_active=False, job_state_unknown=False)
    assert mr.unsolicited_m27_decision(control_intent="cancel", **kw2) == mr.PROGRESS_ONLY


def test_control_commands_have_no_15s_state_machine_deadline():
    # Stage B: the 15 s is only the caller's budget in the driver; a control command follows the
    # ordinary rule (60 s without keep-alives, long cap with them, 10 s inactivity always).
    sm = mp.ReplyStateMachine()
    sm.begin("M25", now=0.0, control=True)
    sm.feed("echo:busy: paused for user", now=14.0)
    assert sm.check_deadline(16.0) is None                      # past 15 s, keep-alive recent: alive
    sm.feed("echo:busy: paused for user", now=59.0)
    assert sm.check_deadline(61.0) is None                      # past 60 s with keep-alives: carried
    result = sm.check_deadline(69.1)
    assert result is not None and result.outcome == "deadline"  # inactivity: 10.1 s after last busy
    sm2 = mp.ReplyStateMachine()
    sm2.begin("M524", now=0.0, control=True)
    assert sm2.check_deadline(61.0).outcome == "deadline"       # silent control command: 60 s rule


def test_sync_wait_discards_oks_and_other_markers_until_expected_then_synced_once():
    sm = mp.ReplyStateMachine()
    sm.begin("M105", now=0.0)
    result = sm.enter_sync(1.0)
    assert result.outcome == "superseded" and result.completed_command == "M105" and sm.state == mp.SYNC_WAIT
    assert sm.enter_sync(2.0).completed_command is None        # resolves a pending command only once
    sm.expect_marker("AMPI-MARK-3-2", now=2.0)                  # only the last written marker counts
    assert sm.feed("ok P15 B3", now=2.5).outcome == "sync_discard_ok" and sm.state == mp.SYNC_WAIT
    assert sm.feed("AMPI-MARK-3-1", now=2.6).outcome == "ignored" and sm.state == mp.SYNC_WAIT
    assert sm.feed("echo:AMPI-MARK-3-2", now=2.7).outcome == "sync_marker_seen" and sm.state == mp.SYNC_GOT
    assert sm.feed("AMPI-MARK-3-2", now=2.8).outcome == "ignored" and sm.state == mp.SYNC_GOT
    result = sm.feed("ok P15 B3", now=2.9)
    assert result.outcome == "synced" and result.completed_command == "M118 AMPI-MARK-3-2" and sm.state == mp.IDLE
    assert sm.feed("ok P15 B3", now=3.0).outcome == "noise_ok"   # a later ok is noise, never a second sync


def test_sync_wait_busy_keeps_alive_fatal_halts_and_deadline():
    sm = mp.ReplyStateMachine()
    sm.enter_sync(0.0)
    sm.expect_marker("AMPI-MARK-1-1", now=0.0)
    assert sm.feed("echo:busy: processing", now=9.0).outcome == "ignored"
    assert sm.check_deadline(11.0) is None                      # busy at 9 s keeps SYNC_WAIT alive
    assert sm.check_deadline(19.1).outcome == "deadline"        # 10 s silence after the last keep-alive
    sm2 = mp.ReplyStateMachine()
    sm2.enter_sync(0.0)
    sm2.expect_marker("AMPI-MARK-1-1", now=0.0)
    assert sm2.feed("Error:Printer halted. kill() called!", now=1.0).outcome == "halted"
    assert sm2.state == mp.HALTED
    with pytest.raises(RuntimeError):
        sm2.enter_sync(2.0)                                     # refuses in HALTED
    sm3 = mp.ReplyStateMachine()
    sm3.begin("M105", now=0.0)
    res = sm3.enter_sync(1.0)
    assert res.completed_command == "M105"
    with pytest.raises(RuntimeError):
        sm3.begin("M105", now=1.0)                              # ordinary slot stays taken while syncing


def test_one_ordinary_command_at_a_time_and_emergency_halt_aborts_pending():
    sm = _machine()
    with pytest.raises(RuntimeError):
        sm.begin("M20", now=0.0)
    result = sm.emergency_halt()
    assert result.outcome == "aborted" and result.completed_command == "M105" and sm.state == mp.HALTED


# -- M27 / M114 -------------------------------------------------------------------------------------------------------

def test_m27_parses_bytes_percent_and_not_printing():
    report = mp.parse_m27("SD printing byte 250/1000")
    assert report.printing and (report.current_bytes, report.total_bytes, report.percent) == (250, 1000, 25.0)
    assert mp.parse_m27("Not SD printing").printing is False
    assert mp.parse_m27("ok") is None and mp.parse_m27("echo:SD printing byte 1/0").percent is None


def test_m114_xyz_only_valid_e_discarded_malformed_e_flagged():
    pos = mp.parse_m114("X:10.5 Y:-2 Z:0.25 E:123.4")
    assert (pos.x, pos.y, pos.z, pos.extruder_valid) == (10.5, -2.0, 0.25, True) and not hasattr(pos, "e")
    pos = mp.parse_m114("ok X:1 Y:2")
    assert (pos.x, pos.y, pos.z) == (1.0, 2.0, None)
    assert mp.parse_m114("X:1 E:abc").extruder_valid is False
    assert mp.parse_m114("echo:ready") is None


# -- M20 and the one short-name validator ---------------------------------------------------------------------------

def test_m20_parser_and_short_name_validator_only_short_names_in_m23():
    lines = ["noise before", "Begin file list", "ABC.GCO 12345 /my long name.gcode", "XYZ.G 7",
             "SUBDIR/", "BADNAME9LONG.GCO 1", "NOEXT 12", "End file list", "LATE.GCO 1"]
    entries = mp.parse_m20(lines)                                    # directories and outside lines ignored
    assert [(e.short_name, e.size, e.long_name, e.valid) for e in entries] == [
        ("ABC.GCO", 12345, "my long name.gcode", True), ("XYZ.G", 7, None, True),
        ("BADNAME9LONG.GCO", 1, None, False), ("NOEXT", 12, None, False)]
    assert [e.short_name for e in entries if e.valid][0] == "ABC.GCO"  # only this exact form may reach M23


@pytest.mark.parametrize("name", ["A.G", "ABCDEFGH.GCO", "A_B-1.G12", "12345678.123"])
def test_short_name_validator_accepts_exact_83(name):
    assert mp.is_valid_short_name(name) and mp.validate_short_name(name)


@pytest.mark.parametrize("name", ["", "ABCDEFGH9.GCO", "A.GCOO", "A", ".GCO", "A.", "A..G", "A B.G", " A.G",
                                  "A.G ", "A;.G", "A*.G", "A/B.G", "A\\B.G", "A\tB.G", "A\rB.G", "A\x7fB.G",
                                  "Ä.G", "A.G\n"])
def test_short_name_validator_rejects_everything_else_raw(name):
    assert not mp.is_valid_short_name(name)                            # raw control chars and overlong: no sanitising


# -- usb.py: parse_m115 caps/area, tri-state port holder -------------------------------------------------------------

M115 = ["FIRMWARE_NAME:Marlin 2.1.2.5 (Dec 27 2026 10:00:00) MACHINE_TYPE:Demo EXTRUDER_COUNT:1 "
        "UUID:00000000-0000-4000-8000-000000000000",
        "Cap:SDCARD:1", "Cap:SERIAL_XON_XOFF:0", "Cap:EMERGENCY_PARSER:1", "Cap:BOGUS:x", "Cap:lower_case:1",
        "area:{full:{min:{x:0.00,y:0.00,z:0.00},max:{x:220.00,y:220.00,z:250.00},other:{x:9}}}", "ok P15 B3"]


def test_parse_m115_caps_keep_explicit_zero_and_area_numeric_only_uuid_never():
    import json
    answer = usb.parse_m115(M115)
    assert answer["caps"] == {"SDCARD": True, "SERIAL_XON_XOFF": False, "EMERGENCY_PARSER": True}
    assert answer["capabilities"] == ["EMERGENCY_PARSER", "SDCARD"]
    assert answer["caps"].get("THERMAL_PROTECTION") is None            # missing means off, not probably on
    assert answer["area"] == {"min": {"x": 0.0, "y": 0.0, "z": 0.0}, "max": {"x": 220.0, "y": 220.0, "z": 250.0}}
    assert "00000000" not in json.dumps(answer) and "UUID" not in json.dumps(answer)


def test_parse_m115_incomplete_area_is_none():
    assert usb.parse_m115([M115[0], "area:{full:{min:{x:0,y:0,z:0}}}"])["area"] is None
    assert usb.parse_m115([M115[0], "area:{full:{min:{x:0,y:0,z:0},max:{x:1,y:2,z:no}}}"])["area"] is None


def test_held_elsewhere_linux_unknown_when_proc_missing_or_fd_unreadable(tmp_path):
    assert usb._held_elsewhere("/dev/ttyUSB0", "linux", str(tmp_path / "absent")) == "unknown"
    (tmp_path / "123" / "fd").mkdir(parents=True)
    assert usb._held_elsewhere("/dev/ttyUSB0", "linux", str(tmp_path), lambda p: (_ for _ in ()).throw(OSError())) == "free"

    def deny(p):                                                     # a readable fd dir is free; an unreadable one is not
        raise PermissionError("denied")
    import os as _os
    real_scandir = _os.scandir
    (tmp_path / "456" / "fd").mkdir(parents=True)

    def fake_scandir(path):
        if str(path).replace("\\", "/").endswith("/456/fd"):
            raise PermissionError("denied by another user")
        return real_scandir(path)
    monkey = pytest.MonkeyPatch(); monkey.setattr(usb.os, "scandir", fake_scandir)
    try:
        assert usb._held_elsewhere("/dev/ttyUSB0", "linux", str(tmp_path), deny) == "unknown"
    finally:
        monkey.undo()


def test_held_elsewhere_macos_unknown_when_lsof_missing_or_fails(monkeypatch):
    monkeypatch.setattr(usb.shutil, "which", lambda name: None)
    assert usb._held_elsewhere("/dev/cu.usbserial-110", "darwin", run=lambda *a, **k: "1") == "unknown"
    monkeypatch.setattr(usb.shutil, "which", lambda name: "/usr/sbin/lsof")
    def boom(cmd, timeout=5):
        raise TimeoutError("lsof timed out")
    assert usb._held_elsewhere("/dev/cu.usbserial-110", "darwin", run=boom) == "unknown"
    assert usb._held_elsewhere("COM3", "win32") == "free"


def test_check_port_unknown_holder_fails_closed_without_opening(monkeypatch):
    monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "unknown")
    ports = [{"device": "/dev/ttyUSB0", "key": "k", "port": "/dev/ttyUSB0", "kind": "adapter"}]
    def opener(port, baud):
        raise AssertionError("must not open")
    result = usb.check_port("/dev/ttyUSB0", ports, opener)
    assert not result["ok"] and "cannot tell whether" in result["message"]

def test_only_exact_busy_kinds_reset_inactivity():
    for line in ("echo:busy: unrelated", "echo:busy:", "echo:busy: processing extra", "echo:busy: PAUSED FOR USER"):
        sm = _machine()
        sm.feed(line, now=9.0)
        result = sm.check_deadline(10.1)
        assert result is not None and result.outcome == "deadline" and sm.state == mp.HALTED
    for line in ("echo:busy: processing", "echo:busy: paused for user", "echo:busy:   processing  "):
        sm = _machine()
        sm.feed(line, now=9.0)
        assert sm.check_deadline(10.1) is None
        assert sm.check_deadline(19.1).outcome == "deadline"           # one busy then silence: inactivity



def test_per_pending_deadline_override_applies_to_one_pending_only():
    sm = mp.ReplyStateMachine()
    sm.begin("G4 P60000", now=0.0, inactivity_timeout_s=90.0, absolute_deadline_s=90.0, long_cap_s=90.0)
    assert sm.check_deadline(10.1) is None            # silent 1.x dwell: no false inactivity kill
    assert sm.check_deadline(90.1).outcome == "deadline"
    sm2 = mp.ReplyStateMachine()
    sm2.begin("G4 P60000", now=0.0, absolute_deadline_s=90.0)
    assert sm2.check_deadline(61.0).outcome == "deadline"     # default inactivity still applies
    sm3 = mp.ReplyStateMachine()
    sm3.begin("M105", now=0.0, inactivity_timeout_s=90.0, absolute_deadline_s=90.0)
    sm3.feed("ok", now=1.0)
    sm3.begin("M105", now=2.0)
    assert sm3.check_deadline(12.1).outcome == "deadline"     # overrides never leak to the next pending


def test_long_cap_override_carries_keepalive_command_only_to_its_cap():
    sm = mp.ReplyStateMachine()
    sm.begin("G28", now=0.0, long_cap_s=30.0)
    for t in range(5, 30, 5):
        sm.feed("echo:busy: processing", now=float(t))
    assert sm.check_deadline(29.0) is None
    assert sm.check_deadline(30.1).outcome == "deadline"


def test_extra_ok_drain_after_synthetic_double_ok_blocks_the_slot():
    sm = mp.ReplyStateMachine()
    sm.begin("M999", now=0.0, expect_extra_ok=True)
    done = sm.feed("ok", now=1.0)
    assert done.outcome == "completed" and done.completed_command == "M999" and sm.state == mp.DRAIN
    with pytest.raises(RuntimeError):
        sm.begin("M105", now=1.0)                     # a poll must not slip between the two oks (D1/X38)
    sm.feed("Resend: 1", now=1.0)
    late = sm.feed("ok", now=1.0)
    assert late.outcome == "drained" and sm.state == mp.IDLE
    sm.begin("M105", now=2.0)
    assert sm.feed("ok", now=2.0).completed_command == "M105"   # the duplicate never completes M105


def test_queue_extra_ok_for_priority_m108_and_drain_deadline():
    sm = mp.ReplyStateMachine()
    sm.begin("M0", now=0.0, absolute_deadline_s=3600.0)
    sm.queue_extra_ok(1)
    assert sm.feed("ok", now=5.0).completed_command == "M0" and sm.state == mp.DRAIN
    sm.feed("ok", now=5.0)
    assert sm.state == mp.IDLE
    sm.begin("M999", now=10.0, expect_extra_ok=1, inactivity_timeout_s=7.0)
    sm.feed("ok", now=11.0)
    assert sm.check_deadline(18.1).outcome == "deadline" and sm.state == mp.HALTED


def test_queue_extra_ok_in_idle_enters_drain_directly():
    # M108 breaking a firmware-side wait owns no pending command; the owed oks must
    # still be accounted for instead of completing the next command.
    sm = mp.ReplyStateMachine()
    sm.queue_extra_ok(2, now=5.0)
    assert sm.state == mp.DRAIN and sm.drain_oks_left == 2
    with pytest.raises(RuntimeError):
        sm.begin("M105", now=5.0)
    assert sm.feed("ok", now=5.0).outcome == "drained" and sm.state == mp.DRAIN
    assert sm.feed("ok", now=5.0).outcome == "drained" and sm.state == mp.IDLE
    sm.queue_extra_ok(1, now=10.0)
    assert sm.check_deadline(20.1).outcome == "deadline" and sm.state == mp.HALTED


def test_abort_pending_returns_to_idle_without_owing_an_ok():
    sm = mp.ReplyStateMachine()
    sm.begin("M500", now=0.0, inactivity_timeout_s=90.0)
    result = sm.abort_pending()
    assert result.outcome == "aborted" and result.completed_command == "M500" and sm.state == mp.IDLE
    assert sm.feed("ok").outcome == "noise_ok"


def test_resync_marker_lines_contain_no_letter_n():
    # Old Marlin (1.0.x) treats a capital N anywhere as a line number; the marker must avoid it.
    for generation in (0, 1, 12):
        for n in range(1, mp.RESYNC_MAX_MARKERS + 1):
            line = f"M118 AMPI-MARK-{generation}-{n}"
            assert "N" not in line
            assert mp.classify_line(f"AMPI-MARK-{generation}-{n}").kind == mp.MARKER
