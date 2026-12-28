"""Finds printers in the home network for the setup assistant. Everything here only listens and asks; nothing is
sent that changes a printer.

Bambu Lab printers announce themselves every few seconds with an SSDP-like message to UDP ports 2021 (broadcast)
and 1990 (multicast group 239.255.255.250); the message carries the address, the serial number, the model code and
whether LAN mode is on. AMPI listens for a few seconds and also sends one search request, which some firmware answers.

Klipper printers (Moonraker) do not announce themselves by default, so AMPI asks every address of its own /24
network once: a TCP connect on the web port 80 and on Moonraker's port 7125, then GET /server/info on the open ones.
Only an answer that looks like Moonraker counts.

One multicast DNS query (ampi/mdns.py) asks for Moonraker (when its [zeroconf] section is on, also beyond the own
/24), OctoPrint, PrusaLink, plain web servers (_http._tcp: a Duet board answers rr_connect) and the list of service
types (Creality's K1/K2 announce a type of their own per printer).

Three vendors answer a broadcast with their own discovery string, all from public protocol descriptions:
FlashForge (an empty datagram to 225.0.0.9:19000 or port 48899, a binary answer with name, model and serial number),
Elegoo's SDCP printers ("M99999" to port 3000, JSON) and Snapmaker 2.0/J1/Artisan ("discover" to port 20054).

Printers AMPI has no driver for (Creality, Elegoo, Snapmaker 2) are listed as "not supported
yet" so the user sees they were found. OctoPrint and PrusaLink have drivers; an _octoprint._tcp hit is provisionally
supported and the setup pairing/check_connection flow is the real verification (SPEC 10.3). Names and texts come from the network and are cleaned before anyone sees them;
the address is always the one the answer came from, never one the answer claims. Nothing found here is stored; the
page shows it and adds a printer only when the user asks for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import re
import select
import socket
import struct
import time
import unicodedata

import aiohttp

from . import mdns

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

SUPPORTED = ("bambu", "moonraker", "flashforge", "reprap", "octoprint", "prusalink")  # the types AMPI has a driver for
# The order in which two answers from one address win: a driver first, then the more specific product
PRIORITY = ("moonraker", "bambu", "flashforge", "reprap", "prusalink", "octoprint", "creality", "elegoo",
            "snapmaker2")
MDNS_S = 2.5
MDNS_TYPES = {"_moonraker._tcp.local": "moonraker", "_octoprint._tcp.local": "octoprint",
              "_prusalink._tcp.local": "prusalink", "_http._tcp.local": "http"}
MAX_HTTP_PROBES = 24                     # web servers asked whether they are a Duet
MAX_CHECKS = 32                          # Moonraker and Creality addresses checked per search
MAX_BODY = 64 * 1024                     # bytes read from any HTTP answer during the search
UDP_S = 3.0
RESEND_S = (0.0, 0.5, 1.5)               # broadcasts get lost on Wi-Fi: every probe goes out three times
MAX_DATAGRAMS = 256                      # broadcast answers kept per search
FLASHFORGE_TARGETS = (("225.0.0.9", 19000), ("255.255.255.255", 48899))
FLASHFORGE_LEGACY = ("225.0.0.9", 8899)  # Adventurer 3/4
FLASHFORGE_VID = 0x2B71
FLASHFORGE_MODELS = {0x23: "Adventurer 5M", 0x24: "Adventurer 5M Pro", 0x26: "AD5X", 0x28: "Creator 5",
                     0x29: "Creator 5 Pro"}
FLASHFORGE_DRIVER = (0x28, 0x29)         # the models ampi/printers/flashforge.py drives (its PIDS)
FLASHFORGE_MODERN = 0xC4                 # answers from this length on carry the HTTP port and the serial number
SDCP_PORT, SDCP_PROBE = 3000, b"M99999"
SACP_PORT, SACP_PROBE = 20054, b"discover"
SERIAL_CHARS = re.compile(r"[^A-Za-z0-9]")


def clean(value, limit: int = 60) -> str:
    """Text from the network for the page: control and format characters (zero-width ones too) gone, spaces
    collapsed, cut to `limit`."""
    text = "".join(" " if unicodedata.category(ch)[0] == "C" else ch for ch in str(value or ""))
    return " ".join(text.split())[:limit]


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
    if lines[0].strip().upper().startswith("M-SEARCH"):
        return None              # a search request (AMPI's own one, heard on its listening ports, or a slicer's)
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
    for candidate in (sender, headers.get("location", "").strip()):     # the address it claims only as a fallback
        with contextlib.suppress(ValueError):
            host = str(ipaddress.IPv4Address(candidate))
            break
    if not host:
        return None
    name = clean(headers.get("devname.bambu.com", ""))
    series, product = bambu_model(clean(headers.get("devmodel.bambu.com", ""), 20), name)
    return {"type": "bambu", "host": host, "serial": SERIAL_CHARS.sub("", serial)[:32],
            "name": name or f"Bambu Lab {product}".strip(),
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
    return [ipaddress.IPv4Network(f"{address}/24", strict=False) for address in local_addresses()]


def local_addresses() -> list[str]:
    """The private IPv4 addresses of this computer, one per /24 network, the one of the default route first."""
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
    own: list[str] = []
    for address in addresses:
        with contextlib.suppress(ValueError):
            ip = ipaddress.IPv4Address(address)
            if not ip.is_private or ip.is_loopback or ip.is_link_local:
                continue
            net = ipaddress.IPv4Network(f"{ip}/24", strict=False)
            if net not in nets and not container_bridge(net):
                nets.append(net)
                own.append(str(ip))
    return own[:MAX_NETWORKS]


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


async def get_json(session: aiohttp.ClientSession, url: str, **params) -> object:
    """GET url and its JSON answer, None for anything else. A search request never follows a redirect (it would
    reach an address nobody announced), reads at most MAX_BODY bytes, and any answer that does not parse – deeply
    nested JSON included – is no answer."""
    try:
        async with session.get(url, params=params or None, allow_redirects=False) as resp:
            if resp.status != 200:
                return None
            body = b""
            while len(body) <= MAX_BODY:          # read() gives what has arrived so far, not all it was asked for
                chunk = await resp.content.read(MAX_BODY + 1 - len(body))
                if not chunk:
                    break
                body += chunk
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        return None
    if len(body) > MAX_BODY:
        return None
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return None


def _base(host: str, port: int) -> str:
    return f"http://{host}" + ("" if port == 80 else f":{port}")


def _result(answer: object) -> dict:
    result = answer.get("result") if isinstance(answer, dict) else None
    return result if isinstance(result, dict) else {}


async def moonraker_info(session: aiohttp.ClientSession, host: str, port: int) -> dict | None:
    """The printer behind host:port when Moonraker answers there."""
    base = _base(host, port)
    info = _result(await get_json(session, f"{base}/server/info"))
    if not ("klippy_state" in info or "moonraker_version" in info):
        return None
    name = clean(_result(await get_json(session, f"{base}/printer/info")).get("hostname"))
    # The name is the host name the owner gave it; the Klipper objects tell a Snapmaker U1 (as the driver does)
    objects = _result(await get_json(session, f"{base}/printer/objects/list")).get("objects")
    product = "Klipper / Moonraker"
    if isinstance(objects, list):
        from .printers.moonraker import detect_model

        if detect_model([o for o in objects if isinstance(o, str)]) == "u1":
            product = "Snapmaker U1"
    return {"type": "moonraker", "host": host, "port": port, "name": name or f"Klipper ({host})",
            "product": product, "state": clean(info.get("klippy_state"), 20)}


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


async def duet_info(session: aiohttp.ClientSession, host: str, port: int, name: str = "") -> dict | None:
    """The Duet behind host:port when RepRapFirmware answers rr_connect. The empty password opens a session only on
    a board without a password. Asked for a session key (RRF 3.5 and later), the search closes exactly that session
    again; older boards keep one session per client address, so nothing is closed there (that would end a Duet Web
    Control tab of this computer) and the session runs out by itself after a few seconds. A board with a password
    answers err 1, one without a free session err 2. A Duet in SBC mode (DuetSoftwareFramework) does not answer
    rr_connect and is entered by hand."""
    base = _base(host, port)
    answer = await get_json(session, f"{base}/rr_connect", password="", sessionKey="yes")
    err = answer.get("err") if isinstance(answer, dict) else None
    if not isinstance(err, int) or isinstance(err, bool) or err not in (0, 1, 2):
        return None
    if err == 0:
        if not ("sessionTimeout" in answer or "boardType" in answer):
            return None
        key = str(answer.get("sessionKey", ""))
        if key.isdigit() and len(key) < 12:
            with contextlib.suppress(aiohttp.ClientError, asyncio.TimeoutError, OSError):
                async with session.get(f"{base}/rr_disconnect", headers={"X-Session-Key": key},
                                       allow_redirects=False):
                    pass
    return {"type": "reprap", "host": host, "port": port, "name": clean(name) or f"Duet ({host})",
            "product": "Duet / RepRapFirmware", "password": {0: False, 1: True}.get(err)}   # None: not known


async def creality_info(session: aiohttp.ClientSession, host: str, port: int = 80) -> dict:
    """A Creality K-series printer (found by its own service type); GET /info names the model. Its MAC address,
    also in the answer, is left out."""
    answer = await get_json(session, f"{_base(host, port)}/info")
    model = clean(answer.get("model"), 30) if isinstance(answer, dict) else ""
    product = f"Creality {model}".strip()
    return {"type": "creality", "host": host, "name": product, "product": product}


async def find_mdns(interfaces: list[str], want: dict[str, bool], skip: frozenset[str] = frozenset()) -> list[dict]:
    """One multicast DNS query for Moonraker, OctoPrint, PrusaLink, web servers (a Duet among them) and the list
    of service types (Creality); each answer is checked or named before it counts. Each address is checked once,
    at most MAX_CHECKS (Moonraker, Creality) or MAX_HTTP_PROBES (Duet) of them. Addresses in `skip` (printers
    already set up) are not asked whether they are a Duet: the probe could disturb the session of AMPI's driver."""
    records = await asyncio.to_thread(mdns.query, [*MDNS_TYPES, mdns.SERVICES], MDNS_S, interfaces)
    found: list[dict] = []
    moonrakers: dict[str, int] = {}
    duets: dict[str, tuple[int, str]] = {}
    for stype, kind in MDNS_TYPES.items():
        for service in mdns.services(records, stype):
            host, label = service.address, clean(service.name)
            if kind == "moonraker":
                if want.get("moonraker") and host not in moonrakers and len(moonrakers) < MAX_CHECKS:
                    moonrakers[host] = service.port or 7125
            elif kind == "http":
                if want.get("reprap") and host not in skip and host not in duets and len(duets) < MAX_HTTP_PROBES:
                    duets[host] = (service.port or 80, label)
            else:
                product = "OctoPrint" if kind == "octoprint" else "PrusaLink"
                entry = {"type": kind, "host": host, "port": service.port, "product": product,
                         "name": label or f"{product} ({host})"}
                txt_path = clean((service.txt or {}).get("path") or "", 60) if kind == "octoprint" else ""
                if txt_path and "?" not in txt_path and "#" not in txt_path and "//" not in txt_path:
                    entry["path"] = "/" + txt_path.strip("/") if txt_path.strip("/") else ""
                found.append(entry)
    creality = sorted({source for stype, source in mdns.service_types(records) if "creality" in stype.lower()})
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=HTTP_S)) as session:
        async def moonraker(host: str, port: int) -> dict | None:
            for candidate in dict.fromkeys((80, port)):
                answer = await moonraker_info(session, host, candidate)
                if answer:
                    return answer
            return None
        answers = await asyncio.gather(*(moonraker(h, p) for h, p in moonrakers.items()),
                                       *(duet_info(session, h, p, n) for h, (p, n) in duets.items()),
                                       *(creality_info(session, h) for h in creality[:MAX_CHECKS]),
                                       return_exceptions=True)
    return found + [a for a in answers if isinstance(a, dict)]


