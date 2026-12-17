"""Print cost engine: settings, exchange rates and the estimate of one print job.

All money in a settings dict is in ``settings["currency"]``. The demo values live in ``cost_presets`` (in euros for
printers and general costs); this module converts them, validates user input and computes the price of a print.
No I/O here: the caller fetches the ECB file and passes its text to ``parse_ecb()``.
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from decimal import ROUND_HALF_UP, Decimal

from . import cost_presets
from .cost_presets import CURRENCIES, DECIMALS, HOT_BED_C, PRINTER_DEFAULT, PRINTERS, RATES, RATES_DATE, REGION
from .cost_presets import SYMBOLS
from .gcode_check import model_key
from .i18n import tr

__all__ = [
    "CURRENCIES", "PER_PIECE", "PER_ORDER", "demo_settings", "normalize", "convert", "money", "price_key",
    "printer_costs", "estimate", "parse_ecb",
]

PER_PIECE = ("filament", "electricity", "machine", "wear", "ai", "failure")
PER_ORDER = ("packaging", "shipping", "setup")

ROUNDING_STEPS = (0.0, 0.01, 0.05, 0.1, 0.5, 1.0, 5.0, 10.0)
PRINTER_FIELDS = ("power_w", "power_w_hot", "machine_per_h", "wear_per_h")
RATE_RANGE = (1e-4, 1e6)            # units per euro that make sense for any currency
MAX_TIME_S = 1e7                    # about 115 days
MAX_GRAMS = 1e6


def _nice(x: float) -> float:
    """Round to two significant digits (21.41 -> 21, 0.5354 -> 0.54, 107 -> 110)."""
    if not x:
        return 0.0
    return float(f"{x:.2g}")


def _num(value: object) -> float | None:
    """A finite float from a number or a string with comma or dot decimals, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip().replace(" ", "").replace("\u00a0", "").replace(",", ".")
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _clamp(value: float, low: float, high: float) -> float:
    return min(max(value, low), high)


def _money_value(value: object, low: float = 0.0, high: float = 1000.0) -> float | None:
    number = _num(value)
    return None if number is None else _clamp(number, low, high)


def convert(amount: float, src: str, dst: str, rates: dict) -> float:
    """Convert between currencies; rates are units per euro."""
    if src not in CURRENCIES or dst not in CURRENCIES:
        raise ValueError(f"Unknown currency: {src if src not in CURRENCIES else dst}")
    if src == dst:
        return amount
    table = rates or {}

    def rate(code: str) -> float:
        value = _num(table.get(code))
        if value is None or value <= 0:
            value = RATES[code]
        return value

    return amount / rate(src) * rate(dst)


def money(amount: float, currency: str) -> float:
    """Round half up to the decimals of the currency."""
    decimals = DECIMALS.get(currency, 2)
    quantum = Decimal(1).scaleb(-decimals)
    return float(Decimal(repr(float(amount))).quantize(quantum, rounding=ROUND_HALF_UP))


def price_key(type_: str, profile: str = "") -> str:
    """Map a filament type and slicer profile to a key of the price table ("" when unknown)."""
    type_ = type_ or ""
    text = f"{type_} {profile or ''}".upper()
    t = type_.upper().strip()
    if t.startswith(("PVA", "BVOH")):              # water-soluble support: priced like PVA
        return "PVA"
    if "SUPPORT" in text or t.endswith("-S"):      # breakaway support such as "Support for PLA" (PLA-S)
        return "SUPPORT"
    fibre = any(mark in text for mark in ("-CF", " CF", "CF ", "-GF", " GF")) or t.endswith(("CF", "GF"))
    if fibre:
        base = t[:2]
        if base == "PL":
            return "PLA-CF"
        if base == "PE" and t.startswith("PETG"):
            return "PETG-CF"
        if base == "PE":
            return "PET-CF"
        return "PA-CF"
    if t.startswith("PLA"):
        if "SILK" in text:
            return "PLA-SILK"
        if "MATTE" in text:
            return "PLA-MATTE"
        if "PLA+" in text or "PLA PRO" in text or "TOUGH" in text:
            return "PLA-PLUS"
        return "PLA"
    if t.startswith("PETG"):
        if "HF" in text.replace("-", " ").replace("_", " ").split():
            return "PETG-HF"
        return "PETG"
    if t.startswith(("TPU", "TPE")):
        return "TPU"
    if t.startswith("PCTG"):
        return "PCTG"
    if t.startswith("PC"):
        return "PC"
    if t.startswith(("PA", "NYLON")):
        return "PA"
    for name in ("ABS", "ASA", "HIPS"):
        if t.startswith(name):
            return name
    if t == "PP" or t.startswith(("PP-", "PP ")):
        return "PP"
    return ""


