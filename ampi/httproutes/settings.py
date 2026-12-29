"""Settings routes: the configuration, the building blocks, the language and trying a printer connection."""

from __future__ import annotations

import asyncio

from aiohttp import web

from .. import i18n, plugins
from ..config import OWN_ROUTE_SECTIONS, normalize_printer, restore_secrets
from ..i18n import tr
from ..printers.probe import check_connection
from .keys import HUB, LEVEL, NETWORK


def config_answer(hub, full_revision: bool = False) -> dict:
    """The settings as the page gets them: secrets masked, plus the revision it sends back when it saves.
    The local ``ampi config`` CLI additionally gets ``_revision_full`` (own-route sections included),
    so its save of such a section can be refused as stale; browsers never see or send it."""
    answer = {**hub.config.public(), "_revision": hub.config.revision}
    if full_revision:
        answer["_revision_full"] = hub.config.revision_full
    return answer


async def get_config(request: web.Request) -> web.Response:
    cli = request.headers.get("X-AMPI-Config-CLI") == "1"
    return web.json_response(config_answer(request.app[HUB], full_revision=cli))


async def get_plugins(request: web.Request) -> web.Response:
    return web.json_response(request.app[HUB].plugins_overview())


async def put_plugin(request: web.Request) -> web.Response:
    try:
        data = await request.json()
    except ValueError:
        raise ValueError(tr("Invalid plugin setting")) from None
    # {"enabled": bool} and/or {"runtime": "process" | "inprocess"}
    if (not isinstance(data, dict) or not data or not set(data) <= {"enabled", "runtime"}
            or ("enabled" in data and not isinstance(data["enabled"], bool))
            or ("runtime" in data and data["runtime"] not in plugins.RUNTIMES)):
        raise ValueError(tr("Invalid plugin setting"))
    return web.json_response(await request.app[HUB].set_plugin(
        request.match_info["id"], enabled=data.get("enabled"), runtime=data.get("runtime")))


async def rescan_plugins(request: web.Request) -> web.Response:
    return web.json_response(await request.app[HUB].rescan_plugins())


async def put_config(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    data = await request.json()
    if not isinstance(data, dict):
        raise ValueError(tr("Invalid configuration"))
    revision = data.pop("_revision", None)          # a script that sends none saves as before
    revision_full = data.pop("_revision_full", None)
    # Storage and building blocks change only through their own routes -- except for a local `ampi config`
    # save (full access, ``X-AMPI-Config-CLI`` header), which must be able to set e.g. ``setup.done``.
    # Browsers never send that header, and a foreign page cannot add a custom header without a CORS
    # preflight the origin check above already refuses.
    config_cli = request.headers.get("X-AMPI-Config-CLI") == "1" and request.get(LEVEL) == "full"
    stale = (revision is not None and revision != hub.config.revision) or \
        (config_cli and revision_full is not None and revision_full != hub.config.revision_full)
    if stale:
        return web.json_response({"error": tr(
            "The settings were changed elsewhere in the meantime (another browser, a voice command or a script). "
            "Load them again before saving, so nothing is overwritten."), "code": "config_changed"}, status=409)
    if not config_cli:                  # storage and building blocks change only through their own routes
        for section in OWN_ROUTE_SECTIONS:
            data.pop(section, None)
    # The thermal risk is never accepted through general settings (ADR 0007), not even by a local `ampi config`
    # save: such a save keeps the value already saved, so only a user Start/Resume confirmation (Hub.perform) can
    # change it.
    for printer in data.get("printers") or []:
        if isinstance(printer, dict):
            saved = hub.config.printer(str(printer.get("id") or "")) or {}
            printer["thermal_risk_accepted"] = bool(saved.get("thermal_risk_accepted", False))
    server = data.get("server") if isinstance(data.get("server"), dict) else None
    if server is not None:
        token, read = server.get("access_token", ""), server.get("read_token", "")
        if request.app[NETWORK] and not token:
            raise ValueError(tr("AMPI is reachable on the network, so it needs an access token."))
        if read and token and read == token and read != "********":
            raise ValueError(tr("The monitoring token must differ from the access token."))
    hub.config.update(data)
    i18n.set_language(hub.config.get("general", "language"))
    hub.assistant.reset()
    await hub.reload_printers()
    await hub.broadcast({"type": "client", "client": hub.client_config()})
    asyncio.get_running_loop().create_task(hub.probe_ai())     # AI switched on or off: check it answers
    return web.json_response(config_answer(hub, full_revision=config_cli))


async def try_printer(request: web.Request) -> web.Response:
    """Tries a printer entry as it stands in the settings form, before it is saved. Masked secrets ("********")
    come from the saved entry with the same id, so an unchanged access code need not be typed again."""
    hub = request.app[HUB]
    data = await request.json()
    if not isinstance(data, dict):
        raise ValueError(tr("Invalid configuration"))
    saved = hub.config.printer(str(data.get("id") or "")) or {}
    cfg = normalize_printer(restore_secrets(data, saved), set())
    return web.json_response(await check_connection(cfg))


async def set_language(request: web.Request) -> web.Response:
    """Switches the server language: {"language": "de" | "en" | "auto"}."""
    data = await request.json()
    setting = str(data.get("language", "")).strip().lower() if isinstance(data, dict) else ""
    if setting not in (*i18n.SUPPORTED, "auto"):
        raise ValueError(tr("Unknown language: {language}", language=setting))
    return web.json_response(await request.app[HUB].set_language(setting))


def add_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/config", get_config)
    r.add_put("/api/config", put_config)
    r.add_get("/api/plugins", get_plugins)
    r.add_put("/api/plugins/{id}", put_plugin)
    r.add_post("/api/plugins/rescan", rescan_plugins)
    r.add_post("/api/language", set_language)
    r.add_post("/api/printer-test", try_printer)
