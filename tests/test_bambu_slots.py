"""Entering material and colour of an AMS tray or the external spool on a Bambu Lab printer (ams_filament_setting)."""

import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from ampi.hub import Hub
from ampi.printers import NotSupported, PrinterError, bambu
from ampi.printers.bambu import BambuPrinter

IDLE = {"gcode_state": "IDLE", "nozzle_temper": 25, "bed_temper": 24, "nozzle_diameter": "0.4",
        "ams": {"tray_now": "255", "ams": [{"id": "0", "tray": [
            {"id": "0", "tray_type": "PLA", "tray_color": "00AE42FF"},
            {"id": "1", "tray_type": "", "tray_color": "00000000"},          # a spool without RFID, never entered
        ]}]},
        "vt_tray": {"id": "254", "tray_type": "TPU", "tray_color": "FF6910FF"}}


def printer(control=True, report=IDLE, model="a1mini") -> tuple[BambuPrinter, list[dict]]:
    p = BambuPrinter({"id": "a1", "name": "A1 mini", "serial": "S", "model": model, "control": control,
                      "host": "192.168.1.50", "access_code": "12345678"}, lambda s: None)
    sent: list[dict] = []
    p._client = SimpleNamespace(publish=lambda topic, data: (sent.append(json.loads(data)), SimpleNamespace(rc=0))[1])
    p._connected = True
    p._apply({"print": copy.deepcopy(report)})          # the store keeps parts of a report
    return p, sent


def answer(p: BambuPrinter, command: dict, **reply) -> None:
    p._apply({"print": {"command": command["command"], "sequence_id": command["sequence_id"], **reply}})


async def entered(p: BambuPrinter, sent: list[dict], slot: str, material: str, color: str, **reply) -> list[dict]:
    """set_slot with the printer's answer; the commands it sent."""
    task = asyncio.create_task(p.set_slot(slot, material, color))
    await asyncio.sleep(0)
    answer(p, sent[-1]["print"], result="success", **reply)
    await task
    return [m["print"] for m in sent]


def test_only_lan_control_with_one_nozzle_can_enter_a_tray():
    assert printer()[0].state.can_set_slots
    assert not printer(control=False)[0].state.can_set_slots
    assert not printer(report={**IDLE, "ams": {}, "vt_tray": {}})[0].state.can_set_slots    # nothing to enter
    tool_changer = printer(model="h3c")[0]
    assert not tool_changer.state.can_set_slots


def test_a_tray_gets_the_generic_profile_and_its_flow_value():
    async def scenario():
        p, sent = printer()
        return await entered(p, sent, "1-2", "PETG HF", "#f82d29")
    setting, cali = asyncio.run(scenario())
    assert setting == {"sequence_id": setting["sequence_id"], "command": "ams_filament_setting", "ams_id": 0,
                       "slot_id": 1, "tray_id": 1, "tray_info_idx": "GFG96", "tray_color": "F82D29FF",
                       "tray_type": "PETG", "nozzle_temp_min": 230, "nozzle_temp_max": 265}
    assert {k: v for k, v in cali.items() if k != "sequence_id"} == {
        "command": "extrusion_cali_sel", "ams_id": 0, "slot_id": 1, "tray_id": 1, "filament_id": "GFG96",
        "cali_idx": -1, "nozzle_diameter": "0.4"}


def test_the_external_spool_and_an_ams_ht_are_addressed_as_bambu_studio_does():
    ht = {**IDLE, "ams": {"ams": [{"id": "128", "tray": [{"id": "0", "tray_type": "PLA", "tray_color": "FFFFFFFF"}]}]}}

    async def scenario():
        p, sent = printer()
        external = await entered(p, sent, "ext", "TPU", "#FF6910")
        p, sent = printer(report=ht)
        return external, await entered(p, sent, "129-1", "PLA", "#000000")
    (ext_setting, ext_cali), (ht_setting, ht_cali) = asyncio.run(scenario())
    assert (ext_setting["ams_id"], ext_setting["tray_id"], ext_setting["slot_id"]) == (255, 254, 0)
    assert (ext_cali["ams_id"], ext_cali["tray_id"], ext_cali["slot_id"]) == (255, 255, 0)
    assert ext_setting["tray_info_idx"] == "GFU99" and ext_setting["tray_type"] == "TPU"
    assert (ht_setting["ams_id"], ht_setting["tray_id"], ht_setting["slot_id"]) == (128, 0, 0)
    assert (ht_cali["ams_id"], ht_cali["tray_id"], ht_cali["slot_id"]) == (128, 128, 0)


