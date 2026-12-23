"""The image check knows what the slicer adds besides the parts: a print with organic tree supports and a prime
tower tells the model so, because thin, branching supports looked like spaghetti to it and paused a good print.

The supports come from the G-code check AMPI runs before a start (send or start from the printer's list), noted by
printer and file name; a file AMPI never checked keeps the general prompt."""

import asyncio

import pytest

from ampi.gcode_check import analyze
from ampi.hub import Hub
from tests.test_gcode import GOOD_BODY, orca_file
from tests.test_watch import add, ai_on

TREE = orca_file(GOOD_BODY, types="PLA;PLA").replace(
    b"; enable_prime_tower = 0\n",
    b"; enable_prime_tower = 1\n; enable_support = 1\n; support_type = tree(auto)\n; support_style = organic\n")


def test_the_gcode_check_reads_support_style_and_prime_tower():
    report = analyze(TREE, "ampi.gcode", None)
    assert report["support"] is True and report["support_type"] == "tree(auto)"
    assert report["support_style"] == "organic" and report["prime_tower"] is True
    plain = analyze(orca_file(GOOD_BODY), "plain.gcode", None)
    assert plain["support"] is None and plain["prime_tower"] is False        # "enable_prime_tower = 0"


def scenario_hub(tmp_path):
    hub = Hub(tmp_path)
    ai_on(hub)
    printer = add(hub, "p", "P1")
    printer.state.camera = True
    printer.state.online = True

    async def snapshot():
        return b"\xff\xd8jpeg", "image/jpeg"
    printer.snapshot = snapshot
    seen = []

    async def ask_image(prompt, question, image, parse, max_tokens=400):
        seen.append((prompt, question))
        return parse('{"visible": true, "failure": false, "confidence": 0.1, "reason": "ok"}'), "Test-KI"
    hub.assistant.ask_image = ask_image
    return hub, printer, seen


def test_the_check_and_the_look_name_tree_supports_and_the_prime_tower(tmp_path):
    async def scenario():
        hub, printer, seen = scenario_hub(tmp_path)
        await hub.analyze_printer_file("p", "AMPI - Alles gut.gcode", TREE)          # the check before the start
        printer.state.filename = "AMPI - Alles gut.gcode"
        await hub.vision.check("p", alert=False)
        printer.state.filename = "gcodes/AMPI - Alles gut.gcode"                     # reported with its folder
        await hub.vision.look("p", "Alles gut?")
        printer.state.filename = "anderes.gcode"                                     # a file AMPI never checked
        await hub.vision.check("p", alert=False)
        return seen
    seen = asyncio.run(scenario())
    (check_prompt, _), (_, look_question), (other_prompt, _) = seen
    for text in (check_prompt, look_question):
        assert "tree supports" in text and "prime tower" in text and "not a failure" in text
    assert "slicer settings of this print" not in other_prompt
    assert "organic supports" in other_prompt              # the general prompt describes them in any case


def test_plain_supports_without_tree_style_and_nothing_at_all(tmp_path):
    hub, _printer, _seen = scenario_hub(tmp_path)
    hub._note_print_context("p", "a.gcode", {"support": True, "support_type": "normal(auto)", "support_style": "grid",
                                             "prime_tower": False})
    hub.states["p"].filename = "a.gcode"
    note = hub.vision.context_note("p")
    assert "support structures under overhangs" in note and "tree" not in note and "prime tower" not in note
    hub._note_print_context("p", "a.gcode", {"support": False, "support_type": "", "support_style": "",
                                             "prime_tower": False})
    assert hub.vision.context_note("p") == ""


def test_building_blocks_keep_their_two_argument_check(tmp_path):
    """Only the built-in AI check takes the context: an image check from a building block is called as before."""
    async def scenario():
        hub, printer, _seen = scenario_hub(tmp_path)
        await hub.analyze_printer_file("p", "t.gcode", TREE)
        printer.state.filename = "t.gcode"
        calls = []

        class Block:
            def __init__(self, vision):
                pass

            async def check(self, data, mime):
                calls.append((data, mime))
                return {"visible": True, "failure": False, "confidence": 0.0, "reason": ""}
        hub.vision._engine = lambda backend: Block
        result = await hub.vision.check("p", alert=False)
        return calls, result
    calls, result = asyncio.run(scenario())
    assert calls == [(b"\xff\xd8jpeg", "image/jpeg")] and "error" not in result


