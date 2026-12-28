"""KI-Anbieter: Claude-Adapter gegen einen nachgebauten Messages-API-Server und die Rückfallkette."""

import asyncio

from aiohttp import web
from aiohttp.test_utils import TestServer

from ampi.hub import Hub
from ampi.llm import ProviderError
from ampi.llm.anthropic_api import AnthropicProvider
from ampi.i18n import tr_marked
from ampi.llm.openai_compat import NO_TOOLS, OpenAICompatProvider

TOOLS = [{"name": "pause_print", "description": "Pausiert", "parameters": {
    "type": "object", "properties": {"printer": {"type": "string"}}, "required": ["printer"]}}]


def message(content, stop_reason):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": content,
            "stop_reason": stop_reason, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}


def test_anthropic_tool_loop_against_fake_api():
    received = []
    replies = [
        message([{"type": "thinking", "thinking": "", "signature": "sig"},
                 {"type": "tool_use", "id": "toolu_1", "name": "pause_print", "input": {"printer": "U1"}}],
                "tool_use"),
        message([{"type": "text", "text": "Soll ich pausieren?"}], "end_turn"),
    ]

    async def messages_endpoint(request: web.Request) -> web.Response:
        received.append({"body": await request.json(), "beta": request.headers.get("anthropic-beta", ""),
                         "auth": request.headers.get("Authorization", ""),
                         "version": request.headers.get("anthropic-version", "")})
        return web.json_response(replies.pop(0))

    async def scenario():
        app = web.Application()
        app.router.add_post("/v1/messages", messages_endpoint)
        async with TestServer(app) as server:
            provider = AnthropicProvider({"api_key": "sk-test", "model": "", "effort": "low",
                                          "base_url": str(server.make_url("")).rstrip("/")}, {"timeout_s": 10})
            calls = []

            async def run_tool(name, args):
                calls.append((name, args))
                return {"status": "wartet auf Bestätigung"}

            reply = await provider.chat("System", [{"role": "user", "content": "Hallo"},
                                                   {"role": "assistant", "content": "Hi"}],
                                        "Pausiere", TOOLS, run_tool)
        return reply, calls

    reply, calls = asyncio.run(scenario())
    assert reply == "Soll ich pausieren?"
    assert calls == [("pause_print", {"printer": "U1"})]
    first, second = received[0], received[1]
    # SDK 2.x: Schlüssel als Bearer-Token, API-Version 2026-10-21 (lehnt temperature generell ab)
    assert first["auth"] == "Bearer sk-test" and first["version"] == "2026-10-21"
    assert "server-side-fallback-2026-07-01" in first["beta"]
    body = first["body"]
    assert body["model"] == "claude-opus-5-5" and body["fallbacks"] == "default"
    assert body["system"] == "System" and body["output_config"] == {"effort": "low"}
    assert "temperature" not in body                                     # aktuelle Modelle lehnen sie ab
    assert body["tools"][0]["input_schema"]["required"] == ["printer"]
    # Zweite Anfrage: Antwort unverändert zurück (inkl. Denkblock), dann das Werkzeug-Ergebnis
    assistant_turn, tool_turn = second["body"]["messages"][-2], second["body"]["messages"][-1]
    assert [b["type"] for b in assistant_turn["content"]] == ["thinking", "tool_use"]
    assert tool_turn["content"][0]["type"] == "tool_result" and tool_turn["content"][0]["tool_use_id"] == "toolu_1"


def test_fallback_chain_uses_next_provider(tmp_path, monkeypatch):
    async def failing(self, path, payload):
        if self.cfg["id"] == "lokal":
            raise ProviderError("Server meldet 503: Wartung", 503)
        return {"choices": [{"message": {"content": "Antwort aus der Cloud"}}]}

    monkeypatch.setattr(OpenAICompatProvider, "_post", failing)

    async def scenario():
        hub = Hub(tmp_path)
        ai = hub.config.data["ai"]
        ai["providers"][0]["model"] = "qwen"
        ai["providers"].append({"name": "Ersatz", "kind": "openai", "base_url": "http://x/v1", "model": "gpt"})
        hub.config.update({"ai": ai})
        first = await hub.chat("Wie geht's?", speak=False)
        ai["providers"][1]["enabled"] = False
        hub.config.update({"ai": ai})
        hub.assistant.reset()
        second = await hub.chat("Und jetzt?", speak=False)
        return first, second

    first, second = asyncio.run(scenario())
    assert first["text"] == "Antwort aus der Cloud" and first["provider"] == "Ersatz"
    assert second["ok"] is False and "Wartung" in second["text"]     # ohne Ersatz kommt der Fehler durch


