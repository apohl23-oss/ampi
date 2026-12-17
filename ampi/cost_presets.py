"""Demo values for the print cost calculator, researched in December 2026 (sources in docs/costs.md).

Every value here is only a starting point: the user changes them under Settings → Print costs. Amounts are in the
currency of the table they stand in; the printer table is in euros and is converted with the exchange rates.
"""

from __future__ import annotations

# ECB euro reference rates of 16 Dec 2026: one euro in each currency.
# The euro reference rates of the European Central Bank, fetched only when the user asks (about 16:00 CET on
# working days; free to use with the source named).
ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
RATES_DATE = "2026-12-16"
RATES: dict[str, float] = {
    "EUR": 1.0, "USD": 1.0704, "GBP": 0.83885, "CHF": 0.9326, "PLN": 4.4683, "CZK": 24.519, "DKK": 7.4758,
    "SEK": 11.3685, "NOK": 10.8365, "JPY": 173.42, "CAD": 1.5461, "AUD": 1.6723, "CNY": 7.1843,
}
CURRENCIES: tuple[str, ...] = tuple(RATES)
SYMBOLS: dict[str, str] = {
    "EUR": "€", "USD": "$", "GBP": "£", "CHF": "CHF", "PLN": "zł", "CZK": "Kč", "DKK": "kr", "SEK": "kr",
    "NOK": "kr", "JPY": "¥", "CAD": "CA$", "AUD": "A$", "CNY": "CN¥",
}
DECIMALS: dict[str, int] = {"JPY": 0}            # every other currency has two

# Filament price per kg by price key (see costs.price_key), as shops ask for it in that currency: regular list prices
# of 1 kg spools, between budget brands and Bambu Lab / Polymaker / Prusament (EUR: 3DJake DE and the Bambu Lab EU
# store; GBP: 3DJake UK, partly converted). US shops could not be reached from Europe, so USD, like every other
# currency, converts the euro table. PCTG and PP are estimates.
FILAMENT: dict[str, dict[str, float]] = {
    "EUR": {
        "PLA": 18.0, "PLA-PLUS": 20.0, "PLA-MATTE": 19.0, "PLA-SILK": 22.0, "PLA-CF": 30.0,
        "PETG": 17.5, "PETG-HF": 19.0, "PETG-CF": 35.0, "PET-CF": 70.0, "PCTG": 24.0,
        "ABS": 18.0, "ASA": 22.0, "HIPS": 20.0, "PC": 40.0,
        "PA": 45.0, "PA-CF": 80.0, "TPU": 28.0, "PP": 30.0, "PVA": 80.0, "SUPPORT": 48.0,
    },
    "GBP": {
        "PLA": 16.5, "PLA-PLUS": 20.0, "PLA-MATTE": 17.0, "PLA-SILK": 19.8, "PLA-CF": 27.0,
        "PETG": 15.8, "PETG-HF": 17.1, "PETG-CF": 31.5, "PET-CF": 63.0, "PCTG": 21.6,
        "ABS": 16.2, "ASA": 20.3, "HIPS": 18.0, "PC": 36.0,
        "PA": 40.5, "PA-CF": 72.0, "TPU": 25.2, "PP": 27.0, "PVA": 72.0, "SUPPORT": 43.0,
    },
}
FILAMENT_DEFAULT: dict[str, float] = {"EUR": 25.0, "GBP": 22.5}   # a material not in the table

