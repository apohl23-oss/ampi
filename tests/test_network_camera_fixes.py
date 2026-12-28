"""Regression tests for the review of the network cameras (ONVIF, RTSP): each test pins one fixed behaviour, grouped
by defect: the saved password's binding, the camera's own host, hostile answers, typed addresses, discovery, the
streams' deadline, logins in addresses and the capture registry."""

import asyncio
import copy

import pytest

from ampi import config, discovery, local_camera, onvif
from ampi.onvif import Camera, OnvifError


@pytest.fixture(autouse=True)
def clear_cameras():
    local_camera.CAMERAS.clear()
    yield
    local_camera.CAMERAS.clear()


# --- 1. Saved camera password is bound to the camera host on save ---------------------------------------------------
OLD1 = {"printers": [{"id": "p1", "camera_url": "rtsp://192.0.2.60:554/s1", "camera_password": "geheim",
                      "access_code": "1234", "host": "192.0.2.60"}]}


def restore1(new_printer, old=OLD1):
    new = {"printers": [new_printer]}
    return config.restore_secrets(copy.deepcopy(new), copy.deepcopy(old))["printers"][0]


# 1: a MASK camera password is restored only for the saved camera's own host
@pytest.mark.parametrize("url", ["rtsp://192.0.2.60:8554/other", "rtsp://192.0.2.60/s1",
                                 "rtsp://192.0.2.60:554/s1"])
def test_1_mask_camera_password_restored_for_same_host(url):
    out = restore1({"id": "p1", "camera_url": url, "camera_password": config.MASK})
    assert out["camera_password"] == "geheim"


# 1: host comparison for the saved camera password ignores case for names
def test_1_mask_camera_password_restored_for_same_named_host_other_case():
    old = {"printers": [{"id": "p1", "camera_url": "rtsp://cam.local:554/s1", "camera_password": "geheim"}]}
    out = restore1({"id": "p1", "camera_url": "rtsp://CAM.local/s1", "camera_password": config.MASK}, old)
    assert out["camera_password"] == "geheim"


# 1: a MASK camera password for another host (or no address) is dropped, not restored
@pytest.mark.parametrize("url", ["rtsp://192.0.2.61/s1", ""])
def test_1_mask_camera_password_dropped_for_other_or_empty_host(url):
    out = restore1({"id": "p1", "camera_url": url, "camera_password": config.MASK})
    assert out["camera_password"] == ""


# 1: other secrets (access_code) are still restored by printer id even when the host changed
def test_1_access_code_mask_still_restored_after_host_change():
    out = restore1({"id": "p1", "host": "192.0.2.61", "camera_url": "rtsp://192.0.2.61/s1",
                    "access_code": config.MASK, "camera_password": config.MASK})
    assert out["access_code"] == "1234"
    assert out["camera_password"] == ""


# 1: a typed (non-MASK) camera password is kept whatever the address
def test_1_typed_camera_password_kept_for_other_host():
    out = restore1({"id": "p1", "camera_url": "rtsp://192.0.2.61/s1", "camera_password": "typed"})
    assert out["camera_password"] == "typed"


# --- 2. ONVIF follow-up calls stay on the camera's own host -------------------------------------------------------
def soap2(body):
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" '
            'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
            'xmlns:tt="http://www.onvif.org/ver10/schema">'
            f'<s:Body>{body}</s:Body></s:Envelope>')


def capabilities_root(media_xaddr):
    inner = ""
    if media_xaddr is not None:
        inner = f'<tt:Media><tt:XAddr>{media_xaddr}</tt:XAddr></tt:Media>'
    body = f'<tds:GetCapabilitiesResponse><tds:Capabilities>{inner}</tds:Capabilities></tds:GetCapabilitiesResponse>'
    return onvif.parse_xml(soap2(body).encode())


def camera_with_media(monkeypatch, xaddr, media_xaddr):
    async def fake_call(self, url, body, signed=True):
        return capabilities_root(media_xaddr)
    monkeypatch.setattr(Camera, "call", fake_call)
    return Camera(xaddr)


# 2: media_address replaces a foreign host with the device host, keeping port and path
def test_2_media_address_replaces_foreign_host_keeps_port_and_path(monkeypatch):
    cam = camera_with_media(monkeypatch, "http://192.0.2.60/onvif/device_service",
                            "http://192.0.2.99:8080/onvif/media")
    assert asyncio.run(cam.media_address()) == "http://192.0.2.60:8080/onvif/media"


