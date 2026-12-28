"""OpenAI-compatible Chat Completions servers: llama.cpp router, Ollama, LM Studio, OpenAI, Gemini and others."""

from __future__ import annotations

import base64
import json
import logging

import aiohttp

from ..i18n import N_, tr, tr_marked
from . import Image, ProviderError, ToolRunner, clean_reply

log = logging.getLogger(__name__)
# A server that refuses tools for this model (Ollama: "… does not support tools") still gets the question, without
# them. The model is told it cannot look anything up (a small one otherwise invents search results), and the user is
# told below the answer.
NO_TOOLS = N_("The server does not let this model use tools in this answer: you cannot search, look at a printer or "
              "change anything. Never claim a result you did not look up; say what the user can do instead.")
NO_TOOLS_NOTE = N_("(Note: the model {model} cannot use AMPI's tools, so this answer did not look at your printers. "
                   "A model with tools, such as qwen3-vl:4b-instruct, can.)")
# A prompt that outgrows the context (Ollama with a small num_ctx, after a long tool result) is a 400 too, but it is
# no refusal of the tools: retrying without them would only lose the conversation, and the note would be wrong.
CONTEXT_OVERFLOW = ("context length", "context size", "context window", "context limit", "context_length",
                    "maximum context", "exceeds the context", "prompt is longer", "prompt is too long",
                    "prompt too long", "too many tokens")


def _context_overflow(text: str) -> bool:
    low = text.lower()
    return any(marker in low for marker in CONTEXT_OVERFLOW)


class OpenAICompatProvider:
    def __init__(self, cfg: dict, settings: dict):
        self.cfg = cfg
        self.settings = settings
        self._model_cache = ""

    @property
    def _base(self) -> str:
        base = (self.cfg.get("base_url") or "").strip().rstrip("/")
        if not base:
            raise ProviderError(tr("Base URL is missing."))
        return base

    @property
    def _headers(self) -> dict:
        key = self.cfg.get("api_key")
        return {"Authorization": f"Bearer {key}"} if key else {}

    async def _post(self, path: str, payload: dict) -> dict:
        timeout = aiohttp.ClientTimeout(total=float(self.settings.get("timeout_s") or 240))
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self._base + path, json=payload, headers=self._headers) as resp:
                    text = await resp.text()
                    if resp.status >= 400:
                        raise ProviderError(tr("Server returned {status}: {detail}", status=resp.status,
                                               detail=text[:300]), resp.status)
                    return json.loads(text)
        except aiohttp.ClientError as exc:
            raise ProviderError(tr("Server not reachable: {error}", error=exc)) from exc
        except TimeoutError as exc:
            raise ProviderError(tr("The server did not answer in time.")) from exc

    async def list_models(self) -> list[dict]:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                async with session.get(self._base + "/models", headers=self._headers) as resp:
                    if resp.status >= 400:
                        raise ProviderError(tr("Model list: server returned {status}", status=resp.status), resp.status)
                    data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise ProviderError(tr("Model list not available: {error}", error=exc)) from exc
        return [{"id": m.get("id"), "name": m.get("name") or m.get("id"), "running": m.get("running")}
                for m in (data or {}).get("data", []) if m.get("id")]

    async def resolve_model(self) -> str:
        if self.cfg.get("model"):
            return self.cfg["model"]
        if not self._model_cache:
            # Without a setting, use the model that is currently loaded (routers such as llama.cpp report "running") to avoid a switch
            models = await self.list_models()
            pick = [m for m in models if m.get("running")] or models
            if not pick:
                raise ProviderError(tr("No model is set and the server reports no models."))
            self._model_cache = pick[0]["id"]
        return self._model_cache

    async def chat(self, system: str, history: list[dict], user_text: str,
                   tools: list[dict] | None, run_tool: ToolRunner, images: list[Image] | None = None) -> str:
        content: str | list[dict] = user_text
        if images:      # vision models take images as data URLs next to the text
            content = [{"type": "text", "text": user_text}, *[
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}
                for data, mime in images]]
        messages = [{"role": "system", "content": system}, *history, {"role": "user", "content": content}]
        oa_tools = [{"type": "function", "function": t} for t in tools] if tools else None
        send_temperature = bool(self.cfg.get("send_temperature", True))
        # Thinking: "none" for image checks (ask_image), else the provider's effort. Models that think by default
        # (qwen3.5, gemma4 …) otherwise spend a short answer's whole budget on thinking and return nothing.
        # Ollama, OpenAI and Gemini take reasoning_effort; a server that refuses it gets the request without.
        reasoning = str(self.settings.get("reasoning") or self.cfg.get("effort") or "").strip()
        model = await self.resolve_model()
        tools_refused = False
        for _ in range(8):
            payload = {"model": model, "messages": messages, "stream": False,
                       "max_tokens": int(self.settings.get("max_tokens") or 900)}
            if send_temperature:
                payload["temperature"] = float(self.settings.get("temperature", 0.4))
            if reasoning:
                payload["reasoning_effort"] = reasoning
            if oa_tools:
                payload["tools"] = oa_tools
                payload["tool_choice"] = "auto"
            try:
                data = await self._post("/chat/completions", payload)
            except ProviderError as exc:
                # Some servers refuse temperature, thinking or tools: retry without them, one at a time. A refusal
                # that names the tools drops them first (Ollama: "… does not support tools").
                refused = exc.status in (400, 422)
                if refused and _context_overflow(str(exc)):
                    raise ProviderError(tr("The conversation no longer fits in the model's context ({detail}). "
                                           "Start a new conversation, give the model a larger context (for "
                                           "example with Ollama's num_ctx) or choose a model with a longer "
                                           "context.", detail=str(exc)[:300]), exc.status) from exc
                # Any other refusal left once temperature and thinking are gone is taken for one of the tools:
                # servers word it differently ("function calling is not supported") or give no detail at all.
                if refused and oa_tools and ("tool" in str(exc).lower() or not (send_temperature or reasoning)):
                    log.info("Server rejects tools, continuing without: %s", exc)
                    oa_tools, tools_refused = None, True
                    messages[0] = {"role": "system", "content": f"{system}\n\n{tr_marked(NO_TOOLS)}"}
                    continue
                if refused and send_temperature:
                    send_temperature = False
                    continue
                if refused and reasoning:
                    log.info("Server rejects reasoning_effort %r, continuing without: %s", reasoning, exc)
                    reasoning = ""
                    continue
                raise
            message = ((data.get("choices") or [{}])[0]).get("message") or {}
            calls = message.get("tool_calls") or []
            if not calls:
                reply = clean_reply(message.get("content") or "")
                if tools_refused and reply:
                    reply = f"{reply}\n\n{tr_marked(NO_TOOLS_NOTE, model=model)}"
                return reply
            messages.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": calls})
            for call in calls:
                fn = call.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                result = await run_tool(fn.get("name", ""), args if isinstance(args, dict) else {})
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                 "content": json.dumps(result, ensure_ascii=False)})
        return ""
