"""The manual G-code terminal, the first extension (ADR 0010, ADR 0011). The core never imports it.

The host creates a new instance on every start. ``start()`` creates the service (``service.py``) with
its context; ``stop()`` ends it (sinks removed, batch task ended, nothing keeps running while the
extension is off); the driver hooks forward to the service. Routes and the page arrive in later steps:
``page()`` stays None and the extension adds no routes yet.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..host import ExtensionContext
    from .service import TerminalService


class TerminalExtension:
    """The terminal extension object: a new instance on every start, dropped on stop (ADR 0011)."""

    def __init__(self, ctx: "ExtensionContext") -> None:
        self.ctx = ctx
        self.service: TerminalService | None = None

    async def start(self) -> None:
        """Create a fresh service for this run and start it."""
        from .service import TerminalService

        self.service = TerminalService(self.ctx)
        await self.service.start()

    async def stop(self) -> None:
        """End the service and drop it; the next start builds a new one."""
        service, self.service = self.service, None
        if service is not None:
            await service.stop()

    async def driver_added(self, printer_id: str, driver) -> None:
        if self.service is not None:
            await self.service.driver_added(printer_id, driver)

    async def driver_removed(self, printer_id: str, driver) -> None:
        if self.service is not None:
            await self.service.driver_removed(printer_id, driver)

    def routes(self):
        """The terminal HTTP API below /api/ext/terminal/ (routes.py)."""
        from .routes import routes as terminal_routes

        return terminal_routes(self)

    def page(self) -> None:
        """No tab yet: the terminal page arrives with its own step."""
        return None
