"""The print cost engine: settings, rates, price keys and the estimate."""

import math

import pytest

from ampi import cost_presets
from ampi.costs import (CURRENCIES, PER_ORDER, PER_PIECE, _nice, convert, demo_settings, estimate, money, normalize,
                        parse_ecb, price_key, printer_costs)

X1 = "Bambu Lab X1 Carbon"


def full_settings(**changes) -> dict:
    """Explicit EUR settings with round numbers; every value is stated, nothing comes from the demo data."""
    raw = {
        "currency": "EUR", "display_currency": "", "electricity_per_kwh": 0.30,
        "filament_per_kg": {"PLA": 20.0, "PETG-CF": 40.0}, "filament_default_per_kg": 25.0,
        "use_spool_prices": True, "printers": {}, "abrasive_factor": 3.0,
        "labour_per_h": 30.0, "prep_min": 10, "post_min": 5, "failure_pct": 10.0,
        "packaging": 0.5, "shipping": 0.0, "setup_fee": 0.0, "ai_per_check": 0.0,
        "markup_pct": 30.0, "vat_pct": 19.0, "minimum": 0.0, "small_business": False, "rounding": 0.1,
    }
    raw.update(changes)
    return normalize(raw)


def two_tools(**changes) -> dict:
    report = {"time_s": 7200, "bed_temp": 60, "slicer_cost": 2.5, "tools": [
        {"index": 0, "type": "PLA", "profile": "Bambu PLA Basic @BBL X1C", "used_g": 50},
        {"index": 1, "type": "PETG-CF", "profile": "", "used_g": 10},
    ]}
    report.update(changes)
    return report


def amounts(result: dict) -> dict:
    return {p["key"]: p["amount"] for p in result["positions"]}


def test_two_tools_every_position():
    # 2 h; X1 profile from cost_presets: 100 W, machine 0.18/h, wear 0.06/h (EUR)
    x1 = cost_presets.PRINTERS["x1"]
    r = estimate(two_tools(), full_settings(), model=X1)
    a = amounts(r)
    assert [p["key"] for p in r["positions"]] == ["filament", "electricity", "machine", "wear", "failure", "labour",
                                                  "packaging"]
    assert a["filament"] == 1.40                    # 50 g * 20/kg = 1.00 + 10 g * 40/kg = 0.40
    assert a["electricity"] == 0.06                 # 100 W / 1000 * 2 h * 0.30
    assert a["machine"] == 0.36                     # 2 h * 0.18
    assert a["wear"] == 0.36                        # PETG-CF is abrasive: 2 h * 0.06 * 3
    assert a["failure"] == 0.22                     # 10 % * (1.40 + 0.06 + 0.36 + 0.36) = 0.218
    assert a["labour"] == 7.50                      # (10 + 5) min / 60 * 30
    assert a["packaging"] == 0.50
    assert r["cost"] == 10.40                       # sum of the rounded positions
    assert r["markup"] == 3.12                      # 10.40 * 30 %
    assert r["gross"] == 16.10                      # 13.52 * 1.19 = 16.0888 -> up to 0.10
    assert r["net"] == 13.53                        # 16.10 / 1.19 = 13.5294
    assert r["vat"] == 2.57                         # 16.10 - 13.53
    assert money(r["net"] + r["vat"], "EUR") == r["gross"]
    assert r["per_piece"] == 16.10
    assert r["hours"] == 2.0 and r["grams"] == 60.0 and r["quantity"] == 1
    assert r["printer"] == {"key": "x1", "name": x1["name"], "custom": False}
    assert r["symbol"] == "€" and r["currency"] == "EUR" and r["settings_currency"] == "EUR"
    assert r["slicer_cost"] == 2.5 and r["notes"] == []
    wear = next(p for p in r["positions"] if p["key"] == "wear")
    assert wear["factor"] == 3.0 and wear["hours"] == 2.0 and wear["rate"] == x1["wear_per_h"]
    assert r["filaments"][0] == {"index": 0, "type": "PLA", "key": "PLA", "grams": 50.0, "per_kg": 20.0,
                                 "source": "list", "amount": 1.0}
    assert r["filaments"][1]["amount"] == 0.4 and r["filaments"][1]["source"] == "list"


