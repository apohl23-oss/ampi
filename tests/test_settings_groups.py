"""Announcement event switches (settings page, Part simple): every event of EVENT_LABELS is in exactly one group of
EVENT_GROUPS, or goes into the "Other" group, which is what the settings form builds."""

import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "ampi" / "web" / "app.js"


def _table(name: str, close: str = r"\};") -> str:
    js = APP.read_text(encoding="utf-8")
    m = re.search(rf"^const {name} = (.*?)^{close}\n", js, re.S | re.M)
    assert m, f"const {name} not found in app.js"
    return m.group(1)


def event_labels() -> list[str]:
    # several entries per line: key: "text", key: "text", …
    return re.findall(r'(\w+): "(?:[^"\\]|\\.)*"', _table("EVENT_LABELS"))


def event_groups() -> list[tuple[str, list[str]]]:
    groups = []
    for label, body in re.findall(r'\{ label: "((?:[^"\\]|\\.)*)", events: \[(.*?)\] \}', _table("EVENT_GROUPS", r"\];"), re.S):
        groups.append((label, re.findall(r'"(\w+)"', body)))
    return groups


def test_groups_are_found():
    assert event_labels(), "EVENT_LABELS has no keys"
    assert event_groups(), "EVENT_GROUPS has no groups"
    assert event_groups()[-1][0] == "Other", "the last group must be Other (it takes the unlisted keys)"


def test_no_key_in_two_groups():
    seen: dict[str, str] = {}
    for label, keys in event_groups():
        for key in keys:
            assert key not in seen, f"{key} is in the groups {seen[key]} and {label}"
            seen[key] = label


def test_every_event_is_grouped_or_in_other():
    labels = event_labels()
    listed = {key for _, keys in event_groups() for key in keys}
    unknown = listed - set(labels)
    assert not unknown, f"EVENT_GROUPS names events that EVENT_LABELS does not have: {sorted(unknown)}"
    unlisted = [key for key in labels if key not in listed]
    assert not unlisted or event_groups()[-1][0] == "Other", f"not in any group: {unlisted}"


def test_every_switch_is_a_normal_field():
    js = APP.read_text(encoding="utf-8")
    m = re.search(r"function eventSwitches\(\).*?\n\}\n", js, re.S)
    assert m, "eventSwitches() not found in app.js"
    body = m.group(0)
    assert "field(t(EVENT_LABELS[k]), `announce.events.${k}`, \"bool\")" in body
    assert "dispatchEvent(new Event(\"input\"" in body and "dispatchEvent(new Event(\"change\"" in body
