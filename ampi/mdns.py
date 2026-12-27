"""A small multicast DNS client (RFC 6762, DNS-SD RFC 6763) for the printer search, standard library only.

The search needs one thing from mDNS: ask once which devices offer a few service types and collect the answers for
a moment. python-zeroconf would do it, but AMPI keeps its dependencies few and MIT-friendly (it is LGPL), so this is
the part it needs and nothing more: no announcing, no caching, no continuous browsing.

A query goes out from an ephemeral port to 224.0.0.251:5353 on every given interface, three times (multicast gets
lost on Wi-Fi). Responders answer a query from a port other than 5353 by unicast to that port ("legacy unicast",
RFC 6762 §6.7). Responders that answer by multicast anyway reach a second socket on port 5353, when the system lets
AMPI share that port (Avahi, Bonjour and Windows hold it too); when it does not, the unicast answers still arrive.
While that socket is open (a few seconds), a unicast packet meant for the system's own responder can land on it
instead; python-zeroconf shares the port the same way.

Everything in an answer comes from the network: only answers from port 5353 and from the local network count
(RFC 6762 §6, §11), lengths and compression pointers are checked and a broken packet is dropped as a whole, at most
MAX_RECORDS records are kept, and names and texts are cleaned by the caller before anyone sees them. A records are
not read: the address of a service is always the sender's.
"""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import select
import socket
import struct
import time
from dataclasses import dataclass, field

GROUP = "224.0.0.251"
PORT = 5353
A, PTR, TXT, SRV = 1, 12, 16, 33
CLASS_IN = 1
UNICAST_RESPONSE = 0x8000          # the QU bit in a question's class
SERVICES = "_services._dns-sd._udp.local"    # the meta query: which service types are there at all
MAX_PACKET = 9000
MAX_JUMPS = 32
MAX_TXT = 64
MAX_RECORDS = 4096
RESEND_S = (0.0, 0.5, 1.5)

log = logging.getLogger(__name__)


class Malformed(ValueError):
    """A packet that does not parse; it is dropped as a whole."""


@dataclass
class Record:
    name: str          # owner name, lower case, without the final dot
    type: int
    data: object       # PTR: name (case kept), SRV: (port, target), TXT: {key: value}
    source: str        # the address the packet came from


@dataclass
class Service:
    type: str          # e.g. "_moonraker._tcp.local"
    name: str          # the instance label, e.g. "Snapmaker U1"
    host: str          # SRV target, e.g. "u1.local"
    address: str       # where the answer came from
    port: int
    txt: dict = field(default_factory=dict)


def encode_name(name: str) -> bytes:
    out = b""
    for label in name.strip(".").split("."):
        raw = label.encode("utf-8")
        if not 0 < len(raw) < 64:
            raise ValueError(f"invalid DNS label in {name!r}")
        out += bytes([len(raw)]) + raw
    if len(out) > 254:
        raise ValueError(f"DNS name too long: {name!r}")
    return out + b"\0"


def build_query(names: list[str] | tuple[str, ...]) -> bytes:
    """One query packet asking for the PTR records of the given names, unicast answers welcome."""
    out = struct.pack(">HHHHHH", 0, 0, len(names), 0, 0, 0)
    for name in names:
        out += encode_name(name) + struct.pack(">HH", PTR, CLASS_IN | UNICAST_RESPONSE)
    return out


def read_name(data: bytes, pos: int) -> tuple[str, int]:
    """A (possibly compressed) name at pos: (name, the position after it)."""
    labels: list[str] = []
    end, jumps, size = None, 0, 0
    while True:
        if pos >= len(data):
            raise Malformed("name runs past the packet")
        length = data[pos]
        if length & 0xC0 == 0xC0:                       # a pointer to an earlier name
            if pos + 1 >= len(data):
                raise Malformed("cut pointer")
            if end is None:
                end = pos + 2
            pos = ((length & 0x3F) << 8) | data[pos + 1]
            jumps += 1
            if jumps > MAX_JUMPS:
                raise Malformed("pointer loop")
            continue
        if length & 0xC0:
            raise Malformed("unknown label type")
        pos += 1
        if length == 0:
            break
        if pos + length > len(data):
            raise Malformed("label runs past the packet")
        size += length + 1
        if size > 255:
            raise Malformed("name too long")
        labels.append(data[pos:pos + length].decode("utf-8", "replace"))
        pos += length
    return ".".join(labels), (end if end is not None else pos)


