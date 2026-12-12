"""AI providers with a common interface.

Each provider runs the tool loop itself, because the message formats (OpenAI Chat Completions,
Anthropic Messages) differ considerably for tool calls.
"""

from __future__ import annotations

import re
from typing import Awaitable, Callable, Protocol

ToolRunner = Callable[[str, dict], Awaitable[dict]]
Image = tuple[bytes, str]          # image data and its media type, e.g. "image/jpeg"
KINDS = ("openai", "anthropic")


class ProviderError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class ChatProvider(Protocol):
    cfg: dict

    async def chat(self, system: str, history: list[dict], user_text: str,
                   tools: list[dict] | None, run_tool: ToolRunner, images: list[Image] | None = None) -> str: ...

    async def list_models(self) -> list[dict]: ...

    async def resolve_model(self) -> str: ...


def clean_reply(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    text = re.sub(r"^.*?</think>", "", text, flags=re.S)  # truncated thinking block of local models
    return text.strip()


def create_provider(cfg: dict, settings: dict) -> ChatProvider:
    if cfg.get("kind") == "anthropic":
        from .anthropic_api import AnthropicProvider
        return AnthropicProvider(cfg, settings)
    from .openai_compat import OpenAICompatProvider
    return OpenAICompatProvider(cfg, settings)
