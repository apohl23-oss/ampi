"""Tests for ampi/extensions/terminal/log.py (ADR-0010 §4, PLAN step 3)."""

import pytest

from ampi.extensions.terminal.log import (
    DEFAULT_CAPACITY,
    MAX_TEXT_LENGTH,
    TerminalEntry,
    TerminalLog,
    clean_text,
)


def test_append_assigns_monotonic_seq_starting_at_one():
    log = TerminalLog()
    first = log.append("sent", "M105", "manual", "c1", time=100.0)
    second = log.append("received", "T:21.5", "manual", "c1", time=100.5)
    assert (first.seq, second.seq) == (1, 2)
    assert first.to_dict() == {
        "seq": 1, "time": 100.0, "direction": "sent", "text": "M105",
        "source": "manual", "command_id": "c1",
    }
    assert log.last_seq == 2
    assert log.first_seq == 1


def test_default_capacity_is_2000():
    assert DEFAULT_CAPACITY == 2000
    assert TerminalLog().capacity == 2000


def test_ring_evicts_oldest_but_seq_keeps_counting():
    log = TerminalLog(capacity=3)
    for i in range(5):
        log.append("received", f"line{i}", "unattributed")
    assert [e.text for e in log] == ["line2", "line3", "line4"]
    assert [e.seq for e in log] == [3, 4, 5]
    assert len(log) == 3
    assert log.first_seq == 3
    assert log.last_seq == 5
    # Next append continues the sequence instead of reusing an evicted seq.
    assert log.append("received", "line5", "unattributed").seq == 6


def test_capacity_must_be_positive():
    with pytest.raises(ValueError):
        TerminalLog(capacity=0)


def test_since_returns_newer_entries_oldest_first():
    log = TerminalLog(capacity=3)
    for i in range(5):
        log.append("received", f"line{i}", "firmware-event")
    assert [e.seq for e in log.since(0)] == [3, 4, 5]
    assert [e.seq for e in log.since(3)] == [4, 5]
    assert log.since(5) == []
    assert log.since(99) == []


def test_since_respects_limit_from_the_oldest_side():
    log = TerminalLog()
    for i in range(4):
        log.append("received", f"line{i}", "manual")
    assert [e.seq for e in log.since(0, limit=2)] == [1, 2]
    assert log.since(0, limit=0) == []


def test_emitted_seq_gap_after_eviction_is_visible_to_caller():
    log = TerminalLog(capacity=2)
    log.append("sent", "M105", "manual", "seen-by-browser")
    log.append("received", "ok", "manual")
    log.append("received", "later", "manual")
    log.append("received", "even later", "manual")
    missed = log.since(1)
    assert missed[0].seq == 3  # seq 2 was evicted; the caller can see the gap


def test_recent_returns_most_recent_in_chronological_order():
    log = TerminalLog()
    for i in range(5):
        log.append("received", f"line{i}", "manual")
    assert [e.text for e in log.recent(2)] == ["line3", "line4"]
    assert [e.text for e in log.recent(99)] == [f"line{i}" for i in range(5)]
    assert log.recent(0) == []


def test_recent_without_ampi_hides_polls_and_autoreports():
    log = TerminalLog()
    log.append("sent", "M105", "manual")
    log.append("received", "T:21", "ampi-poll")
    log.append("received", "T:21", "autoreport")
    log.append("received", "ok", "manual")
    log.append("received", "echo:busy", "unattributed")
    log.append("system", "done", "system")
    visible = log.recent(10, include_ampi=False)
    assert [e.source for e in visible] == ["manual", "manual", "unattributed", "system"]
    # Filtering happens before the limit: 2 visible entries, not 0.
    assert [e.text for e in log.recent(2, include_ampi=False)] == ["echo:busy", "done"]


def test_recent_default_includes_ampi_sources():
    log = TerminalLog()
    log.append("received", "T:21", "ampi-poll")
    assert [e.source for e in log.recent(5)] == ["ampi-poll"]


def test_unattributed_source_is_accepted_and_kept():
    log = TerminalLog()
    entry = log.append("received", "some ambiguous line", "unattributed")
    assert entry.source == "unattributed"
    assert log.recent(1, include_ampi=False)[0].text == "some ambiguous line"


def test_clean_text_strips_cr_lf_and_control_characters():
    assert clean_text("ok T:21\r\n") == "ok T:21"
    assert clean_text("a\rb\nc") == "a b c"
    # Only CR/LF is stripped; other whitespace is interior and kept verbatim.
    assert clean_text("  padded  ") == "  padded  "
    assert clean_text("bell\x07here") == "bell here"
    assert clean_text(None) == ""
    assert clean_text(0) == "0"  # falsy but not empty: must not vanish
    assert clean_text("abcdef", limit=-1) == ""


def test_append_stores_cleaned_text():
    log = TerminalLog()
    entry = log.append("received", "T:21 B:22\r\n", "manual")
    assert entry.text == "T:21 B:22"


def test_long_text_is_truncated_to_500_chars():
    log = TerminalLog()
    entry = log.append("received", "x" * 900, "firmware-event")
    assert len(entry.text) == MAX_TEXT_LENGTH == 500
    assert entry.text == "x" * 500


