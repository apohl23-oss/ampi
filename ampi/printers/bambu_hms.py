"""Plain-language texts for Bambu Lab HMS messages and print errors, loaded from Bambu Lab when a printer needs them.

Bambu Lab publishes the texts its apps show per printer model and language at e.bambulab.com/query.php (the same
source ha-bambulab's update script reads). They are not part of AMPI: a printer that reports an HMS code or a print
error makes AMPI ask for its model's texts once, in the language AMPI speaks, and keep them in data/hms. The request
carries the language and the model code only (the first three characters of the serial number). Without the texts,
or with the download switched off, AMPI names the module and, for an AMS, the unit and slot from the code itself.

Format of the answer: {"result": 0, "data": {"device_hms": {"ver": …, "<lang>": [{"ecode", "intro"}, …]},
"device_error": {…}}}. An HMS ecode is attr and code as 16 hex digits (0700200000020001), an error ecode the print
error as 8 (12008016).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path

import aiohttp

from .. import __version__

log = logging.getLogger(__name__)

URL = "https://e.bambulab.com/query.php?lang={lang}&d={prefix}"
LANGUAGES = {"de": "de", "en": "en"}          # AMPI language → Bambu's
# Model code (first three characters of the serial number) by AMPI model, for a printer whose serial is not known
MODEL_PREFIXES = {"x1": "00M", "x1e": "03W", "p1": "01P", "a1": "039", "a1mini": "030", "p2": "22E", "p3c": "331",
                  "h2s": "093", "h2": "094", "h3c": "32X"}
MAX_AGE_S = 30 * 86400          # Bambu adds codes with new firmware: refresh a month-old copy when a code turns up
RETRY_S = 6 * 3600              # after a failed download
MAX_BYTES = 8 * 1024 * 1024
TIMEOUT_S = 30.0
PREFIX = re.compile(r"[0-9A-Z]{3}")
CODES = {"hms": re.compile(r"[0-9A-F]{16}"), "error": re.compile(r"[0-9A-F]{8}")}
SECTIONS = {"hms": "device_hms", "error": "device_error"}


def model_prefix(serial: str, model: str) -> str:
    """The model code Bambu's text service is asked with: the serial number's first three characters, else the
    model's usual one."""
    head = (serial or "")[:3].upper()
    return head if PREFIX.fullmatch(head) else MODEL_PREFIXES.get((model or "").lower(), "")


def language(ampi_language: str) -> str:
    return LANGUAGES.get(ampi_language, "en")


def parse(payload: dict, lang: str) -> dict[str, dict[str, str]]:
    """{"hms": {code: text}, "error": {code: text}} from the service's answer. ValueError if it is not one."""
    if not isinstance(payload, dict) or payload.get("result") not in (0, "0") or not isinstance(payload.get("data"),
                                                                                                 dict):
        raise ValueError("unexpected answer")
    tables: dict[str, dict[str, str]] = {}
    for kind, section in SECTIONS.items():
        block = payload["data"].get(section)
        if not isinstance(block, dict):
            raise ValueError(f"no {section}")
        keys = [k for k in block if k != "ver" and str(k).lower().startswith(lang.lower())]
        if len(keys) != 1 or not isinstance(block[keys[0]], list):
            raise ValueError(f"no {lang!r} texts in {section}")
        table = {}
        for entry in block[keys[0]]:
            if not isinstance(entry, dict):
                continue
            code, text = str(entry.get("ecode") or "").upper(), entry.get("intro")
            if CODES[kind].fullmatch(code) and isinstance(text, str):
                text = " ".join(text.split())[:1000]
                if text:
                    table[code] = text
        tables[kind] = table
    if not tables["hms"] and not tables["error"]:
        raise ValueError("no texts")
    return tables


class HmsTexts:
    """The downloaded texts by (model code, language), read from data/hms when first needed."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory
        self.enabled = True
        self._tables: dict[tuple[str, str], dict] = {}
        self._failed: dict[tuple[str, str], float] = {}
        self._loading: set[tuple[str, str]] = set()

    def configure(self, directory: Path | None, enabled: bool = True) -> None:
        if directory != self.directory:
            self._tables.clear()
            self._failed.clear()
        self.directory, self.enabled = directory, enabled

    def _path(self, prefix: str, lang: str) -> Path | None:
        return self.directory / f"{prefix}-{lang}.json" if self.directory else None

    def _table(self, prefix: str, lang: str) -> dict | None:
        key = (prefix, lang)
        if key not in self._tables:
            path = self._path(prefix, lang)
            table = None
            if path is not None and path.is_file():
                try:
                    table = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    log.info("HMS texts %s unreadable: %s", path.name, exc)
            self._tables[key] = table if isinstance(table, dict) else {}
        return self._tables[key] or None

    def text(self, prefix: str, lang: str, kind: str, code: str) -> str:
        """The text for an HMS code (kind "hms", 16 hex digits) or a print error ("error", 8), or ""."""
        table = self._table(prefix, lang) if prefix else None
        value = ((table or {}).get(kind) or {}).get(code.upper().replace("_", ""))
        return value if isinstance(value, str) else ""

    def wanted(self, prefix: str, lang: str, now: float | None = None) -> bool:
        """Whether a download for this model and language is due: switched on, not running, not failed lately, and
        no copy or a month-old one."""
        key, now = (prefix, lang), now or time.time()
        if not (self.enabled and self.directory and prefix) or key in self._loading:
            return False
        if now - self._failed.get(key, 0.0) < RETRY_S:
            return False
        table = self._table(prefix, lang)
        return table is None or now - float(table.get("fetched") or 0) > MAX_AGE_S

    async def download(self, prefix: str, lang: str, session: aiohttp.ClientSession | None = None) -> bool:
        key = (prefix, lang)
        if key in self._loading or not self.directory:
            return False
        self._loading.add(key)
        url = URL.format(lang=lang, prefix=prefix)
        try:
            own = session is None
            session = session or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_S),
                                                       headers={"User-Agent": f"AMPI/{__version__}"})
            try:
                async with session.get(url) as resp:
                    resp.raise_for_status()
                    chunks, size = [], 0
                    async for chunk in resp.content.iter_chunked(65536):
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise ValueError("answer too large")
                        chunks.append(chunk)
            finally:
                if own:
                    await session.close()
            tables = parse(json.loads(b"".join(chunks).decode("utf-8")), lang)
            data = {"source": url, "fetched": time.time(), **tables}
            await asyncio.to_thread(self._write, self._path(prefix, lang), data)
            self._tables[key] = data
            self._failed.pop(key, None)
            log.info("HMS texts for %s (%s): %d messages, %d errors", prefix, lang, len(tables["hms"]),
                     len(tables["error"]))
            return True
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            self._failed[key] = time.time()
            log.info("HMS texts for %s (%s) not loaded: %s", prefix, lang, exc)
            return False
        finally:
            self._loading.discard(key)

    @staticmethod
    def _write(path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.stem, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


TEXTS = HmsTexts()
