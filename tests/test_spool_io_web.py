"""Filament library export and import over HTTP: who may download it, what the files look like, that a dry run
writes nothing, and that an import changes spools, material profiles and the printers' view together."""

import asyncio
import csv
import io
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi.hub import Hub
from ampi.web import create_app
from tests.test_server import add_fake_printer

PROFILE = {"name": "PCTG", "nozzle": 250, "bed": 80}     # not among the default profiles


def _hub(tmp_path) -> Hub:
    hub = Hub(tmp_path)
    hub.config.data["server"].update(access_token="full-token", read_token="read-token")
    return hub


FULL = {"Authorization": "Bearer full-token"}


async def _stock(client) -> None:
    for spool in ({"vendor": "Sunlu", "material": "PLA", "color": "#FF0000", "price": 20, "notes": "=1+1"},
                  {"vendor": "Polymaker", "material": "PETG", "color": "#00FF00", "printer_id": "u1", "slot": "0"}):
        assert (await client.post("/api/spools", json=spool, headers=FULL)).status == 200


def test_export_needs_full_access_and_names_the_file(tmp_path):
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            add_fake_printer(hub)
            await _stock(client)
            refused = await client.get("/api/spools/export", headers={"Authorization": "Bearer read-token"})
            assert refused.status == 403                         # prices and notes are no monitoring data
            resp = await client.get("/api/spools/export", headers=FULL)
            assert resp.status == 200 and "ampi-filament-" in resp.headers["Content-Disposition"]
            doc = json.loads(await resp.read())
            assert doc["format"] == "ampi-filament-library" and len(doc["spools"]) == 2
            assert all("printer_id" not in s and "tag" not in s and "id" not in s for s in doc["spools"])
            assert "materials" not in doc
            doc = await (await client.get("/api/spools/export?assignments=1&materials=1", headers=FULL)).json()
            assert {(s["printer_id"], s["slot"]) for s in doc["spools"]} == {("", ""), ("u1", "0")}
            assert "profiles" in doc["materials"]

    asyncio.run(scenario())


def test_csv_export_is_safe_for_a_spreadsheet(tmp_path):
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            await _stock(client)
            resp = await client.get("/api/spools/export?format=csv", headers=FULL)
            body = await resp.read()
            assert resp.status == 200 and resp.content_type == "text/csv" and body.startswith(b"\xef\xbb\xbf")
            assert ".csv" in resp.headers["Content-Disposition"]
            text = body.decode("utf-8-sig")
            delimiter = ";" if text.split("\r\n", 1)[0].count(";") else ","
            rows = list(csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter))
            assert {r["vendor"] for r in rows} == {"Sunlu", "Polymaker"}
            assert "'=1+1" in {r["notes"] for r in rows}     # no formula when the spreadsheet opens it

    asyncio.run(scenario())


def test_dry_run_writes_nothing_and_an_import_adds(tmp_path):
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            await _stock(client)
            doc = await (await client.get("/api/spools/export?materials=1", headers=FULL)).json()
            doc["materials"]["profiles"].append(PROFILE)
            body = json.dumps(doc).encode()
            dry = await client.post("/api/spools/import?mode=add&materials=1&dry_run=1", data=body, headers=FULL)
            answer = await dry.json()
            assert dry.status == 200 and answer["dry_run"] is True
            assert answer["new"] == 2 and answer["materials_new"] == 1
            assert len(hub.spools.list()) == 2 and not any(p["name"] == "PCTG" for p in hub.materials)

            done = await (await client.post("/api/spools/import?mode=add&materials=1", data=body, headers=FULL)).json()
            assert done["new"] == 2 and "backup" not in done
            assert len(hub.spools.list()) == 4
            assert any(p["name"] == "PCTG" for p in hub.materials)

    asyncio.run(scenario())


def test_merge_updates_and_replace_keeps_a_backup(tmp_path):
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            await _stock(client)
            doc = await (await client.get("/api/spools/export", headers=FULL)).json()
            for spool in doc["spools"]:
                spool["remaining"] = 123
            body = json.dumps(doc).encode()
            merged = await (await client.post("/api/spools/import?mode=merge", data=body, headers=FULL)).json()
            assert merged["updated"] == 2 and merged["new"] == 0
            assert {s["remaining"] for s in hub.spools.list()} == {123}

            one = {**doc, "spools": doc["spools"][:1]}
            replaced = await (await client.post("/api/spools/import?mode=replace", data=json.dumps(one).encode(),
                                                headers=FULL)).json()
            assert len(hub.spools.list()) == 1
            backups = list((tmp_path / "backups").glob("filament-*.json"))
            assert len(backups) == 1 and replaced["backup"] == str(backups[0])
            saved = json.loads(backups[0].read_text(encoding="utf-8"))
            assert len(saved["spools"]) == 2 and "materials" in saved       # complete, to undo a wrong file
            again = await (await client.post("/api/spools/import?mode=replace", data=json.dumps(one).encode(),
                                             headers=FULL)).json()
            assert again["backup"] != replaced["backup"]                    # the first backup stays
            assert len(list((tmp_path / "backups").glob("filament-*.json"))) == 2

    asyncio.run(scenario())


