"""The Inno Setup script: localized setup texts, the setup language for AMPI, and a careful uninstaller."""

import re
from pathlib import Path

from ampi import i18n

SCRIPT = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "ampi.iss"
# Messages that Inno Setup itself defines and the script uses without defining them in [CustomMessages]
INNO_MESSAGES = {"CreateDesktopIcon", "LaunchProgram"}


def section(text: str, name: str) -> list[str]:
    """The lines of one [Section], without the header, without blank lines and without comment lines."""
    lines, inside = [], False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            inside = stripped == f"[{name}]"
        elif inside and stripped and not stripped.startswith(";"):
            lines.append(stripped)
    return lines


def _value(lines: list[str], key: str) -> str:
    prefix = f"{key}="
    values = [line[len(prefix):] for line in lines if line.startswith(prefix)]
    assert len(values) == 1, f"{key} must be set exactly once, found {values}"
    return values[0]


def _messages(text: str) -> list[str]:
    return section(text, "CustomMessages")


def test_every_custom_message_exists_in_every_setup_language():
    text = SCRIPT.read_text(encoding="utf-8")
    languages = [re.search(r'Name: "([^"]+)"', line).group(1) for line in section(text, "Languages")]
    assert languages
    used = set(re.findall(r"\{cm:([A-Za-z0-9_.]+)", text)) - INNO_MESSAGES
    assert used, "the test would not check anything"
    messages = _messages(text)
    for name in sorted(used):
        for language in languages:
            assert _value(messages, f"{language}.{name}").strip(), f"{language}.{name} is missing"


def test_tasks_have_no_fixed_english_text():
    descriptions = [line for line in section(SCRIPT.read_text(encoding="utf-8"), "Tasks") if "Description:" in line]
    assert descriptions
    for line in descriptions:
        assert "{cm:" in line, f"fixed text in [Tasks]: {line}"


def test_the_setup_language_maps_to_ampi_languages():
    text = SCRIPT.read_text(encoding="utf-8")
    messages = _messages(text)
    for language in ("english", "german"):
        assert _value(messages, f"{language}.AmpiLanguage") in i18n.SUPPORTED
    ini = [line for line in section(text, "INI") if "Filename:" in line]
    assert len(ini) == 1
    assert i18n.SETUP_FILE in ini[0] and "{cm:AmpiLanguage}" in ini[0]


def test_uninstall_stops_only_its_own_ampi():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "[UninstallRun]" not in text
    commands = [line for line in text.splitlines() if line.strip().startswith(("Filename:", "Parameters:"))]
    assert not [line for line in commands if "taskkill" in line.lower()], "uninstall must not kill every AMPI"
    code = "\n".join(section(text, "Code"))
    assert "ExpandConstant('{app}')" in code
    assert "ExecutablePath" in code
    assert "CurUninstallStepChanged" in code


def test_an_update_closes_a_running_ampi_that_has_no_window():
    """Restart Manager closes an application through its window, and ampiw.exe has none: with the default
    CloseApplications=yes a silent setup over a running AMPI aborted and rolled back (exit code 5)."""
    assert _value(section(SCRIPT.read_text(encoding="utf-8"), "Setup"), "CloseApplications") == "force"


def test_an_update_replaces_the_bundle_instead_of_copying_over_it():
    """Installing over an older AMPI must not keep files the new version no longer has (an old module, library or
    script of the web UI): the setup empties the bundle folder first, and only that folder, not {app} with the
    language file and the uninstaller."""
    text = SCRIPT.read_text(encoding="utf-8")
    assert section(text, "InstallDelete") == ['Type: filesandordirs; Name: "{app}\\_internal"']
    assert text.index("[InstallDelete]") < text.index("[Files]")
    # PyInstaller's folder of a one-folder build; the spec must not give it another name
    spec = (SCRIPT.parents[1] / "ampi.spec").read_text(encoding="utf-8")
    assert "contents_directory" not in spec
