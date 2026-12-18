"""Translations for server-side texts (announcements, events, findings, errors).

Source strings in the code are English and wrapped in ``tr()``. Other languages live in
``ampi/locales/<lang>.json`` as ``{"English source": "translation"}``; missing entries fall back to English.
Placeholders use ``str.format`` syntax: ``tr("{name}: print finished.", name=...)``.
"""

from __future__ import annotations

import configparser
import json
import locale
import os
import sys
from pathlib import Path

LOCALES = Path(__file__).resolve().parent / "locales"
SUPPORTED = ("en", "de")
LANGUAGE_NAMES = {"en": "English", "de": "Deutsch"}
SETUP_FILE = "ampi-setup.ini"        # the Windows installer writes it next to ampi.exe (packaging/windows/ampi.iss)

_catalogs: dict[str, dict[str, str]] = {}


def _system_language() -> str:
    for value in (os.environ.get("LC_ALL"), os.environ.get("LANG"), (locale.getlocale()[0] or "")):
        code = (value or "").lower()[:2]
        if code in SUPPORTED:
            return code
    return "en"


def _setup_language() -> str:
    """The language the Windows installer ran in; empty when this AMPI was not installed by it."""
    if not getattr(sys, "frozen", False):
        return ""
    parser = configparser.ConfigParser()
    try:
        parser.read(Path(sys.executable).resolve().parent / SETUP_FILE, encoding="utf-8")
    except (OSError, UnicodeDecodeError, configparser.Error):
        return ""
    return parser.get("setup", "language", fallback="")


def resolve(setting: str | None) -> str:
    """Language code: an explicit setting ("en"/"de") wins; "auto" uses AMPI_LANG, then the language the
    Windows installer ran in, then the system locale."""
    for value in (setting, os.environ.get("AMPI_LANG"), _setup_language()):
        code = (value or "").strip().lower()[:2]
        if code in SUPPORTED:
            return code
    return _system_language()


_current = resolve(None)


def set_language(setting: str | None) -> str:
    global _current
    _current = resolve(setting)
    return _current


def get_language() -> str:
    return _current


def catalog(lang: str) -> dict[str, str]:
    if lang == "en":
        return {}
    if lang not in _catalogs:
        path = LOCALES / f"{lang}.json"
        try:
            _catalogs[lang] = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            _catalogs[lang] = {}
    return _catalogs[lang]


def _translate(text: str, params: dict) -> str:
    if _current != "en":
        text = catalog(_current).get(text, text)
    return text.format(**params) if params else text


def tr(text: str, **params) -> str:
    """Translate an English source string into the current language and fill in placeholders."""
    return _translate(text, params)


def N_(text: str) -> str:
    """Mark a source string for the catalog without translating it yet.

    For module-level constants, which must not be translated at import time. Translate them where they
    are used with ``tr_marked()``. The catalog test checks ``N_()`` strings just like ``tr()`` strings.
    """
    return text


def tr_marked(text: str, **params) -> str:
    """Like ``tr()``, but for a source string held in a variable (one that was marked with ``N_()``)."""
    return _translate(text, params)
