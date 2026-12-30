# PyInstaller recipe for AMPI:  pyinstaller packaging/ampi.spec --noconfirm
#
# Output in dist/AMPI/ (Linux, Windows) or dist/AMPI.app (macOS):
#   - ampi / ampi.exe : command line (console) – "ampi serve", "ampi install", …
#   - ampiw.exe       : Windows only, no console window (like pythonw.exe); used by shortcuts and autostart
# Without arguments both behave like "ampi open": start AMPI if needed and open the browser.

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
ICONS = ROOT / "packaging" / "icons"
datas = [
    (str(ROOT / "ampi" / "web"), "ampi/web"),
    (str(ROOT / "ampi" / "locales"), "ampi/locales"),
    # the web folders of the built-in extensions (ampi/extensions/*/web/*, ADR 0011)
    *[(str(p), str(p.parent.relative_to(ROOT))) for p in (ROOT / "ampi" / "extensions").glob("*/web/*") if p.is_file()],
]

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT)],
    datas=datas,
    # ampi.plugin_process: the host of a building block in its own process ("ampi plugin-host") and its kinds,
    # imported by name at run time. The built-in building blocks are imported by name too, on first use
    # (plugins.Plugin.load), which the import analysis cannot see: without this list the installers lacked the AI
    # providers, PrusaLink, Marlin, the voice providers and the webhook formats. tests/test_packaging.py checks
    # that every built-in block is covered.
    hiddenimports=["ampi.installer", "paho.mqtt.client", *collect_submodules("ampi.plugin_process"),
                   *collect_submodules("ampi.printers"), *collect_submodules("ampi.llm"),
                   "ampi.vision", "ampi.voice_providers", "ampi.notify_formats",
                   "ampi.extensions.terminal"],   # entry module of the built-in terminal extension
    excludes=["tkinter", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

# upx=False: packed executables are a common reason for antivirus false positives
cli = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ampi", console=True, upx=False,
          icon=str(ICONS / ("ampi.ico" if sys.platform == "win32" else "ampi.icns")))
executables = [cli]
if sys.platform == "win32":
    # Windows file names ignore case, so the GUI variant cannot be called "AMPI.exe" next to "ampi.exe"
    gui = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ampiw", console=False, upx=False,
              icon=str(ICONS / "ampi.ico"))
    executables.append(gui)

coll = COLLECT(*executables, a.binaries, a.datas, upx=False, name="AMPI")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="AMPI.app",
        icon=str(ICONS / "ampi.icns"),
        bundle_identifier="io.github.ampi",
        info_plist={
            "CFBundleName": "AMPI",
            "CFBundleDisplayName": "AMPI",
            "LSUIElement": True,              # background app: no Dock icon, the UI lives in the browser
            "NSHighResolutionCapable": True,
        },
    )
