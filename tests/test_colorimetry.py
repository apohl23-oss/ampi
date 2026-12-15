"""Reading colour: reference values (CIEDE2000, Lab), colour maths, the catalogue and its API."""

import asyncio
import json
import random

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import i18n
from ampi.colorimetry import (ColourCatalogue, ColourError, delta_e00, hex_of_linear, lab_of_hex, lab_of_linear,
                              linear_of_lab, linear_to_srgb, nearest, parse_catalogue, srgb_to_linear)
from ampi.gcode_check import _lab
from ampi.hub import Hub
from ampi.web import create_app

SHARMA = [
    (50.0000, 2.6772, -79.7751, 50.0000, 0.0000, -82.7485, 2.0425),
    (50.0000, 3.1571, -77.2803, 50.0000, 0.0000, -82.7485, 2.8615),
    (50.0000, 2.8361, -74.0200, 50.0000, 0.0000, -82.7485, 3.4412),
    (50.0000, -1.3802, -84.2814, 50.0000, 0.0000, -82.7485, 1.0000),
    (50.0000, -1.1848, -84.8006, 50.0000, 0.0000, -82.7485, 1.0000),
    (50.0000, -0.9009, -85.5211, 50.0000, 0.0000, -82.7485, 1.0000),
    (50.0000, 0.0000, 0.0000, 50.0000, -1.0000, 2.0000, 2.3669),
    (50.0000, -1.0000, 2.0000, 50.0000, 0.0000, 0.0000, 2.3669),
    (50.0000, 2.4900, -0.0010, 50.0000, -2.4900, 0.0009, 7.1792),
    (50.0000, 2.4900, -0.0010, 50.0000, -2.4900, 0.0010, 7.1792),
    (50.0000, 2.4900, -0.0010, 50.0000, -2.4900, 0.0011, 7.2195),
    (50.0000, 2.4900, -0.0010, 50.0000, -2.4900, 0.0012, 7.2195),
    (50.0000, -0.0010, 2.4900, 50.0000, 0.0009, -2.4900, 4.8045),
    (50.0000, -0.0010, 2.4900, 50.0000, 0.0010, -2.4900, 4.8045),
    (50.0000, -0.0010, 2.4900, 50.0000, 0.0011, -2.4900, 4.7461),
    (50.0000, 2.5000, 0.0000, 50.0000, 0.0000, -2.5000, 4.3065),
    (50.0000, 2.5000, 0.0000, 73.0000, 25.0000, -18.0000, 27.1492),
    (50.0000, 2.5000, 0.0000, 61.0000, -5.0000, 29.0000, 22.8977),
    (50.0000, 2.5000, 0.0000, 56.0000, -27.0000, -3.0000, 31.9030),
    (50.0000, 2.5000, 0.0000, 58.0000, 24.0000, 15.0000, 19.4535),
    (50.0000, 2.5000, 0.0000, 50.0000, 3.1736, 0.5854, 1.0000),
    (50.0000, 2.5000, 0.0000, 50.0000, 3.2972, 0.0000, 1.0000),
    (50.0000, 2.5000, 0.0000, 50.0000, 1.8634, 0.5757, 1.0000),
    (50.0000, 2.5000, 0.0000, 50.0000, 3.2592, 0.3350, 1.0000),
    (60.2574, -34.0099, 36.2677, 60.4626, -34.1751, 39.4387, 1.2644),
    (63.0109, -31.0961, -5.8663, 62.8187, -29.7946, -4.0864, 1.2630),
    (61.2901, 3.7196, -5.3901, 61.4292, 2.2480, -4.9620, 1.8731),
    (35.0831, -44.1164, 3.7933, 35.0232, -40.0716, 1.5901, 1.8645),
    (22.7233, 20.0904, -46.6940, 23.0331, 14.9730, -42.5619, 2.0373),
    (36.4612, 47.8580, 18.3852, 36.2715, 50.5065, 21.2231, 1.4146),
    (90.8027, -2.0831, 1.4410, 91.1528, -1.6435, 0.0447, 1.4441),
    (90.9257, -0.5406, -0.9208, 88.6381, -0.8985, -0.7239, 1.5381),
    (6.7747, -0.2908, -2.4247, 5.8714, -0.0985, -2.2286, 0.6377),
    (2.0776, 0.0795, -1.1350, 0.9033, -0.0636, -0.5514, 0.9082),
]