# 2: media_address returns the device host's own address unchanged
def test_2_media_address_keeps_own_host(monkeypatch):
    cam = camera_with_media(monkeypatch, "http://192.0.2.60/onvif/device_service",
                            "http://192.0.2.60:8080/onvif/media")
    assert asyncio.run(cam.media_address()) == "http://192.0.2.60:8080/onvif/media"


# 2: media_address falls back to the device address when the camera names none
def test_2_media_address_falls_back_to_device_address(monkeypatch):
    cam = camera_with_media(monkeypatch, "http://192.0.2.60/onvif/device_service", None)
    assert asyncio.run(cam.media_address()) == "http://192.0.2.60/onvif/device_service"


# 2: call() to another host raises OnvifError before any network contact
def test_2_call_to_foreign_host_raises_before_network(monkeypatch):
    class NoNetwork:
        def post(self, *args, **kwargs):
            raise AssertionError("session.post must not be called for a foreign host")
    cam = Camera("http://192.0.2.60/onvif/device_service", session=NoNetwork())
    with pytest.raises(OnvifError):
        asyncio.run(cam.call("http://192.0.2.99/onvif/media", "<trt:GetProfiles/>"))


# 2: for an IPv6 device, media_address puts the foreign host onto the device's IPv6 host
def test_2_media_address_ipv6_device(monkeypatch):
    cam = camera_with_media(monkeypatch, "http://[fe80::1]/onvif/device_service", "http://192.0.2.99/x")
    assert asyncio.run(cam.media_address()) == "http://[fe80::1]/x"


# --- 3. Stream addresses keep only the device host ----------------------------------------------------------------
# 3: stream_address replaces another private host with the device host
def test_3_stream_address_replaces_other_private_host():
    assert onvif.stream_address("rtsp://192.0.2.99:554/s1", "192.0.2.60") == "rtsp://192.0.2.60:554/s1"


# 3: stream_address replaces a foreign IPv6 host with the (IPv4) device host
def test_3_stream_address_replaces_foreign_ipv6_host():
    assert onvif.stream_address("rtsp://[fd00::5]:554/s1", "192.0.2.60") == "rtsp://192.0.2.60:554/s1"


# 3: stream_address keeps the device host's own address unchanged
def test_3_stream_address_keeps_own_host():
    assert onvif.stream_address("rtsp://192.0.2.60/s1", "192.0.2.60") == "rtsp://192.0.2.60/s1"


# 3: stream_address host comparison ignores case for names
def test_3_stream_address_host_comparison_ignores_case():
    out = onvif.stream_address("rtsp://CAM.local/s1", "cam.local")
    assert out.lower() == "rtsp://cam.local/s1"


# 3: an IPv6 device host is bracketed in the rebuilt stream address
def test_3_stream_address_ipv6_device_host_bracketed():
    assert onvif.stream_address("rtsp://192.0.2.99/s1", "fe80::1") == "rtsp://[fe80::1]/s1"


# 3: a stream address longer than MAX_ADDRESS after rebuilding is left out (""), never cut
def test_3_stream_address_over_max_address_is_empty():
    uri = "rtsp://192.0.2.99:554/" + "a" * local_camera.MAX_ADDRESS
    assert len(uri) > local_camera.MAX_ADDRESS
    assert onvif.stream_address(uri, "192.0.2.60") == ""
    assert onvif.MAX_STREAM_ADDRESS == local_camera.MAX_ADDRESS      # what is offered is what is captured


# --- 4. Hostile numbers do not crash ------------------------------------------------------------------------------
def profiles_root4(width="640", height="360", fps="25"):
    body = ('<trt:GetProfilesResponse>'
            '<trt:Profiles token="p1"><tt:Name>p1</tt:Name>'
            '<trt:VideoEncoderConfiguration><tt:Encoding>H264</tt:Encoding>'
            f'<trt:Resolution><tt:Width>{width}</tt:Width><tt:Height>{height}</tt:Height></trt:Resolution>'
            f'<trt:RateControl><tt:FrameRateLimit>{fps}</tt:FrameRateLimit></trt:RateControl>'
            '</trt:VideoEncoderConfiguration></trt:Profiles></trt:GetProfilesResponse>')
    return onvif.parse_xml(soap2(body).encode())


