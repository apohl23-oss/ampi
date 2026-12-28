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
import secrets as _secrets
import time
from urllib.parse import urlsplit

from aiohttp import ClientError, web

from . import discovery, local_camera, onvif, sysinfo, usb
from .config import MASK, MAX_CAMERA_LOGIN, camera_host, normalize_printer
from .i18n import tr
from .printers import create_driver
from .printers.base import PrinterError
from .printers import octoprint as _octoprint_module
from .printers.probe import check_connection

log = logging.getLogger(__name__)

SETUP_TYPES = ("moonraker", "bambu", "flashforge", "reprap", "octoprint", "prusalink", "marlin")
# OctoPrint pairing stashes, keyed by an opaque token: the granted API key stays server-side here and is
# consumed by add_printer (never sent to the browser). Entries die after 180 s or on any terminal state.
_OCTOPRINT_PAIRING: dict = {}
PAIRING_TTL_S = 180.0
PAIRING_SWEEP_INTERVAL_S = 30.0    # the timer sweep drops expired stashes even if no pairing/setup request follows
BAMBU_SERIES = ("p1", "a1", "a1mini", "x1", "p2", "p3c", "h2", "h2s", "h2c", "h3c")
HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
SERIAL_RE = re.compile(r"^[A-Za-z0-9]{6,32}$")
CODE_RE = re.compile(r"^[A-Za-z0-9]{8}$")
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,120}$")
PLACEHOLDER_URL = "http://localhost:8083/v1"      # the local provider AMPI ships with, before anyone set it up
# What the search finds in the demo (ampi serve --demo): two printers that answer at once, one needs a code
DEMO_FOUND = [
    {"type": "moonraker", "host": "192.168.1.50", "port": 80, "name": "Snapmaker U1", "product": "Snapmaker U1",
     "demo_model": "u1"},
    {"type": "bambu", "host": "192.0.2.51", "serial": "00M00A000000000", "name": "Bambu Lab X1C", "model": "x1",
     "product": "Bambu Lab X1 Carbon", "lan": True, "demo_model": "x1"},
    {"type": "octoprint", "host": "192.0.2.52", "port": 80, "name": "OctoPi", "product": "OctoPrint",
     "demo_model": "octoprint"},
    {"type": "elegoo", "host": "192.0.2.53", "name": "Centauri Carbon", "product": "ELEGOO Centauri Carbon"},
]


# What is plugged in by USB in the demo: a board behind a CH340 that answers as Marlin, and a webcam. Its port is
# not the one of the seeded demo Marlin printer (/dev/ttyUSB0), so the setup can show it being added.
DEMO_USB = {
    "serial": [{"key": "demo0000usb00001", "port": "/dev/ttyUSB1", "vid": "1a86", "pid": "7523", "chip": "CH340",
                "kind": "adapter", "name": "USB Serial", "manufacturer": ""}],
    "cameras": [{"name": "USB Camera", "vid": "", "pid": "", "backend": "v4l2"}],
    "cameras_listed": True}
DEMO_USB_ANSWER = {"ok": True, "baud": 115200, "family": "marlin", "firmware": "Marlin", "version": "2.1.2.5",
                   "machine": "Ender-3 V2", "capabilities": ["AUTOREPORT_TEMP", "EMERGENCY_PARSER", "HOST_ACTION_COMMANDS"]}
# The network cameras (ONVIF) the demo finds, and the two streams each of them offers
DEMO_CAMERAS = [
    {"name": "Print room", "hardware": "Demo IP Camera", "host": "192.0.2.60",
     "xaddr": "http://192.0.2.60/onvif/device_service"},
    {"name": "Workshop", "hardware": "Demo IP Camera", "host": "192.0.2.61",
     "xaddr": "http://192.0.2.61/onvif/device_service"},
]
DEMO_STREAMS = [
    {"token": "main", "name": "MainStream", "encoding": "H264", "width": 2560, "height": 1440, "fps": 25,
     "path": "/stream1"},
    {"token": "sub", "name": "SubStream", "encoding": "H264", "width": 640, "height": 360, "fps": 15,
     "path": "/stream2"},
]


