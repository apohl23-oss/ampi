"""ONVIF network cameras (ampi/onvif.py): WS-Discovery parsing, UsernameToken signing,
stream addresses, and reading a (fake) camera over SOAP."""

import asyncio
import base64
import datetime as dt
import hashlib
import re
import socket

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ampi import discovery, onvif
from ampi.i18n import tr
from ampi.onvif import Camera, OnvifError


# --- helpers --------------------------------------------------------------------------------------------------------
def probe_match(types="dn:NetworkVideoTransmitter", scopes=None,
                xaddrs="http://192.0.2.60/onvif/device_service"):
    if scopes is None:
        scopes = ("onvif://www.onvif.org/type/video_encoder "
                  "onvif://www.onvif.org/name/Front_Door "
                  "onvif://www.onvif.org/hardware/IPC-1 "
                  "onvif://www.onvif.org/location/city")
    return (f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            f'xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
            f'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
            f'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
            f'<s:Header><a:Action s:mustUnderstand="true">'
            f'http://schemas.xmlsoap.org/ws/2005/04/discovery/ProbeMatch</a:Action>'
            f'<a:MessageID>uuid:11111111-2222-3333-4444-555555555555</a:MessageID>'
            f'<a:RelatesTo>uuid:aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee</a:RelatesTo>'
            f'<a:To s:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2004/08/addressing/anonymous</a:To>'
            f'</s:Header><s:Body><d:ProbeMatches><d:ProbeMatch>'
            f'<a:EndpointReference><a:Address>urn:uuid:11111111-2222-3333-4444-555555555555</a:Address>'
            f'</a:EndpointReference>'
            f'<d:Types>{types}</d:Types>'
            f'<d:Scopes>{scopes}</d:Scopes>'
            f'<d:XAddrs>{xaddrs}</d:XAddrs>'
            f'<d:MetadataVersion>1</d:MetadataVersion>'
            f'</d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>').encode()


def soap(body):
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" '
            'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
            'xmlns:tt="http://www.onvif.org/ver10/schema">'
            f'<s:Body>{body}</s:Body></s:Envelope>')


def profiles_root(entries):
    profs = "".join(
        f'<trt:Profiles token="{e["token"]}" fixed="false"><tt:Name>{e["token"]}</tt:Name>'
        f'<trt:VideoEncoderConfiguration><tt:Encoding>H264</tt:Encoding>'
        f'<trt:Resolution><tt:Width>{e["w"]}</tt:Width><tt:Height>{e["h"]}</tt:Height></trt:Resolution>'
        f'<trt:RateControl><tt:FrameRateLimit>25</tt:FrameRateLimit></trt:RateControl>'
        f'</trt:VideoEncoderConfiguration></trt:Profiles>' for e in entries)
    return onvif.parse_xml(soap(f'<trt:GetProfilesResponse>{profs}</trt:GetProfilesResponse>').encode())


# --- 1. probe_message -----------------------------------------------------------------------------------------------
def test_probe_message():
    msg = onvif.probe_message("my-message-id").decode()
    assert "dn:NetworkVideoTransmitter" in msg
    assert "http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe" in msg
    assert "<a:Action" in msg
    assert "my-message-id" in msg


def test_probe_message_generates_id():
    assert "uuid:" in onvif.probe_message().decode()


# --- 2. parse_xml -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("data", [
    b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY x "y">]><foo/>',
    b'<foo/><!ENTITY x "y">',
    b'<?xml version="1.0"?><!doctype foo><foo/>',
])
def test_parse_xml_refuses_doctype_and_entity(data):
    with pytest.raises(ValueError):
        onvif.parse_xml(data)


def test_parse_xml_refuses_entity_far_into_data():
    data = b"<foo>" + b"x" * 20000 + b"<!ENTITY x 'y'></foo>"
    with pytest.raises(ValueError):
        onvif.parse_xml(data)


@pytest.mark.parametrize("data", [b"", b"not xml at all", b"<foo>", b"<foo></bar>"])
def test_parse_xml_refuses_broken_xml(data):
    with pytest.raises(ValueError):
        onvif.parse_xml(data)