def test_quantity_three():
    r = estimate(two_tools(), full_settings(), model=X1, quantity=3)
    a = amounts(r)
    assert a["filament"] == 4.20                    # 1.40 * 3
    assert a["electricity"] == 0.18                 # 0.06 * 3
    assert a["machine"] == 1.08                     # 0.36 * 3
    assert a["wear"] == 1.08                        # 0.36 * 3
    assert a["failure"] == 0.65                     # 10 % * 6.54 = 0.654
    assert a["labour"] == 12.50                     # (10 + 3 * 5) min / 60 * 30
    assert a["packaging"] == 0.50                   # once per order
    assert r["cost"] == 20.19                       # 4.20 + 0.18 + 1.08 + 1.08 + 0.65 + 12.50 + 0.50
    assert r["markup"] == 6.06                      # 20.19 * 30 % = 6.057
    assert r["gross"] == 31.30                      # 26.25 * 1.19 = 31.2375 -> up to 0.10
    assert r["per_piece"] == 10.43                  # 31.30 / 3 = 10.4333
    assert r["quantity"] == 3


def test_small_business_has_no_vat():
    r = estimate(two_tools(), full_settings(small_business=True), model=X1)
    assert r["vat_pct"] == 0 and r["vat"] == 0 and r["small_business"] is True
    assert r["gross"] == 13.60                      # 13.52 rounded up to 0.10
    assert r["net"] == r["gross"]


def test_minimum_price():
    report = {"time_s": 600, "bed_temp": 60, "tools": [{"index": 0, "type": "PLA", "profile": "", "used_g": 5}]}
    settings = full_settings(minimum=10.0, markup_pct=0.0, vat_pct=0.0, prep_min=0, post_min=0, packaging=0)
    r = estimate(report, settings, model=X1)
    assert r["cost"] == 0.16                        # 0.10 filament + 0.01 failure + 0.05 machine (10 min * 0.10/h)
    assert r["markup"] == 0.0
    assert r["gross"] == 10.00                      # minimum 10.00 beats 0.16
    assert r["net"] == 10.00


def test_display_currency_usd():
    settings = full_settings(display_currency="USD")
    rates = settings["rates"]
    r = estimate(two_tools(), settings, model=X1)
    usd = rates["USD"]

    def conv(amount: float) -> float:
        return money(amount * usd, "USD")

    a = amounts(r)
    assert r["currency"] == "USD" and r["symbol"] == "$" and r["settings_currency"] == "EUR"
    assert a["filament"] == conv(1.40)              # 1.40 EUR * 1.0704 = 1.4986
    assert a["electricity"] == conv(0.06)           # 0.0642
    assert a["machine"] == conv(0.36)               # 0.3853
    assert a["wear"] == conv(0.36)
    assert a["labour"] == conv(7.50)                # 8.028
    assert a["packaging"] == conv(0.50)             # 0.5352
    electricity = next(p for p in r["positions"] if p["key"] == "electricity")
    assert electricity["rate"] == 0.3211            # 0.30 * 1.0704
    assert r["filaments"][0]["per_kg"] == conv(20.0)    # 21.408
    assert r["cost"] == money(sum(a.values()), "USD")
    # 1.50 + 0.06 + 0.39 + 0.39 + 0.23 + 8.03 + 0.54 = 11.14 -> markup 11.14 * 30 % = 3.342 -> 3.34,
    # base 14.48, * 1.19 = 17.2312 -> up to 0.10 = 17.30; net 17.30 / 1.19 = 14.5378
    assert a["filament"] == 1.50 and a["machine"] == 0.39 and a["labour"] == 8.03 and a["failure"] == 0.23
    assert r["cost"] == 11.14 and r["markup"] == 3.34 and r["gross"] == 17.30 and r["net"] == 14.54
    assert r["vat"] == money(17.30 - 14.54, "USD")


def test_spool_price_and_default_price():
    report = {"time_s": 3600, "bed_temp": 60, "tools": [
        {"index": 0, "type": "PLA", "profile": "", "used_g": 100},
        {"index": 1, "type": "WOOD", "profile": "", "used_g": 100},
        {"index": 2, "type": "WOOD", "profile": "Generic Wood", "used_g": 100},
    ]}
    r = estimate(report, full_settings(), model=X1, spool_prices={0: 15.0})
    assert r["filaments"][0]["source"] == "spool" and r["filaments"][0]["per_kg"] == 15.0
    assert r["filaments"][0]["amount"] == 1.50      # 100 g * 15/kg
    assert r["filaments"][1]["source"] == "default" and r["filaments"][1]["per_kg"] == 25.0
    assert r["filaments"][2]["source"] == "default"
    assert r["notes"] == ["Kein Preis für WOOD: Es gilt der Standardpreis pro kg."]   # once per material, German
    from ampi import i18n
    i18n.set_language("en")
    try:
        notes = estimate(report, full_settings(), model=X1)["notes"]
    finally:
        i18n.set_language("de")
    assert notes == ["No price for WOOD: the default price per kg is used."]
    r = estimate(report, full_settings(use_spool_prices=False), model=X1, spool_prices={0: 15.0})
    assert r["filaments"][0]["source"] == "list" and r["filaments"][0]["amount"] == 2.00    # 100 g * 20/kg


