"""AI routes.

The chat, confirming, rejecting and undoing what it proposed, speech in and out, models, the AI test and the sign-in
with ChatGPT.
"""

from __future__ import annotations

import asyncio

from aiohttp import web

from ..i18n import tr
from ..voice import list_voices, synthesize, transcribe
from .keys import HUB


async def chat(request: web.Request) -> web.Response:
    data = await request.json()
    text = str(data.get("text", "")).strip()
    if not text:
        raise ValueError(tr("Empty message"))
    answer = await request.app[HUB].chat(text, speak=bool(data.get("speak", True)))
    return web.json_response(answer)


async def chat_reset(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    hub.assistant.reset()
    hub.chat_log.clear()
    await hub.broadcast({"type": "chat_reset"})
    return web.json_response({"ok": True})


async def pending_confirm(request: web.Request) -> web.Response:
    result = await request.app[HUB].confirm(request.match_info["id"])
    return web.json_response({"message": result})


async def pending_reject(request: web.Request) -> web.Response:
    request.app[HUB].reject(request.match_info["id"])
    return web.json_response({"ok": True})


async def undo_setting(request: web.Request) -> web.Response:
    """Puts a printer setting back that the assistant changed (propose_setting_fix) within the last ten minutes."""
    return web.json_response({"message": await request.app[HUB].undo_setting(request.match_info["id"])})


async def stt(request: web.Request) -> web.Response:
    body = await request.read()
    text = await transcribe(request.app[HUB].config.get("stt"), body)
    return web.json_response({"text": text})


async def tts_test(request: web.Request) -> web.Response:
    data = await request.json()
    text = str(data.get("text") or tr("Hello, this is AMPI. Speech output is working."))
    result = await synthesize(request.app[HUB].config.get("tts"), text)
    if result is None:
        return web.json_response({"browser": True, "text": text})
    body, content_type = result
    return web.Response(body=body, content_type=content_type)


async def tts_voices(request: web.Request) -> web.Response:
    """The voices of the saved speech output (ElevenLabs: those of the account), for the voice field."""
    return web.json_response(await list_voices(request.app[HUB].config.get("tts")))


async def audio(request: web.Request) -> web.Response:
    item = request.app[HUB].audio.get(request.match_info["id"])
    if item is None:
        raise web.HTTPNotFound()
    body, content_type = item
    return web.Response(body=body, content_type=content_type, headers={"Cache-Control": "max-age=3600"})


async def ai_models(request: web.Request) -> web.Response:
    provider = request.query.get("provider", "")
    return web.json_response(await request.app[HUB].assistant.list_models(provider))


async def ai_test(request: web.Request) -> web.Response:
    provider = request.query.get("provider", "")
    return web.json_response(await request.app[HUB].assistant.test(provider))


def _chatgpt_error(exc) -> web.Response:
    """AuthError from openai_oauth as {"error": message}: 400, or the status the error carries."""
    status = exc.status if isinstance(exc.status, int) and 400 <= exc.status < 600 else 400
    return web.json_response({"error": exc.message}, status=status)


async def _json_body(request: web.Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def chatgpt_status(request: web.Request) -> web.Response:
    """The saved ChatGPT accounts (e-mail, plan usage) for the settings page. Never carries tokens."""
    from .. import openai_oauth

    try:
        auth = openai_oauth.manager()
    except openai_oauth.AuthError as exc:
        return _chatgpt_error(exc)
    hub = request.app[HUB]
    if hasattr(hub, "chatgpt_login_status"):
        login = hub.chatgpt_login_status()
    else:
        current = getattr(hub, "chatgpt_login", None)
        login = ({"active": not current.get("done"), "profile": current.get("profile") if not current.get("done")
                  else None, "result": current.get("result"), "error": current.get("error")}
                 if isinstance(current, dict) else {"active": False, "profile": None, "result": None, "error": None})
    return web.json_response({"profiles": auth.profiles(), "login": login, "usage_url": openai_oauth.USAGE_URL})


async def chatgpt_login_start(request: web.Request) -> web.Response:
    """Opens the sign-in on this host and returns the address for the browser. The address is not logged."""
    from .. import openai_oauth

    data = await _json_body(request)
    profile = data.get("profile")
    if profile is not None and not isinstance(profile, str):
        raise ValueError(tr("Invalid ChatGPT profile."))
    hub = request.app[HUB]
    try:
        if hasattr(hub, "start_chatgpt_login"):
            url = await hub.start_chatgpt_login(profile or None)
        else:       # a hub that only supplies the manager (a simple test double): keep the attempt here
            url = await _start_chatgpt_attempt(hub, profile or None)
    except openai_oauth.AuthError as exc:
        return _chatgpt_error(exc)
    return web.json_response({"url": url})


def _start_chatgpt_attempt(hub, profile_id: str | None) -> object:
    """Fallback for a hub without the sign-in methods: one attempt, its outcome kept on the hub."""
    from .. import openai_oauth

    async def run() -> str:
        attempt = await openai_oauth.manager().start_login(profile_id, port=openai_oauth.DEFAULT_PORT)
        record = {"attempt": attempt, "task": asyncio.current_task(), "done": False, "profile": profile_id,
                  "result": None, "error": None}
        hub.chatgpt_login = record
        try:
            record["result"] = await attempt.wait()
        except openai_oauth.AuthError as exc:
            record["error"] = exc.message
        except asyncio.CancelledError:
            attempt.cancel()
            record["error"] = tr("ChatGPT sign-in was cancelled.")
            raise
        finally:
            record["done"] = True
        return record["result"]

    return run()


async def chatgpt_login_cancel(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    if hasattr(hub, "cancel_chatgpt_login"):
        cancelled = hub.cancel_chatgpt_login()
    else:           # a hub that only supplies the manager: end the attempt this process keeps for it
        current = getattr(hub, "chatgpt_login", None)
        cancelled = False
        if isinstance(current, dict) and current.get("attempt") is not None and not current.get("done"):
            current["attempt"].cancel()
            cancelled = True
    return web.json_response({"cancelled": cancelled, "login": hub.chatgpt_login_status()
                              if hasattr(hub, "chatgpt_login_status") else {"active": False}})


async def chatgpt_logout(request: web.Request) -> web.Response:
    from .. import openai_oauth

    data = await _json_body(request)
    profile = data.get("profile")
    if not isinstance(profile, str) or not profile.strip():
        raise ValueError(tr("Invalid ChatGPT profile."))
    hub = request.app[HUB]
    try:
        if hasattr(hub, "chatgpt_logout"):
            return web.json_response(await hub.chatgpt_logout(profile))
        return web.json_response({"revoked": bool(await openai_oauth.manager().logout(profile.strip()))})
    except openai_oauth.AuthError as exc:
        return _chatgpt_error(exc)


def add_routes(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/chat", chat)
    r.add_post("/api/chat/reset", chat_reset)
    r.add_post("/api/pending/{id}/confirm", pending_confirm)
    r.add_post("/api/pending/{id}/reject", pending_reject)
    r.add_post("/api/undo/{id}", undo_setting)
    r.add_post("/api/stt", stt)
    r.add_post("/api/tts", tts_test)
    r.add_get("/api/tts/voices", tts_voices)
    r.add_get("/api/audio/{id}", audio)
    r.add_get("/api/ai/models", ai_models)
    r.add_post("/api/ai/test", ai_test)
    r.add_get("/api/ai/chatgpt", chatgpt_status)
    r.add_post("/api/ai/chatgpt/login", chatgpt_login_start)
    r.add_post("/api/ai/chatgpt/cancel", chatgpt_login_cancel)
    r.add_post("/api/ai/chatgpt/logout", chatgpt_logout)