def parse_txt(raw: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    pos = 0
    while pos < len(raw) and len(out) < MAX_TXT:
        length = raw[pos]
        item = raw[pos + 1:pos + 1 + length].decode("utf-8", "replace")
        pos += 1 + length
        key, _, value = item.partition("=")
        if key and key.lower() not in out:
            out[key.lower()] = value
    return out


def parse(data: bytes, source: str) -> list[Record]:
    """The records of one answer packet (queries give none). Raises Malformed for a broken packet."""
    if len(data) < 12:
        raise Malformed("short header")
    _qid, flags, questions, answers, authority, additional = struct.unpack_from(">HHHHHH", data)
    if not flags & 0x8000:
        return []
    pos = 12
    for _ in range(questions):
        _, pos = read_name(data, pos)
        pos += 4
    records: list[Record] = []
    for _ in range(answers + authority + additional):
        name, pos = read_name(data, pos)
        if pos + 10 > len(data):
            raise Malformed("record header runs past the packet")
        rtype, _rclass, _ttl, length = struct.unpack_from(">HHIH", data, pos)
        pos += 10
        end = pos + length
        if end > len(data):
            raise Malformed("record data runs past the packet")
        value: object = None
        if rtype == PTR:
            value = read_name(data, pos)[0]
        elif rtype == SRV and length >= 7:
            value = (struct.unpack_from(">H", data, pos + 4)[0], read_name(data, pos + 6)[0])
        elif rtype == TXT:
            value = parse_txt(data[pos:end])
        if value is not None:
            records.append(Record(name.lower(), rtype, value, source))
        pos = end
    return records


def _listener(interfaces: list[str]) -> socket.socket | None:
    """A socket on port 5353 in the mDNS group, shared with the system's responder; None when the system says no."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    except OSError:
        return None
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            with contextlib.suppress(OSError):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        s.bind(("", PORT))
        joined = False
        for iface in interfaces or ["0.0.0.0"]:
            with contextlib.suppress(OSError):
                s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                             struct.pack("4s4s", socket.inet_aton(GROUP), socket.inet_aton(iface)))
                joined = True
        if joined:
            return s
    except OSError:
        pass
    s.close()
    return None


def accepted(addr: tuple) -> bool:
    """RFC 6762 §6 and §11: an answer counts only from port 5353 and from the local network (a private or
    link-local sender)."""
    if len(addr) < 2 or addr[1] != PORT:
        return False
    with contextlib.suppress(ValueError):
        ip = ipaddress.IPv4Address(addr[0])
        return ip.is_private or ip.is_link_local
    return False


def _send(sock: socket.socket, packet: bytes, interfaces: list[str]) -> None:
    for iface in interfaces or [None]:
        with contextlib.suppress(OSError):
            if iface:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface))
            sock.sendto(packet, (GROUP, PORT))


def query(names: list[str], seconds: float = 2.5, interfaces: list[str] | None = None) -> list[Record]:
    """Blocking: asks for the names on every interface (by its IPv4 address; none = the system's choice), three
    times, and returns up to MAX_RECORDS records that arrive within `seconds`. Never raises for network trouble:
    what arrived until then is the answer."""
    packet = build_query(names)
    ifaces = list(interfaces or [])
    socks: list[socket.socket] = []
    records: list[Record] = []
    try:
        send = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        socks.append(send)
        send.bind(("", 0))
        with contextlib.suppress(OSError):
            send.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)     # RFC 6762 §11
        shared = _listener(ifaces)
        if shared is not None:
            socks.append(shared)
        start = time.monotonic()
        schedule = [start + offset for offset in RESEND_S if offset < seconds]
        end = start + seconds
        while (left := end - time.monotonic()) > 0:
            while schedule and time.monotonic() >= schedule[0]:
                schedule.pop(0)
                _send(send, packet, ifaces)
            wait = min(left, 0.25, *(t - time.monotonic() for t in schedule[:1]))
            ready, _, _ = select.select(socks, [], [], max(wait, 0))
            for s in ready:
                with contextlib.suppress(OSError):
                    data, addr = s.recvfrom(MAX_PACKET)
                    if accepted(addr) and len(records) < MAX_RECORDS:
                        with contextlib.suppress(Malformed, ValueError, struct.error):
                            records.extend(parse(data, addr[0])[:MAX_RECORDS - len(records)])
    except OSError as exc:
        log.debug("mDNS query failed: %s", exc)
    finally:
        for s in socks:
            s.close()
    return records


def instance_label(instance: str, service_type: str) -> str:
    suffix = "." + service_type
    return instance[:-len(suffix)] if instance.lower().endswith(suffix.lower()) else instance


def services(records: list[Record], service_type: str) -> list[Service]:
    """The instances of one service type in the collected records. The address is the one the answer came from
    (an A record could name any address)."""
    stype = service_type.lower().strip(".")
    srv = {r.name: r for r in records if r.type == SRV}
    txt = {r.name: r for r in records if r.type == TXT}
    out: dict[str, Service] = {}
    for ptr in (r for r in records if r.type == PTR and r.name == stype):
        instance = str(ptr.data)
        key = instance.lower()
        if key in out:
            continue
        s, t = srv.get(key), txt.get(key)
        port, target = s.data if s else (0, "")
        out[key] = Service(stype, instance_label(instance, stype), str(target), s.source if s else ptr.source,
                           int(port), dict(t.data) if t else {})
    return list(out.values())


def service_types(records: list[Record]) -> list[tuple[str, str]]:
    """The answers to the meta query: (service type, the address that offers it)."""
    seen: dict[tuple[str, str], None] = {}
    for r in records:
        if r.type == PTR and r.name == SERVICES:
            seen[(str(r.data), r.source)] = None
    return list(seen)