# Per currency: electricity per kWh for a household (all taxes) and the standard VAT rate of the country that uses it
# most (euro: Germany). The US has no VAT: sales tax differs by state and is left to the user.
REGION: dict[str, dict[str, float]] = {
    "EUR": {"electricity_per_kwh": 0.36, "vat_pct": 19.0},    # Germany, Eurostat 2026-S1
    "USD": {"electricity_per_kwh": 0.18, "vat_pct": 0.0},     # US average, EIA 2026-09
    "GBP": {"electricity_per_kwh": 0.26, "vat_pct": 20.0},    # Ofgem price cap Q4 2026
    "CHF": {"electricity_per_kwh": 0.28, "vat_pct": 8.1},     # ElCom median 2026
    "PLN": {"electricity_per_kwh": 1.34, "vat_pct": 23.0},    # Eurostat 2026-S1
    "CZK": {"electricity_per_kwh": 7.4, "vat_pct": 21.0},     # estimate
    "DKK": {"electricity_per_kwh": 1.78, "vat_pct": 25.0},    # Eurostat 2026-S1
    "SEK": {"electricity_per_kwh": 3.48, "vat_pct": 25.0},    # Eurostat 2026-S1
    "NOK": {"electricity_per_kwh": 2.16, "vat_pct": 25.0},    # Eurostat 2026-S1
    "JPY": {"electricity_per_kwh": 32.8, "vat_pct": 10.0},    # 2026-03
    "CAD": {"electricity_per_kwh": 0.17, "vat_pct": 5.0},     # GST only; provinces add PST or HST
    "AUD": {"electricity_per_kwh": 0.39, "vat_pct": 10.0},    # 2026-03
    "CNY": {"electricity_per_kwh": 0.56, "vat_pct": 13.0},    # estimate
}

# Printers by the model key of gcode_check.model_key(): average draw while printing with a bed up to 70 °C (power_w)
# and with a hot bed for ABS/ASA/PC (power_w_hot), measured where a measurement exists (estimates: P2S, H2S, U1,
# Creator 5); depreciation per print hour (regular list price ÷ the service life print farms assume, 3,500–8,000 h;
# the X1C is no longer sold new, P2S, H2S and Creator 5 are estimates) and wear parts per print hour, in euros.
PRINTERS: dict[str, dict] = {
    "x1": {"name": "Bambu Lab X1C", "power_w": 100, "power_w_hot": 135, "machine_per_h": 0.18, "wear_per_h": 0.06},
    "p1": {"name": "Bambu Lab P1S", "power_w": 105, "power_w_hot": 135, "machine_per_h": 0.07, "wear_per_h": 0.055},
    "p2": {"name": "Bambu Lab P2S", "power_w": 105, "power_w_hot": 140, "machine_per_h": 0.10, "wear_per_h": 0.055},
    "a1mini": {"name": "Bambu Lab A1 mini", "power_w": 80, "power_w_hot": 95, "machine_per_h": 0.06,
               "wear_per_h": 0.045},
    "a1": {"name": "Bambu Lab A1", "power_w": 85, "power_w_hot": 105, "machine_per_h": 0.065, "wear_per_h": 0.05},
    "h2": {"name": "Bambu Lab H2D", "power_w": 155, "power_w_hot": 330, "machine_per_h": 0.19, "wear_per_h": 0.065},
    "h2s": {"name": "Bambu Lab H2S", "power_w": 140, "power_w_hot": 300, "machine_per_h": 0.15, "wear_per_h": 0.065},
    "u1": {"name": "Snapmaker U1", "power_w": 100, "power_w_hot": 130, "machine_per_h": 0.11, "wear_per_h": 0.06},
    "creator5pro": {"name": "FlashForge Creator 5 Pro", "power_w": 130, "power_w_hot": 260, "machine_per_h": 0.12,
                    "wear_per_h": 0.06},
    "creator5": {"name": "FlashForge Creator 5", "power_w": 120, "power_w_hot": 160, "machine_per_h": 0.10,
                 "wear_per_h": 0.06},
}
PRINTER_DEFAULT: dict = {"name": "", "power_w": 100, "power_w_hot": 150, "machine_per_h": 0.10, "wear_per_h": 0.055}
HOT_BED_C = 80                    # from this bed temperature on, power_w_hot applies

# The rest of the demo settings, in euros; other currencies convert them and round to a sensible step.
GENERAL: dict = {
    "labour_per_h": 20.0,         # hobby rate; services charge 40–60
    "prep_min": 10,               # slicing, loading, starting: once per order
    "post_min": 5,                # removing supports, cleaning: per piece
    "failure_pct": 10.0,          # misprints: 5–15 % is common
    "packaging": 0.5,
    "shipping": 0.0,              # usually passed on at cost
    "setup_fee": 0.0,
    "ai_per_check": 0.002,        # one image check with a small cloud model; 0 with a local model
    "abrasive_factor": 3.0,       # wear multiplier for carbon or glass fibre filaments
    "markup_pct": 30.0,
    "rounding": 0.1,              # the gross price is rounded up to this step
    "minimum": 0.0,               # lowest net price of an order
}
