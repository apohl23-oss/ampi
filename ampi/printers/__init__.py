from .base import NotSupported, PrinterDriver, PrinterError


def create_driver(cfg: dict, on_update) -> PrinterDriver:
    if cfg.get("type") == "bambu":
        from .bambu import BambuPrinter
        return BambuPrinter(cfg, on_update)
    if cfg.get("type") == "flashforge":
        from .flashforge import FlashForgePrinter
        return FlashForgePrinter(cfg, on_update)
    if cfg.get("type") == "reprap":
        from .reprap import RepRapPrinter
        return RepRapPrinter(cfg, on_update)
    if cfg.get("type") == "demo":
        from .demo import DemoPrinter
        return DemoPrinter(cfg, on_update)
    from .moonraker import MoonrakerPrinter
    return MoonrakerPrinter(cfg, on_update)


__all__ = ["PrinterDriver", "PrinterError", "NotSupported", "create_driver"]