# --- Colour maths --------------------------------------------------------
@pytest.mark.parametrize("pair", SHARMA, ids=lambda p: f"{p[6]:.4f}")
def test_ciede2000_matches_sharma(pair):
    """Sharma, Wu, Dalal (2005) test data (hajim.rochester.edu/ece/sites/gsharma/ciede2000/), to 1e-4."""
    lab1, lab2 = pair[:3], pair[3:6]
    assert delta_e00(lab1, lab2) == pytest.approx(pair[6], abs=1e-4)
    assert delta_e00(lab2, lab1) == pytest.approx(delta_e00(lab1, lab2), abs=1e-12)


def test_ciede2000_is_symmetric_on_random_colours():
    rng = random.Random(7)
    for _ in range(50):
        a = [rng.uniform(0, 100), rng.uniform(-80, 80), rng.uniform(-80, 80)]
        b = [rng.uniform(0, 100), rng.uniform(-80, 80), rng.uniform(-80, 80)]
        assert delta_e00(a, b) == pytest.approx(delta_e00(b, a), abs=1e-10)
    assert delta_e00((50, 0, 0), (50, 0, 0)) == 0


@pytest.mark.parametrize("color", ["#1E5BD8", "#FF9999", "#8B4513", "#000000", "#FFFFFF", "#3A7BD5"])
def test_lab_of_hex_equals_the_gcode_check(color):
    assert lab_of_hex(color) == pytest.approx(_lab(color), abs=1e-9)
    assert lab_of_hex(color[1:]) == pytest.approx(_lab(color), abs=1e-9)


def test_srgb_curve_and_round_trip():
    assert srgb_to_linear(0) == 0 and srgb_to_linear(255) == pytest.approx(1.0)
    assert srgb_to_linear(10) == pytest.approx(10 / 255 / 12.92)
    assert srgb_to_linear(128) == pytest.approx(((128 / 255 + 0.055) / 1.055) ** 2.4)
    for v8 in (0, 5, 64, 128, 200, 255):
        assert linear_to_srgb(srgb_to_linear(v8)) == pytest.approx(v8)
    assert hex_of_linear((0.0, 0.0, 0.0)) == "#000000" and hex_of_linear((2.0, -1.0, 1.0)) == "#FF00FF"
    for color in ("#3A7BD5", "#E8E8E8", "#101010"):
        assert hex_of_linear(linear_of_lab(lab_of_hex(color))) == color
    assert lab_of_linear([srgb_to_linear(c) for c in (255, 0, 0)]) == pytest.approx((53.24, 80.09, 67.20), abs=0.05)
    with pytest.raises(ColourError):
        lab_of_hex("blue")


# --- Catalogue -------------------------------------------------------------
def test_csv_with_and_without_hash_and_with_semicolon():
    entries, skipped = parse_catalogue("name,hex\nTest Blue,#3366CC\nTest Sand,FFAA33\n")
    assert skipped == 0 and [e["name"] for e in entries] == ["Test Blue", "Test Sand"]
    assert entries[0]["hex"] == "#3366CC" and entries[1]["hex"] == "#FFAA33"
    assert entries[0]["lab"] == pytest.approx(lab_of_hex("#3366CC"), abs=0.01)
    entries, skipped = parse_catalogue("Name;HEX\r\nTest Olive;#7A8B2E\r\nbroken row\r\n\r\n")
    assert skipped == 1 and entries[0]["hex"] == "#7A8B2E"


