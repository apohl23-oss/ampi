"""The fake Marlin (tests/fake_marlin.py): a pyserial-shaped stand-in for a Marlin 2.1 bench printer.

A future Marlin USB driver test drives it with write()/readline() and advances
its fake clock instead of sleeping. The expected replies are the bench capture:
M115 Cap lines, one-line M105, ADVANCED_OK "ok P15 B3", numbered lines with
checksums, unknown commands, SD commands, busy dwells and the heating kill.
"""

import threading

import pytest

try:
    from serial import SerialException
except ImportError:  # pragma: no cover
    from tests.fake_marlin import SerialException

from tests.fake_marlin import BlockingFakeMarlin, FakeMarlin, RaisingFakeMarlin, numbered_line, xor_checksum


def lines(fake):
    """All complete reply lines waiting on the fake, without their CRLF."""
    return [line for line in fake.read_available().splitlines() if line]


def ask(fake, command):
    fake.write_line(command)
    return lines(fake)


@pytest.fixture
def fake():
    return FakeMarlin()


# --- the serial-shaped surface -------------------------------------------------------------------------------------


def test_opening_the_port_says_nothing_and_reads_are_empty(fake):
    assert fake.is_open
    assert fake.in_waiting == 0
    assert fake.read() == b"" and fake.readline() == b""
    assert fake.now == 0.0


def test_write_read_and_readline_behave_like_pyserial(fake):
    assert fake.write(b"M105\n") == 5
    assert fake.in_waiting > 0
    first = fake.readline()
    assert first == b"ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0\r\n"
    assert fake.in_waiting == 0
    # partial writes are buffered until the newline arrives
    fake.write(b"M10")
    assert fake.in_waiting == 0
    fake.write(b"5\n")
    assert fake.read(2) == b"ok"
    assert fake.read() == b" "  # read() defaults to one byte, like pyserial
    assert fake.readline().startswith(b"T:25.00")


def test_close_and_reopen(fake):
    fake.write_line("M105")  # output waiting...
    fake.close()
    assert not fake.is_open and fake.in_waiting == 0  # ...is gone with the close
    with pytest.raises(SerialException):
        fake.write_line("M105")
    with pytest.raises(SerialException):
        fake.read()
    with pytest.raises(SerialException):
        fake.readline()
    fake.open()
    assert fake.is_open
    assert ask(fake, "M105") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


def test_reset_buffers_and_flush_like_pyserial(fake):
    fake.write_line("M105")
    assert fake.in_waiting > 0
    fake.reset_input_buffer()
    assert fake.in_waiting == 0 and fake.read_available() == ""
    fake.reset_output_buffer()  # no-ops, must not raise
    fake.flush()
    assert ask(fake, "M105") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


def test_usb_ask_can_drive_the_fake(monkeypatch):
    # ampi.usb._ask polls a real clock; the fake's M115 answer is immediate,
    # so short real-time waits suffice (advance-while-polling otherwise).
    from ampi import usb
    monkeypatch.setattr(usb, "BOOT_S", 0.05)
    monkeypatch.setattr(usb, "QUIET_S", 0.01)
    monkeypatch.setattr(usb, "ANSWER_S", 0.2)
    answer = usb._ask(FakeMarlin())
    assert any("FIRMWARE_NAME" in line for line in answer)
    assert answer[-1].startswith("ok")


# --- replies exactly as on the bench ------------------------------------------------------------------------------------


def test_m115_answers_with_the_capture_cap_lines_and_advanced_ok(fake):
    reply = ask(fake, "M115")
    assert reply[0].startswith(
        "FIRMWARE_NAME:Marlin bugfix-2.1.x (Dec 27 2026 10:59:00) SOURCE_CODE_URL:github.com/MarlinFirmware/Marlin "
        "PROTOCOL_VERSION:1.0 MACHINE_TYPE:Example Cartesian Printer KINEMATICS:Cartesian EXTRUDER_COUNT:1 "
        "UUID:00000000-0000-4000-8000-000000000001")
    assert "Cap:AUTOREPORT_TEMP:1" in reply
    assert "Cap:SDCARD:1" in reply and "Cap:THERMAL_PROTECTION:1" in reply
    # EXTENDED_M20 is not implemented by the fake, so not advertised; the
    # SD autoreport IS implemented now (stage A) and advertised 1 (capture).
    assert "Cap:EXTENDED_M20:0" in reply and "Cap:AUTOREPORT_SD_STATUS:1" in reply
    # SD upload is ADR-0007 stage 2: the fake must not advertise SD_WRITE
    # while rejecting M28/M29 (review N3); M28 stays an unknown command.
    assert "Cap:SD_WRITE:0" in reply
    assert ask(fake, "M28 TEST.GCO") == ['echo:Unknown command: "M28"', "ok P15 B3"]
    assert reply[-2].startswith("area:{full:{min:{x:0.00,y:0.00,z:0.00},max:{x:200.00,y:200.00,z:200.00}}")
    assert reply[-1] == "ok P15 B3"


def test_m105_is_one_line_with_ok_and_both_targets(fake):
    assert ask(fake, "M105") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


def test_unknown_command_is_echoed_and_answered_with_advanced_ok(fake):
    assert ask(fake, "M9999") == ['echo:Unknown command: "M9999"', "ok P15 B3"]
    assert ask(fake, "G999") == ['echo:Unknown command: "G999"', "ok P15 B3"]


