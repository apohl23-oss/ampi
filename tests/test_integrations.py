"""Connections to other programs and the history: SQLite, webhooks, Prometheus metrics, the MCP server and the
independent image recognition."""

import asyncio
import hashlib
import hmac
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ampi.__main__ import main
from ampi.db import Database
from ampi.hub import Hub
from ampi.llm.openai_compat import OpenAICompatProvider
from ampi.metrics import render
from ampi.monitor import Event
from ampi.vision import WARM_UP_S, parse_answer
from ampi.web import create_app
from ampi.webhooks import build as build_async, wants
from tests.test_server import add_fake_printer
from tests.test_plugin_vision import install_fake_vision

JPEG = b"\xff\xd8camera\xff\xd9"


def camera_printer(hub):
    driver = add_fake_printer(hub)
    driver.state.camera = True

    async def snapshot():
        return JPEG, "image/jpeg"
    driver.snapshot = snapshot
    return driver


# --- SQLite -----------------------------------------------------------------
def test_database_imports_jsonl_and_keeps_history(tmp_path):
    events = [{"printer_id": "u1", "printer_name": "U1", "kind": "print_started", "severity": "info", "text": f"e{i}",
               "action": "none", "ts": 1000.0 + i, "image": ""} for i in range(5)]
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    jobs = [{"printer_id": "u1", "printer": "U1", "file": "a.gcode", "started": 1, "ended": 3601, "duration_s": 3600,
             "result": "fertig", "filament_mm": 2500},
            {"printer_id": "u1", "printer": "U1 neu", "file": "b.gcode", "started": 5, "ended": 1805,
             "duration_s": 1800, "result": "abgebrochen", "filament_mm": 500}]
    (tmp_path / "jobs.jsonl").write_text("".join(json.dumps(j) + "\n" for j in jobs), encoding="utf-8")

    hub = Hub(tmp_path)
    assert [e["text"] for e in hub.events] == ["e0", "e1", "e2", "e3", "e4"]
    assert (tmp_path / "events.jsonl.imported").exists() and not (tmp_path / "events.jsonl").exists()
    assert hub.jobs.stats()["u1"] == {"printer": "U1 neu", "jobs": 2, "fertig": 1, "abgebrochen": 1, "Fehler": 0,
                                      "hours": 1.5, "filament_m": 3.0, "success_rate": 50}
    assert [j["file"] for j in hub.jobs.recent(10)] == ["b.gcode", "a.gcode"]
    hub.db.add_event({**events[0], "text": "neu", "ts": 2000.0})
    assert Hub(tmp_path).events[-1]["text"] == "neu"          # survives a restart, no second import

    db = Database(tmp_path / "prune.db")
    for i in range(30):
        db.add_event({"kind": "x", "text": str(i), "ts": i})
    db.prune_events(keep=10)
    assert [e["text"] for e in db.recent_events(100)] == [str(i) for i in range(20, 30)]


# --- Webhooks -------------------------------------------------------------------
RECORD = {"printer_id": "u1", "printer_name": "U1", "kind": "print_finished", "severity": "info",
          "text": "U1: Druck fertig – Würfel.", "action": "none", "ts": 1797000000.0, "image": ""}


def build(hook, record, state=None):
    """webhooks.build is a coroutine since plugin API 1.1."""
    return asyncio.run(build_async(hook, record, state))