def test_csv_with_lab_and_json_both_forms():
    entries, skipped = parse_catalogue("name,L,a,b\nTest Grey,52.3,0.5,1.2\nTest Red,50,60,40,99\nx,y,z,w\n")
    assert len(entries) == 2 and skipped == 1 and entries[0]["lab"] == [52.3, 0.5, 1.2]
    assert entries[1]["hex"].startswith("#") and entries[1]["hex"] != entries[0]["hex"]
    data = json.dumps([{"name": "Test Blue", "hex": "#3366cc"}, {"name": "Test Lab", "lab": [40, 10, -20]},
                       {"name": "", "hex": "#000000"}, {"name": "No Colour"}, "junk"])
    entries, skipped = parse_catalogue(data)
    assert [e["name"] for e in entries] == ["Test Blue", "Test Lab"] and skipped == 3
    assert entries[0]["hex"] == "#3366CC"
    assert entries[1]["hex"] == hex_of_linear(linear_of_lab([40, 10, -20]))
    assert len(parse_catalogue(json.dumps(entries))[0]) == 2       # the shape AMPI stores is read as well


def test_nothing_usable_and_too_many():
    for text in ("", "name,hex\nonly,not-a-hex\n", "hello world", "[]"):
        with pytest.raises(ColourError, match="keine Farben"):
            parse_catalogue(text)
    many = "name,hex\n" + "".join(f"Test {i:05d},#112233\n" for i in range(5001))
    with pytest.raises(ColourError, match="5000"):
        parse_catalogue(many)
    assert len(parse_catalogue(many.replace("Test 05000", "").replace("Test 04999", ""))[0]) == 4999


def test_catalogue_is_kept_in_the_data_folder(tmp_path):
    folder = ColourCatalogue(tmp_path)
    assert folder.load().count() == 0 and not folder.loaded
    folder.save("my.csv", [{"name": "Test Blue", "lab": [50, 1, -1], "hex": "#3366CC"}])
    saved = json.loads((tmp_path / "colour-catalogue.json").read_text(encoding="utf-8"))
    assert saved["name"] == "my.csv" and saved["entries"][0]["name"] == "Test Blue"
    again = ColourCatalogue(tmp_path).load()
    assert again.name == "my.csv" and again.count() == 1 and again.loaded
    again.remove()
    assert not (tmp_path / "colour-catalogue.json").exists() and again.count() == 0


# --- Nearest ---------------------------------------------------------------
def test_nearest_order_rounding_and_verdicts():
    entries = [{"name": "Far", "hex": "#000000", "lab": [0, 0, 0]},
               {"name": "Near", "hex": "#3366CC", "lab": list(lab_of_hex("#3366CC"))},
               {"name": "Next", "hex": "#3466D0", "lab": list(lab_of_hex("#3466D0"))}]
    found = nearest(entries, lab_of_hex("#3366CC"))
    assert [m["name"] for m in found["matches"]] == ["Near", "Next", "Far"]
    assert found["matches"][0]["de00"] == 0.0 and found["verdict"] == "ambiguous"
    assert found["matches"][2]["de00"] > 40
    assert nearest(entries, lab_of_hex("#3366CC"), n=1)["matches"][0]["name"] == "Near"
    grey = [{"name": "Light", "hex": "#787878", "lab": list(lab_of_hex("#787878"))},
            {"name": "Dark", "hex": "#000000", "lab": [0, 0, 0]}]
    assert nearest(grey, lab_of_hex("#777777"))["verdict"] == "good"
    assert nearest(grey, lab_of_hex("#FFFFFF"))["verdict"] == "none"


# --- Routes ----------------------------------------------------------------
CSV = "name,hex\nTest Blue,#3366CC\nTest Sand,#FFAA33\nnot a colour,x\n"


