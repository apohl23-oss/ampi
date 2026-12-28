"""Object skipping: Klipper's exclude_object, the checks before a skip, the U1 lock, AI and MCP proposals."""

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import mcp
from ampi.assistant import CRITICAL
from ampi.hub import Hub
from ampi.monitor import Event
from ampi.printers import PrinterError, create_driver, moonraker
from ampi.printers.demo import DEMO_PRINTERS
from ampi.printers.moonraker import MoonrakerPrinter, bed_area, firmware_tuple, map_objects, skip_lock
from ampi.web import create_app

FILE = "brackets.gcode"
NAMES = ["BRACKET.STL_ID_0_COPY_0", "BRACKET.STL_ID_0_COPY_1", "CLIP_ID_1_COPY_0"]


def exclude(skipped=(), current=None, names=NAMES) -> dict:
    return {"objects": [{"name": n, "center": [50 + 40 * i, 60], "polygon": [[40 + 40 * i, 50], [60 + 40 * i, 50],
                                                                          [60 + 40 * i, 70]]}
                        for i, n in enumerate(names)],
            "excluded_objects": list(skipped), "current_object": current}


def printing(objects: dict | None = None, state="printing") -> dict:
    status = {"webhooks": {"state": "ready"}, "print_stats": {"state": state, "filename": FILE},
              "toolhead": {"extruder": "extruder", "position": [0, 0, 0, 0]}, "extruder": {"temperature": 240}}
    if objects is not None:
        status["exclude_object"] = objects
    return status


def klipper(hub: Hub, status: dict, model="", firmware="") -> MoonrakerPrinter:
    """A Klipper printer as Moonraker reports it; G-code it would send is recorded in driver.sent."""
    driver = MoonrakerPrinter({"id": "v", "name": "Voron", "host": "127.0.0.1"}, hub._on_state)
    driver._status, driver._meta_file = status, FILE
    driver._machine = {"model": model, "firmware": firmware, "bed": [0, 0, 350, 350]}
    driver.sent = []

    async def gcode(script, timeout=60):
        driver.sent.append(script)
    driver.gcode = gcode
    driver._apply()
    hub.drivers["v"], hub.states["v"] = driver, driver.state
    return driver


def start_job(hub: Hub, driver) -> str:
    return hub.jobs.on_event(Event("v", "Voron", "print_started", "info", "started"), driver.state)["uid"]


# --- What the printer reports ----------------------------------------------------
def test_klipper_objects_are_named_numbered_and_marked():
    objects = map_objects(exclude(skipped=["bracket.stl_id_0_copy_1"], current="CLIP_ID_1_COPY_0"))
    assert [o.name for o in objects] == ["BRACKET 1", "BRACKET 2", "CLIP"]
    assert [o.skipped for o in objects] == [False, True, False] and [o.current for o in objects] == [False, False, True]
    assert objects[0].center == [50.0, 60.0] and len(objects[0].polygon) == 3
    broken = map_objects({"objects": [{"name": "A", "polygon": [[1, 2], ["x"]]}, {"center": [1, 1]}, "junk"]})
    assert [(o.id, o.polygon, o.center) for o in broken] == [("A", None, None)]   # no name: left out


def test_bed_of_the_map_prefers_the_known_build_volume():
    u1 = {"stepper_x": {"position_min": 0, "position_max": 271}, "stepper_y": {"position_min": -1, "position_max": 335}}
    assert bed_area(u1, (270, 270, 270)) == [0.0, 0.0, 270.0, 270.0]     # measured: Y travels 335 mm for tool changes
    assert bed_area(u1, None) == [0.0, 0.0, 271.0, 335.0] and bed_area({}, None) is None


def test_u1_is_locked_until_a_fixed_firmware_is_known(monkeypatch):
    assert firmware_tuple("2.0.0.205_20260914173503") == (2, 0, 0) == firmware_tuple("2.0.0-paxx12-24")
    assert "u1-klipper" in skip_lock("u1", "2.1.0.300") and skip_lock("", "2.1.0") == ""
    monkeypatch.setattr(moonraker, "U1_SKIP_FIXED_IN", (2, 2, 0))
    assert skip_lock("u1", "2.1.0.300") and skip_lock("u1", "2.2.0.10_2027") == ""


