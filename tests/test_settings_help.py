"""The “?” help of the settings fields: SETTINGS_HELP (app.js) covers every path of TOOLTIPS.json, and the German
catalogue has a translation for every help text."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "ampi" / "web"
ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def settings_help() -> dict[str, str]:
    js = (WEB / "app.js").read_text(encoding="utf-8")
    block = re.search(r"const SETTINGS_HELP = \{(.*?)\n\};", js, re.S)
    assert block, "SETTINGS_HELP not found in app.js"
    entries = re.findall(r'^\s*"([^"]+)": "((?:[^"\\]|\\.)*)",\s*$', block.group(1), re.M)
    return {k: json.loads(f'"{v}"') for k, v in entries}


def test_help_keys_are_unique():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    block = re.search(r"const SETTINGS_HELP = \{(.*?)\n\};", js, re.S).group(1)
    keys = re.findall(r'^\s*"([^"]+)":', block, re.M)
    assert len(keys) == len(set(keys)), "a help path appears twice in SETTINGS_HELP"


def test_help_paths_use_lists_for_numbers():
    for key in settings_help():
        assert not re.search(r"(^|\.)\d+\.", key + "."), f"numeric segment in help path {key}"


def test_every_text_is_short_and_plain():
    for key, text in settings_help().items():
        assert '"' not in text, f'help text of {key} contains a double quote'
        assert len(text) <= 220, f"help text of {key} is longer than 220 characters"


def test_german_help_exists():
    catalog = json.loads((WEB / "i18n" / "de.json").read_text(encoding="utf-8"))
    missing = [k for k, text in settings_help().items() if text not in catalog]
    assert not missing, f"no German help text for: {missing}"
    for text in settings_help().values():
        assert '"' not in catalog[text], f'German help text uses a double quote: {catalog[text]}'


def test_tooltips_json_covered_when_present():
    tips = ROOT / "TOOLTIPS.json"
    if not tips.exists():          # the analysis file is not part of the repository
        return
    paths = set(json.loads(tips.read_text(encoding="utf-8")))
    assert set(settings_help()) == paths


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_help_is_found_for_list_rows():
    """A row of a list (printers.0.host, ai.providers.2.model) finds the key printers[].host of SETTINGS_HELP."""
    js = (WEB / "app.js").read_text(encoding="utf-8")
    table = re.search(r"const SETTINGS_HELP = \{.*?\n\};", js, re.S).group(0)
    lookup = re.search(r"function helpFor\(path\) \{.*?\n\}", js, re.S).group(0)
    paths = ["printers.0.host", "printers.12.camera_url", "ai.providers.1.model", "costs.printers[].power_w"]
    script = f"const t = (s) => s;\n{table}\n{lookup}\nconsole.log(JSON.stringify({json.dumps(paths)}.map(helpFor)));"
    out = subprocess.run([NODE], input=script, capture_output=True, text=True, encoding="utf-8", check=True)
    helps = settings_help()
    assert json.loads(out.stdout) == [helps["printers[].host"], helps["printers[].camera_url"],
                                      helps["ai.providers[].model"], helps["costs.printers[].power_w"]]


def test_help_is_translated():
    """The help texts are kept in English like every source text: helpFor() hands them out through t()."""
    js = (WEB / "app.js").read_text(encoding="utf-8")
    lookup = re.search(r"function helpFor\(path\) \{.*?\n\}", js, re.S).group(0)
    assert "return t(SETTINGS_HELP[key])" in lookup