# 4: hostile Width values (1e999/inf/-5/huge) never raise and land in 0..100000 (inf->0, negative->0, huge->100000)
@pytest.mark.parametrize("given,expected", [("1e999", 0), ("inf", 0), ("-5", 0), ("99999999999", 100000)])
def test_4_hostile_width_does_not_crash(given, expected):
    profs = onvif.parse_profiles(profiles_root4(width=given))
    assert len(profs) == 1
    assert profs[0]["width"] == expected
    assert 0 <= profs[0]["width"] <= 100000


# 4: hostile Height values never raise and land in 0..100000
@pytest.mark.parametrize("given", ["1e999", "inf", "-5", "99999999999"])
def test_4_hostile_height_does_not_crash(given):
    profs = onvif.parse_profiles(profiles_root4(height=given))
    assert len(profs) == 1
    assert 0 <= profs[0]["height"] <= 100000


# 4: hostile FrameRateLimit values never raise and land in 0..100000
@pytest.mark.parametrize("given", ["1e999", "inf", "-5", "99999999999"])
def test_4_hostile_framerate_does_not_crash(given):
    profs = onvif.parse_profiles(profiles_root4(fps=given))
    assert len(profs) == 1
    assert 0 <= profs[0]["fps"] <= 100000


# --- 5. XML in other encodings is refused -------------------------------------------------------------------------
ENTITY_DOC = '<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>'


# 5: a UTF-16LE document with BOM and an entity definition is refused
def test_5_parse_xml_refuses_utf16le_with_bom_and_entity():
    data = b"\xff\xfe" + ENTITY_DOC.encode("utf-16-le")
    with pytest.raises(ValueError):
        onvif.parse_xml(data)


# 5: a UTF-16BE document with BOM and an entity definition is refused
def test_5_parse_xml_refuses_utf16be_with_bom_and_entity():
    data = b"\xfe\xff" + ENTITY_DOC.encode("utf-16-be")
    with pytest.raises(ValueError):
        onvif.parse_xml(data)


# 5: any data containing a NUL byte is refused
@pytest.mark.parametrize("data", [b"<x>ok</x>\x00", b"\x00<x>ok</x>", b"<x>a\x00b</x>"])
def test_5_parse_xml_refuses_nul_byte(data):
    with pytest.raises(ValueError):
        onvif.parse_xml(data)


# 5: an XML declaration naming UTF-16 is refused
@pytest.mark.parametrize("enc", ["UTF-16", "utf-16", "cp037"])
def test_5_parse_xml_refuses_disallowed_declared_encoding(enc):
    data = f'<?xml version="1.0" encoding="{enc}"?><x>ok</x>'.encode()
    with pytest.raises(ValueError):
        onvif.parse_xml(data)


# 5: plain UTF-8 (with/without BOM) and utf-8/US-ASCII/ISO-8859-1 declarations still parse
@pytest.mark.parametrize("data", [
    b"<x><y>ok</y></x>",
    b"\xef\xbb\xbf<x><y>ok</y></x>",
    b'<?xml version="1.0" encoding="utf-8"?><x><y>ok</y></x>',
    b'<?xml version="1.0" encoding="US-ASCII"?><x><y>ok</y></x>',
    b'<?xml version="1.0" encoding="ISO-8859-1"?><x><y>ok</y></x>',
])
def test_5_parse_xml_still_parses_allowed_encodings(data):
    root = onvif.parse_xml(data)
    assert root.findtext("y") == "ok"


# --- 6. Typed device addresses are cleaned ------------------------------------------------------------------------
# 6: device_address drops userinfo, query and fragment
def test_6_device_address_strips_userinfo_query_fragment():
    assert onvif.device_address("http://u:p@192.0.2.5/onvif/device_service?x=1#f") == \
        "http://192.0.2.5/onvif/device_service"


# 6: device_address refuses an invalid port
def test_6_device_address_invalid_port_is_empty():
    assert onvif.device_address("http://192.0.2.5:99999/x") == ""


# 6: a bare IPv6 address (bracketed or not) gets an http device_service address
@pytest.mark.parametrize("given", ["fe80::1", "[fe80::1]"])
def test_6_device_address_bare_ipv6(given):
    assert onvif.device_address(given) == "http://[fe80::1]/onvif/device_service"