def demo(hub) -> bool:
    printers = hub.config.get("printers") or []
    # The seeded demo Marlin printer counts as a demo printer too (its flag, never a real port)
    return bool(printers) and all(p.get("type") == "demo" or p.get("demo") for p in printers)


def disabled_device_blocks() -> list[dict]:
    """Installed but switched-off printer blocks with the discovery families of their manifests, for a suggestion
    in the search result. Manifests are data only: no block's code is loaded before the user switches it on."""
    from .plugins import REGISTRY

    return REGISTRY.disabled_device_blocks()


async def search(hub) -> dict:
    """The printer search of the setup assistant and of the AI assistant (find_printers): {"printers", "networks",
    "container"}. With only demo printers set up (ampi serve --demo) it finds the demo results instead."""
    printers = hub.config.get("printers") or []
    if demo(hub):
        await asyncio.sleep(1.5)                  # the search takes a moment in real life too
        found = discovery.mark_known(discovery.merge([dict(f) for f in DEMO_FOUND]), printers)
        found = discovery.attach_suggestions(found, disabled_device_blocks())
        return {"printers": found, "networks": [str(ipaddress.IPv4Network("192.168.1.50/24", strict=False))],
                "container": False, "usb": copy.deepcopy(DEMO_USB)}
    result, attached = await asyncio.gather(discovery.discover(printers, container=sysinfo.in_container()),
                                            asyncio.to_thread(usb_scan))
    result = {**result, "printers": discovery.attach_suggestions(result.get("printers") or [],
                                                                 disabled_device_blocks())}
    return {**result, "usb": attached}


def usb_scan() -> dict:
    """The USB devices for the page and the AI, without what holds the USB serial numbers (the number itself and
    the stable Linux names): the page names a port by its key, and of a camera it shows the name."""
    try:
        found = usb.scan()
    except Exception as e:                    # a broken device query costs only the USB list
        log.warning("USB scan failed: %s", e)
        return {"serial": [], "cameras": [], "cameras_listed": False}
    # macOS names many ports after the serial number (/dev/cu.usbserial-…): the page shows them cut off, like the AI;
    # a check names the port by its key, so the full name is not needed here
    found["serial"] = [{**{k: v for k, v in p.items() if k not in ("serial", "device")},
                        "port": usb.public_port(p.get("port") or "")} for p in found["serial"]]
    # of a camera only what the page shows: its device names (devices, ports, Windows' PnP name) can hold serials
    found["cameras"] = [{k: c.get(k, "") for k in ("name", "vid", "pid", "backend")} for c in found["cameras"]]
    return found


def camera_login(data: dict, printers: list[dict], address: str) -> tuple[str, str]:
    """The user name and password for a network camera from what the settings page sends. The form shows a saved
    password masked: that stands for the printer's saved one, but only for the camera it was saved with (same host),
    so an address changed in the form never takes the password to another device."""
    user = str(data.get("user") or "").strip()[:MAX_CAMERA_LOGIN]
    password = str(data.get("password") or "")[:MAX_CAMERA_LOGIN]
    if password == MASK:
        saved = next((p for p in printers if p.get("id") and p.get("id") == data.get("printer")), {})
        host = camera_host(address)
        if not host or host != camera_host(saved.get("camera_url")):
            raise ValueError(tr("Enter the camera's password again: the saved one belongs to another camera address."))
        password = str(saved.get("camera_password") or "")
    return user, password


def demo_streams(xaddr: str) -> dict:
    """What a demo camera offers: its two streams with their addresses, the sub stream chosen."""
    host = urlsplit(xaddr).hostname or "192.0.2.60"
    host = f"[{host}]" if ":" in host else host
    profiles = [{**{k: v for k, v in s.items() if k != "path"}, "address": f"rtsp://{host}:554{s['path']}"}
                for s in DEMO_STREAMS]
    return {"profiles": profiles, "choice": onvif.sub_stream(profiles)}