def test_a_file_that_is_no_library_changes_nothing(tmp_path):
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            await _stock(client)
            for body in (b"", b"not json", json.dumps({"format": "other"}).encode(),
                         json.dumps({"format": "ampi-filament-library", "version": 99, "spools": []}).encode()):
                resp = await client.post("/api/spools/import?mode=replace", data=body, headers=FULL)
                assert resp.status == 400 and (await resp.json())["error"]
            unknown = json.dumps({"format": "ampi-filament-library", "version": 1, "spools": []}).encode()
            assert (await client.post("/api/spools/import?mode=wipe", data=unknown, headers=FULL)).status == 400
            assert len(hub.spools.list()) == 2 and not (tmp_path / "backups").exists()
            read = await client.post("/api/spools/import", data=unknown, headers={"Authorization": "Bearer read-token"})
            assert read.status == 403

    asyncio.run(scenario())


def test_slots_and_tags_only_when_asked_and_only_for_printers_here(tmp_path):
    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            add_fake_printer(hub)
            doc = {"format": "ampi-filament-library", "version": 1, "spools": [
                {"vendor": "Bambu Lab", "material": "PLA", "color": "#000000", "printer_id": "u1", "slot": "1",
                 "tag": "bambu:0123456789abcdef"},
                {"vendor": "Bambu Lab", "material": "PLA", "color": "#FFFFFF", "printer_id": "x1c", "slot": "0"}]}
            body = json.dumps(doc).encode()
            plain = await (await client.post("/api/spools/import?dry_run=1", data=body, headers=FULL)).json()
            assert plain["new"] == 2 and plain["warnings"] == []              # slots and tags ignored silently
            moved = await (await client.post("/api/spools/import?assignments=1&tags=1", data=body,
                                             headers=FULL)).json()
            assert any("x1c" in w for w in moved["warnings"])                # no such printer here
            spools = {s["color"]: s for s in hub.spools.list()}
            assert (spools["#000000"]["printer_id"], spools["#000000"]["slot"]) == ("u1", "1")
            assert spools["#000000"]["tag"] == "bambu:0123456789abcdef"
            assert spools["#FFFFFF"]["printer_id"] == ""
            assert hub.spools.in_slot("u1", "1")["color"] == "#000000"        # the printers' view knows it

    asyncio.run(scenario())


def test_a_foreign_web_page_cannot_import(tmp_path):
    """Without an access token everything local is open, so the browser of the user must not import for a page
    it happens to show: a plain form or fetch() from another site sends its Origin along."""
    async def scenario():
        hub = Hub(tmp_path)                                      # no token: local access is "full"
        async with TestClient(TestServer(create_app(hub))) as client:
            assert (await client.post("/api/spools", json={"vendor": "Sunlu", "material": "PLA"})).status == 200
            doc = json.dumps({"format": "ampi-filament-library", "version": 1, "spools": []})
            foreign = await client.post("/api/spools/import?mode=replace", data=doc,
                                        headers={"Origin": "https://evil.example", "Content-Type": "text/plain"})
            assert foreign.status == 403 and len(hub.spools.list()) == 1
            assert not (tmp_path / "backups").exists()
            own = await client.post("/api/spools/import?mode=add&dry_run=1", data=doc,
                                    headers={"Origin": f"http://{client.host}:{client.port}"})
            assert own.status == 200
    asyncio.run(scenario())


def test_a_body_without_length_stops_at_the_limit(tmp_path, monkeypatch):
    """A chunked upload has no Content-Length: reading stops at the limit instead of buffering the whole body."""
    from ampi import spool_io
    monkeypatch.setattr(spool_io, "MAX_BYTES", 1000)
    monkeypatch.setattr(spool_io, "parse", lambda raw: pytest.fail("the whole body was read"))

    async def scenario():
        hub = _hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            async def body():
                for _ in range(50):
                    yield b" " * 100
            r = await client.post("/api/spools/import?mode=add", data=body(), headers=FULL)
            assert r.status == 400 and "MB" in (await r.json())["error"]
    asyncio.run(scenario())
