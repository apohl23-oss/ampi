"""Conversation and browser-client methods of the hub: chat, language, client configuration, broadcast.

Mixin only, no behaviour here. Logs through ampi.hub (see .common).
"""

from __future__ import annotations

import asyncio
import time

from .. import i18n
from ..i18n import tr

from .common import MONITOR_MESSAGES


class _ClientsMixin:
    # --- Conversation -------------------------------------------------
    async def chat(self, text: str, speak: bool = True) -> dict:
        user = {"role": "user", "text": text, "ts": time.time()}
        self.chat_log.append(user)
        await self.broadcast({"type": "chat", "message": user})
        async with self._chat_lock:
            try:
                result = await self.assistant.ask(text)
                reply, provider, ok = result["text"], result["provider"], True
                images, choices = result.get("images") or [], result.get("choices")
                cards = {k: result[k] for k in ("setup", "issue") if result.get(k)}
                ext_cards = result.get("cards") or []      # extension cards of this answer (ADR 0011)
            except Exception as exc:
                reply, provider, ok = tr("The AI is not reachable right now: {error}", error=exc), "", False
                images, choices, cards, ext_cards = [], None, {}, []
        answer = {"role": "assistant", "text": reply, "ts": time.time(), "ok": ok, "provider": provider}
        if images:                                # camera images the assistant looked at, shown with its answer
            answer["images"] = images
        if choices:                               # its question (ask_user): the chat shows the answers as buttons
            answer["choices"] = choices
        answer.update(cards)                      # setup cards and a GitHub draft, shown under the answer
        if ext_cards:                             # extension cards: the page hands each to its extension
            answer["cards"] = ext_cards
        self.chat_log.append(answer)
        await self.broadcast({"type": "chat", "message": answer})
        if ok and speak and reply and self.config.get("announce", "speak_chat_replies"):
            asyncio.get_running_loop().create_task(self.say(reply, kind="chat"))
        return answer

    # --- Language -----------------------------------------------------
    async def set_language(self, setting: str) -> dict:
        """Switches the server language ("de", "en" or "auto"). Stored events keep their text."""
        code = i18n.resolve(setting)
        self.config.update({"general": {**self.config.get("general"), "language": setting},
                            "stt": {**self.config.get("stt"), "language": code}})
        i18n.set_language(setting)
        self.assistant.reset()
        for driver in list(self.drivers.values()):
            driver.refresh()          # rebuild labels (heaters, fans …) in the new language
        client = self.client_config()
        await self.broadcast({"type": "client", "client": client})
        return client

    # --- Browser connections ------------------------------------------
    def _config_written(self) -> None:
        """Tells the open pages that the settings changed: a settings page loads them again before it saves."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:            # written before the server runs, e.g. the first access token
            return
        loop.create_task(self.broadcast({"type": "config", "revision": self.config.revision}))

    def client_config(self) -> dict:
        tts, stt = self.config.get("tts"), self.config.get("stt")
        return {"tts_provider": tts.get("provider"), "browser_voice": tts.get("browser_voice", ""),
                "stt_provider": stt.get("provider"), "stt_language": stt.get("language") or i18n.get_language(),
                "speak_chat_replies": self.config.get("announce", "speak_chat_replies"),
                "ai_enabled": self.config.get("ai", "enabled"),
                "ai_ready": self.assistant.ready,
                # the setup assistant opens by itself until it was finished or skipped, while no printer is set up
                "setup_open": not self.config.get("setup", "done") and not self.config.get("printers"),
                "language": i18n.get_language(), "language_setting": self.config.get("general", "language")}

    def hello(self, level: str = "full") -> dict:
        """The first WebSocket message. A page with a monitoring token gets empty chat, pending actions and spool
        questions (see MONITOR_MESSAGES)."""
        for state in self.states.values():
            state.job = (self.jobs.current(state.id) or {}).get("uid", "")
        full = level == "full"
        hello = {"type": "hello", "states": [s.to_dict() for s in self.states.values()],
                 "events": list(self.events)[-80:], "chat": list(self.chat_log) if full else [],
                 "pending": [p.to_dict() for p in self.pending.values()] if full else [],
                 "undo": self.undo_list() if full else [],
                 "client": self.client_config(),
                 "spool_questions": self.spool_watch.list() if full else [],
                 "lightshow": self.lightshow.status(),
                 "update": self.updater.status}
        if full:                                  # monitoring pages never learn that an extension runs
            host = getattr(self, "extensions", None)
            hello["extensions"] = host.list_entries() if host is not None else []
        return hello

    @staticmethod
    def visible(message: dict, level: str) -> bool:
        """Whether a WebSocket message goes to a page with this access level."""
        if level == "full":
            return True
        return message.get("type") in MONITOR_MESSAGES and not (
            message.get("type") == "say" and message.get("kind") == "chat")    # a spoken chat answer is chat

    async def broadcast(self, message: dict) -> None:
        for ws, level in list(self.clients.items()):
            if not self.visible(message, level):
                continue
            try:
                await ws.send_json(message)
            except Exception:
                self.clients.pop(ws, None)
