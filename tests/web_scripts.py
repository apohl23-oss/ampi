"""Shared helper for the browser scripts of ampi/web/ (step 0 of the app.js split).

The page loads classic scripts in the order their <script> tags appear in
ampi/web/index.html; that document order is the authoritative load order, not
glob order. Inline blocks are scripts too: they run between the external ones.
"""

import re
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "ampi" / "web"
_SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.S | re.I)
_SRC = re.compile(r"""\bsrc\s*=\s*["']/static/([^"']+)["']""")


def browser_scripts():
    """(name, path or None, source) for every script of index.html, in load order.

    External scripts are named by their path relative to ampi/web/ (e.g.
    "app.js") and carry that path; inline blocks are named "index.html#inline1",
    "index.html#inline2", ... in document order and carry None as path.
    """
    page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    scripts = []
    inline = 0
    for attrs, body in _SCRIPT.findall(page):
        src = _SRC.search(attrs)
        if src:
            rel = src.group(1)
            path = WEB_DIR / rel
            scripts.append((rel, path, path.read_text(encoding="utf-8")))
        else:
            inline += 1
            scripts.append((f"index.html#inline{inline}", None, body))
    return scripts


def browser_script_paths():
    """Paths of the external browser scripts of index.html, in load order."""
    return [path for _name, path, _source in browser_scripts() if path is not None]


def browser_js():
    """All browser scripts concatenated in load order, separated so a file never glues to the next."""
    return "\n;\n".join(source for _name, _path, source in browser_scripts())
