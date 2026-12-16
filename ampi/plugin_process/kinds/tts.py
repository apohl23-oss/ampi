"""Speech output (kind ``tts``) in its own process: ``synthesize(cfg, text) -> (audio, media type) | None``."""

from __future__ import annotations

from typing import Any

from ... import plugins
from ...i18n import tr
from .speech import TIMEOUT_S, SpeechAdapter, make_speech_proxy

__all__ = ["TIMEOUT_S", "Adapter", "make_proxy", "not_provided"]


def not_provided(name: str) -> str:
    return tr("The building block “{name}” does not provide speech output.", name=name)


def _audio(value: Any) -> Any:
    """[audio, media type] back into the tuple of the contract; None (the browser speaks) and any wrong shape
    pass unchanged, so voice.py and the browser see what the block answered."""
    if isinstance(value, list) and len(value) == 2:
        return value[0], value[1]
    return value


def make_proxy(plugin: plugins.Plugin) -> type:
    return make_speech_proxy(plugin, "synthesize", _audio)


class Adapter(SpeechAdapter):
    method = "synthesize"
    arity = 2
