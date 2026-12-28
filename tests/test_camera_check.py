"""Camera placement check: parsing of the model answer, the reference image storage, Vision.check_camera_image
with a stubbed ask_image (no real model, no network), the two routes and the assistant tool."""

import asyncio
import json

import pytest
from pathlib import Path
from aiohttp.test_utils import TestClient, TestServer

from ampi import camera_advisor
from ampi.assistant import CRITICAL
from ampi.camera_advisor import AREAS, MAX_HINT, MAX_SUMMARY, CHECK_PROMPT, parse_check_answer
from ampi.hub import Hub
from ampi.web import create_app
from tests.test_server import add_fake_printer

JPEG = b"\xff\xd8\xff\xe0fake-camera-image\xff\xd9"


def answer(**areas):
    base = {key: {"status": "pass", "hint": ""} for key in AREAS}
    base.update(areas)
    return json.dumps({"visible": True, "overall": "pass", "areas": base, "summary": "Alles gut."})


PASS = answer()
FAIL = answer(bed={"status": "fail", "hint": "move the camera higher"})


def stub_ask_image(hub, text=PASS, seen=None):
    async def ask_image(prompt, question, image, parse, max_tokens=400):
        if seen is not None:
            seen.update(prompt=prompt, question=question, image=image, max_tokens=max_tokens)
        return parse(text), "Test-KI"
    hub.assistant.ask_image = ask_image


def camera_hub(tmp_path, text=PASS, seen=None):
    hub = Hub(tmp_path)
    driver = add_fake_printer(hub)
    driver.state.camera = True

    async def snapshot():
        return JPEG, "image/jpeg"
    driver.snapshot = snapshot
    stub_ask_image(hub, text, seen)
    return hub, driver


# --- Parsing ------------------------------------------------------------------

def test_parse_check_answer_recomputes_overall():
    one_warn = answer(nozzle={"status": "warn", "hint": "move the head"})
    assert parse_check_answer(one_warn)["overall"] == "fail"      # the model said "pass" overall
    assert parse_check_answer(PASS)["overall"] == "pass"
    not_visible = json.dumps({"visible": False, "areas": {k: {"status": "pass", "hint": ""} for k in AREAS}})
    assert parse_check_answer(not_visible)["overall"] == "fail"


def test_parse_check_answer_coerces_and_truncates():
    payload = {"visible": True, "summary": "s" * 300, "extra_top": 1,
               "areas": {"bed": {"status": "PASS", "hint": "must be dropped"},
                         "nozzle": {"status": "bogus", "hint": "h" * 300},
                         "unknown_area": {"status": "fail", "hint": "drop me"}}}
    result = parse_check_answer("```json\n" + json.dumps(payload) + "\n```")
    assert set(result) == {"overall", "visible", "areas", "summary"}
    assert result["areas"]["bed"] == {"status": "pass", "hint": ""}
    assert result["areas"]["nozzle"]["status"] == "warn"
    assert len(result["areas"]["nozzle"]["hint"]) == MAX_HINT
    assert result["areas"]["sharpness"] == {"status": "warn", "hint": ""}     # missing area
    assert "unknown_area" not in result["areas"]
    assert len(result["summary"]) == MAX_SUMMARY


def test_parse_check_answer_without_json_raises():
    with pytest.raises(ValueError):
        parse_check_answer("no json here")
    with pytest.raises(ValueError):
        parse_check_answer("{not valid json}")


def test_check_prompt_mentions_all_areas_and_language():
    prompt = CHECK_PROMPT.format(language="German")
    for key in AREAS:
        assert key in prompt
    assert "German" in prompt
    assert "{language}" not in prompt


def test_mount_search_term_rule():
    class State:
        name, model = "", ""

    state = State()
    assert camera_advisor.mount_search_term(state) == ""
    state.model = "u1"
    assert camera_advisor.mount_search_term(state) == "u1 camera mount"
    state.name = "Snapmaker U1"
    assert camera_advisor.mount_search_term(state) == "Snapmaker U1 camera mount"


# --- Reference image storage ----------------------------------------------------

