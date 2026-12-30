"""The installers (PyInstaller, packaging/ampi.spec) must contain every built-in building block.

Built-in blocks are imported by name on first use (plugins.Plugin.load), so PyInstaller's import analysis does not
see them. Until 0.14 the installers lacked the AI providers, PrusaLink, Marlin, the voice providers and the webhook
formats: "No module named 'ampi.llm.openai_compat'" in the chat of an installed AMPI, while pip and Docker worked.
"""

import importlib
import re
from pathlib import Path

SPEC_PATH = Path(__file__).resolve().parent.parent / "packaging" / "ampi.spec"
SPEC = SPEC_PATH.read_text(encoding="utf-8")

# The modules that register built-in blocks when imported (each calls register_builtin for its blocks)
REGISTERING = ("ampi.printers", "ampi.llm", "ampi.vision", "ampi.voice", "ampi.webhooks", "ampi.extensions")


def _hidden_imports() -> tuple[set[str], set[str]]:
    block = SPEC[SPEC.index("hiddenimports=["):]
    block = block[:block.index("],") + 1]
    packages = set(re.findall(r'collect_submodules\("([\w.]+)"\)', block))
    modules = set(re.findall(r'"(ampi[\w.]*)"', block)) - packages
    return packages, modules


def _builtin_modules() -> set[str]:
    for name in REGISTERING:
        importlib.import_module(name)
    from ampi import plugins

    found = set()
    for plugin in plugins.REGISTRY.plugins():
        entry = plugin.manifest.entry or ""
        if plugin.source == "builtin" and entry:
            found.add(entry.partition(":")[0])
    return found


def test_every_built_in_building_block_is_in_the_installers():
    packages, modules = _hidden_imports()
    builtin = _builtin_modules()
    assert {"ampi.llm.openai_compat", "ampi.printers.prusalink", "ampi.printers.marlin",
            "ampi.voice_providers", "ampi.notify_formats"} <= builtin        # the check sees what it must see
    missing = sorted(m for m in builtin
                     if m not in modules and not any(m == p or m.startswith(p + ".") for p in packages))
    assert not missing, f"built-in building blocks missing from packaging/ampi.spec hiddenimports: {missing}"


def test_the_built_in_extensions_are_in_the_installers():
    assert "ampi.extensions.terminal" in _hidden_imports()[1]
    assert '"ampi" / "extensions"' in SPEC and 'glob("*/web/*")' in SPEC      # ampi/extensions/*/web/* as data
    assert "p.parent.relative_to(ROOT)" in SPEC     # a file's dest is its folder, not the file path itself
    pyproject = (SPEC_PATH.parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    assert '"extensions/*/web/*"' in pyproject


def test_the_collected_packages_exist():
    packages, modules = _hidden_imports()
    for name in sorted(packages | modules):
        importlib.import_module(name)
