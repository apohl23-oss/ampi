"""The print cost calculator of the project site: its demo prices come from cost_presets.py, and its JavaScript
(website/costs.js) prices a print exactly like costs.estimate()."""

import importlib.util
import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from ampi import cost_presets
from ampi.costs import demo_settings, estimate, price_key

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "website"
NODE = shutil.which("node")
SAMPLE_TYPE = {"PLA-PLUS": "PLA+"}           # what a slicer writes for a price key that is not a type itself


def builder():
    spec = importlib.util.spec_from_file_location("build_site_costs", ROOT / "contrib" / "build_site_costs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_site_data_matches_the_presets():
    data = json.loads((SITE / "costs-demo.json").read_text(encoding="utf-8"))
    assert data == builder().site_data(), "run: python contrib/build_site_costs.py"


def test_every_material_of_the_site_is_a_price_key():
    for key in cost_presets.FILAMENT["EUR"]:
        assert price_key(SAMPLE_TYPE.get(key, key)) == key


def cases(count: int = 400) -> list[dict]:
    rnd = random.Random(20261217)
    printers = [*cost_presets.PRINTERS, ""]
    materials = list(cost_presets.FILAMENT["EUR"])
    out = []
    for i in range(count):
        cur = cost_presets.CURRENCIES[i % len(cost_presets.CURRENCIES)]
        case = {
            "currency": cur, "printer": rnd.choice(printers), "material": rnd.choice(materials),
            "grams": rnd.choice([0, 3, 12.5, 50, 85, 240, 1234.5]),
            "time_s": rnd.choice([0, 60, 1800, 7200, 12000, 86400 + 7]),
            "hot_bed": rnd.random() < 0.4, "ai": rnd.random() < 0.4, "quantity": rnd.choice([1, 1, 2, 3, 25]),
            "markup_pct": rnd.choice([None, 0, 30, 45, 12.5]), "small_business": rnd.random() < 0.2,
        }
        if rnd.random() < 0.3:
            case["filament_per_kg"] = rnd.choice([0, 9.99, 33.3, 1500])
        if rnd.random() < 0.3:
            case["electricity_per_kwh"] = rnd.choice([0, 0.2875, 0.41, 31])
        if rnd.random() < 0.3:
            case["labour_per_h"] = rnd.choice([0, 15, 45.5, 2500])
        out.append(case)
    return out


def python_estimate(case: dict) -> dict:
    report = {"time_s": case["time_s"], "bed_temp": 100 if case["hot_bed"] else 60,
              "tools": [{"index": 0, "type": SAMPLE_TYPE.get(case["material"], case["material"]),
                         "used_g": case["grams"]}]}
    overrides = {"small_business": case["small_business"]}
    for key in ("markup_pct", "electricity_per_kwh", "labour_per_h"):
        if case.get(key) is not None:
            overrides[key] = case[key]
    if case.get("filament_per_kg") is not None:
        overrides["filament_per_kg"] = {case["material"]: case["filament_per_kg"]}
    name = cost_presets.PRINTERS[case["printer"]]["name"] if case["printer"] else ""
    return estimate(report, demo_settings(case["currency"]), model=name, quantity=case["quantity"],
                    ai_interval_s=120 if case["ai"] else None, overrides=overrides)


def summary(result: dict) -> dict:
    keys = ("cost", "markup", "minimum", "minimum_applied", "net", "vat_pct", "vat", "gross", "per_piece", "currency")
    return {**{k: result[k] for k in keys}, "positions": [(p["key"], p["amount"]) for p in result["positions"]]}


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_the_site_calculator_prices_like_the_engine():
    all_cases = cases()
    script = (
        "const engine = require(process.argv[1]);"
        "const data = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'));"
        "const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
        "process.stdout.write(JSON.stringify(cases.map((c) => engine.estimate(data, c))));"
    )
    run = subprocess.run([NODE, "-e", script, str(SITE / "costs.js"), str(SITE / "costs-demo.json")],
                         input=json.dumps(all_cases), capture_output=True, text=True, timeout=120, encoding="utf-8")
    assert run.returncode == 0, run.stderr
    site = json.loads(run.stdout)
    assert len(site) == len(all_cases)
    for case, js in zip(all_cases, site):
        assert summary(js) == summary(python_estimate(case)), case