def test_parse_xml_accepts_plain_xml():
    root = onvif.parse_xml(b"<foo><bar>ok</bar></foo>")
    assert root.findtext("bar") == "ok"


# --- 3. parse_match ---------------------------------------------------------------------------------------------------
def test_parse_match_onvif_camera():
    cam = onvif.parse_match(probe_match(), "192.0.2.60")
    assert cam == {"name": "Front Door", "hardware": "IPC-1", "host": "192.0.2.60",
                   "xaddr": "http://192.0.2.60/onvif/device_service"}


def test_parse_match_percent_encoded_scope_decoded():
    data = probe_match(scopes="onvif://www.onvif.org/name/Front%20Door%20%26%20Porch "
                              "onvif://www.onvif.org/hardware/IPC%2D1")
    cam = onvif.parse_match(data, "192.0.2.60")
    assert cam["name"] == "Front Door & Porch"
    assert cam["hardware"] == "IPC-1"


def test_parse_match_second_interface_sender_host_wins():
    data = probe_match(xaddrs="http://192.0.2.61/onvif/device_service "
                              "http://192.0.2.60/onvif/device_service")
    cam = onvif.parse_match(data, "192.0.2.60")
    assert cam["host"] == "192.0.2.60"
    assert cam["xaddr"] == "http://192.0.2.60/onvif/device_service"


def test_parse_match_nas_is_none():
    # scopes carry no onvif:// scope and Types name no video transmitter
    data = probe_match(types="dn:NetworkService", scopes="upnp://uuid:abc",
                       xaddrs="http://192.0.2.70/service")
    assert onvif.parse_match(data, "192.0.2.70") is None


def test_parse_match_windows_is_none():
    data = probe_match(types="d:Computer", scopes="http://schemas.microsoft.com/x",
                       xaddrs="http://192.0.2.71/wsman")
    assert onvif.parse_match(data, "192.0.2.71") is None


def test_parse_match_xaddr_outside_home_network_is_none():
    data = probe_match(xaddrs="http://8.8.8.8/onvif/device_service")
    assert onvif.parse_match(data, "192.0.2.60") is None


def test_parse_match_oversized_datagram_is_none():
    data = probe_match() + b" " * onvif.MAX_DATAGRAM
    assert len(data) > onvif.MAX_DATAGRAM
    assert onvif.parse_match(data, "192.0.2.60") is None


def test_parse_match_doctype_is_none():
    data = b'<?xml version="1.0"?><!DOCTYPE foo><foo/>'
    assert onvif.parse_match(data, "192.0.2.60") is None
    # also a DOCTYPE on an otherwise camera-like answer
    data = probe_match().replace(b"<s:Envelope", b"<!DOCTYPE x><s:Envelope")
    assert onvif.parse_match(data, "192.0.2.60") is None


def test_parse_match_no_probe_match_is_none():
    data = probe_match().replace(b"ProbeMatch", b"ProbeMatchesX").replace(b"d:ProbeMatches", b"d:Other")
    assert onvif.parse_match(data, "192.0.2.60") is None
    assert onvif.parse_match(b"<foo/>", "192.0.2.60") is None


def test_parse_match_name_cleaned_and_cut():
    long_name = "N" * 200
    data = probe_match(scopes=f"onvif://www.onvif.org/name/%07{long_name}%07_end")
    cam = onvif.parse_match(data, "192.0.2.60")
    assert "\x07" not in cam["name"]
    assert len(cam["name"]) <= 60
    assert cam["name"].strip("N_ end") == "" or set(cam["name"]) <= set("N end_")


def test_parse_match_control_characters_cleaned():
    data = probe_match(scopes="onvif://www.onvif.org/name/%01Front%09Door%0bCam%1f")
    cam = onvif.parse_match(data, "192.0.2.60")
    assert all(ord(c) >= 32 for c in cam["name"])
    assert cam["name"] == "Front Door Cam"


