"""Stage C B13: the USB check names a halted board (old-firmware MINTEMP block) but stays ok."""

import pytest

from ampi import i18n, usb
from tests.test_usb import MARLIN, PORTS, FakePort

OLD_BLOCK = [
    "Error:0",
    ": Extruder switched off. MINTEMP triggered !",
    "Error:Printer stopped due to errors. Fix the error and use M999 to restart. "
    "(Temperature is reset. Set it after restarting)",
]


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AMPI_LANG", "en")
    i18n.set_language("en")


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(usb, "BOOT_S", 0.2)
    monkeypatch.setattr(usb, "QUIET_S", 0.05)
    monkeypatch.setattr(usb, "ANSWER_S", 0.2)
    monkeypatch.setattr(usb, "_held_elsewhere", lambda port: "free")


def test_usb_check_reports_the_halt_but_stays_ok(quick):
    result = usb.check_port("/dev/ttyUSB0", PORTS, lambda port, baud: FakePort(OLD_BLOCK, MARLIN))
    assert result["ok"] is True
    assert result["halted"] is True
    assert result["halt_reason"] == "mintemp"
    assert "answers on /dev/ttyUSB0" in result["message"]
    reason_en = ("The printer stopped because a temperature sensor reads below its minimum "
                 "(MINTEMP, affected: Nozzle). The sensor is probably unplugged, broken or missing.")
    assert result["message"].endswith(reason_en + " Fix this before the first print.")
    assert "Fix the cause first" not in result["message"]     # no recovery sentence in the check (item 6)


def test_usb_check_halt_suffix_is_exact_in_german(quick):
    i18n.set_language("de")
    result = usb.check_port("/dev/ttyUSB0", PORTS, lambda port, baud: FakePort(OLD_BLOCK, MARLIN))
    reason_de = ("Der Drucker hat angehalten, weil ein Temperaturfühler weniger als das Minimum meldet "
                 "(MINTEMP, betroffen: Düse). Der Fühler ist wahrscheinlich abgesteckt, defekt oder fehlt.")
    assert result["message"].endswith(reason_de + " Behebe das vor dem ersten Druck.")
    assert "Behebe zuerst die Ursache" not in result["message"]


def test_usb_check_without_a_halt_block_has_no_halt_fields(quick):
    result = usb.check_port("/dev/ttyUSB0", PORTS, lambda port, baud: FakePort(["echo:ready"], MARLIN))
    assert result["ok"] is True
    assert "halted" not in result and "halt_reason" not in result
