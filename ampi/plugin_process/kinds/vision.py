"""Image checks (kind ``vision``) in their own process.

A block that allows its own process ("process" in its manifest's ``runtime``, plugin API 1.1) gets a narrow context
instead of AMPI's Vision object – in its own process and inside AMPI alike, so its code does not depend on where it
runs (docs/adr/0003, decision 8):

- ``ctx.cfg``: the general settings of the image check (enabled, backend, interval_s, sensitivity, action) and the
  block's own section ``vision.<key>``. Never the Obico token or another block's fields.
- ``ctx.language``: AMPI's language, e.g. "de".
- ``await ctx.ask_image(prompt, data, mime)``: one question about one image to AMPI's active AI providers, in
  their order; the answer's text. Needs the permission ``ai``.

Inside AMPI the block's ``ready()`` is asked as before. In its own process it cannot be: vision.py asks it every few
seconds and does not wait. There a block is ready while AMPI can serve it – with the permission ``ai`` while the
assistant is, as the built-in AI check.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ... import plugins
from ...i18n import get_language, tr
from .. import protocol as p
from .base import Adapter as BaseAdapter
from .base import settle

TIMEOUT_S = 58.0        # below vision.CHECK_TIMEOUT_S (60): the block is stopped as stuck, and the card says why
GENERAL_KEYS = ("enabled", "backend", "interval_s", "sensitivity", "action")
QUESTION = "Answer for this image."


def not_provided(name: str) -> str:
    return tr("The building block “{name}” does not provide an image check.", name=name)


def narrow_cfg(vision_cfg: dict, key: str) -> dict:
    """The settings a block sees: the general ones and its own section, nothing of the other checks."""
    cfg: dict[str, Any] = {name: vision_cfg[name] for name in GENERAL_KEYS if name in vision_cfg}
    own = vision_cfg.get(key)
    cfg[key] = dict(own) if isinstance(own, dict) else {}
    return cfg


def needs_assistant(plugin: plugins.Plugin) -> bool:
    return "ai" in plugin.manifest.permissions


async def ask_image(vision, plugin: plugins.Plugin, prompt: Any, data: Any, mime: Any) -> str:
    """AMPI's side of ctx.ask_image: only for a block with the permission "ai", through the assistant's providers."""
    from ...imaging import for_ai
    from ..process import display_name

    if not needs_assistant(plugin):
        raise PermissionError(tr("The building block “{name}” may not ask the AI: it lacks the permission “ai”.",
                                 name=display_name(plugin)))
    if not (isinstance(prompt, str) and prompt.strip() and isinstance(data, (bytes, bytearray)) and data
            and isinstance(mime, str)):
        raise ValueError("ask_image takes a prompt, the image as bytes and its media type")
    small = await asyncio.to_thread(for_ai, bytes(data), mime)
    text, _provider = await vision.hub.assistant.ask_image(prompt, QUESTION, small, str)
    return text


# --- AMPI's side ------------------------------------------------------------------------------------------------

class LocalContext:
    """The narrow context for a block that allows its own process but runs inside AMPI."""

    def __init__(self, vision, plugin: plugins.Plugin):
        self.cfg = narrow_cfg(vision.cfg, plugin.manifest.key)
        self.language = get_language()
        self._vision = vision
        self._plugin = plugin

    async def ask_image(self, prompt: str, data: bytes, mime: str = "image/jpeg") -> str:
        return await ask_image(self._vision, self._plugin, prompt, data, mime)


def inprocess(plugin: plugins.Plugin, entry: type) -> type:
    """What vision.py creates for such a block inside AMPI: made with the Vision object like any check, it hands the
    block the narrow context it also gets in its own process."""

    class NarrowCheck:
        def __init__(self, vision):
            self._vision = vision
            self._block = entry(LocalContext(vision, plugin))

        def ready(self) -> bool:
            if needs_assistant(plugin) and not self._vision.hub.assistant.ready:
                return False
            ready = getattr(self._block, "ready", None)
            return bool(ready()) if callable(ready) else True

        async def check(self, data: bytes, mime: str) -> Any:
            return await settle(self._block.check(data, mime))

    return NarrowCheck


class VisionProxy:
    """A block in its own process as vision.py sees it: a class made with the Vision object, with ready and check."""

    plugin: plugins.Plugin

    def __init__(self, vision):
        self.vision = vision

    def ready(self) -> bool:
        return not needs_assistant(self.plugin) or bool(self.vision.hub.assistant.ready)

    async def check(self, data: bytes, mime: str) -> Any:
        from .. import HOSTS

        process = HOSTS.process(self.plugin)
        info = {"cfg": narrow_cfg(self.vision.cfg, self.plugin.manifest.key), "language": get_language()}

        async def answer(params: Any) -> str:
            params = params if isinstance(params, dict) else {}
            return await ask_image(self.vision, self.plugin, params.get("prompt"), params.get("data"),
                                   params.get("mime"))

        with process.offering("vision.ask_image", answer):
            value = await process.ask("call", {"method": "check", "args": p.encode([info, data, mime])}, TIMEOUT_S)
        return p.decode(value)


def make_proxy(plugin: plugins.Plugin) -> type:
    return type("VisionCheckProxy", (VisionProxy,), {"plugin": plugin})


# --- The host's side ----------------------------------------------------------------------------------------------

class Context:
    """What a block in its own process gets instead of AMPI's Vision object."""

    def __init__(self, host, info: dict):
        self.cfg = info.get("cfg") if isinstance(info.get("cfg"), dict) else {}
        self.language = str(info.get("language") or "en")
        self._host = host

    @property
    def hub(self):
        raise AttributeError("a building block in its own process has no hub: use ctx.cfg and ctx.ask_image")

    async def ask_image(self, prompt: str, data: bytes, mime: str = "image/jpeg") -> str:
        return await self._host.request("vision.ask_image", {"prompt": prompt, "data": bytes(data), "mime": mime},
                                        TIMEOUT_S)


class Adapter(BaseAdapter):
    def check(self) -> None:
        if not (isinstance(self.entry, type) and callable(getattr(self.entry, "check", None))):
            raise TypeError("the entry is not a class with check()")

    async def call(self, params: dict) -> Any:
        if params.get("method") != "check" or params.get("handle") is not None:
            raise p.RpcError(p.INVALID_PARAMS, "an image check only checks")
        args = p.decode(params.get("args"))
        if not (isinstance(args, list) and len(args) == 3 and isinstance(args[0], dict)):
            raise p.RpcError(p.INVALID_PARAMS, "check takes the context, the image and its media type")
        info, data, mime = args
        block = self.entry(Context(self.host, info))          # a new object for every check, as inside AMPI
        return p.encode(await settle(block.check(data, mime)))
