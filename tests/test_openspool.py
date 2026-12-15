"""OpenSpool NFC tags: the tag's JSON object read into the filament library and written from it."""

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import i18n
from ampi.hub import Hub
from ampi.materials import DEFAULT_MATERIALS
from ampi.openspool import matches, parse, payload
from ampi.spools import SpoolError
from ampi.web import create_app

TAG = {"protocol": "openspool", "version": "1.0", "type": "PLA", "color_hex": "FFAABB", "brand": "Generic",
       "min_temp": "220", "max_temp": "240"}


def test_parse_the_spec_example():
    got = parse(dict(TAG))
    assert got == {"spool": {"vendor": "", "material": "PLA", "color": "#FFAABB"},
                   "temps": {"min": 220, "max": 240}, "version": "1.0"}
    assert isinstance(got["temps"]["min"], int)


def test_parse_accepts_numbers_case_and_short_forms():
    got = parse({"protocol": "OpenSpool", "type": "PETG", "color_hex": "#aabbcc", "brand": " Sunlu ",
                 "min_temp": 230, "max_temp": "249.6"})
    assert got["spool"] == {"vendor": "Sunlu", "material": "PETG", "color": "#AABBCC"}
    assert got["temps"] == {"min": 230, "max": 250}        # rounded
    assert got["version"] == ""
    assert parse({**TAG, "color_hex": "ffaabbff"})["spool"]["color"] == "#FFAABB"      # RGBA: the colour is kept
    assert parse({**TAG, "brand": "generic"})["spool"]["vendor"] == ""
    assert parse({**TAG, "brand": ""})["spool"]["vendor"] == ""


def test_temperatures_outside_a_sane_range_are_dropped():
    assert parse({**TAG, "min_temp": "50", "max_temp": "900"})["temps"] == {"min": None, "max": None}
    assert parse({**TAG, "min_temp": "hot", "max_temp": ""})["temps"] == {"min": None, "max": None}


def test_not_a_tag():
    for data in ({"protocol": "bambu", "type": "PLA", "color_hex": "FFFFFF"}, ["x"], "text", None):
        with pytest.raises(SpoolError, match="OpenSpool-Daten"):      # conftest: German
            parse(data)
    for data in ({**TAG, "color_hex": ""}, {**TAG, "color_hex": "#12345"}, {**TAG, "color_hex": "zzzzzz"},
                 {**TAG, "color_hex": None}):
        with pytest.raises(SpoolError, match="Farbe"):
            parse(data)
    with pytest.raises(SpoolError, match="Material"):
        parse({**TAG, "type": ""})
    with pytest.raises(SpoolError, match="Material"):
        parse({k: v for k, v in TAG.items() if k != "type"})
    i18n.set_language("en")                                         # and in English
    with pytest.raises(SpoolError, match="This tag holds no OpenSpool data."):
        parse({**TAG, "protocol": "other"})


def test_payload_for_a_library_spool():
    spool = {"name": "X", "vendor": "Sunlu", "material": "PLA", "color": "#ffaabb"}
    out = payload(spool, DEFAULT_MATERIALS)
    assert out == {"protocol": "openspool", "version": "1.0", "type": "PLA", "color_hex": "FFAABB",
                   "brand": "Sunlu", "min_temp": "190", "max_temp": "230"}
    assert all(isinstance(value, str) for value in out.values())
    assert payload({**spool, "vendor": ""}, DEFAULT_MATERIALS)["brand"] == "Generic"
    no_profile = payload({**spool, "material": "Unobtainium"}, DEFAULT_MATERIALS)
    assert "min_temp" not in no_profile and "max_temp" not in no_profile
    assert payload(spool, []) == {"protocol": "openspool", "version": "1.0", "type": "PLA",
                                 "color_hex": "FFAABB", "brand": "Sunlu"}