# --- 4. find_cameras --------------------------------------------------------------------------------------------------
def test_find_cameras(monkeypatch):
    calls = []

    def fake_broadcast(probes, seconds, interfaces, size=4096):
        calls.append((probes, seconds, interfaces, size))
        return [
            (probe_match(scopes="onvif://www.onvif.org/name/Zebra onvif://www.onvif.org/hardware/IPC-Z",
                         xaddrs="http://192.0.2.60/onvif/device_service"), "192.0.2.60"),
            # second answer of the same camera (other interface name, same host)
            (probe_match(scopes="onvif://www.onvif.org/name/Zebra onvif://www.onvif.org/hardware/IPC-Z",
                         xaddrs="http://192.0.2.60/onvif/device_service"), "192.0.2.60"),
            (probe_match(scopes="onvif://www.onvif.org/name/Alpha onvif://www.onvif.org/hardware/IPC-A",
                         xaddrs="http://192.0.2.61/onvif/device_service"), "192.0.2.61"),
            # public sender: ignored
            (probe_match(scopes="onvif://www.onvif.org/name/Public onvif://www.onvif.org/hardware/IPC-P",
                         xaddrs="http://8.8.8.8/onvif/device_service"), "8.8.8.8"),
        ]

    monkeypatch.setattr(discovery, "_broadcast", fake_broadcast)
    result = asyncio.run(onvif.find_cameras(["192.0.2.2"], seconds=0.1))
    assert calls and calls[0][3] == onvif.MAX_DATAGRAM
    assert calls[0][2] == ["192.0.2.2"]
    assert [c["name"] for c in result] == ["Alpha", "Zebra"]
    assert len(result) == 2
    probes = calls[0][0]
    assert probes[0][1] == onvif.GROUP


# --- 5. device_address ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("given,expected", [
    ("192.0.2.60", "http://192.0.2.60/onvif/device_service"),
    ("http://192.0.2.60/", "http://192.0.2.60/onvif/device_service"),
    ("http://192.0.2.60", "http://192.0.2.60/onvif/device_service"),
    ("https://192.0.2.60/onvif/device_service", "https://192.0.2.60/onvif/device_service"),
    ("http://192.0.2.60/custom/path?x=1", "http://192.0.2.60/custom/path"),      # query and fragment dropped
    ("http://u:p@192.0.2.60/onvif/device_service#f", "http://192.0.2.60/onvif/device_service"),   # a login too
    ("ftp://x", ""),
    ("", ""),
    ("http://", ""),
    ("   ", ""),
])
def test_device_address(given, expected):
    assert onvif.device_address(given) == expected


# --- 6. password_digest ---------------------------------------------------------------------------------------------
def test_password_digest_published_example():
    nonce = base64.b64decode("LKqI6G/AikKCQrN0zqZFlg==")
    got = onvif.password_digest(nonce, "2010-09-16T07:50:45Z", "userpassword")
    expected = base64.b64encode(
        hashlib.sha1(nonce + b"2010-09-16T07:50:45Z" + b"userpassword").digest()).decode()
    assert got == expected
    assert got == "tuOSpGlFlIXsozq4HFNeeGeFLEI="


def test_password_digest_own_computation():
    nonce = b"0123456789abcdef"
    created, password = "2026-01-02T03:04:05Z", "s3cret!"
    expected = base64.b64encode(hashlib.sha1(
        nonce + created.encode() + password.encode()).digest()).decode()
    assert onvif.password_digest(nonce, created, password) == expected


# --- 7. envelope / _action --------------------------------------------------------------------------------------------
def test_envelope_with_user():
    data = onvif.envelope("<tds:GetCapabilities/>", 'a<&"', "pw").decode()
    assert "wsse:Security" in data
    assert "wsse:UsernameToken" in data
    assert "<wsse:Username>a&lt;&amp;&quot;</wsse:Username>" in data
    assert onvif.DIGEST in data
    assert "Password" in data and "Nonce" in data and "wsu:Created" in data
    # the digest in the envelope matches nonce+created+password
    nonce = base64.b64decode(re.search(r"<wsse:Nonce[^>]*>([^<]+)</wsse:Nonce>", data).group(1))
    created = re.search(r"<wsu:Created>([^<]+)</wsu:Created>", data).group(1)
    digest = re.search(r'<wsse:Password[^>]*>([^<]+)</wsse:Password>', data).group(1)
    assert digest == onvif.password_digest(nonce, created, "pw")