def test_m114_m119_and_m503_match_the_capture(fake):
    assert ask(fake, "M114") == ["X:0.00 Y:0.00 Z:0.00 E:0.00 Count X:0 Y:0 Z:0", "ok P15 B3"]
    assert ask(fake, "M119") == ["Reporting endstop status", "x_min: TRIGGERED",
                                  "y_min: TRIGGERED", "z_min: TRIGGERED", "ok P15 B3"]
    m503 = ask(fake, "M503")
    assert "echo:  M104 S210 B250 F0.10" in m503 and m503[-1] == "ok P15 B3"


def test_moves_update_m114_and_homing_zeroes(fake):
    ask(fake, "G1 X10 Y20.5 E1.25")
    assert ask(fake, "M114")[0] == "X:10.00 Y:20.50 Z:0.00 E:1.25 Count X:800 Y:1640 Z:0"
    ask(fake, "G28")
    assert ask(fake, "M114")[0].startswith("X:0.00 Y:0.00 Z:0.00")


def test_relative_moves_m92_steps_and_partial_homing(fake):
    ask(fake, "G91")
    ask(fake, "G1 X10")
    ask(fake, "G1 X10 Y5")
    ask(fake, "G90")
    ask(fake, "M92 X100")
    ask(fake, "G1 X1")  # absolute again: X becomes 1.00, Count uses M92's 100
    assert ask(fake, "M114")[0] == "X:1.00 Y:5.00 Z:0.00 E:0.00 Count X:100 Y:400 Z:0"
    ask(fake, "G91")
    ask(fake, "G1 X10")
    assert ask(fake, "M114")[0].startswith("X:11.00 Y:5.00")  # relative adds
    ask(fake, "G28 X")  # homes only X
    assert ask(fake, "M114")[0].startswith("X:0.00 Y:5.00")
    assert "echo:  M92 X100.00 Y80.00 Z400.00 E500.00" in ask(fake, "M503")


# --- line numbers and checksums -----------------------------------------------------------------------------------------


def test_checksum_helper_matches_the_capture():
    assert xor_checksum("N1 M105") == 38
    assert xor_checksum("N2 M105") == 37
    assert numbered_line(2, "M105") == "N2 M105*37"


def test_m110_then_numbered_lines_run(fake):
    assert ask(fake, "M110 N0") == ["ok P15 B3"]
    assert ask(fake, "N1 M105*38") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]
    assert ask(fake, numbered_line(2, "M105")) == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


def test_checksum_mismatch_asks_for_resend_and_does_not_run(fake):
    ask(fake, "M110 N0")
    ask(fake, "N1 M105*38")
    # the capture's bad line: N2 with N1's checksum
    assert ask(fake, "N2 M105*38") == ["Error:checksum mismatch, Last Line: 1", "Resend: 2", "ok"]
    # the counter did not move: the corrected N2 is accepted next
    assert ask(fake, "N2 M105*37") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


def test_numbered_m110_reset_is_accepted_on_a_fresh_fake():
    # the documented handshake: N0 M110 N0*<xor>, then lines start at N1
    fake = FakeMarlin()
    assert ask(fake, numbered_line(0, "M110 N0")) == ["ok P15 B3"]
    assert ask(fake, "N1 M105*38") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]
    assert ask(fake, numbered_line(2, "M105")) == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


def test_numbered_m110_reset_still_verifies_its_checksum():
    fake = FakeMarlin()
    ask(fake, "M110 N0")
    ask(fake, "N1 M105*38")
    assert ask(fake, "N0 M110 N0*0") == ["Error:checksum mismatch, Last Line: 1", "Resend: 2", "ok"]
    assert ask(fake, numbered_line(0, "M110 N0")) == ["ok P15 B3"]  # good checksum resets
    assert ask(fake, "N1 M105*38")[0].startswith("ok T:")


def test_out_of_order_number_asks_for_the_expected_line(fake):
    ask(fake, "M110 N0")
    ask(fake, "N1 M105*38")
    # correctly checksummed but wrong number: the documented line-number
    # error text, not a checksum mismatch
    assert ask(fake, numbered_line(3, "M105")) == [
        "Error:Line Number is not Last Line Number+1, Last Line: 1", "Resend: 2", "ok"]


def test_checksum_without_line_number_is_rejected_and_not_run(fake):
    ask(fake, "M110 N0")
    ask(fake, "N1 M105*38")
    # documented error for a checksum with no N prefix, whether the xor is
    # right or wrong; the command must not execute (no temperature line)
    expected = ["Error:No Line Number with checksum, Last Line: 1", "Resend: 2", "ok"]
    assert ask(fake, "M105*0") == expected
    assert ask(fake, f"M105*{xor_checksum('M105')}") == expected


def test_out_of_order_numbered_m110_is_not_a_reset(fake):
    # Review N2: only N0 M110 N0 is the reset; N7 M110 N0 when N2 is expected
    # must be rejected and must not execute (counter stays at 1)
    ask(fake, "M110 N0")
    ask(fake, "N1 M105*38")
    assert ask(fake, numbered_line(7, "M110 N0")) == [
        "Error:Line Number is not Last Line Number+1, Last Line: 1", "Resend: 2", "ok"]
    assert ask(fake, numbered_line(2, "M105"))[0].startswith("ok T:")


def test_pipelined_burst_replies_are_pinned_but_not_a_recovery_path(fake):
    # Review N1 / ADR-0007: a driver keeps one line in flight and never
    # replays a suffix (a later line may already have executed). Sending a
    # burst is an invalid host; only the fake's bench-unverified error
    # replies are pinned here -- no whole-burst resend recovery is asserted.
    ask(fake, "M110 N0")
    ask(fake, "N1 M105*38")
    burst = "\n".join(["N2 M105*38", numbered_line(3, "M105"), numbered_line(4, "M105")]) + "\n"
    fake.write(burst)
    checksum_triple = ["Error:checksum mismatch, Last Line: 1", "Resend: 2", "ok"]
    number_triple = ["Error:Line Number is not Last Line Number+1, Last Line: 1", "Resend: 2", "ok"]
    assert lines(fake) == checksum_triple + number_triple * 2
    # the rejected lines did not execute or move the counter: the single
    # rejected pending line (N2, corrected) is accepted next
    assert ask(fake, "N2 M105*37") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


