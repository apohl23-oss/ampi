"""Checks that nothing private ends up in a published copy of AMPI.

    python contrib/check_private.py                  # before every commit, push or release
    python contrib/check_private.py --config /path/to/data/config.json

It scans every file of the project, except folders that are never published (.venv, data, build …), for
  * secrets in general form: private keys and API keys or tokens (Anthropic, OpenAI, GitHub, Slack, AWS, Google),
  * addresses from private networks (192.168.x.x, 10.x.x.x, 172.16–31.x.x, Tailscale 100.64–127.x.x) and
    Tailscale machine names (<machine>.<tailnet>.ts.net); the documentation example 192.168.1.50 is allowed,
  * every private value of your own AMPI configuration: access codes, serial numbers, host names, API keys,
    tokens and SSH targets. The configuration is read from AMPI_DATA, the usual data folder of this system
    and every --config file; its values stay in memory and are never printed,
  * every line of .private-words in the project folder: one term per line, e.g. your computer names,
    Wi-Fi name or user name. That file is in .gitignore and is never published itself.
Findings name the file, the line and the kind of match – never the matched secret. Exit code 1 if any.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
WORDS_FILE = ".private-words"
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "build", "dist", "data", "ssh", "node_modules"}
SKIP_FILES = {WORDS_FILE}
ALLOWED = {"192.168.1.50"}                      # placeholder used in the UI and the docs
PUBLIC_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "api.openai.com", "api.anthropic.com",
                "generativelanguage.googleapis.com", "openrouter.ai"}
PRIVATE_KEYS = ("access_code", "serial", "host", "api_key", "token", "password", "secret", "base_url",
                "camera_url", "url", "user")
MIN_TERM = 4

PATTERNS = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI API key", re.compile(r"\bsk-(?!ant-)(?:proj-)?[A-Za-z0-9_-]{32,}")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("AWS key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("private network address", re.compile(
        r"(?<![\d.])(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))"
        r"\.\d{1,3}\.\d{1,3}(?![\d.])")),
    ("Tailscale machine name", re.compile(r"\b[a-z0-9][a-z0-9-]*\.[a-z0-9-]+\.ts\.net\b", re.IGNORECASE)),
]


def project_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.endswith(".egg-info")]
        for name in filenames:
            if name not in SKIP_FILES:
                yield Path(dirpath, name)


def _terms_from_value(value: str) -> set[str]:
    value = value.strip()
    if not value:
        return set()
    terms = {value}
    if "://" in value:
        host = urlsplit(value).hostname or ""
        terms = {host} if host and host not in PUBLIC_HOSTS else set()
    elif "@" in value:                              # SSH target user@host
        terms = {part for part in value.split("@") if part}
    return {t for t in terms if len(t) >= MIN_TERM and t not in PUBLIC_HOSTS and t not in ALLOWED}


def config_terms(data) -> set[str]:
    """Private values of an AMPI configuration (printers, AI, voice, server)."""
    found: set[str] = set()
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, str) and any(k in key.lower() for k in PRIVATE_KEYS):
                found |= _terms_from_value(value)
            else:
                found |= config_terms(value)
    elif isinstance(data, list):
        for item in data:
            found |= config_terms(item)
    return found


def default_configs() -> list[Path]:
    paths = []
    if os.environ.get("AMPI_DATA"):
        paths.append(Path(os.environ["AMPI_DATA"]) / "config.json")
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home())
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    paths += [base / "AMPI" / "config.json", base / "ampi" / "config.json", ROOT / "data" / "config.json"]
    return [p for p in dict.fromkeys(paths) if p.is_file()]


def private_terms(configs: list[Path], root: Path = ROOT) -> set[str]:
    terms: set[str] = set()
    for path in configs:
        try:
            terms |= config_terms(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            print(f"warning: {path} could not be read", file=sys.stderr)
    words = root / WORDS_FILE
    if words.is_file():
        for line in words.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                terms.add(line)
    token = Path(os.environ["AMPI_DATA"]) / "zugangstoken.txt" if os.environ.get("AMPI_DATA") else None
    if token and token.is_file():
        terms.add(token.read_text(encoding="utf-8").strip())
    return {t for t in terms if t}


def scan(root: Path = ROOT, terms: set[str] | None = None) -> list[str]:
    terms = terms or set()
    lowered = [(t.lower().encode("utf-8"), i) for i, t in enumerate(sorted(terms))]
    findings = []
    for path in project_files(root):
        rel = path.relative_to(root).as_posix()
        try:
            data = path.read_bytes()
        except OSError:
            continue
        low = data.lower()
        for term, index in lowered:          # also in images and design files (metadata, embedded paths)
            if term in low:
                line = data[:low.index(term)].count(b"\n") + 1
                findings.append(f"{rel}:{line}: private term #{index + 1} from your configuration or {WORDS_FILE}")
        if b"\0" in data[:8192]:
            continue
        text = data.decode("utf-8", "replace")
        for number, line in enumerate(text.splitlines(), 1):
            for kind, pattern in PATTERNS:
                for match in pattern.finditer(line):
                    if match.group(0) not in ALLOWED:
                        findings.append(f"{rel}:{number}: {kind}")
    return findings


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--config", action="append", type=Path, default=[], help="additional AMPI config.json")
    args = parser.parse_args(argv)
    configs = default_configs() + [p for p in args.config if p.is_file()]
    terms = private_terms(configs)
    findings = scan(ROOT, terms)
    source = f"{len(configs)} configuration(s), {len(terms)} private term(s)"
    if findings:
        print(f"Private data found ({source}):")
        print("\n".join(f"  {f}" for f in findings))
        return 1
    print(f"No private data found ({source}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
