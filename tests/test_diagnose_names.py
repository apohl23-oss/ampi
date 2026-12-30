"""Report file names carry date, time and, when needed, a counter, so two reports never share a name: two downloads
from the same printer on one day, or `ampi diagnose` for two printers of the same model (which overwrote each other)."""

import datetime as dt
import re

from ampi import diagnose


def report(**kw):
    return {"kind": "flashforge", "model": "creator5pro", "created": "2026-12-30", **kw}


def test_the_name_has_date_and_time_to_the_second():
    name = diagnose.file_name(report(created_at="2026-12-30T14:32:05+01:00"))
    assert name == "ampi-report-flashforge-creator5pro-2026-12-30_14-32-05.json"


def test_an_older_report_without_a_time_keeps_its_date_name():
    assert diagnose.file_name(report()) == "ampi-report-flashforge-creator5pro-2026-12-30.json"


def test_a_taken_name_gets_a_counter():
    taken = {"ampi-report-flashforge-creator5pro-2026-12-30_14-32-05.json",
             "ampi-report-flashforge-creator5pro-2026-12-30_14-32-05-2.json"}
    name = diagnose.file_name(report(created_at="2026-12-30T14:32:05+01:00"), taken=taken.__contains__)
    assert name == "ampi-report-flashforge-creator5pro-2026-12-30_14-32-05-3.json"


def test_two_downloads_in_the_same_second_get_different_names():
    same = report(created_at="2026-12-30T09:00:00+01:00", model="a1mini", kind="bambu")
    first, second = diagnose.download_name(same), diagnose.download_name(same)
    assert first != second and second.endswith("_09-00-00-2.json")


def test_the_header_states_its_local_time_and_survives_the_sanitiser():
    header = diagnose._header("bambu", "a1mini", "A1 mini")
    at = dt.datetime.fromisoformat(header["created_at"])
    assert at.utcoffset() is not None and at.microsecond == 0        # local time with its offset, whole seconds
    assert header["created"] == at.date().isoformat()                # the date stays where older tools read it
    assert diagnose.sanitize(header) == header
    assert re.fullmatch(r"ampi-report-bambu-a1mini-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.json",
                        diagnose.file_name(header))


def test_the_command_line_writes_one_file_per_printer_of_the_same_model(tmp_path, monkeypatch):
    async def fake_report(cfg):
        return {**report(created_at="2026-12-30T14:32:05+01:00", kind="bambu", model="a1mini"),
                "printer": cfg["name"]}
    monkeypatch.setattr(diagnose, "report_for", fake_report)
    import asyncio
    results = asyncio.run(diagnose.run_cli([{"name": "A1 mini 1"}, {"name": "A1 mini 2"}], tmp_path))
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["ampi-report-bambu-a1mini-2026-12-30_14-32-05-2.json",
                     "ampi-report-bambu-a1mini-2026-12-30_14-32-05.json"]
    assert all("failed" not in r[1] for r in results)
