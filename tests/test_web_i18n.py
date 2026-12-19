"""Web UI translations: every string passed to t() in app.js (and every data-i18n text) has a German entry."""

import html
import json
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "ampi" / "web"


def ui_strings() -> list[str]:
    js = (WEB / "app.js").read_text(encoding="utf-8")
    page = (WEB / "index.html").read_text(encoding="utf-8")
    strings = re.findall(r'\bt\("((?:[^"\\]|\\.)*)"', js)
    # Tables whose entries are translated later via t(variable)
    for block in re.findall(r"const (?:THEMES|EVENT_LABELS|VERDICT|LEVEL|JOB_RESULTS|SPEED_MODES|KP_HELP|UPDATE_KINDS|"
                            r"COST_LABELS|COST_SOURCES|SETTINGS_SECTIONS|EVENT_GROUPS|SETTINGS_HELP) = "
                            r"(\{.*?\}|\[.*?\]);",
                            js, re.S):
        strings += [s for s in re.findall(r'"([^"]*)"', block) if s[:1].isupper()]
    strings += [html.unescape(s) for s in re.findall(r'data-i18n(?:-[a-z-]+)?="([^"]+)"', page)]
    return list(dict.fromkeys(strings))


def test_german_ui_catalog_is_complete():
    catalog = json.loads((WEB / "i18n" / "de.json").read_text(encoding="utf-8"))
    missing = [s for s in ui_strings() if s not in catalog]
    assert not missing, f"missing in ampi/web/i18n/de.json: {missing}"


def test_no_template_literals_in_t():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert not re.search(r"\bt\(`", js), "t() needs a plain string literal so the catalog check can see it"


def test_placeholders_match():
    catalog = json.loads((WEB / "i18n" / "de.json").read_text(encoding="utf-8"))
    for source, german in catalog.items():
        assert set(re.findall(r"\{(\w+)\}", source)) == set(re.findall(r"\{(\w+)\}", german)), source
