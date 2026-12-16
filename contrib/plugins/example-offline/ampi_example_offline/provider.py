"""The AI provider: answers with the status of the printer a question names, found through AMPI's tools.

AMPI creates the class as ``OfflineStatus(cfg, settings)`` for every use: ``cfg`` is this provider's entry under
Settings → AI, ``settings`` the shared AI settings (never the other providers). ``chat`` gets the conversation and
``run_tool``, which calls one of AMPI's tools – only with the permission "tools" in plugin.json; without it ``tools``
is None and every call returns {"error": …}.
"""

import re

MODEL = {"id": "offline", "name": "Offline status"}


def _describe(status: dict) -> str:
    parts = [f"{status.get('name')}: {status.get('status')}"]
    if status.get("file"):
        parts.append(str(status["file"]))
    if status.get("progress_percent") is not None:
        parts.append(f"{status['progress_percent']} %")
    return ", ".join(parts) + "."


class OfflineStatus:
    def __init__(self, cfg: dict, settings: dict):
        self.cfg = cfg

    async def chat(self, system, history, user_text, tools, run_tool, images=None) -> str:
        if tools is None:
            return "I may not look at the printers: this building block needs the permission “tools”."
        words = [word for word in re.split(r"[^\w-]+", user_text or "") if len(word) >= 2]
        answer = {}
        for word in words + [""]:                   # "" finds the only printer, or says which ones exist
            answer = await run_tool("get_printer_status", {"printer": word})
            if "error" not in answer:
                return _describe(answer)
        return str(answer.get("error") or "No printer found.")

    async def list_models(self) -> list:
        return [MODEL]

    async def resolve_model(self) -> str:
        return MODEL["id"]
