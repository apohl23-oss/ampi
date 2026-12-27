"""The routes of the setup assistant: system check, printer search, installing helpers, adding a found printer,
choosing the AI and finishing. web.create_app adds them; all of them need full access (a monitoring token only
watches), and none is offered to the AI or an MCP client.
"""

from __future__ import annotations

import asyncio
import copy
import ipaddress
import logging
import re

from aiohttp import web

from . import discovery, local_camera, sysinfo, usb
from .config import normalize_printer
from .i18n import tr
from .printers import create_driver
from .printers.base import PrinterError
from .printers.probe import check_connection

log = logging.getLogger(__name__)

SETUP_TYPES = ("moonraker", "bambu", "flashforge", "reprap")
BAMBU_SERIES = ("p1", "a1", "a1mini", "x1", "p2", "p3c", "h2", "h2s", "h2c", "h3c")
HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
SERIAL_RE = re.compile(r"^[A-Za-z0-9]{6,32}$")
CODE_RE = re.compile(r"^[A-Za-z0-9]{8}$")
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,120}$")
PLACEHOLDER_URL = "http://localhost:8083/v1"      # the local provider AMPI ships with, before anyone set it up
# What the search finds in the demo (ampi serve --demo): two printers that answer at once, one needs a code
DEMO_FOUND = [
    {"type": "moonraker", "host": "192.168.1.50", "port": 80, "name": "Snapmaker U1", "product": "Klipper / Moonraker",
     "demo_model": "u1"},
    {"type": "bambu", "host": "192.0.2.51", "serial": "00M00A000000000", "name": "Bambu Lab X1C", "model": "x1",
     "product": "Bambu Lab X1 Carbon", "lan": True, "demo_model": "x1"},
    # found but without a driver yet: the page lists them apart, without a button
    {"type": "octoprint", "host": "192.0.2.52", "port": 80, "name": "OctoPi", "product": "OctoPrint"},
    {"type": "elegoo", "host": "192.0.2.53", "name": "Centauri Carbon", "product": "ELEGOO Centauri Carbon"},
]


# What is plugged in by USB in the demo: a board behind a CH340 that answers as Marlin, and a webcam
DEMO_USB = {
    "serial": [{"key": "demo0000usb00001", "port": "/dev/ttyUSB0", "vid": "1a86", "pid": "7523", "chip": "CH340",
                "kind": "adapter", "name": "USB Serial", "manufacturer": ""}],
    "cameras": [{"name": "USB Camera", "vid": "", "pid": "", "backend": "v4l2"}],
    "cameras_listed": True}
DEMO_USB_ANSWER = {"ok": True, "baud": 115200, "family": "marlin", "firmware": "Marlin", "version": "2.1.2.5",
                   "machine": "Ender-3 V2", "capabilities": ["AUTOREPORT_TEMP", "EMERGENCY_PARSER", "HOST_ACTION_COMMANDS"]}


def demo(hub) -> bool:
    printers = hub.config.get("printers") or []
    return bool(printers) and all(p.get("type") == "demo" for p in printers)


async def search(hub) -> dict:
    """The printer search of the setup assistant and of the AI assistant (find_printers): {"printers", "networks",
    "container"}. With only demo printers set up (ampi serve --demo) it finds the demo results instead."""
    printers = hub.config.get("printers") or []
    if demo(hub):
        await asyncio.sleep(1.5)                  # the search takes a moment in real life too
        found = discovery.mark_known(discovery.merge([dict(f) for f in DEMO_FOUND]), printers)
        return {"printers": found, "networks": [str(ipaddress.IPv4Network("192.168.1.50/24", strict=False))],
                "container": False, "usb": copy.deepcopy(DEMO_USB)}
    result, attached = await asyncio.gather(discovery.discover(printers, container=sysinfo.in_container()),
                                            asyncio.to_thread(usb_scan))
    return {**result, "usb": attached}