def demo_settings(currency: str = "EUR") -> dict:
    """A complete settings dict with the demo values for that currency."""
    cur = currency if currency in CURRENCIES else "EUR"
    general = cost_presets.GENERAL

    def conv(amount: float) -> float:
        return _nice(convert(amount, "EUR", cur, RATES))

    if cur in cost_presets.FILAMENT:
        filament = dict(cost_presets.FILAMENT[cur])
    else:
        filament = {key: _nice(convert(value, "EUR", cur, RATES))
                    for key, value in cost_presets.FILAMENT["EUR"].items()}
    if cur in cost_presets.FILAMENT_DEFAULT:
        filament_default = cost_presets.FILAMENT_DEFAULT[cur]
    else:
        filament_default = _nice(convert(cost_presets.FILAMENT_DEFAULT["EUR"], "EUR", cur, RATES))
    region = REGION.get(cur)
    if region is None:
        region = {"electricity_per_kwh": convert(REGION["EUR"]["electricity_per_kwh"], "EUR", cur, RATES),
                  "vat_pct": 0.0}
    settings = {
        "currency": cur,
        "display_currency": "",
        "rates": {"date": RATES_DATE, **RATES},
        "electricity_per_kwh": region["electricity_per_kwh"],
        "filament_per_kg": filament,
        "filament_default_per_kg": filament_default,
        "use_spool_prices": True,
        "printers": {},
        "abrasive_factor": general["abrasive_factor"],
        "labour_per_h": conv(general["labour_per_h"]),
        "prep_min": general["prep_min"],
        "post_min": general["post_min"],
        "failure_pct": general["failure_pct"],
        "packaging": conv(general["packaging"]),
        "shipping": conv(general["shipping"]),
        "setup_fee": conv(general["setup_fee"]),
        "ai_per_check": conv(general["ai_per_check"]),
        "markup_pct": general["markup_pct"],
        "vat_pct": region["vat_pct"],
        "minimum": conv(general["minimum"]),
        "small_business": False,
        "rounding": 10.0 if cur == "JPY" else 1.0 if cur in ("CZK", "DKK", "SEK", "NOK") else general["rounding"],
    }
    return _normalize(settings, {})


def _clean_rates(raw: object, current: dict) -> dict:
    rates = dict(current) if isinstance(current, dict) else {}
    if isinstance(raw, dict):
        for code, value in raw.items():
            if code == "date":
                if isinstance(value, str):
                    rates["date"] = value
            elif code in CURRENCIES:
                number = _num(value)
                if number is not None and RATE_RANGE[0] <= number <= RATE_RANGE[1]:
                    rates[code] = number
    for code in CURRENCIES:
        number = _num(rates.get(code))
        rates[code] = number if number is not None and RATE_RANGE[0] <= number <= RATE_RANGE[1] else RATES[code]
    rates["EUR"] = 1.0
    if not isinstance(rates.get("date"), str):
        rates["date"] = RATES_DATE
    return rates