async def _demo_picture(hub) -> web.Response:
    """The drawn picture of a demo printer, as a camera preview in the demo."""
    driver = next((d for d in hub.drivers.values() if d.state.camera), None)
    if driver is not None:
        shot = await driver.snapshot()
    else:                                   # no demo printer with a camera: a driver of its own, closed again
        driver = create_driver({"id": "demo-camera", "name": "Demo", "type": "demo", "model": "u1"},
                               lambda state: None)
        try:
            shot = await driver.snapshot()
        finally:
            await driver.close()
    if not shot:
        return web.json_response({"error": tr("No camera image available")}, status=404)
    return web.Response(body=shot[0], content_type=shot[1], headers={"Cache-Control": "no-store"})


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


def octoprint_base_path(raw) -> str:
    path = str(raw or "").strip()
    if any(c in path for c in "?#") or "//" in path or any(c.isspace() for c in path):
        return ""
    return "/" + path.strip("/") if path.strip("/") else ""


def octoprint_base(data: dict) -> tuple[str, dict]:
    """(base URL, entry fields) for a pairing start; validates host/port like printer_entry."""
    host = str(data.get("host") or "").strip()
    if not HOST_RE.fullmatch(host):
        raise ValueError(tr("Please enter the address of the printer, e.g. 192.168.1.50."))
    try:
        port = int(data.get("port") or 80)
    except (TypeError, ValueError):
        port = 0
    if not 0 < port < 65536:
        raise ValueError(tr("Invalid port."))
    path = octoprint_base_path(data.get("path"))
    netloc = host if port == 80 else f"{host}:{port}"
    entry = {"type": "octoprint", "host": host, "port": port, "path": path,
             "name": str(data.get("name") or data.get("product") or "").strip()[:60]}
    return f"http://{netloc}{path}", entry


def _purge_pairings() -> None:
    """Drops every expired pairing stash (incl. granted keys) so abandoned pairings cannot accumulate."""
    now = time.monotonic()
    for tok in [t for t, s in _OCTOPRINT_PAIRING.items() if now - s.get("started", float("-inf")) > PAIRING_TTL_S]:
        _OCTOPRINT_PAIRING.pop(tok, None)


def clear_pairings() -> None:
    """Drops every pairing stash, granted keys included (app shutdown)."""
    _OCTOPRINT_PAIRING.clear()


async def pairing_sweep_loop() -> None:
    """Timer sweep: an abandoned granted key dies after its lifetime even when no further
    pairing or setup request ever comes in (the review's no-further-request sequence)."""
    while True:
        await asyncio.sleep(PAIRING_SWEEP_INTERVAL_S)
        _purge_pairings()


def _pair_alive(token: str) -> dict | None:
    _purge_pairings()
    return _OCTOPRINT_PAIRING.get(token)


def _consume_granted_pairing(token: str, data: dict) -> dict:
    """The stashed entry is authoritative for type/host/port/path; a missing, expired or not-yet-granted
    token, an empty key, or any attempted connection-field override is refused (consuming the stash)."""
    stash = _pair_alive(token)
    if stash is None:
        raise ValueError(tr("Pairing expired: please start again."))
    _OCTOPRINT_PAIRING.pop(token, None)          # one-shot, even when the checks below refuse
    entry = dict(stash.get("entry") or {})
    if not str(stash.get("api_key") or ""):
        raise ValueError(tr("Pairing expired: please start again."))
    if "type" in data and str(data.get("type") or "") != str(entry.get("type") or ""):
        raise ValueError(tr("Pairing expired: please start again."))
    if "host" in data and str(data.get("host") or "").strip() != str(entry.get("host") or ""):
        raise ValueError(tr("Pairing expired: please start again."))
    if "port" in data and data.get("port") not in (None, ""):
        try:
            asked_port = int(data.get("port"))
        except (TypeError, ValueError):
            raise ValueError(tr("Pairing expired: please start again.")) from None
        if asked_port != int(entry.get("port") or 80):
            raise ValueError(tr("Pairing expired: please start again."))
    if "path" in data and data.get("path") not in (None, ""):
        if octoprint_base_path(data.get("path")) != str(entry.get("path") or ""):
            raise ValueError(tr("Pairing expired: please start again."))
    merged = {**data, **{k: entry[k] for k in ("type", "host", "port", "path") if k in entry},
              "api_key": stash.get("api_key", "")}
    if "name" not in merged and entry.get("name"):
        merged["name"] = entry["name"]
    return merged