def test_driver_says_why_skipping_is_not_possible(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        plain = klipper(hub, printing())                                        # no [exclude_object]
        assert not plain.state.skip_supported and "exclude_object" in plain.state.skip_note
        u1 = klipper(hub, printing(exclude()), model="u1", firmware="2.0.0.205_20260914173503")
        assert not u1.state.skip_supported and "u1-klipper" in u1.state.skip_note and len(u1.state.objects) == 3
        voron = klipper(hub, printing(exclude()))
        assert voron.state.skip_supported and voron.state.skip_note == "" and voron.state.bed == [0, 0, 350, 350]
        done = klipper(hub, printing(exclude(), state="complete"))
        assert done.state.objects == []                    # Klipper keeps them after the print; they no longer matter
    asyncio.run(scenario())


# --- Checks before a skip ----------------------------------------------------------
def test_skip_sends_exclude_object_for_the_running_print(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = klipper(hub, printing(exclude()))
        job = start_job(hub, driver)
        params = {"objects": ["BRACKET 2"], "job": job, "file": FILE}             # by name, as people say it
        assert "BRACKET 2" in await hub.perform("v", "skip_objects", params)
        assert driver.sent == ["EXCLUDE_OBJECT NAME=BRACKET.STL_ID_0_COPY_1"]
        assert hub.events[-1]["kind"] == "action" and "BRACKET 2" in hub.events[-1]["text"]
        await hub.perform("v", "skip_objects", {**params, "objects": ["clip_id_1_copy_0"]})   # by id, any case
        assert driver.sent[-1] == "EXCLUDE_OBJECT NAME=CLIP_ID_1_COPY_0"
    asyncio.run(scenario())


@pytest.mark.parametrize("change, message", [
    ({"job": "older-job"}, "anderer Druck"),
    ({"file": "other.gcode"}, "anderer Druck"),
    ({"objects": []}, "Wähle die Objekte"),
    ({"objects": "BRACKET 1"}, "Wähle die Objekte"),
    ({"objects": ["GEAR"]}, "kein Objekt „GEAR“"),
    ({"objects": ["BRACKET 1", "BRACKET 2", "CLIP"]}, "alle verbleibenden"),
])
def test_skip_refuses_what_does_not_fit(tmp_path, change, message):
    async def scenario():
        hub = Hub(tmp_path)
        driver = klipper(hub, printing(exclude()))
        params = {"objects": ["BRACKET 1"], "job": start_job(hub, driver), "file": FILE, **change}
        with pytest.raises(PrinterError, match=message):
            await hub.perform("v", "skip_objects", params)
        assert driver.sent == []
    asyncio.run(scenario())


def test_skip_refuses_skipped_unsafe_locked_and_idle(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        cases = [
            (printing(exclude(skipped=[NAMES[1]])), "", ["BRACKET 2"], "schon übersprungen"),
            (printing(exclude(names=["PART A", "PART_B"])), "", ["PART A"], "ungewöhnlichen Objektnamen"),
            (printing(exclude()), "u1", ["BRACKET 1"], "u1-klipper"),
            (printing(exclude(), state="standby"), "", ["BRACKET 1"], "nur während eines Drucks"),
        ]
        for status, model, objects, message in cases:
            driver = klipper(hub, status, model=model, firmware="2.0.0.205")
            job = start_job(hub, driver) if driver.state.status == "printing" else ""
            with pytest.raises(PrinterError, match=message):
                await hub.perform("v", "skip_objects", {"objects": objects, "job": job, "file": FILE})
            assert driver.sent == []
    asyncio.run(scenario())


def test_a_confirmed_proposal_is_checked_again(tmp_path):
    """An AI proposal waits up to 90 s: if a new print has started by then, nothing is skipped."""
    async def scenario():
        hub = Hub(tmp_path)
        driver = klipper(hub, printing(exclude()))
        start_job(hub, driver)
        result = await mcp.call_tool(hub, "skip_print_objects", {"objects": ["CLIP"]}, "full")
        pending = next(iter(hub.pending.values()))
        assert result["structuredContent"]["status"].startswith("waiting") and pending.action == "skip_objects"
        start_job(hub, driver)                                     # the next print, same file
        assert "anderer Druck" in await hub.confirm(pending.id) and driver.sent == []
    asyncio.run(scenario())


# --- AI, MCP and the web ---------------------------------------------------------------
def test_mcp_lists_objects_and_needs_full_access_to_skip(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        klipper(hub, printing(exclude(skipped=[NAMES[0]], current=NAMES[2])))
        listed = (await mcp.call_tool(hub, "list_print_objects", {}, "read"))["structuredContent"]
        assert [(o["name"], o["status"]) for o in listed["objects"]] == [
            ("BRACKET 1", "übersprungen"), ("BRACKET 2", "aktiv"), ("CLIP", "wird gerade gedruckt")]
        assert listed["skipping"] == "möglich" and listed["file"] == FILE
        refused = await mcp.call_tool(hub, "skip_print_objects", {"objects": ["CLIP"]}, "read")
        assert refused["isError"] and not hub.pending
        tools = {t["name"]: t for t in mcp.TOOLS}
        assert tools["list_print_objects"]["annotations"]["readOnlyHint"]
        assert not tools["skip_print_objects"]["annotations"]["readOnlyHint"]
    asyncio.run(scenario())
    assert "skip_objects" in CRITICAL               # a spoken "yes" never confirms it together with other actions


def test_assistant_proposes_a_skip_bound_to_the_job(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = klipper(hub, printing(exclude()))
        job = start_job(hub, driver)
        reply = await hub.assistant.run_tool("skip_objects", {"printer": "Voron", "objects": ["BRACKET 1"]})
        pending = next(iter(hub.pending.values()))
        assert "BRACKET 1" in reply["action"] and pending.params == {"objects": ["BRACKET 1"], "job": job, "file": FILE}
        status = hub.assistant.run_tool("get_printer_status", {"printer": "Voron"})
        assert [o["name"] for o in (await status)["objects"]] == ["BRACKET 1", "BRACKET 2", "CLIP"]
    asyncio.run(scenario())


def test_skip_over_the_web_needs_full_access(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["server"].update(access_token="full-token", read_token="read-token")
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = klipper(hub, printing(exclude()))
            body = {"action": "skip_objects", "params": {"objects": ["CLIP"], "job": start_job(hub, driver),
                                                         "file": FILE}}
            read = await client.post("/api/printers/v/action", json=body, headers={"Authorization": "Bearer read-token"})
            assert read.status == 403 and driver.sent == []
            full = await client.post("/api/printers/v/action", json=body, headers={"Authorization": "Bearer full-token"})
            assert full.status == 200 and driver.sent == ["EXCLUDE_OBJECT NAME=CLIP_ID_1_COPY_0"]
    asyncio.run(scenario())


def test_demo_printers_show_both_cases(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        for cfg in json.loads(json.dumps(DEMO_PRINTERS)):
            if cfg.get("model") in ("u1", "voron", "x1"):
                driver = create_driver(cfg, hub._on_state)
                driver.refresh()
                hub.drivers[cfg["id"]], hub.states[cfg["id"]] = driver, driver.state
        u1, voron = hub.states["demo-u1"], hub.states["demo-voron"]
        assert u1.objects and not u1.skip_supported and voron.skip_supported and len(voron.objects) == 12
        await hub.perform("demo-voron", "skip_objects", {"objects": ["CLIP 4"], "job": "", "file": voron.filename})
        hub.drivers["demo-voron"].refresh()
        assert [o.name for o in hub.states["demo-voron"].objects if o.skipped] == ["CLIP 4"]
        # The Bambu demo: the printer's own ids, sent as such and reported back in s_obj
        x1c = hub.states["demo-x1c"]
        assert x1c.skip_supported and [o.id for o in x1c.objects][:3] == ["47", "58", "69"]
        await hub.perform("demo-x1c", "skip_objects", {"objects": ["Hook"], "job": "", "file": x1c.filename})
        hub.drivers["demo-x1c"].refresh()
        assert [o.name for o in hub.states["demo-x1c"].objects if o.skipped] == ["Hook"]
        assert hub.drivers["demo-x1c"].raw[1]["s_obj"] == [92]
    asyncio.run(scenario())
