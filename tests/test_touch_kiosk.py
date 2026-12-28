"""Touch & kiosk (phase 9, parts A-C): the built-in on-screen keyboard, low screens, and the server's default design."""

import asyncio
import json
import re
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from ampi.config import THEME_NAMES, Config
from ampi.hub import Hub
from ampi.web import create_app

ROOT = Path(__file__).resolve().parent.parent
APP_JS = (ROOT / "ampi" / "web" / "app.js").read_text(encoding="utf-8")
STYLE = (ROOT / "ampi" / "web" / "style.css").read_text(encoding="utf-8")
INDEX = (ROOT / "ampi" / "web" / "index.html").read_text(encoding="utf-8")


def _osk_block(text):
    start = text.index("On-screen keyboard (kiosk screens")
    end = text.index("/* ---------- Sign-in", start) if "Sign-in" in text[start:start + 20000] else len(text)
    return text[start:end] if end > start else text[start:start + 20000]


def _css_section():
    start = STYLE.index("On-screen keyboard (kiosk)")
    end = STYLE.index("Low screens (480px high kiosk)")
    return STYLE[start:end]


def _low_height_block():
    start = STYLE.index("@media (max-height: 520px)")
    depth = 0
    for i in range(start, len(STYLE)):
        if STYLE[i] == "{":
            depth += 1
        elif STYLE[i] == "}":
            depth -= 1
            if depth == 0:
                return STYLE[start:i + 1]
    raise AssertionError("unbalanced media block")


# --- Part A: on-screen keyboard ---------------------------------------------------------

def test_osk_tables_german_has_real_umlauts_and_eszett():
    for char in ('"ä"', '"ö"', '"ü"', '"ß"'):
        assert char in APP_JS
    m = re.search(r"OSK_LETTERS_EN = \[(.*?)\];", APP_JS, re.S)
    assert m and '"q", "w", "e", "r", "t", "y"' in m.group(1)


def test_osk_tables_use_german_qwertz_and_english_qwerty_order():
    de = re.search(r"OSK_LETTERS_DE = \[(.*?)\];", APP_JS, re.S).group(1)
    rows = re.findall(r"\[(.*?)\]", de)
    assert rows[0] == '"1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "ß"'
    assert rows[1] == '"q", "w", "e", "r", "t", "z", "u", "i", "o", "p", "ü"'
    assert rows[2] == '"a", "s", "d", "f", "g", "h", "j", "k", "l", "ö", "ä"'
    assert rows[3] == '"shift", "y", "x", "c", "v", "b", "n", "m", "back"'
    en = re.search(r"OSK_LETTERS_EN = \[(.*?)\];", APP_JS, re.S).group(1)
    en_rows = re.findall(r"\[(.*?)\]", en)
    assert en_rows[0] == '"1", "2", "3", "4", "5", "6", "7", "8", "9", "0"'
    assert en_rows[1] == '"q", "w", "e", "r", "t", "y", "u", "i", "o", "p"'
    assert en_rows[2] == '"a", "s", "d", "f", "g", "h", "j", "k", "l"'
    assert en_rows[3] == '"shift", "z", "x", "c", "v", "b", "n", "m", "back"'
    for umlaut in ('"ä"', '"ö"', '"ü"', '"ß"'):
        assert umlaut not in en


def test_osk_inserts_with_execcommand_and_setrangetext_fallback():
    assert 'execCommand("insertText"' in APP_JS
    assert "setRangeText(" in APP_JS
    assert 'new InputEvent("input"' in APP_JS


def test_osk_enter_submits_form_else_newline_else_keydown():
    assert "requestSubmit()" in APP_JS
    assert 'oskInsert("\\n")' in APP_JS
    assert 'new KeyboardEvent("keydown"' in APP_JS and '"Enter"' in APP_JS


def test_osk_enter_newline_only_in_textarea_contenteditable_gets_keydown():
    enter = APP_JS[APP_JS.index("function oskEnter"):APP_JS.index("function oskKeyButton")]
    assert 'field.tagName === "TEXTAREA") oskInsert' in enter
    assert "isContentEditable) oskInsert" not in enter
    assert enter.index('new KeyboardEvent("keydown"') > enter.index('field.tagName === "TEXTAREA"')


def test_osk_enter_closes_the_keyboard_only_after_a_valid_submit():
    # On a 480px screen the answer needs the room; an invalid form keeps the keyboard for the correction
    enter = APP_JS[APP_JS.index("function oskEnter"):APP_JS.index("function oskKeyButton")]
    assert "const valid = field.form.checkValidity();" in enter
    assert enter.index("checkValidity()") < enter.index("requestSubmit()") < enter.index("if (valid) oskCloseAfterTap();")