def add_routes(app: web.Application, hub_key) -> None:
    async def check(request: web.Request) -> web.Response:
        hub = _hub(request, hub_key)
        asked = [m for m in request.query.get("models", "").split(",") if re.fullmatch(r"[a-z0-9]{1,12}", m)]
        models = asked + [p.get("model", "") for p in hub.config.get("printers") or [] if p.get("type") == "bambu"]
        urls = [p.get("base_url", "") for p in hub.config.get("ai", "providers") or [] if p.get("kind") == "openai"]
        accounts = await asyncio.to_thread(_signed_in_accounts)
        report = await sysinfo.check(hub.data_dir, models, urls, len(accounts), hub.updater.status,
                                     usb_found=copy.deepcopy(DEMO_USB) if demo(hub) else None)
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
            if _marlin_port_set_up(hub, DEMO_USB["serial"][0]["port"]):
                return web.json_response(SET_UP_ALREADY | {"message": tr("This printer is set up already.")})
            answer = dict(DEMO_USB_ANSWER)
            answer["message"] = usb.answer_text({"name": answer["firmware"], "version": answer["version"],
                                                 "machine": answer["machine"], "family": answer["family"]},
                                                DEMO_USB["serial"][0]["port"])
            return web.json_response(answer)
        ports = await asyncio.to_thread(usb.serial_ports)
        found = next((p for p in ports if key and key in (p.get("key"), p["device"], p["port"])), None)
        if found is not None and _marlin_port_set_up(hub, found["port"], found["device"]):
            # A printer AMPI already drives: opening the port again would reset its board, maybe mid-print
            return web.json_response(SET_UP_ALREADY | {"message": tr("This printer is set up already.")})
        return web.json_response(await asyncio.to_thread(usb.check_port, key, ports))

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
            return await _demo_picture(hub)
        try:
            body = await local_camera.camera(address).capture_one()
        except PrinterError as e:
            return web.json_response({"error": str(e)}, status=404)
        return web.Response(body=body, content_type="image/jpeg", headers={"Cache-Control": "no-store"})

    async def network_cameras(request: web.Request) -> web.Response:
        """The network cameras (ONVIF) in the home network, found by WS-Discovery, for a printer's camera address.
        In Docker the search cannot reach the home network: the page then asks for the camera's IP address."""
        if demo(_hub(request, hub_key)):
            await asyncio.sleep(1.0)
            return web.json_response({"cameras": copy.deepcopy(DEMO_CAMERAS), "container": False})
        if sysinfo.in_container():
            return web.json_response({"cameras": [], "container": True})
        try:
            cams = await onvif.find_cameras()
        except Exception as e:                # a broken network query costs only the list
            log.warning("Network camera search failed: %s", e)
            cams = []
        return web.json_response({"cameras": cams, "container": False})

    async def network_camera_streams(request: web.Request) -> web.Response:
        """The streams of a network camera (one the search found, or an IP address typed in), each with its address,
        read over ONVIF with the sign-in from the form. Only a camera in the home network is asked."""
        hub = _hub(request, hub_key)
        data = await _body(request)
        xaddr = onvif.device_address(str(data.get("address") or ""))
        if not xaddr:
            raise ValueError(tr("Enter the camera's IP address, e.g. 192.168.1.50."))
        if demo(hub):
            await asyncio.sleep(1.0)
            return web.json_response(demo_streams(xaddr))
        if not onvif.in_home_network(xaddr, ""):
            raise ValueError(tr("AMPI only asks cameras in the home network."))
        user, password = camera_login(data, hub.config.get("printers") or [], xaddr)
        try:
            return web.json_response(await onvif.read_streams(xaddr, user, password))
        except onvif.OnvifError as e:
            raise ValueError(str(e)) from None

    async def network_camera_preview(request: web.Request) -> web.Response:
        """One image of a network camera's stream (rtsp:// or rtsps:// in the home network), so the user sees a
        stream before it becomes the camera address."""
        hub = _hub(request, hub_key)
        data = await _body(request)
        address = str(data.get("address") or "").strip()[:local_camera.MAX_ADDRESS]
        if not local_camera.is_stream(address) or not onvif.in_home_network(address, ""):
            raise ValueError(tr("Only the stream of a network camera in the home network (rtsp:// or rtsps://) can "
                                "be shown here."))
        if demo(hub):
            return await _demo_picture(hub)
        user, password = camera_login(data, hub.config.get("printers") or [], address)
        try:
            body = await local_camera.camera(address, user, password).capture_one()
        except PrinterError as e:
            return web.json_response({"error": str(e)}, status=404)
        return web.Response(body=body, content_type="image/jpeg", headers={"Cache-Control": "no-store"})

    async def jobs(request: web.Request) -> web.Response:
        return web.json_response({"jobs": _hub(request, hub_key).setup_jobs.status()})

    async def octoprint_pair_start(request: web.Request) -> web.Response:
        _purge_pairings()
        hub = _hub(request, hub_key)
        data = await _body(request)
        base, entry = octoprint_base(data)
        if demo(hub):
            token = _secrets.token_urlsafe(18)
            _OCTOPRINT_PAIRING[token] = {"base": base, "poll_url": "", "entry": entry, "demo": True,
                                        "started": time.monotonic(), "polls": 0, "api_key": ""}
            return web.json_response({"ok": True, "mode": "appkeys", "auth_dialog": None, "token": token})
        if not await _octoprint_module.probe_appkeys(base):
            return web.json_response({"ok": False, "mode": "manual", "auth_dialog": None, "token": ""})
        try:
            asked = await _octoprint_module.request_appkey(base)
        except (PrinterError, ClientError, asyncio.TimeoutError, ValueError) as e:
            return web.json_response({"ok": False, "mode": "manual", "auth_dialog": None, "token": "",
                                      "message": str(e)})
        token = _secrets.token_urlsafe(18)
        _OCTOPRINT_PAIRING[token] = {"base": base, "poll_url": asked.get("poll_url") or "", "entry": entry,
                                    "started": time.monotonic(), "api_key": ""}
        return web.json_response({"ok": True, "mode": "appkeys",
                                  "auth_dialog": _octoprint_module.same_origin_url(base, asked.get("auth_dialog")),
                                  "token": token})

    async def octoprint_pair_poll(request: web.Request) -> web.Response:
        data = await _body(request)
        token = str(data.get("token") or "")
        stash = _pair_alive(token)
        if stash is None:
            return web.json_response({"state": "expired"})
        if stash.get("demo"):
            stash["polls"] = stash.get("polls", 0) + 1
            if stash["polls"] >= 2:
                stash["api_key"] = "test-key"
                return web.json_response({"state": "granted"})
            return web.json_response({"state": "pending"})
        try:
            state, key = await _octoprint_module.poll_appkey_once(stash["base"], stash["poll_url"])
        except (PrinterError, ClientError, asyncio.TimeoutError, ValueError):
            _OCTOPRINT_PAIRING.pop(token, None)
            return web.json_response({"state": "denied"})
        if state == "granted":
            stash["api_key"] = key or ""      # stays server-side; add_printer consumes it via the token
            return web.json_response({"state": "granted"})
        if state == "denied":
            _OCTOPRINT_PAIRING.pop(token, None)
        return web.json_response({"state": state})

    async def octoprint_pair_cancel(request: web.Request) -> web.Response:
        _purge_pairings()
        _OCTOPRINT_PAIRING.pop(str((await _body(request)).get("token") or ""), None)
        return web.json_response({"ok": True})

    async def add_printer(request: web.Request) -> web.Response:
        """Adds a printer found by the search (or typed in) once it answers: {"ok", "message", "hint", "id"}."""
        hub = _hub(request, hub_key)
        data = await _body(request)
        _purge_pairings()
        pair_token = str(data.get("pairing_token") or "")
        if pair_token:
            data = _consume_granted_pairing(pair_token, data)
        entry = printer_entry(data, demo(hub))
        existing = {p["id"] for p in hub.config.get("printers") or []}
        entry = normalize_printer(entry, existing)
        if any(same_printer(entry, p) for p in hub.config.get("printers") or []):
            # e.g. a setup card in the chat shown again after a reload: the printer is there already
            return web.json_response(SET_UP_ALREADY | {"added": False, "message": tr("This printer is set up already.")})
        if entry.get("type") == "marlin":
            # The USB check already asked the board (M115) and found the port and baud rate; opening the port
            # again here would reset the board a second time, so nothing is probed over a network address.
            result = {"ok": True, "message": tr("{name}: the board answered the USB check as a Marlin printer.",
                                                  name=entry.get("name") or tr("Marlin (USB)")), "hint": ""}
        elif demo(hub) and entry.get("type") in ("octoprint", "prusalink"):
            result = {"ok": True, "message": "", "hint": ""}   # demo: the pairing already answered canned
        else:
            result = await check_connection(entry)
        if not result.get("ok"):
            return web.json_response({**result, "added": False})
        if entry.get("type") == "prusalink" and result.get("serial"):
            entry["serial"] = result["serial"]   # from /api/v1/info: de-duplication like Bambu (Q7)
            if any(same_printer(entry, p) for p in hub.config.get("printers") or []):
                return web.json_response(SET_UP_ALREADY | {"added": False, "message": tr("This printer is set up already.")})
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
    r.add_post("/api/cameras/network/search", network_cameras)
    r.add_post("/api/cameras/network/streams", network_camera_streams)
    r.add_post("/api/cameras/network/preview", network_camera_preview)
    r.add_post("/api/setup/install", install)
    r.add_get("/api/setup/jobs", jobs)
    r.add_post("/api/setup/octoprint/pair-start", octoprint_pair_start)
    r.add_post("/api/setup/octoprint/pair-poll", octoprint_pair_poll)
    r.add_post("/api/setup/octoprint/pair-cancel", octoprint_pair_cancel)
    r.add_post("/api/setup/printer", add_printer)
    r.add_post("/api/setup/ai", choose_ai)
    r.add_post("/api/setup/finish", finish)

    sweep_tasks: list[asyncio.Task] = []

    async def _pairing_sweep_start(app: web.Application) -> None:
        sweep_tasks.append(asyncio.create_task(pairing_sweep_loop()))

    async def _pairing_sweep_stop(app: web.Application) -> None:
        for task in sweep_tasks:
            task.cancel()
        if sweep_tasks:
            await asyncio.gather(*sweep_tasks, return_exceptions=True)
        clear_pairings()

    app.on_startup.append(_pairing_sweep_start)
    app.on_cleanup.append(_pairing_sweep_stop)


