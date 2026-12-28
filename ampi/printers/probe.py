"""Connection test for a printer entry in the settings (the "Test connection" button).

It starts a separate driver with the values as entered, waits until the printer answers or the driver says why not,
and stops it again; the drivers AMPI runs stay untouched. When the test fails, plain TCP connects to the ports that
only one printer family opens tell whether the address belongs to a different kind of printer – a common mistake is
a FlashForge entered as a Klipper printer.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno

import aiohttp

from ..i18n import N_, tr, tr_marked
from ..model import status_label
from . import create_driver
from .base import PrinterError

TIMEOUT_S = 15.0
PORT_TIMEOUT_S = 2.0
# Ports only one family listens on: MQTT over TLS (Bambu), the LAN API (FlashForge), Moonraker itself
FAMILIES = (("bambu", 8883, N_("Bambu Lab (LAN)")),
            ("flashforge", 8898, N_("FlashForge Creator 5 (LAN)")),
            ("moonraker", 7125, N_("Klipper / Moonraker")))
REFUSED = {errno.ECONNREFUSED, 10061}            # 10061: WSAECONNREFUSED on Windows


def explain(exc: BaseException, host: str) -> str:
    """A failed connection in words; the technical text stays in brackets for a report."""
    if isinstance(exc, PrinterError):
        return str(exc)
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, aiohttp.ServerTimeoutError)):
        return tr("No answer from {host}. Is the address right and the printer switched on?", host=host)
    if isinstance(exc, aiohttp.ClientResponseError):
        return tr("The printer answered with HTTP {status}.", status=exc.status)
    if isinstance(exc, OSError):
        cause = getattr(exc, "os_error", None) or exc
        if isinstance(cause, ConnectionRefusedError) or getattr(cause, "errno", None) in REFUSED:
            return tr("{host} is reachable but refuses the connection. Check the printer type and the port.",
                      host=host)
        return tr("{host} cannot be reached ({error}).", host=host, error=getattr(cause, "strerror", None) or cause)
    return tr("Connection failed ({error}).", error=f"{type(exc).__name__}: {exc}")


async def port_open(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), PORT_TIMEOUT_S)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    return True


async def family_hint(cfg: dict) -> str:
    """After a failed test: which kind of printer the address looks like, if it is not the type that was chosen."""
    host, kind = cfg.get("host") or "", cfg.get("type")
    if not host or kind == "demo":
        return ""
    found = await asyncio.gather(*(port_open(host, port) for _, port, _ in FAMILIES))
    answering = [family for family, ok in zip(FAMILIES, found) if ok]
    for family, port, _ in answering:
        if family == kind:                     # the chosen type fits the address
            if kind == "moonraker" and int(cfg.get("port") or 80) != port:
                return tr("Moonraker answers directly on port {port}: enter {port} as the port.", port=port)
            return ""
    if answering:
        return tr("This address answers like a printer of the type “{type}”: choose that type.",
                  type=tr_marked(answering[0][2]))
    return ""


async def check_connection(cfg: dict, timeout: float = TIMEOUT_S) -> dict:
    """Connects once with a normalized printer entry: {"ok", "message", "hint"}."""
    if cfg.get("type") == "marlin" and not cfg.get("demo"):
        # Never probed: opening the port would reset the board, and only an explicit Connect may do that (ADR 0007)
        return {"ok": False, "message": tr("A Marlin printer over USB is not probed here. Save it, then press "
                                             "Connect on its card or in Control."), "hint": ""}
    driver = create_driver(cfg, lambda state: None)
    if driver.kind == "unavailable":     # building block off, missing or broken: no connection, no port guessing
        return {"ok": False, "message": driver.reason, "hint": ""}
    task = asyncio.create_task(driver.run(), name=f"connection-test-{cfg.get('id', '')}")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    reason, told = "", False
    try:
        while not driver.state.online:
            if driver.state.message:           # the driver says why: fields missing, login refused, LAN mode off
                reason, told = driver.state.message, True
                break
            if task.done():
                exc = None if task.cancelled() else task.exception()
                reason = explain(exc, cfg.get("host", "")) if exc else tr("The printer closed the connection.")
                break
            if loop.time() > deadline:
                # Bambu: signed in (the access code is right), but no report arrives for this serial number
                reason = (tr("Signed in, but the printer sends no data. Check the serial number.")
                          if getattr(driver, "_connected", False) else
                          tr("No answer from {host} within {seconds} s. Is the address right and the printer "
                             "switched on?", host=cfg.get("host", ""), seconds=round(timeout)))
                break
            await asyncio.sleep(0.2)
        # Taken before stopping: closing reports the printer offline (Bambu's disconnect callback does)
        online, status, note = driver.state.online, driver.state.status, driver.state.message
        serial = str(getattr(driver, "serial", "") or "")   # e.g. PrusaLink's /api/v1/info serial, for the caller to store
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await driver.close()
    if online:
        message = tr("Connection works: {name} reports “{status}”.", name=driver.state.name,
                     status=status_label(status))
        result = {"ok": True, "message": " ".join(filter(None, (message, note))), "hint": ""}
        if serial:
            result["serial"] = serial
        return result
    # A reason from the driver means the right kind of printer answered (or fields are missing); only RepRapFirmware
    # says "nothing found here" that way, which may just as well be the wrong type
    guess = not told or cfg.get("type") == "reprap"
    return {"ok": False, "message": reason, "hint": await family_hint(cfg) if guess else ""}