def test_image_checks_switch_thinking_off(tmp_path, monkeypatch):
    """Models that think by default (qwen3.5, gemma4) spent the 400 tokens of an image check on thinking and answered
    nothing; ask_image sends reasoning_effort "none", a server that refuses it gets the request without, and the
    chat sends the provider's own setting."""
    sent = []

    async def post(self, path, payload):
        sent.append(dict(payload))
        if self.cfg["id"] == "strict" and "reasoning_effort" in payload:
            raise ProviderError("Server meldet 400: unknown field reasoning_effort", 400)
        return {"choices": [{"message": {"content": '{"visible": true, "failure": false, "confidence": 0.9, '
                                                    '"reason": "sauber"}'}}]}

    monkeypatch.setattr(OpenAICompatProvider, "_post", post)

    async def scenario():
        hub = Hub(tmp_path)
        ai = hub.config.data["ai"]
        ai["providers"] = [{"id": "lokal", "name": "Ollama", "kind": "openai", "base_url": "http://x/v1",
                            "model": "qwen3.5:4b", "effort": "low"}]
        hub.config.update({"ai": ai})
        answer, provider = await hub.assistant.ask_image("prompt", "Prüfe", (b"jpg", "image/jpeg"), str)
        await hub.chat("Wie geht's?", speak=False)
        ai["providers"][0].update(id="strict", effort="")
        hub.config.update({"ai": ai})
        hub.assistant.reset()
        await hub.assistant.ask_image("prompt", "Prüfe", (b"jpg", "image/jpeg"), str)
        return provider

    assert asyncio.run(scenario()) == "Ollama"
    check, chat, strict_first = sent[:3]
    assert check["reasoning_effort"] == "none" and check["max_tokens"] == 400
    assert chat["reasoning_effort"] == "low"                                 # the provider's own setting
    assert strict_first["reasoning_effort"] == "none"
    # Refused: first without the temperature (as before), then without reasoning_effort
    assert [("temperature" in p, "reasoning_effort" in p) for p in sent[2:]] == [(True, True), (False, True),
                                                                              (False, False)]


def test_thinking_off_only_for_openai_compatible_providers():
    from ampi.config import normalize_provider
    assert normalize_provider({"kind": "openai", "effort": "none"}, set())["effort"] == "none"
    assert normalize_provider({"kind": "anthropic", "effort": "none"}, set())["effort"] == ""


def test_a_model_without_tools_is_told_so_and_the_user_sees_it(monkeypatch):
    """Ollama refuses tools for some models ("does not support tools"). The question goes again without them, and
    without a detour over temperature and thinking; the model learns it cannot look anything up (Gemma 3 invented
    search results), and the answer says so below."""
    sent = []

    async def post(self, path, payload):
        sent.append(payload)
        if "tools" in payload:
            raise ProviderError('Server meldet 400: {"error":"registry.ollama.ai/library/gemma3:4b does not support '
                                'tools"}', 400)
        return {"choices": [{"message": {"content": "Dazu kann ich gerade nichts nachsehen."}}]}

    monkeypatch.setattr(OpenAICompatProvider, "_post", post)
    provider = OpenAICompatProvider({"id": "lokal", "name": "Ollama", "kind": "openai", "base_url": "http://x/v1",
                                     "model": "gemma3:4b"}, {})

    async def run_tool(name, args):
        raise AssertionError("no tool can run")

    reply = asyncio.run(provider.chat("SYSTEM", [], "Such meine Drucker", TOOLS, run_tool))
    assert len(sent) == 2 and "temperature" in sent[1]          # only the tools were dropped
    assert "tools" not in sent[1] and sent[1]["messages"][0]["content"].startswith("SYSTEM\n\n")
    assert sent[1]["messages"][0]["content"] == "SYSTEM\n\n" + tr_marked(NO_TOOLS)
    assert reply.startswith("Dazu kann ich") and "gemma3:4b" in reply and "qwen3-vl:4b-instruct" in reply


def test_context_overflow_is_no_tool_refusal(monkeypatch):
    """Ollama 400 'the prompt is longer than the context length': after a tool call the prompt outgrew num_ctx.
    That must raise the context error at once - no retry without temperature/tools, no NO_TOOLS_NOTE."""
    import pytest
    sent = []

    async def post(self, path, payload):
        sent.append(payload)
        if any(m.get("role") == "tool" for m in payload["messages"]):
            raise ProviderError("Server returned 400: {\"error\": \"the prompt is longer than the context "
                                "length currently available to the model\"}", 400)
        return {"choices": [{"message": {"content": "", "tool_calls": [{"id": "1", "function": {
            "name": "find_printers", "arguments": "{}"}}]}}]}

    monkeypatch.setattr(OpenAICompatProvider, "_post", post)
    provider = OpenAICompatProvider({"id": "lokal", "kind": "openai", "base_url": "http://x/v1",
                                     "model": "qwen3:4b", "send_temperature": True}, {"reasoning": "low"})

    async def run_tool(name, args):
        return {"printers": [{"name": "x" * 100}]}

    with pytest.raises(ProviderError) as caught:
        asyncio.run(provider.chat("SYSTEM", [], "Such meine Drucker", TOOLS, run_tool))
    msg = str(caught.value)
    assert ("context" in msg.lower() or "kontext" in msg.lower()) and "num_ctx" in msg
    assert "new conversation" in msg or "neues Gespräch" in msg     # tests run in German
    assert "cannot use AMPI's tools" not in msg and "Werkzeuge nicht nutzen" not in msg
    assert len(sent) == 2                     # first call + the overflowing one, no retry at all
    assert "tools" in sent[1] and "temperature" in sent[1] and "reasoning_effort" in sent[1]


