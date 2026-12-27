"""Network cameras over ONVIF (Profile S): finding them with WS-Discovery and reading their streams, so a printer's
camera address can be filled in without looking up the camera's manual.

Only the standard library and aiohttp: a WS-Discovery Probe to 239.255.255.250:3702, and three SOAP calls of the
ONVIF device and media services (GetSystemDateAndTime, GetCapabilities, GetProfiles, GetStreamUri) signed with a
WS-UsernameToken (PasswordDigest). AMPI only reads: it never changes a camera's settings.

Everything a camera sends is untrusted: answers are capped in size, an XML document type is refused (no entity
tricks, and only UTF-8, ASCII or Latin-1, where that check sees it), the camera must lie in the home network
(fixes.in_home_network), every further address it names is taken on its own host only (a signed call or a stream login
never goes to another device), and names are cleaned before they are shown."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import logging
import os
import re
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urlsplit, urlunsplit

import aiohttp

from . import discovery
from .discovery import clean
from .i18n import tr

log = logging.getLogger(__name__)


def in_home_network(url: str, host: str) -> bool:
    from .fixes import in_home_network as home    # here: fixes imports setup_api, which imports this module

    return home(url, host)

GROUP = ("239.255.255.250", 3702)
SEARCH_S = 3.0
CALL_S = 6.0                    # one SOAP call
MAX_ANSWER = 512 * 1024         # bytes read of one SOAP answer
MAX_DATAGRAM = 16 * 1024        # one answer to the search (many scopes: a few KiB); up to 256 answers are kept
MAX_CAMERAS = 64
MAX_PROFILES = 16
MAX_NUMBER = 100_000            # width, height and frame rate as shown: a camera's absurd number is cut to this
MAX_STREAM_ADDRESS = 300        # local_camera.MAX_ADDRESS: a longer address would be cut when it is captured
STREAMS_S = 30.0                # reading a camera's streams: no further stream address is asked after this
SUB_STREAM_MIN_WIDTH = 640      # the smallest stream at least this wide: enough for the print check, light to decode
XML_ENCODINGS = (b"utf-8", b"utf8", b"us-ascii", b"ascii", b"iso-8859-1", b"latin-1", b"latin1")

NS = {
    "s": "http://www.w3.org/2003/05/soap-envelope",
    "a": "http://schemas.xmlsoap.org/ws/2004/08/addressing",
    "d": "http://schemas.xmlsoap.org/ws/2005/04/discovery",
    "dn": "http://www.onvif.org/ver10/network/wsdl",
    "tds": "http://www.onvif.org/ver10/device/wsdl",
    "trt": "http://www.onvif.org/ver10/media/wsdl",
    "tt": "http://www.onvif.org/ver10/schema",
    "wsse": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd",
    "wsu": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd",
}
DIGEST = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest"
BASE64 = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary"


class OnvifError(Exception):
    """A camera that cannot be asked, or an answer AMPI cannot use: the text is meant for the user."""


# --- Finding cameras ----------------------------------------------------------------------------------------------
def probe_message(message_id: str | None = None) -> bytes:
    """The WS-Discovery Probe for ONVIF video devices (NetworkVideoTransmitter)."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<s:Envelope xmlns:s="{NS["s"]}" xmlns:a="{NS["a"]}" xmlns:d="{NS["d"]}" xmlns:dn="{NS["dn"]}">'
        f'<s:Header><a:MessageID>uuid:{message_id or uuid.uuid4()}</a:MessageID>'
        '<a:To s:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To>'
        '<a:Action s:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</a:Action>'
        '</s:Header><s:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></s:Body></s:Envelope>'
    ).encode()


