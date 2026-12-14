"""Smaller copies of camera images for the AI.

A camera image goes to the AI with at most 1024 pixels on its longer side. Compared on 20 camera images of real
prints with three local image models: the same failures or more were found, no new false alarms, 12–40 % fewer image
tokens (a cloud model bills fewer). Failures such as spaghetti or a part that came loose are large shapes; the models
scale every image down to their own grid anyway. Only the copy for the AI shrinks: the stored and shown image keeps
its size. Without Pillow (an older install updated in place) the image goes as it is.
"""

from __future__ import annotations

import io
import logging

log = logging.getLogger(__name__)

MAX_SIDE = 1024
QUALITY = 85


def for_ai(data: bytes, mime: str, max_side: int = MAX_SIDE) -> tuple[bytes, str]:
    """The image as the AI gets it: a JPEG at most max_side pixels wide and high, or the image itself if it is not
    larger, or if Pillow is missing or cannot read it."""
    try:
        from PIL import Image
    except ImportError:
        return data, mime
    try:
        with Image.open(io.BytesIO(data)) as img:
            if max(img.size) <= max_side:
                return data, mime
            small = img.convert("RGB")
        small.thumbnail((max_side, max_side))
        out = io.BytesIO()
        small.save(out, "JPEG", quality=QUALITY)
        return out.getvalue(), "image/jpeg"
    except Exception as exc:                  # not an image Pillow can read: it goes as it is
        log.debug("Camera image not scaled down: %s", exc)
        return data, mime