def printer_entry(data: dict, demo_mode: bool = False) -> dict:
    """A printer entry from what the setup page sends, checked field by field (it never writes other settings)."""
    kind = str(data.get("type") or "")
    if kind not in SETUP_TYPES:
        raise ValueError(tr("Unknown printer type."))
    if kind == "marlin":
        # A Marlin board behind a USB serial port: the port and baud rate come from the setup USB check
        # (or the settings), never from a network address.
        port = str(data.get("port") or "").strip()
        if not port or len(port) > 120 or any(c in port for c in "\r\n"):
            raise ValueError(tr("Please enter the serial port of the printer, e.g. COM3."))
        try:
            baud = int(data.get("baud") or 115200)
        except (TypeError, ValueError):
            baud = 115200
        name = str(data.get("name") or "").strip()[:60]
        entry = {"type": "marlin", "port": port, "baud": baud if baud in (115200, 250000) else 115200,
                 "name": name or tr("Marlin (USB)"), "enabled": True,
                 "allow_unverified_port": bool(data.get("allow_unverified_port", False)),
                 # The thermal risk is never accepted at setup (ADR 0007): only a user Start/Resume confirmation does.
                 "thermal_risk_accepted": False}
        if demo_mode:       # in the demo every added Marlin printer is the simulated one; no port is opened
            entry["demo"] = True
        return entry
    host = str(data.get("host") or "").strip()
    if not HOST_RE.fullmatch(host):
        raise ValueError(tr("Please enter the address of the printer, e.g. 192.168.1.50."))
    name = str(data.get("name") or "").strip()[:60]
    if demo_mode and data.get("demo_model") in ("u1", "x1"):
        if kind == "bambu" and not CODE_RE.fullmatch(str(data.get("access_code") or "")):
            raise ValueError(tr("The access code has 8 characters."))
        return {"type": "demo", "model": data["demo_model"], "scenario": "idle", "name": name or "Demo", "host": host}
    entry: dict = {"type": kind, "host": host, "name": name, "enabled": True}
    if kind == "octoprint":
        try:
            port = int(data.get("port") or 80)
        except (TypeError, ValueError):
            port = 0
        if not 0 < port < 65536:
            raise ValueError(tr("Invalid port."))
        api_key = str(data.get("api_key") or "")
        if not demo_mode and not api_key:
            raise ValueError(tr("Please enter the API key."))
        entry.update({"port": port, "api_key": api_key, "path": octoprint_base_path(data.get("path"))})
        if demo_mode and data.get("demo_model") == "octoprint":
            # The OctoPi of the demo search becomes the simulated one: a real OctoPrint entry would end the demo
            # (demo() needs every printer simulated), and the next search would reach the real network.
            entry["demo"] = True
    if kind == "prusalink":
        try:
            port = int(data.get("port") or 80)
        except (TypeError, ValueError):
            port = 0
        if not 0 < port < 65536:
            raise ValueError(tr("Invalid port."))
        password = str(data.get("password") or "")
        if not demo_mode and not password:
            raise ValueError(tr("Please enter the password shown on the printer."))
        entry.update({"port": port, "password": password,
                      "username": (str(data.get("username") or "").strip() or "maker")[:64]})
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
        entry["name"] = str(data.get("product") or "").strip()[:60] or (tr("OctoPrint printer") if kind == "octoprint" else tr("PrusaLink printer") if kind == "prusalink" else tr("Printer"))
    return entry


# The answer for a printer that is set up already: the setup shows it as set up instead of offering to add it
SET_UP_ALREADY = {"ok": False, "exists": True}


def _marlin_port_set_up(hub, *ports: str) -> bool:
    """Whether a Marlin printer is set up on one of these names of a serial port."""
    names = {p for p in ports if p}
    return any(p.get("type") == "marlin" and p.get("port") in names for p in hub.config.get("printers") or [])


def same_printer(a: dict, b: dict) -> bool:
    """The same device: the same serial number, or the same type, address and port (one Klipper host may run
    several printers on different ports). Two different serial numbers are two printers, even on one address (the
    router gave the old address of one to the other)."""
    if a.get("serial") and b.get("serial"):
        return a["serial"] == b["serial"]
    if a.get("type") == "marlin" and b.get("type") == "marlin":
        return bool(a.get("port")) and a.get("port") == b.get("port")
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
