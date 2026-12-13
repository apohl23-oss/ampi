"""Label photo: reading the model's answer, matching it against the catalogue and the API with provider fallback.

The catalogue entries are taken from SpoolmanDB (MIT, © Donkie, github.com/Donkie/SpoolmanDB).
"""

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

import ampi.assistant
from ampi.hub import Hub
from ampi.label import manufacturers, match, parse_label
from ampi.llm import ProviderError
from ampi.spoolman_db import FILE_NAME, Catalog
from ampi.web import create_app

JPEG = b"\xff\xd8\xff\xe0label\xff\xd9"


def entry(manufacturer, name, material, weight=1000, spool_weight=250, spool_type=None, diameter=1.75,
          color_hex="000000", finish=None):
    key = f"{manufacturer}_{material}_{name}_{weight}_{spool_type}".lower().replace(" ", "")
    return {"id": key, "manufacturer": manufacturer, "name": name, "material": material, "density": 1.24,
            "weight": weight, "spool_weight": spool_weight, "spool_type": spool_type, "diameter": diameter,
            "color_hex": color_hex, "finish": finish}


FILAMENTS = [
    entry("Bambu Lab", "Black", "PLA"),
    entry("Bambu Lab", "Aero Black", "PLA"),
    entry("Bambu Lab", "Support for PLA/PETG Black", "PLA", weight=500),
    entry("Bambu Lab", "Matte Bone White", "PLA", color_hex="CBC6B8", finish="matte"),
    entry("Bambu Lab", "Jade White", "PLA", color_hex="FFFFFF"),
    entry("Bambu Lab", "Black", "PETG"),
    entry("Polymaker", "PolyLite™ Black", "PLA", spool_weight=140, spool_type="cardboard"),
    entry("Polymaker", "PolyLite™ Black", "PLA", spool_weight=250, spool_type="plastic"),
    entry("Polymaker", "PolyLite™ Black", "PLA", spool_weight=140, spool_type="cardboard", diameter=2.85),
    entry("Polymaker", "PolyLite™ Pro Black", "PLA", spool_weight=140, spool_type="cardboard"),
    entry("Das Filament", "Grasgrün", "PETG", spool_weight=214, color_hex="4CA64C"),
    entry("Das Filament", "Grasgrün - Refill", "PETG", spool_weight=0, color_hex="4CA64C"),
    entry("eSun", "Black", "PLA+", spool_weight=170, spool_type="cardboard"),
]


def catalog(tmp_path) -> Catalog:
    (tmp_path / FILE_NAME).write_text(json.dumps(FILAMENTS), encoding="utf-8")
    cat = Catalog(tmp_path)
    assert cat.load()
    return cat


def read(**fields) -> dict:
    return parse_label(json.dumps({"readable": True, **fields}))


# --- What the model read ---------------------------------------------------
def test_parse_label_cleans_the_model_answer():
    label = parse_label('Here you go:\n```json\n{"readable": true, "manufacturer": " Polymaker ", '
                        '"product": "PolyLite", "material": "pla plus", "color_name": "Schwarz", '
                        '"color_name_en": "Black", "color_hex": "1a1a1a", "diameter_mm": "Ø1.75 ±0.02 mm", '
                        '"net_weight_g": "1 kg", "spool_weight_g": "null", "spool_type": "Cardboard", '
                        '"nozzle_min": "220", "nozzle_max": 190, "bed_min": 60, "bed_max": null}\n```')
    assert label == {"manufacturer": "Polymaker", "product": "PolyLite", "material": "PLA+",
                     "color_name": "Schwarz", "color_name_en": "Black", "color_hex": "#1A1A1A",
                     "color_hexes": [], "color_type": "single", "diameter": 1.75,
                     "net_weight": 1000.0, "spool_weight": None, "spool_type": "cardboard",
                     "nozzle_min": 190, "nozzle_max": 220, "bed_min": 60, "bed_max": 60, "readable": True}


@pytest.mark.parametrize("value, grams", [
    ("1.000 g", 1000), ("1,000 g", 1000), ("0.75 kg", 750), (1, 1000), ("2,5 kg", 2500), (250, 250),
    ("1.5", 1500), ("10 g", None), (60000, None), ("viel", None), (True, None)])
def test_net_weight_in_grams(value, grams):
    assert read(manufacturer="X", net_weight_g=value)["net_weight"] == grams


def test_unreadable_photo():
    assert parse_label('{"readable": false}')["readable"] is False
    assert parse_label('{"readable": true, "manufacturer": null, "material": "unknown"}')["readable"] is False
    with pytest.raises(ValueError):
        parse_label("I cannot see a label.")


# --- Finding it in the catalogue ---------------------------------------------
def test_manufacturer_spellings(tmp_path):
    cat = catalog(tmp_path)
    assert manufacturers(cat, "BAMBU LAB") == ({"Bambu Lab"}, True)
    assert manufacturers(cat, "Bambu") == ({"Bambu Lab"}, True)
    assert manufacturers(cat, "eSUN") == ({"eSun"}, True)
    assert manufacturers(cat, "eSUM") == ({"eSun"}, False)            # misread: only similar
    assert manufacturers(cat, "Noname3D") == (set(), False)
    assert manufacturers(cat, "") == (set(), False)


