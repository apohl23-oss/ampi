"""Print-cost routes: prices and demo prices, the ECB exchange rates and estimates for a checked report."""

from __future__ import annotations

import asyncio

from aiohttp import ClientError, ClientSession, ClientTimeout, web

from .. import __version__, costs
from ..cost_presets import ECB_URL
from ..i18n import tr
from ..printers import PrinterError
from .keys import HUB


async def costs_info(request: web.Request) -> web.Response:
    return web.json_response(request.app[HUB].cost_info())


async def costs_demo(request: web.Request) -> web.Response:
    """The demo prices of a currency (?currency=USD), for the settings page to load; nothing is saved."""
    return web.json_response(costs.demo_settings(request.query.get("currency", "EUR")))


async def costs_rates(request: web.Request) -> web.Response:
    """Today's euro reference rates of the European Central Bank, only when the user asks; nothing is saved."""
    try:
        async with ClientSession(headers={"User-Agent": f"AMPI/{__version__}"},
                                 timeout=ClientTimeout(total=20)) as session:
            async with session.get(ECB_URL) as resp:
                resp.raise_for_status()
                text = await resp.text()
    except (ClientError, asyncio.TimeoutError) as exc:
        raise PrinterError(tr("The exchange rates could not be loaded: {error}", error=str(exc) or type(exc).__name__)) \
            from exc
    return web.json_response(costs.parse_ecb(text))


async def costs_estimate(request: web.Request) -> web.Response:
    """Print costs of a checked report again, with another quantity, currency or markup ({report, quantity,
    currency, overrides})."""
    data = await request.json()
    report = data.get("report") if isinstance(data, dict) else None
    if not isinstance(report, dict) or not isinstance(report.get("tools") or [], list):
        raise ValueError(tr("A check report is expected."))
    currency = data.get("currency")
    return web.json_response(request.app[HUB].cost_estimate(
        report, data.get("quantity", 1), currency if isinstance(currency, str) else None, data.get("overrides")))


def add_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/costs", costs_info)
    r.add_get("/api/costs/demo", costs_demo)
    r.add_post("/api/costs/rates", costs_rates)
    r.add_post("/api/costs/estimate", costs_estimate)
