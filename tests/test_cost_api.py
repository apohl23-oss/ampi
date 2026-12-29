"""Print costs in the server: the check reports, the estimate route, the settings and the AI's short form."""

import asyncio
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from ampi import cost_presets
from ampi.httproutes import printcosts as cost_routes
from ampi.gcode_check import cost_for_ai, summary_for_ai
from ampi.hub import Hub
from ampi.model import Filament
from ampi.printers.moonraker import MoonrakerPrinter
from ampi.web import create_app
from tests.test_gcode import GOOD_BODY, orca_file
from tests.test_server import add_fake_printer
from tests.web_scripts import browser_js

# Two hours with 50 g PLA on the U1: what a check report gives the cost estimate
REPORT = {"file": "box.gcode", "printer_id": "u1", "printer_model": "Snapmaker U1", "time_s": 7200, "bed_temp": 60,
          "tools": [{"index": 0, "type": "PLA", "profile": "Generic PLA", "material": "PLA", "used_g": 50.0}]}

ECB_XML = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <Cube><Cube time="2026-12-17"><Cube currency="USD" rate="1.08"/><Cube currency="GBP" rate="0.84"/></Cube></Cube>
</gesmes:Envelope>"""


def test_check_reports_carry_their_print_costs(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            add_fake_printer(hub)
            resp = await client.post("/api/gcode/analyze?name=box.gcode&printer=u1", data=orca_file(GOOD_BODY))
            report = await resp.json()
            assert resp.status == 200, report
            cost = report["cost"]
            assert cost["currency"] == "EUR" and cost["printer"]["key"] == "u1"     # model from the slicer header
            assert "USD" in cost["currencies"]
            assert cost["notes"]                       # the file gives no print time and no grams: notes say so

    asyncio.run(scenario())


def test_a_failing_estimate_never_breaks_the_check(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("ampi.costs.estimate", broken)
    report = Hub(tmp_path).with_cost({"file": "x.gcode", "tools": []})
    assert report["cost"] is None and report["file"] == "x.gcode"


def test_the_estimate_uses_the_spool_price_and_the_image_checks(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)
            driver.state.filaments = [Filament(slot="0", label="Head 1", material="PLA")]
            spool = hub.spools.create({"name": "Own PLA", "material": "PLA", "net_weight": 1000, "price": 30})
            hub.spools.assign(spool["id"], "u1", "0")

            resp = await client.post("/api/costs/estimate", json={"report": REPORT})
            cost = await resp.json()
            assert resp.status == 200, cost
            filament = cost["filaments"][0]
            assert filament["source"] == "spool" and filament["per_kg"] == 30.0
            assert filament["amount"] == 1.5                             # 50 g × 30 €/kg
            assert "ai" not in [p["key"] for p in cost["positions"]]     # the image recognition is off

            hub.spools.update(spool["id"], {"net_weight": 500})          # the same price for half the filament
            cost = await (await client.post("/api/costs/estimate", json={"report": REPORT})).json()
            assert cost["filaments"][0]["per_kg"] == 60.0                # 30 € ÷ 500 g × 1000

            hub.config.data["vision"].update(enabled=True, interval_s=120)
            driver.state.camera = True
            resp = await client.post("/api/costs/estimate", json={
                "report": REPORT, "quantity": 3, "currency": "USD", "overrides": {"markup_pct": 0}})
            cost = await resp.json()
            ai = next(p for p in cost["positions"] if p["key"] == "ai")
            assert ai["checks"] == 60                                    # 2 h ÷ 120 s
            assert cost["currency"] == "USD" and cost["quantity"] == 3 and cost["markup"] == 0

            assert (await client.post("/api/costs/estimate", json={"report": "nope"})).status == 400

    asyncio.run(scenario())


def test_cost_settings_demo_prices_and_exchange_rates(tmp_path, monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            pass

        async def text(self):
            return ECB_XML

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class FakeSession:
        urls: list[str] = []

        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def get(self, url):
            FakeSession.urls.append(url)
            return FakeResponse()

    monkeypatch.setattr(cost_routes, "ClientSession", FakeSession)       # read where costs_rates looks it up

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            hub.config.data["printers"] = [{"id": "u1", "name": "U1", "model": "Snapmaker U1"}]
            info = await (await client.get("/api/costs")).json()
            assert info["settings"]["currency"] == "EUR" and "GBP" in info["currencies"]
            assert info["symbols"]["EUR"] == cost_presets.SYMBOLS["EUR"]
            u1 = info["printers"]["u1"]
            assert u1["name"] == cost_presets.PRINTERS["u1"]["name"]
            assert u1["machine_per_h"] == cost_presets.PRINTERS["u1"]["machine_per_h"]     # euros: rate 1

            demo = await (await client.get("/api/costs/demo?currency=GBP")).json()
            assert demo["currency"] == "GBP" and demo["vat_pct"] == cost_presets.REGION["GBP"]["vat_pct"]

            rates = await (await client.post("/api/costs/rates")).json()
            assert rates["date"] == "2026-12-17" and rates["USD"] == 1.08
            assert FakeSession.urls == [cost_presets.ECB_URL]

            cfg = await (await client.get("/api/config")).json()
            cfg["costs"]["markup_pct"] = 45
            cfg["costs"]["currency"] = "XYZ"
            assert (await client.put("/api/config", json=cfg)).status == 200
            saved = hub.config.get("costs")
            assert saved["markup_pct"] == 45 and saved["currency"] == "EUR"

    asyncio.run(scenario())


def test_the_u1_proposal_names_heads_one_to_four():
    assert MoonrakerPrinter.proposal_slot(SimpleNamespace(is_u1=True), "2") == "1"
    assert MoonrakerPrinter.proposal_slot(SimpleNamespace(is_u1=False), "2") == "2"


def test_the_ai_gets_the_costs_in_short():
    cost = {"currency": "EUR", "quantity": 1, "cost": 3.0, "markup": 0.9, "net": 3.9, "vat_pct": 19.0, "vat": 0.74,
            "gross": 4.64, "per_piece": 4.64, "positions": [{"key": "filament", "amount": 0.9, "grams": 50.0}]}
    short = cost_for_ai(cost)
    assert short["gross"] == 4.64 and short["positions"] == {"filament": 0.9}
    assert summary_for_ai({"file": "x.gcode", "cost": cost})["cost"] == short
    assert "cost" not in summary_for_ai({"file": "x.gcode", "cost": None})


def test_a_spool_price_keeps_its_currency(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)
            driver.state.filaments = [Filament(slot="0", label="Head 1", material="PLA")]
            resp = await client.post("/api/spools", json={"name": "PLA", "material": "PLA", "net_weight": 1000,
                                                          "price": 20, "printer_id": "u1", "slot": "0"})
            spool = await resp.json()
            assert resp.status == 200 and spool["price_currency"] == "EUR"   # the print costs' currency then

            hub.config.update({"costs": {"currency": "USD"}})              # prices now in US dollars
            cost = await (await client.post("/api/costs/estimate", json={"report": REPORT})).json()
            usd_per_eur = hub.config.get("costs")["rates"]["USD"]
            assert cost["filaments"][0]["per_kg"] == round(20 * usd_per_eur, 2)   # still 20 euros, shown in USD

    asyncio.run(scenario())


def test_one_slot_serves_every_filament_and_unknown_slots_keep_the_list(tmp_path):
    two = {**REPORT, "tools": [{**REPORT["tools"][0]}, {**REPORT["tools"][0], "index": 1}]}

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)
            driver.state.filaments = [Filament(slot="0", label="Head 1", material="PLA")]
            spool = hub.spools.create({"name": "PLA", "material": "PLA", "price": 30, "price_currency": "EUR"})
            hub.spools.assign(spool["id"], "u1", "0")
            cost = await (await client.post("/api/costs/estimate", json={"report": two})).json()
            assert [f["source"] for f in cost["filaments"]] == ["spool", "spool"]     # one slot, one spool

            driver.state.filaments.append(Filament(slot="1", label="Head 2", material="PLA"))
            cost = await (await client.post("/api/costs/estimate", json={"report": two})).json()
            assert [f["source"] for f in cost["filaments"]] == ["list", "list"]       # no proposal, no head: unknown

            assert (await client.post("/api/costs/estimate", json={"report": {"tools": "PLA"}})).status == 400
            resp = await client.post("/api/costs/estimate", json={"report": {"tools": [None, 3]}})
            assert resp.status == 200

    asyncio.run(scenario())


def test_a_partial_costs_section_changes_only_its_keys(tmp_path):
    hub = Hub(tmp_path)
    hub.config.update({"costs": {"currency": "USD", "packaging": 2, "printers": {"u1": {"machine_per_h": 2}}}})
    hub.config.update({"costs": {"markup_pct": 45}})
    saved = hub.config.get("costs")
    assert saved["currency"] == "USD" and saved["packaging"] == 2 and saved["markup_pct"] == 45
    assert saved["printers"] == {"u1": {"machine_per_h": 2.0}}


def test_the_page_knows_the_same_currencies_and_steps():
    import re

    from ampi import costs

    js = browser_js()

    def js_list(name):
        return re.search(rf"const {name} = \[(.*?)\];", js).group(1)

    assert re.findall(r'"(\w+)"', js_list("CURRENCY_CODES")) == list(cost_presets.CURRENCIES)
    assert re.findall(r'"(\w+)"', js_list("PER_PIECE")) == list(costs.PER_PIECE)
    assert [float(x) for x in js_list("ROUND_STEPS").split(",")] == list(costs.ROUNDING_STEPS)
