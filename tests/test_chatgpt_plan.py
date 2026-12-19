"""The ChatGPT plan provider against a fake Responses API server: models, SSE streaming and the tool loop."""

import asyncio
import base64
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ampi.i18n import set_language
from ampi.llm import ProviderError, create_provider
from ampi.llm.chatgpt_plan import FORBIDDEN, ChatGPTPlanProvider

TOOLS = [{"name": "set_temperature", "description": "Set a heater temperature",
          "parameters": {"type": "object", "properties": {"target": {"type": "number"}}}}]


@pytest.fixture(autouse=True)
def english():
    """The catalog tests pin German; the error texts are checked in English here."""
    set_language("en")


class FakeAuth:
    """Stands in for ampi.openai_oauth: counts token requests and can fail like an AuthError."""

    def __init__(self, fail: BaseException | None = None):
        self.calls = 0
        self.fail = fail
        self.token = "fake-access-token"

    async def access_token(self, profile_id: str) -> str:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return self.token


class Server:
    """A fake API: scripted /v1/responses answers (status, body or SSE events) and a recorded model list."""

    def __init__(self):
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        self.responses: list = []       # per request: (status, body) or a list of SSE events
        self.models = {"models": []}
        self.app = web.Application()
        self.app.router.add_get("/v1/models", self.get_models)
        self.app.router.add_post("/v1/responses", self.post_responses)
        self.url = ""

    async def get_models(self, request):
        self.headers.append(dict(request.headers))
        return web.json_response(self.models)

    async def post_responses(self, request):
        self.requests.append(await request.json())
        self.headers.append(dict(request.headers))
        step = self.responses.pop(0) if self.responses else (500, {"detail": "no scripted answer"})
        if isinstance(step, list):
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            for event in step:
                line = "data: [DONE]\n\n" if event == "[DONE]" else (
                    f"event: {event['type']}\ndata: {json.dumps(event)}\n\n")
                await resp.write(line.encode())
            await resp.write_eof()
            return resp
        status, body = step
        return web.json_response(body, status=status)


async def scenario(func):
    server = Server()
    test_server = TestServer(server.app)
    await test_server.start_server()
    try:
        server.url = str(test_server.make_url("/v1")).rstrip("/")
        await func(server)
    finally:
        await test_server.close()


def provider(server, auth=None, **cfg) -> ChatGPTPlanProvider:
    settings = {"timeout_s": 10, "temperature": 0.7, "max_tokens": 900}
    return ChatGPTPlanProvider({"id": "p1", "name": "Plan", "kind": "chatgpt_plan", "enabled": True,
                                "profile": "prof-1", "model": "gpt-plan", "base_url": server.url, **cfg},
                               settings, auth=auth or FakeAuth())


def completed(output, response_id="resp_1") -> dict:
    return {"type": "response.completed", "sequence_number": 9,
            "response": {"id": response_id, "status": "completed", "output": output}}


