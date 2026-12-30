"""A cancelled OctoPrint print ends its job as cancelled, never as finished or unknown.

OctoPrint's API has no "cancelled" state: a cancel shows as the cancelling flag for a moment, then as operational
and ready, which is what a finished print shows too. Before, AMPI mapped cancelling to busy, so the job of a cancel
it saw ended as "unknown", and a cancel whose short cancelling phase fell between two polls (every 2 s) became
"complete" and was charged in full. Now cancelling is "unknown" (neither an end nor a start, as on Marlin, B15), and
the ready state after it, after a pause or after AMPI's own cancel command is "cancelled" for one poll."""

import asyncio
import itertools

import pytest

from ampi.hub import Hub
from ampi.model import PrinterState
from ampi.printers.base import PrinterError
from ampi.printers.octoprint import apply_state, map_status
from tests.test_octoprint import FakeOctoPrint, job_payload, printer_payload, with_printer

PRINTING = printer_payload(text="Printing", operational=True, printing=True)
CANCELLING = printer_payload(text="Cancelling", operational=True, cancelling=True)
PAUSED = printer_payload(text="Paused", operational=True, paused=True)
# OctoPrint sets the printing flag while pausing too (PRINTING_STATES in its serial connector)
PAUSING = printer_payload(text="Pausing", operational=True, printing=True, pausing=True)
READY = printer_payload(operational=True, ready=True)


def test_cancelling_is_neither_an_end_nor_a_start():
    assert map_status(CANCELLING, job_payload("Cancelling")) == ("unknown", "Cancelling", "")
    assert map_status({}, job_payload("Cancelling"))[0] == "unknown"       # flags missing: the job's word
    # pausing too: a resume pressed while pausing goes back to printing without a pause
    assert map_status(PAUSING, job_payload("Pausing")) == ("unknown", "Pausing", "")


def test_ready_after_cancelling_is_cancelled_for_one_poll():
    state = PrinterState(id="op", name="OP", kind="octoprint", status="unknown")
    apply_state(state, READY, job_payload("Operational", 42.0), previous_status="unknown", had_job=True)
    assert state.status == "cancelled" and state.progress == 0.42 and state.filename == "Benchy.gcode"   # how far it got
    apply_state(state, READY, job_payload("Operational", 42.0), previous_status="cancelled", had_job=True)
    assert state.status == "standby"


def test_ready_after_a_pause_is_cancelled_not_finished():
    state = PrinterState(id="op", name="OP", kind="octoprint", status="paused")
    apply_state(state, READY, job_payload("Operational", 42.0), previous_status="paused", had_job=True)
    assert state.status == "cancelled"                     # a paused print cannot finish without resuming


def test_ready_after_printing_is_complete_unless_ampi_cancelled():
    state = PrinterState(id="op", name="OP", kind="octoprint", status="printing")
    apply_state(state, READY, job_payload("Operational", 100.0), previous_status="printing", had_job=True)
    assert state.status == "complete"
    state = PrinterState(id="op", name="OP", kind="octoprint", status="printing")
    apply_state(state, READY, job_payload("Operational", 42.0), previous_status="printing", had_job=True,
                cancel_requested=True)
    assert state.status == "cancelled"
    # without a job there is nothing to end
    state = PrinterState(id="op", name="OP", kind="octoprint", status="unknown")
    apply_state(state, READY, job_payload("Operational", 0.0), previous_status="unknown", had_job=False)
    assert state.status == "standby"


def test_ampis_own_cancel_is_cancelled_even_if_the_cancelling_flag_is_missed():
    fake = FakeOctoPrint()

    async def scenario(p, server):
        fake.printer, fake.job = PRINTING, job_payload("Printing", 42.0)
        await p._poll_once()
        assert p.state.status == "printing"
        await p.cancel()
        fake.printer, fake.job = READY, job_payload("Operational", 42.0)    # cancelling came and went unseen
        await p._poll_once()
        assert p.state.status == "cancelled"
        p.refresh()                                        # a language change must not undo the one-poll end
        assert p.state.status == "cancelled"
        await p._poll_once()
        assert p.state.status == "standby"
        # the cancel is used up: the next print that runs to its end is finished, not cancelled
        fake.printer, fake.job = PRINTING, job_payload("Printing", 10.0)
        await p._poll_once()
        fake.printer, fake.job = READY, job_payload("Operational", 100.0)
        await p._poll_once()
        assert p.state.status == "complete"
    with_printer(fake, scenario)


def test_a_refused_cancel_marks_nothing():
    fake = FakeOctoPrint()
    fake.job_command_status = 409

    async def scenario(p, server):
        fake.printer, fake.job = PRINTING, job_payload("Printing", 99.0)
        await p._poll_once()
        with pytest.raises(PrinterError):
            await p.cancel()                               # OctoPrint answered 409
        fake.printer, fake.job = READY, job_payload("Operational", 100.0)
        await p._poll_once()
        assert p.state.status == "complete"                # the print really finished
    with_printer(fake, scenario)


COUNTER = itertools.count()


def recorded_jobs(tmp_path, steps):
    """Feeds (printer, job) pairs through apply_state and the hub as the driver's poll does; the jobs it
    recorded, newest first."""
    async def scenario():
        hub = Hub(tmp_path / f"hub-{next(COUNTER)}")
        state = PrinterState(id="octo", name="OctoPi", kind="octoprint")
        state.online = True
        hub.states["octo"] = state
        had_job = False
        for printer, job in steps:
            previous = state.status
            apply_state(state, printer, job, previous_status=previous, had_job=had_job)
            had_job = state.status in ("printing", "paused", "unknown") or previous in ("printing", "paused")
            hub._on_state(state)
            await asyncio.sleep(0.05)
        return hub.db.recent_jobs()
    return asyncio.run(scenario())


def job_result(tmp_path, steps):
    return recorded_jobs(tmp_path, steps)[0]["result"]


def test_the_hub_books_a_seen_cancel_as_cancelled_and_a_finish_as_finished(tmp_path):
    idle = (READY, job_payload("Operational", 0.0))
    printing = (PRINTING, job_payload("Printing", 42.0))
    assert job_result(tmp_path, [idle, printing, (CANCELLING, job_payload("Cancelling", 42.0)),
                                 (READY, job_payload("Operational", 42.0)), idle]) == "abgebrochen"
    assert job_result(tmp_path, [idle, printing, (PAUSED, job_payload("Paused", 42.0)),
                                 (READY, job_payload("Operational", 42.0)), idle]) == "abgebrochen"
    assert job_result(tmp_path, [idle, printing, (READY, job_payload("Operational", 100.0)), idle]) == "fertig"


def test_a_resume_pressed_while_pausing_is_not_a_new_print(tmp_path):
    idle = (READY, job_payload("Operational", 0.0))
    printing = (PRINTING, job_payload("Printing", 42.0))
    pausing = (PAUSING, job_payload("Pausing", 42.0))
    finished = (READY, job_payload("Operational", 100.0))
    jobs = recorded_jobs(tmp_path, [idle, printing, pausing, printing, finished, idle])
    assert [job["result"] for job in jobs] == ["fertig"]          # one print, and it finished
    jobs = recorded_jobs(tmp_path, [idle, printing, pausing, (PAUSED, job_payload("Paused", 42.0)), printing,
                                    finished, idle])
    assert [job["result"] for job in jobs] == ["fertig"]          # a real pause on the way changes nothing
