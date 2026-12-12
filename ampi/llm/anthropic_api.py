"""Claude via the Anthropic Messages API (official SDK)."""

from __future__ import annotations

import base64
import json

import anthropic

from ..i18n import tr
from . import Image, ProviderError, ToolRunner

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    def __init__(self, cfg: dict, settings: dict):
        self.cfg = cfg
        self.settings = settings

    def _client(self) -> anthropic.AsyncAnthropic:
        kwargs = {"timeout": float(self.settings.get("timeout_s") or 240), "max_retries": 2}
        if self.cfg.get("api_key"):
            kwargs["api_key"] = self.cfg["api_key"]
        if self.cfg.get("base_url"):
            kwargs["base_url"] = self.cfg["base_url"]
        return anthropic.AsyncAnthropic(**kwargs)

    async def resolve_model(self) -> str:
        return self.cfg.get("model") or DEFAULT_MODEL

    async def list_models(self) -> list[dict]:
        try:
            async with self._client() as client:
                return [{"id": m.id, "name": m.display_name} async for m in client.models.list()]
        except anthropic.APIStatusError as exc:
            raise ProviderError(tr("Claude returned {status}: {detail}", status=exc.status_code, detail=exc.message),
                                exc.status_code) from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError(tr("Claude not reachable: {error}", error=exc)) from exc

    async def chat(self, system: str, history: list[dict], user_text: str,
                   tools: list[dict] | None, run_tool: ToolRunner, images: list[Image] | None = None) -> str:
        model = await self.resolve_model()
        content: str | list[dict] = user_text
        if images:      # image blocks first, then the question
            content = [*[{"type": "image", "source": {"type": "base64", "media_type": mime,
                                                      "data": base64.b64encode(data).decode()}}
                         for data, mime in images], {"type": "text", "text": user_text}]
        messages: list[dict] = [*history, {"role": "user", "content": content}]
        params: dict = {
            "model": model,
            "max_tokens": 16000,      # thinking counts too; the answers themselves stay short
            "system": system,
            "messages": messages,
            # On a refusal by the safety filters, the designated fallback model takes over on the server
            "betas": [FALLBACK_BETA],
            "fallbacks": "default",
        }
        effort = (self.cfg.get("effort") or "").strip()
        if effort:
            params["output_config"] = {"effort": effort}
        if tools:
            params["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                               for t in tools]
        try:
            async with self._client() as client:
                for _ in range(8):
                    response = await client.beta.messages.create(**params)
                    if response.stop_reason == "refusal":
                        return tr("Sorry, I can't say anything about that.")
                    if response.stop_reason == "pause_turn":
                        messages.append({"role": "assistant", "content": response.content})
                        continue
                    tool_uses = [b for b in response.content if b.type == "tool_use"]
                    if response.stop_reason != "tool_use" or not tool_uses:
                        return "".join(b.text for b in response.content if b.type == "text").strip()
                    # Send the answer back unchanged (including thinking blocks), then all results in one message
                    messages.append({"role": "assistant", "content": response.content})
                    results = []
                    for block in tool_uses:
                        args = block.input if isinstance(block.input, dict) else {}
                        result = await run_tool(block.name, args)
                        entry = {"type": "tool_result", "tool_use_id": block.id,
                                 "content": json.dumps(result, ensure_ascii=False)}
                        if "error" in result:
                            entry["is_error"] = True
                        results.append(entry)
                    messages.append({"role": "user", "content": results})
        except anthropic.APIStatusError as exc:
            raise ProviderError(tr("Claude returned {status}: {detail}", status=exc.status_code, detail=exc.message),
                                exc.status_code) from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError(tr("Claude not reachable: {error}", error=exc)) from exc
        return ""