def test_append_truncation_records_a_system_entry():
    log = TerminalLog()
    log.append("sent", "M503", "manual", "c9")
    entry = log.append_truncation("c9", detail="reply exceeded 2000 lines")
    assert entry.direction == "system"
    assert entry.source == "system"
    assert entry.command_id == "c9"
    assert "truncated" in entry.text
    assert log.append_truncation().text == "truncated"
    assert log.note_truncation().seq == entry.seq + 2


def test_unknown_direction_or_source_is_rejected():
    log = TerminalLog()
    with pytest.raises(ValueError):
        log.append("sideways", "M105", "manual")
    with pytest.raises(ValueError):
        log.append("sent", "M105", "someone")
    assert len(log) == 0


def test_refused_credential_line_is_never_stored_raw():
    secret = "hunter2-example-password"
    log = TerminalLog()
    entry = log.append("sent", f'M587 S"MyWifi" P"{secret}"', "manual", "c1")
    assert entry.text == "safety.credentials_refused"
    assert entry.direction == "system"
    assert secret not in repr([e.to_dict() for e in log])


def test_glued_refused_credential_line_is_never_stored_raw():
    log = TerminalLog()
    entry = log.append("sent", 'm587p"hunter2-example-password"', "manual")
    assert entry.text == "safety.credentials_refused"
    assert "hunter2" not in repr([e.to_dict() for e in log])
    # A longer code number starting with the digits is a different command.
    other = log.append("sent", "M5879 S0", "manual")
    assert other.text == "M5879 S0"


def test_refused_shell_line_is_never_stored_raw():
    log = TerminalLog()
    entry = log.append("sent", "RUN_SHELL_COMMAND CMD=cat /etc/passwd", "manual")
    assert entry.text == "safety.shell_refused"
    assert "/etc/passwd" not in repr([e.to_dict() for e in log])


def test_append_refused_records_reason_key_only():
    # The S11 API: no line text parameter exists to leak.
    import inspect

    params = inspect.signature(TerminalLog.append_refused).parameters
    assert "text" not in params and "line" not in params
    log = TerminalLog()
    entry = log.append_refused("safety.credentials_refused", "c7")
    assert entry.direction == "system"
    assert entry.source == "system"
    assert entry.text == "safety.credentials_refused"
    assert entry.command_id == "c7"


def test_received_line_mentioning_a_refused_token_is_kept_verbatim():
    # The scrub applies to sent lines; firmware text is not rewritten.
    log = TerminalLog()
    entry = log.append("received", "M587 not a command here", "firmware-event")
    assert entry.text == "M587 not a command here"


def test_entry_is_frozen_and_validated():
    entry = TerminalEntry(seq=7, time=1.0, direction="received", text="", source="unattributed")
    assert entry.command_id == ""
    with pytest.raises(AttributeError):
        entry.text = "changed"  # type: ignore[misc]
    with pytest.raises(ValueError):
        TerminalEntry(seq=8, time=1.0, direction="sideways", text="", source="manual")
    with pytest.raises(ValueError):
        TerminalEntry(seq=8, time=1.0, direction="sent", text="", source="somewhere")


@pytest.mark.parametrize("line, reason", [
    ('N42 M587 S"MyWifi" P"hunter2-example"', "safety.credentials_refused"),
    ('M105 M587 S"MyWifi" P"hunter2-example"', "safety.credentials_refused"),
    ('M0587 S"MyWifi" P"hunter2-example"', "safety.credentials_refused"),
    ("M105M28 hunter2-example.gco", "safety.card_write_stream"),
    ("M118 RUN_SHELL_COMMAND CMD=hunter2-example", "safety.shell_refused"),
    ("  run_shell_command cmd=hunter2-example", "safety.shell_refused"),
])
def test_refused_command_anywhere_in_a_sent_line_is_never_stored_raw(line, reason):
    # Backstop for a buggy caller (S11): only normalised, allowed lines are ever sent, and none of them
    # can carry these commands; if one does anyway, only its reason key reaches the log.
    log = TerminalLog()
    entry = log.append("sent", line, "manual")
    assert (entry.direction, entry.text) == ("system", reason)
    assert "hunter2" not in repr([e.to_dict() for e in log])


@pytest.mark.parametrize("line", ["M280 P0 S90", "M5879 S0", "M1028", "MY_RUN_SHELL_COMMAND_X",
                                  "SDCARD_PRINT_FILE FILENAME=M28.gcode", "M118 COMM28"])
def test_other_commands_that_merely_resemble_a_refused_one_stay_verbatim(line):
    log = TerminalLog()
    assert log.append("sent", line, "manual").text == line


def test_bad_time_does_not_burn_a_seq():
    log = TerminalLog()
    with pytest.raises(ValueError):
        log.append("received", "ok", "manual", time="not-a-number")  # type: ignore[arg-type]
    assert log.last_seq == 0
    assert log.append("received", "ok", "manual").seq == 1


def test_empty_log_reads():
    log = TerminalLog(capacity=5)
    assert len(log) == 0
    assert log.since(0) == []
    assert log.recent(5) == []
    assert log.first_seq == 0
    assert log.last_seq == 0
