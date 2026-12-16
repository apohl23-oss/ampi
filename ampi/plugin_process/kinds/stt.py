"""Speech recognition (kind ``stt``) in its own process: ``hear(cfg, wav, language) -> text``."""

from __future__ import annotations

from ... import plugins
from ...i18n import tr
from .speech import TIMEOUT_S, SpeechAdapter, make_speech_proxy

__all__ = ["TIMEOUT_S", "Adapter", "make_proxy", "not_provided"]


def not_provided(name: str) -> str:
    return tr("The building block “{name}” does not provide speech recognition.", name=name)


def make_proxy(plugin: plugins.Plugin) -> type:
    return make_speech_proxy(plugin, "hear")


class Adapter(SpeechAdapter):
    method = "hear"
    arity = 3