def parse_flashforge(data: bytes, sender: str) -> dict | None:
    """The binary answer to FlashForge's discovery datagram (big-endian): name @0x00 (128 bytes), command port
    @0x84, vendor id 0x2B71 @0x86, product id @0x88, status @0x8A, HTTP port @0x8E, serial number @0x92 (128
    bytes); 276 or 280 bytes, anything from 196 bytes on is read that way. Older printers (Adventurer 3/4) send
    140 bytes without HTTP API and serial number. AMPI's driver knows the Creator 5 family; other models are
    listed as not supported yet."""
    if len(data) < 0x8C or struct.unpack_from(">H", data, 0x86)[0] != FLASHFORGE_VID:
        return None
    name = clean(data[:0x80].split(b"\0", 1)[0].decode("utf-8", "replace"))
    pid = struct.unpack_from(">H", data, 0x88)[0]
    product = f"FlashForge {FLASHFORGE_MODELS.get(pid, '')}".strip()
    found = {"type": "flashforge", "host": sender, "name": name or product, "product": product}
    if len(data) < FLASHFORGE_MODERN:
        return {**found, "supported": False}
    serial = SERIAL_CHARS.sub("", data[0x92:0x92 + 0x80].split(b"\0", 1)[0].decode("ascii", "replace"))[:32]
    return {**found, "serial": serial, "supported": pid in FLASHFORGE_DRIVER}


