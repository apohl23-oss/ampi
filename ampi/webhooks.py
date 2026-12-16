"""Outgoing webhooks: AMPI posts its events to other services (Home Assistant, ntfy, Discord, Slack, own scripts).

Every event that appears in AMPI's event list can be sent; each webhook chooses a preset (important events, print
jobs only, everything). Delivery runs in the background and never blocks or fails AMPI itself. JSON webhooks with a
secret carry an HMAC-SHA256 signature of the body in X-AMPI-Signature, so the receiver can check the sender.

The formats are building blocks of kind ``notify`` (see ampi/plugins.py): the four that come with AMPI register
themselves here, a format from outside registers through the plugin folder. The modules with the bodies are imported
only when a format is used.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from typing import TYPE_CHECKING

import aiohttp

from . import __version__, plugins
from .i18n import N_, tr, tr_marked

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger(__name__)

# The notification formats that come with AMPI: plugin id, key (the "format" in the settings), name and function
# in ampi/notify_formats.py. The function stays a name here, so importing this file imports no format.
BUILT_IN = (
    ("notify.json", "json", N_("JSON (Home Assistant, own scripts)"), "build_json"),
    ("notify.ntfy", "ntfy", N_("ntfy"), "build_ntfy"),
    ("notify.discord", "discord", N_("Discord"), "build_discord"),
    ("notify.slack", "slack", N_("Slack"), "build_slack"),
)
BUILT_IN_API = ">=1.0,<2"
BUILD_TIMEOUT_S = 12.0          # a format in its own process gets 10 s (plugin_process/kinds/notify.py) and stops
FORMATS = tuple(key for _plugin_id, key, _name, _function in BUILT_IN)
PRESETS = {
    "important": {"print_started", "print_finished", "print_cancelled", "print_error", "printer_alert",
                  "vision_alert", "printer_offline", "temp_limit", "preheat_ready", "queue_next", "queue_done",
                  "queue_failed"},
    "jobs": {"print_started", "print_finished", "print_paused", "print_resumed", "print_cancelled", "print_error",
             "preheat_ready", "preheat_end", "queue_added", "queue_started", "queue_next", "queue_done",
             "queue_failed"},
    "all": None,
}


def register_builtins() -> None:
    """Registers the AMPI notification formats as building blocks, without importing a single format module."""
    for plugin_id, key, name, function in BUILT_IN:
        plugins.REGISTRY.register_builtin(plugins.Manifest(
            id=plugin_id, kind="notify", key=key, name=name, version=__version__, api=BUILT_IN_API,
            entry=f"ampi.notify_formats:{function}", builtin=True))


register_builtins()


def _display_name(fmt: str) -> str:
    """The name a person reads for a format, or the key when nothing owns it."""
    plugin = plugins.REGISTRY.find("notify", fmt)
    if plugin is None:
        return fmt
    return tr_marked(plugin.manifest.name) if plugin.source == "builtin" else plugin.manifest.name


def wants(hook: dict, kind: str) -> bool:
    if not hook.get("enabled", True) or not hook.get("url"):
        return False
    preset = PRESETS.get(hook.get("events") or "important", PRESETS["important"])
    return preset is None or kind in preset


async def build(hook: dict, record: dict, state: dict | None = None) -> tuple[bytes, dict]:
    """Body and headers of one delivery in the webhook's format, built by its building block. Since plugin API 1.1
    a format may be a coroutine function, and a format in its own process always answers with an awaitable."""
    fmt = str(hook.get("format") or "json")          # no format at all still means JSON
    target = plugins.REGISTRY.resolve(
        "notify", fmt, missing=tr("No building block for the notification format “{format}”.", format=fmt))
    if not callable(target):
        raise plugins.PluginError(tr("The building block “{name}” does not provide a notification format.",
                                     name=_display_name(fmt)))
    result = target(hook, record, state)
    if inspect.isawaitable(result):
        try:
            # A process block stops itself after its own limit; this one catches a coroutine in AMPI's process
            result = await asyncio.wait_for(result, BUILD_TIMEOUT_S)
        except asyncio.TimeoutError:
            raise plugins.PluginError(tr("The building block “{name}” did not answer within {seconds} s.",
                                         name=_display_name(fmt), seconds=round(BUILD_TIMEOUT_S))) from None
    if not (isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], bytes)
            and isinstance(result[1], dict)):
        raise plugins.PluginError(tr("The building block “{name}” does not provide a notification format.",
                                     name=_display_name(fmt)))
    return result


class Webhooks:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.status: dict[str, dict] = {}      # last delivery per webhook: ok, time, error

    def dispatch(self, record: dict) -> None:
        """Sends an event to every matching webhook in the background."""
        state = self.hub.states.get(record.get("printer_id") or "")
        snapshot = state.to_dict() if state is not None else None
        for hook in self.hub.config.get("webhooks") or []:
            if wants(hook, str(record.get("kind") or "")):
                asyncio.get_running_loop().create_task(self.send(hook, record, snapshot))

    async def send(self, hook: dict, record: dict, state: dict | None = None) -> bool:
        error = ""
        try:
            body, headers = await build(hook, record, state)
        except Exception as exc:            # a format that cannot be resolved or chokes: report, never send
            error = str(exc) or type(exc).__name__
        if not error:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                    async with session.post(hook["url"], data=body, headers=headers) as resp:
                        if resp.status >= 400:
                            error = f"HTTP {resp.status}"
            except Exception as exc:        # network trouble, but also a body or header a format got wrong
                error = str(exc) or type(exc).__name__
        self.status[hook.get("id", "")] = {"ok": not error, "time": time.time(), "error": error}
        if error:
            log.info("Webhook %s failed: %s", hook.get("name") or hook.get("id"), error)
        return not error
