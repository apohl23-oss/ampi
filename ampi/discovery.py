"""Finds printers in the home network for the setup assistant.

Bambu Lab printers announce themselves every few seconds with an SSDP-like message to UDP ports 2021 (broadcast)
and 1990 (multicast group 239.255.255.250); the message carries the address, the serial number, the model code and
whether LAN mode is on. AMPI listens for a few seconds and also sends one search request, which some firmware answers.

Klipper printers (Moonraker) do not announce themselves by default, so AMPI asks every address of its own /24
network once: a TCP connect on the web port 80 and on Moonraker's port 7125, then GET /server/info on the open ones.
Only an answer that looks like Moonraker counts. FlashForge and Duet printers are entered by hand.

Nothing found here is stored; the page shows it and adds a printer only when the user asks for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import select
import socket
import struct
import time

import aiohttp

log = logging.getLogger(__name__)

BAMBU_PORTS = (2021, 1990)
SSDP_GROUP = "239.255.255.250"
SEARCH = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1990\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
          "ST: urn:bambulab-com:device:3dprinter:1\r\n\r\n").encode()
LISTEN_S = 6.0
# DevModel.bambu.com → (model series of AMPI's Bambu driver, product name); the codes are the model_id values of
# Bambu Studio's printer profiles. "" = a series AMPI does not know yet: the user picks one.
BAMBU_MODELS = {
    "BL-P001": ("x1", "X1 Carbon"), "BL-P002": ("x1", "X1"), "C13": ("x1", "X1E"),
    "C11": ("p1", "P1P"), "C12": ("p1", "P1S"), "N1": ("a1mini", "A1 mini"), "N2S": ("a1", "A1"),
    "N7": ("p2", "P2S"), "O1D": ("h2", "H2D"), "O1E": ("h2", "H2D Pro"), "O1S": ("h2s", "H2S"),
    "O1C2": ("h2c", "H2C"), "N10": ("h3c", "H3C"), "N11": ("p3c", "P3C"), "N6": ("", "X2D"), "N9": ("", "A2L"),
}
MOONRAKER_PORTS = (80, 7125)
CONNECT_S = 0.7
HTTP_S = 2.5
PARALLEL = 96
MAX_NETWORKS = 2


def bambu_model(code: str, name: str = "") -> tuple[str, str]:
    """(series, product) for a model code. Older firmware sends a text like "3DPrinter-X1-Carbon"."""
    if code in BAMBU_MODELS:
        return BAMBU_MODELS[code]
    text = f"{code} {name}".lower().replace("-", " ")
    for needle, series, product in (("x1 carbon", "x1", "X1 Carbon"), ("x1", "x1", "X1"), ("p1s", "p1", "P1S"),
                                    ("p1p", "p1", "P1P"), ("a1 mini", "a1mini", "A1 mini"), ("a1", "a1", "A1")):
        if needle in text:
            return series, product
    return "", code


def parse_bambu(text: str, sender: str) -> dict | None:
    """One announcement (or search answer) as a found printer, None when it is not from a Bambu printer."""
    lines = text.replace("\r\n", "\n").split("\n")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if sep:
            headers[key.strip().lower()] = value.strip()
    kind = headers.get("nt", "") or headers.get("st", "")
    if "bambulab" not in kind.lower():
        return None
    serial = headers.get("usn", "").strip()
    if serial.lower().startswith("uuid:"):
        serial = serial[5:]
    host = ""
    for candidate in (headers.get("location", "").strip(), sender):
        with contextlib.suppress(ValueError):
            host = str(ipaddress.IPv4Address(candidate))
            break
    if not host:
        return None
    series, product = bambu_model(headers.get("devmodel.bambu.com", ""), headers.get("devname.bambu.com", ""))
    return {"type": "bambu", "host": host, "serial": serial,
            "name": headers.get("devname.bambu.com", "") or f"Bambu Lab {product}".strip(),
            "model": series, "product": f"Bambu Lab {product}".strip(),
            "lan": headers.get("devconnect.bambu.com", "").lower() == "lan"}


def _listen_bambu(seconds: float) -> list[tuple[str, str]]:
    """Blocking: collects announcements for `seconds`. Returns (text, sender address) pairs."""
    socks: list[socket.socket] = []
    for port in BAMBU_PORTS:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", port))
            if port == 1990:
                with contextlib.suppress(OSError):
                    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                 struct.pack("4s4s", socket.inet_aton(SSDP_GROUP), socket.inet_aton("0.0.0.0")))
            socks.append(s)
        except OSError as exc:           # the port is taken (e.g. by Bambu Studio without address sharing)
            log.debug("Cannot listen on UDP %s: %s", port, exc)
            s.close()
    search = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    search.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    for target in ((SSDP_GROUP, 1990), ("255.255.255.255", 2021)):
        with contextlib.suppress(OSError):
            search.sendto(SEARCH, target)
    socks.append(search)
    found: list[tuple[str, str]] = []
    end = time.monotonic() + seconds
    try:
        while (left := end - time.monotonic()) > 0:
            ready, _, _ = select.select(socks, [], [], min(left, 0.5))
            for s in ready:
                with contextlib.suppress(OSError):
                    data, addr = s.recvfrom(4096)
                    found.append((data.decode("utf-8", "replace"), addr[0]))
    finally:
        for s in socks:
            s.close()
    return found


async def find_bambu(seconds: float = LISTEN_S) -> list[dict]:
    messages = await asyncio.to_thread(_listen_bambu, seconds)
    printers: dict[str, dict] = {}
    for text, sender in messages:
        found = parse_bambu(text, sender)
        if found:
            printers[found["serial"] or found["host"]] = found
    return list(printers.values())


def local_networks() -> list[ipaddress.IPv4Network]:
    """The private /24 networks of this computer, the one of the default route first."""
    addresses: list[str] = []
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))          # no packet is sent: this only picks the outgoing interface
        addresses.append(probe.getsockname()[0])
    except OSError:
        pass
    finally:
        probe.close()
    with contextlib.suppress(OSError):
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addresses.append(str(info[4][0]))
    nets: list[ipaddress.IPv4Network] = []
    for address in addresses:
        with contextlib.suppress(ValueError):
            ip = ipaddress.IPv4Address(address)
            if not ip.is_private or ip.is_loopback or ip.is_link_local:
                continue
            net = ipaddress.IPv4Network(f"{ip}/24", strict=False)
            if net not in nets and not container_bridge(net):
                nets.append(net)
    return nets[:MAX_NETWORKS]


def container_bridge(net: ipaddress.IPv4Network) -> bool:
    """172.16/12 holds the bridge networks of Docker, Podman and WSL, hardly ever a home network."""
    first, second = net.network_address.packed[:2]
    return first == 172 and 16 <= second <= 31


async def _open(host: str, port: int, gate: asyncio.Semaphore) -> bool:
    async with gate:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), CONNECT_S)
        except (OSError, asyncio.TimeoutError):
            return False
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        return True


async def moonraker_info(session: aiohttp.ClientSession, host: str, port: int) -> dict | None:
    """The printer behind host:port when Moonraker answers there."""
    base = f"http://{host}" + ("" if port == 80 else f":{port}")
    try:
        async with session.get(f"{base}/server/info") as resp:
            if resp.status != 200:
                return None
            info = (await resp.json(content_type=None)).get("result") or {}
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError, AttributeError):
        return None
    if not isinstance(info, dict) or not ("klippy_state" in info or "moonraker_version" in info):
        return None
    name = ""
    with contextlib.suppress(aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError, AttributeError):
        async with session.get(f"{base}/printer/info") as resp:
            if resp.status == 200:
                name = str(((await resp.json(content_type=None)).get("result") or {}).get("hostname") or "")
    return {"type": "moonraker", "host": host, "port": port, "name": name or f"Klipper ({host})",
            "product": "Klipper / Moonraker", "state": str(info.get("klippy_state") or "")}


async def find_moonraker(networks: list[ipaddress.IPv4Network] | None = None,
                         skip: set[str] | None = None) -> list[dict]:
    nets = local_networks() if networks is None else networks
    own = set()
    with contextlib.suppress(OSError):
        own = {str(i[4][0]) for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    hosts = [str(ip) for net in nets for ip in net.hosts() if str(ip) not in own and str(ip) not in (skip or set())]
    gate = asyncio.Semaphore(PARALLEL)
    pairs = [(host, port) for host in hosts for port in MOONRAKER_PORTS]
    opened = await asyncio.gather(*(_open(host, port, gate) for host, port in pairs))
    candidates = [pair for pair, ok in zip(pairs, opened) if ok]
    found: dict[str, dict] = {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=HTTP_S)) as session:
        answers = await asyncio.gather(*(moonraker_info(session, host, port) for host, port in candidates))
    for answer in answers:
        if answer and answer["host"] not in found:     # port 80 comes first: the port AMPI uses by default
            found[answer["host"]] = answer
    return list(found.values())


def mark_known(found: list[dict], printers: list[dict]) -> list[dict]:
    """Marks the printers already set up (same address, or same serial number for Bambu)."""
    hosts = {p.get("host") for p in printers if p.get("host")}
    serials = {p.get("serial") for p in printers if p.get("serial")}
    for f in found:
        match = next((p for p in printers if (f.get("serial") and p.get("serial") == f.get("serial"))
                      or (f.get("host") and p.get("host") == f.get("host"))), None)
        f["known"] = bool(match) or f.get("host") in hosts or bool(f.get("serial") and f["serial"] in serials)
        f["known_name"] = match.get("name", "") if match else ""
    return found


async def discover(printers: list[dict], container: bool = False) -> dict:
    """Everything found in the network: {"printers": [...], "networks": [...], "container": bool}. A printer type
    whose building block is switched off, missing or broken is not searched for."""
    from .printers import unavailable_reason      # here: the printer package is not needed for anything else

    async def nothing() -> list[dict]:
        return []

    nets = [] if container else local_networks()
    bambu, moonraker = await asyncio.gather(
        nothing() if unavailable_reason({"type": "bambu"}) else find_bambu(),
        nothing() if unavailable_reason({"type": "moonraker"}) else find_moonraker(nets))
    found = mark_known([*moonraker, *bambu], printers)
    return {"printers": found, "networks": [str(n) for n in nets], "container": container}
