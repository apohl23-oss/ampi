"""Sprechtexte, Konfiguration und Wartung."""

import json
import os
import stat

import pytest

from ampi.config import MASK, Config, mask_secrets, restore_secrets
from ampi.records import Maintenance
from ampi.speech import dauer, sprechtext, zahl_wort
from ampi.storage import write_json


def test_private_json_is_written_atomically(tmp_path):
    path = tmp_path / "config.json"
    (tmp_path / "config.json.tmp").write_text("leftover from a crash", encoding="utf-8")
    write_json(path, {"server": {"access_token": "geheim"}}, private=True)
    assert json.loads(path.read_text(encoding="utf-8")) == {"server": {"access_token": "geheim"}}
    assert not (tmp_path / "config.json.tmp").exists()
    if os.name != "nt":                                         # Windows has no POSIX rights
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_config_stays_readable_for_its_owner_only(tmp_path):
    mode = lambda p: stat.S_IMODE(p.stat().st_mode)            # noqa: E731
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    os.chmod(path, 0o644)                                       # as older AMPI versions left it
    config = Config(path)
    assert mode(path) == 0o600                                  # tightened at start
    config.update({"server": {"access_token": "t1", "read_token": ""}})
    assert mode(path) == 0o600                                  # saving used to reset it to 644 (rename of a new file)
    leftover = tmp_path / "config.json.tmp"
    leftover.write_text("{}", encoding="utf-8")
    os.chmod(leftover, 0o644)
    config.update({"server": {"access_token": "t2", "read_token": ""}})
    assert mode(path) == 0o600                                  # also when an old .tmp with open rights is reused
    fresh = tmp_path / "neu" / "config.json"
    Config(fresh)
    assert mode(fresh) == 0o600


def test_zahl_wort():
    cases = {0: "null", 1: "eins", 17: "siebzehn", 21: "einundzwanzig", 100: "einhundert", 101: "einhunderteins",
             215: "zweihundertfünfzehn", 1000: "eintausend", 2024: "zweitausendvierundzwanzig",
             21500: "einundzwanzigtausendfünfhundert"}
    for number, word in cases.items():
        assert zahl_wort(number) == word


def test_sprechtext():
    text = "**Kopf 1** hat 215°C, Bett 60 °C. Fertig um 14:05 – noch 50%."
    assert sprechtext(text) == "Kopf 1 hat 215 Grad, Bett 60 Grad. Fertig um 14 Uhr 5 – noch 50 Prozent."
    spoken = sprechtext("Noch 21,5 Grad bis 14:00", spell_numbers=True)
    assert spoken == "Noch einundzwanzig Komma fünf Grad bis vierzehn Uhr"
    assert "192.168.1.50" in sprechtext("Adresse 192.168.1.50", spell_numbers=True)
    assert sprechtext("<think>intern</think>Hallo") == "Hallo"
    assert sprechtext("<think>a<think>b</think>Hallo <think>offen") == "Hallo <think>offen"


def test_sprechtext_stays_fast_on_hostile_text():
    """A reasoning model's answer with many openings and no end took 10 s with the old lazy pattern, blocking AMPI."""
    import time
    start = time.perf_counter()
    for text in ("<think>" * 20000, "\r" * 20000 + "x", " " * 20000 + "x", "\n " * 20000, " ." * 20000, "[" * 20000):
        sprechtext(text)
    assert time.perf_counter() - start < 2


def test_sprechtext_reads_announcements_as_a_person_would_say_them():
    # Sentences AMPI announced on 2026-12-17, as the speech output got them
    said = {
        "A1 mini 1: 90 % geschafft, noch etwa 1 Minute.": "A1 mini eins: neunzig Prozent geschafft, noch etwa eine Minute.",
        "X1C: Druck gestartet – Box. Geschätzte Dauer: 1 Stunde 20 Minuten.":
            "X1C: Druck gestartet – Box. Geschätzte Dauer: eine Stunde und zwanzig Minuten.",
        "X1C: „Serie.gcode.3mf“ eingereiht, 2 × (Testserie 17.12.)":
            "X1C: „Serie“ eingereiht, zwei mal (Testserie siebzehnter Dezember)",
        "X1C: Bewegungssteuerung meldet HMS 0300_0D00_0002_0001 (ernst).": "X1C: Bewegungssteuerung meldet einen Fehler (ernst).",
        "A1 mini 2: Fehler während des Drucks. Fehlercode 0300_400C": "A1 mini zwei: Fehler während des Drucks.",
        "A1 mini 2: Druckfehler 0300_400C.": "A1 mini zwei: Druckfehler.",
        "Am 3.1.2027 um 1:00 kommt 1 Datei.": "Am dritten Januar zweitausendsiebenundzwanzig um ein Uhr kommt eine Datei.",
        "Druck 1 von 2 · Kopf 1 ist 1 Grad zu kalt": "Druck eins von zwei, Kopf eins ist ein Grad zu kalt",
        "Die Tür scheint offen zu sein..": "Die Tür scheint offen zu sein.",
    }
    for text, spoken in said.items():
        assert sprechtext(text, spell_numbers=True) == spoken
    # Without spelling a date still is a date, and digits that are no date stay digits
    assert sprechtext("Serie vom 17.12.") == "Serie vom 17. Dezember"
    assert sprechtext("Adresse 192.168.1.50, Firmware 1.2.3, Version v0.7.1", spell_numbers=True) == \
        "Adresse 192.168.1.50, Firmware 1.2.3, Version v0.7.1"


