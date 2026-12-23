"""The DOM writes null, undefined and false as text: `box.replaceChildren(ok ? h("p") : null)` shows the word “null”
when `ok` is false. h() leaves such children out, and so does fill() in app.js; a direct replaceChildren(), append(),
prepend(), before(), after() or replaceWith() must not get one. No Python test runs the browser scripts, so this
reads them: an argument of such a call that can be null at its top level (`a ? b : null`, `a && b`, a bare null) is
reported with its line."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = sorted([*(ROOT / "ampi" / "web").glob("*.js"), *(ROOT / "website").glob("*.js")])
CALL = re.compile(r"\.(replaceChildren|append|prepend|before|after|replaceWith)\(")
OPEN, CLOSE = "([{", ")]}"


def _skip_string(src: str, i: int) -> int:
    """From the opening quote at i to just past its closing quote; a template literal's ${…} may hold strings."""
    quote, i = src[i], i + 1
    while i < len(src):
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == quote:
            return i + 1
        if quote == "`" and src.startswith("${", i):
            i = _skip_block(src, i + 1)
            continue
        i += 1
    return i


def _skip_block(src: str, i: int) -> int:
    """From an opening bracket at i to just past the bracket that closes it."""
    depth = 0
    while i < len(src):
        c = src[i]
        if c in "'\"`":
            i = _skip_string(src, i)
            continue
        if src.startswith("//", i):
            i = src.find("\n", i)
            i = len(src) if i < 0 else i
            continue
        if src.startswith("/*", i):
            i = src.find("*/", i) + 2
            continue
        if c in OPEN:
            depth += 1
        elif c in CLOSE:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return i


def _arguments(src: str, start: int) -> list[str]:
    """The top-level arguments of the call whose “(” is at start, each with strings and nested brackets left out."""
    end = _skip_block(src, start) - 1
    args, cur, i = [], "", start + 1
    while i < end:
        c = src[i]
        if c in "'\"`":
            i, cur = _skip_string(src, i), cur + '""'
        elif src.startswith("//", i) or src.startswith("/*", i):
            i = src.find("\n" if src[i + 1] == "/" else "*/", i) + (1 if src[i + 1] == "/" else 2)
        elif c in OPEN:
            i, cur = _skip_block(src, i), cur + c + CLOSE[OPEN.index(c)]
        elif c == ",":
            args.append(cur.strip())
            cur, i = "", i + 1
        else:
            cur, i = cur + c, i + 1
    if cur.strip():
        args.append(cur.strip())
    return args


NULLISH = re.compile(r"^(?:null|undefined|false)$|[?:]\s*(?:null|undefined|false)\s*(?::|$)|&&")


def offenders(src: str) -> list[tuple[int, str]]:
    found = []
    for m in CALL.finditer(src):
        for arg in _arguments(src, m.end() - 1):
            if NULLISH.search(arg):
                found.append((src.count("\n", 0, m.start()) + 1, f"{m.group(1)}(… {arg} …)"))
    return found


def test_the_reader_finds_a_child_that_can_be_null():
    sample = ('box.replaceChildren(a ? h("p", {}, "x, y") : null, b && h("i"), `${c ? ")" : null}`, '
              'd ? null : h("b"));')
    assert [what for _, what in offenders(sample)] == ["replaceChildren(… a ? h() : null …)", "replaceChildren(… b && h() …)",
                                                       "replaceChildren(… d ? null : h() …)"]


def test_the_reader_leaves_alone_what_h_and_fill_filter():
    sample = ('fill(box, a ? h("p") : null);\n'
              'box.replaceChildren(h("p", {}, a ? "b" : null), ...list.map((x) => x || null));\n'
              'form.append("file", blob); // a ? b : null\n')
    assert offenders(sample) == []


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_no_child_of_a_dom_call_can_be_null(script):
    found = offenders(script.read_text(encoding="utf-8"))
    assert not found, ("the DOM would show “null” or “false” as text – build these with h() or fill(el, …): "
                       + "; ".join(f"{script.name}:{line} {what}" for line, what in found))