def test_reference_image_roundtrip_and_overwrite(tmp_path):
    path = camera_advisor.save_reference_image(tmp_path, "p1", JPEG, "image/jpeg",
                                                {"provider": "Test-KI", "saved_at": 123.5, "overall": "pass"})
    assert path.read_bytes() == JPEG
    info = camera_advisor.reference_info(tmp_path, "p1")
    assert info["printer_id"] == "p1" and info["saved_at"] == 123.5 and info["bytes"] == len(JPEG)
    assert info["provider"] == "Test-KI" and info["overall"] == "pass" and info["mime"] == "image/jpeg"

    newer = JPEG + b"v2"
    camera_advisor.save_reference_image(tmp_path, "p1", newer, "image/jpeg",
                                        {"provider": "Test-KI", "saved_at": 124.5, "overall": "pass"})
    assert path.read_bytes() == newer
    assert camera_advisor.reference_info(tmp_path, "p1")["saved_at"] == 124.5
    leftovers = [p for p in path.parent.iterdir() if p.suffix == ".tmp"]
    assert leftovers == []
    assert camera_advisor.reference_info(tmp_path, "unknown") is None


def test_reference_path_sanitises_printer_id(tmp_path):
    path = camera_advisor.reference_path(tmp_path, "../evil printer")
    assert path.parent == tmp_path / "camera-references"
    assert ".." not in path.name.split("evil")[0] or path.name.startswith(".._evil")
    for bad in ("", ".", ".."):
        with pytest.raises(ValueError):
            camera_advisor.reference_path(tmp_path, bad)


# --- Vision.check_camera_image --------------------------------------------------

def test_check_camera_image_saves_reference_only_on_pass(tmp_path):
    counter = iter(range(10))

    async def scenario(text, save=True):
        hub, driver = camera_hub(tmp_path / f"run{next(counter)}", text)
        result = await hub.vision.check_camera_image("u1", save_reference=save)
        return hub, result
    hub, result = asyncio.run(scenario(FAIL))
    assert result["overall"] == "fail" and result["reference_saved"] is False and result["reference_at"] is None
    assert camera_advisor.reference_info(hub.data_dir, "u1") is None

    hub, result = asyncio.run(scenario(PASS))
    assert result["overall"] == "pass" and result["reference_saved"] is True and result["reference_at"]
    assert result["provider"] == "Test-KI" and result["image"]
    info = camera_advisor.reference_info(hub.data_dir, "u1")
    assert info and info["bytes"] <= camera_advisor.MAX_REFERENCE_BYTES
    assert hub.states["u1"].camera_reference_at == result["reference_at"]

    hub, result = asyncio.run(scenario(PASS, save=False))
    assert result["reference_saved"] is False
    assert camera_advisor.reference_info(hub.data_dir, "u1") is None


def test_check_camera_image_refuses_no_camera_stale_and_oversize(tmp_path):
    async def scenario(mutate, snapshot):
        hub, driver = camera_hub(tmp_path)
        mutate(driver)

        async def snap():
            return snapshot
        driver.snapshot = snap
        with pytest.raises(ValueError) as raised:
            await hub.vision.check_camera_image("u1")
        return str(raised.value)

    # German is the test default (conftest): the messages are the translated tr() texts.
    assert "kein Kamerabild" in asyncio.run(scenario(lambda d: setattr(d.state, "camera", False), (JPEG, "image/jpeg")))
    assert "nicht aktuell" in asyncio.run(
        scenario(lambda d: setattr(d, "stale_image_time", 1.0), (JPEG, "image/jpeg")))
    big = (b"x" * (camera_advisor.MAX_REFERENCE_BYTES + 1), "image/jpeg")
    assert "zu groß" in asyncio.run(scenario(lambda d: None, big))
    assert camera_advisor.reference_info(tmp_path, "u1") is None


def test_check_camera_image_rejects_concurrent_run(tmp_path):
    async def scenario():
        hub, driver = camera_hub(tmp_path)
        gate, entered = asyncio.Event(), asyncio.Event()

        async def blocking(prompt, question, image, parse, max_tokens=400):
            entered.set()
            await gate.wait()
            return parse(PASS), "Test-KI"
        hub.assistant.ask_image = blocking
        first = asyncio.create_task(hub.vision.check_camera_image("u1"))
        await entered.wait()
        with pytest.raises(ValueError, match="läuft bereits"):
            await hub.vision.check_camera_image("u1")
        gate.set()
        return await first
    result = asyncio.run(scenario())
    assert result["overall"] == "pass"


# --- Routes ---------------------------------------------------------------------

def _web_hub(tmp_path, text=PASS):
    hub, driver = camera_hub(tmp_path, text)
    hub.config.data["server"].update(access_token="full-token", read_token="read-token")
    return hub, driver