def test_webhook_formats_and_presets():
    hook = {"url": "http://x", "format": "json", "events": "important", "secret": "geheim", "enabled": True}
    body, headers = build(hook, RECORD, {"status": "complete", "progress": 1.0, "filename": "Würfel.gcode"})
    payload = json.loads(body)
    assert payload["event"] == "print_finished" and payload["printer"] == "U1" and payload["state"]["progress"] == 1.0
    expected = hmac.new(b"geheim", body, hashlib.sha256).hexdigest()
    assert headers["X-AMPI-Signature"] == f"sha256={expected}"
    assert "job" not in payload and "queue" not in payload              # only when there is something to say
    queued = {"entry": 3, "file": "clip.3mf", "reference": "Order 17", "copy": 2, "copies": 5, "status": "waiting"}
    payload = json.loads(build(hook, {**RECORD, "job": "4f2a9c", "queue": queued})[0])
    assert payload["job"] == "4f2a9c" and payload["queue"] == queued   # a shop system matches it by reference
    body, headers = build({**hook, "format": "ntfy"}, {**RECORD, "severity": "critical"})
    assert body.decode() == RECORD["text"] and headers["Priority"] == "urgent" and headers["Title"] == "AMPI – U1"
    assert json.loads(build({**hook, "format": "discord"}, RECORD)[0]) == {"content": RECORD["text"]}
    assert json.loads(build({**hook, "format": "slack"}, RECORD)[0]) == {"text": RECORD["text"]}
    assert wants(hook, "print_finished") and not wants(hook, "milestone") and not wants(hook, "action")
    assert wants({**hook, "events": "all"}, "action") and not wants({**hook, "enabled": False}, "print_finished")
    assert not wants({**hook, "events": "jobs"}, "printer_offline")


def test_events_reach_the_webhook(tmp_path):
    received = []

    async def receiver(request):
        received.append((await request.read(), dict(request.headers)))
        return web.Response(text="ok")

    async def scenario():
        app = web.Application()
        app.router.add_post("/hook", receiver)
        server = TestServer(app)
        await server.start_server()
        hub = Hub(tmp_path)
        add_fake_printer(hub)
        hub.config.data["webhooks"] = [{"id": "ha", "name": "HA", "url": str(server.make_url("/hook")),
                                        "format": "json", "events": "important", "secret": "s3", "enabled": True}]
        await hub.handle_event(Event("u1", "U1", "print_finished", "info", "U1: fertig."))
        await hub.handle_event(Event("u1", "U1", "milestone", "info", "U1: 50 %."))     # not in "important"
        for _ in range(50):
            if received:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)
        await server.close()
        assert hub.webhooks.status["ha"]["ok"] is True

    asyncio.run(scenario())
    assert len(received) == 1
    body, headers = received[0]
    assert json.loads(body)["event"] == "print_finished"
    assert headers["X-AMPI-Signature"] == "sha256=" + hmac.new(b"s3", body, hashlib.sha256).hexdigest()


# --- Prometheus -------------------------------------------------------------------
def test_metrics(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["server"].update(access_token="voll", read_token="lesen")
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)
            driver.state.name = 'U1 "Werkstatt"'
            assert (await client.get("/metrics")).status == 401
            resp = await client.get("/metrics", headers={"Authorization": "Bearer lesen"})
            return resp.status, await resp.text()

    status, text = asyncio.run(scenario())
    assert status == 200
    assert '# TYPE ampi_heater_temperature_celsius gauge' in text
    assert 'ampi_heater_temperature_celsius{printer_id="u1",printer="U1 \\"Werkstatt\\"",heater="extruder",' \
           'kind="nozzle"} 209.0' in text
    assert 'ampi_printer_status{printer_id="u1",printer="U1 \\"Werkstatt\\"",status="printing"} 1' in text
    assert 'ampi_print_progress_ratio{printer_id="u1",printer="U1 \\"Werkstatt\\""} 0.4' in text


# --- MCP ----------------------------------------------------------------------------
def rpc(method, params=None, mid=1):
    message = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if mid is not None:
        message["id"] = mid
    return message