def message(text: str, item_id="msg_1") -> dict:
    return {"type": "message", "id": item_id, "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def text_stream(*parts: str, output: list | None = None) -> list:
    events = [{"type": "response.created", "response": {"id": "resp_1", "status": "in_progress"}}]
    for part in parts:
        events.append({"type": "response.output_text.delta", "item_id": "msg_1", "delta": part})
    final = output if output is not None else [message("".join(parts))]
    events += [{"type": "response.output_item.done", "item": item} for item in final]
    events += [completed(final), "[DONE]"]
    return events


def run_tool_collector():
    calls = []

    async def run_tool(name, args):
        calls.append((name, args))
        return {"ok": True, "name": name}

    run_tool.calls = calls
    return run_tool


def test_models_mapping_filter_and_order():
    async def inner(server):
        server.models = {"models": [
            {"slug": "hidden-model", "display_name": "Hidden", "visibility": "hide"},
            {"slug": "second", "display_name": "Second", "visibility": "list"},
            {"slug": "first", "display_name": "First", "visibility": "list"},
            {"slug": "unnamed", "visibility": "list"},
        ]}
        models = await provider(server).list_models()
        assert models == [{"id": "second", "name": "Second"}, {"id": "first", "name": "First"},
                          {"id": "unnamed", "name": "unnamed"}]
        assert len(server.requests) == 0

    asyncio.run(scenario(inner))


def test_resolve_model_uses_setting_else_first_listed():
    async def inner(server):
        server.models = {"models": [{"slug": "a", "display_name": "A", "visibility": "list"},
                                    {"slug": "b", "display_name": "B", "visibility": "list"}]}
        assert await provider(server).resolve_model() == "gpt-plan"          # cfg model wins, no request
        assert server.headers == []
        no_model = provider(server, model="")
        assert await no_model.resolve_model() == "a"
        assert await no_model.resolve_model() == "a"                          # cached

    asyncio.run(scenario(inner))


def test_request_body_follows_plan_route():
    async def inner(server):
        server.responses = [text_stream("Hi")]
        p = provider(server)
        assert await p.chat("You are AMPI.", [{"role": "user", "content": "earlier"},
                                              {"role": "assistant", "content": "yes"}],
                            "now?", TOOLS, run_tool_collector()) == "Hi"
        body = server.requests[0]
        assert body["instructions"] == "You are AMPI."
        assert body["stream"] is True and body["store"] is False
        assert body["model"] == "gpt-plan"
        assert not (set(body) & set(FORBIDDEN))
        assert "max_tokens" not in body and "temperature" not in body
        assert isinstance(body["input"], list)
        assert body["input"][:2] == [{"role": "user", "content": "earlier"},
                                     {"role": "assistant", "content": "yes"}]
        assert body["input"][2]["role"] == "user"
        assert {"type": "input_text", "text": "now?"} in body["input"][2]["content"]
        assert not any(item.get("role") == "system" for item in body["input"])
        ns = body["tools"][0]
        assert ns["type"] == "namespace" and ns["name"] == "ampi"
        assert ns["tools"][0]["type"] == "function" and ns["tools"][0]["name"] == "set_temperature"
        assert ns["tools"][0]["parameters"] == TOOLS[0]["parameters"]
        headers = server.headers[0]
        assert headers["Authorization"] == "Bearer fake-access-token"
        assert headers["Accept"] == "text/event-stream"

    asyncio.run(scenario(inner))


def test_deltas_are_assembled_and_cleaned():
    async def inner(server):
        # deltas carry thinking; the completed output is authoritative
        server.responses = [text_stream("internal", " no", output=[message("Done: 42")])]
        reply = await provider(server).chat("s", [], "q", None, run_tool_collector())
        assert reply == "Done: 42"
        assert server.requests[0].get("tools") is None

    asyncio.run(scenario(inner))


def test_images_are_sent_as_data_urls():
    async def inner(server):
        server.responses = [text_stream("ok")]
        await provider(server).chat("s", [], "what is this?", None, run_tool_collector(),
                                    images=[(b"\x89PNG fake", "image/png")])
        content = server.requests[0]["input"][-1]["content"]
        assert content[1] == {"type": "input_image",
                              "image_url": "data:image/png;base64," + base64.b64encode(b"\x89PNG fake").decode()}

    asyncio.run(scenario(inner))


def test_tool_loop_namespaced_call():
    async def inner(server):
        call = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "ampi.set_temperature",
                "namespace": "ampi", "arguments": "{\"target\": 200}"}
        reasoning = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "xyz"}
        server.responses = [
            text_stream("", output=[reasoning, call]),
            text_stream("", output=[message("Set to 200", "msg_2")]),
        ]
        run_tool = run_tool_collector()
        reply = await provider(server).chat("s", [], "set 200", TOOLS, run_tool)
        assert reply == "Set to 200"
        assert run_tool.calls == [("set_temperature", {"target": 200})]
        second = server.requests[1]
        assert {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "ampi.set_temperature",
                "namespace": "ampi", "arguments": "{\"target\": 200}"} in second["input"]
        assert reasoning in second["input"]          # store=false needs the reasoning item for a thinking model
        outputs = [i for i in second["input"] if i.get("type") == "function_call_output"]
        assert outputs == [{"type": "function_call_output", "call_id": "call_1",
                            "output": json.dumps({"ok": True, "name": "set_temperature"})}]
        assert second["input"][0] == {"role": "user", "content": [{"type": "input_text", "text": "set 200"}]}

    asyncio.run(scenario(inner))


