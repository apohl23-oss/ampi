"""Building-block (plugin) methods of the hub -- mixin only, no behaviour here. Logs through ampi.hub (see .common)."""

from __future__ import annotations

import asyncio
import copy

from .. import plugin_process, plugins
from ..i18n import tr, tr_marked

from .common import log


class _BlocksMixin:
    # --- Building blocks --------------------------------------------------
    def _discover_plugins(self) -> None:
        """Looks for building blocks again: the plugin folder in the data directory and the installed packages.
        Only plugin.json is read, so nothing of a plugin runs here; and a folder AMPI cannot even read is only
        logged – AMPI has to start and Settings has to answer whatever a user copied in."""
        try:
            plugins.REGISTRY.discover(self.data_dir / "plugins")
        except Exception as exc:            # a broken plugin folder may never break AMPI
            log.warning("Looking for building blocks failed: %s", exc)
        host = getattr(self, "extensions", None)     # a rescan may retry a failed extension start (ADR 0011)
        if host is not None:
            host.forget_failures()

    def plugins_overview(self) -> dict:
        """What Settings shows under "Building blocks": the plugin API of this AMPI, the folder where the
        plugins go, and every building block found – with the reason when it cannot be used."""
        return {"api": plugins.API_VERSION_TEXT, "folder": str(self.data_dir / "plugins"),
                "isolation": plugin_process.system_level(), "plugins": plugins.REGISTRY.describe()}

    async def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> dict:
        return await self.set_plugin(plugin_id, enabled=enabled)

    async def set_plugin(self, plugin_id: str, enabled: bool | None = None, runtime: str | None = None) -> dict:
        """Switches one building block on or off and chooses where it runs ("process" or "inprocess", only what its
        manifest allows; built-ins always run in AMPI), then reconnects what needs it. Only the web API with the full
        access token gets here, which is what starting a building block takes."""
        plugin = plugins.REGISTRY.get(plugin_id)
        if plugin is None:
            raise ValueError(tr("Unknown building block: {id}.", id=plugin_id))
        settings = copy.deepcopy(self.config.get("plugins") or {})
        current = dict(settings.get(plugin_id) or {}) if isinstance(settings.get(plugin_id), dict) else {}
        if enabled is not None:
            current["enabled"] = bool(enabled)
        if runtime is not None:
            # extensions always run in AMPI's process, so no runtime choice exists for them (ADR 0011)
            if (plugin.manifest.kind == "extension" or plugin.source == "builtin"
                    or runtime not in plugin.manifest.runtime):
                name = tr_marked(plugin.manifest.name) if plugin.source == "builtin" else plugin.manifest.name
                raise ValueError(tr("The building block “{name}” cannot run there.", name=name))
            current["runtime"] = runtime
        settings[plugin_id] = current
        self.config.update({"plugins": settings})
        await self._plugins_changed()
        return next(item for item in plugins.REGISTRY.describe() if item["id"] == plugin_id)

    async def rescan_plugins(self) -> dict:
        """Looks for building blocks again: the plugin folder and the installed packages. Nothing is imported,
        so this stays safe with a plugin a user just copied in. The discovery itself runs inside the
        reload transaction (see reload_printers): mutating the live registry while another reload holds
        the lock would let that reload read a half-configured registry."""
        self._ext_rescan_pending = True
        await self._plugins_changed()
        return self.plugins_overview()

    async def _plugins_changed(self) -> None:
        """Everything that uses a building block follows a switch or a rescan: the printers are rebuilt (which
        configures the registry), AI providers built from the old state are forgotten, and the browsers get a fresh
        client message, so none keeps using a voice building block that was just switched off. Processes of blocks
        that were switched off, moved into AMPI's process or found anew (a search reloads their code) are stopped."""
        await self.reload_printers()
        await plugin_process.HOSTS.reconcile(plugins.REGISTRY)
        self.assistant.reset()
        await self.broadcast({"type": "client", "client": self.client_config()})
        asyncio.get_running_loop().create_task(self.probe_ai())     # an AI building block came or went
