"""Quick-button catalogue: declared classes must match the safety classifier."""

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

import ampi

from ampi.extensions.terminal.quick import (
    GROUP_FANS,
    GROUP_LEVELLING,
    GROUP_SETTINGS,
    GROUP_STATUS,
    QUICK_BUTTONS,
    QuickButton,
    QuickGroup,
    quick_buttons_for_family,
    quick_buttons_for_kind,
)
from ampi.extensions.terminal.safety import Caps, classify

STATES = ("printing", "paused", "idle", "halted", "stopped", "offline")
GROUPS = (GROUP_STATUS, GROUP_SETTINGS, GROUP_LEVELLING, GROUP_FANS)
# Per final ADR + Q1: refused while printing/paused, never warn-level buttons.
NEVER_BUTTONS = ("M99", "M20", "G4", "M116")


def _all_buttons():
    for family, groups in QUICK_BUTTONS.items():
        for group in groups:
            for button in group.buttons:
                yield family, group, button


def test_catalogue_covers_the_three_families_in_group_order():
    assert set(QUICK_BUTTONS) == {"marlin", "klipper", "reprap"}
    for groups in QUICK_BUTTONS.values():
        assert tuple(group.label_key for group in groups) == GROUPS
        assert all(group.buttons for group in groups)


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("family,group,button", list(_all_buttons()),
                         ids=[f"{f}:{b.command}" for f, _g, b in _all_buttons()])
def test_every_button_classifies_to_its_declared_klass(family, group, button, state):
    verdict = classify(button.command, family, state, Caps())
    assert verdict.klass == button.klass


def test_every_label_key_is_a_plain_string_constant():
    group_keys = [group.label_key for _f, group, _b in _all_buttons()]
    assert all(type(key) is str and key for key in group_keys)
    keys = [button.label_key for _f, _g, button in _all_buttons()]
    assert all(type(key) is str and key for key in keys)
    # No f-string/format-built keys: every key is a dotted lowercase constant.
    assert all(key == key.lower() and "{" not in key and "}" not in key for key in keys)


def test_label_keys_are_unique_within_a_family():
    for family, groups in QUICK_BUTTONS.items():
        keys = [button.label_key for group in groups for button in group.buttons]
        assert len(keys) == len(set(keys)), family


def test_label_keys_are_namespaced_keys_not_yet_in_any_catalog():
    # Step 2 adds no catalogue entries (F1): keys are plain data until
    # step 13/15, so none of them may already live in a locale catalog.
    root = Path(ampi.__file__).parent
    for catalog in (root / "locales" / "de.json", root / "web" / "i18n" / "de.json"):
        text = catalog.read_text(encoding="utf-8")
        for _family, group, button in _all_buttons():
            assert group.label_key not in text
            assert button.label_key not in text


def test_m99_m20_g4_m116_are_never_quick_buttons():
    commands = [button.command for _f, _g, button in _all_buttons()]
    for command in commands:
        token = command.split()[0].upper()
        assert token not in NEVER_BUTTONS
    # And per Q1 the classifier refuses them while printing/paused, in every family.
    for family in QUICK_BUTTONS:
        for command in NEVER_BUTTONS:
            for state in ("printing", "paused"):
                verdict = classify(command, family, state, Caps())
                assert verdict.level == "refuse", (family, command, state, verdict)


def test_stop_and_restart_commands_are_not_quick_buttons():
    offenders = [button.command for _f, _g, button in _all_buttons()
                 if button.command.split()[0].upper()
                 in ("M112", "M997", "M999", "EMERGENCY_STOP", "FIRMWARE_RESTART", "RESTART")]
    assert offenders == []


def test_descriptor_shape_matches_spec_ui_4_1():
    for _family, _group, button in _all_buttons():
        data = button.to_dict()
        assert set(data) == {"labelKey", "command", "class", "needs_param"}
        assert data["labelKey"] == button.label_key
        assert data["command"] == button.command
        assert data["class"] == button.klass
        assert data["needs_param"] is button.needs_param
    for group in QUICK_BUTTONS["marlin"]:
        data = group.to_dict()
        assert set(data) == {"labelKey", "buttons"}
        assert all(set(item) == {"labelKey", "command", "class", "needs_param"}
                   for item in data["buttons"])


def test_buttons_are_immutable_pure_data():
    button = QuickButton("terminal.quick.x", "M105", "read")
    with pytest.raises(FrozenInstanceError):
        button.command = "M500"  # frozen dataclass: catalogue cannot drift at runtime
    assert isinstance(QUICK_BUTTONS["marlin"][0], QuickGroup)


def test_lookup_by_family_and_kind():
    assert quick_buttons_for_family("marlin") is QUICK_BUTTONS["marlin"]
    assert quick_buttons_for_family(" Marlin ") is QUICK_BUTTONS["marlin"]
    assert quick_buttons_for_family("unknown") == ()
    assert quick_buttons_for_family("") == ()
    assert quick_buttons_for_kind("moonraker") is QUICK_BUTTONS["klipper"]
    assert quick_buttons_for_kind("rrf") is QUICK_BUTTONS["reprap"]
    assert quick_buttons_for_kind("bambu") == ()


def test_marlin_bare_m20_class_stays_sd_file_in_the_classifier():
    # Documents why M20 cannot be a plain read button (Q1): bare M20 is a
    # read only while idle; the catalogue therefore omits it entirely.
    assert classify("M20", "marlin", "idle", Caps()).klass == "read"
    verdict = classify("M20", "marlin", "printing", Caps())
    assert (verdict.level, verdict.klass) == ("refuse", "sd_file")