def test_german_label_finds_the_plain_entry(tmp_path):
    result = match(catalog(tmp_path), read(manufacturer="Bambu Lab", product="Basic", material="PLA",
                                           color_name="Schwarz", color_name_en="Black", diameter_mm=1.75,
                                           net_weight_g=1000))
    names = [(m["name"], m["material"]) for m in result["matches"]]
    assert names[0] == ("Black", "PLA") and ("Black", "PETG") not in names[:3]
    assert result["best"] == result["matches"][0]["id"] and result["matches"][1]["name"] == "Aero Black"


def test_product_line_in_the_name(tmp_path):
    result = match(catalog(tmp_path), read(manufacturer="Bambu Lab", product="Matte", material="PLA",
                                           color_name="Bone White", net_weight_g=1000))
    assert result["matches"][0]["name"] == "Matte Bone White" and result["best"]


def test_spool_type_decides_between_equal_names(tmp_path):
    cat = catalog(tmp_path)
    label = dict(manufacturer="Polymaker", product="PolyLite", material="PLA", color_name="Black",
                 diameter_mm=1.75, net_weight_g=1000)
    unsure = match(cat, read(**label))
    assert unsure["best"] is None                            # cardboard or plastic: the user picks
    assert {m["spool_weight"] for m in unsure["matches"][:2]} == {140, 250}
    sure = match(cat, read(**label, spool_type="cardboard"))
    best = next(m for m in sure["matches"] if m["id"] == sure["best"])
    assert best["name"] == "PolyLite™ Black" and best["spool_weight"] == 140 and best["diameter"] == 1.75


def test_refill_needs_the_word_on_the_label(tmp_path):
    result = match(catalog(tmp_path), read(manufacturer="Das Filament", material="PETG", color_name="Grasgrün",
                                           color_name_en="Grass Green", net_weight_g="1.000 g"))
    assert result["matches"][0]["name"] == "Grasgrün" and result["best"] == result["matches"][0]["id"]


def test_similar_manufacturer_is_never_taken_over(tmp_path):
    result = match(catalog(tmp_path), read(manufacturer="eSUM", material="PLA+", color_name="Black",
                                           net_weight_g=1000, diameter_mm=1.75))
    assert result["manufacturer"] == "eSun" and result["matches"][0]["name"] == "Black" and result["best"] is None
    assert match(catalog(tmp_path), read(manufacturer="Noname3D", material="PLA")) == \
        {"manufacturer": "", "matches": [], "best": None}


# --- API -----------------------------------------------------------------------
class FakeProvider:
    def __init__(self, cfg, answers, seen):
        self.cfg, self.answers, self.seen = cfg, answers, seen

    async def chat(self, system, history, user_text, tools, run_tool, images=None):
        self.seen.append((self.cfg["id"], images))
        answer = self.answers[self.cfg["id"]]
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_label_api_reads_matches_and_falls_back(tmp_path, monkeypatch):
    (tmp_path / FILE_NAME).write_text(json.dumps(FILAMENTS), encoding="utf-8")
    seen = []
    answers = {"text": ProviderError("this model takes no images", 400),
               "vision": json.dumps({"readable": True, "manufacturer": "Bambu Lab", "product": "Basic",
                                     "material": "PLA", "color_name": "Black", "net_weight_g": 1000,
                                     "diameter_mm": 1.75, "nozzle_min": 190, "nozzle_max": 230})}
    monkeypatch.setattr(ampi.assistant, "create_provider", lambda cfg, settings: FakeProvider(cfg, answers, seen))

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            hub.config.data["ai"]["providers"] = []
            resp = await client.post("/api/spools/label", data=JPEG, headers={"Content-Type": "image/jpeg"})
            assert resp.status == 400 and "KI-Anbieter" in (await resp.json())["error"]

            hub.config.data["ai"]["providers"] = [
                {"id": "off", "name": "Switched off", "kind": "openai", "enabled": False},
                {"id": "text", "name": "Text model", "kind": "openai", "enabled": True},
                {"id": "vision", "name": "Vision model", "kind": "openai", "enabled": True}]
            resp = await client.post("/api/spools/label", data=JPEG, headers={"Content-Type": "image/jpeg"})
            body = await resp.json()
            assert resp.status == 200 and body["provider"] == "Vision model" and body["catalog"] is True
            assert [pid for pid, _ in seen] == ["text", "vision"] and seen[1][1] == [(JPEG, "image/jpeg")]
            assert body["label"]["nozzle_max"] == 230 and body["matches"][0]["name"] == "Black"
            assert body["best"] == body["matches"][0]["id"]

            resp = await client.post("/api/spools/label", data=b"GIF89a", headers={"Content-Type": "image/gif"})
            assert resp.status == 400
            resp = await client.post("/api/spools/label", data=b"", headers={"Content-Type": "image/jpeg"})
            assert resp.status == 400

            answers["vision"] = '{"readable": false}'          # no label in the photo: no catalogue search
            body = await (await client.post("/api/spools/label", data=JPEG,
                                            headers={"Content-Type": "image/jpeg"})).json()
            assert body["label"]["readable"] is False and body["matches"] == []

    asyncio.run(scenario())


def test_monitoring_token_cannot_send_photos(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["server"].update(access_token="full-token", read_token="read-token")
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/spools/label", data=JPEG, headers={
                "Content-Type": "image/jpeg", "Authorization": "Bearer read-token"})
            assert resp.status == 403

    asyncio.run(scenario())
