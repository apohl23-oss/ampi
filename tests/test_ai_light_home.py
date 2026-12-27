"""The AI assistant switches lights at once, proposes homing for confirmation and asks the user with answer buttons;
MCP clients propose both (see SPEC.md).

The demo printers stand in for real ones: they keep their light and their homed axes, so the tests see what a
switch or a confirmed homing changed on the printer.
"""

import asyncio

from ampi import mcp
from ampi.assistant import summarize_state
from ampi.hub import Hub
from ampi.llm import ProviderError
from tests.test_demo import demo


def hub_with(tmp_path, *ids: str) -> Hub:
    hub = Hub(tmp_path)
    for pid in ids:
        driver = demo(pid)
        hub.drivers[pid], hub.states[pid] = driver, driver.state
    return hub


def run(hub, name: str, args: dict):
    async def scenario():
        reply = await hub.assistant.run_tool(name, args)
        for driver in hub.drivers.values():
            driver.refresh()
        return reply
    return asyncio.run(scenario())


# --- Light ---------------------------------------------------------------------
def test_the_ai_switches_a_light_at_once(tmp_path):
    hub = hub_with(tmp_path, "demo-x1c")
    assert hub.states["demo-x1c"].light is True
    reply = run(hub, "set_light", {"printer": "demo-x1c", "on": False})
    assert reply["done"] is True
    assert hub.states["demo-x1c"].light is False
    assert not hub.pending                                  # no confirmation for a light
    # The event list shows what the AI switched; a light the user switches is not listed (it would flood the list)
    assert any(e["printer_id"] == "demo-x1c" for e in hub.events if e["kind"] == "action")


def test_the_ai_switches_every_light_at_once(tmp_path):
    hub = hub_with(tmp_path, "demo-x1c", "demo-a1mini", "demo-u1")
    reply = run(hub, "set_light", {"printer": "all", "on": True})
    assert reply["done"] is True and not reply["failed"]
    assert sorted(reply["switched"]) == sorted(s.name for s in hub.states.values())
    assert all(s.light is True for s in hub.states.values())
    reply = run(hub, "set_light", {"printer": "alle", "on": False})
    assert all(s.light is False for s in hub.states.values())


def test_a_printer_that_fails_stops_no_other_light(tmp_path):
    hub = hub_with(tmp_path, "demo-x1c", "demo-u1")

    async def broken(on):
        raise RuntimeError("no answer")
    hub.drivers["demo-u1"].set_light = broken
    reply = run(hub, "set_light", {"printer": "all", "on": False})
    assert reply["switched"] == [hub.states["demo-x1c"].name]
    assert len(reply["failed"]) == 1 and "no answer" in reply["failed"][0]
    assert hub.states["demo-x1c"].light is False


def test_the_state_for_the_model_names_the_light(tmp_path):
    hub = hub_with(tmp_path, "demo-x1c")
    assert summarize_state(hub.states["demo-x1c"])["light"] == "an"


# --- Homing ----------------------------------------------------------------------
def test_homing_waits_for_the_users_confirmation(tmp_path):
    hub = hub_with(tmp_path, "demo-a1mini-2")
    driver = hub.drivers["demo-a1mini-2"]
    driver.homed = ""
    reply = run(hub, "home_printer", {"printer": "demo-a1mini-2"})
    assert "error" not in reply, reply
    (pending,) = hub.pending.values()
    assert pending.action == "home" and pending.source == "ai"
    assert driver.homed == ""                               # nothing moved before the confirmation

    async def confirm():
        return await hub.confirm(pending.id)
    asyncio.run(confirm())
    assert driver.homed == "xyz"


def test_homing_is_refused_while_a_printer_prints(tmp_path):
    hub = hub_with(tmp_path, "demo-x1c")
    hub.states["demo-x1c"].status = "printing"
    reply = run(hub, "home_printer", {"printer": "demo-x1c"})
    assert "error" in reply
    assert not hub.pending


def test_a_printer_that_cannot_move_gets_no_homing_proposal(tmp_path):
    hub = hub_with(tmp_path, "demo-a1mini-2")
    hub.states["demo-a1mini-2"].motion = False          # e.g. a FlashForge Creator 5: no device panel
    reply = run(hub, "home_printer", {"printer": "demo-a1mini-2"})
    assert "error" in reply and "verfahren" in reply["error"]
    assert not hub.pending                              # refused before, not after the user confirmed


