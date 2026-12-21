"""The provider for images: camera checks, a look at a camera, label photos and the report's picture may go to another
provider than the chat – asked first, with the others in their order as the fallback."""

import asyncio

from ampi.config import Config
from ampi.hub import Hub
from ampi.llm import ProviderError
from ampi.llm.openai_compat import OpenAICompatProvider

IMAGE = (b"jpg", "image/jpeg")


def providers(*ids: str, off: tuple[str, ...] = ()) -> list[dict]:
    return [{"id": pid, "name": pid.upper(), "kind": "openai", "base_url": f"http://{pid}/v1", "model": "m",
             "enabled": pid not in off} for pid in ids]


def run(tmp_path, monkeypatch, scenario, failing: tuple[str, ...] = ()):
    asked: list[tuple[str, bool]] = []         # (provider id, with an image)

    async def post(self, path, payload):
        with_image = any(isinstance(m.get("content"), list) for m in payload["messages"])
        asked.append((self.cfg["id"], with_image))
        if self.cfg["id"] in failing:
            raise ProviderError("Server meldet 429: rate limit", 429)
        return {"choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr(OpenAICompatProvider, "_post", post)

    async def main():
        hub = Hub(tmp_path)
        try:
            await scenario(hub)
        finally:
            await hub.stop()

    asyncio.run(main())
    return asked


def configure(hub: Hub, plist: list[dict], image: str = "") -> None:
    hub.config.update({"ai": {**hub.config.get("ai"), "providers": plist, "image_provider": image}})
    hub.assistant.reset()


def test_without_a_choice_images_follow_the_chain(tmp_path, monkeypatch):
    async def scenario(hub):
        configure(hub, providers("a", "b"))
        _answer, name = await hub.assistant.ask_image("prompt", "look", IMAGE, str)
        assert name == "A"

    assert run(tmp_path, monkeypatch, scenario) == [("a", True)]


def test_the_chosen_provider_gets_the_images_and_the_chat_keeps_its_order(tmp_path, monkeypatch):
    async def scenario(hub):
        configure(hub, providers("a", "b", "c"), image="c")
        assert hub.assistant.image_ids() == ["c", "a", "b"]
        _answer, name = await hub.assistant.ask_image("prompt", "look", IMAGE, str)
        assert name == "C"
        await hub.chat("Wie geht's?", speak=False)
        report, by = await hub.assistant.analyze("report", "{}", IMAGE)     # the report after a print, with picture
        assert by == "C"
        _report, by = await hub.assistant.analyze("report", "{}")           # without a picture: the chat's order
        assert by == "A"

    asked = run(tmp_path, monkeypatch, scenario)
    assert asked == [("c", True), ("a", False), ("c", True), ("a", False)]


def test_a_chosen_provider_that_fails_or_is_off_leaves_it_to_the_others(tmp_path, monkeypatch):
    async def failing(hub):
        configure(hub, providers("a", "b"), image="b")
        _answer, name = await hub.assistant.ask_image("prompt", "look", IMAGE, str)
        assert name == "A"                                   # e.g. the ChatGPT plan's usage limit is reached

    assert run(tmp_path, monkeypatch, failing, failing=("b",)) == [("b", True), ("a", True)]

    async def switched_off(hub):
        configure(hub, providers("a", "b", off=("b",)), image="b")
        assert hub.assistant.image_ids() == ["a"]
        await hub.assistant.ask_image("prompt", "look", IMAGE, str)

    assert run(tmp_path / "off", monkeypatch, switched_off) == [("a", True)]


def test_the_choice_is_kept_only_for_a_provider_that_exists(tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg.update({"ai": {**cfg.get("ai"), "providers": providers("a", "b"), "image_provider": "b"}})
    assert Config(tmp_path / "config.json").get("ai")["image_provider"] == "b"          # survives a restart
    cfg.update({"ai": {**cfg.get("ai"), "providers": providers("a")}})                 # b removed
    assert cfg.get("ai")["image_provider"] == ""
    cfg.update({"ai": {**cfg.get("ai"), "image_provider": ["not", "an", "id"]}})
    assert cfg.get("ai")["image_provider"] == ""
