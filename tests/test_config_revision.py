"""A settings page left open may not save its old copy over what somebody else saved meanwhile: the settings carry a
revision, a save with a stale one is refused, and every save tells the open pages."""

import asyncio

from aiohttp.test_utils import TestClient, TestServer

from ampi.config import Config
from ampi.hub import Hub
from ampi.web import create_app


def test_the_revision_follows_the_content_and_survives_a_restart(tmp_path):
    cfg = Config(tmp_path / "config.json")
    first = cfg.revision
    assert first == Config(tmp_path / "config.json").revision            # a restart changes nothing
    cfg.update({"general": {**cfg.get("general"), "language": "en"}})
    assert cfg.revision != first
    cfg.update({"general": {**cfg.get("general"), "language": "en"}})    # saving the same again: same revision
    assert cfg.revision == Config(tmp_path / "config.json").revision


def run(tmp_path, scenario):
    async def main():
        hub = Hub(tmp_path)
        sent: list[dict] = []
        original = hub.broadcast

        async def broadcast(message: dict) -> None:
            sent.append(message)
            await original(message)

        hub.broadcast = broadcast
        try:
            async with TestClient(TestServer(create_app(hub))) as client:
                return await scenario(hub, client, sent)
        finally:
            await hub.stop()

    return asyncio.run(main())


def test_a_page_with_an_old_copy_cannot_overwrite_a_newer_save(tmp_path):
    async def scenario(hub, client, sent):
        page_a = await (await client.get("/api/config")).json()
        page_b = await (await client.get("/api/config")).json()
        assert page_a["_revision"] == hub.config.revision

        page_b["announce"]["enabled"] = False                          # browser B saves first
        resp = await client.put("/api/config", json=page_b)
        assert resp.status == 200
        saved = await resp.json()
        assert saved["_revision"] == hub.config.revision != page_a["_revision"]

        page_a["ai"]["temperature"] = 0.9                               # browser A still holds the old copy
        resp = await client.put("/api/config", json=page_a)
        answer = await resp.json()
        assert resp.status == 409 and answer["code"] == "config_changed"
        assert "anderswo geändert" in answer["error"]
        assert hub.config.get("announce", "enabled") is False           # B's save is still there
        assert hub.config.get("ai", "temperature") == 0.4

        page_a = await (await client.get("/api/config")).json()         # A loads again, then saves
        page_a["ai"]["temperature"] = 0.9
        assert (await client.put("/api/config", json=page_a)).status == 200
        assert hub.config.get("ai", "temperature") == 0.9 and hub.config.get("announce", "enabled") is False

    run(tmp_path, scenario)


def test_a_script_without_revision_saves_as_before(tmp_path):
    async def scenario(hub, client, sent):
        resp = await client.put("/api/config", json={"announce": {**hub.config.get("announce"), "enabled": False}})
        assert resp.status == 200 and hub.config.get("announce", "enabled") is False
        assert "_revision" not in hub.config.data                       # never stored with the settings

    run(tmp_path, scenario)


def test_every_save_tells_the_open_pages(tmp_path):
    async def scenario(hub, client, sent):
        page = await (await client.get("/api/config")).json()
        page["announce"]["enabled"] = False
        assert (await client.put("/api/config", json=page)).status == 200
        hub.config.update({"general": {**hub.config.get("general"), "language": "en"}})   # e.g. the header switch
        await asyncio.sleep(0.05)
        notices = [m for m in sent if m.get("type") == "config"]
        assert len(notices) == 2 and notices[-1]["revision"] == hub.config.revision

    run(tmp_path, scenario)


def test_storage_and_building_blocks_leave_the_revision_alone(tmp_path):
    # Both have routes of their own and PUT /api/config drops them: switching one may not make a page's save stale
    cfg = Config(tmp_path / "config.json")
    cfg.update({"printers": [{"id": "u1", "name": "U1", "type": "demo"}]})
    told: list[str] = []
    cfg.listeners.append(lambda: told.append(cfg.revision))
    first = cfg.revision
    cfg.update({"plugins": {"printer.demo": {"enabled": False}}})
    cfg.update({"storage": {"u1": {"own_uploads": False, "cache_days": 7}}})
    assert cfg.get("storage") == {"u1": {"own_uploads": False, "cache_days": 7}}      # both were really saved
    assert cfg.get("plugins")["printer.demo"]["enabled"] is False
    assert cfg.revision == first and told == []
    cfg.update({"announce": {**cfg.get("announce"), "enabled": False}})
    assert cfg.revision != first and told == [cfg.revision]


def test_a_failing_listener_does_not_undo_the_save(tmp_path):
    cfg = Config(tmp_path / "config.json")

    def broken():
        raise RuntimeError("boom")

    cfg.listeners.append(broken)
    cfg.update({"announce": {**cfg.get("announce"), "enabled": False}})
    assert Config(tmp_path / "config.json").get("announce", "enabled") is False
