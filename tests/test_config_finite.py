"""Numbers JSON cannot carry (NaN, Infinity) never reach the stored settings.

Python's json reads and writes them, but the browser's JSON.parse rejects the whole document: one such value in a
request or a hand-edited config.json would break the settings page for good.
"""
import json

import pytest

from ampi import config
from ampi.config import Config, keep_plugin_fields, normalize_locks
from ampi.printers.demo import DEMO_PRINTERS

NOT_FINITE = (float("nan"), float("inf"), float("-inf"))


def strict(data) -> str:
    """The data as the browser would have to read it: an error for every value JSON does not know."""
    return json.dumps(data, allow_nan=False)


@pytest.mark.parametrize("value", NOT_FINITE)
def test_a_plugin_field_that_is_not_a_finite_number_is_dropped(value):
    out = keep_plugin_fields({"nozzle_mm": value, "heads": 2, "ratio": 0.5, "enclosed": True, "big": 1e300}, {})
    assert out == {"heads": 2, "ratio": 0.5, "enclosed": True, "big": 1e300}


def test_a_dropped_value_does_not_count_against_the_field_limit():
    raw = {"broken": float("nan"), **{f"feld_{i}": i for i in range(config.MAX_PLUGIN_FIELDS)}}
    kept = keep_plugin_fields(raw, {})
    assert list(kept) == [f"feld_{i}" for i in range(config.MAX_PLUGIN_FIELDS)]


def test_a_printer_of_a_building_block_keeps_only_finite_numbers():
    stored = config.normalize_printer({"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50",
                                       "nozzle_mm": float("nan"), "max_temp": float("inf"), "heads": 2}, set())
    assert "nozzle_mm" not in stored and "max_temp" not in stored and stored["heads"] == 2
    strict(stored)


@pytest.mark.parametrize("value", NOT_FINITE)
def test_the_demo_spool_swap_needs_a_finite_number_of_seconds(value):
    stored = config.normalize_printer(dict(DEMO_PRINTERS[1], spool_swap_s=value), set())
    assert "spool_swap_s" not in stored
    strict(stored)


@pytest.mark.parametrize("value", (*NOT_FINITE, "nan", "inf"))
def test_a_lock_with_a_time_that_is_not_finite_starts_at_zero(value):
    locks = normalize_locks({"p1": {"reason": "Wartung", "since": value}}, {"p1"})
    assert locks == {"p1": {"reason": "Wartung", "since": 0.0}}
    strict(locks)


def test_a_save_with_nan_in_the_request_stays_readable_for_the_browser(tmp_path):
    body = ('{"printers": [{"name": "Beispiel", "type": "beispiel", "host": "192.168.1.50", "nozzle_mm": NaN, '
            '"heads": 2}]}')
    cfg = Config(tmp_path / "config.json")
    cfg.update(json.loads(body))           # aiohttp's request.json() parses exactly like this
    strict(cfg.public())
    on_disk = (tmp_path / "config.json").read_text(encoding="utf-8")
    json.loads(on_disk, parse_constant=lambda name: pytest.fail(f"{name} in config.json"))
    assert cfg.data["printers"][0]["heads"] == 2 and "nozzle_mm" not in cfg.data["printers"][0]
