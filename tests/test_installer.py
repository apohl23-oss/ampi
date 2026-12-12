"""Command line and installer: argument handling and generated service files (no system changes)."""

import sys

import pytest

from ampi import installer
from ampi.__main__ import _normalize_argv, build_parser


@pytest.fixture(autouse=True)
def isolated_home(monkeypatch, tmp_path):
    """Redirect every per-user folder into tmp_path so no test touches the real profile."""
    for var in ("HOME", "USERPROFILE", "APPDATA", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    monkeypatch.setenv("AMPI_DATA", str(tmp_path / "data"))


def test_install_writes_settings_outside_custom_data_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(installer, "_linux_install", lambda *a: ["ok"])
    installer.install(port=8775, data=str(tmp_path / "custom"))
    assert installer.settings_path().is_relative_to(tmp_path / "xdg_data_home")
    assert installer.load_settings()["port"] == 8775
    assert installer.serve_args("127.0.0.1", 8775)[-2:] == ["--data", str((tmp_path / "custom").resolve())]


def test_argv_defaults_and_compatibility(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert _normalize_argv([]) == ["serve"]
    assert _normalize_argv(["--port", "8771"]) == ["serve", "--port", "8771"]      # old "python -m ampi --port …"
    assert _normalize_argv(["open"]) == ["open"]
    assert _normalize_argv(["-psn_0_12345"]) == ["serve"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert _normalize_argv([]) == ["open"]                                          # double-click on the app
    args = build_parser().parse_args(["serve", "--port", "8771", "--log-file"])
    assert args.port == 8771 and args.log_file and args.host == "127.0.0.1"


def test_systemd_unit_and_desktop_entry(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    unit = installer.systemd_unit("127.0.0.1", 8770)
    assert "-m ampi serve --host 127.0.0.1 --port 8770 --log-file" in unit
    assert "WantedBy=default.target" in unit and "Restart=on-failure" in unit
    entry = installer.desktop_entry()
    assert entry.startswith("[Desktop Entry]") and "-m ampi open" in entry
    assert "Icon=" in entry and entry.split("Icon=")[1].split("\n")[0].endswith("ampi.png")


def test_launch_agent(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    plist = installer.launch_agent("127.0.0.1", 8771)
    assert "<string>io.github.ampi</string>" in plist and "<string>8771</string>" in plist
    assert "<key>RunAtLoad</key><true/>" in plist


def test_self_command_prefers_windowless_variants(monkeypatch, tmp_path):
    exe = tmp_path / "ampi.exe"
    exe.write_bytes(b"")
    (tmp_path / "ampiw.exe").write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert installer.self_command() == [str(exe)]
    assert installer.self_command(background=True) == [str(tmp_path / "ampiw.exe")]


def test_install_dry_run_changes_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("AMPI_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setattr(sys, "platform", "linux")
    done = installer.install(dry_run=True)
    assert any("systemd user service" in line for line in done)
    assert not (tmp_path / "config").exists() and not (tmp_path / "share").exists()
    assert not installer.settings_path().exists()


def test_open_starts_server_when_not_running(monkeypatch, tmp_path):
    monkeypatch.setenv("AMPI_DATA", str(tmp_path))
    calls, opened, state = [], [], {"running": False}

    def fake_start(port, host):
        calls.append((port, host))
        state["running"] = True

    monkeypatch.setattr(installer, "is_running", lambda port=None, timeout=2.0: state["running"])
    monkeypatch.setattr(installer, "start_background", fake_start)
    monkeypatch.setattr(installer.webbrowser, "open", opened.append)
    assert installer.open_ui(wait_s=2) == 0
    assert calls == [(8770, "127.0.0.1")] and opened == ["http://127.0.0.1:8770/"]
    calls.clear()
    assert installer.open_ui(wait_s=2) == 0 and calls == []          # already running: only the browser
