"""Material profiles and preheating: plan, lifecycle, printer limits and the ways to ask for it."""

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi.hub import Hub
from ampi.materials import DEFAULT_MATERIALS, find_profile, normalize_material, normalize_materials
from ampi.model import Filament, Heater, PrinterState
from ampi.monitor import Monitor
from ampi.preheat import make_plan
from ampi.printers.bambu import map_report
from ampi.printers.base import PrinterError
from ampi.printers.moonraker import MoonrakerPrinter
from ampi.web import create_app
from tests.test_server import FakeDriver

PROFILES = normalize_materials({"profiles": DEFAULT_MATERIALS})["profiles"]


def tool_changer(status="standby", active="Head 2") -> PrinterState:
    """A U1-like printer: four heads with their own filament, bed up to 100 °C, closed chamber."""
    state = PrinterState(id="u1", name="U1", kind="moonraker", online=True, status=status, active_tool=active)
    state.heaters = [Heater(f"extruder{i or ''}", f"Head {i + 1}", "nozzle", 25.0, 0.0, max_temp=300.0)
                     for i in range(4)]
    state.heaters += [Heater("heater_bed", "Bed", "bed", 25.0, 0.0, max_temp=100.0),
                      Heater("temperature_sensor cavity", "Chamber", "chamber", 24.0, None, settable=False)]
    state.filaments = [Filament(str(i), f"Head {i + 1}", m, present=True)
                       for i, m in enumerate(["PLA Matte", "PETG", "ABS", "PLA"])]
    return state


def test_profiles_match_filament_names():
    names = {m: (find_profile(PROFILES, m) or {}).get("name") for m in
             ["PLA Matte", "PLA+", "pla", "PLA-S", "PLA-CF", "PETG HF", "PETG Basic", "ABS-GF", "TPU 95A",
              "PA6-CF", "PA12-CF", "PA6", "PAHT-CF", "PCTG", "Support W", ""]}
    assert names == {"PLA Matte": "PLA", "PLA+": "PLA", "pla": "PLA", "PLA-S": "PLA", "PLA-CF": "PLA-CF",
                     "PETG HF": "PETG HF", "PETG Basic": "PETG", "ABS-GF": "ABS", "TPU 95A": "TPU",
                     "PA6-CF": "PA-CF", "PA12-CF": "PA-CF", "PA6": "PA", "PAHT-CF": None, "PCTG": None,
                     "Support W": None, "": None}
    own = PROFILES + [normalize_material({"name": "PLA Matte", "nozzle": 215, "bed": 60})]
    assert find_profile(own, "pla matte")["name"] == "PLA Matte"     # an exact own profile wins


def test_own_material_with_ranges():
    silk = normalize_material({"name": " TPU  Silk ", "nozzle": "220", "nozzle_min": 210, "nozzle_max": 230,
                               "bed": 38, "bed_min": 35, "bed_max": 40, "soak_min": 500, "notes": "selten"})
    assert silk["name"] == "TPU Silk" and silk["soak_min"] == 120 and silk["notes"] == "selten"
    assert (silk["nozzle_min"], silk["nozzle"], silk["nozzle_max"]) == (210, 220, 230)
    wide = normalize_material({"name": "X", "nozzle": 250, "nozzle_min": 260, "nozzle_max": 240})
    assert wide["nozzle_min"] <= 250 <= wide["nozzle_max"]            # the range always holds the preheat value
    section = normalize_materials({"hold_min": 0, "profiles": [{"name": ""}, {"name": "PLA"}, {"name": "pla"}]})
    assert [p["name"] for p in section["profiles"]] == ["PLA"] and section["hold_min"] == 15


def test_plan_uses_the_filament_of_the_active_or_named_head():
    state = tool_changer()
    plan = make_plan(state, PROFILES, {})
    assert plan.material == "PETG" and plan.targets == {"heater_bed": 75.0, "extruder1": 240.0}
    plan = make_plan(state, PROFILES, {"head": "Head 1"})
    assert plan.material == "PLA Matte" and plan.profile["name"] == "PLA"
    assert plan.targets == {"heater_bed": 65.0, "extruder": 220.0}
    plan = make_plan(state, PROFILES, {"material": "pla", "head": "head 4"})
    assert plan.targets["extruder3"] == 220.0


def test_heat_soak_heats_only_the_bed_within_the_printers_limit():
    plan = make_plan(tool_changer(), PROFILES, {"head": "Head 3"})              # ABS: heat soak, bed 100 °C
    assert plan.soak_s == 30 * 60 and plan.targets == {"heater_bed": 100.0} and not plan.limited
    plan = make_plan(tool_changer(), PROFILES, {"head": "Head 3", "material": "PC"})     # PC wants 110 °C
    assert plan.targets == {"heater_bed": 100.0} and plan.limited and "100" in plan.description
    plan = make_plan(tool_changer(), PROFILES, {"head": "Head 3", "soak": False})
    assert plan.soak_s == 0 and plan.targets == {"heater_bed": 100.0, "extruder2": 255.0}
    open_printer = tool_changer()
    open_printer.heaters = [h for h in open_printer.heaters if h.kind != "chamber"]
    assert make_plan(open_printer, PROFILES, {"head": "Head 3"}).soak_s == 0    # no enclosure, no soak