def test_camera_check_route(tmp_path):
    async def scenario():
        hub, driver = _web_hub(tmp_path)
        seen = {}
        stub_ask_image(hub, PASS, seen)
        full = {"Authorization": "Bearer full-token"}
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)     # hub.start() reloads the configured printers on startup
            driver.state.camera = True

            async def snapshot():
                return JPEG, "image/jpeg"
            driver.snapshot = snapshot
            stub_ask_image(hub, PASS, seen)
            resp = await client.post("/api/printers/u1/camera-check", json={}, headers=full)
            assert resp.status == 200
            body = await resp.json()
            assert body["overall"] == "pass" and body["reference_saved"] is True and body["provider"] == "Test-KI"
            assert seen["max_tokens"] == 600

            resp = await client.post("/api/printers/nope/camera-check", json={}, headers=full)
            assert resp.status == 404 and "unbekannt" in (await resp.json())["error"]

            driver.state.camera = False
            resp = await client.post("/api/printers/u1/camera-check", json={}, headers=full)
            assert resp.status == 400 and "kein Kamerabild" in (await resp.json())["error"]

            # a monitoring (read) token may not POST
            resp = await client.post("/api/printers/u1/camera-check", json={},
                                     headers={"Authorization": "Bearer read-token"})
            assert resp.status in (401, 403)
    asyncio.run(scenario())


def test_camera_reference_route(tmp_path):
    async def scenario():
        hub, driver = _web_hub(tmp_path)
        read = {"Authorization": "Bearer read-token"}
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)     # hub.start() reloads the configured printers on startup
            driver.state.camera = True

            async def snapshot():
                return JPEG, "image/jpeg"
            driver.snapshot = snapshot
            stub_ask_image(hub, PASS)
            resp = await client.get("/api/printers/u1/camera-reference", headers=read)
            assert resp.status == 404
            assert "kein Referenzbild" in (await resp.json())["error"]

            await hub.vision.check_camera_image("u1")
            resp = await client.get("/api/printers/u1/camera-reference", headers=read)
            assert resp.status == 200 and resp.content_type == "image/jpeg"
            assert await resp.read() == JPEG
    asyncio.run(scenario())


# --- Assistant tool ---------------------------------------------------------------

def test_check_camera_image_tool(tmp_path):
    async def scenario():
        hub, driver = camera_hub(tmp_path)
        seen = {}
        stub_ask_image(hub, FAIL, seen)
        assert "check_camera_image" not in CRITICAL
        result = await hub.assistant.run_tool("check_camera_image", {"printer": "U1"})
        return hub, result, seen
    hub, result, seen = asyncio.run(scenario())
    assert result["overall"] == "fail" and result["visible"] is True
    assert result["areas"]["bed"] == {"status": "fail", "hint": "move the camera higher"}
    assert result["reference_saved"] is False
    assert hub.assistant._images and (hub.image_dir / hub.assistant._images[0]).read_bytes() == JPEG
    assert seen["max_tokens"] == 600


# --- Review regressions: hostile answers, storage coherence, egress -------------------

def test_parse_check_answer_fails_closed_on_bad_visible():
    areas = {k: {"status": "pass", "hint": ""} for k in AREAS}
    for payload in ({"areas": areas}, {"visible": "false", "areas": areas},
                    {"visible": 1, "areas": areas}, {"visible": [True], "areas": areas}):
        with pytest.raises(ValueError):
            parse_check_answer(json.dumps(payload))


def test_parse_check_answer_deep_trailing_and_first_object():
    deep = '{"visible": true, "x": ' + "[" * 1100 + "0" + "]" * 1100 + "}"
    with pytest.raises(ValueError):
        parse_check_answer(deep)
    assert parse_check_answer(PASS + ' note {"x": 1}')["overall"] == "pass"


def test_reference_format_switch_keeps_previous_and_ids_do_not_collide(tmp_path):
    jpg = camera_advisor.save_reference_image(tmp_path, "p1", JPEG, "image/jpeg", {"saved_at": 1.0})
    png_bytes = b"\x89PNG fake"
    png = camera_advisor.save_reference_image(tmp_path, "p1", png_bytes, "image/png", {"saved_at": 2.0})
    info = camera_advisor.reference_info(tmp_path, "p1")
    assert info["suffix"] == ".png" and info["saved_at"] == 2.0
    assert camera_advisor.reference_file(tmp_path, "p1") == png and png.read_bytes() == png_bytes
    assert not jpg.is_file()
    assert jpg.with_name(jpg.stem + ".previous.jpg").read_bytes() == JPEG
    assert camera_advisor.reference_path(tmp_path, "a/b") != camera_advisor.reference_path(tmp_path, "a?b")
    long_a = "a" * 80 + "/x"
    long_b = "a" * 80 + "/y"
    assert camera_advisor.reference_path(tmp_path, long_a) != camera_advisor.reference_path(tmp_path, long_b)


