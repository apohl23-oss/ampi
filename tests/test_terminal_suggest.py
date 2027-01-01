"""The AI terminal suggestion (ADR 0010 section 6, ADR 0011 'Assistant tools'): one read-only tool that
validates and classifies a proposed line and returns a chat card, but can never send anything."""

import asyncio
import copy
import json
import time

import pytest

from ampi import assistant_tools
from ampi.extensions.terminal import TerminalExtension
from ampi.hub import Hub
from tests.test_terminal_service import Fake, make_service

GOOD = {"printer_id": "p1", "line": "M105", "explanation": "Read the temperatures."}


def make_suggester(tmp_path):
    """A started terminal service with one fake Marlin printer (p1, standby) and its extension."""
    hub, service, driver = make_service(tmp_path)
    hub.config.data["printers"] = [{"id": "p1", "name": "Fake One", "type": "demo", "enabled": True}]
    extension = TerminalExtension(service.ctx)
    extension.service = service
    return hub, service, driver, extension


def run(coro):
    return asyncio.run(coro)


def test_tool_is_offered_only_while_the_extension_runs(tmp_path):
    _hub, _service, _driver, extension = make_suggester(tmp_path)
    assert TerminalExtension(extension.ctx).assistant_tools() == []          # not started: no service
    tools = extension.assistant_tools()
    assert [tool.name for tool in tools] == ["terminal_suggest_command"]
    assert tools[0].name.startswith("terminal_")
    assert tools[0].parameters["type"] == "object"
    assert tools[0].parameters["required"] == ["printer_id", "line", "explanation"]
    assert all(tools[0].parameters["properties"][key]["type"] == "string"
               for key in ("printer_id", "line", "explanation"))
    # the description tells the model that sending stays with the user
    assert "must press Send" in tools[0].description and "again at send time" in tools[0].description


def test_tool_snapshot_follows_the_real_extension_lifecycle(tmp_path):
    hub = Hub(tmp_path)
    hub.config.data["server"].update(access_token="full-token", read_token="read-token")
    hub.config.data["printers"] = [{"id": "u1", "name": "U1", "type": "demo", "enabled": True}]

    async def scenario():
        assert "terminal_suggest_command" not in hub.extensions.snapshot()   # off: never offered
        await hub.set_plugin("extension.terminal", enabled=True)
        try:
            assert "terminal_suggest_command" in hub.extensions.snapshot()
            await hub.set_plugin("extension.terminal", enabled=False)
            assert "terminal_suggest_command" not in hub.extensions.snapshot()
        finally:
            await hub.stop()

    run(scenario())


def test_unknown_and_terminal_less_printers_are_refused(tmp_path):
    hub, service, driver, extension = make_suggester(tmp_path)

    async def scenario():
        await service.start()
        try:
            tool = extension.assistant_tools()[0]
            assert "error" in tool.handler({**GOOD, "printer_id": "nope"})
            blind = Fake({"id": "p2", "name": "Blind"}, lambda state: None)
            blind._info = None
            blind.state.id = "p2"
            hub.drivers["p2"], hub.states["p2"] = blind, blind.state
            assert "error" in tool.handler({**GOOD, "printer_id": "p2"})
            assert "error" in tool.handler({**GOOD, "printer_id": " "})
            assert "error" in tool.handler({"printer_id": "p1", "line": "M105"})   # missing explanation
            assert "error" in tool.handler({**GOOD, "line": 105})                  # not a text
        finally:
            await service.stop()

    run(scenario())


def test_empty_and_overlong_lines_are_refused(tmp_path):
    _hub, service, _driver, extension = make_suggester(tmp_path)

    async def scenario():
        await service.start()
        try:
            tool = extension.assistant_tools()[0]
            for line in ("", "   ", "; only a comment"):
                assert "error" in tool.handler({**GOOD, "line": line}), line
            assert "error" in tool.handler({**GOOD, "line": "M105 " + "X" * 196})   # 201 characters
        finally:
            await service.stop()

    run(scenario())


# the tab is the suggest-layer-only case: the classifier permits it, category Cc does not
@pytest.mark.parametrize("bad", ["\r", "\n", "\r\n", "\t", "\u0085", "\u2028", "\u2029", "\x00", "\x07", "\x1b", "\x7f"])
def test_line_breaks_and_control_characters_are_refused(tmp_path, bad):
    _hub, service, _driver, extension = make_suggester(tmp_path)

    async def scenario():
        await service.start()
        try:
            tool = extension.assistant_tools()[0]
            result = tool.handler({**GOOD, "line": f"M105{bad}"})
            assert "error" in result and "ok" not in result
        finally:
            await service.stop()

    run(scenario())


def test_more_than_one_command_is_refused(tmp_path):
    _hub, service, _driver, extension = make_suggester(tmp_path)

    async def scenario():
        await service.start()
        try:
            tool = extension.assistant_tools()[0]
            # the classifier's normalisation splits these into two commands (idle), or the paste
            # carries the line break itself: either way one suggestion is one command
            for line in ("M104 S200 G28", "M104S200G28", "M105\nM105", "M105 M104 S200"):
                result = tool.handler({**GOOD, "line": line})
                assert "error" in result and "card" not in result, line
        finally:
            await service.stop()

    run(scenario())