def test_payload_needs_a_colour():
    with pytest.raises(SpoolError, match="Farbe"):
        payload({"material": "PLA", "color": ""}, DEFAULT_MATERIALS)
    with pytest.raises(SpoolError, match="Material"):
        payload({"material": "", "color": "#FFFFFF"}, DEFAULT_MATERIALS)
    i18n.set_language("en")
    with pytest.raises(SpoolError, match="no colour"):
        payload({"material": "PLA", "color": ""}, DEFAULT_MATERIALS)


def test_round_trip():
    spools = [{"vendor": "Polymaker", "material": "PETG HF", "color": "#1E90FF"},
              {"vendor": "", "material": "Silk", "color": "#ABCDEF"}]
    for spool in spools:
        back = parse(json.loads(json.dumps(payload(spool, DEFAULT_MATERIALS))))["spool"]
        assert back == {**spool}


def test_matches():
    def spool(sid, vendor, material, color, remaining=1000, archived=False, **rest):
        return {"id": sid, "vendor": vendor, "material": material, "color": color, "remaining": remaining,
                "net_weight": 1000, "archived": 1 if archived else 0, **rest}
    spools = [spool(1, "Sunlu", "PLA", "#FFAABB", 500),          # same colour, half full
              spool(2, "Sunlu", "pla", "#FFAABC", 1000),         # a hair off, full: after the exact ones
              spool(3, "Polymaker", "PLA", "#FFAABB"),           # other brand: not with a brand on the tag
              spool(4, "Sunlu", "PETG", "#FFAABB"),              # other material
              spool(5, "Sunlu", "PLA", "#000000"),               # far colour
              spool(10, "Sunlu", "PLA", "#FFB4BB", 1000),        # close (ΔE ~ 5), full: after those that look alike
              spool(6, "Sunlu", "PLA", "#FFAABB", archived=True),
              spool(7, "Sunlu", "PLA", "#FFAABB", 100, printer_id="a1", slot="1-1"),
              spool(8, "Sunlu", "PLA", ""),                      # no colour
              spool(9, "Sunlu", "PLA", "#FEABBA", 800)]
    got = matches(spools, parse({**TAG, "brand": "sunlu"}))
    assert [s["id"] for s in got] == [2, 9, 1, 7, 10]                 # look alike: fullest first; then the merely close one
    assert got[2]["remaining"] == 500 and len(got[2]) > 1
    assert 3 not in [s["id"] for s in got] and 4 not in [s["id"] for s in got]
    assert [s["id"] for s in matches(spools, parse(TAG))] == [2, 3, 9, 1, 7]    # no brand: every vendor; at most 5
    assert [s["id"] for s in matches(spools, parse(TAG), limit=2)] == [2, 3]
    assert matches(spools, parse({**TAG, "type": "ABS"})) == []


def test_routes(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            keep = hub.spools.create({"name": "PLA A", "vendor": "Sunlu", "material": "PLA", "color": "#FFAABB",
                                      "remaining": 400})
            hub.spools.create({"name": "PETG B", "vendor": "Sunlu", "material": "PETG", "color": "#FFAABB"})
            body = await (await client.post("/api/spools/openspool", json={**TAG, "brand": "Sunlu"})).json()
            assert body["spool"] == {"vendor": "Sunlu", "material": "PLA", "color": "#FFAABB"}
            assert body["temps"] == {"min": 220, "max": 240} and body["version"] == "1.0"
            assert [m["id"] for m in body["matches"]] == [keep["id"]]
            assert body["matches"][0]["remaining"] == 400
            assert {"name", "vendor", "material", "color", "slot"} <= body["matches"][0].keys()

            got = await (await client.get(f"/api/spools/{keep['id']}/openspool")).json()
            assert got == {"protocol": "openspool", "version": "1.0", "type": "PLA", "color_hex": "FFAABB",
                           "brand": "Sunlu", "min_temp": "190", "max_temp": "230"}
            assert (await client.get("/api/spools/9999/openspool")).status == 400

            resp = await client.post("/api/spools/openspool", json={"protocol": "bambu", "type": "PLA"})
            assert resp.status == 400
            assert (await resp.json())["error"] == "Dieser NFC-Tag enthält keine OpenSpool-Daten."   # conftest: de
    asyncio.run(scenario())