def test_hot_bed_and_printer_override():
    x1 = cost_presets.PRINTERS["x1"]
    hot = two_tools(bed_temp=100)
    r = estimate(hot, full_settings(), model=X1)
    electricity = next(p for p in r["positions"] if p["key"] == "electricity")
    assert electricity["watts"] == x1["power_w_hot"]
    assert electricity["amount"] == money(x1["power_w_hot"] / 1000 * 2 * 0.30, "EUR")
    settings = full_settings(printers={"x1": {"power_w": 200.0, "power_w_hot": 300.0}})
    r = estimate(hot, settings, printer_id="p1", model=X1)
    assert r["printer"]["custom"] is False and r["printer"]["key"] == "x1"    # override is for x1, not p1
    electricity = next(p for p in r["positions"] if p["key"] == "electricity")
    assert electricity["watts"] == x1["power_w_hot"]
    r = estimate(hot, settings, printer_id="x1", model=X1)
    assert r["printer"]["custom"] is True
    electricity = next(p for p in r["positions"] if p["key"] == "electricity")
    assert electricity["watts"] == 300.0            # override replaces the hot power (single fields)
    assert electricity["amount"] == 0.18            # 300 W / 1000 * 2 h * 0.30
    r = estimate(hot, full_settings(), printer_id="x1", model=X1)
    assert r["printer"]["custom"] is False          # no override in the demo-free settings
    r = estimate(two_tools(), full_settings(), model="Unknown Printer 9000")
    assert r["printer"] == {"key": "", "name": cost_presets.PRINTER_DEFAULT["name"], "custom": False}
    machine = next(p for p in r["positions"] if p["key"] == "machine")
    assert machine["rate"] == cost_presets.PRINTER_DEFAULT["machine_per_h"]


def test_printer_costs_profile_and_conversion():
    p = printer_costs(full_settings(), "p1", X1)
    assert p["power_w"] == cost_presets.PRINTERS["x1"]["power_w"] and p["custom"] is False
    settings = full_settings(currency="USD")
    p = printer_costs(settings, "", X1)
    assert p["machine_per_h"] == cost_presets.PRINTERS["x1"]["machine_per_h"] * settings["rates"]["USD"]
    settings = full_settings(printers={"p1": {"machine_per_h": 2.0, "wear_per_h": 0.5}})
    p = printer_costs(settings, "p1", X1)
    assert p["machine_per_h"] == 2.0 and p["wear_per_h"] == 0.5 and p["custom"] is True


def test_abrasive_wear():
    plain = {"time_s": 3600, "bed_temp": 60, "tools": [{"index": 0, "type": "PLA", "profile": "", "used_g": 10}]}
    r = estimate(plain, full_settings(), model=X1)
    wear = next(p for p in r["positions"] if p["key"] == "wear")
    assert wear["factor"] == 1.0
    assert wear["amount"] == cost_presets.PRINTERS["x1"]["wear_per_h"]    # 1 h, no multiplier
    glass = {"time_s": 3600, "bed_temp": 60, "tools": [{"index": 0, "type": "PA6-GF", "profile": "", "used_g": 10}]}
    r = estimate(glass, full_settings(), model=X1)
    wear = next(p for p in r["positions"] if p["key"] == "wear")
    assert wear["factor"] == 3.0
    assert wear["amount"] == money(cost_presets.PRINTERS["x1"]["wear_per_h"] * 3, "EUR")


def test_ai_checks():
    report = {"time_s": 5400, "bed_temp": 60, "tools": [{"index": 0, "type": "PLA", "profile": "", "used_g": 10}]}
    r = estimate(report, full_settings(ai_per_check=0.01), model=X1, ai_interval_s=600)
    ai = next(p for p in r["positions"] if p["key"] == "ai")
    assert ai["checks"] == 9                        # ceil(5400 / 600)
    assert ai["amount"] == 0.09                     # 9 * 0.01
    assert ai["rate"] == 0.01
    r = estimate(report, full_settings(ai_per_check=0.01), model=X1, ai_interval_s=1000)
    assert next(p for p in r["positions"] if p["key"] == "ai")["checks"] == 6      # ceil(5.4)
    assert "ai" not in amounts(estimate(report, full_settings(ai_per_check=0.01), model=X1))
    assert "ai" not in amounts(estimate(report, full_settings(), model=X1, ai_interval_s=600))