def test_reference_sidecar_failure_keeps_the_old_pair(tmp_path, monkeypatch):
    path = camera_advisor.save_reference_image(tmp_path, "p1", JPEG, "image/jpeg", {"saved_at": 1.0})
    sidecar = path.with_suffix(".json")
    old_sidecar = sidecar.read_bytes()
    real = camera_advisor._write_atomic
    failed = []

    def flaky(target, body):
        if target.suffix == ".json" and not failed:
            failed.append(target)
            raise OSError("disk full")
        return real(target, body)
    monkeypatch.setattr(camera_advisor, "_write_atomic", flaky)
    with pytest.raises(OSError):
        camera_advisor.save_reference_image(tmp_path, "p1", JPEG + b"v2", "image/jpeg", {"saved_at": 2.0})
    assert path.read_bytes() == JPEG and sidecar.read_bytes() == old_sidecar
    assert camera_advisor.reference_info(tmp_path, "p1")["saved_at"] == 1.0


def test_camera_reference_route_unknown_printer_and_egress(tmp_path):
    import io
    from PIL import Image as PILImage
    async def scenario():
        hub, driver = _web_hub(tmp_path)
        seen = {}
        stub_ask_image(hub, PASS, seen)
        out = io.BytesIO()
        PILImage.new("RGB", (1920, 1080), (200, 60, 30)).save(out, "JPEG")
        big = out.getvalue()
        driver.state.filename = "secret-file.3mf"
        driver.state.progress = 0.42

        async def snapshot():
            return big, "image/jpeg"
        driver.snapshot = snapshot
        full = {"Authorization": "Bearer full-token"}
        async with TestClient(TestServer(create_app(hub))) as client:
            driver2 = add_fake_printer(hub)
            driver2.state.camera = True
            driver2.state.filename = "secret-file.3mf"
            driver2.state.progress = 0.42

            async def snapshot2():
                return big, "image/jpeg"
            driver2.snapshot = snapshot2
            stub_ask_image(hub, PASS, seen)
            resp = await client.post("/api/printers/u1/camera-check", json={}, headers=full)
            assert resp.status == 200
            body = await resp.json()
            assert "secret-file" not in seen["question"] and "42" not in seen["question"]
            assert body["image"] not in seen["question"]
            assert (hub.image_dir / body["image"]).stat().st_size == len(big)      # user keeps the full image
            with PILImage.open(io.BytesIO(seen["image"][0])) as img:
                assert img.size == (1024, 576)                                     # the model gets the small copy
            resp = await client.get("/api/printers/u1/camera-reference", headers=full)
            assert resp.status == 200
            hub.drivers.pop("u1", None)
            hub.states.pop("u1", None)
            resp = await client.get("/api/printers/u1/camera-reference", headers=full)
            assert resp.status == 404
    asyncio.run(scenario())


def test_camera_check_falls_through_to_the_second_provider(tmp_path, monkeypatch):
    from ampi.llm.openai_compat import OpenAICompatProvider

    async def post(self, path, payload):
        content = "not json at all" if self.cfg["id"] == "a" else PASS
        return {"choices": [{"message": {"content": content}}]}
    monkeypatch.setattr(OpenAICompatProvider, "_post", post)

    async def scenario():
        hub, driver = camera_hub(tmp_path)
        hub.assistant.__dict__.pop("ask_image", None)      # drop the stub: the real ask_image falls through
        hub.config.update({"ai": {**hub.config.get("ai"), "providers": [
            {"id": "a", "name": "A", "kind": "openai", "base_url": "http://a/v1", "model": "m", "enabled": True},
            {"id": "b", "name": "B", "kind": "openai", "base_url": "http://b/v1", "model": "m", "enabled": True}]}})
        hub.assistant.reset()
        return hub, await hub.vision.check_camera_image("u1")
    hub, result = asyncio.run(scenario())
    assert result["overall"] == "pass" and result["provider"] == "B"
    hub.db.close()


# --- Fix round (second/third review) --------------------------------------------

def test_parse_answer_trailing_brackets_do_not_defeat_first_object():
    assert parse_check_answer(PASS + " note " + "[" * 60)["overall"] == "pass"


def test_reference_alternating_formats_keep_exactly_one_previous(tmp_path):
    camera_advisor.save_reference_image(tmp_path, "p1", JPEG + b"a", "image/jpeg", {"saved_at": 1.0})
    camera_advisor.save_reference_image(tmp_path, "p1", b"\x89PNG b", "image/png", {"saved_at": 2.0})
    camera_advisor.save_reference_image(tmp_path, "p1", JPEG + b"c", "image/jpeg", {"saved_at": 3.0})
    camera_advisor.save_reference_image(tmp_path, "p1", b"\x89PNG d", "image/png", {"saved_at": 4.0})
    folder = camera_advisor.reference_path(tmp_path, "p1").parent
    previous = [p for p in folder.iterdir() if ".previous." in p.name]
    assert len(previous) == 1 and previous[0].read_bytes() == JPEG + b"c"
    assert camera_advisor.reference_info(tmp_path, "p1")["suffix"] == ".png"


