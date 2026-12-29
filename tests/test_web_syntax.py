"""The browser scripts must parse: no Python test runs them, so a missing bracket would otherwise only show in the
browser, as a blank page."""

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.web_scripts import WEB_DIR, browser_js, browser_script_paths

WEB = WEB_DIR
SITE = Path(__file__).resolve().parent.parent / "website"
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
@pytest.mark.parametrize("script", sorted(p.relative_to(WEB).as_posix() for p in WEB.rglob("*.js")))
def test_the_browser_script_parses(script):
    result = subprocess.run([NODE, "--check", str(WEB / script)], capture_output=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_the_concatenation_of_the_page_scripts_parses(tmp_path):
    """One file with all of index.html's scripts in load order: a top-level name declared in two
    scripts is a SyntaxError here (node --check per file cannot see it). The load smoke test
    (tests/test_js_load.py) catches the same thing at run time."""
    joined = tmp_path / "all-scripts.js"
    joined.write_text(browser_js(), encoding="utf-8")
    result = subprocess.run([NODE, "--check", str(joined)], capture_output=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr


def test_every_browser_script_is_loaded_by_the_page():
    # sw.js is the service worker (registered by the server), not a page script
    assert set(browser_script_paths()) == set(WEB.rglob("*.js")) - {WEB / "sw.js"}


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
@pytest.mark.parametrize("script", sorted(p.name for p in SITE.glob("*.js")))
def test_the_project_site_script_parses(script):
    result = subprocess.run([NODE, "--check", str(SITE / script)], capture_output=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr
