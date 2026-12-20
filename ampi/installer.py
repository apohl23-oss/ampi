"""Autostart, shortcuts and the "open" launcher for Linux, macOS and Windows.

- Linux:   systemd user service (starts at boot with linger, otherwise at login) + .desktop entries
- macOS:   LaunchAgent (starts at login, restarts on crash) + ~/Applications/AMPI.app launcher
- Windows: Startup-folder shortcut (starts at login, no console window) + Start menu / desktop shortcuts

``ampi open`` is what every shortcut runs: if AMPI already answers, it only opens the browser; otherwise it
starts AMPI (through the service manager when installed, else as a detached process) and then opens it.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from .proc import no_window
from .storage import data_dir, platform_dir

APP = "AMPI"
SERVICE = "ampi"
LAUNCH_AGENT = "io.github.ampi"
DEFAULT_PORT = 8770
ICON = Path(__file__).resolve().parent / "web" / "icon-app.png"   # rounded tile, transparent corners


# --------------------------------------------------------------------------------------------
# Settings remembered by "install" (port/host) so that "open" knows where to look
# --------------------------------------------------------------------------------------------

def settings_path() -> Path:
    """Always in the platform's default AMPI folder, so shortcuts find it even with a custom data folder."""
    return platform_dir(APP) / "install.json"


def load_settings() -> dict:
    try:
        return json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def local_url(port: int | None = None) -> str:
    return f"http://127.0.0.1:{port or load_settings().get('port', DEFAULT_PORT)}/"


def is_running(port: int | None = None, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(local_url(port) + "api/auth", timeout=timeout) as resp:
            return resp.status == 200
    except OSError:
        return False


# --------------------------------------------------------------------------------------------
# How to start this AMPI (source checkout, pip install or frozen bundle)
# --------------------------------------------------------------------------------------------

def self_command(background: bool = False) -> list[str]:
    """Command line that runs this AMPI. ``background`` prefers a variant without a console window."""
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        if background and sys.platform == "win32":
            gui = exe.with_name("ampiw.exe")        # same program without a console window
            if gui.exists():
                return [str(gui)]
        return [str(exe)]
    if background and sys.platform == "win32":
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.exists():
            exe = pythonw
    return [str(exe), "-m", "ampi"]


def serve_args(host: str, port: int, data: str | None = None) -> list[str]:
    if data is None:
        data = load_settings().get("data")
    return ["serve", "--host", host, "--port", str(port), "--log-file"] + (["--data", str(data)] if data else [])


def notify(title: str, text: str) -> None:
    """Best-effort desktop notification (the launcher has no console)."""
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, text, title, 0x40)
        elif sys.platform == "darwin":
            script = f'display notification {json.dumps(text)} with title {json.dumps(title)}'
            subprocess.run(["osascript", "-e", script], check=False, timeout=10)
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", "-a", APP, "-i", str(ICON), title, text], check=False, timeout=10)
    except Exception:
        pass


# --------------------------------------------------------------------------------------------
# ampi open
# --------------------------------------------------------------------------------------------

def start_background(port: int, host: str) -> None:
    """Start AMPI: via the installed service if there is one, otherwise as a detached process."""
    if sys.platform.startswith("linux") and (_systemd_unit_path()).exists():
        subprocess.run(["systemctl", "--user", "start", f"{SERVICE}.service"], check=False, timeout=30)
        return
    if sys.platform == "darwin" and _launch_agent_path().exists():
        subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{LAUNCH_AGENT}"], check=False, timeout=30)
        return
    cmd = self_command(background=True) + serve_args(host, port)
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED, NEW_GROUP, NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def open_ui(wait_s: float = 25.0) -> int:
    settings = load_settings()
    port, host = int(settings.get("port", DEFAULT_PORT)), settings.get("host", "127.0.0.1")
    if not is_running(port):
        start_background(port, host)
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline and not is_running(port, timeout=1.0):
            time.sleep(0.5)
    if is_running(port):
        webbrowser.open(local_url(port))
        return 0
    notify(APP, "AMPI did not start. Run 'ampi serve' in a terminal to see why.")
    return 1


# --------------------------------------------------------------------------------------------
# ampi install / uninstall
# --------------------------------------------------------------------------------------------

def install(host: str = "127.0.0.1", port: int = DEFAULT_PORT, autostart: bool = True, shortcuts: bool = True,
            dry_run: bool = False, data: str | None = None) -> list[str]:
    """Register autostart and shortcuts for the current user. Returns a list of what was done.

    ``data`` pins a data folder for the autostarted server (otherwise the platform default is used)."""
    done: list[str] = []
    if data:
        os.environ["AMPI_DATA"] = str(Path(data).expanduser().resolve())
    if not dry_run:
        settings = {"host": host, "port": port}
        if data:
            settings["data"] = os.environ["AMPI_DATA"]
        settings_path().parent.mkdir(parents=True, exist_ok=True)
        settings_path().write_text(json.dumps(settings, indent=2), encoding="utf-8")
    if sys.platform.startswith("linux"):
        done += _linux_install(host, port, autostart, shortcuts, dry_run)
    elif sys.platform == "darwin":
        done += _mac_install(host, port, autostart, shortcuts, dry_run)
    elif sys.platform == "win32":
        done += _windows_install(host, port, autostart, shortcuts, dry_run)
    else:
        done.append(f"Unsupported platform {sys.platform}: start AMPI with 'ampi serve'.")
    return done


def uninstall(dry_run: bool = False) -> list[str]:
    done: list[str] = []
    if sys.platform.startswith("linux"):
        if not dry_run:
            subprocess.run(["systemctl", "--user", "disable", "--now", f"{SERVICE}.service"], check=False)
        paths = [_systemd_unit_path(), _linux_desktop_entry(), _linux_desktop_dir() / "ampi.desktop", _linux_icon()]
    elif sys.platform == "darwin":
        if not dry_run and _launch_agent_path().exists():
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(_launch_agent_path())], check=False)
        paths = [_launch_agent_path(), Path.home() / "Applications" / f"{APP}.app"]
    else:
        paths = [_win_startup_dir() / f"{APP}.lnk", _win_programs_dir() / f"{APP}.lnk", _win_desktop_dir() / f"{APP}.lnk"]
    for path in paths:
        if path.exists():
            if not dry_run:
                shutil.rmtree(path) if path.is_dir() else path.unlink()
            done.append(f"removed {path}")
    done.append(f"Your data stays in {data_dir()}.")
    return done


# --- Linux -----------------------------------------------------------------------------------

def _systemd_unit_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "systemd" / "user" / f"{SERVICE}.service"


def _linux_data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def _linux_desktop_entry() -> Path:
    return _linux_data_home() / "applications" / "ampi.desktop"


def _linux_icon() -> Path:
    return _linux_data_home() / "icons" / "hicolor" / "512x512" / "apps" / "ampi.png"


def _linux_desktop_dir() -> Path:
    try:
        out = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=5).stdout.strip()
        if out:
            return Path(out)
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.home() / "Desktop"


def systemd_unit(host: str, port: int) -> str:
    cmd = " ".join(shlex.quote(p) for p in self_command() + serve_args(host, port))
    return (
        "[Unit]\n"
        "Description=AMPI – AI Multi-Printer Interface\n"
        "After=network-online.target\nWants=network-online.target\n\n"
        "[Service]\n"
        f"ExecStart={cmd}\n"
        "Restart=on-failure\nRestartSec=5\n\n"
        "[Install]\nWantedBy=default.target\n"
    )


def desktop_entry() -> str:
    cmd = " ".join(shlex.quote(p) for p in self_command() + ["open"])
    return (
        "[Desktop Entry]\nType=Application\nName=AMPI\nGenericName=3D printer assistant\n"
        "Comment=Monitoring, announcements and G-code checks for your 3D printers\n"
        f"Exec={cmd}\nIcon={_linux_icon()}\nTerminal=false\nCategories=Utility;\nStartupNotify=false\n"
    )


def _linux_install(host: str, port: int, autostart: bool, shortcuts: bool, dry_run: bool) -> list[str]:
    done = []
    if autostart:
        unit = _systemd_unit_path()
        if not dry_run:
            unit.parent.mkdir(parents=True, exist_ok=True)
            unit.write_text(systemd_unit(host, port), encoding="utf-8")
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
            subprocess.run(["systemctl", "--user", "enable", "--now", f"{SERVICE}.service"], check=False)
        done.append(f"autostart: systemd user service {unit}")
        linger = subprocess.run(["loginctl", "show-user", os.environ.get("USER", ""), "-p", "Linger"],
                                capture_output=True, text=True, check=False).stdout.strip() if not dry_run else ""
        if linger != "Linger=yes":
            done.append("To start AMPI at boot without logging in, run once: sudo loginctl enable-linger $USER")
    if shortcuts:
        entry, icon = _linux_desktop_entry(), _linux_icon()
        desktop = _linux_desktop_dir() / "ampi.desktop"
        if not dry_run:
            icon.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ICON, icon)
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text(desktop_entry(), encoding="utf-8")
            entry.chmod(0o755)
            if desktop.parent.is_dir():
                shutil.copyfile(entry, desktop)
                desktop.chmod(0o755)
                if shutil.which("gio"):   # GNOME asks before running untrusted launchers
                    subprocess.run(["gio", "set", str(desktop), "metadata::trusted", "true"], check=False,
                                   capture_output=True)
        done.append(f"shortcuts: {entry}" + (f", {desktop}" if desktop.parent.is_dir() else ""))
    return done


# --- macOS -----------------------------------------------------------------------------------

