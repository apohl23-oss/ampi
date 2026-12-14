"""Texts for Bambu Lab HMS messages and print errors (loaded from Bambu Lab when a printer reports a code) and for
what the printer is doing during a print (stg_cur).

The answers here are made up in the service's format (no texts of Bambu's own): device_hms and device_error per
language, ecode as 16 or 8 hex digits.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from ampi.config import Config
from ampi.printers import bambu_hms
from ampi.printers.bambu import BambuPrinter, hms_place, map_report
from ampi.model import PrinterState

ANSWER = {"result": 0, "t": 1, "ver": 1, "data": {
    "device_hms": {"ver": 1, "de": [
        {"ecode": "1200210000020006", "intro": "Platz 2 des AMS lite:  Testtext\nfür die Meldung."},
        {"ecode": "0700200000020001", "intro": "AMS A Platz 1: leer (Testtext)."},
        {"ecode": "nonsense", "intro": "ignored"},
        {"ecode": "0300E50000020001", "intro": 42}]},
    "device_error": {"ver": 1, "de": [{"ecode": "12008016", "intro": "Testtext zum Druckfehler."}]}}}
REPORT = {"gcode_state": "RUNNING", "nozzle_temper": 220, "bed_temper": 60, "print_error": 0x12008016,
          "hms": [{"attr": 0x12002100, "code": 0x00020006}]}


class FakeSession:
    """Answers every GET with body; records the URLs."""

    def __init__(self, body: bytes, status: int = 200):
        self.body, self.status, self.urls = body, status, []

    def get(self, url):
        self.urls.append(url)
        session = self

        class Response:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def raise_for_status(self):
                if session.status >= 400:
                    import aiohttp
                    raise aiohttp.ClientResponseError(SimpleNamespace(real_url=url), (), status=session.status)

            @property
            def content(self):
                async def chunks(size):
                    for i in range(0, len(session.body), size):
                        yield session.body[i:i + size]
                return SimpleNamespace(iter_chunked=chunks)
        return Response()


def test_model_code_from_the_serial_or_the_model():
    assert bambu_hms.model_prefix("01P00A123456789", "p1") == "01P"
    assert bambu_hms.model_prefix("", "a1mini") == "030"
    assert bambu_hms.model_prefix("", "unknown") == ""
    assert bambu_hms.language("de") == "de" and bambu_hms.language("fr") == "en"


def test_answer_is_read_and_checked():
    tables = bambu_hms.parse(ANSWER, "de")
    assert tables["hms"] == {"1200210000020006": "Platz 2 des AMS lite: Testtext für die Meldung.",
                             "0700200000020001": "AMS A Platz 1: leer (Testtext)."}
    assert tables["error"] == {"12008016": "Testtext zum Druckfehler."}
    for broken in ({"result": 1}, {"result": 0, "data": {}}, {"result": 0, "data": {"device_hms": {"en": []},
                                                                                  "device_error": {"en": []}}}):
        with pytest.raises(ValueError):
            bambu_hms.parse(broken, "de")


def test_slots_named_as_ampi_names_them():
    assert hms_place(0x12002100) == "AMS 1 · 2"          # AMS lite, slot 2
    assert hms_place(0x07012000) == "AMS 2 · 1"          # Bambu's AMS B, slot 1
    assert hms_place(0x07022300) == "AMS 3 · 4"
    assert hms_place(0x07010100) == "AMS 2"              # the unit's assist motor, no slot
    assert hms_place(0x18802000) == hms_place(0x18002000) == "AMS HT 1"
    assert hms_place(0x07FF2000) == "" and hms_place(0x0300E500) == ""


def test_without_texts_the_alert_names_the_slot():
    state = PrinterState(id="a1", name="A1 mini", kind="bambu")
    map_report(state, REPORT, "a1mini")
    assert [a.text for a in state.alerts] == ["Druckfehler 1200_8016",
                                              "AMS 1 · 2 meldet HMS 1200_2100_0002_0006 (ernst)"]
    assert state.error == "Fehlercode 1200_8016"


def test_downloaded_texts_replace_the_codes(tmp_path):
    texts = bambu_hms.HmsTexts(tmp_path)
    session = FakeSession(json.dumps(ANSWER).encode("utf-8"))
    assert texts.wanted("030", "de")
    assert asyncio.run(texts.download("030", "de", session))
    assert session.urls == ["https://e.bambulab.com/query.php?lang=de&d=030"]
    assert not texts.wanted("030", "de")                                     # fresh copy
    stored = json.loads((tmp_path / "030-de.json").read_text(encoding="utf-8"))
    assert stored["hms"]["0700200000020001"] and stored["fetched"] > 0
    again = bambu_hms.HmsTexts(tmp_path)                                    # after a restart: from the file
    lookup = lambda kind, code: again.text("030", "de", kind, code)        # noqa: E731
    state = PrinterState(id="a1", name="A1 mini", kind="bambu")
    map_report(state, REPORT, "a1mini", texts=lookup)
    assert [a.text for a in state.alerts] == ["Testtext zum Druckfehler.",
                                              "Platz 2 des AMS lite: Testtext für die Meldung."]
    assert [a.code for a in state.alerts] == ["1200_8016", "1200_2100_0002_0006"]
    assert state.error == "Testtext zum Druckfehler."
    assert again.text("030", "en", "hms", "0700_2000_0002_0001") == ""      # another language: not loaded


def test_failed_download_waits_before_the_next_try(tmp_path):
    texts = bambu_hms.HmsTexts(tmp_path)
    assert not asyncio.run(texts.download("030", "de", FakeSession(b"<html>", status=503)))
    assert not texts.wanted("030", "de")
    assert texts.wanted("030", "de", now=10 ** 10)
    assert not asyncio.run(texts.download("030", "de", FakeSession(b"{not json")))
    switched_off = bambu_hms.HmsTexts(tmp_path)
    switched_off.configure(tmp_path, enabled=False)
    assert not switched_off.wanted("030", "de")


def test_the_driver_loads_the_texts_once_a_code_turns_up(tmp_path, monkeypatch):
    texts = bambu_hms.HmsTexts(tmp_path)
    monkeypatch.setattr(bambu_hms, "TEXTS", texts)
    session = FakeSession(json.dumps(ANSWER).encode("utf-8"))
    original = texts.download
    monkeypatch.setattr(texts, "download", lambda prefix, lang: original(prefix, lang, session))

    async def scenario():
        printer = BambuPrinter({"id": "a1", "name": "A1 mini", "serial": "03000A000000000", "model": "a1mini"},
                               lambda s: None)
        printer._loop = asyncio.get_running_loop()
        printer._apply({"print": {"gcode_state": "IDLE", "nozzle_temper": 25, "bed_temper": 24}})
        await asyncio.sleep(0)
        assert session.urls == []                                     # nothing reported: nothing loaded
        printer._apply({"print": REPORT})
        assert printer.state.alerts[1].text.startswith("AMS 1 · 2 meldet HMS")
        await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))
        return printer
    printer = asyncio.run(scenario())
    assert session.urls == ["https://e.bambulab.com/query.php?lang=de&d=030"]
    assert printer.state.alerts[1].text == "Platz 2 des AMS lite: Testtext für die Meldung."


def test_switch_in_the_settings(tmp_path):
    config = Config(tmp_path / "config.json")
    assert config.get("bambu", "hms_texts") is True
    config.update({"bambu": {"hms_texts": False}})
    assert Config(tmp_path / "config.json").get("bambu", "hms_texts") is False


def test_the_stage_says_what_the_printer_does():
    """print.stg_cur while a print runs or is paused; nothing at rest, while printing (0) or without a stage."""
    def message(**report) -> str:
        state = PrinterState(id="p1s", name="P1S", kind="bambu")
        map_report(state, {"nozzle_temper": 140, "bed_temper": 55, **report}, "p1")
        return state.message
    assert message(gcode_state="RUNNING", stg_cur=1) == "Bett wird vermessen"
    assert message(gcode_state="PREPARE", stg_cur=54) == "Warten, bis das Bett seine Temperatur erreicht"
    assert message(gcode_state="PAUSE", stg_cur=6) == "Filament ist aufgebraucht"
    assert message(gcode_state="RUNNING", stg_cur=0) == message(gcode_state="RUNNING", stg_cur=-1) == ""
    assert message(gcode_state="FINISH", stg_cur=14) == message(gcode_state="IDLE", stg_cur=255) == ""
    # A routine HMS step (the X1C's first-layer scan) comes first
    scan = message(gcode_state="RUNNING", stg_cur=10, hms=[{"attr": 0x0C000300, "code": 0x0003000B}])
    assert scan == "Prüft die erste Schicht – bitte einen Moment warten"
