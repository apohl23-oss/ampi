"""Shared test setup: most tests check German texts, so German is the default here.

Tests for English output switch explicitly with ``i18n.set_language("en")``.
"""

from pathlib import Path

import pytest

from ampi import i18n
from ampi import updater


@pytest.fixture(autouse=True)
def german(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "de")   # "auto" in a fresh config then resolves to German, also on CI
    i18n.set_language("de")
    yield
    i18n.set_language("de")


@pytest.fixture(autouse=True)
def never_update_this_checkout(monkeypatch):
    """No test may install an update into the real AMPI source tree it runs from (every Hub has an Updater for
    it): the steps that change files refuse that folder. Tests use updaters on temporary folders instead."""
    real = updater.ROOT.resolve()

    def guard(step):
        def guarded(self, *args, **kwargs):
            if Path(self.root).resolve() == real:
                raise AssertionError(f"a test tried to run {step.__name__} on the real AMPI checkout")
            return step(self, *args, **kwargs)
        return guarded
    for name in ("_apply_git", "_apply_source", "_apply_pip", "_apply_windows", "_pip_editable"):
        monkeypatch.setattr(updater.Updater, name, guard(getattr(updater.Updater, name)))


@pytest.fixture(autouse=True)
def no_hms_texts_from_bambu(monkeypatch):
    """No test may ask Bambu Lab for HMS texts: every Hub configures the shared store, so it stays without a folder
    (nothing is loaded). Tests of the texts use stores of their own with a made-up answer."""
    from ampi.printers import bambu_hms

    monkeypatch.setattr(bambu_hms, "TEXTS", bambu_hms.HmsTexts())
    monkeypatch.setattr(bambu_hms.TEXTS, "configure", lambda directory, enabled=True: None)
