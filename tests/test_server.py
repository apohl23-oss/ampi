"""Webserver, Anmeldung und der Bestätigungsablauf des KI-Assistenten."""

import asyncio

from aiohttp.test_utils import TestClient, TestServer

from ampi import i18n
from ampi.hub import Hub
from ampi.model import Heater
from ampi.printers.base import PrinterDriver, PrinterError
from ampi.web import WEB_DIR, create_app
from tests.web_scripts import WEB_DIR as WEB_SCRIPTS_DIR, browser_script_paths


class FakeDriver(PrinterDriver):
    kind = "moonraker"

    def __init__(self, cfg, on_update):
        super().__init__(cfg, on_update)
        self.calls = []

    async def run(self):
        await asyncio.sleep(3600)

    async def pause(self):
        self.calls.append("pause")

    async def resume(self):
        self.calls.append("resume")

    async def cancel(self):
        self.calls.append("cancel")

    async def set_temperature(self, heater_id, target):
        self.calls.append(("temp", heater_id, target))

    async def set_fan(self, fan_id, speed):
        self.calls.append(("fan", fan_id, speed))

    async def heaters_off(self):
        self.calls.append("heaters_off")


def add_fake_printer(hub: Hub) -> FakeDriver:
    driver = FakeDriver({"id": "u1", "name": "U1"}, hub._on_state)
    driver.state.online = True
    driver.state.status = "printing"
    driver.state.progress = 0.4
    driver.state.heaters = [Heater("extruder", "Kopf 1", "nozzle", 209.0, 210.0)]
    hub.drivers["u1"] = driver
    hub.states["u1"] = driver.state
    return driver


def test_api_and_token(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.get("/")
            assert resp.status == 200 and "AMPI" in await resp.text()
            for script in browser_script_paths():
                # no-cache makes the browser revalidate every script after an update, so it never runs a new
                # script next to a stale one from its cache (the scripts share one global scope)
                script_resp = await client.get("/static/" + script.relative_to(WEB_SCRIPTS_DIR).as_posix())
                assert script_resp.status == 200, script
                assert script_resp.headers.get("Cache-Control") == "no-cache", script
            assert await (await client.get("/api/state")).json() == []
            async with client.ws_connect("/ws") as ws:
                hello = await ws.receive_json()
                assert hello["type"] == "hello" and hello["client"]["tts_provider"] == "browser"

            cfg = await (await client.get("/api/config")).json()
            cfg["server"]["access_token"] = "abc123"
            assert (await client.put("/api/config", json=cfg)).status == 200
            assert (await client.get("/api/config")).status == 401
            assert (await client.post("/api/login", json={"token": "falsch"})).status == 401
            assert (await client.get("/api/state", headers={"Authorization": "Bearer abc123"})).status == 200
            assert (await client.post("/api/login", json={"token": "abc123"})).status == 200
            public = await (await client.get("/api/config")).json()
            assert public["server"]["access_token"] == "********"
            assert (await client.get("/")).status == 200      # Startseite bleibt für die Anmeldung erreichbar

    asyncio.run(scenario())


def test_the_page_carries_ampis_language(tmp_path):
    source = (WEB_DIR / "index.html").read_text(encoding="utf-8")

    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.get("/")
            text = await resp.text()
            assert resp.status == 200
            assert '<html lang="de"' in text and '<html lang="en"' not in text
            assert resp.headers["Cache-Control"] == "no-cache"
            assert resp.content_type == "text/html"
            assert text == source.replace('<html lang="en"', '<html lang="de"', 1)
            # The same file through the static folder leads to "/", which carries the language
            alias = await client.get("/static/index.html", allow_redirects=False)
            assert alias.status == 302 and alias.headers["Location"] == "/"
            i18n.set_language("en")
            resp = await client.get("/")
            text = await resp.text()
            assert resp.status == 200 and '<html lang="en"' in text and text == source

    asyncio.run(scenario())


def test_manual_action_and_validation(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)   # nach dem Start, sonst räumt reload_printers() ihn weg
            resp = await client.post("/api/printers/u1/action",
                                     json={"action": "set_temperature", "params": {"heater": "Kopf 1", "target": 215}})
            assert resp.status == 200 and "215" in (await resp.json())["message"]
            resp = await client.post("/api/printers/u1/action",
                                     json={"action": "set_temperature", "params": {"heater": "Bett 9", "target": 60}})
            assert resp.status == 400
            resp = await client.post("/api/printers/u1/action", json={"action": "rm -rf"})
            assert resp.status == 400
        assert driver.calls == [("temp", "Kopf 1", 215.0)]

    asyncio.run(scenario())


def test_a_printer_that_answers_too_late_gets_a_message_not_an_empty_internal_error(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)
            driver.state.status = "paused"           # only a paused print can be resumed (policy.py)

            async def resume():
                raise TimeoutError()             # what aiohttp raises when the printer does not answer in time
            driver.resume = resume
            resp = await client.post("/api/printers/u1/action", json={"action": "resume"})
            body = await resp.json()
        assert resp.status == 504 and "nicht rechtzeitig geantwortet" in body["error"]

    asyncio.run(scenario())


def test_assistant_proposes_then_confirms(tmp_path, monkeypatch):
    from ampi.llm.openai_compat import OpenAICompatProvider

    async def scenario():
        hub = Hub(tmp_path)
        driver = add_fake_printer(hub)
        hub.config.data["ai"]["providers"][0]["model"] = "testmodell"
        replies = [
            {"choices": [{"message": {"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "pause_print", "arguments": "{\"printer\": \"U1\"}"}}]}}]},
            {"choices": [{"message": {"content": "<think>kurz überlegen</think>Ich habe die Pause vorbereitet. Bestätigst du?"}}]},
        ]
        sent = []

        async def fake_post(self, path, payload):
            sent.append(payload)
            return replies.pop(0)

        monkeypatch.setattr(OpenAICompatProvider, "_post", fake_post)
        answer = await hub.chat("Pausiere bitte den Druck", speak=False)
        assert answer["text"] == "Ich habe die Pause vorbereitet. Bestätigst du?"
        assert answer["provider"] == "Lokales Modell"
        assert len(hub.pending) == 1 and driver.calls == []      # noch nichts ausgeführt
        assert sent[0]["tools"] and sent[1]["messages"][-1]["role"] == "tool"
        assert "Kopf 1" in sent[0]["messages"][0]["content"]       # Live-Zustand steht im Systemprompt

        answer = await hub.chat("Ja, bitte", speak=False)
        assert driver.calls == ["pause"] and not hub.pending
        assert "pausieren" in answer["text"]

    asyncio.run(scenario())