def test_missing_time_and_weight():
    report = {"bed_temp": 60, "tools": [{"index": 0, "type": "PLA", "profile": "", "used_g": 50},
                                        {"index": 1, "type": "PETG", "profile": "", "used_g": None}]}
    r = estimate(report, full_settings(), model=X1)
    a = amounts(r)
    assert a["electricity"] == 0 and a["machine"] == 0 and a["wear"] == 0
    assert a["filament"] == 1.0                     # 50 g * 20/kg
    assert r["hours"] == 0
    assert r["notes"] == ["Die Datei nennt keine Druckzeit: Strom, Maschine und Verschleiß fehlen.",
                          "Filament 2 nennt kein Gewicht."]


def test_normalize_rules():
    base = full_settings()
    s = normalize({"unknown": 1, "labour_per_h": "12,5", "packaging": "0.25", "vat_pct": 500, "failure_pct": -3,
                   "abrasive_factor": 0.5, "rounding": 0.07, "currency": "XXX", "small_business": "yes",
                   "printers": {"p1": {"power_w": 6000, "wear_per_h": "0,5"}, "p2": {}}}, base)
    assert "unknown" not in s
    assert s["labour_per_h"] == 12.5 and s["packaging"] == 0.25
    assert s["vat_pct"] == 100 and s["failure_pct"] == 0 and s["abrasive_factor"] == 1.0
    assert s["rounding"] == 0.05                    # nearest allowed step of 0.07
    assert s["currency"] == "EUR"                   # unknown currency keeps the current one
    assert s["small_business"] is False             # wrong type keeps the old value
    assert s["printers"] == {"p1": {"power_w": 5000.0, "wear_per_h": 0.5}}   # clamped, empty printer dropped
    assert normalize({"labour_per_h": True, "prep_min": "abc", "packaging": None}, base)["labour_per_h"] == 30.0
    assert normalize("garbage", base) == base
    assert normalize(None)["currency"] == "EUR"
    assert normalize({"currency": "USD"})["currency"] == "USD"
    assert normalize({"currency": "XXX"})["currency"] == "EUR"
    assert normalize({"rounding": 7})["rounding"] == 5.0
    assert normalize({"rounding": 0})["rounding"] == 0.0
    rates = normalize({"rates": {"USD": -1, "GBP": 0.8, "date": 5}}, None)["rates"]
    assert rates["USD"] == cost_presets.RATES["USD"] and rates["GBP"] == 0.8 and rates["EUR"] == 1.0
    assert isinstance(rates["date"], str)
    assert all(rates[c] > 0 for c in CURRENCIES)
    table = normalize({"filament_per_kg": {"pla": 22, "X" * 30: 1, "BAD": "x"}}, base)["filament_per_kg"]
    assert table["PLA"] == 22.0 and table["PETG-CF"] == 40.0 and "BAD" not in table and "X" * 30 not in table


def test_demo_settings_currencies():
    keys = set(full_settings())
    eur = demo_settings("EUR")
    assert set(eur) == keys and eur["currency"] == "EUR"
    assert eur["filament_per_kg"] == cost_presets.FILAMENT["EUR"]
    assert eur["electricity_per_kwh"] == cost_presets.REGION["EUR"]["electricity_per_kwh"]
    assert eur["vat_pct"] == cost_presets.REGION["EUR"]["vat_pct"]
    assert eur["rounding"] == cost_presets.GENERAL["rounding"]
    assert eur["printers"] == {} and eur["use_spool_prices"] is True and eur["display_currency"] == ""
    assert eur["rates"] == {"date": cost_presets.RATES_DATE, **cost_presets.RATES}
    for cur in ("USD", "GBP", "CHF", "JPY"):
        s = demo_settings(cur)
        assert set(s) == keys and s["currency"] == cur
        assert s["electricity_per_kwh"] == cost_presets.REGION[cur]["electricity_per_kwh"]
        assert s["vat_pct"] == cost_presets.REGION[cur]["vat_pct"]
        assert s["labour_per_h"] == _nice(cost_presets.GENERAL["labour_per_h"] * cost_presets.RATES[cur])
    assert demo_settings("JPY")["rounding"] == 10
    assert demo_settings("CHF")["rounding"] == cost_presets.GENERAL["rounding"]
    assert demo_settings("CHF")["filament_per_kg"]["PLA"] == _nice(
        cost_presets.FILAMENT["EUR"]["PLA"] * cost_presets.RATES["CHF"])
    assert demo_settings("CHF")["filament_default_per_kg"] == _nice(
        cost_presets.FILAMENT_DEFAULT["EUR"] * cost_presets.RATES["CHF"])
    if "USD" in cost_presets.FILAMENT:
        assert demo_settings("USD")["filament_per_kg"] == cost_presets.FILAMENT["USD"]
    else:
        assert demo_settings("USD")["filament_per_kg"]["PLA"] == _nice(
            cost_presets.FILAMENT["EUR"]["PLA"] * cost_presets.RATES["USD"])
    assert demo_settings("XXX")["currency"] == "EUR"
    assert demo_settings("JPY")["labour_per_h"] == 3500.0      # 20 EUR * 173.42 = 3468.4 -> two digits
    assert demo_settings("JPY")["packaging"] == _nice(cost_presets.GENERAL["packaging"] * cost_presets.RATES["JPY"])


