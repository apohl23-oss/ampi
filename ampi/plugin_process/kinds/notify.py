"""Notification formats (kind ``notify``) in their own process.

The contract is ``build(hook, record, state) -> (body: bytes, headers: dict)``. Since plugin API 1.1 build may be a
coroutine function, and Webhooks awaits an awaitable result – which is what the proxy returns.

The block gets its own settings only: the fields of its manifest and the webhook's id, name, format, events and
secret. Never the URL: the URLs of Discord and Slack webhooks carry their token.
"""

from __future__ import annotations

from typing import Any

from ... import plugins
from ...i18n import tr
from .. import protocol as p
from .base import Adapter as BaseAdapter
from .base import settle

TIMEOUT_S = 10.0
HOOK_KEYS = ("id", "name", "format", "events", "enabled", "secret")


def not_provided(name: str) -> str:
    return tr("The building block “{name}” does not provide a notification format.", name=name)


def own_settings(hook: dict, manifest: plugins.Manifest) -> dict:
    keys = (*HOOK_KEYS, *(field.key for field in manifest.fields))
    return {key: hook[key] for key in keys if key in hook}


class NotifyFormat:
    """A notification format in its own process, as Webhooks sees it: called like build(), it returns an awaitable
    with the block's (body, headers)."""

    def __init__(self, plugin: plugins.Plugin):
        self.plugin = plugin

    def __call__(self, hook: dict, record: dict, state: dict | None = None):
        return self._build(hook, record, state)

    async def _build(self, hook: dict, record: dict, state: dict | None) -> Any:
        from .. import HOSTS

        args = p.encode([own_settings(hook or {}, self.plugin.manifest), record, state])
        value = p.decode(await HOSTS.process(self.plugin).ask("call", {"method": "build", "args": args}, TIMEOUT_S))
        if isinstance(value, list) and len(value) == 2:
            return value[0], value[1]
        return value                    # the wrong shape: Webhooks says the block provides no format


def make_proxy(plugin: plugins.Plugin) -> NotifyFormat:
    return NotifyFormat(plugin)


class Adapter(BaseAdapter):
    def check(self) -> None:
        if not callable(self.entry):
            raise TypeError("the entry is not callable")

    async def call(self, params: dict) -> Any:
        if params.get("method") != "build" or params.get("handle") is not None:
            raise p.RpcError(p.INVALID_PARAMS, "a notification format only builds")
        args = p.decode(params.get("args"))
        if not isinstance(args, list) or not 2 <= len(args) <= 3:
            raise p.RpcError(p.INVALID_PARAMS, "build takes hook, record and state")
        return p.encode(await settle(self.entry(*args)))
