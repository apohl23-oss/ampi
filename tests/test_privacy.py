"""Publishing guard: no secrets, private addresses or values of the local AMPI configuration in the project."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Assembled at runtime, so this file does not trip the check itself
LAN_IP = ".".join(["192", "168", "77", "20"])
PRIVATE_IP = ".".join(["10", "0", "0", "7"])
TS_NAME = "box.tail0000" + ".ts.net"
spec = importlib.util.spec_from_file_location("check_private", ROOT / "contrib" / "check_private.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def test_project_contains_no_private_data():
    terms = check.private_terms(check.default_configs())
    assert check.scan(ROOT, terms) == []


def test_config_values_are_found_but_never_printed(tmp_path):
    secret_code = "0a1b2c3d"
    config = {"printers": [{"name": "X1C", "host": LAN_IP, "serial": "01P00A0000000001",
                            "access_code": secret_code}],
              "ai": {"providers": [{"base_url": "http://gpu-box:8080/v1", "api_key": ""},
                                   {"base_url": "https://api.openai.com/v1"}]},
              "tts": {"ssh": {"host": "speaker@studio-mac"}}}
    terms = check.config_terms(config)
    assert {secret_code, LAN_IP, "01P00A0000000001", "gpu-box", "speaker", "studio-mac"} <= terms
    assert "api.openai.com" not in terms
    (tmp_path / "notes.md").write_text(f"code {secret_code}\nhost gpu-box\n", encoding="utf-8")
    findings = check.scan(tmp_path, terms)
    assert len(findings) == 2 and all(secret_code not in f and "gpu-box" not in f for f in findings)


def test_patterns_catch_keys_and_addresses_but_allow_the_placeholder(tmp_path):
    (tmp_path / "a.py").write_text(f'KEY = "sk-ant-{"x" * 30}"\nHOST = "{PRIVATE_IP}"\nOK = "192.168.1.50"\n'
                                   f'URL = "https://{TS_NAME}/"\nDOC = "https://<computer>.<tailnet>.ts.net/"\n',
                                   encoding="utf-8")
    kinds = sorted(f.split(": ", 1)[1] for f in check.scan(tmp_path, set()))
    assert kinds == ["Anthropic API key", "Tailscale machine name", "private network address"]


def test_private_words_file_is_read_and_skipped(tmp_path):
    (tmp_path / ".private-words").write_text("# my machines\nmy-nas\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("runs on my-nas\n", encoding="utf-8")
    terms = check.private_terms([], tmp_path)
    assert terms == {"my-nas"}
    assert [f.split(":")[0] for f in check.scan(tmp_path, terms)] == ["README.md"]


def test_gitignore_keeps_private_files_out():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    for entry in ("data/", ".private-words", "*.local.*", ".env", "config.json"):
        assert any(line.strip("/") == entry.strip("/") for line in ignored), entry
    json.loads((ROOT / "ampi" / "web" / "i18n" / "de.json").read_text(encoding="utf-8"))   # still valid