def test_envelope_without_user_has_no_security():
    data = onvif.envelope("<tds:GetCapabilities/>").decode()
    assert "Security" not in data
    assert "UsernameToken" not in data
    assert "<tds:GetCapabilities/>" in data


def test_action():
    assert onvif._action("<tds:GetCapabilities>") == onvif.NS["tds"] + "/GetCapabilities"
    assert onvif._action("<trt:GetProfiles/>") == onvif.NS["trt"] + "/GetProfiles"
    assert onvif._action("no-tag") == ""


# --- 8. stream_address ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("uri,host,expected", [
    ("rtsp://admin:pw@192.0.2.60:554/s1", "192.0.2.60", "rtsp://192.0.2.60:554/s1"),
    ("rtsp://192.0.2.60:554/s1", "192.0.2.60", "rtsp://192.0.2.60:554/s1"),
    ("rtsp://admin:pw@0.0.0.0:554/s1", "192.0.2.60", "rtsp://192.0.2.60:554/s1"),
    ("rtsp://127.0.0.1:554/s1", "192.0.2.60", "rtsp://192.0.2.60:554/s1"),
    ("rtsp://localhost:554/s1", "192.0.2.60", "rtsp://192.0.2.60:554/s1"),
    ("rtsp://8.8.8.8:554/s1", "192.0.2.60", "rtsp://192.0.2.60:554/s1"),
    ("rtsp://192.0.2.60:554/s1?transportmode=unicast&streamtype=udp", "192.0.2.60",
     "rtsp://192.0.2.60:554/s1?transportmode=unicast&streamtype=udp"),
    ("rtsps://192.0.2.60:322/s1", "192.0.2.60", "rtsps://192.0.2.60:322/s1"),
    ("RTSP://192.0.2.60:554/s1", "192.0.2.60", "rtsp://192.0.2.60:554/s1"),
    ("rtsp://0.0.0.0:554/s1", "fe80::1", "rtsp://[fe80::1]:554/s1"),
    ("rtsp://[::1]:554/s1", "::1", "rtsp://[::1]:554/s1"),
    ("http://192.0.2.60:554/s1", "192.0.2.60", ""),
    ("not a uri", "192.0.2.60", ""),
    ("", "192.0.2.60", ""),
    ("rtsp://", "192.0.2.60", ""),
])
def test_stream_address(uri, host, expected):
    assert onvif.stream_address(uri, host) == expected


@pytest.mark.parametrize("uri", ["rtsp://192.0.2.60:bad/s1", "rtsp://192.0.2.60:99999/s1"])
def test_stream_address_invalid_port_is_empty(uri):
    # a camera's odd port costs that stream address, not the whole lookup (read_streams catches only OnvifError)
    assert onvif.stream_address(uri, "192.0.2.60") == ""


# --- 9. parse_profiles + sub_stream -----------------------------------------------------------------------------------
def test_parse_profiles_and_sub_stream_choice():
    root = profiles_root([{"token": "main", "w": 2560, "h": 1440},
                          {"token": "sub", "w": 640, "h": 360},
                          {"token": "small", "w": 320, "h": 240}])
    profs = onvif.parse_profiles(root)
    assert [p["token"] for p in profs] == ["main", "sub", "small"]
    assert profs[1]["width"] == 640 and profs[1]["height"] == 360
    assert profs[1]["encoding"] == "H264"
    assert onvif.sub_stream(profs) == "sub"


def test_sub_stream_all_narrower_than_640_picks_largest():
    profs = [{"token": "a", "width": 320, "height": 240},
             {"token": "b", "width": 640 - 1, "height": 360},
             {"token": "c", "width": 160, "height": 120}]
    assert onvif.sub_stream(profs) == "b"


def test_sub_stream_empty():
    assert onvif.sub_stream([]) == ""


