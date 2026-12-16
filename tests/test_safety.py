"""Safety rules that hold whoever asks: confirmations per AI answer, the G-code check before every print start,
and the access levels of the web interface."""

import asyncio
import time

from aiohttp.test_utils import TestClient, TestServer

from ampi.__main__ import ensure_network_token, main
from ampi.hub import CheckBlocked, Hub
from ampi.printers.base import NotSupported
from ampi.web import create_app
from tests.test_gcode import GOOD_BODY, orca_file
from tests.test_server import FakeDriver, add_fake_printer


class PrintingDriver(FakeDriver):
    """A U1 that can start prints and hands out its files."""

    def __init__(self, cfg, on_update, files):
        super().__init__(cfg, on_update)
        self.files = files

    async def download(self, filename):
        if self.files is None:
            raise NotSupported("no download")
        return self.files[filename]

    async def start_print(self, filename):
        self.calls.append(("start", filename))


def add_printing_printer(hub: Hub, files) -> PrintingDriver:
    driver = PrintingDriver({"id": "u1", "name": "U1"}, hub._on_state, files)
    fake = add_fake_printer(hub)
    driver.state = fake.state
    driver.state.status, driver.state.model = "standby", "u1"
    hub.drivers["u1"] = driver
    return driver


GOOD = orca_file(GOOD_BODY)
WRONG = orca_file(GOOD_BODY, model="Bambu Lab A1 mini")


