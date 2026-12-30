"""Script-tag net for the browser scripts (step 0, browser part 2; D6/D7).

The golden load trace (tests/data/js_load_trace.json) holds the recorded effects only,
not the list of scripts (D7): adding a script file must not need a golden edit. This
module asserts instead, directly from ampi/web/index.html:

* every local script tag appears exactly once (no duplicate src);
* every .js file under ampi/web/ except the service worker sw.js is referenced;
* the tags keep their document order (the order browser_scripts() returns is the
  order the tags stand in index.html -- a reordered tag changes load order);
* every browser script file starts with the `"use strict";` prologue of app.js
  (first line, then one blank line; D6).
"""

import re
from collections import Counter

from tests.web_scripts import WEB_DIR, browser_scripts

WEB = WEB_DIR
_TAG = re.compile(r"<script\b(?P<attrs>[^>]*)>", re.I)
_SRC = re.compile(r"""\bsrc\s*=\s*["']([^"']+)["']""")
_STRICT = '"use strict";\n\n'


def _local_script_tags():
    """(src, position) for each <script> tag of index.html, in document order."""
    page = (WEB / "index.html").read_text(encoding="utf-8")
    out = []
    for m in _TAG.finditer(page):
        src = _SRC.search(m.group("attrs"))
        out.append((src.group(1) if src else None, m.start()))
    return out


def _tag_srcs():
    return [src for src, _pos in _local_script_tags() if src is not None]


def _rel(src):
    # Path relative to ampi/web/ for a local /static/ src; anything else is kept
    # whole so the set comparisons below fail with it visible instead of mangled.
    return src[len("/static/"):] if src.startswith("/static/") else src


def test_every_local_script_tag_appears_exactly_once():
    srcs = _tag_srcs()
    assert srcs, "index.html loads no external script at all"
    for src in srcs:
        assert src.startswith("/static/"), f"non-local script src: {src!r}"
    dupes = [src for src, n in Counter(srcs).items() if n != 1]
    assert not dupes, f"script tag(s) present more than once: {dupes}"


def test_every_browser_js_file_except_sw_is_referenced():
    referenced = {_rel(src) for src in _tag_srcs()}
    on_disk = {p.relative_to(WEB).as_posix() for p in WEB.rglob("*.js")} - {"sw.js"}
    assert referenced == on_disk, (
        f"referenced but not on disk: {sorted(referenced - on_disk)}; "
        f"on disk but not referenced: {sorted(on_disk - referenced)}")


def test_script_tags_keep_document_order():
    tags = _local_script_tags()
    positions = [pos for _src, pos in tags]
    assert positions == sorted(positions), "script tag positions are not increasing"
    external = [_rel(src) for src, _pos in tags if src is not None]
    loaded = [name for name, path, _src_text in browser_scripts() if path is not None]
    assert loaded == external, "browser_scripts() order differs from the tag order in index.html"


def test_every_extension_web_script_wraps_its_code_in_one_iife():
    # An extension switched off and on again without a page reload loads its scripts a second time;
    # a top-level const/let/class would throw "already declared" then. So every script of a built-in
    # extension (ampi/extensions/*/web/*.js) is "use strict"; + blank line + one IIFE: (() => { ... })();
    files = sorted((WEB.parent / "extensions").glob("*/web/*.js"))
    for path in files:
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        assert text.startswith(_STRICT), f"{path.relative_to(WEB.parent.parent).as_posix()}: missing prologue"
        body = text[len(_STRICT):].strip()
        assert body.startswith("(() => {") and body.endswith("})();"), (
            f"{path.relative_to(WEB.parent.parent).as_posix()}: wrap the whole file in one "
            "IIFE after the '\"use strict\";' prologue: (() => { ... })();")


def test_every_browser_script_starts_with_use_strict():
    files = sorted(p for p in WEB.rglob("*.js") if p.name != "sw.js")
    # Built-in extensions (ADR 0011): their web/ scripts are page scripts too, loaded later by extensions.js
    ext_files = sorted((WEB.parent / "extensions").glob("*/web/*.js"))
    assert files, "no browser script files found"
    for path in files + ext_files:
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        where = path.relative_to(WEB.parent.parent)
        assert text.startswith(_STRICT), (
            f"{where.as_posix()}: first line must be '\"use strict\";' "
            "followed by one blank line, like app.js (D6)")
