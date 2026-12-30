"""The manual G-code terminal, the first extension (ADR 0010, ADR 0011). The core never imports it.

This is the entry point the host instantiates when the terminal is switched on. Its service, routes and
page are filled in by the later terminal step; until then switching it on starts an extension with no
routes and no page, which is exactly the host behaviour this class pins.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..host import ExtensionContext


class TerminalExtension:
    """The terminal extension object: a new instance on every start, dropped on stop (ADR 0011)."""

    def __init__(self, ctx: "ExtensionContext") -> None:
        self.ctx = ctx

    async def start(self) -> None:
        """Nothing yet: the terminal service arrives with its own step."""

    async def stop(self) -> None:
        """Nothing yet: the terminal service arrives with its own step."""

    def page(self) -> None:
        """No tab yet: the terminal page arrives with its own step."""
        return None