@pytest.mark.parametrize("type_, profile, key", [
    ("PLA", "", "PLA"),
    ("PLA", "Bambu PLA Matte", "PLA-MATTE"),
    ("PLA", "Bambu PLA Silk", "PLA-SILK"),
    ("PLA+", "", "PLA-PLUS"),
    ("PLA", "eSUN PLA+", "PLA-PLUS"),
    ("PLA-CF", "", "PLA-CF"),
    ("PETG", "", "PETG"),
    ("PETG", "Generic PETG HF", "PETG-HF"),
    ("PETG-HF", "", "PETG-HF"),
    ("PETG-CF", "", "PETG-CF"),
    ("PET-CF", "", "PET-CF"),
    ("PAHT-CF", "", "PA-CF"),
    ("PA6-GF", "", "PA-CF"),
    ("PA", "", "PA"),
    ("TPU", "", "TPU"),
    ("TPE", "", "TPU"),
    ("ABS", "", "ABS"),
    ("ASA", "", "ASA"),
    ("PC", "", "PC"),
    ("PCTG", "", "PCTG"),
    ("PVA", "", "PVA"),                             # water-soluble: the PVA price, not breakaway support
    ("BVOH", "Generic BVOH", "PVA"),
    ("PVA", "Bambu Support for PVA", "PVA"),
    ("PLA-S", "", "SUPPORT"),
    ("PLA", "Support for PLA", "SUPPORT"),
    ("HIPS", "", "HIPS"),
    ("PP", "", "PP"),
    ("", "", ""),
    ("WOOD", "", ""),
])
def test_price_key(type_, profile, key):
    assert price_key(type_, profile) == key


def test_convert_and_money():
    rates = cost_presets.RATES
    assert convert(10, "EUR", "USD", rates) == pytest.approx(10 * rates["USD"])
    assert convert(10, "EUR", "EUR", rates) == 10
    back = convert(convert(7.5, "EUR", "JPY", rates), "JPY", "EUR", rates)
    assert back == pytest.approx(7.5)
    assert convert(1, "EUR", "USD", {}) == pytest.approx(rates["USD"])     # missing rate -> cost_presets
    with pytest.raises(ValueError):
        convert(1, "EUR", "XYZ", rates)
    with pytest.raises(ValueError):
        convert(1, "XYZ", "EUR", rates)
    assert money(2.675, "EUR") == 2.68 and money(1.005, "EUR") == 1.01
    assert money(1234.5, "JPY") == 1235 and money(1234.4, "JPY") == 1234


ECB = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"
                 xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <gesmes:subject>Reference rates</gesmes:subject>
  <gesmes:Sender><gesmes:name>European Central Bank</gesmes:name></gesmes:Sender>
  <Cube>
    <Cube time="2026-12-16">
      <Cube currency="USD" rate="1.0704"/>
      <Cube currency="JPY" rate="173.42"/>
      <Cube currency="XYZ" rate="9.99"/>
    </Cube>
  </Cube>