def test_drop_ok_then_resending_the_same_numbered_line_is_rejected(fake):
    # the fault-injector combination: ok lost, host resends N1. Pinned
    # convention: Marlin rejects n != last+1, so the resend is NOT re-run.
    # M105's single line carries its ok, so use M114 to see a separate ok drop
    fake2 = FakeMarlin()
    ask(fake2, "M110 N0")
    fake2.drop_next_ok()
    assert ask(fake2, "N1 M114*" + str(xor_checksum("N1 M114"))) == [
        "X:0.00 Y:0.00 Z:0.00 E:0.00 Count X:0 Y:0 Z:0"]  # reply ok swallowed
    assert ask(fake2, "N1 M114*" + str(xor_checksum("N1 M114"))) == [
        "Error:Line Number is not Last Line Number+1, Last Line: 1", "Resend: 2", "ok"]  # duplicate not re-run
    assert ask(fake2, numbered_line(2, "M114"))[-1] == "ok P15 B3"


def test_m110_without_parameter_resets_the_counter(fake):
    ask(fake, "M110 N0")
    ask(fake, "N1 M105*38")
    ask(fake, "M110")
    assert ask(fake, "N1 M105*38")[0].startswith("ok T:")


# --- M155 autoreport -----------------------------------------------------------------------------------------------------