def test_mcp_server(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["server"].update(access_token="voll", read_token="lesen")
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = camera_printer(hub)
            full = {"Authorization": "Bearer voll"}
            read = {"Authorization": "Bearer lesen"}

            async def call(message, headers, **extra):
                resp = await client.post("/mcp", json=message, headers={**headers, **extra})
                return resp.status, (await resp.json() if resp.status != 202 else None)

            assert (await client.post("/mcp", json=rpc("ping"))).status == 401
            status, init = await call(rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                         "clientInfo": {"name": "test", "version": "1"}}), full)
            assert status == 200 and init["result"]["protocolVersion"] == "2025-06-18"
            assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
            _, init = await call(rpc("initialize", {"protocolVersion": "2024-01-01"}), full)
            assert init["result"]["protocolVersion"] == "2025-11-25"
            assert (await call(rpc("notifications/initialized", mid=None), full))[0] == 202
            assert (await client.get("/mcp", headers=full)).status == 405
            status, err = await call(rpc("tools/list"), full, **{"MCP-Protocol-Version": "2026-07-28"})
            assert status == 400 and err["error"]["code"] == -32022
            assert "2025-11-25" in err["error"]["data"]["supported"]
            assert (await call(rpc("ping"), full, Origin="http://evil.example"))[0] == 403

            _, tools = await call(rpc("tools/list"), read)              # monitoring: only the read tools
            names = [t["name"] for t in tools["result"]["tools"]]
            assert "get_printer_status" in names and "start_print" not in names and "preheat" not in names
            _, tools = await call(rpc("tools/list"), full)
            assert {"start_print", "preheat", "pause_print"} <= {t["name"] for t in tools["result"]["tools"]}
            _, printers = await call(rpc("tools/call", {"name": "list_printers", "arguments": {}}), read)
            assert printers["result"]["structuredContent"]["printers"][0]["status"] == "printing"
            _, image = await call(rpc("tools/call", {"name": "get_camera_image", "arguments": {}}), read)
            assert image["result"]["content"][0]["type"] == "image"
            _, refused = await call(rpc("tools/call", {"name": "pause_print", "arguments": {}}), read)
            assert refused["result"]["isError"] and not hub.pending
            _, proposed = await call(rpc("tools/call", {"name": "pause_print", "arguments": {"printer": "U1"}}), full)
            assert proposed["result"]["structuredContent"]["status"] == "waiting for confirmation in AMPI"
            assert [p.source for p in hub.pending.values()] == ["mcp"] and driver.calls == []   # a person decides
            _, unknown = await call(rpc("tools/call", {"name": "format_disk", "arguments": {}}), full)
            assert unknown["error"]["code"] == -32602
            _, missing = await call(rpc("resources/list"), full)
            assert missing["error"]["code"] == -32601

            # Malformed requests get JSON-RPC errors, never an internal error (500)
            for message in ({**rpc("tools/call"), "params": ["pause_print"]}, {**rpc("initialize"), "params": [1]}):
                status, err = await call(message, full)
                assert status == 200 and err["error"]["code"] == -32602
            status, err = await call(rpc("tools/call", {"name": {"x": 1}, "arguments": {}}), full)
            assert status == 200 and err["error"]["code"] == -32602
            for bad_id in (None, {"x": 1}, True):
                status, err = await call({**rpc("ping"), "id": bad_id}, full)
                assert status == 400 and err["error"]["code"] == -32600 and err["id"] is None
            assert len(hub.pending) == 1                                 # none of them proposed anything

    asyncio.run(scenario())


def test_mcp_stdio_bridge(tmp_path, monkeypatch, capsys):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((json.loads(body), self.headers.get("Authorization")))
            message = json.loads(body)
            if "id" not in message:
                self.send_response(202)
                self.end_headers()
                return
            answer = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("AMPI_DATA", str(tmp_path))      # restored afterwards; "ampi mcp --data" sets it too
    Hub(tmp_path).config.update({"server": {"access_token": "tok-1", "read_token": ""}})
    lines = json.dumps(rpc("ping", mid=7)) + "\n" + json.dumps(rpc("notifications/initialized", mid=None)) + "\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(lines))
    try:
        main(["mcp", "--url", f"http://127.0.0.1:{server.server_port}/mcp", "--data", str(tmp_path)])
    except SystemExit as exit_:
        assert exit_.code == 0
    finally:
        server.shutdown()
    out = capsys.readouterr().out.strip().splitlines()
    assert [json.loads(line) for line in out] == [{"jsonrpc": "2.0", "id": 7, "result": {}}]   # nothing else on stdout
    assert [auth for _, auth in seen] == ["Bearer tok-1", "Bearer tok-1"]


# --- Image recognition -----------------------------------------------------------
def test_parse_model_answer():
    answer = parse_answer('Sure! ```json\n{"visible": true, "failure": true, "confidence": 0.92, '
                          '"reason": "Filament hängt lose"}\n```')
    assert answer == {"visible": True, "failure": True, "confidence": 0.92, "reason": "Filament hängt lose"}


