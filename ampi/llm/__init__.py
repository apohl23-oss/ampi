"""AI providers with a common interface.

Each provider runs the tool loop itself, because the message formats (OpenAI Chat Completions,
Anthropic Messages) differ considerably for tool calls.
"""

from __future__ import annotations

import re
from typing import Awaitable, Callable, Protocol

from .. import __version__, plugins
from ..i18n import N_, tr, tr_marked

ToolRunner = Callable[[str, dict], Awaitable[dict]]
Image = tuple[bytes, str]          # image data and its media type, e.g. "image/jpeg"

# The AI providers that come with AMPI: plugin id, key (the "kind" in the settings), name, module and class.
# Module and class stay names here, so importing this file imports no provider: that happens on first use.
BUILT_IN = (
    ("ai.openai", "openai", N_("OpenAI-compatible (llama.cpp, Ollama, OpenAI, Gemini …)"),
     "openai_compat", "OpenAICompatProvider"),
    ("ai.anthropic", "anthropic", N_("Claude (Anthropic API)"), "anthropic_api", "AnthropicProvider"),
    ("ai.chatgpt_plan", "chatgpt_plan", N_("ChatGPT plan (sign in with ChatGPT)"), "chatgpt_plan", "ChatGPTPlanProvider"),
)
BUILT_IN_API = ">=1.0,<2"


def register_builtins() -> None:
    """Registers AMPI's AI providers as building blocks, without importing a provider module."""
    for plugin_id, key, name, module, class_name in BUILT_IN:
        plugins.REGISTRY.register_builtin(plugins.Manifest(
            id=plugin_id, kind="ai", key=key, name=name, version=__version__, api=BUILT_IN_API,
            entry=f"ampi.llm.{module}:{class_name}", builtin=True))


register_builtins()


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


def _provider_name(kind: str) -> str:
    """The display name of the building block that owns a kind, for an error the user reads."""
    plugin = plugins.REGISTRY.find("ai", kind)
    if plugin is None:
        return kind
    return tr_marked(plugin.manifest.name) if plugin.source == "builtin" else plugin.manifest.name


def create_provider(cfg: dict, settings: dict) -> ChatProvider:
    """The AI provider of a provider entry, asked of the building blocks. A kind that is missing or unusable
    raises ProviderError, so the fallback chain moves on and names the reason in its final error."""
    kind = str(cfg.get("kind") or "openai")          # no kind at all still means OpenAI-compatible
    missing = tr("No building block for the AI kind “{kind}”.", kind=kind)
    try:
        target = plugins.REGISTRY.resolve("ai", kind, missing=missing)
    except plugins.PluginError as exc:
        raise ProviderError(str(exc)) from exc
    if not (isinstance(target, type)
            and all(callable(getattr(target, method, None))
                    for method in ("chat", "list_models", "resolve_model"))):
        raise ProviderError(tr("The building block “{name}” does not provide an AI provider.",
                               name=_provider_name(kind)))
    try:
        provider = target(cfg, settings)
    except Exception as exc:        # a building block that chokes on its own settings may not stop AMPI
        raise ProviderError(str(exc) or type(exc).__name__) from exc
    return provider