def test_wrong_values_never_reach_the_printer():
    p, sent = printer()
    errors = []
    for args in (("1-9", "PLA", "#FFFFFF"), ("1-1", "PEEK", "#FFFFFF"), ("1-1", "PLA", "red"), ("1-1", "PLA", "")):
        with pytest.raises(PrinterError) as info:
            asyncio.run(p.set_slot(*args))
        errors.append(str(info.value))
    assert errors[0] == "A1 mini hat keinen Platz „1-9“."
    assert errors[1].startswith("Der Drucker kennt nur diese Materialien: PLA, PLA Silk, PLA-CF, PETG")
    assert errors[2] == errors[3] == "Bitte eine Farbe als #RRGGBB angeben."
    p._apply({"print": {"gcode_state": "RUNNING"}})
    with pytest.raises(PrinterError, match="beschäftigt"):
        asyncio.run(p.set_slot("1-1", "PLA", "#FFFFFF"))
    with pytest.raises(NotSupported):
        asyncio.run(printer(control=False)[0].set_slot("1-1", "PLA", "#FFFFFF"))
    assert sent == []


def test_a_refusal_and_a_missing_answer(monkeypatch):
    monkeypatch.setattr(bambu, "SLOT_ACK_S", 0.05)

    async def scenario():
        p, sent = printer()
        task = asyncio.create_task(p.set_slot("1-1", "ABS", "#000000"))
        await asyncio.sleep(0)
        answer(p, sent[-1]["print"], result="fail", reason="tray busy")
        with pytest.raises(PrinterError, match="für AMS 1 · 1 abgelehnt \\(tray busy\\)"):
            await task
        with pytest.raises(PrinterError, match="noch nicht bestätigt"):
            await p.set_slot("1-1", "ABS", "#000000")
        # No answer, but the printer already reports the new filament: done
        p._apply({"print": {"ams": {"ams": [{"id": "0", "tray": [{"id": "0", "tray_type": "ABS",
                                                                  "tray_color": "000000FF"}]}]}}})
        await p.set_slot("1-1", "ABS", "#000000")
        return [m["print"]["command"] for m in sent], p._acks
    commands, acks = asyncio.run(scenario())
    # The flow value is only selected once the filament is in
    assert commands == ["ams_filament_setting", "ams_filament_setting", "ams_filament_setting", "extrusion_cali_sel"]
    assert acks == {}


def test_proposals_follow_the_library_spool_else_the_printer(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        p, sent = printer()
        p.on_update = hub._on_state
        p._loop = asyncio.get_running_loop()
        hub.drivers["a1"], hub.states["a1"] = p, p.state
        spool = hub.spools.create({"name": "Matt grau", "vendor": "X", "material": "PLA Matte", "color": "#8a8a8a"})
        hub.spools.assign(spool["id"], "a1", "1-2")
        choices = await hub.slot_choices("a1")
        text = await hub.describe("a1", "set_slot", {"slot": "1-2", "material": "PLA", "color": "#8A8A8A"})
        task = asyncio.create_task(hub.perform("a1", "set_slot", {"slot": "1-2", "material": "PLA",
                                                                  "color": "#8A8A8A"}))
        await asyncio.sleep(0.01)
        answer(p, sent[0]["print"], result="success")
        return choices, text, await task
    choices, text, message = asyncio.run(scenario())
    assert choices["any_color"] is True and "PETG HF" in choices["materials"] and len(choices["colors"]) == 16
    assert choices["slots"][0] == {"slot": "1-1", "label": "AMS 1 · 1", "material": "PLA", "color": "#00AE42",
                                   "spool": "", "now": {"material": "PLA", "color": "#00AE42"}}
    assert choices["slots"][1]["material"] == "PLA" and choices["slots"][1]["color"] == "#8A8A8A"
    assert choices["slots"][1]["spool"] == "Matt grau"
    assert choices["slots"][2]["slot"] == "ext" and choices["slots"][2]["material"] == "TPU"
    assert text == "A1 mini: an AMS 1 · 2 ist PLA, Grau eingelegt"
    assert "AMS 1 · 2" in message


def test_a_silk_spool_proposes_the_silk_profile(tmp_path):
    hub = Hub(tmp_path)
    p, _sent = printer()
    hub.drivers["a1"], hub.states["a1"] = p, p.state
    spool = hub.spools.create({"name": "X PLA Silk Rainbow", "vendor": "X", "material": "PLA", "color": "#E53935"})
    hub.spools.assign(spool["id"], "a1", "1-2")
    proposal = asyncio.run(hub.slot_choices("a1"))["slots"][1]
    assert (proposal["material"], proposal["color"]) == ("PLA Silk", "#E53935")
    assert bambu.SLOT_TYPES[proposal["material"]] == ("PLA", "GFL96")      # stored as PLA, with the silk profile