# 6: a bare host:port gets an http device_service address on that port
def test_6_device_address_bare_host_with_port():
    assert onvif.device_address("192.0.2.5:8080") == "http://192.0.2.5:8080/onvif/device_service"


# 6: unchanged cases: bare host, empty text and a non-http scheme
@pytest.mark.parametrize("given,expected", [("192.0.2.5", "http://192.0.2.5/onvif/device_service"),
                                            ("", ""), ("ftp://192.0.2.5", "")])
def test_6_device_address_unchanged_cases(given, expected):
    assert onvif.device_address(given) == expected


# --- 7. Every ProbeMatch of one answer counts ---------------------------------------------------------------------
def discovery_answer7(matches):
    """matches: list of (xaddr, name). One WS-Discovery answer with one ProbeMatch per entry (shape copied
    from tests/test_onvif.py's probe_match builder)."""
    parts = "".join(
        '<d:ProbeMatch><a:EndpointReference><a:Address>urn:uuid:x</a:Address></a:EndpointReference>'
        '<d:Types>dn:NetworkVideoTransmitter</d:Types>'
        f'<d:Scopes>onvif://www.onvif.org/name/{name} onvif://www.onvif.org/hardware/IPC-1</d:Scopes>'
        f'<d:XAddrs>{xaddr}</d:XAddrs><d:MetadataVersion>1</d:MetadataVersion></d:ProbeMatch>'
        for xaddr, name in matches)
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
            'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
            'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
            '<s:Header><a:Action s:mustUnderstand="true">'
            'http://schemas.xmlsoap.org/ws/2005/04/discovery/ProbeMatch</a:Action></s:Header>'
            f'<s:Body><d:ProbeMatches>{parts}</d:ProbeMatches></s:Body></s:Envelope>').encode()


TWO_MATCHES = [("http://192.0.2.60/onvif/device_service", "Cam60"),
               ("http://192.0.2.61/onvif/device_service", "Cam61")]


# 7: parse_matches returns one entry per ProbeMatch, parse_match still returns the first
def test_7_parse_matches_returns_every_probe_match():
    data = discovery_answer7(TWO_MATCHES)
    entries = onvif.parse_matches(data, "192.0.2.60")
    assert [e["host"] for e in entries] == ["192.0.2.60", "192.0.2.61"]
    assert onvif.parse_match(data, "192.0.2.60") == entries[0]


# 7: find_cameras lists both cameras from a single two-ProbeMatch answer
def test_7_find_cameras_lists_every_probe_match(monkeypatch):
    data = discovery_answer7(TWO_MATCHES)

    def fake_broadcast(probes, seconds, interfaces, size=4096):
        return [(data, "192.0.2.60")]
    monkeypatch.setattr(discovery, "_broadcast", fake_broadcast)
    monkeypatch.setattr(discovery, "local_sender", lambda sender: True)
    result = asyncio.run(onvif.find_cameras(["192.0.2.2"], seconds=0.1))
    assert sorted(c["host"] for c in result) == ["192.0.2.60", "192.0.2.61"]


# --- 8. One session and an overall deadline for reading streams ---------------------------------------------------
class FakeSession:
    instances = 0
    closed = 0

    def __init__(self, *args, **kwargs):
        type(self).instances += 1

    async def close(self):
        type(self).closed += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()


def reset_fake_session():
    FakeSession.instances = 0
    FakeSession.closed = 0