def test_sprechtext_leaves_codes_and_file_endings_out_in_english_too():
    from ampi import i18n
    i18n.set_language("en")
    try:
        spoken = sprechtext("X1C: Motion control reports HMS 0300_0D00_0002_0001 (serious). Queued box.gcode.3mf.")
        assert spoken == "X1C: Motion control reports an error (serious). Queued box."
        assert sprechtext("Print error, error code 0300_400C.") == "Print error."
    finally:
        i18n.set_language("de")


def test_farbname():
    from ampi.speech import farbname
    assert farbname("#FFFFFF") == "Weiß" and farbname("#000000") == "Schwarz"
    assert farbname("#D81B60") == "Pink" and farbname("#FF0000") == "Rot"
    assert farbname("#1E5BD8") == "Blau" and farbname("#8B4513") == "Braun"
    assert farbname("") == "" and farbname("#XYZXYZ") == ""


def test_dauer():
    assert dauer(3700) == "1 Stunde 2 Minuten"
    assert dauer(60) == "1 Minute"
    assert dauer(None) == "unbekannt"


def test_secrets_masked_and_restored(tmp_path):
    cfg = Config(tmp_path / "config.json")
    ai = cfg.data["ai"]
    ai["providers"].append({"name": "Claude", "kind": "anthropic", "api_key": "sk-ant-1"})
    cfg.update({"printers": [{"name": "Bambu", "type": "bambu", "host": "1.2.3.4", "serial": "S1",
                              "access_code": "geheim"}], "ai": ai})
    public = cfg.public()
    assert public["printers"][0]["access_code"] == MASK and public["ai"]["providers"][1]["api_key"] == MASK
    # Speichern der maskierten Fassung darf die Geheimnisse nicht überschreiben
    public["printers"].append({"name": "U1", "type": "moonraker", "host": "192.168.1.50"})
    public["ai"]["providers"].reverse()                     # Reihenfolge ändern, Zuordnung läuft über die ID
    cfg.update(public)
    assert cfg.data["printers"][0]["access_code"] == "geheim"
    claude = cfg.data["ai"]["providers"][0]
    assert claude["id"] == "claude" and claude["api_key"] == "sk-ant-1" and claude["effort"] == "low"
    assert cfg.data["printers"][1]["id"] == "u1" and cfg.data["printers"][1]["port"] == 80
    reloaded = Config(tmp_path / "config.json")
    assert reloaded.data["printers"][0]["access_code"] == "geheim"


def test_old_single_server_config_is_migrated(tmp_path):
    import json
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"ai": {"base_url": "http://llm-box.local:8080/v1", "model": "qwen", "timeout_s": 99}}),
                    encoding="utf-8")
    ai = Config(path).data["ai"]
    assert "base_url" not in ai and ai["timeout_s"] == 99
    assert ai["providers"] == [{"id": "lokal", "name": "Lokales Modell", "kind": "openai", "enabled": True,
                                "base_url": "http://llm-box.local:8080/v1", "api_key": "", "model": "qwen",
                                "send_temperature": True, "effort": ""}]


def test_restore_secrets_keeps_new_values():
    assert restore_secrets({"api_key": "neu"}, {"api_key": "alt"}) == {"api_key": "neu"}
    assert mask_secrets({"api_key": ""}) == {"api_key": ""}


def test_maintenance_due_and_reset(tmp_path):
    m = Maintenance(tmp_path / "m.json")
    m.set_items("u1", [{"label": "Düse reinigen", "interval_h": 10}, {"label": "Filter", "interval_days": 30}])
    start = m.data["u1"]["created"]
    m.add_hours("u1", 9)
    assert m.newly_due("u1", start + 60) == []
    m.add_hours("u1", 2)
    due = m.newly_due("u1", start + 60)
    assert [i["id"] for i in due] == ["duese-reinigen"]
    assert m.newly_due("u1", start + 60) == []                     # nur einmal melden
    assert [i["id"] for i in m.newly_due("u1", start + 31 * 86400)] == ["filter"]
    m.reset("u1", "duese-reinigen", start + 100)
    item = m.status("u1", start + 100)["items"][0]
    assert item["hours_since"] == 0 and not item["due"]


def test_bambu_control_defaults_to_off(tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg.update({"printers": [{"name": "X1C", "type": "bambu"}, {"name": "X1C Labor", "type": "bambu", "control": True}]})
    assert [p["control"] for p in cfg.data["printers"]] == [False, True]