</gesmes:Envelope>
"""


def test_parse_ecb():
    rates = parse_ecb(ECB)
    assert rates == {"date": "2026-12-16", "EUR": 1.0, "USD": 1.0704, "JPY": 173.42}
    with pytest.raises(ValueError, match="Die Wechselkurse konnten nicht gelesen werden."):
        parse_ecb("<not xml")
    with pytest.raises(ValueError):
        parse_ecb('<Cube xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref"><Cube time="2026-12-16"/></Cube>')
    with pytest.raises(ValueError):
        parse_ecb('<Cube><Cube><Cube currency="USD" rate="1.07"/></Cube></Cube>')


def test_positions_always_include_core_keys():
    r = estimate({"time_s": 0, "tools": []}, full_settings(), model=X1)
    keys = [p["key"] for p in r["positions"]]
    assert keys[:4] == ["filament", "electricity", "machine", "wear"]
    assert "packaging" in keys and "shipping" not in keys and "setup" not in keys   # zero positions are left out
    assert "failure" not in keys and "labour" in keys
    assert set(PER_PIECE) == {"filament", "electricity", "machine", "wear", "ai", "failure"}
    assert set(PER_ORDER) == {"packaging", "shipping", "setup"}
    assert math.isclose(r["cost"], sum(p["amount"] for p in r["positions"]), abs_tol=0.005)


# --- Review findings (rounding currency, bounds per currency, odd input, minimum) ---

def test_the_rounding_step_follows_the_shown_currency():
    # JPY prices with a 10-yen step shown in USD: 10 JPY is about 0.058 USD, so the step becomes 0.05 USD, not 10 USD
    result = estimate(two_tools(), demo_settings("JPY"), model=X1, currency="USD")
    gross, base = result["gross"], result["cost"] + result["markup"]
    assert abs(gross / 0.05 - round(gross / 0.05)) < 1e-6
    assert base * (1 + result["vat_pct"] / 100) <= gross < base * (1 + result["vat_pct"] / 100) + 0.05
    # 0.10 EUR shown in USD: 0.107 USD comes down to a 0.10 step
    result = estimate(two_tools(), full_settings(rounding=0.1), model=X1, currency="USD")
    assert abs(result["gross"] * 10 - round(result["gross"] * 10)) < 1e-6


def test_no_rounding_rounds_half_up_to_the_cent():
    result = estimate(two_tools(), full_settings(rounding=0), model=X1)
    assert result["gross"] == money((result["cost"] + result["markup"]) * 1.19, "EUR")


def test_demo_prices_survive_their_own_check_in_every_currency():
    for cur in CURRENCIES:
        demo = demo_settings(cur)
        assert normalize(demo) == demo, cur
    # 80 EUR/kg PA-CF in yen is about 13,900: no cap made for euros cuts it down
    pa_cf = cost_presets.FILAMENT["EUR"]["PA-CF"] * cost_presets.RATES["JPY"]
    assert demo_settings("JPY")["filament_per_kg"]["PA-CF"] == _nice(pa_cf)
    assert normalize({"minimum": 1734.2, "packaging": 1734.2}, demo_settings("JPY"))["minimum"] == 1734.2


def test_exchange_rates_out_of_range_are_ignored():
    before = full_settings()["rates"]
    rates = normalize({"rates": {"USD": 1e308, "GBP": 0, "CHF": -1}}, full_settings())["rates"]
    assert rates["USD"] == before["USD"] and rates["GBP"] == before["GBP"] and rates["CHF"] == before["CHF"]


def test_odd_reports_are_priced_without_crashing():
    report = {"time_s": 1e308, "tools": [None, "PLA", {"index": "x", "type": "PLA", "used_g": 1e308}]}
    result = estimate(report, full_settings(), model=X1)
    assert result["hours"] <= 1e7 / 3600 + 0.01 and result["grams"] <= 1e6
    assert estimate({"tools": "PLA"}, full_settings())["filaments"] == []


def test_an_emptied_printer_field_removes_the_override():
    settings = normalize({"printers": {"u1": {"machine_per_h": 0.5, "power_w": 90}}}, full_settings())
    settings = normalize({"printers": {"u1": {"machine_per_h": None, "power_w": 90}}}, settings)
    assert settings["printers"] == {"u1": {"power_w": 90.0}}
    assert normalize({"printers": {"u1": {"power_w": ""}}}, settings)["printers"] == {}


def test_the_minimum_price_is_reported():
    # labour alone is 15 min × 30 €/h = 7.50 €; with markup the order stays below 20 €
    result = estimate(two_tools(time_s=60), full_settings(minimum=20), model=X1)
    assert result["minimum_applied"] and result["minimum"] == 20.0 and result["net"] >= 20.0
    assert not estimate(two_tools(), full_settings(), model=X1)["minimum_applied"]
