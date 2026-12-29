"""Print-cost methods of the hub -- mixin only, no behaviour here. Logs through ampi.hub (see .common)."""

from __future__ import annotations

from .. import costs

from .common import log


class _PrintCostsMixin:
    # --- Print costs ---------------------------------------------------
    def priced_spool(self, data: object) -> object:
        """A spool from the filament page: a price without a currency is in the currency of the print costs now."""
        if isinstance(data, dict) and data.get("price") not in (None, "") and not data.get("price_currency"):
            data["price_currency"] = (self.config.get("costs") or {}).get("currency") or "EUR"
        return data

    def _spool_prices(self, printer_id: str, report: dict) -> dict[int, float]:
        """Price per kg, in the currency of the print costs, of the spool each filament of a checked file would print
        from, where the spool's price is known: the slot the driver proposes, else the only slot of the printer, else
        the head the slicer chose. A filament whose slot is not known keeps the price list."""
        driver = self.drivers.get(printer_id)
        if driver is None:
            return {}
        settings = self.config.get("costs") or {}
        cur, rates = settings.get("currency") or "EUR", settings.get("rates") or {}
        slots = [f.slot for f in driver.state.filaments]
        tools = [t for t in report.get("tools") or [] if isinstance(t, dict)]
        proposal = report.get("slot_proposal") if isinstance(report.get("slot_proposal"), dict) else {}
        prices: dict[int, float] = {}
        for tool in tools:
            try:
                index = int(tool.get("index") or 0)
            except (TypeError, ValueError):
                continue
            pick = proposal.get(str(index))
            if pick:
                slot = driver.proposal_slot(str(pick))
            elif len(slots) == 1:
                slot = slots[0]
            elif isinstance(tool.get("head"), int):
                slot = str(tool["head"])
            else:
                continue
            spool = self.spools.in_slot(printer_id, slot) if slot in slots else None
            price, net = (spool or {}).get("price"), (spool or {}).get("net_weight") or 1000.0
            if not (isinstance(price, (int, float)) and price > 0 and net > 0):
                continue
            try:
                price = costs.convert(price, spool.get("price_currency") or cur, cur, rates)
            except ValueError:                    # a currency AMPI no longer knows: taken as it is
                pass
            prices[index] = price / net * 1000.0
        return prices

    def cost_estimate(self, report: dict, quantity: object = 1, currency: str | None = None,
                      overrides: dict | None = None) -> dict:
        """What printing a checked file costs (costs.py), with the prices under Settings → Print costs, the price of
        the spool each filament comes from where it is known, and one image check per check interval while it prints
        when the image recognition watches this printer."""
        printer_id = str(report.get("printer_id") or "")
        driver = self.drivers.get(printer_id)
        state = driver.state if driver is not None else None
        vision = self.config.get("vision") or {}
        interval = vision.get("interval_s") if vision.get("enabled") and state is not None and state.camera else None
        try:
            pieces = max(1, min(10000, int(quantity or 1)))
        except (TypeError, ValueError):
            pieces = 1
        estimate = costs.estimate(
            report, self.config.get("costs") or {}, printer_id=printer_id,
            model=(state.model if state is not None and state.model else "") or str(report.get("printer_model") or ""),
            spool_prices=self._spool_prices(printer_id, report), ai_interval_s=interval, quantity=pieces,
            currency=currency or None, overrides=overrides if isinstance(overrides, dict) else None)
        return {**estimate, "currencies": list(costs.CURRENCIES)}

    def cost_info(self) -> dict:
        """What Settings → Print costs shows: the settings, the currencies and, per printer, the researched values of
        its model in the settings currency (the placeholders of its empty fields)."""
        settings = self.config.get("costs") or {}
        plain = {**settings, "printers": {}}
        printers = {}
        for p in self.config.get("printers") or []:
            state = self.states.get(p["id"])
            model = (state.model if state is not None and state.model else "") or str(p.get("model") or "")
            profile = costs.printer_costs(plain, p["id"], model)
            printers[p["id"]] = {"name": profile["name"] if profile["key"] else "",
                                 **{k: round(profile[k], 4) for k in costs.PRINTER_FIELDS}}
        return {"settings": settings, "currencies": list(costs.CURRENCIES), "symbols": dict(costs.SYMBOLS),
                "printers": printers}

    def with_cost(self, report: dict) -> dict:
        """The check report with its print costs; a cost that cannot be worked out never breaks the check."""
        try:
            report["cost"] = self.cost_estimate(report)
        except Exception:
            log.exception("Print costs of %s", report.get("file") or "?")
            report["cost"] = None
        return report
