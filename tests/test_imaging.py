"""Camera images for the AI: at most 1024 px on the longer side, the stored and shown image keeps its size."""

import asyncio
import io
import sys

from PIL import Image

from ampi.hub import Hub
from ampi.imaging import MAX_SIDE, for_ai
from tests.test_watch import add


def picture(width: int, height: int, kind: str = "JPEG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 60, 30)).save(out, kind)
    return out.getvalue()


def size_of(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as img:
        return img.size


def test_large_images_shrink_small_ones_stay_as_they_are(monkeypatch):
    full_hd = picture(1920, 1080)
    data, mime = for_ai(full_hd, "image/jpeg")
    assert size_of(data) == (MAX_SIDE, 576) and mime == "image/jpeg"           # proportions kept
    square_png = picture(2048, 2048, "PNG")
    data, mime = for_ai(square_png, "image/png")
    assert size_of(data) == (MAX_SIDE, MAX_SIDE) and mime == "image/jpeg"
    small = picture(1024, 768)
    assert for_ai(small, "image/jpeg") == (small, "image/jpeg")                 # not touched, not re-encoded
    assert for_ai(b"\xff\xd8broken", "image/jpeg") == (b"\xff\xd8broken", "image/jpeg")
    monkeypatch.setitem(sys.modules, "PIL", None)                               # an install without Pillow
    assert for_ai(full_hd, "image/jpeg") == (full_hd, "image/jpeg")


def test_the_ai_gets_the_small_copy_the_user_the_full_image(tmp_path):
    camera = picture(1920, 1080)

    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["ai"].update(enabled=True, providers=[{"id": "x", "name": "Test-KI", "enabled": True}])
        printer = add(hub, "p", "P1")
        printer.state.camera = True

        async def snapshot():
            return camera, "image/jpeg"
        printer.snapshot = snapshot
        seen = {}

        async def ask_image(prompt, question, image, parse, max_tokens=400):
            seen["image"] = image
            return parse("Alles gut."), "Test-KI"
        hub.assistant.ask_image = ask_image
        result = await hub.vision.look("p", "Erste Schicht?")
        return hub, seen, result
    hub, seen, result = asyncio.run(scenario())
    assert size_of(seen["image"][0]) == (MAX_SIDE, 576)
    assert (hub.image_dir / result["image"]).read_bytes() == camera
