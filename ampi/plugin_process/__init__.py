"""Building blocks in their own process – stage 2 of the building blocks (docs/adr/0003).

For a building block whose runtime is "process", Plugin.load() returns a proxy (make_proxy) instead of importing the
block: an object with the kind's contract that forwards every call over JSON-RPC to ``ampi plugin-host``, one process
per building block (process.py, kept in HOSTS). The host's side is host.py; containment.py holds the process limits
(level A, every system) and Landlock (level B, Linux).

A process of its own is not a sandbox by itself: without level B a hostile block can still read AMPI's settings. The
settings page says which level this system has.
"""

from __future__ import annotations

from ..i18n import tr
from ..plugins import Plugin, PluginError
from . import kinds
from .containment import system_level
from .process import PluginProcess, ProcessManager, RemoteError, display_name

HOSTS = ProcessManager()


def supports(kind: str) -> bool:
    return kind in kinds.SUPPORTED


def make_proxy(plugin: Plugin) -> object:
    """The proxy of a building block in its own process. Starts nothing: the process starts on the first call."""
    if not supports(plugin.manifest.kind):
        raise PluginError(tr("The building block “{name}” cannot run in its own process yet.",
                             name=display_name(plugin)))
    return kinds.module(plugin.manifest.kind).make_proxy(plugin)


__all__ = ["HOSTS", "PluginProcess", "ProcessManager", "RemoteError", "make_proxy", "supports", "system_level"]