def test_measure_without_a_catalogue_needs_the_colour_module(tmp_path, monkeypatch):
    """The request checks happen before the photo is decoded: a wrong type, a missing or invalid tap, an empty body,
    rubbish instead of a picture – each gives its own 400 through error_middleware."""
    i18n.set_language("en")

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/colour/measure?card=0.25,0.5&spot=0.75,0.5", data=b"x",
                                     headers={"Content-Type": "image/gif"})
            assert resp.status == 400 and "JPEG" in (await resp.json())["error"]
            for query in ("spot=0.75,0.5", "card=abc&spot=0.75,0.5", "card=0.25,5&spot=0.75,0.5",
                          "card=0.25,0.5&spot=0.75,0.5&reflectance=3"):
                resp = await client.post(f"/api/colour/measure?{query}", data=b"x", headers={"Content-Type": "image/png"})
                assert resp.status == 400 and (await resp.json())["error"], query
            assert (await client.post("/api/colour/measure?card=0.25,0.5&spot=0.75,0.5", data=b"",
                                      headers={"Content-Type": "image/png"})).status == 400
            resp = await client.post("/api/colour/measure?card=0.25,0.5&spot=0.75,0.5", data=b"nope",
                                     headers={"Content-Type": "image/png"})
            assert resp.status == 400 and (await resp.json())["error"] in (
                "AMPI cannot read this image.", "AMPI kann dieses Bild nicht lesen.")
            assert await (await client.get("/api/colour/catalogue")).json() == {"name": None, "count": 0}

    asyncio.run(scenario())


def test_catalogue_routes_and_measure_with_a_catalogue(tmp_path):
    pytest.importorskip("PIL")
    from tests.test_colorimetry_photo import SPOT, CARD, photo_jpeg

    i18n.set_language("en")

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.put("/api/colour/catalogue?name=mine.csv", data=CSV, headers={"Content-Type": "text/csv"})
            body = await resp.json()
            assert resp.status == 200 and body == {"name": "mine.csv", "count": 2, "skipped": 1}
            assert await (await client.get("/api/colour/catalogue")).json() == {"name": "mine.csv", "count": 2}
            assert (tmp_path / "colour-catalogue.json").is_file()

            body = await (await client.post(f"/api/colour/measure?card={CARD},0.5&spot={SPOT},0.5", data=photo_jpeg(),
                                            headers={"Content-Type": "image/jpeg"})).json()
            assert body["catalogue"] == "mine.csv" and body["nearest"]["matches"]
            assert delta_e00(body["lab"], lab_of_hex("#B03030")) < 1.0
            assert body["nearest"]["verdict"] == "none"           # neither made-up colour is near

            resp = await client.put("/api/colour/catalogue?name=x.txt", data="name,hex\n",
                                    headers={"Content-Type": "text/csv"})
            assert resp.status == 400 and (await resp.json())["error"] in (
                "The file holds no colours: use name,hex or name,L,a,b.",
                "Die Datei enthält keine Farben: Verwende name,hex oder name,L,a,b.")
            resp = await client.put("/api/colour/catalogue?name=x.png", data=CSV, headers={"Content-Type": "image/png"})
            assert resp.status == 400
            assert (await client.put("/api/colour/catalogue?name=x.csv", data=CSV,
                                     headers={"Content-Type": "text/csv; charset=utf-8"})).status == 200
            # Windows with Excel installed names a .csv application/vnd.ms-excel
            assert (await client.put("/api/colour/catalogue?name=excel.csv", data=CSV,
                                     headers={"Content-Type": "application/vnd.ms-excel"})).status == 200
            assert await (await client.delete("/api/colour/catalogue")).json() == {"ok": True}
            assert await (await client.get("/api/colour/catalogue")).json() == {"name": None, "count": 0}
            assert not (tmp_path / "colour-catalogue.json").exists()
            body = await (await client.post(f"/api/colour/measure?card={CARD},0.5&spot={SPOT},0.5", data=photo_jpeg(),
                                            headers={"Content-Type": "image/jpeg"})).json()
            assert body["nearest"] is None and body["catalogue"] is None

    asyncio.run(scenario())
