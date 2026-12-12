"""Shared test setup: most tests check German texts, so German is the default here.

Tests for English output switch explicitly with ``i18n.set_language("en")``.
"""

import pytest

from ampi import i18n


@pytest.fixture(autouse=True)
def german(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "de")   # "auto" in a fresh config then resolves to German, also on CI
    i18n.set_language("de")
    yield
    i18n.set_language("de")