def parse_sdcp(data: bytes, sender: str) -> dict | None:
    """The JSON answer of an Elegoo printer (SDCP) to "M99999"."""
    try:
        message = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    info = message.get("Data") if isinstance(message, dict) else None
    if not isinstance(info, dict) or not ("MainboardID" in info or "ProtocolVersion" in info):
        return None
    machine, brand = clean(info.get("MachineName"), 40), clean(info.get("BrandName"), 20) or "Elegoo"
    product = machine if machine.lower().startswith(brand.lower()) else f"{brand} {machine}".strip()
    return {"type": "elegoo", "host": sender, "name": clean(info.get("Name")) or product, "product": product}


def parse_snapmaker(data: bytes, sender: str) -> dict | None:
    """The answer of a Snapmaker 2.0/J1/Artisan to "discover": name@address|model:<model>|..."""
    fields = data.decode("utf-8", "replace").strip().split("|")
    if len(fields) < 2 or "@" not in fields[0]:
        return None
    values = {k.strip().lower(): v for k, sep, v in (f.partition(":") for f in fields[1:]) if sep}
    if "model" not in values:
        return None
    model = clean(values["model"], 30)
    product = model if model.lower().startswith("snapmaker") else f"Snapmaker {model}".strip()
    return {"type": "snapmaker2", "host": sender, "name": clean(fields[0].rsplit("@", 1)[0]) or product,
            "product": product}