def test_credential_shell_sd_and_config_writes_are_refused(tmp_path):
    _hub, service, _driver, extension = make_suggester(tmp_path)

    async def scenario():
        await service.start()
        try:
            tool = extension.assistant_tools()[0]
            refused = {
                "credential": 'M587 S"secret-net" P"secret-pass"',
                "shell": "RUN_SHELL_COMMAND CMD=echo hi",
                "sd_write": "M28 secret.gcode",
                "config_write": "M500",
                "firmware_write": "FIRMWARE_RESTART",
            }
            for label, line in refused.items():
                result = tool.handler({**GOOD, "line": line})
                assert "error" in result and "ok" not in result and "card" not in result, label
            # a credential line is never echoed back to the model
            result = tool.handler({**GOOD, "line": refused["credential"]})
            assert "secret-net" not in json.dumps(result) and "secret-pass" not in json.dumps(result)
            assert refused["credential"] not in json.dumps(result)
            for variant in ('m587 S"secret-net" P"secret-pass"', 'M105 M587 S"secret-net" P"secret-pass"'):
                result = tool.handler({**GOOD, "line": variant})
                assert "error" in result and "secret-net" not in json.dumps(result), variant
        finally:
            await service.stop()

    run(scenario())


def test_writes_marked_only_by_reason_are_refused(tmp_path):
    hub, service, _driver, extension = make_suggester(tmp_path)

    async def scenario():
        await service.start()
        try:
            tool = extension.assistant_tools()[0]
            # Marlin G29 may store the mesh in the firmware settings (probe_level, warn)
            result = tool.handler({**GOOD, "line": "G29"})
            assert "error" in result and "ok" not in result and "card" not in result
        finally:
            await service.stop()

    run(scenario())
    # RepRapFirmware M555 changes the firmware emulation mode (ram_write, confirm)
    hub2, service2, _driver2, extension2 = make_suggester(tmp_path)
    rrf = Fake({"id": "p1", "name": "RRF"}, lambda state: None)
    rrf.state.kind = "reprapfirmware"
    hub2.drivers["p1"], hub2.states["p1"] = rrf, rrf.state

    async def scenario2():
        await service2.start()
        try:
            tool = extension2.assistant_tools()[0]
            result = tool.handler({**GOOD, "line": "M555"})
            assert "error" in result and "ok" not in result and "card" not in result
        finally:
            await service2.stop()

    run(scenario2())


def test_success_result_and_card_shape(tmp_path):
    _hub, service, driver, extension = make_suggester(tmp_path)

    async def scenario():
        await service.start()
        try:
            tool = extension.assistant_tools()[0]
            result = tool.handler({"printer_id": "p1", "line": "m105",
                                   "explanation": "  Read the\ntemperatures.  " + "x" * 400})
            assert result["ok"] is True and result["printer_id"] == "p1"
            assert result["line"] == "M105"                       # the normalised single line
            assert result["level"] == "allow" and result["klass"] == "read"
            assert len(result["explanation"]) == 300 and "\n" not in result["explanation"]
            assert result["card"] == {"printer_id": "p1", "printer_name": "Fake One",
                                      "line": "M105", "explanation": result["explanation"]}
            assert all(isinstance(value, str) for value in result["card"].values())
            assert len(result["card"]["line"]) == len(result["line"]) == 4
            assert driver.sent == []
        finally:
            await service.stop()

    run(scenario())


def test_the_handler_never_sends_anything(tmp_path):
    hub, service, driver, extension = make_suggester(tmp_path)
    calls = []

    async def spy_send(*args, **kwargs):
        calls.append(("send_terminal", args, kwargs))
        return {"status": "accepted"}

    def spy(name):
        def record(*args, **kwargs):
            calls.append((name, args, kwargs))
            return {}

        return record

    service.send_terminal = spy_send
    hub.propose = spy("propose")          # attributes the hub actions would be reached through
    hub.perform = spy("perform")

    async def scenario():
        await service.start()
        try:
            tool = extension.assistant_tools()[0]
            assert tool.handler(GOOD)["ok"] is True
            assert "error" in tool.handler({**GOOD, "line": "M500"})
            assert "error" in tool.handler({**GOOD, "line": 'M587 S"x" P"y"'})
        finally:
            await service.stop()

    run(scenario())
    assert calls == [] and driver.sent == []


def test_at_most_three_suggestions_per_answer(tmp_path):
    hub, service, _driver, extension = make_suggester(tmp_path)

    async def scenario():
        await service.start()
        try:
            tool = extension.assistant_tools()[0]
            results = [tool.handler(GOOD) for _index in range(4)]
            assert [result.get("ok") for result in results] == [True, True, True, None]
            assert "error" in results[3]
            hub.assistant._cards = []      # a new answer: the assistant replaces its card list
            assert tool.handler(GOOD)["ok"] is True
            # an intervening answer without any terminal call must not leave the count stale
            for _index in range(2):
                tool.handler(GOOD)
            hub.assistant._cards = []      # answer B: no tool call at all
            hub.assistant._cards = []      # answer C: a fresh list again
            assert tool.handler(GOOD)["ok"] is True
        finally:
            await service.stop()

    run(scenario())


