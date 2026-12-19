"""The Responses API with a ChatGPT plan ("Sign in with ChatGPT"): OAuth token, SSE streaming, tool calls.

The ChatGPT plan route differs from the normal OpenAI API: every request streams, nothing is stored, the system
prompt goes into "instructions", function tools are grouped in a namespace, and the request must leave out most
optional fields. https://developers.openai.com/siwc/token-sharing-open-source/
"""

from __future__ import annotations

import base64
import json
import logging

import aiohttp

from ..i18n import tr
from . import Image, ProviderError, ToolRunner, clean_reply

log = logging.getLogger(__name__)

# Never sent: the plan route rejects these even when they are harmless elsewhere
FORBIDDEN = ("background", "conversation", "max_output_tokens", "max_tool_calls", "metadata", "moderation",
             "multi_agent", "prompt", "prompt_cache_retention", "safety_identifier", "temperature", "top_logprobs",
             "top_p", "truncation", "user", "previous_response_id", "reasoning")
NAMESPACE = "ampi"
MAX_TOOL_ROUNDS = 8


def _error_body(data) -> tuple[str, str]:
    """(code, detail) of an error body: the structured error object, or a plain detail text from admission."""
    if not isinstance(data, dict):
        return "", str(data or "")[:300]
    err = data.get("error")
    if isinstance(err, dict):
        # param names the offending field for unsupported_capability, so it stands in for a missing message
        return str(err.get("code") or ""), str(err.get("message") or err.get("param") or err.get("code") or "")
    if isinstance(err, str):
        return "", err
    if data.get("detail") is not None:
        return "", str(data["detail"])
    return str(data.get("code") or ""), str(data.get("message") or "")


def _error_text(status, code: str, detail: str) -> str:
    """The user-readable text of a plan usage error, by HTTP status and error code (siwc errors-and-recovery)."""
    if code == "subscription_sharing_user_not_eligible":
        return tr("Your ChatGPT account or workspace cannot use its plan in other apps.")
    if code == "subscription_sharing_usage_limit_exceeded":
        return tr("The ChatGPT plan's usage limit is reached. Set or check the limit at chatgpt.com → Settings → Usage.")
    if code in ("subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"):
        return tr("ChatGPT cannot check the plan's usage right now. Try again later.")
    if code == "subscription_sharing_unsupported_capability":
        return tr("This request uses a feature the ChatGPT plan does not support here ({param}).", param=detail or "?")
    if code in ("subscription_sharing_route_not_supported", "chatpass_v2_scope_not_authorized",
                "chatpass_v2_invalid_authorization_context"):
        return tr("The ChatGPT sign-in does not allow this request. Sign in again and allow plan usage.")
    if status == 401:
        return tr("ChatGPT did not accept the sign-in. Sign in again in the AI settings.")
    return tr("ChatGPT returned {status}: {detail}", status=status, detail=(detail or code or "")[:300])


def _tool_name(item: dict) -> str:
    """A function call's tool name without AMPI's namespace, whether the server reports it prefixed or apart."""
    name = str(item.get("name") or "")
    namespace = str(item.get("namespace") or "")
    if namespace and name.startswith(namespace + "."):
        name = name[len(namespace) + 1:]
    if name.startswith(NAMESPACE + "."):        # the namespace we sent, e.g. "ampi.set_temperature"
        name = name[len(NAMESPACE) + 1:]
    return name