def test_the_u1_names_its_purge_waste_with_or_without_a_checked_file(tmp_path):
    """The Snapmaker U1 flushes the nozzle beside its parked heads at every head change: the model took that waste for
    loose filament nests and paused a good print, so the U1 always tells the model, also for a file AMPI never
    checked; the slicer sentence comes first."""
    hub, _printer, _seen = scenario_hub(tmp_path)
    hub.states["p"].model = "u1"
    hub.states["p"].filename = "anderes.gcode"
    alone = hub.vision.context_note("p")
    assert "Snapmaker U1" in alone and "purge waste" in alone and "not a failure" in alone
    assert "slicer settings" not in alone
    hub._note_print_context("p", "a.gcode", {"support": True, "support_type": "tree(auto)", "support_style": "organic",
                                             "prime_tower": True})
    hub.states["p"].filename = "a.gcode"
    both = hub.vision.context_note("p")
    assert both.startswith("The slicer settings of this print add tree supports") and both.endswith(alone)
    hub.states["p"].model = "x1"                          # a model without a note keeps the slicer sentence only
    assert "Snapmaker" not in hub.vision.context_note("p") and "tree supports" in hub.vision.context_note("p")


def test_the_check_and_the_look_of_a_u1_carry_the_note(tmp_path):
    async def scenario():
        hub, printer, seen = scenario_hub(tmp_path)
        printer.state.model = "u1"
        printer.state.filename = "x.gcode"
        await hub.vision.check("p", alert=False)
        await hub.vision.look("p", "Alles gut?")
        return seen
    (check_prompt, _), (_, look_question) = asyncio.run(scenario())
    assert "purge waste below and beside the parked heads" in check_prompt
    assert "purge waste below and beside the parked heads" in look_question


@pytest.mark.parametrize(("model", "name", "normal"), [
    ("h2", "Bambu Lab H2 series", "purge chute"),               # H2D and H2D Pro
    ("h2c", "Bambu Lab H2 series", "Vortek rack"),
    ("creator5", "FlashForge Creator 5 tool changer", "purge waste"),
    ("creator5pro", "FlashForge Creator 5 Pro tool changer", "purge waste"),
    ("p3c", "SwapTek", "wipe tower"),
    ("h3c", "SwapTek", "wipe tower"),
])
def test_other_multi_head_printers_name_what_they_leave_beside_the_print(tmp_path, model, name, normal):
    """The H2 series, the Creator 5 and the SwapTek tool changers also show purge waste, parked heads or a wipe tower
    in every image: their note reaches the check and the look like the U1's, after the slicer sentence."""
    hub, _printer, _seen = scenario_hub(tmp_path)
    hub.states["p"].model = model
    hub.states["p"].filename = "anderes.gcode"
    note = hub.vision.context_note("p")
    assert name in note and normal in note and "not a failure" in note and "Snapmaker" not in note
    hub._note_print_context("p", "a.gcode", {"support": True, "support_type": "normal(auto)", "support_style": "",
                                             "prime_tower": False})
    hub.states["p"].filename = "a.gcode"
    assert hub.vision.context_note("p") == "The slicer settings of this print add support structures under " \
        "overhangs. They are expected in the image and are not a failure. " + note


@pytest.mark.parametrize("model", ["x1", "p1", "a1", "a1mini", "p2", "h2s", ""])
def test_single_nozzle_printers_have_no_model_note(tmp_path, model):
    hub, _printer, _seen = scenario_hub(tmp_path)
    hub.states["p"].model = model
    hub.states["p"].filename = "anderes.gcode"
    assert hub.vision.context_note("p") == ""


def test_the_general_prompt_lists_purge_waste_as_normal():
    from ampi.vision import PROMPT
    text = PROMPT.format(language="German")
    assert "purge waste" in text and "below parked tool heads" in text
    assert text.index("purge waste") < text.index("Answer only with this JSON")