def test_astral_explanation_is_capped_in_utf16_units(tmp_path):
    _hub, service, _driver, extension = make_suggester(tmp_path)

    async def scenario():
        await service.start()
        try:
            tool = extension.assistant_tools()[0]
            result = tool.handler({**GOOD, "explanation": "\U0001F600" * 200})
            assert result["ok"] is True
            encoded = result["card"]["explanation"].encode("utf-16-le")
            assert len(encoded) <= 600
            assert encoded.decode("utf-16-le") == result["card"]["explanation"]   # whole characters only
            assert len(encoded) // 2 == 300 and result["explanation"].encode("utf-16-le") == encoded
            # a line over 200 UTF-16 units is refused on the same metric
            assert "error" in tool.handler({**GOOD, "line": "M117 " + "\U0001F600" * 100})
            # exactly 200 characters on the wire are accepted
            exact = tool.handler({**GOOD, "line": "M117 " + "x" * 195})
            assert len(exact["line"]) == 200, exact
        finally:
            await service.stop()

    run(scenario())


def test_handler_refuses_after_the_extension_stops(tmp_path):
    _hub, _service, _driver, extension = make_suggester(tmp_path)
    tool = extension.assistant_tools()[0]
    extension.service = None                     # stopped mid-turn, handler already taken
    assert "error" in tool.handler(GOOD)


def test_the_result_passes_the_assistants_size_cap(tmp_path):
    _hub, service, _driver, extension = make_suggester(tmp_path)

    async def scenario():
        await service.start()
        try:
            tool = extension.assistant_tools()[0]
            result = tool.handler({**GOOD, "explanation": "word " * 200})
            assert result["ok"] is True
        finally:
            await service.stop()
        return result

    result = run(scenario())
    model_result = {key: value for key, value in result.items() if key != "card"}
    assert assistant_tools.cap_tool_result(model_result) == model_result
    assert len(json.dumps(model_result, ensure_ascii=False)) <= assistant_tools.MAX_TOOL_RESULT


def test_an_assistant_answer_carries_the_terminal_cards_and_stops_at_three(tmp_path):
    hub = Hub(tmp_path)
    hub.config.data["server"].update(access_token="full-token", read_token="read-token")
    from ampi.printers.demo import DEMO_PRINTERS

    hub.config.data["printers"] = [copy.deepcopy(p) for p in DEMO_PRINTERS if p["id"] == "demo-marlin"]
    hub.config.data["ai"]["providers"] = [{"id": "a", "name": "A", "enabled": True}]
    offered, seen = [], []

    class Recorder:
        """The fake-model pattern of the assistant tests: call the tool four times, then answer."""

        async def chat(self, system, history, text, tools, run_tool, **kw):
            offered.extend(tool["name"] for tool in (tools or []))
            for _index in range(4):
                seen.append(await run_tool("terminal_suggest_command",
                                           {"printer_id": "demo-marlin", "line": "M105",
                                            "explanation": "Read the temperatures."}))
            return "Here is a suggestion."

    async def scenario():
        await hub.set_plugin("extension.terminal", enabled=True)
        try:
            state = hub.states["demo-marlin"]      # the demo board stands idle for the suggestion
            state.online, state.status, state.updated = True, "standby", time.time()
            service = hub.extensions.get("terminal").instance.service
            calls = []

            async def spy_send(*args, **kwargs):
                calls.append((args, kwargs))
                return {"status": "accepted"}

            service.send_terminal = spy_send
            hub.assistant.provider = lambda pid: Recorder()
            answer = await hub.chat("Suggest reading the temperatures", speak=False)
            return answer, calls
        finally:
            await hub.set_plugin("extension.terminal", enabled=False)
            await hub.stop()

    answer, calls = run(scenario())
    assert "terminal_suggest_command" in offered
    assert calls == []                                                   # the tool never sends
    assert [step.get("ok") for step in seen] == [True, True, True, None]
    assert "error" in seen[3]                                            # the fourth suggestion is refused
    assert [card["key"] for card in answer["cards"]] == ["terminal"] * 3
    assert all("card" not in step for step in seen)          # the card goes to the answer, not the model
    assert all(set(card["card"]) == {"printer_id", "printer_name", "line", "explanation"}
               for card in answer["cards"])
    assert all(card["card"]["printer_id"] == "demo-marlin"
               and card["card"]["printer_name"] == "Marlin USB (Demo)" for card in answer["cards"])
    assert all(card["card"]["line"] == "M105" and len(card["card"]["line"]) <= 200
               and len(card["card"]["explanation"]) <= 300 for card in answer["cards"]) 