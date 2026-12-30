"""AMPI's own extensions (ADR 0011): optional features that start switched off.

Importing this package registers the built-in extensions' manifests only. The entry module of an
extension (e.g. ampi.extensions.terminal) is imported by the host when the extension is switched on,
never here, so an AMPI that never switched an extension on runs none of its code.
"""

from __future__ import annotations

from .. import __version__, plugins
from ..i18n import N_

# The keys of the extensions AMPI ships. The backup reads this without any discovery: a backup without
# secrets may hold only these folders, because they are reviewed to hold no secrets (ADR 0011).
BUILTIN_KEYS = ("terminal",)

# plugin id, key, name, entry module, entry class. The module stays a name here, so importing this
# package imports no extension code.
_BUILTINS = (
    ("extension.terminal", "terminal", N_("Manual G-code terminal"),
     "ampi.extensions.terminal", "TerminalExtension"),
)


def register_builtins() -> None:
    """Registers AMPI's extensions as built-in building blocks, without importing their modules."""
    for plugin_id, key, name, module, class_name in _BUILTINS:
        plugins.REGISTRY.register_builtin(plugins.Manifest(
            id=plugin_id, kind="extension", key=key, name=name, version=__version__, api=">=1.0,<2",
            entry=f"{module}:{class_name}", builtin=True, runtime=("inprocess",)))


register_builtins()
