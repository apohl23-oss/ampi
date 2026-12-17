"""The browser scripts must parse: no Python test runs them, so a missing bracket would otherwise only show in the
browser, as a blank page."""

import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "ampi" / "web"
SITE = Path(__file__).resolve().parent.parent / "website"
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
@pytest.mark.parametrize("script", sorted(p.name for p in WEB.glob("*.js")))
def test_the_browser_script_parses(script):
    result = subprocess.run([NODE, "--check", str(WEB / script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
@pytest.mark.parametrize("script", sorted(p.name for p in SITE.glob("*.js")))
def test_the_project_site_script_parses(script):
    result = subprocess.run([NODE, "--check", str(SITE / script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