def test_parse_profiles_skips_incomplete_and_caps():
    body = ('<trt:GetProfilesResponse>'
            '<trt:Profiles token="notoken-video"><tt:Name>x</tt:Name></trt:Profiles>'
            '<trt:Profiles><trt:VideoEncoderConfiguration><tt:Encoding>H264</tt:Encoding>'
            '<trt:Resolution><tt:Width>640</tt:Width><tt:Height>360</tt:Height></trt:Resolution>'
            '</trt:VideoEncoderConfiguration></trt:Profiles>'
            + "".join(
                f'<trt:Profiles token="p{i}"><trt:VideoEncoderConfiguration><tt:Encoding>H265</tt:Encoding>'
                f'<trt:Resolution><tt:Width>{640+i}</tt:Width><tt:Height>360</tt:Height></trt:Resolution>'
                f'</trt:VideoEncoderConfiguration></trt:Profiles>'
                for i in range(onvif.MAX_PROFILES + 5))
            + '</trt:GetProfilesResponse>')
    profs = onvif.parse_profiles(onvif.parse_xml(soap(body).encode()))
    assert len(profs) == onvif.MAX_PROFILES
    assert all(p["token"] for p in profs)


# --- 10. Camera refuses outside addresses ----------------------------------------------------------------------------
@pytest.mark.parametrize("xaddr", ["http://8.8.8.8/onvif/device_service", ""])
def test_camera_outside_home_network_refused(xaddr):
    with pytest.raises(OnvifError) as exc:
        Camera(xaddr)
    assert str(exc.value) == tr("AMPI only asks cameras in the home network.")


def test_camera_inside_home_network_ok():
    Camera("http://192.0.2.60/onvif/device_service", "u", "p")
    Camera("http://127.0.0.1:1234/onvif/device_service")


# --- fake ONVIF camera (aiohttp on 127.0.0.1) -----------------------------------------------------------------------
class FakeCamera:
    def __init__(self):
        self.requests = []          # (path, body text)
        self.mode = "ok"            # see handler branches
        self.fail_tokens = set()
        self.clock_offset = dt.timedelta(hours=2)
        self.media_xaddr = None     # None -> same server /onvif/media
        self.profiles = [("main", 1920, 1080), ("sub", 640, 360)]
        self.redirect_hits = 0

    async def handler(self, request):
        body = await request.text()
        self.requests.append((request.path, body))
        origin = f"http://{request.host}"
        if "/redirect-target" in request.path:
            self.redirect_hits += 1
            return web.Response(text="you should not be here", status=200)
        if self.mode == "redirect":
            raise web.HTTPFound(f"{origin}/redirect-target")
        if self.mode == "http401" and "GetSystemDateAndTime" not in body:
            return web.Response(text="auth required", status=401)
        if self.mode == "http500":
            return web.Response(text="boom", status=500)
        # SOAP fault modes apply to signed calls (not the unsigned clock sync)
        def fault(code_value, text):
            return web.Response(
                text=soap(f'<s:Fault><s:Code><s:Value>{code_value}</s:Value></s:Code>'
                          f'<s:Reason><s:Text>{text}</s:Text></s:Reason></s:Fault>'),
                status=400, content_type="application/soap+xml")
        if self.mode == "fault-notauthorized" and "GetSystemDateAndTime" not in body:
            return fault("ter:NotAuthorized", "Unauthorized user")
        if self.mode == "fault-other" and "GetCapabilities" in body:
            return fault("s:Sender", "Broken thing")

        if "GetSystemDateAndTime" in body:
            now = dt.datetime.now(dt.timezone.utc) + self.clock_offset
            inner = (f'<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime><tds:UTCDateTime>'
                     f'<tt:Year>{now.year}</tt:Year><tt:Month>{now.month}</tt:Month><tt:Day>{now.day}</tt:Day>'
                     f'<tt:Hour>{now.hour}</tt:Hour><tt:Minute>{now.minute}</tt:Minute>'
                     f'<tt:Second>{now.second}</tt:Second></tds:UTCDateTime></tds:SystemDateAndTime>'
                     f'</tds:GetSystemDateAndTimeResponse>')
            return web.Response(text=soap(inner), content_type="application/soap+xml")
        if "GetCapabilities" in body:
            media = self.media_xaddr or f"{origin}/onvif/media"
            inner = (f'<tds:GetCapabilitiesResponse><tds:Capabilities>'
                     f'<tt:Media><tt:XAddr>{media}</tt:XAddr></tt:Media>'
                     f'</tds:Capabilities></tds:GetCapabilitiesResponse>')
            return web.Response(text=soap(inner), content_type="application/soap+xml")
        if "GetProfiles" in body:
            if self.mode == "no-profiles":
                inner = '<trt:GetProfilesResponse></trt:GetProfilesResponse>'
            else:
                profs = "".join(
                    f'<trt:Profiles token="{tok}"><tt:Name>{tok}</tt:Name>'
                    f'<trt:VideoEncoderConfiguration><tt:Encoding>H264</tt:Encoding>'
                    f'<trt:Resolution><tt:Width>{w}</tt:Width><tt:Height>{h}</tt:Height></trt:Resolution>'
                    f'<trt:RateControl><tt:FrameRateLimit>25</tt:FrameRateLimit></trt:RateControl>'
                    f'</trt:VideoEncoderConfiguration></trt:Profiles>' for tok, w, h in self.profiles)
                inner = f'<trt:GetProfilesResponse>{profs}</trt:GetProfilesResponse>'
            return web.Response(text=soap(inner), content_type="application/soap+xml")
        if "GetStreamUri" in body:
            m = re.search(r"ProfileToken>([^<]+)<", body)
            token = m.group(1) if m else ""
            if token in self.fail_tokens or self.mode == "all-stream-fail":
                return fault("s:Sender", "No stream for you")
            inner = (f'<trt:GetStreamUriResponse><trt:MediaUri><tt:Uri>'
                     f'rtsp://admin:pw@0.0.0.0:554/{token}</tt:Uri></trt:MediaUri></trt:GetStreamUriResponse>')
            return web.Response(text=soap(inner), content_type="application/soap+xml")
        return web.Response(text=soap("<x/>"), content_type="application/soap+xml")