# --- Confirmations ----------------------------------------------------------
def test_yes_confirms_only_the_last_answer(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_fake_printer(hub)
        old = await hub.propose("u1", "pause", {}, source="ai", turn="t1")      # from an earlier answer
        hub.assistant._turn = "t2"
        await hub.propose("u1", "heaters_off", {}, source="ai", turn="t2")
        answer = await hub.chat("ja", speak=False)
        assert driver.calls == ["heaters_off"] and list(hub.pending) == [old.id]
        assert "Heizungen" in answer["text"] or "heizungen" in answer["text"]
        # Another "yes": nothing of the last answer is left – the older action is not confirmed by it
        answer = await hub.chat("ja", speak=False)
        assert driver.calls == ["heaters_off"] and answer["text"].startswith("Aus meiner letzten Antwort")

    asyncio.run(scenario())


def test_expired_actions_are_not_confirmed(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_fake_printer(hub)
        hub.assistant._turn = "t1"
        pending = await hub.propose("u1", "pause", {}, source="ai", turn="t1")
        pending.expires = time.time() - 1
        answer = await hub.chat("ja, bitte", speak=False)
        assert driver.calls == [] and answer["text"].startswith("Aus meiner letzten Antwort")
        assert await hub.confirm(pending.id) == "Diese Aktion ist abgelaufen. Bitte noch einmal fragen."
        assert driver.calls == [] and not hub.pending

    asyncio.run(scenario())


def test_several_actions_with_a_cancel_need_their_buttons(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_fake_printer(hub)
        hub.assistant._turn = "t1"
        await hub.propose("u1", "set_temperature", {"heater": "Kopf 1", "target": 0}, source="ai", turn="t1")
        cancel = await hub.propose("u1", "cancel", {}, source="ai", turn="t1")
        answer = await hub.chat("ja", speak=False)
        assert driver.calls == [] and "einzeln" in answer["text"] and cancel.description in answer["text"]
        assert len(hub.pending) == 2
        # Several harmless actions of one answer may be confirmed together
        hub.pending.clear()
        hub.assistant._turn = "t2"
        await hub.propose("u1", "set_temperature", {"heater": "Kopf 1", "target": 200}, source="ai", turn="t2")
        await hub.propose("u1", "heaters_off", {}, source="ai", turn="t2")
        await hub.chat("ja", speak=False)
        assert driver.calls == [("temp", "Kopf 1", 200.0), "heaters_off"] and not hub.pending

    asyncio.run(scenario())


# --- G-code check before every print start -----------------------------------
def test_print_start_is_checked_and_blocked_on_errors(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_printing_printer(hub, {"gut.gcode": GOOD, "falsch.gcode": WRONG})
        runs = []
        analyze = hub.analyze_gcode

        async def counting(data, filename, printer_id=""):
            runs.append(filename)
            return await analyze(data, filename, printer_id)
        hub.analyze_gcode = counting

        await hub.analyze_printer_file("u1", "gut.gcode")                 # the user or the AI checked it
        await hub.perform("u1", "start_print", {"file": "gut.gcode"})
        assert driver.calls == [("start", "gut.gcode")] and runs == ["gut.gcode"]     # cached, not checked twice

        driver.state.status = "standby"
        try:
            await hub.perform("u1", "start_print", {"file": "falsch.gcode"}, source="confirmed")
        except CheckBlocked as exc:
            assert exc.code == "gcode_check" and "Druck nicht gestartet" in str(exc)
        else:
            raise AssertionError("a file with errors must not start")
        # "force" counts only for a person in the UI, never for a confirmed AI proposal
        try:
            await hub.perform("u1", "start_print", {"file": "falsch.gcode", "force": True}, source="confirmed")
        except CheckBlocked:
            pass
        else:
            raise AssertionError("the AI path must not skip the check")
        assert driver.calls == [("start", "gut.gcode")]
        await hub.perform("u1", "start_print", {"file": "falsch.gcode", "force": True}, source="user")
        assert driver.calls[-1] == ("start", "falsch.gcode")
        assert "G-Code-Prüfung übersprungen" in hub.events[-1]["text"]

    asyncio.run(scenario())


def test_unreadable_files_need_an_explicit_decision(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_printing_printer(hub, None)        # like FlashForge: no download
            try:
                await hub.perform("u1", "start_print", {"file": "x.gcode"})
            except CheckBlocked as exc:
                assert exc.code == "unchecked"
            assert driver.calls == []
            resp = await client.post("/api/printers/u1/action", json={"action": "start_print",
                                                                     "params": {"file": "x.gcode"}})
            assert resp.status == 409 and (await resp.json())["code"] == "unchecked"
            resp = await client.post("/api/printers/u1/action", json={"action": "start_print",
                                                                     "params": {"file": "x.gcode", "force": True}})
            assert resp.status == 200 and driver.calls == [("start", "x.gcode")]

    asyncio.run(scenario())


# --- Access levels ----------------------------------------------------------
def test_monitoring_token_can_watch_but_not_control(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["server"].update(access_token="voll-123", read_token="lesen-456")
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)                  # after the start, which loads the configured printers
            assert (await client.get("/api/state")).status == 401
            login = await client.post("/api/login", json={"token": "lesen-456"})
            assert login.status == 200 and (await login.json())["level"] == "read"
            assert (await (await client.get("/api/auth")).json())["level"] == "read"
            assert (await client.get("/api/state")).status == 200
            assert (await client.get("/api/events")).status == 200
            denied = await client.get("/api/config")
            assert denied.status == 403 and "Überwachen" in (await denied.json())["error"]
            assert (await client.post("/api/printers/u1/action", json={"action": "pause"})).status == 403
            assert driver.calls == []
            login = await client.post("/api/login", json={"token": "voll-123"})
            assert (await login.json())["level"] == "full"
            assert (await client.post("/api/printers/u1/action", json={"action": "pause"})).status == 200
        bearer = {"Authorization": "Bearer lesen-456"}
        async with TestClient(TestServer(create_app(hub))) as client:
            assert (await client.get("/api/state", headers=bearer)).status == 200
            assert (await client.post("/api/chat", json={"text": "hi"}, headers=bearer)).status == 403

    asyncio.run(scenario())


def test_network_always_has_a_token(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AMPI_DATA", str(tmp_path))      # restored afterwards; "ampi token --data" sets it too
    hub = Hub(tmp_path)
    assert not ensure_network_token(hub, network=False) and not hub.config.get("server", "access_token")
    assert ensure_network_token(hub, network=True)
    token = hub.config.get("server", "access_token")
    assert len(token) >= 20 and not ensure_network_token(hub, network=True)
    assert Hub(tmp_path).config.get("server", "access_token") == token        # stored in config.json

    try:
        main(["token", "--data", str(tmp_path)])
    except SystemExit as exit_:
        assert exit_.code == 0
    assert token in capsys.readouterr().out

    async def scenario():
        async with TestClient(TestServer(create_app(hub, network=True))) as client:
            await client.post("/api/login", json={"token": token})
            cfg = await (await client.get("/api/config")).json()
            cfg["server"]["access_token"] = ""
            resp = await client.put("/api/config", json=cfg)
            assert resp.status == 400 and "Zugangstoken" in (await resp.json())["error"]
            cfg["server"].update(access_token="neu-1", read_token="neu-1")
            assert (await client.put("/api/config", json=cfg)).status == 400
        assert hub.config.get("server", "access_token") == token

    asyncio.run(scenario())
