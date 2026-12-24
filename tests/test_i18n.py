"""Server-side translations: catalog completeness and English output (German is pinned in conftest)."""

import ast
import asyncio
import io
import json
import string
import sys
import zipfile
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import i18n
from ampi.assistant import is_no, is_yes, summarize_state
from ampi.config import DEFAULTS, Config
from ampi.gcode_check import GcodeError, analyze
from ampi.hub import Hub
from ampi.model import Heater, PrinterState
from ampi.monitor import Monitor
from ampi.printers.bambu import map_report
from ampi.printers.base import PrinterError, check_target
from ampi.printers.moonraker import MoonrakerPrinter, build_state
from ampi.records import Maintenance
from ampi.speech import dauer, farbname, sprechtext
from ampi.web import create_app

PACKAGE = Path(__file__).resolve().parents[1] / "ampi"
MARKERS = ("tr", "N_")


def _marker_calls():
    """(file:line, first argument node) of every tr() / N_() call in the package."""
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name in MARKERS:
                where = f"{path.relative_to(PACKAGE.parent)}:{node.lineno}"
                yield where, (node.args[0] if node.args else None)


def _catalog() -> dict:
    return json.loads((PACKAGE / "locales" / "de.json").read_text(encoding="utf-8"))


def _fields(text: str) -> list[tuple[str, str]]:
    return sorted((field, spec or "") for _, field, spec, _ in string.Formatter().parse(text) if field is not None)


def test_catalog_complete():
    catalog = _catalog()
    sources, dynamic = set(), []
    for where, arg in _marker_calls():
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            sources.add(arg.value)
        else:
            dynamic.append(where)      # f-strings or variables would bypass the catalog
    assert not dynamic, f"tr()/N_() need a string constant as first argument: {dynamic}"
    missing = sorted(s for s in sources if s not in catalog)
    assert not missing, f"missing in de.json: {missing}"
    unused = sorted(k for k in catalog if k not in sources)
    assert not unused, f"unused entries in de.json: {unused}"


@pytest.mark.parametrize("catalog", ["locales/de.json", "web/i18n/de.json"])
def test_catalog_has_no_duplicate_keys(catalog):
    """json.loads keeps the last of two equal keys: a second translation would silently replace the first."""
    pairs = json.loads((PACKAGE / catalog).read_text(encoding="utf-8"), object_pairs_hook=lambda items: items)
    keys = [key for key, _ in pairs]
    assert sorted({key for key in keys if keys.count(key) > 1}) == []


def test_catalog_placeholders_match():
    wrong = {k: v for k, v in _catalog().items() if _fields(k) != _fields(v)}
    assert not wrong


def test_status_label_follows_language():
    state = PrinterState("u1", "U1", "moonraker", status="standby")
    assert state.to_dict()["status_label"] == "bereit"
    i18n.set_language("en")
    assert state.to_dict()["status_label"] == "ready"
    state.status = "complete"
    assert state.to_dict()["status_label"] == "finished"


def test_monitor_events_in_english():
    from tests.test_monitor import RULES, make
    i18n.set_language("en")
    m = Monitor()
    m.evaluate(make("standby"), RULES, 0)
    started = m.evaluate(make("printing", progress=0.0, remaining_s=3600), RULES, 10)
    assert started[0].text == "U1: Print started – box. Estimated duration: 1 hour."
    events = m.evaluate(make("complete", progress=1.0, elapsed_s=3700), RULES, 20)
    assert events[0].text == "U1: Print finished – box. Duration: 1 hour 2 minutes."


def test_gcode_findings_in_english():
    from tests.test_gcode import U1, orca_file
    i18n.set_language("en")
    body = "G90\nM83\nT0\n;LAYER_CHANGE\nG1 Z0.2\nG1 X10 Y10 E5 F3000\n"
    report = analyze(orca_file(body, end=False), "broken.gcode", U1)
    texts = {f["code"]: f["text"] for f in report["findings"]}
    assert texts["truncated"] == ("The file is incomplete (the print section ends mid-text). "
                                  "Please export or transfer it again.")
    assert report["verdict"] == "fehler"                      # codes stay unchanged
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
    with pytest.raises(GcodeError, match="was probably not sliced"):
        analyze(buf.getvalue(), "project.3mf")
    with pytest.raises(GcodeError, match="The 3MF file is damaged"):
        analyze(b"PK\x03\x04" + b"\x00" * 30, "project.3mf")