async def start_fake(cam):
    app = web.Application()
    app.router.add_post("/onvif/device_service", cam.handler)
    app.router.add_post("/onvif/media", cam.handler)
    app.router.add_get("/onvif/device_service", cam.handler)
    app.router.add_get("/redirect-target", cam.handler)
    app.router.add_post("/redirect-target", cam.handler)
    server = TestServer(app, host="127.0.0.1", port=0)
    await server.start_server()
    return server


def run_with_fake(cam, fn):
    async def runner():
        server = await start_fake(cam)
        try:
            xaddr = str(server.make_url("/onvif/device_service"))
            return await fn(xaddr, server)
        finally:
            await server.close()
    return asyncio.run(runner())


def test_read_streams_happy_and_signing():
    cam = FakeCamera()
    seen = {}

    async def check(xaddr, server):
        result = await onvif.read_streams(xaddr, "admin", "secret")
        port = server.port
        assert [p["token"] for p in result["profiles"]] == ["main", "sub"]
        assert [p["address"] for p in result["profiles"]] == [
            f"rtsp://127.0.0.1:554/main", f"rtsp://127.0.0.1:554/sub"]
        assert all("admin" not in p["address"] and "pw@" not in p["address"]
                   for p in result["profiles"])
        assert result["choice"] == "sub"
        seen["requests"] = list(cam.requests)
        seen["port"] = port
        return result

    run_with_fake(cam, check)
    # GetSystemDateAndTime unsigned
    clock = [b for _, b in seen["requests"] if "GetSystemDateAndTime" in b]
    assert clock and all("UsernameToken" not in b and "Security" not in b for b in clock)
    # signed calls carry admin + correct digest for the camera's (offset) clock
    signed = [b for _, b in seen["requests"] if "GetSystemDateAndTime" not in b]
    assert signed
    cam_now = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)
    for body in signed:
        user = re.search(r"<wsse:Username>([^<]+)</wsse:Username>", body).group(1)
        assert user == "admin"
        nonce = base64.b64decode(re.search(r"<wsse:Nonce[^>]*>([^<]+)</wsse:Nonce>", body).group(1))
        created = re.search(r"<wsu:Created>([^<]+)</wsu:Created>", body).group(1)
        digest = re.search(r"<wsse:Password[^>]*>([^<]+)</wsse:Password>", body).group(1)
        assert digest == onvif.password_digest(nonce, created, "secret")
        created_dt = dt.datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        assert abs((created_dt - cam_now).total_seconds()) < 120


