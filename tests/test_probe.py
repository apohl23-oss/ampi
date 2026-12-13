"""Connection test in the settings (printers/probe.py): what the user learns when a printer entry does or does not work."""

import asyncio
import socket

from aiohttp.test_utils import TestClient, TestServer

from ampi.config import normalize_printer
from ampi.hub import Hub
from ampi.printers import flashforge, probe
from ampi.web import create_app
from tests.test_flashforge import CODE, SERIAL, FakeCreator5
from tests.test_server import FakeDriver


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def creator(**overrides) -> dict:
    return normalize_printer({"id": "c5", "name": "C5", "type": "flashforge", "host": "127.0.0.1", "serial": SERIAL,
                              "access_code": CODE, "model": "creator5pro", **overrides}, set())


async def with_creator(fake: FakeCreator5, monkeypatch, scenario):
    server = TestServer(fake.app)
    await server.start_server()
    monkeypatch.setattr(flashforge, "API_PORT", server.port)
    # Only the FlashForge port answers on this address, as on a real Creator 5
    monkeypatch.setattr(probe, "FAMILIES", (("bambu", free_port(), "Bambu Lab (LAN)"),
                                            ("flashforge", server.port, "FlashForge Creator 5 (LAN)"),
                                            ("moonraker", free_port(), "Klipper / Moonraker")))
    try:
        return await scenario()
    finally:
        await server.close()


def test_working_printer_reports_its_state(monkeypatch):
    result = asyncio.run(with_creator(FakeCreator5(), monkeypatch, lambda: probe.check_connection(creator())))
    assert result == {"ok": True, "message": "Verbindung steht: C5 meldet „bereit“.", "hint": ""}


def test_result_is_taken_before_the_driver_stops(monkeypatch):
    """Bambu reports offline while it disconnects; the test must still say that the connection worked."""
    class OfflineOnClose(FakeDriver):
        async def run(self):
            self.state.online, self.state.status = True, "standby"
            self.publish()
            await asyncio.sleep(3600)

        async def close(self):
            self.set_offline()
    monkeypatch.setattr(probe, "create_driver", lambda cfg, on_update: OfflineOnClose(cfg, on_update))
    result = asyncio.run(probe.check_connection({"id": "x1c", "name": "X1C", "type": "bambu", "host": "127.0.0.1"}))
    assert result == {"ok": True, "message": "Verbindung steht: X1C meldet „bereit“.", "hint": ""}


def test_refused_login_is_shown_without_a_type_hint(monkeypatch):
    result = asyncio.run(with_creator(FakeCreator5(), monkeypatch,
                                      lambda: probe.check_connection(creator(access_code="wrong"))))
    assert not result["ok"] and result["message"] and result["hint"] == ""      # the type is right


def test_flashforge_entered_as_klipper_gets_a_type_hint(monkeypatch):
    """The colleague's case: the Creator 5 answers, but as a Klipper printer the connection is refused."""
    closed = free_port()

    async def scenario():
        cfg = normalize_printer({"id": "c5", "name": "C5", "type": "moonraker", "host": "127.0.0.1",
                                 "port": closed}, set())
        return await probe.check_connection(cfg, timeout=5)
    result = asyncio.run(with_creator(FakeCreator5(), monkeypatch, scenario))
    assert not result["ok"] and "verweigert aber die Verbindung" in result["message"]
    assert result["hint"] == "Unter dieser Adresse antwortet ein Drucker vom Typ „FlashForge Creator 5 (LAN)“: Wähle diesen Typ."


def test_missing_fields_and_silent_hosts():
    async def scenario():
        missing = await probe.check_connection(creator(serial="", access_code=""))
        # A host that accepts the connection but never answers (like a sleeping printer behind a proxy)
        writers = []

        async def hang(reader, writer):
            writers.append(writer)
            await reader.read()                          # until the test closes the connection
        server = await asyncio.start_server(hang, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            cfg = normalize_printer({"id": "k", "name": "K", "type": "moonraker", "host": "127.0.0.1", "port": port},
                                    set())
            silent = await probe.check_connection(cfg, timeout=1)
        finally:
            for writer in writers:
                writer.close()
            server.close()
            await server.wait_closed()
        return missing, silent
    missing, silent = asyncio.run(scenario())
    assert not missing["ok"] and missing["message"].startswith("Es fehlt noch: Seriennummer und Prüfcode")
    assert not silent["ok"] and "Keine Antwort von 127.0.0.1" in silent["message"]


def test_explain_in_words():
    assert "verweigert" in probe.explain(ConnectionRefusedError(61, "refused"), "192.168.1.50")
    assert "Keine Antwort" in probe.explain(asyncio.TimeoutError(), "192.168.1.50")
    assert "nicht erreichbar (No route to host)" in probe.explain(OSError(113, "No route to host"), "192.168.1.50")


def test_api_uses_the_saved_secret_and_needs_full_access(tmp_path, monkeypatch):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["server"].update(access_token="full-token", read_token="read-token")
        hub.config.update({"printers": [{**creator(), "enabled": False}]})      # saved, not running
        async with TestClient(TestServer(create_app(hub))) as client:
            entry = {**hub.config.public()["printers"][0], "enabled": True}
            assert entry["access_code"] == "********"                         # what the settings form holds
            read = await client.post("/api/printer-test", json=entry, headers={"Authorization": "Bearer read-token"})
            full = await client.post("/api/printer-test", json=entry, headers={"Authorization": "Bearer full-token"})
            return read.status, await full.json()
    status, result = asyncio.run(with_creator(FakeCreator5(), monkeypatch, scenario))
    assert status == 403 and result["ok"], result
