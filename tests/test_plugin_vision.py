"""Image checks as building blocks: the two checks that come with AMPI, a check from the plugin folder, and the
reasons a missing, switched-off or broken check reaches the card without crashing anything.
"""

import asyncio
import json
import sys
import time
import types
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import __version__, plugins, printers, vision
from ampi.config import normalize_vision
from ampi.hub import Hub
from ampi.vision import AiCheck, ObicoCheck, Vision
from ampi.web import create_app
from tests.test_server import add_fake_printer

JPEG = b"\xff\xd8camera\xff\xd9"
BUILT_INS = (("ai", AiCheck), ("obico", ObicoCheck))


@pytest.fixture
def registry(monkeypatch):
    """A registry of its own with AMPI's image checks (and printers, for the hubs)."""
    fresh = plugins.Registry()
    monkeypatch.setattr(plugins, "REGISTRY", fresh)
    vision.register_builtins()
    printers.register_builtins()
    yield fresh


@pytest.fixture
def plugin_imports(monkeypatch):
    """A plugin module that was loaded and the folder put into sys.path are gone again after the test."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    known = set(sys.modules)
    yield
    for module in set(sys.modules) - known:
        sys.modules.pop(module, None)


def install_fake_vision(monkeypatch, check, key: str = "ai") -> plugins.Registry:
    """Replace an image check with a fake one for a test, the way a building block from outside would provide it.
    Existing tests that used to assign vision._ai use this instead, so the registry lookup itself is exercised."""
    module_name = f"fake_vision_{key}_{id(check)}"
    module = types.ModuleType(module_name)

    class Check:
        def __init__(self, owner):
            self.vision = owner

        async def check(self, data, mime):
            return await check(data, mime)

    module.Check = Check
    monkeypatch.setitem(sys.modules, module_name, module)
    fresh = plugins.Registry()
    monkeypatch.setattr(plugins, "REGISTRY", fresh)
    vision.register_builtins()
    fresh.register_builtin(plugins.Manifest(
        id=f"vision.{key}", kind="vision", key=key, name="Fake-Bildprüfung", version=__version__,
        api=">=1.0,<2", entry=f"{module_name}:Check", builtin=True))
    return fresh


def write_check(folder: Path, name: str = "mein_check", body: str = "") -> Path:
    """A folder building block of kind vision: plugin.json plus a small module with an entry class."""
    folder.mkdir(parents=True, exist_ok=True)
    module = f"{name}_check"
    manifest = {"id": f"vision.{name}", "kind": "vision", "key": name, "name": "Meine Bildprüfung",
                "version": "1.2.0", "api": ">=1.0,<2", "entry": f"{module}:MeinCheck",
                "description": "Eine Bildprüfung aus dem Plugin-Ordner.",
                "fields": [{"key": "threshold", "label": "Schwelle", "type": "num"}]}
    (folder / plugins.PLUGIN_FILE).write_text(json.dumps(manifest), encoding="utf-8")
    code = body or (
        "class MeinCheck:\n"
        "    def __init__(self, owner):\n"
        "        self.vision = owner\n"
        "    async def check(self, data, mime):\n"
        "        return {'score': 0.5, 'boxes': 2}\n"
    )
    (folder / f"{module}.py").write_text(code, encoding="utf-8")
    return folder


def camera_hub(tmp_path: Path) -> Hub:
    hub = Hub(tmp_path)
    driver = add_fake_printer(hub)
    driver.state.camera = True

    async def snapshot():
        return JPEG, "image/jpeg"
    driver.snapshot = snapshot
    return hub


# --- The image checks that come with AMPI -------------------------------------
def test_the_two_built_ins_are_registered_as_building_blocks(registry):
    described = [entry for entry in registry.describe() if entry["kind"] == "vision"]
    assert [entry["id"] for entry in described] == ["vision.ai", "vision.obico"]
    assert [entry["key"] for entry in described] == ["ai", "obico"]
    assert [entry["name"] for entry in described] == ["KI-Modell mit Bildeingabe (KI-Anbieter)",
                                                      "Obico-ML-API (selbst betrieben)"]
    for entry in described:
        assert entry["kind"] == "vision" and entry["source"] == "builtin" and entry["builtin"] is True
        assert entry["enabled"] is True and entry["usable"] is True and entry["problem"] == ""
        assert entry["version"] == __version__ and entry["api"] == ">=1.0,<2"
    assert described[0]["entry"] == "ampi.vision:AiCheck"
    assert described[1]["entry"] == "ampi.vision:ObicoCheck"
    for key, class_type in BUILT_INS:
        assert registry.resolve("vision", key, "fehlt") is class_type


def test_the_ai_check_needs_the_assistant_and_returns_the_ai_shape():
    class Assistant:
        ready = True
        asked = []

        async def ask_image(self, prompt, question, image, parse):
            self.asked.append((prompt, question, image))
            return parse('{"visible": true, "failure": false, "confidence": 0.2, "reason": "Alles gut"}'), "modell"

    class FakeVision:
        cfg: dict = {}
        hub = types.SimpleNamespace(assistant=Assistant())

    check = AiCheck(FakeVision())
    assert check.ready() is True
    result = asyncio.run(check.check(JPEG, "image/jpeg"))
    assert result == {"visible": True, "failure": False, "confidence": 0.2, "reason": "Alles gut",
                      "provider": "modell"}
    assert FakeVision.hub.assistant.asked[0][0].startswith("You check a camera image")   # the unchanged prompt


def test_the_obico_check_keeps_its_result_and_its_configuration_error():
    class FakeVision:
        cfg: dict = {}
        frames: dict = {}

    with pytest.raises(ValueError, match="Obico-ML-API"):
        asyncio.run(ObicoCheck(FakeVision()).check(JPEG, "image/jpeg"))

    from aiohttp import web
    from aiohttp.test_utils import TestServer

    async def scenario():
        async def ml_api(request):
            assert request.query["img"].endswith("/vision/frame/" + request.query["img"].rsplit("/", 1)[-1])
            return web.json_response({"detections": [["failure", 0.5], ["failure", 0.4]]})

        app = web.Application()
        app.router.add_get("/p/", ml_api)
        server = TestServer(app)
        await server.start_server()
        try:
            owner = FakeVision()
            owner.cfg = {"obico_url": str(server.make_url("")).rstrip("/"),
                         "frame_url": "http://192.168.1.50:8770"}
            result = await ObicoCheck(owner).check(JPEG, "image/jpeg")
        finally:
            await server.close()
        assert result == {"score": 0.9, "boxes": 2}
        assert owner.frames == {}                                  # the one-time frame address is gone again

    asyncio.run(scenario())


# --- A check from the plugin folder -------------------------------------------
def test_a_folder_building_block_is_used_for_the_image_check(tmp_path, registry, plugin_imports):
    hub = camera_hub(tmp_path)
    write_check(tmp_path / "plugins" / "mein_check")
    registry.discover(tmp_path / "plugins", packages=False)
    registry.configure({"vision.mein_check": {"enabled": True}})
    hub.config.data["vision"].update(enabled=True, backend="mein_check")
    assert hub.vision.active is True
    result = asyncio.run(hub.vision.check("u1", alert=False))
    assert result["score"] == 0.5 and result["boxes"] == 2 and "error" not in result
    assert hub.vision.card("u1")["level"] == "ok"               # a score result reaches the card
    assert hub.config.get("vision")["backend"] == "mein_check"   # the setting is kept


def test_a_missing_building_block_gives_the_error_result_of_a_failed_check(tmp_path, registry):
    hub = camera_hub(tmp_path)
    hub.config.data["vision"].update(enabled=True, backend="gibt_es_nicht")
    assert hub.vision.active is False
    result = asyncio.run(hub.vision.check("u1", alert=False))
    assert "gibt_es_nicht" in result["error"] and "keinen Baustein" in result["error"]
    assert hub.vision.assess(result)["level"] == "off"
    assert hub.vision.assess(result)["text"] == result["error"]
    assert hub.vision.card("u1")["level"] == "off" and hub.vision.card("u1")["text"] == result["error"]


def test_the_check_now_button_gets_the_reason_for_a_missing_building_block(tmp_path, registry):
    async def scenario():
        hub = Hub(tmp_path)
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)
            driver.state.camera = True

            async def snapshot():
                return JPEG, "image/jpeg"
            driver.snapshot = snapshot
            hub.config.data["vision"].update(enabled=True, backend="gibt_es_nicht")
            resp = await client.post("/api/vision/u1/test")
            return resp.status, await resp.json()

    status, answer = asyncio.run(scenario())
    assert status == 200 and "gibt_es_nicht" in answer["error"] and "keinen Baustein" in answer["error"]


def test_a_switched_off_builtin_is_never_rewritten_and_says_why(tmp_path, registry):
    hub = camera_hub(tmp_path)
    hub.config.data["vision"].update(enabled=True, backend="ai")
    registry.configure({"vision.ai": {"enabled": False}})
    assert hub.vision.active is False
    result = asyncio.run(hub.vision.check("u1", alert=False))
    assert "ausgeschaltet" in result["error"] and "KI-Modell" in result["error"]
    assert hub.vision.card("u1")["level"] == "off"
    assert hub.config.get("vision")["backend"] == "ai"
    assert normalize_vision(hub.config.get("vision"))["backend"] == "ai"


def test_a_building_block_without_check_is_unusable_with_its_name(tmp_path, registry, plugin_imports):
    hub = camera_hub(tmp_path)
    write_check(tmp_path / "plugins" / "mein_check", body="MeinCheck = 42\n")
    registry.discover(tmp_path / "plugins", packages=False)
    registry.configure({"vision.mein_check": {"enabled": True}})
    hub.config.data["vision"].update(enabled=True, backend="mein_check")
    assert hub.vision.active is False
    result = asyncio.run(hub.vision.check("u1", alert=False))
    assert "Meine Bildprüfung" in result["error"] and "stellt keine Bildprüfung bereit" in result["error"]


def test_a_check_that_raises_never_crashes_the_vision(tmp_path, registry, plugin_imports):
    hub = camera_hub(tmp_path)
    write_check(tmp_path / "plugins" / "mein_check", body=(
        "class MeinCheck:\n"
        "    def __init__(self, owner):\n"
        "        self.vision = owner\n"
        "    async def check(self, data, mime):\n"
        "        raise RuntimeError('das Modell antwortet nicht')\n"
    ))
    registry.discover(tmp_path / "plugins", packages=False)
    registry.configure({"vision.mein_check": {"enabled": True}})
    hub.config.data["vision"].update(enabled=True, backend="mein_check")
    result = asyncio.run(hub.vision.check("u1", alert=False))
    assert "das Modell antwortet nicht" in result["error"]
    assert hub.vision.assess(result)["level"] == "off"


def test_a_result_in_neither_shape_is_an_error_not_a_pass(tmp_path, registry, plugin_imports):
    hub = camera_hub(tmp_path)
    write_check(tmp_path / "plugins" / "mein_check", body=(
        "class MeinCheck:\n"
        "    def __init__(self, owner):\n"
        "        self.vision = owner\n"
        "    async def check(self, data, mime):\n"
        "        return {'failing': False, 'confidence': 0.0}\n"
    ))
    registry.discover(tmp_path / "plugins", packages=False)
    registry.configure({"vision.mein_check": {"enabled": True}})
    hub.config.data["vision"].update(enabled=True, backend="mein_check")
    result = asyncio.run(hub.vision.check("u1", alert=False))
    assert "kein brauchbares Ergebnis" in result["error"]
    assert hub.vision.assess(result)["level"] == "off"


def test_active_is_quiet_for_a_broken_folder_building_block(tmp_path, registry, plugin_imports):
    hub = camera_hub(tmp_path)
    folder = write_check(tmp_path / "plugins" / "mein_check", body="raise RuntimeError('kaputt')\n")
    registry.discover(tmp_path / "plugins", packages=False)
    registry.configure({"vision.mein_check": {"enabled": True}})
    hub.config.data["vision"].update(enabled=True, backend="mein_check")
    assert hub.vision.active is False                  # tick may call this without an exception
    assert folder.exists()


def test_a_folder_check_not_switched_on_is_never_imported(tmp_path, registry, plugin_imports):
    hub = camera_hub(tmp_path)
    write_check(tmp_path / "plugins" / "mein_check")
    registry.discover(tmp_path / "plugins", packages=False)
    registry.configure({})                                         # found, but the user has not switched it on
    hub.config.data["vision"].update(enabled=True, backend="mein_check")
    assert hub.vision.active is False and "ausgeschaltet" in hub.vision.card("u1")["text"]
    result = asyncio.run(hub.vision.check("u1", alert=False))
    assert "ausgeschaltet" in result["error"]
    assert "mein_check_check" not in sys.modules


def test_a_check_that_hangs_ends_at_the_time_limit(tmp_path, registry, plugin_imports, monkeypatch):
    hub = camera_hub(tmp_path)
    write_check(tmp_path / "plugins" / "mein_check", body=(
        "import asyncio\n"
        "class MeinCheck:\n"
        "    def __init__(self, owner):\n"
        "        self.vision = owner\n"
        "    async def check(self, data, mime):\n"
        "        await asyncio.sleep(3600)\n"
    ))
    registry.discover(tmp_path / "plugins", packages=False)
    registry.configure({"vision.mein_check": {"enabled": True}})
    hub.config.data["vision"].update(enabled=True, backend="mein_check")
    monkeypatch.setattr(vision, "CHECK_TIMEOUT_S", 0.05)
    result = asyncio.run(hub.vision.check("u1", alert=False))
    assert result["error"] == "TimeoutError" and "u1" not in hub.vision._busy
    assert hub.vision.active is True                               # the next tick checks again


@pytest.mark.parametrize("key", ["enabled", "backend", "interval_s", "action"])
def test_a_key_of_the_vision_section_cannot_name_a_building_block(tmp_path, registry, key):
    # vision.<key> holds a block's settings: a block named "enabled" would overwrite the on/off switch
    folder = tmp_path / "plugins" / "eigen"
    write_check(folder)
    data = json.loads((folder / plugins.PLUGIN_FILE).read_text(encoding="utf-8"))
    (folder / plugins.PLUGIN_FILE).write_text(json.dumps({**data, "key": key}), encoding="utf-8")
    registry.discover(tmp_path / "plugins", packages=False)
    entry = next(e for e in registry.describe() if e["id"] == "vision.mein_check")
    assert entry["usable"] is False and f"'{key}'" in entry["problem"]
    # a hand-edited config.json naming it falls back to the AI check and keeps the section's own value
    out = normalize_vision({"enabled": True, "backend": key, "interval_s": 30, "action": "pause"})
    assert out["backend"] == "ai" and out["enabled"] is True and out["interval_s"] == 30 and out["action"] == "pause"


def test_the_card_says_why_the_check_cannot_run_before_any_check(tmp_path, registry):
    # tick starts no check while the chosen building block cannot run, so the card alone has to say why
    hub = camera_hub(tmp_path)
    hub.config.data["vision"].update(enabled=True, backend="gibt_es_nicht")
    card = hub.vision.card("u1")
    assert card["level"] == "off" and "gibt_es_nicht" in card["text"] and "keinen Baustein" in card["text"]
    registry.configure({"vision.ai": {"enabled": False}})
    hub.config.data["vision"].update(backend="ai")
    assert hub.vision.card("u1")["level"] == "off" and "ausgeschaltet" in hub.vision.card("u1")["text"]
    hub.config.data["vision"].update(enabled=False)
    assert hub.vision.card("u1") is None               # image checks off: no card, as before


def test_the_ai_check_waiting_for_the_assistant_shows_no_card_as_before(tmp_path, registry):
    hub = camera_hub(tmp_path)
    hub.config.data["vision"].update(enabled=True, backend="ai")
    assert hub.assistant.ready is False                # a fresh AMPI: the AI has not answered yet
    hub.vision.status["u1"] = {"time": time.time(), "error": "KI nicht erreichbar", "job": hub.vision._job_uid("u1")}
    assert hub.vision.problem() == "" and hub.vision.card("u1") is None


def test_active_asks_the_checks_ready_and_never_raises(registry):
    class FakeHub:
        def __init__(self, ready):
            self.config = {"vision": {"enabled": True, "backend": "ai"}}
            self.assistant = types.SimpleNamespace(ready=ready)

    assert Vision(FakeHub(False)).active is False
    assert Vision(FakeHub(True)).active is True
    broken = FakeHub(True)
    broken.config["vision"]["backend"] = "gibt_es_nicht"
    assert Vision(broken).active is False
    off = FakeHub(True)
    off.config["vision"]["enabled"] = False
    assert Vision(off).active is False


def test_changing_the_backend_starts_the_judgement_from_scratch(tmp_path, registry):
    hub = camera_hub(tmp_path)
    hub.config.data["vision"].update(enabled=True, backend="ai")
    now = time.time()
    result = {"visible": True, "failure": True, "confidence": 0.9, "reason": "Spaghetti"}
    hub.vision._judge("u1", result, now)
    assert hub.vision._jobs["u1"]["backend"] == "ai" and hub.vision._jobs["u1"]["hits"] == 1
    del hub.vision._jobs["u1"]["backend"]                    # an entry from older code remembers the engine now
    hub.vision._judge("u1", result, now)
    assert hub.vision._jobs["u1"]["backend"] == "ai" and hub.vision._jobs["u1"]["hits"] == 2
    hub.config.data["vision"]["backend"] = "obico"
    hub.vision._judge("u1", {"score": 0.1, "boxes": 1}, now)
    job = hub.vision._jobs["u1"]
    assert job["backend"] == "obico" and job["hits"] == 0 and job["ewm"] < 0.1


# --- What the settings file keeps for an image check of a building block ------
def test_a_plugin_backend_keeps_its_fields_and_its_key(registry):
    stored = normalize_vision({"backend": "mein_check", "mein_check": {"threshold": 0.6, "nested": {"a": 1},
                                                                       "Bad Key": 1, "lang": "x" * 501},
                               "obico_url": "", "action": "pause"})
    assert stored["backend"] == "mein_check" and stored["action"] == "pause"
    assert stored["mein_check"] == {"threshold": 0.6}


def test_a_builtin_backend_keeps_every_other_key_as_before(registry):
    stored = normalize_vision({"backend": "obico", "obico_url": "http://192.168.1.50:3333/", "frame_url": "",
                               "obico_token": "geheim", "eigene_einstellung": 3})
    assert stored["backend"] == "obico" and stored["obico_url"] == "http://192.168.1.50:3333"
    assert stored["obico_token"] == "geheim" and stored["eigene_einstellung"] == 3
    stored = normalize_vision({"backend": "ai", "mein_check": {"threshold": 1}})
    assert stored["backend"] == "ai" and stored["mein_check"] == {"threshold": 1}


def test_junk_becomes_the_ai_fallback_and_a_junk_backend_section_is_emptied(registry):
    for wrong in ("Mein Check!", "", "x", "mein check", None, 7, {"a": 1}):
        assert normalize_vision({"backend": wrong})["backend"] == "ai"
    assert normalize_vision({})["backend"] == "ai"
    assert normalize_vision({"backend": "mein_check", "mein_check": None})["mein_check"] == {}
    assert normalize_vision({"backend": "mein-check"})["backend"] == "mein-check"