def test_osk_closes_only_after_the_click_of_the_tap():
    # Hiding the keyboard on pointerdown moved the page under the finger: the tap's click landed on
    # "Start a new conversation" (Enter) or missed "Send" (focus change). Close on that click, or after a timer.
    fn = APP_JS[APP_JS.index("function oskCloseAfterTap"):APP_JS.index("function oskClose()")]
    assert 'document.addEventListener("click", close, true);' in fn and "setTimeout(close," in fn
    assert 'document.removeEventListener("click", close, true)' in fn
    block = APP_JS[APP_JS.index("function installOsk"):]
    assert '!oskIsEditable(e.target)) oskCloseAfterTap();' in block
    assert 'action === "close") oskCloseAfterTap();' in block
    opener = APP_JS[APP_JS.index("function oskOpen"):APP_JS.index("function oskCloseAfterTap")]
    assert "oskCancelClose();" in opener          # tapping the next field keeps the keyboard


def test_osk_opens_on_a_tap_and_focus_alone_only_moves_an_open_keyboard():
    # The login dialog focuses the token field by itself; a keyboard opened by that focus covered the
    # "sign in from another device" button, the one way in for a screen without a keyboard (found at 800x480)
    block = APP_JS[APP_JS.index("function installOsk"):]
    focus = block[block.index('addEventListener("focusin"'):block.index('addEventListener("pointerdown"')]
    assert "oskIsEditable(e.target) && OSK.field) oskOpen(e.target)" in focus
    tap = block[block.index('addEventListener("pointerdown"'):]
    assert "oskIsEditable(e.target)) oskOpen(e.target)" in tap[:200]


def test_osk_keys_use_pointerdown_and_preventdefault():
    block = APP_JS[APP_JS.index("function installOsk"):]
    assert "pointerdown" in block and "preventDefault()" in block
    assert "setInterval" in APP_JS and "400" in APP_JS


def test_osk_never_enabled_by_touch_detection():
    block = APP_JS[APP_JS.index("On-screen keyboard (kiosk screens"):APP_JS.index("/* ---------- Sign-in")]
    assert "ontouchstart" not in block and "maxTouchPoints" not in block
    assert "ampi-kiosk" in block


def test_osk_css_uses_only_theme_variables_and_height_var():
    assert "--osk-height: 190px" in STYLE
    section = _css_section()
    used = set(re.findall(r"var\((--[a-z0-9-]+)\)", section))
    allowed = {"--panel", "--line", "--btn-bg", "--input-bg", "--accent", "--accent-ink", "--muted", "--font-body", "--osk-height"}
    assert used - allowed == set()
    assert "html.osk-open" in section and "var(--osk-height)" in section
    # Keys must not force the box taller than its height: no min-height beyond the flex row.
    assert "min-height: 44px" not in section
    assert ".osk-key { flex: 1; min-height: 0;" in section
    assert ".osk-row { display: flex; gap: 6px; flex: 1; min-height: 0; }" in section


def test_osk_height_arithmetic_gives_every_row_at_least_30px_at_low_height():
    # 192px box - 12px padding - 1px border - 4x4px row gaps = 161px for five rows.
    assert (192 - 12 - 1 - 16) / 5 >= 30
    assert "--osk-height: 192px" in _low_height_block()


def test_osk_element_and_url_switch_exist():
    assert 'id="osk"' in INDEX and 'class="osk"' in INDEX
    assert "oskFromUrl" in APP_JS and "?kiosk" not in APP_JS
    assert '"kiosk"' in APP_JS


def test_osk_aria_label_is_translated():
    assert 'data-i18n-aria-label="On-screen keyboard"' in INDEX
    de = json.loads((ROOT / "ampi" / "web" / "i18n" / "de.json").read_text(encoding="utf-8"))
    assert de["On-screen keyboard"] == "Bildschirmtastatur"


def test_osk_opens_for_fields_inside_a_dialog():
    # The setup wizard lives in a <dialog>: oskOpen moves the keyboard into the open dialog.
    assert 'dialog.append(box)' in APP_JS
    assert 'querySelector("dialog[open]")' in APP_JS


# --- Part B: low screens ----------------------------------------------------------------

def test_low_height_media_query_compacts_header_but_not_estop():
    block = _low_height_block()
    assert ".estop" in block and "flex: none" in block
    m = re.search(r"\.estop\s*\{[^}]*padding:\s*(\d+)px", block)
    assert m and int(m.group(1)) >= 9
    assert ".theme-pick select" in block and "max-width" in block
    assert "--osk-height: 192px" in block
    # No wrapped tab labels and no icon over a two-line label at low height.
    assert "white-space: nowrap" in block and ".tabs .tab-icon { display: none; }" in block
    assert "flex-wrap: nowrap" in block
    # The longest German theme name ("Touchscreen Limette") must fit the select.
    m2 = re.search(r"\.theme-pick select \{[^}]*max-width:\s*(\d+)px", block)
    assert m2 and int(m2.group(1)) >= 170