def test_speech_in_english():
    i18n.set_language("en")
    text = "**Head 1** is at 215°C, bed 60 °C. Done at 14:05 – 50% left, 1.5 mm → 2 cm & more."
    assert sprechtext(text, spell_numbers=True) == ("Head 1 is at 215 degrees, bed 60 degrees. Done at 14:05 – "
                                                    "50 percent left, 1.5 millimeters to 2 centimeters and more.")
    assert sprechtext("<think>internal</think>Hello") == "Hello"
    assert dauer(3700) == "1 hour 2 minutes" and dauer(7260) == "2 hours 1 minute"
    assert dauer(20) == "less than a minute" and dauer(0) == "0 minutes" and dauer(None) == "unknown"
    assert farbname("#FFFFFF") == "White" and farbname("#1E5BD8") == "Blue" and farbname("#8B4513") == "Brown"
    assert farbname("#FF9999") == "Light red" and farbname("#00004D") == "Dark blue"


def test_compound_color_names_in_german():
    assert farbname("#FF9999") == "Hellrot" and farbname("#00004D") == "Dunkelblau"


@pytest.mark.parametrize("lang", ["de", "en"])
def test_confirmation_words_in_both_languages(lang):
    i18n.set_language(lang)
    assert is_yes("yes") and is_yes("Go ahead!") and is_yes("Ja, bitte") and is_yes("ok")
    assert is_no("nope") and is_no("Don't") and is_no("never mind") and is_no("nein")
    assert not is_yes("nope") and not is_no("yes")


def test_errors_and_labels_in_english():
    i18n.set_language("en")
    state = PrinterState("u1", "U1", "moonraker", heaters=[Heater("extruder", "Nozzle", "nozzle")])
    with pytest.raises(PrinterError, match="Unknown or non-adjustable heater: Bed"):
        check_target(state, "Bed", 60)
    from tests.test_mapping import u1_status
    build_state(state, u1_status())
    assert [h.label for h in state.heaters] == ["Head 1", "Head 2", "Head 3", "Head 4", "Bed", "Chamber"]
    assert state.fans[0].label == "Part fan head 1"
    bambu = PrinterState("x1", "X1C", "bambu")
    map_report(bambu, {"gcode_state": "IDLE", "nozzle_temper": 25, "bed_temper": 25,
                       "vt_tray": {"tray_type": "PLA"}, "hms": [{"attr": 0x0C000300, "code": 0x00030008}]}, "x1")
    assert [h.label for h in bambu.heaters] == ["Nozzle", "Bed"] and bambu.filaments[0].label == "External spool"
    assert bambu.alerts[0].text == "Camera AI detection reports HMS 0C00_0300_0003_0008 (notice)"


def test_new_data_uses_the_current_language(tmp_path):
    i18n.set_language("en")
    assert Config(tmp_path / "config.json").data["ai"]["providers"][0]["name"] == "Local model"
    assert DEFAULTS["general"]["language"] == "auto"
    items = Maintenance(tmp_path / "m.json").status("p1")["items"]
    assert items[0]["label"] == "Clean the build plate thoroughly"


def _frozen_install(tmp_path, monkeypatch, content: str):
    """A Windows build installed by the setup, which wrote its language into the setup file."""
    monkeypatch.delenv("AMPI_LANG")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "ampi.exe"))
    monkeypatch.setattr(i18n, "_system_language", lambda: "de")
    (tmp_path / i18n.SETUP_FILE).write_text(content, encoding="utf-8")


