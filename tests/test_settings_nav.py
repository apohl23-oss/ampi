"""Settings table of contents and search (part nav): read from the source, no browser needed."""

import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "ampi" / "web"
from tests.web_scripts import browser_js


def js() -> str:
    return browser_js()


def settings_sections() -> list[str]:
    block = re.search(r"const SETTINGS_SECTIONS = \[(.*?)\];", js(), re.S)
    assert block, "SETTINGS_SECTIONS is missing"
    return re.findall(r'id: "([a-z]+)"', block.group(1))


def test_eight_sections_in_order():
    # the setup assistant first: whoever looks for help in the settings finds it at the top
    assert settings_sections() == ["setup", "printers", "announce", "monitoring", "ai", "materials", "system",
                                   "appearance"]


def test_every_fieldset_is_in_a_section():
    src = js()
    body = src[src.index("function settingsSections("):]
    body = body[:body.index("\n}\n")]
    fieldsets = set(re.findall(r"const (\w+) = (?:S\.plugins \? )?h\(\"fieldset\"", src))
    assert {"wizard", "printers", "announce", "tts", "rules", "vision", "ai", "stt", "materials", "costs",
            "webhooks", "updates", "server", "blocks", "look"} <= fieldsets
    for name in fieldsets:
        assert re.search(rf"\b{name}\b", body), f"fieldset {name} is in no section"


def test_advanced_holds_server_and_blocks_and_opens_without_a_token():
    src = js()
    adv = re.search(r'h\("details", \{ class: "advanced", open: (.*?)\},\n', src).group(1)
    assert "token" in adv and "pluginProblem()" in adv
    assert re.search(r'"advanced".*?server, blocks\)', src, re.S)
    assert re.search(r'token = !!.+getPath\(c, "server\.access_token"\)', src)


def test_layout_and_sticky_nav():
    page = (WEB / "index.html").read_text(encoding="utf-8")
    assert '<div class="settings-layout"><nav id="settings-nav"></nav>' in page
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert "#settings-nav" in css and "min-width: 1080px" in css and "scroll-margin-top" in css
    assert ".search-hide { display: none !important; }" in css


def test_no_rerender_from_navigation():
    src = js()
    body = src[src.index("function settingsScrollTo("):]
    body = body[:body.index("function observeSettingsSections(")]
    assert "renderSettings(" not in body and "switchTab(" not in body


def test_german_entries_present():
    import json
    catalog = json.loads((WEB / "i18n" / "de.json").read_text(encoding="utf-8"))
    for key in ("Setup", "Setup assistant", "Printers", "Announcements & voice", "Monitoring & camera", "AI & speech input", "Materials & costs",
                "Notifications & system", "Appearance & language", "Advanced", "Search settings", "Matches: {n}",
                "No setting found", "Access token set", "No access token", "Settings sections"):
        assert key in catalog, key


def test_sections_get_the_fieldsets_handed_over():
    """settingsSections() lives outside renderSettings(): the fieldsets are locals there and must be passed in,
    or the settings page stays empty with a ReferenceError."""
    src = js()
    head = re.search(r"function settingsSections\(c, sets\) \{\s*(?://[^\n]*\n\s*)*const \{ ([^}]*) \} = sets;", src)
    assert head, "settingsSections must take the fieldsets as its second parameter"
    names = {n.strip() for n in head.group(1).split(",")}
    call = re.search(r"settingsSections\(c, \{ ([^}]*) \}\)", src)
    assert call, "renderSettings must hand the fieldsets over"
    assert names == {n.strip() for n in call.group(1).split(",")}
    assert {"printers", "announce", "tts", "rules", "vision", "ai", "stt", "materials", "costs", "webhooks",
            "updates", "server", "blocks", "look"} <= names