def patch_camera_call(monkeypatch, tokens=("main", "sub"), stream_sleep=0.0, stream_calls=None, fail_on=None):
    async def fake_call(self, url, body, signed=True):
        if fail_on and fail_on in body:
            raise OnvifError("fake camera error")
        if "GetSystemDateAndTime" in body:
            return onvif.parse_xml(b"<root/>")
        if "GetCapabilities" in body:
            return capabilities_root("http://192.0.2.60/onvif/media")
        if "GetStreamUri" in body:
            if stream_calls is not None:
                stream_calls.append(body)
            if stream_sleep:
                await asyncio.sleep(stream_sleep)
            inner = ('<trt:GetStreamUriResponse><trt:MediaUri><tt:Uri>'
                     'rtsp://192.0.2.60:554/s1</tt:Uri></trt:MediaUri></trt:GetStreamUriResponse>')
            return onvif.parse_xml(soap2(inner).encode())
        if "GetProfiles" in body:
            profs = "".join(
                f'<trt:Profiles token="{t}"><tt:Name>{t}</tt:Name>'
                '<trt:VideoEncoderConfiguration><tt:Encoding>H264</tt:Encoding>'
                '<trt:Resolution><tt:Width>640</tt:Width><tt:Height>360</tt:Height></trt:Resolution>'
                '<trt:RateControl><tt:FrameRateLimit>25</tt:FrameRateLimit></trt:RateControl>'
                f'</trt:VideoEncoderConfiguration></trt:Profiles>' for t in tokens)
            return onvif.parse_xml(soap2(f'<trt:GetProfilesResponse>{profs}</trt:GetProfilesResponse>').encode())
        return onvif.parse_xml(b"<root/>")
    monkeypatch.setattr(Camera, "call", fake_call)


def patch_client_session(monkeypatch):
    reset_fake_session()
    monkeypatch.setattr(onvif.aiohttp, "ClientSession", FakeSession)


# 8: read_streams without a session creates exactly one ClientSession for the whole operation and closes it
def test_8_read_streams_uses_one_session_and_closes_it(monkeypatch):
    patch_client_session(monkeypatch)
    patch_camera_call(monkeypatch)
    result = asyncio.run(onvif.read_streams("http://192.0.2.60/onvif/device_service", "u", "p"))
    assert [p["token"] for p in result["profiles"]] == ["main", "sub"]
    assert FakeSession.instances == 1
    assert FakeSession.closed >= 1


# 8: the one session of read_streams is closed also when the camera raises OnvifError
def test_8_read_streams_closes_session_when_camera_raises(monkeypatch):
    patch_client_session(monkeypatch)
    patch_camera_call(monkeypatch, fail_on="GetCapabilities")
    with pytest.raises(OnvifError):
        asyncio.run(onvif.read_streams("http://192.0.2.60/onvif/device_service", "u", "p"))
    assert FakeSession.instances == 1
    assert FakeSession.closed >= 1


# 8: the overall STREAMS_S deadline stops read_streams from asking every profile (at most two of five asked)
def test_8_read_streams_deadline_asks_at_most_two_of_five(monkeypatch):
    patch_client_session(monkeypatch)
    # The deadline counts from the start, setup calls included: it must leave a slow CI machine (Windows on
    # GitHub took over 50 ms before the first stream call) time for the first stream call, and two calls must
    # still overrun it
    monkeypatch.setattr(onvif, "STREAMS_S", 0.5, raising=False)
    asked = []
    patch_camera_call(monkeypatch, tokens=("p1", "p2", "p3", "p4", "p5"), stream_sleep=0.4, stream_calls=asked)
    result = asyncio.run(onvif.read_streams("http://192.0.2.60/onvif/device_service", "u", "p"))
    assert 1 <= len(asked) <= 2
    assert len(result["profiles"]) == len(asked)


# --- 9. A login in an rtsp address moves into the sign-in fields --------------------------------------------------
def normalize9(**changes):
    data = {"id": "drucker1", "name": "Drucker 1", "type": "moonraker", "host": "192.168.1.50"}
    data.update(changes)
    return config.normalize_printer(data, set())


# 9: an rtsp login moves (percent-decoded) into camera_user/camera_password and leaves the address
def test_9_rtsp_login_moves_into_sign_in_fields():
    out = normalize9(camera_url="rtsp://alice:s%40cret@192.0.2.60:554/s1")
    assert out["camera_url"] == "rtsp://192.0.2.60:554/s1"
    assert out["camera_user"] == "alice"
    assert out["camera_password"] == "s@cret"


# 9: explicit sign-in fields win over an rtsp login in the address, and the address still loses its login
def test_9_explicit_sign_in_fields_win_over_rtsp_login():
    out = normalize9(camera_url="rtsp://alice:s%40cret@192.0.2.60:554/s1",
                     camera_user="bob", camera_password="pw")
    assert out["camera_url"] == "rtsp://192.0.2.60:554/s1"
    assert out["camera_user"] == "bob"
    assert out["camera_password"] == "pw"