# --- Asking with answer buttons ------------------------------------------------------
def test_a_question_of_the_ai_comes_with_its_answers(tmp_path):
    hub = hub_with(tmp_path, "demo-x1c")
    assistant = hub.assistant
    assistant._choices = None
    reply = asyncio.run(assistant.run_tool("ask_user", {
        "question": "Which printer?",
        "options": [{"label": "X1C", "kind": "recommended"}, {"label": "  A1   mini ", "kind": "check"},
                    {"label": "None", "kind": "reject"}, {"label": "X1C", "kind": "neutral"},     # twice: dropped
                    {"label": "Later", "kind": "whatever"}, {"label": "Fifth", "kind": "neutral"}]}))
    assert "error" not in reply
    assert assistant._choices == {"question": "Which printer?", "options": [
        {"label": "X1C", "kind": "recommended"}, {"label": "A1 mini", "kind": "check"},
        {"label": "None", "kind": "reject"}, {"label": "Later", "kind": "neutral"}]}


def test_a_question_needs_two_answers(tmp_path):
    hub = hub_with(tmp_path, "demo-x1c")
    reply = asyncio.run(hub.assistant.run_tool("ask_user", {"question": "Go on?",
                                                            "options": [{"label": "Yes", "kind": "recommended"}]}))
    assert "error" in reply
    assert hub.assistant._choices is None


def test_the_chat_answer_carries_the_buttons(tmp_path):
    hub = hub_with(tmp_path, "demo-x1c")
    question = {"question": "Start now?", "options": [{"label": "Yes", "kind": "recommended"},
                                                      {"label": "No", "kind": "reject"}]}

    async def ask(text):
        await hub.assistant.run_tool("ask_user", question)
        return {"text": "Start now?", "provider": "test", "choices": hub.assistant._choices}
    hub.assistant.ask = ask
    answer = asyncio.run(hub.chat("print it", speak=False))
    assert answer["choices"] == question
    assert hub.chat_log[-1]["choices"] == question


def test_a_provider_that_fails_after_asking_leaves_no_buttons(tmp_path):
    """The fallback chain: the first provider asks (ask_user) and then fails; the second answers without a question,
    so its answer has no buttons of a question it never asked."""
    hub = hub_with(tmp_path, "demo-x1c")
    hub.config.data["ai"]["providers"] = [{"id": "a", "name": "A", "enabled": True},
                                          {"id": "b", "name": "B", "enabled": True}]
    question = {"question": "Start now?", "options": [{"label": "Yes", "kind": "recommended"},
                                                      {"label": "No", "kind": "reject"}]}

    class Asks:
        async def chat(self, system, history, text, tools, run_tool, **kw):
            await run_tool("ask_user", question)
            raise ProviderError("connection lost")

    class Answers:
        async def chat(self, system, history, text, tools, run_tool, **kw):
            return "The X1C prints."
    hub.assistant.provider = lambda provider_id: Asks() if provider_id == "a" else Answers()
    answer = asyncio.run(hub.assistant.ask("how is the X1C?"))
    assert answer["provider"] == "B" and "choices" not in answer


# --- MCP -------------------------------------------------------------------------------
def test_mcp_proposes_the_light_and_homing(tmp_path):
    hub = hub_with(tmp_path, "demo-a1mini-2")
    names = {t["name"] for t in mcp.TOOLS}
    assert {"set_light", "home_printer"} <= names

    async def scenario():
        await mcp.call_tool(hub, "set_light", {"printer": "demo-a1mini-2", "on": True}, "full")
        await mcp.call_tool(hub, "home_printer", {"printer": "demo-a1mini-2"}, "full")
        return list(hub.pending.values())
    pending = asyncio.run(scenario())
    assert [(p.action, p.params, p.source) for p in pending] == [("set_light", {"on": True}, "mcp"),
                                                                 ("home", {}, "mcp")]
    assert hub.states["demo-a1mini-2"].light is False            # an MCP client only proposes


def test_mcp_monitoring_tokens_switch_nothing(tmp_path):
    hub = hub_with(tmp_path, "demo-x1c")
    reply = asyncio.run(mcp.call_tool(hub, "set_light", {"printer": "demo-x1c", "on": False}, "read"))
    assert reply["isError"] is True
    assert not hub.pending