def _clean_filament(raw: object, current: dict, scale: float = 1.0) -> dict:
    table = dict(current) if isinstance(current, dict) else {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if not isinstance(key, str):
                continue
            name = key.strip().upper()
            if not name or len(name) > 20:
                continue
            number = _money_value(value, 0.0, 10000.0 * scale)
            if number is not None:
                table[name] = number
    return table


def _clean_printers(raw: object, current: dict, scale: float = 1.0) -> dict:
    """Per-printer overrides; a field sent empty (None or "") removes that override."""
    table = {k: dict(v) for k, v in current.items() if isinstance(v, dict)} if isinstance(current, dict) else {}
    if not isinstance(raw, dict):
        return table
    for printer_id, values in raw.items():
        if not isinstance(printer_id, str) or not isinstance(values, dict):
            continue
        entry = dict(table.get(printer_id, {}))
        for field in PRINTER_FIELDS:
            if field not in values:
                continue
            if values[field] is None or values[field] == "":
                entry.pop(field, None)
                continue
            high = 5000.0 if field.startswith("power") else 1000.0 * scale
            number = _money_value(values[field], 0.0, high)
            if number is not None:
                entry[field] = number
        if entry:
            table[printer_id] = entry
        else:
            table.pop(printer_id, None)
    return table


def normalize(raw: object, current: dict | None = None) -> dict:
    """Validate user input on top of ``current`` (or the demo settings); never raises."""
    try:
        return _normalize(raw, current)
    except Exception:      # user input must never break the caller
        if current is not None:
            return {k: (dict(v) if isinstance(v, dict) else v) for k, v in current.items()}
        return demo_settings("EUR")


def _normalize(raw: object, current: dict | None) -> dict:
    if current is not None:
        start = {k: (dict(v) if isinstance(v, dict) else v) for k, v in current.items()}
    else:
        currency = raw.get("currency") if isinstance(raw, dict) else None
        start = demo_settings(currency if isinstance(currency, str) else "EUR")
    if not isinstance(raw, dict):
        return start
    s = start

    currency = raw.get("currency")
    if isinstance(currency, str) and currency.strip().upper() in CURRENCIES:
        s["currency"] = currency.strip().upper()
    elif "currency" in raw and current is None:
        s["currency"] = "EUR"
    display = raw.get("display_currency")
    if isinstance(display, str):
        code = display.strip().upper()
        s["display_currency"] = code if code in CURRENCIES else ""

    s["rates"] = _clean_rates(raw.get("rates"), s.get("rates") or {})
    # Upper bounds are meant in euros: a currency with many units per euro (JPY, CZK …) gets them in proportion
    scale = max(1.0, s["rates"].get(s.get("currency") or "EUR", 1.0))
    number = _num(raw.get("electricity_per_kwh"))
    if number is not None:
        s["electricity_per_kwh"] = _clamp(number, 0.0, 1000.0 * scale)
    s["filament_per_kg"] = _clean_filament(raw.get("filament_per_kg"), s.get("filament_per_kg") or {}, scale)
    number = _money_value(raw.get("filament_default_per_kg"), 0.0, 10000.0 * scale)
    if number is not None:
        s["filament_default_per_kg"] = number
    if isinstance(raw.get("use_spool_prices"), bool):
        s["use_spool_prices"] = raw["use_spool_prices"]
    s["printers"] = _clean_printers(raw.get("printers"), s.get("printers") or {}, scale)
    number = _num(raw.get("abrasive_factor"))
    if number is not None:
        s["abrasive_factor"] = _clamp(number, 1.0, 20.0)

    for key, high in (("labour_per_h", 1000.0 * scale), ("prep_min", 10000.0), ("post_min", 10000.0),
                      ("failure_pct", 1000.0), ("packaging", 1000.0 * scale), ("shipping", 1000.0 * scale),
                      ("setup_fee", 1000.0 * scale), ("ai_per_check", 1000.0 * scale), ("markup_pct", 1000.0),
                      ("vat_pct", 100.0), ("minimum", 10000.0 * scale)):
        number = _num(raw.get(key))
        if number is not None:
            s[key] = _clamp(number, 0.0, high)

    if isinstance(raw.get("small_business"), bool):
        s["small_business"] = raw["small_business"]
    number = _num(raw.get("rounding"))
    if number is not None:
        s["rounding"] = min(ROUNDING_STEPS, key=lambda step: (abs(step - number), step))
    return s


def printer_costs(settings: dict, printer_id: str = "", model: str = "") -> dict:
    """The printer profile in the settings currency, with the user's overrides for that printer."""
    key = model_key(model)
    profile = PRINTERS.get(key) or PRINTER_DEFAULT
    cur = settings.get("currency", "EUR")
    rates = settings.get("rates") or RATES
    result = {"key": key if key in PRINTERS else "", "name": profile.get("name", ""),
              "power_w": float(profile["power_w"]), "power_w_hot": float(profile["power_w_hot"]),
              "machine_per_h": convert(profile["machine_per_h"], "EUR", cur, rates),
              "wear_per_h": convert(profile["wear_per_h"], "EUR", cur, rates), "custom": False}
    overrides = (settings.get("printers") or {}).get(printer_id) or {}
    for field in PRINTER_FIELDS:
        value = _num(overrides.get(field))
        if value is not None:
            result[field] = value
            result["custom"] = True
    return result


def _rate_value(amount: float, cur: str, out_cur: str, rates: dict) -> float:
    """A rate shown in a position: money rounding, but four decimals for per-kWh and per-check rates."""
    converted = convert(amount, cur, out_cur, rates)
    if out_cur in DECIMALS:
        return money(converted, out_cur)
    return float(Decimal(repr(float(converted))).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def _step_in(rounding: float, cur: str, out_cur: str, rates: dict) -> float:
    """The rounding step (set in the settings currency) in the shown currency: converted and brought down to a
    1-2-5 step (0.10 EUR -> 0.10 USD, 10 JPY -> 0.05 USD), never below the smallest unit; 0 = no rounding."""
    if rounding <= 0:
        return 0.0
    smallest = 10.0 ** -DECIMALS.get(out_cur, 2)
    if out_cur == cur:
        return max(rounding, smallest)
    value = convert(rounding, cur, out_cur, rates)
    base = 10.0 ** math.floor(math.log10(value))
    step = next(m * base for m in (5, 2, 1) if m * base <= value * (1 + 1e-9))
    return max(float(f"{step:.10g}"), smallest)


def estimate(report: dict, settings: dict, *, printer_id: str = "", model: str = "",
             spool_prices: dict[int, float] | None = None, ai_interval_s: float | None = None,
             quantity: int = 1, currency: str | None = None, overrides: dict | None = None) -> dict:
    """Price one print job (``report`` from gcode_check.analyze) with the given settings."""
    s = normalize(overrides or {}, settings)
    cur = s["currency"]
    out_cur = currency or s["display_currency"] or cur
    if out_cur not in CURRENCIES:
        out_cur = cur
    rates = s["rates"]
    q = max(1, int(quantity or 1))
    notes: list[str] = []

    time_s = _clamp(_num(report.get("time_s")) or 0.0, 0.0, MAX_TIME_S)
    hours = time_s / 3600
    if time_s <= 0:
        notes.append(tr("The file gives no print time: electricity, machine and wear are missing."))

    spool_prices = spool_prices or {}
    filaments: list[dict] = []
    seen_materials: set[str] = set()
    total_grams = 0.0
    filament_amount = 0.0
    abrasive = False
    tools = report.get("tools")
    for tool in tools if isinstance(tools, list) else []:
        if not isinstance(tool, dict):
            continue
        number = _num(tool.get("index"))
        index = int(number) if number is not None and 0 <= number < 1000 else 0
        type_ = str(tool.get("type") or "")
        profile = str(tool.get("profile") or "")
        grams = _num(tool.get("used_g"))
        if grams is None or grams <= 0:
            notes.append(tr("Filament {n} gives no weight.", n=index + 1))
            continue
        grams = min(grams, MAX_GRAMS)
        key = price_key(type_, profile)
        spool = _num(spool_prices.get(index)) if s["use_spool_prices"] else None
        if spool is not None and spool > 0:
            per_kg, source = spool, "spool"
        elif key and key in s["filament_per_kg"]:
            per_kg, source = s["filament_per_kg"][key], "list"
        else:
            per_kg, source = s["filament_default_per_kg"], "default"
            material = type_ or "?"
            if material not in seen_materials:
                seen_materials.add(material)
                notes.append(tr("No price for {material}: the default price per kg is used.", material=material))
        amount = grams / 1000 * per_kg
        total_grams += grams
        filament_amount += amount
        text = f"{type_} {profile}".upper()
        if key.endswith("-CF") or "GF" in text or "GLOW" in text:
            abrasive = True
        filaments.append({"index": index, "type": type_, "key": key, "grams": round(grams, 1),
                          "per_kg": money(convert(per_kg, cur, out_cur, rates), out_cur), "source": source,
                          "amount": money(convert(amount, cur, out_cur, rates), out_cur)})

    p = printer_costs(s, printer_id, model)
    bed = _num(report.get("bed_temp")) or 0.0
    watts = p["power_w_hot"] if bed >= HOT_BED_C else p["power_w"]
    electricity = watts / 1000 * hours * s["electricity_per_kwh"]
    machine = hours * p["machine_per_h"]
    factor = s["abrasive_factor"] if abrasive else 1.0
    wear = hours * p["wear_per_h"] * factor

    checks = 0
    interval = _num(ai_interval_s) or 0.0
    ai = 0.0
    if interval > 0 and s["ai_per_check"] > 0:
        checks = math.ceil(hours * 3600 / interval)
        ai = checks * s["ai_per_check"]

    failure = s["failure_pct"] / 100 * (filament_amount + electricity + machine + wear + ai)
    minutes = s["prep_min"] + s["post_min"] * q
    labour = minutes / 60 * s["labour_per_h"]

    def pos(amount: float) -> float:
        return money(convert(amount, cur, out_cur, rates), out_cur)

    raw_positions: list[tuple[str, float, dict]] = [
        ("filament", filament_amount, {"grams": round(total_grams, 1)}),
        ("electricity", electricity, {"watts": watts, "hours": round(hours, 2),
                                      "rate": _rate_value(s["electricity_per_kwh"], cur, out_cur, rates)}),
        ("machine", machine, {"hours": round(hours, 2),
                              "rate": money(convert(p["machine_per_h"], cur, out_cur, rates), out_cur)}),
        ("wear", wear, {"hours": round(hours, 2),
                        "rate": money(convert(p["wear_per_h"], cur, out_cur, rates), out_cur),
                        "factor": factor}),
        ("ai", ai, {"checks": checks, "rate": _rate_value(s["ai_per_check"], cur, out_cur, rates)}),
        ("failure", failure, {"pct": s["failure_pct"]}),
        ("labour", labour, {"minutes": minutes,
                            "rate": money(convert(s["labour_per_h"], cur, out_cur, rates), out_cur)}),
        ("packaging", s["packaging"], {}),
        ("shipping", s["shipping"], {}),
        ("setup", s["setup_fee"], {}),
    ]
    always = ("filament", "electricity", "machine", "wear")
    positions: list[dict] = []
    for key, amount, inputs in raw_positions:
        shown = pos(amount * q if key in PER_PIECE else amount)
        if shown == 0 and key not in always:
            continue
        positions.append({"key": key, "amount": shown, **inputs})
    cost = money(sum(item["amount"] for item in positions), out_cur)

    markup = money(cost * s["markup_pct"] / 100, out_cur)
    minimum = money(convert(s["minimum"], cur, out_cur, rates), out_cur)
    base = max(cost + markup, minimum)
    vat_pct = 0.0 if s["small_business"] else s["vat_pct"]
    gross_raw = base * (1 + vat_pct / 100)
    step = _step_in(float(s["rounding"]), cur, out_cur, rates)
    if step:
        gross = money(math.ceil(round(gross_raw / step, 9)) * step, out_cur)
    else:                                        # no rounding: to the smallest unit, half up
        gross = money(gross_raw, out_cur)
    net = money(gross / (1 + vat_pct / 100), out_cur)
    vat = money(gross - net, out_cur)

    return {
        "currency": out_cur, "symbol": SYMBOLS[out_cur], "settings_currency": cur,
        "rates_date": s["rates"].get("date"), "quantity": q, "hours": round(hours, 2),
        "grams": round(total_grams, 1),
        "printer": {"key": p["key"], "name": p["name"], "custom": p["custom"]},
        "positions": positions, "filaments": filaments,
        "cost": cost, "markup_pct": s["markup_pct"], "markup": markup, "minimum": minimum,
        "minimum_applied": minimum > cost + markup, "net": net, "vat_pct": vat_pct, "vat": vat,
        "gross": gross, "per_piece": money(gross / q, out_cur), "small_business": s["small_business"],
        "slicer_cost": report.get("slicer_cost"), "notes": notes,
    }


def parse_ecb(xml_text: str) -> dict:
    """Read the ECB daily rates file: {"date": ..., "EUR": 1.0, "<CUR>": rate, ...}."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(tr("The exchange rates could not be read.")) from exc
    date = None
    rates: dict[str, float] = {"EUR": 1.0}
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag != "Cube":
            continue
        if element.get("time"):
            date = element.get("time")
        code, rate = element.get("currency"), element.get("rate")
        if code in CURRENCIES and rate:
            number = _num(rate)
            if number is not None and number > 0:
                rates[code] = number
    if not date or len(rates) < 2:
        raise ValueError(tr("The exchange rates could not be read."))
    return {"date": date, **{code: rates[code] for code in CURRENCIES if code in rates}}
