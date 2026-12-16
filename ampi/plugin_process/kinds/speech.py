"""What speech output (``tts``) and speech recognition (``stt``) share in their own process.

Both are a class AMPI creates without arguments for every use, with one async method: ``synthesize(cfg, text)``
returns ``(audio, media type)`` or None, ``hear(cfg, wav, language)`` the recognised text. ``cfg`` is the block's own
section (``tts.<key>`` or ``stt.<key>``), so it gets nothing else. voice.py checks that the entry is a class with
that method; the proxy is one, made per building block.
"""

from __future__ import annotations

from typing import Any

from ... import plugins
from .. import protocol as p
from .base import Adapter
from .base import settle

TIMEOUT_S = 60.0


class SpeechProxy:
    """The base of the proxy classes: calling the kind's method asks the block's process."""

    plugin: plugins.Plugin
    method = ""

    async def _forward(self, *args: Any) -> Any:
        from .. import HOSTS

        params = {"method": self.method, "args": p.encode(list(args))}
        return p.decode(await HOSTS.process(self.plugin).ask("call", params, TIMEOUT_S))


def make_speech_proxy(plugin: plugins.Plugin, method: str, shape=None) -> type:
    """A class with the kind's contract for one building block. shape turns the decoded answer into the
    contract's type (a JSON list back into a tuple)."""

    async def forward(self, *args: Any) -> Any:
        value = await self._forward(*args)
        return shape(value) if shape is not None else value

    forward.__name__ = method
    return type(f"{method.capitalize()}Proxy", (SpeechProxy,), {"plugin": plugin, "method": method, method: forward})


class SpeechAdapter(Adapter):
    """The host side: one method with a fixed number of arguments, on a fresh object for every call, as AMPI makes
    one for every use."""

    method = ""
    arity = 0

    def check(self) -> None:
        if not (isinstance(self.entry, type) and callable(getattr(self.entry, self.method, None))):
            raise TypeError(f"the entry is not a class with {self.method}()")

    async def call(self, params: dict) -> Any:
        if params.get("method") != self.method or params.get("handle") is not None:
            raise p.RpcError(p.INVALID_PARAMS, f"this kind only answers {self.method}")
        args = p.decode(params.get("args"))
        if not isinstance(args, list) or len(args) != self.arity:
            raise p.RpcError(p.INVALID_PARAMS, f"{self.method} takes {self.arity} arguments")
        return p.encode(await settle(getattr(self.entry(), self.method)(*args)))