def test_tool_name_variants_and_invalid_json():
    async def inner(server):
        calls = [
            {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "set_temperature",
             "arguments": "{not json"},
            {"type": "function_call", "id": "fc_2", "call_id": "call_2", "name": "set_temperature",
             "namespace": "ampi", "arguments": "{\"target\": 60}"},
        ]
        server.responses = [text_stream("", output=calls), text_stream("", output=[message("ok")])]
        run_tool = run_tool_collector()
        assert await provider(server).chat("s", [], "q", TOOLS, run_tool) == "ok"
        assert run_tool.calls == [("set_temperature", {}), ("set_temperature", {"target": 60})]

    asyncio.run(scenario(inner))


def test_same_call_id_runs_once():
    async def inner(server):
        call = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "get_status",
                "arguments": "{}"}
        server.responses = [text_stream("", output=[call, dict(call, id="fc_1_dup")]), text_stream("", output=[message("done")])]
        run_tool = run_tool_collector()
        assert await provider(server).chat("s", [], "q", TOOLS, run_tool) == "done"
        assert len(run_tool.calls) == 1

    asyncio.run(scenario(inner))


def test_stream_without_completed_is_an_error():
    async def inner(server):
        server.responses = [[{"type": "response.created", "response": {"id": "r"}},
                             {"type": "response.output_text.delta", "delta": "partial"}]]
        with pytest.raises(ProviderError, match="cut off"):
            await provider(server).chat("s", [], "q", None, run_tool_collector())

    asyncio.run(scenario(inner))


def test_failed_mid_stream_with_usage_limit():
    async def inner(server):
        server.responses = [[{"type": "response.created", "response": {"id": "r"}},
                             {"type": "response.output_text.delta", "delta": "x"},
                             {"type": "response.failed", "response": {"status": "failed",
                                                                      "error": {"code": "subscription_sharing_usage_limit_exceeded",
                                                                                "message": "limit"}}}]]
        with pytest.raises(ProviderError, match="usage limit is reached") as info:
            await provider(server).chat("s", [], "q", None, run_tool_collector())
        assert info.value.status == 429

    asyncio.run(scenario(inner))


@pytest.mark.parametrize("status, body, text", [
    (403, {"error": {"code": "subscription_sharing_user_not_eligible", "message": "no"}},
     "cannot use its plan in other apps"),
    (401, {"detail": "Not authenticated"}, "did not accept the sign-in"),
    (401, {"error": {"code": "subscription_sharing_invalid_user", "message": "x"}}, "did not accept the sign-in"),
    (503, {"error": {"code": "subscription_sharing_usage_unavailable"}}, "cannot check the plan's usage"),
    (403, {"error": {"code": "chatpass_v2_scope_not_authorized"}}, "does not allow this request"),
    (400, {"error": {"code": "subscription_sharing_unsupported_capability", "param": "temperature"}},
     r"not support here \(temperature\)"),
    (500, {"detail": "boom"}, r"ChatGPT returned 500: boom"),
])
def test_http_errors(status, body, text):
    async def inner(server):
        server.responses = [(status, body)]
        with pytest.raises(ProviderError, match=text) as info:
            await provider(server).chat("s", [], "q", None, run_tool_collector())
        assert info.value.status == status

    asyncio.run(scenario(inner))


def test_auth_error_becomes_provider_error():
    class AuthError(Exception):
        code = "refresh_token_expired"

    async def inner(server):
        auth = FakeAuth(AuthError("Sign in again"))
        with pytest.raises(ProviderError, match="Sign in again"):
            await provider(server, auth=auth).chat("s", [], "q", None, run_tool_collector())
        assert auth.calls == 1 and server.requests == []

    asyncio.run(scenario(inner))


def test_no_profile():
    async def inner(server):
        auth = FakeAuth()
        with pytest.raises(ProviderError, match="Sign in with ChatGPT"):
            await provider(server, auth=auth, profile="").chat("s", [], "q", None, run_tool_collector())
        assert auth.calls == 0

    asyncio.run(scenario(inner))


def test_token_fetched_before_every_request():
    async def inner(server):
        call = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "get_status", "arguments": "{}"}
        server.responses = [text_stream("", output=[call]), text_stream("", output=[message("ok")])]
        auth = FakeAuth()
        await provider(server, auth=auth).chat("s", [], "q", TOOLS, run_tool_collector())
        assert auth.calls == 2

    asyncio.run(scenario(inner))


def test_registered_as_building_block():
    set_language("en")
    p = create_provider({"id": "x", "kind": "chatgpt_plan", "profile": "p", "model": "m"}, {})
    assert isinstance(p, ChatGPTPlanProvider)