class ChatGPTPlanProvider:
    BASE = "https://api.openai.com/v1"
    # The final answer plus room for thinking: the plan route has no max_output_tokens and AMPI's setting is not sent
    DEFAULT_MAX_TOKENS = 32000

    def __init__(self, cfg: dict, settings: dict, *, auth=None):
        self.cfg = cfg
        self.settings = settings
        self.auth = auth
        self._model_cache = ""

    @property
    def _base(self) -> str:
        # base_url exists only as a test hook; the UI never offers it
        return (self.cfg.get("base_url") or "").strip().rstrip("/") or self.BASE

    def _auth(self):
        if self.auth is not None:
            return self.auth
        from .. import openai_oauth      # imported lazily: the sign-in module is only needed once a token is asked
        return openai_oauth.manager()

    def _profile(self) -> str:
        profile = str(self.cfg.get("profile") or "").strip()
        if not profile:
            raise ProviderError(tr("Sign in with ChatGPT in the AI settings first."))
        return profile

    async def _token(self) -> str:
        profile = self._profile()
        try:
            token = await self._auth().access_token(profile)
        except Exception as exc:            # AuthError from ampi.openai_oauth, and a profile that is gone
            if getattr(exc, "code", None):
                raise ProviderError(str(exc)) from exc
            raise
        if not token:
            raise ProviderError(tr("Sign in with ChatGPT in the AI settings first."))
        return str(token)

    def _headers(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}", "Accept": "text/event-stream",
                "Content-Type": "application/json"}

    async def _models(self, session: aiohttp.ClientSession) -> list[dict]:
        token = await self._token()
        async with session.get(self._base + "/models", headers=self._headers(token)) as resp:
            text = await resp.text()
            if resp.status >= 400:
                code, detail = _error_body(_loads(text))
                raise ProviderError(_error_text(resp.status, code, detail), resp.status)
        data = _loads(text)
        models = data.get("models") if isinstance(data, dict) else None
        return [{"id": m["slug"], "name": m.get("display_name") or m["slug"]}
                for m in models or [] if isinstance(m, dict) and m.get("slug") and m.get("visibility") == "list"]

    async def list_models(self) -> list[dict]:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                return await self._models(session)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise ProviderError(tr("Model list not available: {error}", error=exc)) from exc

    async def resolve_model(self) -> str:
        if self.cfg.get("model"):
            return self.cfg["model"]
        if not self._model_cache:
            models = await self.list_models()
            if not models:
                raise ProviderError(tr("The ChatGPT plan offers no models. Sign in again in the AI settings."))
            self._model_cache = models[0]["id"]
        return self._model_cache

    async def chat(self, system: str, history: list[dict], user_text: str,
                   tools: list[dict] | None, run_tool: ToolRunner, images: list[Image] | None = None) -> str:
        content: list[dict] = [{"type": "input_text", "text": user_text}]
        for data, mime in images or []:
            content.append({"type": "input_image",
                            "image_url": f"data:{mime};base64,{base64.b64encode(data).decode()}"})
        items: list[dict] = [{"role": item.get("role") or "user", "content": item.get("content") or ""}
                             for item in history]
        items.append({"role": "user", "content": content})
        model = await self.resolve_model()
        ran: set[str] = set()           # a function call runs once, whatever the stream repeats
        for _ in range(MAX_TOOL_ROUNDS):
            payload = {"model": model, "instructions": system, "input": items,
                       "store": False, "stream": True}
            if tools:
                payload["tools"] = [{"type": "namespace", "name": NAMESPACE, "description": "AMPI printer tools",
                                     "tools": [{"type": "function", "name": t["name"],
                                                "description": t.get("description") or "",
                                                "parameters": t.get("parameters") or {"type": "object",
                                                                                      "properties": {}}}
                                               for t in tools]}]
            final = await self._stream(payload)
            output = final.get("output") or []
            calls = [item for item in output if isinstance(item, dict) and item.get("type") == "function_call"]
            if not calls:
                return clean_reply(self._text_of(final))
            # store=false: the request must carry the whole context, so the response's items come back in order
            # (reasoning items with their encrypted content included, otherwise a thinking model rejects the call)
            items.extend(output)
            for call in calls:
                call_id = str(call.get("call_id") or call.get("id") or "")
                if call_id and call_id in ran:
                    continue
                if call_id:
                    ran.add(call_id)
                try:
                    args = json.loads(call.get("arguments") or "{}")
                except ValueError:
                    args = {}
                result = await run_tool(_tool_name(call), args if isinstance(args, dict) else {})
                items.append({"type": "function_call_output", "call_id": call_id,
                              "output": json.dumps(result, ensure_ascii=False)})
        log.info("ChatGPT plan: tool rounds exhausted without a final answer")
        return ""

    @staticmethod
    def _text_of(response: dict) -> str:
        """The assistant text of a completed response, from its message items."""
        parts = []
        for item in response.get("output") or []:
            if not isinstance(item, dict) or item.get("type") not in (None, "message") or item.get("role", "assistant") != "assistant":
                continue
            for part in item.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "output_text":
                    parts.append(part.get("text") or "")
        return "".join(parts)

    async def _stream(self, payload: dict) -> dict:
        """One streamed Responses request; returns the final response object after response.completed."""
        if set(payload) & set(FORBIDDEN):      # a plain check: an assert disappears under python -O
            raise ValueError("the ChatGPT plan route does not accept these fields")
        timeout = aiohttp.ClientTimeout(total=float(self.settings.get("timeout_s") or 240))
        token = await self._token()         # before every request: the auth layer refreshes it
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self._base + "/responses", json=payload,
                                        headers=self._headers(token)) as resp:
                    if resp.status >= 400:
                        code, detail = _error_body(_loads(await resp.text()))
                        log.info("ChatGPT plan: HTTP %s %s", resp.status, code or "-")
                        raise ProviderError(_error_text(resp.status, code, detail), resp.status)
                    return await self._events(resp, payload)
        except aiohttp.ClientError as exc:
            raise ProviderError(tr("Server not reachable: {error}", error=exc)) from exc
        except TimeoutError as exc:
            raise ProviderError(tr("The server did not answer in time.")) from exc

    async def _events(self, resp: aiohttp.ClientResponse, payload: dict) -> dict:
        """Reads the SSE stream: finished items and the terminal event; raises on failure or a broken-off stream."""
        data_lines: list[str] = []
        terminal: dict | None = None
        finished: dict[str, dict] = {}      # output items from response.output_item.done, by item id
        max_tokens = int(self.settings.get("max_tokens") or 0) or self.DEFAULT_MAX_TOKENS

        def handle(event: dict) -> None:
            nonlocal terminal
            kind = str(event.get("type") or "")
            if kind == "response.output_item.done" and isinstance(event.get("item"), dict):
                item = event["item"]
                finished[str(item.get("id") or id(item))] = item
            elif kind == "response.completed":
                terminal = event.get("response") if isinstance(event.get("response"), dict) else {}
            elif kind in ("response.failed", "response.incomplete", "error"):
                response = event.get("response") if isinstance(event.get("response"), dict) else {}
                err = response.get("error") or event.get("error") or {}
                code, detail = (_error_body({"error": err}) if isinstance(err, dict)
                                else ("", str(err)))
                if isinstance(err, dict):
                    detail = str(err.get("message") or err.get("param") or code or "")
                status = 429 if code and "usage_limit" in code else 503 if code else 400
                raise ProviderError(_error_text(status, code, detail), status)

        async for raw in resp.content:      # aiohttp splits at line breaks
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line:
                if line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
                continue
            if not data_lines:
                continue
            block, data_lines = "\n".join(data_lines), []
            if block.strip() == "[DONE]":
                break
            try:
                event = json.loads(block)
            except ValueError:
                continue
            if isinstance(event, dict):
                handle(event)

        if terminal is None:
            raise ProviderError(tr("The answer from ChatGPT was cut off."))
        output = terminal.get("output")
        if not isinstance(output, list):
            output = list(finished.values())
            terminal = {**terminal, "output": output}
        text = self._text_of(terminal)
        # The plan route accepts no max_output_tokens, so AMPI's limit becomes a soft one: no answer longer than
        # the limit, instead of a thinking model that spends the short budget on thinking and returns nothing
        if len(text) > max_tokens * 4:
            terminal = {**terminal, "output": [self._message(text[:max_tokens * 4])]}
        return terminal

    def _message(self, text: str) -> dict:
        """A message item in the server's shape, for an answer that replaces the one that came in."""
        return {"type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}]}


def _loads(text: str) -> dict:
    """A JSON body; anything else (an HTML error page, an empty body) becomes a plain detail text."""
    try:
        data = json.loads(text) if text and text.strip() else {}
    except ValueError:
        return {"detail": text[:300]}
    return data if isinstance(data, dict) else {"detail": str(data)[:300]}
