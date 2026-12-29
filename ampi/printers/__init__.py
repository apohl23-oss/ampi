"""The printer drivers AMPI ships, and the building blocks that provide them.

The drivers that come with AMPI register themselves as built-in plugins (see ampi/plugins.py), so a driver
the user installs behaves exactly like one that came with AMPI. The driver modules are still imported only
when a printer of that type is created, and a type without a usable building block becomes an
UnavailablePrinter that says why instead of dropping the printer.
"""

from __future__ import annotations

import logging

from .. import __version__, plugins
from ..i18n import N_, tr, tr_marked
from .base import NotSupported, PrinterDriver, PrinterError

log = logging.getLogger(__name__)

# The drivers that come with AMPI: plugin id, key (the "type" in the settings), name, module and class.
# Module and class stay names here, so importing this file imports no driver: that happens on first use.
BUILT_IN = (
    ("printer.moonraker", "moonraker", N_("Klipper / Moonraker"), "moonraker", "MoonrakerPrinter"),
    ("printer.bambu", "bambu", N_("Bambu Lab (LAN)"), "bambu", "BambuPrinter"),
    ("printer.flashforge", "flashforge", N_("FlashForge Creator 5 (LAN)"), "flashforge", "FlashForgePrinter"),
    ("printer.reprap", "reprap", N_("RepRapFirmware (Duet)"), "reprap", "RepRapPrinter"),
    ("printer.octoprint", "octoprint", N_("OctoPrint"), "octoprint", "OctoPrintPrinter"),
    ("printer.prusalink", "prusalink", N_("PrusaLink (Prusa)"), "prusalink", "PrusaLinkPrinter"),
    ("printer.marlin", "marlin", N_("Marlin (USB)"), "marlin", "MarlinPrinter"),
    ("printer.demo", "demo", N_("Demo (simulated)"), "demo", "DemoPrinter"),
)
BUILT_IN_API = ">=1.0,<2"


def register_builtins() -> None:
    """Registers the AMPI drivers as building blocks, without importing a single driver module."""
    for plugin_id, key, name, module, class_name in BUILT_IN:
        plugins.REGISTRY.register_builtin(plugins.Manifest(
            id=plugin_id, kind="printer", key=key, name=name, version=__version__, api=BUILT_IN_API,
            entry=f"ampi.printers.{module}:{class_name}", builtin=True))


register_builtins()


def _display_name(plugin: plugins.Plugin) -> str:
    """The name a person reads. A name from a built-in is a marked source string, so it is translated here."""
    return tr_marked(plugin.manifest.name) if plugin.source == "builtin" else plugin.manifest.name


def _driver_type(cfg: dict) -> tuple[type | None, str]:
    """The driver class for a printer type, or None plus the reason why there is none. Asking a building block
    loads its module, so this is where the code of a building block runs for the first time – and only here."""
    printer_type = str(cfg.get("type") or "moonraker")      # no type at all still means Moonraker
    plugin = plugins.REGISTRY.find("printer", printer_type)
    if plugin is None:
        return None, tr("No building block for the printer type “{type}”.", type=printer_type)
    if printer_type in ("marlin", "octoprint") and cfg.get("demo"):
        # Simulated in demo.py (ampi serve --demo): the seeded Marlin printer, never a real serial port, and the
        # OctoPi of the demo search once paired, which reaches nothing. Its building block still decides: switched
        # off, the demo printer goes offline like a real one would, and nothing of the real driver is imported.
        refusal = plugin.refusal()
        if refusal:
            return None, refusal
        from .demo import DemoMarlinPrinter, DemoOctoPrintPrinter

        return (DemoMarlinPrinter if printer_type == "marlin" else DemoOctoPrintPrinter), ""
    try:
        driver_type = plugin.load()        # switched off, blocked or not importable: the text says which
    except plugins.PluginError as exc:
        return None, str(exc)
    if not (isinstance(driver_type, type) and issubclass(driver_type, PrinterDriver)):
        return None, tr("The building block “{name}” does not provide a printer driver.",
                        name=_display_name(plugin))
    return driver_type, ""


def driver_class(cfg: dict) -> type | None:
    """The class create_driver would make the printer's driver of now, or None. A block in its own process gets a new
    class whenever it is found anew or moves between processes, so AMPI compares this too before reusing a driver."""
    return _driver_type(cfg)[0]


def unavailable_reason(cfg: dict) -> str:
    """Why a printer has no driver, or an empty string when it has one. AMPI compares this before reusing a
    driver, so a new reason – a building block found, switched off or broken – reaches the printer."""
    return _driver_type(cfg)[1]


def create_driver(cfg: dict, on_update) -> PrinterDriver:
    """The driver for the type in a printer configuration, asked of the building blocks. This never raises:
    a type with no usable building block gets an UnavailablePrinter that says why, so one unusable entry does
    not hide its printer, let alone the others. A camera address that names a camera on this computer makes that
    the printer's camera (local_camera.attach)."""
    driver_type, reason = _driver_type(cfg)
    if driver_type is not None:
        try:
            driver = driver_type(cfg, on_update)
            from .. import local_camera    # here: the camera module imports the printer package

            local_camera.attach(driver)       # a camera on this computer ("usb:…") as the printer's camera
            return driver
        except Exception as exc:        # a building block that chokes on its own settings may not stop AMPI
            plugin = plugins.REGISTRY.find("printer", str(cfg.get("type") or "moonraker"))
            reason = tr("The building block “{name}” could not be loaded: {error}",
                        name=_display_name(plugin) if plugin else str(cfg.get("type")),
                        error=str(exc) or type(exc).__name__)
    log.warning("%s: %s", cfg.get("name") or cfg.get("type") or "moonraker", reason)
    from .unavailable import UnavailablePrinter
    return UnavailablePrinter(cfg, on_update, reason)


__all__ = ["PrinterDriver", "PrinterError", "NotSupported", "create_driver", "driver_class", "unavailable_reason"]