def test_400_without_detail_still_falls_back_to_no_tools(monkeypatch):
    """A 400/422 with no detail at all: as before, temperature and reasoning go first, then the tools."""
    sent = []

    async def post(self, path, payload):
        sent.append(payload)
        if "tools" in payload:
            raise ProviderError("Server returned 400: ", 400)
        return {"choices": [{"message": {"content": "Antwort ohne Werkzeuge."}}]}

    monkeypatch.setattr(OpenAICompatProvider, "_post", post)
    provider = OpenAICompatProvider({"id": "lokal", "kind": "openai", "base_url": "http://x/v1",
                                     "model": "qwen3:4b", "send_temperature": True}, {"reasoning": "low"})

    async def run_tool(name, args):
        raise AssertionError("no tool can run")

    reply = asyncio.run(provider.chat("SYSTEM", [], "Hallo", TOOLS, run_tool))
    assert [("temperature" in p, "reasoning_effort" in p, "tools" in p) for p in sent] == [
        (True, True, True), (False, True, True), (False, False, True), (False, False, False)]
    assert reply.startswith("Antwort ohne Werkzeuge") and "qwen3:4b" in reply   # NO_TOOLS_NOTE appended


def test_tool_result_is_capped_with_a_note():
    """One tool result (e.g. a long printer search) must not fill a small model's context."""
    import json
    from ampi.assistant_tools import MAX_TOOL_RESULT, cap_tool_result
    small = {"printers": [{"name": "U1"}]}
    assert cap_tool_result(small) is small
    big = {"printers": [{"name": "p", "address": "192.168.1.50"}] * 200, "note": "n"}
    capped = cap_tool_result(big)
    text = json.dumps(capped, ensure_ascii=False)
    assert len(text) <= MAX_TOOL_RESULT + 50
    assert "_shortened_note" in capped and ("shortened to fit" in capped["_shortened_note"]
                                            or "passend gekürzt" in capped["_shortened_note"])
    assert capped["printers"], "the beginning of the result stays usable"


def test_a_server_that_takes_the_tools_adds_no_note(monkeypatch):
    async def post(self, path, payload):
        return {"choices": [{"message": {"content": "Alles gut."}}]}

    monkeypatch.setattr(OpenAICompatProvider, "_post", post)
    provider = OpenAICompatProvider({"id": "lokal", "name": "Ollama", "kind": "openai", "base_url": "http://x/v1",
                                     "model": "qwen3-vl:4b-instruct"}, {})
    assert asyncio.run(provider.chat("SYSTEM", [], "Hallo", TOOLS, lambda n, a: None)) == "Alles gut."


def test_detailed_refusal_without_the_word_tool_still_falls_back_to_no_tools(monkeypatch):
    """A server that words its refusal otherwise ("function calling is not supported") keeps the old fallback:
    temperature and reasoning go first, then the tools, and the answer carries the no-tools note."""
    sent = []

    async def post(self, path, payload):
        sent.append(payload)
        if "tools" in payload:
            raise ProviderError('Server returned 400: {"error": "function calling is not supported"}', 400)
        return {"choices": [{"message": {"content": "Antwort ohne Werkzeuge."}}]}

    monkeypatch.setattr(OpenAICompatProvider, "_post", post)
    provider = OpenAICompatProvider({"id": "lokal", "kind": "openai", "base_url": "http://x/v1",
                                     "model": "qwen3:4b", "send_temperature": True}, {"reasoning": "low"})

    async def run_tool(name, args):
        raise AssertionError("no tool can run")

    reply = asyncio.run(provider.chat("SYSTEM", [], "Hallo", TOOLS, run_tool))
    assert [("temperature" in p, "reasoning_effort" in p, "tools" in p) for p in sent] == [
        (True, True, True), (False, True, True), (False, False, True), (False, False, False)]
    assert reply.startswith("Antwort ohne Werkzeuge") and "qwen3:4b" in reply


def test_other_context_wordings_are_recognised():
    from ampi.llm.openai_compat import _context_overflow
    for text in ("the request exceeds the available context size, try increasing it",     # llama.cpp
                 "prompt is too long: 210000 tokens > 200000 maximum",                     # Anthropic-style
                 "This model's maximum context length is 8192 tokens"):                    # OpenAI-style
        assert _context_overflow(text), text
    assert not _context_overflow("function calling is not supported")