def test_plan_refuses_what_it_cannot_do():
    with pytest.raises(PrinterError):
        make_plan(tool_changer(status="printing"), PROFILES, {})
    with pytest.raises(PrinterError):
        make_plan(tool_changer(), PROFILES, {"material": "PCTG"})                # no profile
    with pytest.raises(PrinterError):
        make_plan(tool_changer(), PROFILES, {"head": "Head 9"})
    ams = PrinterState(id="x1c", name="X1C", kind="bambu", online=True, status="standby")
    ams.heaters = [Heater("nozzle", "Nozzle", "nozzle", 25.0, 0.0), Heater("bed", "Bed", "bed", 25.0, 0.0)]
    ams.filaments = [Filament("1-1", "AMS 1 · 1", "PETG", present=True), Filament("1-2", "AMS 1 · 2", "PLA", present=True)]
    with pytest.raises(PrinterError):
        make_plan(ams, PROFILES, {})                       # two materials and none loaded: AMPI asks
    ams.filaments[1].loaded = True
    assert make_plan(ams, PROFILES, {}).material == "PLA"
    ams.filaments = [Filament("1-1", "AMS 1 · 1", "PLA Basic", present=True), Filament("1-2", "AMS 1 · 2", "PLA", present=True)]
    assert make_plan(ams, PROFILES, {}).profile["name"] == "PLA"      # all trays PLA: no question needed


def test_bambu_reports_the_loaded_tray_and_its_limits():
    state = PrinterState(id="a1", name="A1 mini", kind="bambu")
    store = {"gcode_state": "IDLE", "nozzle_temper": 25, "nozzle_target_temper": 0, "bed_temper": 25,
             "bed_target_temper": 0,
             "ams": {"tray_now": "1", "ams": [{"id": "0", "tray": [{"id": "0", "tray_type": "PETG"},
                                                                  {"id": "1", "tray_type": "PLA"}]}]},
             "vt_tray": {"tray_type": "TPU"}}
    map_report(state, store, "a1mini")
    assert [f.loaded for f in state.filaments] == [False, True, False]
    assert {h.kind: h.max_temp for h in state.heaters} == {"nozzle": 300.0, "bed": 80.0}
    store["ams"]["tray_now"] = "254"
    map_report(state, store, "a1mini")
    assert [f.loaded for f in state.filaments] == [False, False, True]


def add_printer(hub: Hub, state: PrinterState) -> FakeDriver:
    driver = FakeDriver({"id": state.id, "name": state.name}, hub._on_state)
    driver.state = state
    calls = driver.calls

    async def set_temperature(heater_id, target):
        calls.append(("temp", heater_id, target))
        state.find_heater(heater_id).target = target

    async def heaters_off():
        calls.append("heaters_off")
        for heater in state.heaters:
            if heater.target is not None:
                heater.target = 0.0
    driver.set_temperature, driver.heaters_off = set_temperature, heaters_off
    hub.drivers[state.id], hub.states[state.id] = driver, state
    return driver