def parse_answer(data: bytes, sender: str) -> dict | None:
    """One broadcast answer, None for anything unknown or broken (a broken answer never stops the search)."""
    try:
        if data[:1] == b"{" and (found := parse_sdcp(data, sender)):
            return found
        return parse_flashforge(data, sender) or parse_snapmaker(data, sender)
    except Exception as exc:         # noqa: BLE001 – whatever a device sends, it is only no answer
        log.debug("Unreadable answer from %s: %s", sender, exc)
        return None


def local_sender(address: str) -> bool:
    """Answers count only from the local network: private or link-local senders, never a public address."""
    with contextlib.suppress(ValueError):
        ip = ipaddress.IPv4Address(address)
        return ip.is_private or ip.is_link_local
    return False


def _broadcast(probes: list[tuple[bytes, tuple[str, int]]], seconds: float, interfaces: list[str],
               size: int = 4096) -> list[tuple]:
    """Blocking: sends the probes at each RESEND_S offset (multicast on every interface) and collects up to
    MAX_DATAGRAMS (data, sender) pairs for `seconds`. size: the largest answer read (Windows drops a datagram that
    does not fit, where other systems cut it)."""
    answers: list[tuple[bytes, str]] = []
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.bind(("", 0))
        start = time.monotonic()
        schedule = [start + offset for offset in RESEND_S if offset < seconds]
        end = start + seconds
        while (left := end - time.monotonic()) > 0:
            while schedule and time.monotonic() >= schedule[0]:
                schedule.pop(0)
                _send(s, probes, interfaces)
            wait = min(left, 0.25, *(t - time.monotonic() for t in schedule[:1]))
            ready, _, _ = select.select([s], [], [], max(wait, 0))
            if ready:
                with contextlib.suppress(OSError):
                    data, addr = s.recvfrom(size)
                    if len(answers) < MAX_DATAGRAMS:
                        answers.append((data, addr[0]))
    except OSError as exc:
        log.debug("Broadcast search failed: %s", exc)
    finally:
        if s is not None:
            s.close()
    return answers