# 9: the same login move applies to rtsps addresses, including an IPv6 host
@pytest.mark.parametrize("given,expected", [
    ("rtsps://alice:s%40cret@192.0.2.60:554/s1", "rtsps://192.0.2.60:554/s1"),
    ("rtsp://a:b@[fe80::1]/s", "rtsp://[fe80::1]/s"),
])
def test_9_rtsps_and_ipv6_login_moves(given, expected):
    out = normalize9(camera_url=given)
    assert out["camera_url"] == expected


# 9: an http login in the address is left exactly as it is (only rtsp/rtsps move)
def test_9_http_login_in_address_is_left_alone():
    out = normalize9(camera_url="http://u:p@192.0.2.60/snap.jpg")
    assert out["camera_url"] == "http://u:p@192.0.2.60/snap.jpg"
    assert "camera_user" not in out and "camera_password" not in out


# --- 10. The capture registry keys a logged-in stream by its login ------------------------------------------------
# 10: after _forget, _start re-registers a logged-in stream under its login key, not the bare-address key
def test_10_restart_after_forget_reregisters_logged_in_stream_by_login():
    addr = "rtsp://192.0.2.60/s1"
    cam = local_camera.camera(addr, "admin", "pw")

    async def fake_capture():
        return None
    cam._capture = fake_capture

    async def scenario():
        local_camera._forget(cam)
        cam._start()
        await asyncio.sleep(0.05)
    asyncio.run(scenario())
    assert local_camera.camera(addr) is not cam
    assert local_camera.camera(addr, "admin", "pw") is cam


# --- 11. The camera's clock and redirect answers ---------------------------------------------------------------------
class _Content:
    def __init__(self, body):
        self.body = body

    async def read(self, n):
        chunk, self.body = self.body[:n], self.body[n:]
        return chunk


class _Answer:
    def __init__(self, status, body):
        self.status, self.content = status, _Content(body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, status, body):
        self.status, self.body = status, body

    def post(self, url, **kwargs):
        return _Answer(self.status, self.body)


# 11: a 3xx answer is no answer, even when its page parses as SOAP (AMPI does not follow redirects)
def test_11_a_redirect_with_soap_in_it_is_no_answer():
    body = soap2('<tds:GetCapabilitiesResponse><tds:Capabilities><tt:Media><tt:XAddr>http://192.0.2.60/m'
                 '</tt:XAddr></tt:Media></tds:Capabilities></tds:GetCapabilitiesResponse>').encode()
    cam = Camera("http://192.0.2.60/onvif/device_service", session=_Session(302, body))
    with pytest.raises(OnvifError):
        asyncio.run(cam.call("http://192.0.2.60/onvif/device_service", "<tds:GetCapabilities/>"))


# 11: a camera's clock with fractional seconds still sets the offset the digest needs
def test_11_fractional_seconds_still_sync_the_clock():
    body = soap2('<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime><tds:UTCDateTime>'
                 '<tt:Date><tt:Year>2031</tt:Year><tt:Month>1</tt:Month><tt:Day>2</tt:Day></tt:Date>'
                 '<tt:Time><tt:Hour>3</tt:Hour><tt:Minute>4</tt:Minute><tt:Second>30.5</tt:Second></tt:Time>'
                 '</tds:UTCDateTime></tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse>').encode()
    cam = Camera("http://192.0.2.60/onvif/device_service", session=_Session(200, body))
    asyncio.run(cam.sync_clock())
    assert cam.offset.total_seconds() > 3600          # the camera's 2031 is years ahead of the test's clock


# --- 12. Second review round: padded declarations, the deadline from the start, logins in odd addresses ------------
# 12: an encoding pushed far into a padded declaration is still seen (EBCDIC would hide "<!DOCTYPE" from the check)
def test_12_a_padded_declaration_cannot_hide_its_encoding():
    with pytest.raises(ValueError):
        onvif.parse_xml(b'<?xml version="1.0"' + b" " * 400 + b'encoding="cp037"?><x/>')
    with pytest.raises(ValueError):
        onvif.parse_xml(b'<?xml version="1.0"' + b" " * 2000 + b'?><x/>')
    assert onvif.parse_xml(b'<?xml version="1.0" encoding="UTF-8"?><x>ok</x>').text == "ok"