def test_failed_save_preserves_previous_generation(tmp_path, monkeypatch):
    camera_advisor.save_reference_image(tmp_path, "p1", JPEG + b"a", "image/jpeg", {"saved_at": 1.0})
    path = camera_advisor.save_reference_image(tmp_path, "p1", JPEG + b"b", "image/jpeg", {"saved_at": 2.0})
    sidecar = path.with_suffix(".json")
    real = camera_advisor._write_atomic
    failed = []

    def flaky(target, body):
        if target.suffix == ".json" and not failed:
            failed.append(target)
            raise OSError("disk full")
        return real(target, body)
    monkeypatch.setattr(camera_advisor, "_write_atomic", flaky)
    with pytest.raises(OSError):
        camera_advisor.save_reference_image(tmp_path, "p1", JPEG + b"c", "image/jpeg", {"saved_at": 3.0})
    assert path.read_bytes() == JPEG + b"b" and sidecar.read_bytes()
    assert camera_advisor.reference_info(tmp_path, "p1")["saved_at"] == 2.0
    assert path.with_name(path.stem + ".previous.jpg").read_bytes() == JPEG + b"a"


def test_crash_between_sidecar_and_canonical_copy_serves_committed_generation(tmp_path, monkeypatch):
    class Crash(BaseException):
        pass

    path = camera_advisor.save_reference_image(tmp_path, "p1", JPEG + b"a", "image/jpeg", {"saved_at": 1.0})
    real = camera_advisor._write_atomic

    def crashing(target, body):
        if target == path:                  # sidecar already committed, canonical copy not done: power loss
            raise Crash
        return real(target, body)
    monkeypatch.setattr(camera_advisor, "_write_atomic", crashing)
    with pytest.raises(Crash):
        camera_advisor.save_reference_image(tmp_path, "p1", JPEG + b"b", "image/jpeg", {"saved_at": 2.0})
    info = camera_advisor.reference_info(tmp_path, "p1")
    assert info["saved_at"] == 2.0 and info["bytes"] == len(JPEG + b"b")
    assert camera_advisor.reference_file(tmp_path, "p1").read_bytes() == JPEG + b"b"   # not the stale canonical
    assert path.read_bytes() == JPEG + b"a"


def test_snapshot_timeout_is_a_camera_refusal_not_a_command_warning(tmp_path):
    async def scenario():
        hub, driver = camera_hub(tmp_path)

        async def snapshot():
            raise TimeoutError
        driver.snapshot = snapshot
        with pytest.raises(ValueError) as caught:
            await hub.vision.check_camera_image("u1")
        return str(caught.value)
    message = asyncio.run(scenario())
    assert "kein Kamerabild" in message or "no camera image" in message


def test_reference_save_failure_note_reaches_vision_result_and_assistant_tool(tmp_path, monkeypatch):
    def boom(*args):
        raise OSError("disk full")
    monkeypatch.setattr(camera_advisor, "save_reference_image", boom)

    async def scenario():
        hub, driver = camera_hub(tmp_path)
        result = await hub.vision.check_camera_image("u1")
        tool = await hub.assistant.run_tool("check_camera_image", {"printer": "U1"})
        return result, tool
    result, tool = asyncio.run(scenario())
    assert result["overall"] == "pass" and result["reference_saved"] is False
    assert result["reference_note"] and tool["reference_note"] == result["reference_note"]


def test_web_camera_panel_repaints_after_rerender_and_keeps_read_actions():
    app_js = (Path(__file__).resolve().parent.parent / "ampi" / "web" / "app.js").read_text(encoding="utf-8")
    # the panel is repainted wherever it currently lives, not only on the originating element
    assert "function repaintCameraChecks(s)" in app_js and "repaintCameraChecks(s)" in app_js
    assert "box.dataset.cameraPrinter = s.id" in app_js
    # the Control blanket lock exempts the camera panel (reference GET + snapshot-only check stay usable)
    assert 'el.closest(".camera-check")' in app_js
    # a replaced reference blob is revoked, and a failed save's note is rendered
    assert "URL.revokeObjectURL(st.referenceUrl)" in app_js
    assert "result.reference_note" in app_js