def _send(s: socket.socket, probes: list[tuple[bytes, tuple[str, int]]], interfaces: list[str]) -> None:
    for payload, (address, port) in probes:
        if ipaddress.IPv4Address(address).is_multicast:
            for iface in interfaces or [None]:
                with contextlib.suppress(OSError):
                    if iface:
                        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface))
                    s.sendto(payload, (address, port))
        else:
            with contextlib.suppress(OSError):
                s.sendto(payload, (address, port))


async def find_broadcast(networks: list[ipaddress.IPv4Network], interfaces: list[str],
                         want: dict[str, bool]) -> list[dict]:
    """FlashForge, Elegoo (SDCP) and Snapmaker 2 answer a broadcast with their own discovery string. The subnet
    broadcast assumes a /24 network, as the Moonraker scan does; 255.255.255.255 covers the rest."""
    targets = ["255.255.255.255", *(str(n.broadcast_address) for n in networks)]
    probes: list[tuple[bytes, tuple[str, int]]] = []
    if want.get("flashforge"):
        probes += [(b"", FLASHFORGE_TARGETS[0]), (b"", FLASHFORGE_LEGACY),
                   *((b"", (t, FLASHFORGE_TARGETS[1][1])) for t in targets)]
    probes += [(SDCP_PROBE, (t, SDCP_PORT)) for t in targets] + [(SACP_PROBE, (t, SACP_PORT)) for t in targets]
    answers = await asyncio.to_thread(_broadcast, probes, UDP_S, interfaces)
    found = (parse_answer(data, sender) for data, sender in answers if local_sender(sender))
    return [f for f in found if f]


def attach_suggestions(found: list[dict], blocks: list[dict] | None = None) -> list[dict]:
    """Points each unsupported entry at an installed but switched-off building block that lists its family in the
    block's manifest "devices": the entry gets "suggestion" {"id", "name"}. The blocks are manifest data only
    (plugins.Registry.disabled_device_blocks); their code is never loaded for a suggestion."""
    blocks = blocks or []
    for f in found:
        f.pop("suggestion", None)
        if f.get("supported") is False:
            match = next((b for b in blocks if f.get("type") in (b.get("devices") or ())), None)
            if match:
                f["suggestion"] = {"id": match.get("id", ""), "name": match.get("name", "")}
    return found


def merge(found: list[dict], blocks: list[dict] | None = None) -> list[dict]:
    """One entry per address: a printer AMPI has a driver for beats one it has not, then the more specific
    answer (PRIORITY) wins. Every entry gets "supported"; an unsupported one also gets a "suggestion" when a
    switched-off block from `blocks` ({id, name, devices}) lists its family."""
    order = {kind: i for i, kind in enumerate(PRIORITY)}

    def rank(f: dict) -> tuple[bool, int]:
        return not f["supported"], order.get(f.get("type"), len(order))

    best: dict[str, dict] = {}
    for f in found:
        f["supported"] = f.get("type") in SUPPORTED and f.get("supported", True) is not False
        key = f.get("host") or f.get("serial") or str(id(f))
        if key not in best or rank(f) < rank(best[key]):
            best[key] = f
    return attach_suggestions(list(best.values()), blocks)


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
    whose building block is switched off, missing or broken is not searched for; a search way that fails costs
    only its own results."""
    from .printers import unavailable_reason      # here: the printer package is not needed for anything else

    async def nothing() -> list[dict]:
        return []

    want = {kind: not unavailable_reason({"type": kind}) for kind in SUPPORTED}
    known = frozenset(str(p.get("host")) for p in printers if p.get("host"))
    addresses = [] if container else local_addresses()
    nets = [ipaddress.IPv4Network(f"{address}/24", strict=False) for address in addresses]
    results = await asyncio.gather(
        find_moonraker(nets) if want["moonraker"] else nothing(),
        find_bambu() if want["bambu"] else nothing(),
        find_mdns(addresses, want, known),
        find_broadcast(nets, addresses, want), return_exceptions=True)
    found: list[dict] = []
    for name, result in zip(("Moonraker", "Bambu", "mDNS", "broadcast"), results):
        if isinstance(result, BaseException):
            if not isinstance(result, Exception):
                raise result                       # cancellation and the like are not a failed search
            log.warning("Printer search (%s) failed: %s", name, result)
            continue
        found.extend(result)
    found = mark_known(merge(found), printers)
    return {"printers": found, "networks": [str(n) for n in nets], "container": container}