def test_ai_recognition_needs_two_hits_after_the_warm_up(tmp_path, monkeypatch):
    async def scenario():
        hub = Hub(tmp_path)
        driver = camera_printer(hub)
        hub.config.data["vision"].update(enabled=True, backend="ai", action="pause")
        answers = iter([{"visible": True, "failure": True, "confidence": 0.9, "reason": "Spaghetti"}] * 5)

        async def fake_ai(data, mime):
            assert data == JPEG
            return dict(next(answers))
        install_fake_vision(monkeypatch, fake_ai)
        start = time.time()
        hub.vision._jobs["u1"] = {"since": start - 10, "hits": 0, "ewm": 0.0, "alerted": False}
        await hub.vision.check("u1")                          # in the warm-up: no alarm
        assert not any(e["kind"] == "vision_alert" for e in hub.events)
        hub.vision._jobs["u1"].update(since=start - WARM_UP_S - 1, hits=0)
        await hub.vision.check("u1")                          # first hit
        assert not any(e["kind"] == "vision_alert" for e in hub.events)
        await hub.vision.check("u1")                          # second hit in a row: alarm, with pause
        alarms = [e for e in hub.events if e["kind"] == "vision_alert"]
        assert len(alarms) == 1 and "Spaghetti" in alarms[0]["text"] and alarms[0]["image"]
        assert alarms[0]["action"] == "pause" and driver.calls == ["pause"]     # the configured reaction ran
        await hub.vision.check("u1")                          # one alarm per job
        assert len([e for e in hub.events if e["kind"] == "vision_alert"]) == 1

    asyncio.run(scenario())


def test_obico_backend_fetches_the_frame_from_ampi(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as ampi:
            camera_printer(hub)
            frames = []

            async def ml_api(request):
                url = request.query["img"]
                assert request.headers.get("Authorization") == "Bearer ml-token"
                path = url.split(str(ampi.make_url("")).rstrip("/"), 1)[1]
                frame = await ampi.get(path)                 # public, without AMPI token, only during the check
                frames.append((path, frame.status, await frame.read()))
                return web.json_response({"detections": [["failure", 0.5, [1, 2, 3, 4]],
                                                         ["failure", 0.4, [5, 6, 7, 8]]]})
            app = web.Application()
            app.router.add_get("/p/", ml_api)
            ml = TestServer(app)
            await ml.start_server()
            hub.config.data["vision"].update(backend="obico", obico_url=str(ml.make_url("")).rstrip("/"),
                                             obico_token="ml-token", frame_url=str(ampi.make_url("")).rstrip("/"))
            result = await hub.vision.check("u1", alert=False)
            await ml.close()
            assert result["score"] == 0.9 and result["boxes"] == 2
            path, status, body = frames[0]
            assert path.startswith("/vision/frame/") and status == 200 and body == JPEG
            assert (await ampi.get(path)).status == 404             # one-time address is gone afterwards
            # The smoothed score has to rise above the threshold: one high frame alone is not enough
            job = {"since": time.time() - WARM_UP_S - 1, "hits": 0, "ewm": 0.0, "alerted": False}
            hub.vision._jobs["u1"] = job
            assert not hub.vision._judge("u1", {"score": 0.9}, time.time())
            for _ in range(20):
                alarm = hub.vision._judge("u1", {"score": 1.2}, time.time())
                if alarm:
                    break
            assert alarm and job["ewm"] > 0.78

    asyncio.run(scenario())


def test_openai_provider_sends_images(monkeypatch):
    sent = []

    async def fake_post(self, path, payload):
        sent.append(payload)
        return {"choices": [{"message": {"content": "{\"failure\": false}"}}]}

    async def model(self):
        return "vision-model"
    monkeypatch.setattr(OpenAICompatProvider, "_post", fake_post)
    monkeypatch.setattr(OpenAICompatProvider, "resolve_model", model)
    provider = OpenAICompatProvider({"base_url": "http://localhost:1/v1", "api_key": "", "model": ""}, {})
    asyncio.run(provider.chat("system", [], "Check this image.", None, None, images=[(JPEG, "image/jpeg")]))
    content = sent[0]["messages"][-1]["content"]
    assert content[0] == {"type": "text", "text": "Check this image."}
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