def test_assistant_rejects(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_fake_printer(hub)
        await hub.propose("u1", "cancel", {}, source="ai")
        answer = await hub.chat("nein", speak=False)
        assert "nichts" in answer["text"] and not hub.pending and driver.calls == []

    asyncio.run(scenario())


def test_gcode_upload_review_and_images(tmp_path, monkeypatch):
    from ampi.llm.openai_compat import OpenAICompatProvider
    from tests.test_gcode import GOOD_BODY, orca_file

    sent = []

    async def fake_post(self, path, payload):
        sent.append(payload)
        return {"choices": [{"message": {"content": "Gut druckbar.\n- Nichts zu ändern."}}]}

    monkeypatch.setattr(OpenAICompatProvider, "_post", fake_post)

    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["ai"]["providers"][0]["model"] = "testmodell"
        async with TestClient(TestServer(create_app(hub))) as client:
            add_fake_printer(hub)
            resp = await client.post("/api/gcode/analyze?name=box.gcode&printer=u1", data=orca_file(GOOD_BODY))
            report = await resp.json()
            assert resp.status == 200, report
            assert report["target"] == "U1" and report["printer_id"] == "u1" and report["tools"][0]["type"] == "PLA"
            resp = await client.post("/api/gcode/analyze?name=leer.gcode", data=b"")
            assert resp.status == 400
            resp = await client.post("/api/gcode/review", json=report)
            review = await resp.json()
            assert resp.status == 200 and review["text"].startswith("Gut druckbar") and review["provider"]
            assert sent[0]["max_tokens"] >= 3000 and "thumbnail" not in sent[0]["messages"][1]["content"]
            assert (await client.get("/api/images/..%2Fconfig.json")).status == 404
            hub.image_dir.mkdir()
            (hub.image_dir / "20261212-120000-u1.jpg").write_bytes(b"\xff\xd8jpeg")
            assert (await client.get("/api/images/20261212-120000-u1.jpg")).status == 200

    asyncio.run(scenario())


def test_bambu_in_cloud_mode_is_monitor_only(tmp_path):
    from ampi.printers.bambu import BambuPrinter

    async def scenario():
        hub = Hub(tmp_path)
        driver = BambuPrinter({"id": "a1", "name": "A1 mini", "model": "a1mini", "host": "1.2.3.4",
                               "serial": "S", "access_code": "x"}, hub._on_state)
        hub.drivers["a1"], hub.states["a1"] = driver, driver.state
        assert driver.state.can_control is False and driver.state.build_volume == [180, 180, 180]
        try:
            await hub.propose("a1", "pause", {}, source="ai")
            raise AssertionError("Vorschlag hätte abgelehnt werden müssen")
        except PrinterError as exc:
            assert "Cloud-Modus" in str(exc)
        try:
            await driver.pause()
            raise AssertionError("Befehl hätte abgelehnt werden müssen")
        except PrinterError:
            pass
        assert not hub.pending

    asyncio.run(scenario())