def _launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT}.plist"


def launch_agent(host: str, port: int) -> str:
    args = "".join(f"    <string>{p}</string>\n" for p in self_command() + serve_args(host, port))
    log = Path.home() / "Library" / "Logs" / "AMPI.log"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>\n'
        f"  <key>Label</key><string>{LAUNCH_AGENT}</string>\n"
        f"  <key>ProgramArguments</key><array>\n{args}  </array>\n"
        "  <key>RunAtLoad</key><true/>\n"
        "  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>\n"
        f"  <key>StandardOutPath</key><string>{log}</string>\n"
        f"  <key>StandardErrorPath</key><string>{log}</string>\n"
        "</dict></plist>\n"
    )


def _mac_install(host: str, port: int, autostart: bool, shortcuts: bool, dry_run: bool) -> list[str]:
    done = []
    if autostart:
        plist = _launch_agent_path()
        if not dry_run:
            plist.parent.mkdir(parents=True, exist_ok=True)
            plist.write_text(launch_agent(host, port), encoding="utf-8")
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(plist)], check=False, capture_output=True)
            subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)], check=False)
        done.append(f"autostart: LaunchAgent {plist}")
    # A frozen AMPI.app in /Applications already is the launcher; a pip install gets a small one.
    if shortcuts and not getattr(sys, "frozen", False):
        app = Path.home() / "Applications" / f"{APP}.app"
        if not dry_run:
            macos = app / "Contents" / "MacOS"
            macos.mkdir(parents=True, exist_ok=True)
            script = macos / APP
            script.write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(p) for p in self_command() + ["open"]) + "\n",
                              encoding="utf-8")
            script.chmod(0o755)
            (app / "Contents" / "Info.plist").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>'
                f"<key>CFBundleName</key><string>{APP}</string><key>CFBundleExecutable</key><string>{APP}</string>"
                f"<key>CFBundleIdentifier</key><string>{LAUNCH_AGENT}.launcher</string>"
                "<key>CFBundleIconFile</key><string>ampi</string><key>LSUIElement</key><true/></dict></plist>\n",
                encoding="utf-8")
            icns = Path(__file__).resolve().parents[1] / "packaging" / "icons" / "ampi.icns"
            if icns.exists():
                (app / "Contents" / "Resources").mkdir(exist_ok=True)
                shutil.copyfile(icns, app / "Contents" / "Resources" / "ampi.icns")
        done.append(f"shortcut: {app}")
    return done


# --- Windows ---------------------------------------------------------------------------------

def _win_programs_dir() -> Path:
    return Path(os.environ.get("APPDATA", Path.home())) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def _win_startup_dir() -> Path:
    return _win_programs_dir() / "Startup"


def _win_desktop_dir() -> Path:
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                             capture_output=True, text=True, timeout=15, **no_window()).stdout.strip()
        if out:
            return Path(out)
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.home() / "Desktop"


def _win_icon() -> str:
    if getattr(sys, "frozen", False):
        return self_command(background=True)[0]          # the icon is embedded in AMPI.exe
    candidate = Path(__file__).resolve().parents[1] / "packaging" / "icons" / "ampi.ico"
    return str(candidate) if candidate.exists() else ""


def _win_shortcut(path: Path, args: list[str], description: str) -> None:
    cmd = self_command(background=True)
    target, arguments = cmd[0], subprocess.list2cmdline(cmd[1:] + args)
    ps = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:AMPI_LNK); "
        "$s.TargetPath = $env:AMPI_TARGET; $s.Arguments = $env:AMPI_ARGS; $s.Description = $env:AMPI_DESC; "
        "$s.WorkingDirectory = $env:USERPROFILE; if ($env:AMPI_ICON) { $s.IconLocation = $env:AMPI_ICON }; $s.Save()"
    )
    env = {**os.environ, "AMPI_LNK": str(path), "AMPI_TARGET": target, "AMPI_ARGS": arguments,
           "AMPI_DESC": description, "AMPI_ICON": _win_icon()}
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], env=env, check=True,
                   capture_output=True, timeout=60, **no_window())


def _windows_install(host: str, port: int, autostart: bool, shortcuts: bool, dry_run: bool) -> list[str]:
    done = []
    if autostart:
        link = _win_startup_dir() / f"{APP}.lnk"
        if not dry_run:
            _win_shortcut(link, serve_args(host, port), "AMPI – starts with Windows")
        done.append(f"autostart: {link}")
    if shortcuts:
        for link in (_win_programs_dir() / f"{APP}.lnk", _win_desktop_dir() / f"{APP}.lnk"):
            if not dry_run:
                _win_shortcut(link, ["open"], "AMPI – AI Multi-Printer Interface")
            done.append(f"shortcut: {link}")
    if autostart and not dry_run and not is_running(port):
        start_background(port, host)
        done.append("AMPI started in the background")
    return done