def parse_xml(data: bytes) -> ET.Element:
    """An XML document from a device; ValueError for anything with a document type or that does not parse. Only
    encodings that write "<!DOCTYPE" in ASCII bytes are taken (UTF-16 would hide it from the check below)."""
    body = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    if b"\x00" in body or body[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise ValueError("encoding refused")
    start = body.lstrip()
    if start[:5].lower() == b"<?xml":
        end = start.find(b"?>")
        if not 0 < end <= 1024:             # a declaration padded past where the check would look is none
            raise ValueError("declaration refused")
        declared = re.search(rb"""encoding\s*=\s*["']([^"']*)["']""", start[:end], re.IGNORECASE)
        if declared and declared.group(1).strip().lower() not in XML_ENCODINGS:
            raise ValueError("encoding refused")
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in data.lower():
        raise ValueError("document type refused")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(str(exc)) from None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _first(root: ET.Element, name: str) -> ET.Element | None:
    """The first element with this local name, whatever namespace prefix the device chose."""
    return next((el for el in root.iter() if _local(el.tag) == name), None)


def _text(root: ET.Element | None, name: str) -> str:
    el = _first(root, name) if root is not None else None
    return (el.text or "").strip() if el is not None else ""


def _scope(scopes: list[str], kind: str) -> str:
    """The value of an ONVIF scope such as onvif://www.onvif.org/name/<value>, decoded and cleaned."""
    prefix = f"onvif://www.onvif.org/{kind}/"
    value = next((s[len(prefix):] for s in scopes if s.lower().startswith(prefix)), "")
    return clean(unquote(value).replace("_", " "), 60)


def parse_matches(data: bytes, sender: str) -> list[dict]:
    """The cameras of one answer to the Probe, one {"name", "hardware", "host", "xaddr"} per ProbeMatch (a recorder
    may answer for several), without anything that is no ONVIF camera (a Windows computer or a NAS answers
    WS-Discovery too) or names no service address in the home network."""
    if len(data) > MAX_DATAGRAM:
        return []
    try:
        root = parse_xml(data)
    except ValueError:
        return []
    found = (_camera(match, sender) for match in root.iter() if _local(match.tag) == "ProbeMatch")
    return [cam for cam in found if cam][:MAX_CAMERAS]


def parse_match(data: bytes, sender: str) -> dict | None:
    """The first camera of one answer to the Probe, or None."""
    return next(iter(parse_matches(data, sender)), None)


def _camera(match: ET.Element, sender: str) -> dict | None:
    types = _text(match, "Types")
    scopes = _text(match, "Scopes").split()
    if "NetworkVideoTransmitter" not in types and not any(s.lower().startswith("onvif://") for s in scopes):
        return None
    addresses = [a for a in _text(match, "XAddrs").split() if a.lower().startswith(("http://", "https://"))]
    usable = [a for a in addresses if in_home_network(a, sender)]
    if not usable:
        return None
    # the address on the sender's own host first: a camera with two interfaces names both
    xaddr = next((a for a in usable if (urlsplit(a).hostname or "") == sender), usable[0])
    return {"name": _scope(scopes, "name") or _scope(scopes, "hardware") or sender,
            "hardware": _scope(scopes, "hardware"), "host": urlsplit(xaddr).hostname or sender,
            "xaddr": xaddr[:300]}


async def find_cameras(interfaces: list[str] | None = None, seconds: float = SEARCH_S) -> list[dict]:
    """The ONVIF cameras in the home network: one entry per camera, sorted by name."""
    if interfaces is None:
        interfaces = discovery.local_addresses()
    # a ProbeMatch with many scopes is larger than a printer's answer
    answers = await asyncio.to_thread(discovery._broadcast, [(probe_message(), GROUP)], seconds, interfaces,
                                      MAX_DATAGRAM)
    found: dict[str, dict] = {}
    for data, sender in answers:
        if not discovery.local_sender(sender):
            continue
        for cam in parse_matches(data, sender):
            if cam["host"] not in found and len(found) < MAX_CAMERAS:
                found[cam["host"]] = cam
    return sorted(found.values(), key=lambda c: (c["name"].lower(), c["host"]))


def _netloc(host: str, port: int | None) -> str:
    """host[:port] for an address, an IPv6 address in brackets."""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return host + (f":{port}" if port else "")


def _on_host(url: str, host: str) -> str:
    """url on another host (scheme, port, path and query kept, any login dropped); "" when it does not parse."""
    try:
        parts = urlsplit(url)
        port = parts.port               # a port that is no number or out of range raises here
    except ValueError:
        return ""
    return urlunsplit((parts.scheme.lower(), _netloc(host, port), parts.path, parts.query, ""))


def device_address(text: str) -> str:
    """The device service address for what the user typed: an IP address (IPv6 too) or host name, with or without a
    port, or a whole address. A login, query or fragment in it is dropped: the sign-in fields hold the login."""
    text = str(text or "").strip()[:300]
    if not text:
        return ""
    if "://" not in text:
        if text.count(":") > 1 and not text.startswith("["):      # a bare IPv6 address
            text = f"[{text}]"
        text = f"http://{text}"
    try:
        parts = urlsplit(text)
        host, port = parts.hostname, parts.port
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not host:
        return ""
    path = parts.path if parts.path not in ("", "/") else "/onvif/device_service"
    return urlunsplit((parts.scheme.lower(), _netloc(host, port), path, "", ""))


# --- Asking a camera ------------------------------------------------------------------------------------------------
def password_digest(nonce: bytes, created: str, password: str) -> str:
    """WS-UsernameToken PasswordDigest: Base64(SHA-1(nonce + created + password))."""
    return base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()


def _security(user: str, password: str, offset: dt.timedelta) -> str:
    if not user:
        return ""
    nonce = os.urandom(16)
    created = (dt.datetime.now(dt.timezone.utc) + offset).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (f'<wsse:Security s:mustUnderstand="1" xmlns:wsse="{NS["wsse"]}" xmlns:wsu="{NS["wsu"]}">'
            f"<wsse:UsernameToken><wsse:Username>{_escape(user)}</wsse:Username>"
            f'<wsse:Password Type="{DIGEST}">{password_digest(nonce, created, password)}</wsse:Password>'
            f'<wsse:Nonce EncodingType="{BASE64}">{base64.b64encode(nonce).decode()}</wsse:Nonce>'
            f"<wsu:Created>{created}</wsu:Created></wsse:UsernameToken></wsse:Security>")


def _action(body: str) -> str:
    """The SOAP action of a request body ("<tds:GetCapabilities>…" → the device service's GetCapabilities): some
    cameras answer only a request that names it."""
    found = re.match(r"<(\w+):(\w+)", body)
    return f"{NS.get(found.group(1), '')}/{found.group(2)}" if found else ""


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def envelope(body: str, user: str = "", password: str = "", offset: dt.timedelta = dt.timedelta()) -> bytes:
    return (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="{NS["s"]}" xmlns:tds="{NS["tds"]}" '
            f'xmlns:trt="{NS["trt"]}" xmlns:tt="{NS["tt"]}"><s:Header>{_security(user, password, offset)}</s:Header>'
            f"<s:Body>{body}</s:Body></s:Envelope>").encode()


def _fault(root: ET.Element) -> str:
    """The reason of a SOAP fault ("" when the answer is none): the codes say more than most devices' texts."""
    fault = _first(root, "Fault")
    if fault is None:
        return ""
    codes = " ".join((el.text or "").strip() for el in fault.iter() if _local(el.tag) == "Value")
    return clean(f"{codes} {_text(fault, 'Text')}".strip(), 160) or "fault"


class Camera:
    """One ONVIF camera, asked with a user name and password (both may be empty for a camera without sign-in)."""

    def __init__(self, xaddr: str, user: str = "", password: str = "",
                 session: aiohttp.ClientSession | None = None):
        if not xaddr or not in_home_network(xaddr, ""):
            raise OnvifError(tr("AMPI only asks cameras in the home network."))
        self.xaddr, self.user, self.password = xaddr, user, password
        self.host = (urlsplit(xaddr).hostname or "").lower()     # every call goes here: the device the user chose
        self._session = session
        self.offset = dt.timedelta()        # the camera's clock minus ours: the digest needs the camera's time

    def _host_of(self, url: str) -> str:
        try:
            return (urlsplit(url).hostname or "").lower()
        except ValueError:
            return ""

    async def call(self, url: str, body: str, signed: bool = True) -> ET.Element:
        # a signed call carries a digest of the password: it goes to the camera itself, never to a device it names
        if self._host_of(url) != self.host:
            raise OnvifError(tr("AMPI only follows addresses on the camera itself."))
        data = envelope(body, self.user if signed else "", self.password, self.offset)
        headers = {"Content-Type": f'application/soap+xml; charset=utf-8; action="{_action(body)}"'}
        session = self._session or aiohttp.ClientSession()
        try:
            async with session.post(url, data=data, headers=headers, allow_redirects=False,
                                    timeout=aiohttp.ClientTimeout(total=CALL_S)) as resp:
                status, raw = resp.status, bytearray()
                while len(raw) <= MAX_ANSWER:     # read() gives what has arrived so far, not all it was asked for
                    chunk = await resp.content.read(MAX_ANSWER + 1 - len(raw))
                    if not chunk:
                        break
                    raw += chunk                  # in place: a camera sending tiny pieces costs no copies
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            log.debug("ONVIF call failed: %s", exc)
            raise OnvifError(tr("The camera does not answer at this address.")) from None
        finally:
            if self._session is None:
                await session.close()
        if len(raw) > MAX_ANSWER:
            raise OnvifError(tr("The camera's answer is too large."))
        try:
            root = parse_xml(bytes(raw))
        except ValueError:
            if status in (401, 403):
                raise OnvifError(tr("The camera refused the user name or password.")) from None
            raise OnvifError(tr("The camera's answer is no ONVIF answer (HTTP {status}).", status=status)) from None
        fault = _fault(root)
        if fault:
            if status in (400, 401, 403) and re.search(r"(?i)notauthorized|authorityfailure|failedauthentication|"
                                                       r"sender.*notauthorized|password|unauthori", fault):
                raise OnvifError(tr("The camera refused the user name or password."))
            raise OnvifError(tr("The camera refused the request: {reason}", reason=fault))
        if not 200 <= status < 300:       # a redirect's page is no answer either (AMPI does not follow it)
            if status in (401, 403):
                raise OnvifError(tr("The camera refused the user name or password."))
            raise OnvifError(tr("The camera's answer is no ONVIF answer (HTTP {status}).", status=status))
        return root

    async def sync_clock(self) -> None:
        """Takes the camera's clock for the digest: a camera whose clock is off rejects a correct password."""
        with contextlib.suppress(OnvifError):
            root = await self.call(self.xaddr, "<tds:GetSystemDateAndTime/>", signed=False)
            utc = _first(root, "UTCDateTime")
            if utc is None:
                return
            def part(name: str) -> int:   # a camera may send 30.5 seconds: the fraction does not count
                return int(float(_text(utc, name)))
            try:
                camera_now = dt.datetime(part("Year"), part("Month"), part("Day"), part("Hour"), part("Minute"),
                                         part("Second"), tzinfo=dt.timezone.utc)
            except (ValueError, OverflowError):
                return
            self.offset = camera_now - dt.datetime.now(dt.timezone.utc)

    async def media_address(self) -> str:
        """The address of the camera's media service, on the camera's own host: a camera behind a router or with a
        second network port often names an address of its own the user did not ask, a hostile one another device."""
        root = await self.call(self.xaddr, "<tds:GetCapabilities><tds:Category>Media</tds:Category>"
                                           "</tds:GetCapabilities>")
        media = _first(root, "Media")
        address = _text(media, "XAddr") if media is not None else ""
        if address and self._host_of(address) != self.host:
            address = _on_host(address, self.host)
        return address if address.lower().startswith(("http://", "https://")) else self.xaddr

    async def stream_uri(self, media: str, token: str) -> str:
        body = ("<trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport>"
                "<tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>"
                f"<trt:ProfileToken>{_escape(token)}</trt:ProfileToken></trt:GetStreamUri>")
        root = await self.call(media, body)
        return stream_address(_text(_first(root, "MediaUri"), "Uri"), self.host)


def parse_profiles(root: ET.Element) -> list[dict]:
    out = []
    for prof in root.iter():
        if _local(prof.tag) != "Profiles" or len(out) >= MAX_PROFILES:
            continue
        video = next((el for el in prof if _local(el.tag) == "VideoEncoderConfiguration"), None)
        if video is None:
            continue
        resolution = _first(video, "Resolution")

        def number(name: str, within: ET.Element | None) -> int:
            with contextlib.suppress(ValueError, OverflowError):     # "inf" and "1e999" overflow int()
                return max(0, min(int(float(_text(within, name) or 0)), MAX_NUMBER))
            return 0
        token = str(prof.get("token") or "")[:64]
        if not token:
            continue
        out.append({"token": token, "name": clean(_text(prof, "Name"), 40) or token,
                    "encoding": clean(_text(video, "Encoding"), 12).upper(),
                    "width": number("Width", resolution), "height": number("Height", resolution),
                    "fps": number("FrameRateLimit", _first(video, "RateControl"))})
    return out


def sub_stream(profiles: list[dict]) -> str:
    """The token of the stream AMPI takes by default: the smallest one at least SUB_STREAM_MIN_WIDTH wide (a camera's
    second stream, light to decode on a Raspberry Pi), else the largest there is."""
    if not profiles:
        return ""
    wide = [p for p in profiles if p["width"] >= SUB_STREAM_MIN_WIDTH]
    pick = min(wide, key=lambda p: p["width"] * p["height"]) if wide else \
        max(profiles, key=lambda p: p["width"] * p["height"])
    return pick["token"]


def stream_address(uri: str, device_host: str) -> str:
    """A stream address from the camera without user name and password in it (they are kept apart, masked), always on
    the camera's own host: ffmpeg sends the login to this host, so it is the device the user chose, whatever host
    (0.0.0.0, an old or second address, another device) the camera names. "" when it is no RTSP address, or one too
    long to be captured whole."""
    try:
        parts = urlsplit(str(uri or "").strip())
        port = parts.port               # a port that is no number or out of range raises here, not further down
    except ValueError:
        return ""
    device_host = str(device_host or "").strip().strip("[]").lower()
    if parts.scheme.lower() not in ("rtsp", "rtsps") or not parts.hostname or not device_host:
        return ""
    address = urlunsplit((parts.scheme.lower(), _netloc(device_host, port), parts.path or "/", parts.query, ""))
    return address if len(address) <= MAX_STREAM_ADDRESS else ""


async def read_streams(xaddr: str, user: str = "", password: str = "",
                       session: aiohttp.ClientSession | None = None) -> dict:
    """What the settings offer for a camera: {"profiles": [{…, "address"}], "choice": token}. Each profile carries its
    stream address; a profile whose address the camera does not give is left out, and so are those still unasked
    after STREAMS_S (a slow camera with many profiles would keep the page waiting for minutes). One HTTP session for
    all calls."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + STREAMS_S      # from the start: the setup calls count too
    own = session is None
    session = session or aiohttp.ClientSession()
    try:
        cam = Camera(xaddr, user, password, session)
        await cam.sync_clock()
        media = await cam.media_address()
        root = await cam.call(media, "<trt:GetProfiles/>")
        profiles = parse_profiles(root)
        if not profiles:
            raise OnvifError(tr("The camera names no video stream."))
        out = []
        for prof in profiles:
            if loop.time() > deadline:
                break
            try:
                address = await cam.stream_uri(media, prof["token"])
            except OnvifError as exc:
                log.debug("ONVIF stream address of %s: %s", prof["token"], exc)
                continue
            if address:
                out.append({**prof, "address": address})
    finally:
        if own:
            await session.close()
    if not out:
        raise OnvifError(tr("The camera gives no stream address."))
    return {"profiles": out, "choice": sub_stream(out)}