# --- 12. errors from the fake camera ----------------------------------------------------------------------------------
def expect_error(cam, message, monkeypatch=None, mutate=None):
    async def check(xaddr, server):
        if mutate:
            mutate(cam, xaddr, server)
        with pytest.raises(OnvifError) as exc:
            await onvif.read_streams(xaddr, "admin", "secret")
        assert str(exc.value) == message
        return True
    run_with_fake(cam, check)


def test_error_fault_not_authorized():
    cam = FakeCamera(); cam.mode = "fault-notauthorized"
    expect_error(cam, tr("The camera refused the user name or password."))


def test_error_http401_non_xml():
    cam = FakeCamera(); cam.mode = "http401"
    expect_error(cam, tr("The camera refused the user name or password."))


def test_error_http500_non_xml():
    cam = FakeCamera(); cam.mode = "http500"
    expect_error(cam, tr("The camera's answer is no ONVIF answer (HTTP {status}).", status=500))


def test_error_other_fault():
    cam = FakeCamera(); cam.mode = "fault-other"
    expect_error(cam, tr("The camera refused the request: {reason}", reason="s:Sender Broken thing"))


def test_error_answer_too_large(monkeypatch):
    monkeypatch.setattr(onvif, "MAX_ANSWER", 16)
    cam = FakeCamera()
    expect_error(cam, tr("The camera's answer is too large."))


def test_error_closed_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    async def check():
        with pytest.raises(OnvifError) as exc:
            await onvif.read_streams(f"http://127.0.0.1:{port}/onvif/device_service")
        assert str(exc.value) == tr("The camera does not answer at this address.")
    asyncio.run(check())


def test_error_no_profiles():
    cam = FakeCamera(); cam.mode = "no-profiles"
    expect_error(cam, tr("The camera names no video stream."))


def test_error_all_stream_uris_fail():
    cam = FakeCamera(); cam.mode = "all-stream-fail"
    expect_error(cam, tr("The camera gives no stream address."))


def test_error_one_stream_uri_fails_profile_left_out():
    cam = FakeCamera(); cam.fail_tokens = {"main"}

    async def check(xaddr, server):
        result = await onvif.read_streams(xaddr, "admin", "secret")
        assert [p["token"] for p in result["profiles"]] == ["sub"]
        assert result["choice"] == "sub"
    run_with_fake(cam, check)


def test_media_xaddr_on_another_host_is_asked_on_the_camera_itself():
    # a camera naming another device (or the internet) for its media service: AMPI asks the camera itself, same port
    cam = FakeCamera()

    async def check(xaddr, server):
        for other in ("8.8.8.8", "192.0.2.99"):
            cam.requests.clear()
            cam.media_xaddr = f"http://{other}:{server.port}/onvif/media"
            result = await onvif.read_streams(xaddr, "admin", "secret")
            assert result["choice"] == "sub"
            assert any(path == "/onvif/media" and "GetProfiles" in body for path, body in cam.requests)
    run_with_fake(cam, check)


def test_a_signed_call_to_another_host_is_refused():
    async def check():
        cam = Camera("http://192.0.2.60/onvif/device_service", "admin", "secret")
        with pytest.raises(OnvifError) as exc:
            await cam.call("http://192.0.2.99/onvif/media", "<trt:GetProfiles/>")
        assert str(exc.value) == tr("AMPI only follows addresses on the camera itself.")
    asyncio.run(check())


def test_redirect_not_followed():
    cam = FakeCamera(); cam.mode = "redirect"
    expect_error(cam, tr("The camera's answer is no ONVIF answer (HTTP {status}).", status=302))
    assert cam.redirect_hits == 0