def test_chat_form_sticky_above_osk_at_low_height():
    block = _low_height_block()
    # The chat column shortens by the keyboard height instead of sticky-lifting the form
    # and tools over the log: form and tools stay in flow, reachable and overlap-free.
    assert ".chat-form" in block and "position: static" in block
    assert "position: sticky" not in block
    assert "html.osk-open .chat-form" in block and "var(--osk-height)" in block
    assert "html.osk-open #tab-assistant .chat" in block
    assert "- var(--osk-height)" in block
    assert "overflow-y: auto" in block
    assert "html.osk-open .chat-drawer" in STYLE
    assert "html.osk-open .chat-fab" in STYLE


def test_chat_suggestions_give_way_to_osk_at_low_height():
    # Measured at 800x480 with an empty chat: the suggestions (146px) pushed the input from
    # above the keyboard (bottom 204px) to 299-347px, under the keyboard that starts at 288px.
    block = _low_height_block()
    assert "html.osk-open .chat-suggest { display: none; }" in block


# --- Part C: default design from the server --------------------------------------------

def test_web_theme_defaults_empty_and_normalizes(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"web": {"theme": "bogus"}}), encoding="utf-8")
    assert Config(path).data["web"]["theme"] == ""
    path.write_text(json.dumps({"web": {"theme": "lime"}}), encoding="utf-8")
    assert Config(path).data["web"]["theme"] == "lime"
    path.write_text(json.dumps({}), encoding="utf-8")
    assert Config(path).data["web"]["theme"] == ""


def _run_client(coro_fn):
    return asyncio.run(coro_fn())


def test_index_carries_server_default_theme(tmp_path):
    async def go():
        hub = Hub(tmp_path)
        hub.config.data["web"]["theme"] = "lime"
        client = TestClient(TestServer(create_app(hub)))
        await client.start_server()
        try:
            resp = await client.get("/")
            body = await resp.text()
            assert resp.status == 200
            assert 'data-theme-default="lime"' in body
        finally:
            await client.close()
    _run_client(go)


def test_index_never_injects_an_unknown_theme(tmp_path):
    async def go():
        hub = Hub(tmp_path)
        hub.config.data["web"]["theme"] = 'x" onload="y'
        client = TestClient(TestServer(create_app(hub)))
        await client.start_server()
        try:
            body = await (await client.get("/")).text()
            assert "onload" not in body
            assert 'x" onload="y' not in body
            assert 'data-theme-default=""' in body
        finally:
            await client.close()
    _run_client(go)


def test_theme_names_agree_in_config_page_and_inline_script():
    m = re.search(r"const THEMES = \[(.*?)\];", APP_JS, re.S)
    js_names = re.findall(r'\["([a-z]+)",', m.group(1))
    m2 = re.search(r"const known = \[(.*?)\]", INDEX, re.S)
    inline_names = re.findall(r'"([a-z]+)"', m2.group(1))
    assert set(THEME_NAMES) == set(js_names) == set(inline_names)
    assert len(THEME_NAMES) == 9


def test_theme_precedence_static():
    current = APP_JS[APP_JS.index("function currentTheme"):APP_JS.index("function applyTheme")]
    assert current.index("ampi-theme") < current.index("dataset.themeDefault")
    assert "applyTheme(currentTheme(), false)" in APP_JS
    assert 'get("theme")' in INDEX
    assert "function applyTheme(name, persist = true)" in APP_JS
    assert '"web.theme"' in APP_JS or "'web.theme'" in APP_JS or '"web.theme"' in APP_JS
    assert "web.theme" in APP_JS


def test_inline_theme_script_guards_only_storage_access():
    script = INDEX[INDEX.index("Set the design before the first paint"):INDEX.index('<link rel="stylesheet"')]
    # Storage reads/writes are each guarded; the precedence and the assignment are not
    # inside a catch-all, so a blocked localStorage cannot skip the theme choice.
    assert script.count("try { saved = localStorage.getItem") == 1
    assert "else if (known.includes(saved)) name = saved;" in script
    assert "else if (known.includes(serverDefault)) name = serverDefault;" in script
    assert script.rindex("document.documentElement.dataset.theme = name;") > script.index("let saved")
    assert "} catch (e) {}\n    document" not in script.replace("\r\n", "\n")
