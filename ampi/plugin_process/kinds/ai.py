"""AI providers (kind ``ai``) in their own process.

The contract: a class AMPI creates as ``cls(cfg, settings)`` with the coroutines ``chat``, ``list_models`` and
``resolve_model``. In its own process the block gets its own provider entry and the shared settings of the ``ai``
section without the provider list, which holds the other providers' keys. The host makes a new object for every
call, as AMPI makes one for every use.

``run_tool`` reaches back into AMPI – through the assistant's tool runner, so through ``hub.propose()`` and its
confirmations – only during a ``chat`` of AMPI and only for a block with the permission ``tools``. Without it the
block chats without tools (``tools`` is None) and AMPI refuses the call; the block's ``run_tool`` then returns a
dict with ``"error"``, as the contract has it for a failed tool call.

Errors keep their meaning for the assistant's fallback chain: a ``ProviderError`` of the block (its constructor's
errors included) arrives as a ``ProviderError`` with its status, and so does every reason the process cannot serve –
it cannot start, stopped, did not answer in time. Any other exception of the block reaches the user with its text.
"""

from __future__ import annotations

import uuid
from typing import Any, Awaitable, Callable

from ... import plugins
from ...i18n import tr
from .. import protocol as p
from .base import Adapter as BaseAdapter
from .base import settle

DEFAULT_TIMEOUT_S = 240.0
CHAT_FACTOR = 4                  # a chat is a tool loop of several requests, each limited by the provider itself
METHODS = ("chat", "list_models", "resolve_model")

# The tool runners of the chats that are running, by a token only that chat's block knows
_RUNNERS: dict[str, tuple[plugins.Plugin, Callable[[str, dict], Awaitable[dict]]]] = {}


def not_provided(name: str) -> str:
    return tr("The building block “{name}” does not provide an AI provider.", name=name)


def shared_settings(settings: dict) -> dict:
    return {key: value for key, value in (settings or {}).items() if key != "providers"}


async def _run_tool(params: Any) -> dict:
    """AMPI's side of run_tool, offered while a chat of a block in its own process runs."""
    from ..process import display_name

    params = params if isinstance(params, dict) else {}
    plugin, runner = _RUNNERS.get(str(params.get("chat") or ""), (None, None))
    if plugin is None or runner is None:
        raise PermissionError("run_tool is only offered during a chat of AMPI")
    if "tools" not in plugin.manifest.permissions:
        raise PermissionError(tr("The building block “{name}” may not use AMPI's tools: it lacks the permission "
                                 "“tools”.", name=display_name(plugin)))
    name, args = params.get("name"), params.get("args")
    if not isinstance(name, str) or not isinstance(args, dict):
        raise ValueError("run_tool takes the tool's name and its arguments")
    return await runner(name, args)


# --- AMPI's side ------------------------------------------------------------------------------------------------

class AiProxy:
    """A block in its own process as the assistant sees it: a class made with (cfg, settings)."""

    plugin: plugins.Plugin

    def __init__(self, cfg: dict, settings: dict):
        self.cfg = dict(cfg or {})
        self.settings = shared_settings(settings or {})

    def _timeout(self, factor: int = 1) -> float:
        try:
            seconds = float(self.settings.get("timeout_s") or DEFAULT_TIMEOUT_S)
        except (TypeError, ValueError):
            seconds = DEFAULT_TIMEOUT_S
        return max(10.0, seconds) * factor

    async def _call(self, method: str, args: list, timeout: float) -> Any:
        from ...llm import ProviderError
        from .. import HOSTS
        from ..process import RemoteError

        params = {"method": method, "args": p.encode([self.cfg, self.settings, *args])}
        try:
            return p.decode(await HOSTS.process(self.plugin).ask("call", params, timeout))
        except RemoteError as exc:
            if exc.code == p.BLOCK_ERROR and exc.type != "ProviderError":
                raise                                   # the block's own exception: the user reads it
            raise ProviderError(str(exc), exc.status) from exc
        except plugins.PluginError as exc:              # cannot start, stopped, too slow: the next provider
            raise ProviderError(str(exc)) from exc

    async def chat(self, system: str, history: list, user_text: str, tools: list | None,
                   run_tool: Callable[[str, dict], Awaitable[dict]], images: list | None = None) -> str:
        from .. import HOSTS

        allowed = "tools" in self.plugin.manifest.permissions
        token = uuid.uuid4().hex
        _RUNNERS[token] = (self.plugin, run_tool)
        args = [system, list(history or []), user_text, tools if allowed else None,
                [list(image) for image in images] if images else None, token]
        try:
            with HOSTS.process(self.plugin).offering("run_tool", _run_tool):
                return await self._call("chat", args, self._timeout(CHAT_FACTOR))
        finally:
            _RUNNERS.pop(token, None)

    async def list_models(self) -> list:
        return await self._call("list_models", [], self._timeout())

    async def resolve_model(self) -> str:
        return await self._call("resolve_model", [], self._timeout())


def make_proxy(plugin: plugins.Plugin) -> type:
    return type("AiProviderProxy", (AiProxy,), {"plugin": plugin})


# --- The host's side ----------------------------------------------------------------------------------------------

class Adapter(BaseAdapter):
    def check(self) -> None:
        if not (isinstance(self.entry, type) and all(callable(getattr(self.entry, name, None)) for name in METHODS)):
            raise TypeError("the entry is not a class with chat(), list_models() and resolve_model()")

    def _provider(self, cfg: dict, settings: dict) -> Any:
        from ...llm import ProviderError

        try:
            return self.entry(cfg, settings)
        except ProviderError:
            raise
        except Exception as exc:        # a bad setting counts as the provider failing, as inside AMPI
            raise ProviderError(str(exc) or type(exc).__name__) from exc

    async def call(self, params: dict) -> Any:
        method = params.get("method")
        args = p.decode(params.get("args"))
        if method not in METHODS or params.get("handle") is not None:
            raise p.RpcError(p.INVALID_PARAMS, "an AI provider answers chat, list_models and resolve_model")
        if not (isinstance(args, list) and len(args) >= 2 and isinstance(args[0], dict) and isinstance(args[1], dict)):
            raise p.RpcError(p.INVALID_PARAMS, "the provider's settings come first")
        cfg, settings, rest = args[0], args[1], args[2:]
        if method != "chat":
            if rest:
                raise p.RpcError(p.INVALID_PARAMS, f"{method} takes no arguments")
            return p.encode(await settle(getattr(self._provider(cfg, settings), method)()))
        if len(rest) != 6:
            raise p.RpcError(p.INVALID_PARAMS, "chat takes system, history, user_text, tools, images and the token")
        system, history, user_text, tools, images, token = rest
        host = self.host

        async def run_tool(name: str, tool_args: dict) -> dict:
            from ..host import HostApiError

            try:
                return await host.request("run_tool", {"chat": token, "name": name, "args": tool_args})
            except HostApiError as exc:         # a failed tool call is a dict with "error" in this contract
                return {"error": str(exc)}

        provider = self._provider(cfg, settings)
        pictures = [tuple(image) for image in images] if images else None
        return p.encode(await settle(provider.chat(system, history, user_text, tools, run_tool, images=pictures)))