def usb_scan() -> dict:
    """The USB devices for the page and the AI, without what holds the USB serial numbers (the number itself and
    the stable Linux names): the page names a port by its key, and of a camera it shows the name."""
    try:
        found = usb.scan()
    except Exception as e:                    # a broken device query costs only the USB list
        log.warning("USB scan failed: %s", e)
        return {"serial": [], "cameras": [], "cameras_listed": False}
    found["serial"] = [{k: v for k, v in p.items() if k not in ("serial", "device")} for p in found["serial"]]
    # of a camera only what the page shows: its device names (devices, ports, Windows' PnP name) can hold serials
    found["cameras"] = [{k: c.get(k, "") for k in ("name", "vid", "pid", "backend")} for c in found["cameras"]]
    return found


def _signed_in_accounts() -> list[dict]:
    from . import openai_oauth

    try:
        return [p for p in openai_oauth.manager().profiles() if p.get("signed_in") and p.get("plan_usage")]
    except Exception:            # no sign-in folder, a damaged file: no account to offer, the rest still works
        return []


async def _body(request: web.Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _hub(request: web.Request, key):
    return request.app[key]


def add_routes(app: web.Application, hub_key) -> None:
    async def check(request: web.Request) -> web.Response:
        hub = _hub(request, hub_key)
        asked = [m for m in request.query.get("models", "").split(",") if re.fullmatch(r"[a-z0-9]{1,12}", m)]
        models = asked + [p.get("model", "") for p in hub.config.get("printers") or [] if p.get("type") == "bambu"]
        urls = [p.get("base_url", "") for p in hub.config.get("ai", "providers") or [] if p.get("kind") == "openai"]
        accounts = await asyncio.to_thread(_signed_in_accounts)
        report = await sysinfo.check(hub.data_dir, models, urls, len(accounts), hub.updater.status)
        report["jobs"] = hub.setup_jobs.status()
        report["setup"] = hub.config.get("setup")
        report["accounts"] = [{"id": a["id"], "email": a.get("email") or ""} for a in accounts]
        report["printers"] = len(hub.config.get("printers") or [])
        report["demo"] = demo(hub)
        return web.json_response(report)

    async def discover(request: web.Request) -> web.Response:
        return web.json_response(await search(_hub(request, hub_key)))

    async def install(request: web.Request) -> web.Response:
        data = await _body(request)
        job = _hub(request, hub_key).setup_jobs.start(str(data.get("what") or ""), str(data.get("model") or ""))
        return web.json_response({"job": job})

    async def usb_check(request: web.Request) -> web.Response:
        """Asks the board behind a USB serial port for its firmware (M115), only when the user presses "Check":
        opening the port restarts many boards."""
        hub = _hub(request, hub_key)
        key = str((await _body(request)).get("key") or "")[:64]
        if demo(hub):
            await asyncio.sleep(2.0)
            if key not in [p["key"] for p in DEMO_USB["serial"]]:
                return web.json_response({"ok": False, "message": tr("This device is not connected (any more). "
                                                                     "Search once more.")})
            answer = dict(DEMO_USB_ANSWER)
            answer["message"] = usb.answer_text({"name": answer["firmware"], "version": answer["version"],
                                                 "machine": answer["machine"], "family": answer["family"]},
                                                DEMO_USB["serial"][0]["port"])
            return web.json_response(answer)
        return web.json_response(await asyncio.to_thread(usb.check_port, key))

    async def local_cameras(request: web.Request) -> web.Response:
        """The cameras on the computer AMPI runs on, for the camera address in a printer's settings."""
        if demo(_hub(request, hub_key)):
            cams = DEMO_USB["cameras"]
            return web.json_response({"cameras": [{"name": c["name"], "address": local_camera.address_for(c, cams),
                                                   "backend": c["backend"], "vid": c["vid"], "pid": c["pid"]}
                                                  for c in cams], "listed": True, "note": ""})
        try:
            return web.json_response(await asyncio.to_thread(local_camera.listing))
        except Exception as e:                # a broken device query costs only the list
            log.warning("Camera list failed: %s", e)
            return web.json_response({"cameras": [], "listed": False, "note": ""})

    async def local_camera_preview(request: web.Request) -> web.Response:
        """One image of a camera on this computer, so the user sees which one an address names. Only such a camera:
        an address in the network is never fetched from here."""
        hub = _hub(request, hub_key)
        address = str((await _body(request)).get("address") or "")[:local_camera.MAX_ADDRESS]
        if not local_camera.is_local(address):
            return web.json_response({"error": tr("Only a camera on the computer AMPI runs on can be shown here.")},
                                     status=400)
        if demo(hub):                         # the drawn picture of a demo printer
            driver = next((d for d in hub.drivers.values() if d.state.camera), None) or create_driver(
                {"id": "demo-camera", "name": "Demo", "type": "demo", "model": "u1"}, lambda state: None)
            shot = await driver.snapshot()
            if not shot:
                return web.json_response({"error": tr("No camera image available")}, status=404)
            return web.Response(body=shot[0], content_type=shot[1], headers={"Cache-Control": "no-store"})
        try:
            body = await local_camera.camera(address).capture_one()
        except PrinterError as e:
            return web.json_response({"error": str(e)}, status=404)
        return web.Response(body=body, content_type="image/jpeg", headers={"Cache-Control": "no-store"})

    async def jobs(request: web.Request) -> web.Response:
        return web.json_response({"jobs": _hub(request, hub_key).setup_jobs.status()})

    async def add_printer(request: web.Request) -> web.Response:
        """Adds a printer found by the search (or typed in) once it answers: {"ok", "message", "hint", "id"}."""
        hub = _hub(request, hub_key)
        data = await _body(request)
        entry = printer_entry(data, demo(hub))
        existing = {p["id"] for p in hub.config.get("printers") or []}
        entry = normalize_printer(entry, existing)
        if any(same_printer(entry, p) for p in hub.config.get("printers") or []):
            # e.g. a setup card in the chat shown again after a reload: the printer is there already
            return web.json_response({"ok": False, "added": False, "message": tr("This printer is set up already.")})
        result = await check_connection(entry)
        if not result.get("ok"):
            return web.json_response({**result, "added": False})
        hub.config.update({"printers": [*hub.config.data["printers"], entry]})
        await hub.reload_printers()
        await hub.broadcast({"type": "client", "client": hub.client_config()})
        return web.json_response({**result, "added": True, "id": entry["id"]})

    async def choose_ai(request: web.Request) -> web.Response:
        hub = _hub(request, hub_key)
        data = await _body(request)
        accounts = await asyncio.to_thread(_signed_in_accounts)
        ai = ai_settings(hub.config.data["ai"], data, {a["id"] for a in accounts})
        hub.config.update({"ai": ai})
        hub.assistant.reset()
        await hub.broadcast({"type": "client", "client": hub.client_config()})
        await hub.probe_ai()
        return web.json_response({"ok": True, "ai_ready": hub.assistant.ready, "choice": data.get("choice")})

    async def finish(request: web.Request) -> web.Response:
        hub = _hub(request, hub_key)
        data = await _body(request)
        hub.config.update({"setup": {"done": True, "skipped": data.get("skipped") is True}})
        await hub.broadcast({"type": "client", "client": hub.client_config()})
        return web.json_response(hub.config.get("setup"))

    r = app.router
    r.add_get("/api/setup/check", check)
    r.add_post("/api/setup/discover", discover)
    r.add_post("/api/setup/usb-check", usb_check)
    r.add_get("/api/cameras/local", local_cameras)
    r.add_post("/api/cameras/local/preview", local_camera_preview)
    r.add_post("/api/setup/install", install)
    r.add_get("/api/setup/jobs", jobs)
    r.add_post("/api/setup/printer", add_printer)
    r.add_post("/api/setup/ai", choose_ai)
    r.add_post("/api/setup/finish", finish)


def printer_entry(data: dict, demo_mode: bool = False) -> dict:
    """A printer entry from what the setup page sends, checked field by field (it never writes other settings)."""
    kind = str(data.get("type") or "")
    if kind not in SETUP_TYPES:
        raise ValueError(tr("Unknown printer type."))
    host = str(data.get("host") or "").strip()
    if not HOST_RE.fullmatch(host):
        raise ValueError(tr("Please enter the address of the printer, e.g. 192.168.1.50."))
    name = str(data.get("name") or "").strip()[:60]
    if demo_mode and data.get("demo_model") in ("u1", "x1"):
        if kind == "bambu" and not CODE_RE.fullmatch(str(data.get("access_code") or "")):
            raise ValueError(tr("The access code has 8 characters."))
        return {"type": "demo", "model": data["demo_model"], "scenario": "idle", "name": name or "Demo", "host": host}
    entry: dict = {"type": kind, "host": host, "name": name, "enabled": True}
    if kind in ("moonraker", "reprap"):
        try:
            port = int(data.get("port") or 80)
        except (TypeError, ValueError):
            port = 0
        if not 0 < port < 65536:
            raise ValueError(tr("Invalid port."))
        entry["port"] = port
    if kind == "reprap":
        entry["password"] = str(data.get("password") or "")[:64]
    if kind in ("bambu", "flashforge"):
        serial = str(data.get("serial") or "").strip()
        code = str(data.get("access_code") or "").strip()
        if not SERIAL_RE.fullmatch(serial):
            raise ValueError(tr("Please enter the serial number of the printer."))
        if not CODE_RE.fullmatch(code):
            raise ValueError(tr("The access code has 8 characters."))
        entry.update({"serial": serial, "access_code": code})
    if kind == "bambu":
        model = str(data.get("model") or "")
        if model not in BAMBU_SERIES:
            raise ValueError(tr("Please choose the model of the printer."))
        entry["model"] = model
    if not entry["name"]:
        entry["name"] = str(data.get("product") or "").strip()[:60] or tr("Printer")
    return entry


def same_printer(a: dict, b: dict) -> bool:
    """The same device: the same serial number, or the same type, address and port (one Klipper host may run
    several printers on different ports). Two different serial numbers are two printers, even on one address (the
    router gave the old address of one to the other)."""
    if a.get("serial") and b.get("serial"):
        return a["serial"] == b["serial"]
    return bool(a.get("host")) and (a.get("type"), a.get("host"), a.get("port")) == (b.get("type"), b.get("host"),
                                                                                    b.get("port"))


def _placeholder(p: dict) -> bool:
    """The local provider AMPI ships with, still untouched: it points nowhere and only produces errors."""
    return p.get("kind") == "openai" and not p.get("model") and (p.get("base_url") or "") == PLACEHOLDER_URL


def ai_settings(current: dict, data: dict, accounts: set[str]) -> dict:
    """The AI section after the choice in the setup assistant. choice: chatgpt (a signed-in account), local (a server
    on this computer and a model) or later (the AI switched off). The chosen provider goes first in the chain."""
    choice = data.get("choice")
    ai = copy.deepcopy(current)
    providers = [p for p in ai.get("providers") or [] if not _placeholder(p)]
    if choice == "later":
        ai["enabled"] = False
        ai["providers"] = providers
        return ai
    if choice == "chatgpt":
        profile = str(data.get("profile") or "")
        if profile not in accounts:
            raise ValueError(tr("Sign in with ChatGPT first."))
        chosen = next((p for p in providers if p.get("kind") == "chatgpt_plan" and p.get("profile") == profile), None)
        chosen = chosen or {"kind": "chatgpt_plan", "name": "ChatGPT", "profile": profile, "model": ""}
    elif choice == "local":
        base = str(data.get("base_url") or "").strip().rstrip("/")
        model = str(data.get("model") or "").strip()
        host = (base.split("//", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0]).strip("[]")
        local = host == "localhost"
        try:
            local = local or ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass
        if not base.startswith("http://") or not local:
            raise ValueError(tr("The local AI must run on this computer."))
        if not MODEL_ID_RE.fullmatch(model):
            raise ValueError(tr("Please choose a model."))
        chosen = next((p for p in providers if p.get("kind") == "openai" and p.get("base_url", "").rstrip("/") == base),
                      None)
        chosen = dict(chosen or {"kind": "openai", "name": tr("Local model"), "base_url": base, "api_key": ""})
        chosen["model"] = model
    else:
        raise ValueError(tr("Unknown choice."))
    chosen = {**chosen, "enabled": True}
    rest = [p for p in providers if p.get("id") is None or p.get("id") != chosen.get("id")]
    ai["providers"] = [chosen, *rest]
    ai["enabled"] = True
    return ai