def test_preheat_lifecycle_ready_then_heaters_off(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        state = tool_changer(active="Head 1")
        driver = add_printer(hub, state)
        await hub.perform("u1", "preheat", {})
        assert driver.calls == [("temp", "heater_bed", 65.0), ("temp", "extruder", 220.0)]
        assert state.preheat["phase"] == "heating" and state.preheat["material"] == "PLA Matte"
        t0 = state.preheat["until"] - 20 * 60
        await hub.preheater.tick(t0 + 60)
        assert state.preheat["phase"] == "heating"                         # still cold
        state.heaters[0].actual, state.heaters[4].actual = 219.0, 64.0
        await hub.preheater.tick(t0 + 120)
        assert state.preheat["phase"] == "ready"
        assert [e["kind"] for e in hub.events][-1] == "preheat_ready"
        await hub.preheater.tick(state.preheat["until"] + 1)                # nobody started a print
        assert driver.calls[-1] == "heaters_off" and state.preheat is None
        assert [e["kind"] for e in hub.events][-1] == "preheat_end"
    asyncio.run(scenario())


def test_preheat_ends_quietly_when_a_print_starts_and_reports_heaters_switched_off(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        state = tool_changer()
        add_printer(hub, state)
        await hub.perform("u1", "preheat", {"head": "Head 3"})              # ABS with heat soak
        assert state.preheat["phase"] == "soak"
        state.status = "printing"
        await hub.preheater.tick(state.preheat["until"] - 60)
        assert state.preheat is None and not any(e["kind"].startswith("preheat") for e in hub.events)

        state.status = "standby"
        await hub.perform("u1", "preheat", {})
        state.find_heater("heater_bed").target = 0.0                        # e.g. Klipper's idle timeout
        await hub.preheater.tick(state.preheat["until"] - 60)
        assert state.preheat is None and hub.events[-1]["kind"] == "preheat_end"

        await hub.perform("u1", "preheat", {})
        await hub.perform("u1", "heaters_off", {})                          # heaters off ends it too
        assert state.preheat is None
    asyncio.run(scenario())


def test_failed_start_switches_back_what_was_already_sent(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        state = tool_changer(active="Head 1")
        driver = add_printer(hub, state)
        broken, dead = {"extruder"}, set()

        async def flaky(heater_id, target):                  # heating the nozzle fails, e.g. no answer
            driver.calls.append(("temp", heater_id, target))
            if (heater_id in broken and target) or heater_id in dead:
                raise PrinterError("no answer")
            state.find_heater(heater_id).target = target
        driver.set_temperature = flaky
        with pytest.raises(PrinterError, match="no answer") as err:
            await hub.perform("u1", "preheat", {})
        assert "Noch eingeschaltet" not in str(err.value)
        assert driver.calls == [("temp", "heater_bed", 65.0), ("temp", "extruder", 220.0),
                                ("temp", "heater_bed", 0), ("temp", "extruder", 0)]
        assert state.find_heater("heater_bed").target == 0 and state.preheat is None and not hub.preheater.active

        dead.add("heater_bed")                               # connection gone: switching back off fails too
        with pytest.raises(PrinterError) as err:
            await hub.perform("u1", "preheat", {})
        assert "Noch eingeschaltet: Bed" in str(err.value)
        assert "u1" in hub.preheater.active and state.preheat is None        # watched, but not shown as preheated
        await hub.preheater.tick(1e12)                       # the nozzle target shows 0, AMPI switches off anyway
        assert driver.calls[-1] == "heaters_off" and not hub.preheater.active
        assert "fehlgeschlagenen Vorheizens" in hub.events[-1]["text"]
    asyncio.run(scenario())


def test_no_second_message_when_someone_switched_off_meanwhile(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        state = tool_changer(active="Head 1")
        driver = add_printer(hub, state)
        await hub.perform("u1", "preheat", {})
        state.heaters[0].actual, state.heaters[4].actual = 220.0, 65.0
        await hub.preheater.tick(state.preheat["until"] - 60)
        switch_off = driver.heaters_off

        async def heaters_off():
            # While AMPI switches off, the user presses "heaters off" too, which ends the preheat (hub.perform)
            await hub.preheater.stop("u1")
            await switch_off()
        driver.heaters_off = heaters_off
        await hub.preheater.tick(state.preheat["until"] + 1)
        assert not hub.preheater.active and not any("no print" in e["text"] or "Kein Druck" in e["text"]
                                                    for e in hub.events)
    asyncio.run(scenario())


def test_switch_off_failure_is_reported_once_and_tried_again(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        state = tool_changer(active="Head 1")
        driver = add_printer(hub, state)
        await hub.perform("u1", "preheat", {})
        state.heaters[0].actual, state.heaters[4].actual = 220.0, 65.0
        await hub.preheater.tick(state.preheat["until"] - 60)
        assert state.preheat["phase"] == "ready"
        failures = {"left": 2}
        switch_off = driver.heaters_off

        async def heaters_off():
            if failures["left"]:
                failures["left"] -= 1
                driver.calls.append("heaters_off failed")
                raise PrinterError("busy")
            await switch_off()
        driver.heaters_off = heaters_off
        until = state.preheat["until"]
        for now in (until + 1, until + 6):                   # fails twice: one warning, still watched
            await hub.preheater.tick(now)
        ends = [e for e in hub.events if e["kind"] == "preheat_end"]
        assert len(ends) == 1 and ends[0]["severity"] == "warn" and "busy" in ends[0]["text"]
        assert state.preheat is not None and state.find_heater("heater_bed").target == 65.0
        await hub.preheater.tick(until + 11)                 # third try works
        assert driver.calls[-1] == "heaters_off" and state.preheat is None
        assert hub.events[-1]["kind"] == "preheat_end" and hub.events[-1]["severity"] == "info"
    asyncio.run(scenario())


def test_connection_loss_during_a_preheat_keeps_watching(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        state = tool_changer(active="Head 1")
        driver = add_printer(hub, state)
        await hub.perform("u1", "preheat", {})
        until = state.preheat["until"]
        state.online = False                                 # Wi-Fi gone while the heaters are on
        await hub.preheater.tick(until + 1)
        assert state.preheat is not None and "heaters_off" not in driver.calls
        state.online = True                                  # back: AMPI still switches them off
        await hub.preheater.tick(until + 6)
        assert state.preheat["phase"] == "ready"             # the 20 min were over: ready (with a warning)
        await hub.preheater.tick(state.preheat["until"] + 1)
        assert driver.calls[-1] == "heaters_off" and state.preheat is None
    asyncio.run(scenario())


def test_heating_idle_rule_ignores_a_preheat(tmp_path):
    hub = Hub(tmp_path)
    rules = hub.config.get("rules")
    monitor, state = Monitor(), tool_changer()
    state.heaters[4].target = 65.0
    state.preheat = {"phase": "heating"}
    for now in (0, 16 * 60):
        events = monitor.evaluate(state, rules, now=now)
    assert not any(e.kind == "heating_idle" for e in events)
    state.preheat = None                                   # counter-check: plain heating is still reported
    for now in (17 * 60, 33 * 60):
        events = monitor.evaluate(state, rules, now=now)
    assert any(e.kind == "heating_idle" for e in events)


def test_klipper_idle_timeout_is_extended_and_set_back():
    driver = MoonrakerPrinter({"id": "u1", "name": "U1", "host": "localhost"}, lambda state: None)
    driver._machine = {"idle_timeout": 300.0}
    sent = []

    async def gcode(script, timeout=60):
        sent.append(script)
    driver.gcode = gcode

    async def scenario():
        await driver.keep_heaters_on(120)                  # shorter than the printer's own limit: nothing to do
        await driver.keep_heaters_on(2700)
        driver._status = {"idle_timeout": {"state": "Idle"}, "print_stats": {"state": "standby"}}
        driver._check_idle_restore()                       # "Idle" from before the preheat does not count
        await asyncio.sleep(0)
        assert sent == ["SET_IDLE_TIMEOUT TIMEOUT=2700"]
        driver._status["idle_timeout"]["state"] = "Ready"
        driver._check_idle_restore()
        driver._status["idle_timeout"]["state"] = "Idle"   # the printer switched off by itself
        driver._check_idle_restore()
        await asyncio.sleep(0)
        assert sent == ["SET_IDLE_TIMEOUT TIMEOUT=2700", "SET_IDLE_TIMEOUT TIMEOUT=300"]
        await driver.end_heat_hold()                       # already set back: nothing more
        assert len(sent) == 2
    asyncio.run(scenario())


def test_assistant_mcp_and_web_offer_preheating(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            add_printer(hub, tool_changer())
            result = await hub.assistant.run_tool("preheat", {"printer": "U1", "material": "PLA"})
            pending = next(iter(hub.pending.values()))
            assert pending.action == "preheat" and pending.params["material"] == "PLA" and "action" in result
            assert "PLA" in hub.assistant.system_prompt() and "220/65" in hub.assistant.system_prompt()

            resp = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                     headers={"MCP-Protocol-Version": "2025-06-18"})
            assert "preheat" in [t["name"] for t in (await resp.json())["result"]["tools"]]

            data = await (await client.get("/api/materials")).json()
            assert [p["name"] for p in data["profiles"]] == [p["name"] for p in DEFAULT_MATERIALS]
            resp = await client.post("/api/printers/u1/preheat-plan", json={"head": "Head 3"})
            plan = await resp.json()
            assert plan["profile"] == "ABS" and plan["soak_min"] == 30 and plan["soak_available_min"] == 30
            resp = await client.post("/api/printers/u1/preheat-plan", json={"material": "PCTG"})
            assert resp.status == 409 or resp.status == 400
            resp = await client.post("/api/printers/u1/preheat-plan", json={"head": "Head 3"})
            assert resp.status == 200 and (await resp.json())["available"] is True
            resp = await client.post("/api/printers/none/preheat-plan", json={})
            assert resp.status >= 400                     # unknown printer stays an error
    asyncio.run(scenario())


def test_preheat_plan_of_a_busy_printer_is_no_error(tmp_path):
    """Opening the control tab while printing previews the plan: 200 with the idle reason, not a 400."""
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            add_printer(hub, tool_changer(status="printing"))
            resp = await client.post("/api/printers/u1/preheat-plan", json={"material": "PLA"})
            assert resp.status == 200
            body = await resp.json()
            assert body["available"] is False and body["reason"]
            # a real preheat still refuses, with the same reason (one source of truth)
            from ampi.preheat import preheat_unavailable
            reason = preheat_unavailable(tool_changer(status="printing"))
            assert body["reason"] == reason
            with pytest.raises(PrinterError, match="idle|nichts tut"):
                make_plan(tool_changer(status="printing"), PROFILES, {})
    asyncio.run(scenario())