# 12: the 30 s of read_streams count from the start: slow setup calls leave no time to ask stream addresses
def test_12_the_deadline_counts_from_the_start(monkeypatch):
    patch_client_session(monkeypatch)
    monkeypatch.setattr(onvif, "STREAMS_S", 0.05)
    asked = []
    patch_camera_call(monkeypatch, stream_calls=asked)
    inner = Camera.call

    async def slow_setup(self, url, body, signed=True):
        if "GetProfiles" in body:
            await asyncio.sleep(0.1)
        return await inner(self, url, body, signed)
    monkeypatch.setattr(Camera, "call", slow_setup)
    with pytest.raises(OnvifError):
        asyncio.run(onvif.read_streams("http://192.0.2.60/onvif/device_service", "u", "p"))
    assert asked == []
    assert FakeSession.closed >= 1


# 12: a user field of blanks counts as empty: the user from the address moves in
def test_12_a_blank_user_field_does_not_drop_the_user_of_the_address():
    p = normalize9(camera_url="rtsp://alice:pw@192.0.2.60/s1", camera_user="   ")
    assert (p["camera_url"], p.get("camera_user"), p.get("camera_password")) == ("rtsp://192.0.2.60/s1", "alice", "pw")


# 12: the login comes out of a malformed rtsp address too (it would stay readable in the saved address)
@pytest.mark.parametrize("given,expected", [
    ("rtsp://alice:secret@[fe80::1/s1", "rtsp://[fe80::1/s1"),
    ("rtsp://alice@192.0.2.60/p@th", "rtsp://192.0.2.60/p@th"),
])
def test_12_a_login_leaves_an_odd_rtsp_address(given, expected):
    p = normalize9(camera_url=given)
    assert p["camera_url"] == expected and p.get("camera_user") == "alice"


# --- 13. The assistant's setting fixes ------------------------------------------------------------------------------
# 13: the assistant cannot move a camera with a saved password to another host (the password would follow it)
def test_13_the_assistant_cannot_move_a_camera_with_a_password_to_another_host():
    from ampi import fixes
    from ampi.i18n import tr
    cfg = {"id": "p1", "type": "moonraker", "host": "192.0.2.10", "camera_url": "rtsp://192.0.2.60/s1",
           "camera_password": "geheim"}
    with pytest.raises(ValueError) as exc:
        fixes.check(cfg, "camera_url", "rtsp://192.0.2.61/s1")
    assert str(exc.value) == tr("The camera's saved password belongs to its current address. Enter the address of "
                                "another camera in Settings, together with its password.")
    assert fixes.check(cfg, "camera_url", "rtsp://192.0.2.60:8554/s2")[1] == "rtsp://192.0.2.60:8554/s2"
    assert fixes.check(cfg, "camera_url", "")[1] == ""                 # no address: the password goes nowhere
    without = {k: v for k, v in cfg.items() if k != "camera_password"}
    assert fixes.check(without, "camera_url", "rtsp://192.0.2.61/s1")[1] == "rtsp://192.0.2.61/s1"


# --- 14. Third review round: the demo preview's driver, numbers in the stream address ----------------------------
# 14: a port 401 or a path 404 in the address that ffmpeg names is no HTTP status
def test_14_explain_stream_does_not_read_the_address_as_a_status():
    from ampi.i18n import tr
    said = local_camera.explain_stream(["rtsp://192.0.2.60:401/live/404: Connection refused"])
    assert said == tr("The network camera does not answer at this address. Check that it is on and in the home network.")
    assert local_camera.explain_stream(["method DESCRIBE failed: 401 Unauthorized"]).startswith(
        tr("The camera refused the user name or password. Enter them under “Sign-in for a network camera” in "
           "the printer's settings.")[:20])


# 14: the demo preview without a demo printer closes the driver it made for the picture
def test_14_the_demo_preview_closes_its_own_driver(monkeypatch):
    from ampi import setup_api
    closed = []

    class Driver:
        async def snapshot(self):
            return (b"png", "image/png")

        async def close(self):
            closed.append(True)

    class Hub:
        drivers = {}
    monkeypatch.setattr(setup_api, "create_driver", lambda cfg, on_update: Driver())
    resp = asyncio.run(setup_api._demo_picture(Hub()))
    assert resp.status == 200 and closed == [True]