def test_m155_sends_temperature_reports_every_interval_of_the_fake_clock(fake):
    assert ask(fake, "M155 S3") == ["ok P15 B3"]
    fake.advance(2)
    assert lines(fake) == []
    fake.advance(1)
    assert lines(fake) == ["T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]  # no ok prefix
    fake.advance(6)
    assert len(lines(fake)) == 2
    assert ask(fake, "M155 S0") == ["ok P15 B3"]
    fake.advance(9)
    assert lines(fake) == []


# --- the fake SD card -------------------------------------------------------------------------------------------------------


def test_sd_card_listing_selection_and_status(fake):
    assert ask(fake, "M21") == ["echo:SD card ok", "ok P15 B3"]
    assert ask(fake, "M20") == ["Begin file list", "EXAMPLE1.GCO 12345", "EXAMPLE2.GCO 6789",
                                 "End file list", "ok P15 B3"]
    assert ask(fake, "M27") == ["Not SD printing", "ok P15 B3"]
    assert ask(fake, "M23 EXAMPLE2.GCO") == ["echo:Selected file: EXAMPLE2.GCO", "ok P15 B3"]
    assert ask(fake, "M23 DOESNOT.GCO") == ["echo:File not found", "ok P15 B3"]


def test_sd_printing_progress_pause_and_abort(fake):
    ask(fake, "M23 EXAMPLE2.GCO")
    assert ask(fake, "M24") == ["//action:resume", "ok P15 B3"]       # F6 (capture 2)
    fake.advance(2)  # 1000 bytes per fake second by default
    assert ask(fake, "M27") == ["SD printing byte 2000/6789", "ok P15 B3"]
    assert ask(fake, "M25") == ["//action:pause", "ok P15 B3"]  # pause (F6)
    fake.advance(5)
    assert ask(fake, "M27") == ["SD printing byte 2000/6789", "ok P15 B3"]
    # F7 idle queue: the abort runs at once (abort G-code lines), then M524 gets its ok (capture 3).
    assert ask(fake, "M524") == ['echo:enqueueing "G28XY"',
                                   "X:0.00 Y:0.00 Z:5.00 E:0.00 Count X:0 Y:0 Z:2000", "ok P15 B3"]
    assert ask(fake, "M27") == ["Not SD printing", "ok P15 B3"]


def test_sd_print_finishes_at_end_of_file():
    fake = FakeMarlin(files=[("SMALL.GCO", 1500)])
    ask(fake, "M23 SMALL.GCO")
    ask(fake, "M24")
    fake.advance(1.499)
    assert lines(fake) == []  # not finished just before the exact end
    fake.advance(0.001)  # exactly 1500 bytes at 1000 B/s
    assert lines(fake) == ["Done printing file"]   # no period (VERIFY 5)
    assert ask(fake, "M27") == ["Not SD printing", "ok P15 B3"]


def test_print_progress_independent_of_advance_step_size():
    stepped = FakeMarlin(files=[("SMALL.GCO", 1500)], print_speed_bps=999)
    ask(stepped, "M23 SMALL.GCO")
    ask(stepped, "M24")
    for _ in range(1000):
        stepped.advance(0.001)
    big = FakeMarlin(files=[("SMALL.GCO", 1500)], print_speed_bps=999)
    ask(big, "M23 SMALL.GCO")
    ask(big, "M24")
    big.advance(1)
    assert ask(stepped, "M27") == ask(big, "M27") == ["SD printing byte 999/1500", "ok P15 B3"]


def test_m24_without_selected_file_says_so(fake):
    assert ask(fake, "M24") == ["echo:No SD file selected", "ok P15 B3"]
    assert ask(fake, "M27") == ["Not SD printing", "ok P15 B3"]


def test_no_sd_card():
    fake = FakeMarlin(sd_present=False)
    assert ask(fake, "M21") == ["echo:SD open failed", "ok P15 B3"]
    assert ask(fake, "M20") == ["echo:SD open failed", "ok P15 B3"]


# --- busy dwell ---------------------------------------------------------------------------------------------------------------------------------


def test_g4_dwell_says_busy_processing_until_it_ends(fake):
    assert ask(fake, "G4 S5") == []  # no ok while the dwell runs
    fake.advance(2)
    assert lines(fake) == ["echo:busy: processing", "echo:busy: processing"]
    assert ask(fake, "M105") == []  # queued behind the dwell, not answered yet
    fake.advance(3)
    reply = lines(fake)
    assert reply[-2:] == ["ok P15 B3", "ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]  # P15 B3 is decorative, not queue depth


def test_busy_boundary_first_line_after_one_interval(fake):
    # pinned semantics: first busy at exactly start+busy_interval_s, so a
    # dwell of exactly one interval shows no busy line at all
    ask(fake, "G4 S1")
    fake.advance(1)
    assert lines(fake) == ["ok P15 B3"]


def test_g4_milliseconds_and_zero_dwell(fake):
    ask(fake, "G4 P500")
    fake.advance(0.5)
    assert lines(fake) == ["ok P15 B3"]
    assert ask(fake, "G4 S0") == ["ok P15 B3"]


# --- the dummy sensors never warm up: heating watch and halt --------------------------------------------------------------


@pytest.mark.parametrize("command,target", [
    ("M104 S210", "T:25.00 /210.00"),
    ("M140 S60", "B:25.00 /60.00"),
])
def test_heating_never_reaches_its_target_and_the_watch_kills(fake, command, target):
    assert ask(fake, command) == ["ok P15 B3"]
    assert target in ask(fake, "M105")[0]  # target set, sensor still at ambient
    fake.advance(fake.heating_watch_s - 1)
    assert lines(fake) == []  # not yet: the watch period has not passed
    fake.advance(1)  # exactly at the watch time it fires
    assert fake.now == fake.heating_watch_s
    assert lines(fake) == ["Error:Heating failed, system stopped! Heater_ID: 0",
                            "Error:Printer halted. kill() called!"]
    assert fake.halted
    assert ask(fake, "M105") == []  # silence after the kill
    fake.advance(60)
    assert lines(fake) == []


@pytest.mark.parametrize("command", ["M109 S200", "M190 S60"])
def test_waiting_for_temperature_ends_in_the_heating_kill(fake, command):
    assert ask(fake, command) == []  # a wait answers only on arrival -- which never comes
    fake.advance(fake.heating_watch_s + 1)
    reply = lines(fake)
    assert reply[-2:] == ["Error:Heating failed, system stopped! Heater_ID: 0",
                           "Error:Printer halted. kill() called!"]
    # only busy lines and heat-wait W: reports before the kill (stage A F5)
    assert all(line == "echo:busy: processing" or " W:" in line for line in reply[:-2])
    assert not any(line == "ok" or line.startswith("ok ") for line in reply)
    assert fake.halted


def test_switching_the_heater_off_cancels_the_watch(fake):
    ask(fake, "M104 S210")
    ask(fake, "M104 S0")
    fake.advance(60)
    assert lines(fake) == []
    assert not fake.halted
    assert ask(fake, "M105") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


def test_m112_halts_immediately_and_then_silence(fake):
    assert ask(fake, "M112") == ["Error:Printer halted. kill() called!"]
    assert fake.halted and fake.is_open  # the port stays open, the printer is dead
    assert ask(fake, "M105") == []
    fake.advance(10)
    assert lines(fake) == []


def test_m112_bypasses_a_pending_dwell():
    # BLOCKING finding: EMERGENCY_PARSER means M112 must not queue behind G4.
    fake = FakeMarlin()
    assert ask(fake, "G4 S60") == []
    fake.advance(1)
    assert lines(fake) == ["echo:busy: processing"]
    assert ask(fake, "M112") == ["Error:Printer halted. kill() called!"]
    assert fake.halted and fake.now == 1.0  # halted at t=1, not t=60
    fake.advance(120)
    assert lines(fake) == []  # no dwell ok ever follows


def test_m112_bypasses_a_pending_heat_wait():
    fake = FakeMarlin()
    assert ask(fake, "M109 S200") == []
    assert ask(fake, "M112") == ["Error:Printer halted. kill() called!"]
    assert fake.halted
    fake.advance(60)
    assert lines(fake) == []


def test_m410_discards_pending_dwell_and_queue_at_once():
    fake = FakeMarlin()
    ask(fake, "G4 S60")
    ask(fake, "M105")  # queued behind the dwell
    fake.advance(1)
    lines(fake)  # drain the busy line
    assert ask(fake, "M410") == ["ok P15 B3"]
    fake.advance(120)
    assert lines(fake) == []  # neither the dwell ok nor the queued M105 answer
    assert not fake.halted


def test_m999_does_not_recover_a_halt_but_a_power_cycle_does(fake):
    # ADR-0007 v4 stage 1: no M999/firmware_restart recovery -- after M112
    # the user power-cycles and reconnects (review N4, superseded by v4).
    ask(fake, "M112")
    lines(fake)
    assert ask(fake, "M999") == []
    assert fake.halted
    fake.power_cycle()
    assert not fake.halted
    assert ask(fake, "M105") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


def test_lines_sent_while_halted_are_dropped_not_queued(fake):
    ask(fake, "M112")
    lines(fake)
    for _ in range(50):
        fake.write_line("M105")
    assert lines(fake) == [] and fake.in_waiting == 0


def test_advanced_ok_p_b_are_decorative_and_constant():
    # NO planner/receive-buffer model exists here (review finding 5): P15 B3
    # is the captured shape and must not track the fake's internal queue.
    # ADR-0007: a driver keeps one ordinary command in flight and parses
    # "ok P.. B.." as a plain ok, never as flow-control space.
    fake = FakeMarlin()
    ask(fake, "G4 S5")
    for _ in range(10):
        fake.write_line("M114")
    fake.advance(5)
    reply = lines(fake)
    assert reply[4] == "ok P15 B3"  # dwell ok: 10 lines still queued, P unchanged
    assert all(line == "ok P15 B3" for line in reply if line.startswith("ok P"))
    assert reply[-1] == "ok P15 B3"


@pytest.mark.parametrize("command", ["M109 S200", "M190 S60"])
def test_m108_breaks_a_pending_heat_wait_at_once(fake, command):
    # EMERGENCY_PARSER: M108 must not queue behind the wait (finding 6).
    # ASSUMPTION pinned here: the terminated wait answers with its single
    # ok, M108 gets no second ok (module docstring). ADR-0007 cuts M108
    # injection from the driver, so this only pins the fake's wire model.
    # The heater target stays set, so clear it before advancing far enough
    # for the dummy-sensor heating watch to fire.
    assert ask(fake, command) == []
    assert ask(fake, "M108") == ["ok P15 B3"]
    assert not fake.halted
    cleared = "M104 S0" if command.startswith("M109") else "M140 S0"
    assert ask(fake, cleared) == ["ok P15 B3"]
    fake.advance(60)
    reply = lines(fake)
    assert not any("Printer halted" in line for line in reply)


# --- fault injection ------------------------------------------------------------------------------------------------------


def test_drop_next_ok_swallows_only_the_ok(fake):
    fake.drop_next_ok()
    assert ask(fake, "M114") == ["X:0.00 Y:0.00 Z:0.00 E:0.00 Count X:0 Y:0 Z:0"]
    assert ask(fake, "M114")[-1] == "ok P15 B3"  # the fault was one-shot


def test_corrupt_next_reply_flips_a_byte(fake):
    fake.corrupt_next_reply()
    reply = ask(fake, "M105")
    # exact expectation: byte 2 (the space after ok) flips to X
    assert reply == ["okXT:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]
    assert ask(fake, "M105") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


def test_disconnect_drops_the_link_until_reconnect(fake):
    fake.write_line("M105")  # output pending at the moment the cable is pulled
    assert fake.in_waiting > 0
    fake.disconnect()
    assert not fake.is_open
    assert fake.in_waiting == 0  # the pending reply is really gone
    with pytest.raises(SerialException):
        fake.read()
    with pytest.raises(SerialException):
        fake.readline()
    with pytest.raises(SerialException):
        fake.write_line("M105")
    fake.reconnect()
    assert fake.is_open
    assert ask(fake, "M105") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


def test_clock_refuses_to_go_backwards(fake):
    with pytest.raises(ValueError):
        fake.advance(-1)


def test_plain_ok_mode(fake):
    plain = FakeMarlin(advanced_ok=False)
    assert ask(plain, "M21") == ["echo:SD card ok", "ok"]
    assert ask(plain, "M105") == ["ok T:25.00 /0.00 B:25.00 /0.00 @:0 B@:0"]


# --- round 4: per-instance capabilities (review N1) ---------------------------------------------------------------


def test_caps_explicit_zero_is_kept_and_missing_is_omitted():
    fake = FakeMarlin(caps={"THERMAL_PROTECTION": False, "SERIAL_XON_XOFF": True,
                            "LONG_FILENAME": False, "EMERGENCY_PARSER": None})
    reply = ask(fake, "M115")
    assert "Cap:THERMAL_PROTECTION:0" in reply
    assert "Cap:SERIAL_XON_XOFF:1" in reply
    assert "Cap:LONG_FILENAME:0" in reply
    assert not any(line.startswith("Cap:EMERGENCY_PARSER") for line in reply)
    assert fake.cap("THERMAL_PROTECTION") is False
    assert fake.cap("EMERGENCY_PARSER") is None  # missing, not False
    assert fake.cap("NOSUCHCAP") is None
    # Per-instance: another fake keeps the defaults (no global mutation).
    default = FakeMarlin()
    assert default.cap("THERMAL_PROTECTION") is True
    assert "Cap:EMERGENCY_PARSER:1" in ask(default, "M115")


def test_board_without_emergency_parser_does_not_halt_on_m112():
    for caps in ({"EMERGENCY_PARSER": False}, {"EMERGENCY_PARSER": None}):
        fake = FakeMarlin(caps=caps)
        reply = ask(fake, "M112")
        assert not fake.halted
        assert reply[0].startswith("echo:Unknown command")
        assert ask(fake, "M105")[0].startswith("ok T:")  # still answers


def test_board_without_sdcap_answers_sd_codes_as_unknown():
    for caps in ({"SDCARD": False}, {"SDCARD": None}):
        fake = FakeMarlin(caps=caps)
        for command in ("M21", "M20", "M23 EXAMPLE1.GCO", "M24", "M25", "M27", "M524"):
            reply = ask(fake, command)
            assert reply[0].startswith("echo:Unknown command"), command
            assert reply[-1] == "ok P15 B3"


def test_m524_unknown_on_older_firmware_keeps_printing():
    fake = FakeMarlin(m524_supported=False)
    ask(fake, "M23 EXAMPLE2.GCO")
    ask(fake, "M24")
    fake.advance(1)
    reply = ask(fake, "M524")
    assert reply[0].startswith("echo:Unknown command") and reply[-1] == "ok P15 B3"
    fake.advance(1)
    assert ask(fake, "M27") == ["SD printing byte 2000/6789", "ok P15 B3"]  # not stopped


# --- round 4: exact SD names (review N2) --------------------------------------------------------------------------


def test_sd_names_are_kept_and_matched_exactly_as_listed():
    fake = FakeMarlin(files=[("MixedCase.GCO", 123), ("EXAMPLE1.GCO", 12345)])
    assert ask(fake, "M20") == ["Begin file list", "MixedCase.GCO 123", "EXAMPLE1.GCO 12345",
                                 "End file list", "ok P15 B3"]
    assert ask(fake, "M23 MixedCase.GCO") == ["echo:Selected file: MixedCase.GCO", "ok P15 B3"]
    # Wrong case, quoted and long-name forms do not match the listed name.
    assert ask(fake, "M23 mixedcase.gco") == ["echo:File not found", "ok P15 B3"]
    assert ask(fake, 'M23 "MixedCase.GCO"') == ["echo:File not found", "ok P15 B3"]
    assert ask(fake, "M23 EXAMPLE1.gco") == ["echo:File not found", "ok P15 B3"]


def test_overlong_listed_name_is_shown_raw_and_long_name_is_display_only():
    fake = FakeMarlin(files=[("TOOLONGNAME123.GCO", 10), ("SHORT.GCO", 20, "a long name.gcode")])
    assert ask(fake, "M20") == ["Begin file list", "TOOLONGNAME123.GCO 10",
                                 "SHORT.GCO 20 /a long name.gcode",
                                 "End file list", "ok P15 B3"]
    assert ask(fake, "M23 a long name.gcode") == ["echo:File not found", "ok P15 B3"]
    assert ask(fake, "M23 SHORT.GCO") == ["echo:Selected file: SHORT.GCO", "ok P15 B3"]


# --- round 4: injectable card removal (review N3) ------------------------------------------------------------------


def test_remove_card_during_progress_ends_the_job():
    fake = FakeMarlin()
    ask(fake, "M23 EXAMPLE2.GCO")
    ask(fake, "M24")
    fake.advance(1)
    fake.remove_card()
    fake.advance(5)
    assert lines(fake) == []  # the removed card's print does not finish/advance
    assert ask(fake, "M27") == ["Not SD printing", "ok P15 B3"]
    assert ask(fake, "M21") == ["echo:SD open failed", "ok P15 B3"]
    assert ask(fake, "M20") == ["echo:SD open failed", "ok P15 B3"]
    assert ask(fake, "M23 EXAMPLE2.GCO") == ["echo:File not found", "ok P15 B3"]
    assert ask(fake, "M24") == ["echo:No SD file selected", "ok P15 B3"]
    fake.insert_card()
    assert ask(fake, "M20")[1] == "EXAMPLE1.GCO 12345"


def test_remove_card_between_select_and_start():
    fake = FakeMarlin()
    ask(fake, "M23 EXAMPLE1.GCO")
    fake.remove_card()
    assert ask(fake, "M24") == ["echo:No SD file selected", "ok P15 B3"]
    assert ask(fake, "M27") == ["Not SD printing", "ok P15 B3"]
    fake.set_sd_present(True)
    assert ask(fake, "M24") == ["echo:No SD file selected", "ok P15 B3"]  # selection died with the card


def test_remove_card_during_listing_aborts_it():
    def pull_after_first(fake_, index):
        if index == 0:
            fake_.remove_card()
    fake = FakeMarlin(m20_hook=pull_after_first)
    assert ask(fake, "M20") == ["Begin file list", "EXAMPLE1.GCO 12345",
                                 "echo:SD open failed", "ok P15 B3"]


# --- round 4: blocking / raising readline (review N4) -------------------------------------------------------------


def test_blocking_readline_holds_past_a_join_bound_until_released():
    fake = BlockingFakeMarlin()
    started = threading.Event()
    result = []

    def read_one():
        started.set()
        try:
            result.append(fake.readline())
        except SerialException as exc:  # released after close(): like pyserial
            result.append(exc)

    thread = threading.Thread(target=read_one, daemon=True)
    thread.start()
    assert started.wait(2)
    thread.join(0.3)  # a bounded join, as in close(): the reader is still alive
    assert thread.is_alive()
    fake.close()  # a wedged close must not wake/kill the reader either
    thread.join(0.3)
    assert thread.is_alive()
    fake.release_readline()
    thread.join(2)
    assert not thread.is_alive()
    assert isinstance(result[0], SerialException)


def test_blocking_readline_returns_arriving_data_without_release():
    fake = BlockingFakeMarlin()
    result = []
    thread = threading.Thread(target=lambda: result.append(fake.readline()), daemon=True)
    thread.start()
    thread.join(0.3)
    assert thread.is_alive()
    fake.write_line("M105")
    thread.join(2)
    assert not thread.is_alive()
    assert result[0].startswith(b"ok T:")


def test_read_raises_with_raising_fake_and_injected_error():
    fake = RaisingFakeMarlin()
    with pytest.raises(SerialException):
        fake.readline()
    with pytest.raises(SerialException):
        fake.read()
    other = FakeMarlin()
    other.fail_reads()
    with pytest.raises(SerialException):
        other.readline()
    other.set_read_error(OSError("usb gone"))
    with pytest.raises(OSError):
        other.read()
    other.set_read_error(None)
    assert ask(other, "M105")[0].startswith("ok T:")


# --- stage A: SD autoreports, SD-internal long commands, heat waits (F1-F6, F9, F10) ------------------------------


def test_m27_s3_autoreports_while_printing_and_is_silent_without_a_file():
    fake = FakeMarlin()
    assert ask(fake, "M27 S3") == ["ok P15 B3"]
    fake.advance(10)
    assert lines(fake) == []                       # bench build: silent with no print
    ask(fake, "M23 EXAMPLE1.GCO")
    ask(fake, "M24")
    fake.advance(3)
    out = lines(fake)
    assert sum(l.startswith("SD printing byte") for l in out) == 1
    fake.advance(3)
    out = lines(fake)
    assert sum(l.startswith("SD printing byte") for l in out) == 1


def test_m27_s3_idle_variant_sends_not_sd_printing_each_tick():
    fake = FakeMarlin(sd_report_idle=True)
    ask(fake, "M27 S3")
    fake.advance(3)
    assert lines(fake) == ["Not SD printing"]
    fake.advance(3)
    assert lines(fake) == ["Not SD printing"]


def test_m27_s3_autoreport_continues_during_sd_dwell_and_pause():
    fake = FakeMarlin(busy_interval_s=2.0)
    ask(fake, "M27 S3")
    ask(fake, "M23 EXAMPLE1.GCO")
    ask(fake, "M24")
    fake.begin_sd_dwell(10)
    ask(fake, "M105")                              # queued behind the SD dwell
    fake.advance(10)
    out = lines(fake)
    assert any(l.startswith("SD printing byte") for l in out)      # reports during the dwell
    assert "echo:busy: processing" in out                          # busy meanwhile (capture 1/2)
    ask(fake, "M25")
    lines(fake)
    fake.advance(3)
    out = lines(fake)
    assert any(l.startswith("SD printing byte") for l in out)      # and while paused, same byte


def test_host_command_queued_behind_sd_heat_wait_answers_at_its_end():
    fake = FakeMarlin(busy_interval_s=2.0, heat_busy=False)
    ask(fake, "M23 EXAMPLE1.GCO")
    ask(fake, "M24")
    fake.begin_sd_heat_wait(20)
    ask(fake, "M105")
    fake.advance(19)
    out = lines(fake)
    assert not any(l.startswith("ok") for l in out)                # nothing answered yet
    fake.advance(1)
    out = lines(fake)
    assert any(l.startswith("ok T:") for l in out)                 # the queued M105 answers at the end


def test_sd_heat_wait_reports_w_and_optionally_no_busy_and_suppresses_m155():
    fake = FakeMarlin(heat_busy=False, busy_interval_s=2.0)
    ask(fake, "M155 S2")
    fake.begin_sd_heat_wait(30)
    fake.advance(30)
    out = lines(fake)
    w_lines = [l for l in out if " W:" in l]
    assert w_lines and all(" W:" in l for l in out)                 # only wait-loop lines (M155 suppressed)
    assert len(w_lines) == 29                                        # exactly one per second (t=1..29)
    assert all(l.endswith(" W:?") for l in w_lines[:19])            # outside residency: W:?
    numeric = [l.rsplit(" W:", 1)[1] for l in w_lines[19:]]
    assert numeric == [str(n) for n in range(10, 0, -1)]            # residency countdown W:10..W:1
    assert not any("busy" in l for l in out)


def test_sd_heat_wait_default_busy_lines_before_queued_answer():
    fake = FakeMarlin(busy_interval_s=2.0)                           # heat_busy defaults True
    ask(fake, "M23 EXAMPLE1.GCO")
    ask(fake, "M24")
    fake.begin_sd_heat_wait(20)
    ask(fake, "M105")                                                # queued behind the heat wait
    fake.advance(19)
    out = lines(fake)
    assert any(l == "echo:busy: processing" for l in out)           # busy lines during the wait
    assert not any(l.startswith("ok") for l in out)                 # but no answer yet
    fake.advance(1)
    out = lines(fake)
    assert any(l.startswith("ok T:") for l in out)                  # the queued M105 answers at the end


def test_m155_autoreport_fires_during_a_dwell():
    fake = FakeMarlin(busy_interval_s=2.0)
    ask(fake, "M155 S2")
    fake.begin_sd_dwell(6)
    fake.advance(6)
    out = lines(fake)
    assert sum(l.startswith("T:") and " W:" not in l for l in out) >= 2   # capture 1


def test_done_printing_line_has_no_period():
    fake = FakeMarlin(files=[("SMALL.GCO", 1000)])
    ask(fake, "M23 SMALL.GCO")
    ask(fake, "M24")
    fake.advance(1)
    assert lines(fake) == ["Done printing file"]


def test_received_records_every_host_line_and_power_cycle_clears_sd_autoreport():
    fake = FakeMarlin()
    ask(fake, "M27 S3")
    ask(fake, "M23 EXAMPLE1.GCO")
    ask(fake, "M24")
    assert fake.received[:3] == ["M27 S3", "M23 EXAMPLE1.GCO", "M24"]
    fake.power_cycle()
    fake.advance(9)
    assert lines(fake) == []


# --- round 4: power_cycle resets volatile state (review N5) -------------------------------------------------------


def test_power_cycle_resets_position_mode_and_steps():
    fake = FakeMarlin()
    ask(fake, "M112")
    assert fake.halted
    fake.power_cycle()
    ask(fake, "G91")
    ask(fake, "G1 X10")
    ask(fake, "M92 X100")
    assert ask(fake, "M114")[0].startswith("X:10.00")
    fake.power_cycle()
    reply = ask(fake, "M114")
    assert reply[0].startswith("X:0.00 Y:0.00 Z:0.00 E:0.00 Count X:0")
    ask(fake, "G1 X5")  # absolute again after the reboot, not +5 relative
    assert ask(fake, "M114")[0].startswith("X:5.00")
    ask(fake, "M92 X100")
    fake.power_cycle()
    # Steps back to the defaults: X5 at 80 steps/mm is Count X:400, not 500.
    ask(fake, "G1 X5")
    assert "Count X:400" in ask(fake, "M114")[0]


# --- stage B: F7 EP-bound M524 deferral and F8 M118 ------------------------------------------------------------------


def test_ep_m524_during_sd_dwell_flags_only_and_drops_queued_lines_at_dwell_end():
    fake = FakeMarlin()
    ask(fake, "M23 EXAMPLE1.GCO")
    ask(fake, "M24")
    fake.begin_sd_dwell(10)
    fake.write_line("M524")                      # received while the dwell executes: flag only
    assert lines(fake) == []
    fake.write_line("M118 AMPI-MARK-1-1")        # queued meanwhile: dropped by the abort's queue clear
    fake.write_line("M105")
    fake.advance(10)
    out = lines(fake)
    assert out.count("ok P15 B3") == 0           # neither M524 nor the queued lines get an ok
    assert 'echo:enqueueing "G28XY"' in out
    assert "X:0.00 Y:0.00 Z:5.00 E:0.00 Count X:0 Y:0 Z:2000" in out
    assert ask(fake, "M27") == ["Not SD printing", "ok P15 B3"]   # print stopped, file closed
    assert ask(fake, "M118 AMPI-MARK-1-2") == ["AMPI-MARK-1-2", "ok P15 B3"]  # a later marker survives


def test_ep_m524_during_host_dwell_keeps_the_host_commands_own_ok_first():
    fake = FakeMarlin()
    ask(fake, "G4 S5")                            # host dwell starts executing (no reply yet)
    fake.write_line("M524")
    fake.advance(5)
    out = [line for line in lines(fake) if not line.startswith("echo:busy")]
    assert out[0] == "ok P15 B3"                  # the ahead command's ok comes first (VERIFY 1/8)
    assert out[1] == 'echo:enqueueing "G28XY"'    # then the abort; no M524 ok ever (capture 2)


def test_ep_m524_on_idle_queue_aborts_at_once_then_ok():
    fake = FakeMarlin()
    assert ask(fake, "M524") == ['echo:enqueueing "G28XY"',
                                  "X:0.00 Y:0.00 Z:5.00 E:0.00 Count X:0 Y:0 Z:2000", "ok P15 B3"]


def test_ep_m524_without_abort_gcode_emits_no_abort_lines():
    fake = FakeMarlin(sd_abort_gcode=None)
    assert ask(fake, "M524") == ["ok P15 B3"]


def test_m118_bare_and_e1_forms():
    fake = FakeMarlin()
    assert ask(fake, "M118 AMPI-MARK-7f3a") == ["AMPI-MARK-7f3a", "ok P15 B3"]
    assert ask(fake, "M118 E1 AMPI-MARK-7f3b") == ["echo:AMPI-MARK-7f3b", "ok P15 B3"]
    assert ask(fake, "M118 hello world") == ["hello world", "ok P15 B3"]


def test_ep_m524_flag_stops_sd_reports_and_m410_clears_the_flag():
    for idle in (False, True):
        fake = FakeMarlin(sd_report_idle=idle)
        ask(fake, "M27 S3")
        ask(fake, "M23 EXAMPLE1.GCO")
        ask(fake, "M24")
        fake.begin_sd_dwell(10)
        fake.write_line("M524")                       # flagged only, dwell still executing
        fake.advance(3)
        out = lines(fake)
        assert "Not SD printing" in out               # fetching stopped: no print reported any more
        assert not any(line.startswith("SD printing byte") for line in out)
        fake.write_line("M410")                       # clears the pending abort (and the dwell)
        fake.advance(12)
        out = lines(fake)
        assert not any("enqueueing" in line for line in out)   # the abort never runs


def test_ep_m524_no_later_ok_for_m524_itself():
    fake = FakeMarlin()
    ask(fake, "G4 S5")                                # host dwell executing
    fake.write_line("M524")
    fake.advance(10)
    out = lines(fake)
    assert out.count("ok P15 B3") == 1                # only the host dwell's own ok; never one for M524


def test_fake_stopped_state_bench_shapes():
    fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
    fake.trigger_old_mintemp_block()
    lines(fake)   # drain the block
    assert ask(fake, "G4 P2000") == []          # dwell pending, no ok yet
    fake.advance(2.0)
    assert lines(fake) == ["ok"]               # non-move runs normally while stopped
    out = ask(fake, "G0 F100")
    assert out[0].startswith("Printer stopped due to errors.") and not out[0].startswith("Error:")
    assert out[1] == "ok"                      # unprefixed refusal line + ok
    assert ask(fake, "M108") == ["ok"]         # ok only
    assert ask(fake, "M112") == ["ok"]         # ok only, no halt
    assert not fake.halted
    out = ask(fake, "M0 S3")
    assert out == []
    fake.advance(3.0)
    assert lines(fake) == ["ok"]               # M0 S3 ok after its time-out


def test_fake_halt_during_dwell_still_sends_pending_ok():
    fake = FakeMarlin(firmware_1x=True, mintemp_fixed=True)
    ask(fake, "G4 P3000")
    fake.advance(1.0)
    fake.trigger_old_mintemp_block()           # halt fires while the dwell runs
    lines(fake)                                # drain the block lines
    fake.advance(2.0)
    assert lines(fake) == ["ok"]               # the G4's own ok at its normal end


def test_fake_m999_flushes_rest_of_the_write():
    fake = FakeMarlin()
    fake.write("M999\nG4 P5000\n")          # one write, board idle (bench)
    out = lines(fake)
    assert out[0] == "Resend: 1" and out.count("ok P15 B3") == 2
    assert "G4 P5000" not in fake.received  # flushed with the receive buffer
    fake.advance(6.0)
    assert lines(fake) == []                # no dwell ok follows: the G4 never ran
