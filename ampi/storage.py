"""Datenordner und einfache JSON-Ablage mit atomarem Schreiben."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
APP_NAME = "AMPI"
_UMLAUTE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def slugify(text: str, fallback: str = "eintrag") -> str:
    """Kleinbuchstaben, Ziffern, - und _; Umlaute werden umschrieben."""
    slug = re.sub(r"[^a-z0-9_-]+", "-", (text or "").lower().translate(_UMLAUTE)).strip("-")
    return slug or fallback


LEGACY_NAME = "Druckwart"   # früherer Projektname; vorhandene Daten werden beim ersten Start übernommen


def platform_dir(name: str) -> Path:
    """Üblicher Benutzerdatenordner des Systems für eine App dieses Namens."""
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home()) / name
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / name
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / name.lower()


def data_dir() -> Path:
    """Liefert den Datenordner; AMPI_DATA hat Vorrang (z. B. /data im Container)."""
    env = os.environ.get("AMPI_DATA") or os.environ.get("DRUCKWART_DATA")
    if env:
        path = Path(env)
    else:
        path = platform_dir(APP_NAME)
        legacy = platform_dir(LEGACY_NAME)
        if not path.exists() and legacy.is_dir():
            legacy.rename(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, UnicodeDecodeError):
        # Defekte Datei beiseitelegen statt sie beim nächsten Speichern zu überschreiben.
        broken = path.with_name(f"{path.stem}.defekt-{int(time.time())}{path.suffix}")
        try:
            path.replace(broken)
        except OSError:
            pass
        return default


PRIVATE_MODE = 0o600


def write_json(path: Path, data: Any, private: bool = False) -> None:
    """Writes atomically (temporary file, then rename). private: only the owner may read it (access codes, tokens).

    The temporary file is created with these rights from the start, because the rename replaces the old file
    together with its rights: a chmod on the old file alone would be lost with every save. A leftover temporary
    file (crash, another user in a container volume) is removed first: opened again it would keep its old rights."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if private:
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    if private and os.name != "nt" and path.stat().st_mode & 0o077:     # e.g. a file system without POSIX rights
        log.warning("%s is readable for other users and AMPI cannot change that (file system?).", path)


def restrict(path: Path) -> bool:
    """Owner-only rights for a file others could read (POSIX; Windows has no such mode bits). True if changed."""
    if os.name == "nt":
        return False
    try:
        if path.stat().st_mode & 0o077:
            os.chmod(path, PRIVATE_MODE)
            return True
    except OSError:                      # e.g. a file of another user in a container volume
        pass
    return False


def append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_jsonl(path: Path, limit: int | None = None) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    if limit is not None:
        lines = lines[-limit:]
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out
