"""Writes website/costs-demo.json: the demo prices of AMPI's print cost calculator for the project site.

    python contrib/build_site_costs.py            # after a change of ampi/cost_presets.py
    python contrib/build_site_costs.py --check    # exit code 1 if the file is out of date

The site's calculator (website/costs.js) computes like ampi/costs.py, in the visitor's browser, from this file only:
every value comes from ampi/cost_presets.py and costs.demo_settings(), none is typed twice. tests/test_site_costs.py
fails when the file no longer matches, and compares the site's results with the engine's.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ampi import cost_presets, costs  # noqa: E402

TARGET = ROOT / "website" / "costs-demo.json"
AI_INTERVAL_S = 120                 # the default interval of the AI image check (vision.interval_s)


def site_data() -> dict:
    printers = [{"key": key, **profile} for key, profile in cost_presets.PRINTERS.items()]
    printers.sort(key=lambda p: p["name"].lower())
    printers.append({"key": "", **cost_presets.PRINTER_DEFAULT})
    settings = {}
    for cur in cost_presets.CURRENCIES:
        demo = costs.demo_settings(cur)
        demo.pop("rates", None)     # the same for every currency: once, at the top
        demo.pop("printers", None)
        settings[cur] = demo
    return {
        "source": "ampi/cost_presets.py, written by contrib/build_site_costs.py",
        "rates_date": cost_presets.RATES_DATE,
        "currencies": list(cost_presets.CURRENCIES),
        "symbols": dict(cost_presets.SYMBOLS),
        "decimals": dict(cost_presets.DECIMALS),
        "rates": dict(cost_presets.RATES),
        "hot_bed_c": cost_presets.HOT_BED_C,
        "ai_interval_s": AI_INTERVAL_S,
        "materials": list(cost_presets.FILAMENT["EUR"]),
        "printers": printers,
        "settings": settings,
    }


def render() -> str:
    return json.dumps(site_data(), ensure_ascii=False, indent=1) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only check that the file is up to date")
    args = parser.parse_args()
    text = render()
    current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
    if args.check:
        if current.replace("\r\n", "\n") != text:
            print(f"{TARGET.relative_to(ROOT)} is out of date: run python contrib/build_site_costs.py")
            return 1
        print(f"{TARGET.relative_to(ROOT)} is up to date.")
        return 0
    TARGET.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {TARGET.relative_to(ROOT)} ({len(text.encode('utf-8'))} bytes).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