def test_auto_follows_the_language_the_windows_setup_ran_in(tmp_path, monkeypatch):
    _frozen_install(tmp_path, monkeypatch, "[setup]\nlanguage=en\n")
    assert i18n.resolve("auto") == "en"
    assert i18n.resolve("de") == "de"
    monkeypatch.setenv("AMPI_LANG", "de")          # the environment still wins over the setup
    assert i18n.resolve("auto") == "de"


def test_auto_ignores_the_setup_file_outside_the_windows_build(tmp_path, monkeypatch):
    _frozen_install(tmp_path, monkeypatch, "[setup]\nlanguage=en\n")
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert i18n.resolve("auto") == "de"            # the system language; the setup file is not read


def test_a_broken_setup_file_falls_back_to_the_system_language(tmp_path, monkeypatch):
    _frozen_install(tmp_path, monkeypatch, "not an ini file")
    assert i18n.resolve("auto") == "de"
    (tmp_path / i18n.SETUP_FILE).write_bytes(b"\xff\xfe[\x00")
    assert i18n.resolve("auto") == "de"


def test_assistant_in_english(tmp_path):
    from tests.test_server import add_fake_printer

    async def scenario():
        hub = Hub(tmp_path)
        add_fake_printer(hub)
        i18n.set_language("en")
        summary = summarize_state(hub.states["u1"])
        assert summary["status"] == "printing" and summary["progress_percent"] == 40
        assert summary["temperatures"] == {"Kopf 1": "209 °C (target 210 °C)"}
        assert "Answer in English" in hub.assistant.system_prompt()
        result = await hub.assistant.run_tool("pause_print", {"printer": "U1"})
        assert {k: result[k] for k in ("status", "action", "done")} == {
            "status": "waiting for the user to confirm", "action": "U1: pause print", "done": False}
        assert result["note"].startswith("Nothing has happened yet.")      # models said "I have paused it" before
        answer = await hub.chat("nope", speak=False)
        assert answer["text"] == "All right, I won't do anything." and not hub.pending

    asyncio.run(scenario())


def test_language_endpoint_switches_to_english(tmp_path):
    from tests.test_mapping import u1_status

    async def next_of_type(ws, kind):
        while True:
            msg = await asyncio.wait_for(ws.receive_json(), 5)
            if msg.get("type") == kind:
                return msg

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            assert (await (await client.get("/api/auth")).json())["language"] == "de"
            driver = MoonrakerPrinter({"id": "u1", "name": "U1", "host": "127.0.0.1"}, hub._on_state)
            driver._status = u1_status()          # as if the printer had reported, no network involved
            driver.refresh()
            hub.drivers["u1"], hub.states["u1"] = driver, driver.state
            assert driver.state.heaters[4].label == "Bett"

            async with client.ws_connect("/ws") as ws:
                hello = await ws.receive_json()
                assert hello["client"]["language"] == "de" and hello["client"]["language_setting"] == "auto"
                resp = await client.post("/api/language", json={"language": "en"})
                client_cfg = await resp.json()
                assert resp.status == 200 and client_cfg["language"] == "en"
                assert client_cfg["language_setting"] == "en" and client_cfg["stt_language"] == "en"
                assert (await next_of_type(ws, "client"))["client"]["language"] == "en"

            assert i18n.get_language() == "en"
            assert hub.config.get("general", "language") == "en" and hub.config.get("stt", "language") == "en"
            assert (await (await client.get("/api/auth")).json())["language"] == "en"
            state = (await (await client.get("/api/state")).json())[0]
            assert [h["label"] for h in state["heaters"]][:5] == ["Head 1", "Head 2", "Head 3", "Head 4", "Bed"]
            assert state["status_label"] == "ready"

            resp = await client.post("/api/language", json={"language": "fr"})
            assert resp.status == 400 and (await resp.json())["error"] == "Unknown language: fr"

            resp = await client.post("/api/language", json={"language": "auto"})
            client_cfg = await resp.json()      # "auto" resolves via AMPI_LANG=de (conftest)
            assert client_cfg["language"] == "de" and client_cfg["language_setting"] == "auto"
            assert driver.state.heaters[4].label == "Bett"

    asyncio.run(scenario())
