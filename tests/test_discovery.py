"""The network search beyond Bambu and the Moonraker scan: multicast DNS, the vendors' broadcast answers, merging.
Every packet here is built by hand from the public protocol descriptions; nothing goes out to the network."""

import asyncio
import contextlib
import ipaddress
import json
import socket
import struct
import threading
import time
import unicodedata

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ampi import discovery, mdns
from ampi.printers import flashforge

HOST = "192.168.1.50"
SERIAL = "SNMOMC9900001"            # made up
HOME = ipaddress.IPv4Network(f"{HOST}/24", strict=False)


def ff_answer(size: int = 276, name: bytes = b"Creator5", pid: int = 0x28, serial: bytes = SERIAL.encode(),
              vid: int = 0x2B71) -> bytes:
    data = bytearray(size)
    data[:len(name)] = name[:0x80]
    if size >= 0x90:
        struct.pack_into(">HHHHHH", data, 0x84, 8899, vid, pid, 0, 0x5A02, 8898)
    else:
        struct.pack_into(">HHHH", data, 0x84, 8899, vid, pid, 0)
    if size >= 0x92 + len(serial):
        data[0x92:0x92 + len(serial)] = serial
    return bytes(data)


def sdcp_answer(**data) -> bytes:
    info = {"Name": "Centauri Carbon", "MachineName": "Centauri Carbon", "BrandName": "ELEGOO",
            "MainboardIP": "192.0.2.99", "MainboardID": "000000000001", "ProtocolVersion": "V3.0.0",
            "FirmwareVersion": "V1.0.0", **data}
    return json.dumps({"Id": "0", "Data": info}).encode()


def control_free(text: str) -> bool:
    return not any(unicodedata.category(ch)[0] == "C" for ch in text)


# --- FlashForge, Elegoo, Snapmaker 2 -------------------------------------------------------------------------------

def test_a_flashforge_answer_names_the_model_and_the_serial_number():
    assert discovery.parse_flashforge(ff_answer(), HOST) == {
        "type": "flashforge", "host": HOST, "name": "Creator5", "product": "FlashForge Creator 5",
        "serial": SERIAL, "supported": True}
    assert discovery.parse_flashforge(ff_answer(280, pid=0x29), HOST)["product"] == "FlashForge Creator 5 Pro"
    # the driver knows the Creator 5 family (its PIDS); other models are seen but not supported yet
    assert set(discovery.FLASHFORGE_DRIVER) == set(flashforge.PIDS)
    ad5x = discovery.parse_flashforge(ff_answer(280, name=b"AD5X", pid=0x26), HOST)
    assert ad5x["product"] == "FlashForge AD5X" and ad5x["supported"] is False
    unknown = discovery.parse_flashforge(ff_answer(name=b"Shop", pid=99), HOST)
    assert unknown["product"] == "FlashForge" and discovery.merge([unknown])[0]["supported"] is False


def test_answers_that_are_not_from_a_flashforge_are_dropped():
    assert discovery.parse_flashforge(ff_answer(vid=0x1234), HOST) is None
    assert discovery.parse_flashforge(ff_answer()[:100], HOST) is None
    assert discovery.parse_flashforge(b"", HOST) is None


def test_an_older_flashforge_is_listed_but_not_supported():
    found = discovery.parse_flashforge(ff_answer(140, name=b"Adventurer4"), HOST)
    assert found["supported"] is False and "serial" not in found
    assert discovery.merge([found])[0]["supported"] is False


def test_names_and_serial_numbers_from_the_network_are_cleaned():
    found = discovery.parse_flashforge(ff_answer(name="Evil\x1b[2J\u202e Printer\n\x00hidden".encode(),
                                                 serial=b"SN-12 34\x07"), HOST)
    assert found["name"] == "Evil [2J Printer" and found["serial"] == "SN1234"
    assert len(discovery.parse_flashforge(ff_answer(name=b"A" * 128), HOST)["name"]) == 60
    assert discovery.clean("a\u200bb\r\nc\t d") == "a b c d"
    assert discovery.clean(None) == "" and discovery.clean(12) == "12"
    announce = ("NOTIFY * HTTP/1.1\r\nLocation: 192.168.1.50\r\nNT: urn:bambulab-com:device:3dprinter:1\r\n"
                "USN: 00M00A00\x1b0000000\r\nDevModel.bambu.com: C12\r\nDevName.bambu.com: Shop\u202eevil\r\n\r\n")
    bambu = discovery.parse_bambu(announce, HOST)
    assert bambu["name"] == "Shop evil" and bambu["serial"] == "00M00A000000000"
    # AMPI hears its own search request on the ports it listens on: a request is no printer
    assert discovery.parse_bambu(discovery.SEARCH.decode(), HOST) is None
    assert all(control_free(str(v)) for v in (*found.values(), *bambu.values()))


def test_an_elegoo_answer_counts_from_its_sender_not_from_the_address_it_claims():
    found = discovery.parse_sdcp(sdcp_answer(), HOST)
    assert found == {"type": "elegoo", "host": HOST, "name": "Centauri Carbon", "product": "ELEGOO Centauri Carbon"}
    assert discovery.parse_sdcp(sdcp_answer(MachineName="ELEGOO Saturn 4", Name=""), HOST)["name"] == "ELEGOO Saturn 4"
    assert discovery.parse_sdcp(b'{"hello": 1}', HOST) is None
    assert discovery.parse_sdcp(b"{oops", HOST) is None
    assert discovery.parse_sdcp(b'{"Data": {"Name": "x"}}', HOST) is None


def test_a_snapmaker_2_answer():
    found = discovery.parse_snapmaker(b"Workshop A350@192.0.2.60|model:Snapmaker 2 Model A350|status:IDLE|SACP:1", HOST)
    assert found == {"type": "snapmaker2", "host": HOST, "name": "Workshop A350", "product": "Snapmaker 2 Model A350"}
    assert discovery.parse_snapmaker(b"J1@192.0.2.61|model:J1", HOST)["product"] == "Snapmaker J1"
    assert discovery.parse_snapmaker(b"hello", HOST) is None
    assert discovery.parse_snapmaker(b"a@b|status:IDLE", HOST) is None


def test_each_answer_goes_to_the_parser_of_its_family():
    assert discovery.parse_answer(ff_answer(), HOST)["type"] == "flashforge"
    assert discovery.parse_answer(sdcp_answer(), HOST)["type"] == "elegoo"
    assert discovery.parse_answer(b"U@x|model:A250", HOST)["type"] == "snapmaker2"
    assert discovery.parse_answer(b"\x00\x01garbage", HOST) is None
    # a FlashForge whose name starts like JSON is still a FlashForge
    assert discovery.parse_answer(ff_answer(name=b"{Shop}"), HOST)["name"] == "{Shop}"


def test_a_hostile_answer_is_no_answer_and_never_stops_the_search():
    deep = b'{"Data":' + b"[" * 3000
    assert discovery.parse_sdcp(deep, HOST) is None and discovery.parse_answer(deep, HOST) is None
    deep = (b'{"Data":' + b"[" * 2000 + b"]" * 2000 + b"}")[:4096]
    assert discovery.parse_answer(deep, HOST) is None


def test_the_broadcast_probes_and_their_answers(monkeypatch):
    sent = []

    def broadcast(probes, seconds, interfaces):
        sent.extend(probes)
        return [(ff_answer(), "192.0.2.90"), (sdcp_answer(), "192.0.2.91"), (b"garbage", "192.0.2.92"),
                (sdcp_answer(), "8.8.8.8")]                     # a public sender is not in the home network
    monkeypatch.setattr(discovery, "_broadcast", broadcast)
    nets = [ipaddress.IPv4Network("192.0.2.0/24")]
    found = asyncio.run(discovery.find_broadcast(nets, [HOST], {"flashforge": True}))
    assert [(f["type"], f["host"]) for f in found] == [("flashforge", "192.0.2.90"), ("elegoo", "192.0.2.91")]
    assert (b"", ("225.0.0.9", 19000)) in sent and (b"", ("192.0.2.255", 48899)) in sent
    assert (b"", ("225.0.0.9", 8899)) in sent                   # the older FlashForge printers
    assert (b"M99999", ("255.255.255.255", 3000)) in sent and (b"discover", ("192.0.2.255", 20054)) in sent
    sent.clear()
    asyncio.run(discovery.find_broadcast(nets, [HOST], {"flashforge": False}))     # the building block is off
    assert sent and not any(port in (19000, 48899) for _, (_, port) in sent)


def test_a_broadcast_answer_arrives_on_the_sending_socket_and_each_probe_goes_out_again():
    responder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    responder.bind(("127.0.0.1", 0))
    responder.settimeout(1.5)
    heard = []

    def answer():
        with contextlib.suppress(OSError):
            while len(heard) < 5:
                data, addr = responder.recvfrom(64)
                heard.append(data)
                if len(heard) == 1:
                    responder.sendto(sdcp_answer(), addr)
    thread = threading.Thread(target=answer)
    thread.start()
    try:
        answers = discovery._broadcast([(b"M99999", ("127.0.0.1", responder.getsockname()[1]))], 1.0, [])
    finally:
        thread.join(5)
        responder.close()
    assert heard == [b"M99999", b"M99999"]                      # at 0 and 0.5 s (1.5 s is past the end)
    assert answers == [(sdcp_answer(), "127.0.0.1")]


def test_a_failing_broadcast_socket_gives_no_answers(monkeypatch):
    def refuse(*args):
        raise OSError("too many open files")
    monkeypatch.setattr(discovery.socket, "socket", refuse)
    assert discovery._broadcast([(b"M99999", ("127.0.0.1", 9))], 0.2, []) == []


# --- multicast DNS ------------------------------------------------------------------------------------------------

def rr(owner: bytes, rtype: int, rdata: bytes) -> bytes:
    return owner + struct.pack(">HHIH", rtype, 0x8001, 120, len(rdata)) + rdata


def response(*records: bytes, questions: bytes = b"", count: int = 0, flags: int = 0x8400) -> bytes:
    return struct.pack(">HHHHHH", 0, flags, count, len(records), 0, 0) + questions + b"".join(records)


def moonraker_answer(questions: bool = False) -> bytes:
    """PTR, SRV, TXT and A for one Moonraker; the instance names point back at the type name (offset 12). The A
    record is not read: the address of a service is its sender's."""
    stype = mdns.encode_name("_moonraker._tcp.local")
    question = stype + struct.pack(">HH", mdns.PTR, 1) if questions else b""
    owner = b"\xc0\x0c" if questions else stype          # with a question, the type name is already at offset 12
    instance = b"\x02U1\xc0\x0c"
    return response(rr(owner, mdns.PTR, instance),
                    rr(instance, mdns.SRV, struct.pack(">HHH", 0, 0, 7125) + mdns.encode_name("u1.local")),
                    rr(instance, mdns.TXT, b"\x09version=1\x06path=/\x09VERSION=2"),
                    rr(mdns.encode_name("u1.local"), mdns.A, socket.inet_aton("192.0.2.99")),
                    questions=question, count=1 if questions else 0)


@pytest.mark.parametrize("questions", [False, True])
def test_a_compressed_mdns_answer_becomes_a_service(questions):
    records = mdns.parse(moonraker_answer(questions), HOST)
    assert {r.type for r in records} == {mdns.PTR, mdns.SRV, mdns.TXT}
    # the address is the sender's, not the one the A record claims
    assert mdns.services(records, "_moonraker._tcp.local.") == [
        mdns.Service("_moonraker._tcp.local", "U1", "u1.local", HOST, 7125, {"version": "1", "path": "/"})]
    assert mdns.services(records, "_octoprint._tcp.local") == []


def test_broken_mdns_packets_are_dropped_as_a_whole():
    with pytest.raises(mdns.Malformed):
        mdns.parse(response(rr(b"\xc0\x0c", mdns.PTR, b"\x00")), HOST)          # a name that points at itself
    with pytest.raises(mdns.Malformed):
        mdns.parse(response(rr(b"\xc0\xff", mdns.PTR, b"\x00")), HOST)          # a pointer past the end
    with pytest.raises(mdns.Malformed):
        mdns.parse(moonraker_answer()[:-5], HOST)
    with pytest.raises(mdns.Malformed):
        mdns.parse(b"\x00\x00", HOST)
    assert mdns.parse(response(rr(mdns.encode_name("x.local"), mdns.PTR, b"\x00"), flags=0), HOST) == []  # a query


def test_the_mdns_query_and_the_list_of_service_types():
    query = mdns.build_query(["_moonraker._tcp.local", mdns.SERVICES])
    assert struct.unpack(">HHHHHH", query[:12]) == (0, 0, 2, 0, 0, 0)
    assert query.endswith(mdns.encode_name(mdns.SERVICES) + struct.pack(">HH", mdns.PTR, 0x8001))
    with pytest.raises(ValueError):
        mdns.encode_name("a" * 64 + ".local")
    meta = response(rr(mdns.encode_name(mdns.SERVICES), mdns.PTR, mdns.encode_name("_Creality-0011._udp.local")),
                    rr(mdns.encode_name(mdns.SERVICES), mdns.PTR, mdns.encode_name("_http._tcp.local")))
    assert mdns.service_types(mdns.parse(meta, HOST)) == [("_Creality-0011._udp.local", HOST),
                                                        ("_http._tcp.local", HOST)]


class FakeSocket:
    """Stands in for the UDP socket of an mDNS query: records what is sent, hands out prepared datagrams."""
    def __init__(self, inbox):
        self.inbox, self.sent = inbox, []

    def bind(self, address):
        pass

    def setsockopt(self, *args):
        pass

    def sendto(self, data, address):
        self.sent.append((data, address))

    def recvfrom(self, size):
        return self.inbox.pop(0)

    def close(self):
        pass


def fake_network(monkeypatch, inbox, listener=None):
    sock = FakeSocket(inbox)
    monkeypatch.setattr(mdns.socket, "socket", lambda *args: sock)
    monkeypatch.setattr(mdns, "_listener", lambda interfaces: listener)

    def select(read, write, error, timeout):
        ready = [s for s in read if s.inbox]
        if not ready:
            time.sleep(min(timeout, 0.01))
        return ready, [], []
    monkeypatch.setattr(mdns.select, "select", select)
    return sock


def test_an_mdns_query_goes_out_three_times_on_every_interface_and_keeps_only_local_answers(monkeypatch):
    good = moonraker_answer()
    sock = fake_network(monkeypatch, [(good, ("192.0.2.5", 5353)), (good, ("192.0.2.6", 40000)),
                                      (good, ("8.8.8.8", 5353)), (b"\x00", ("192.0.2.7", 5353))])
    records = mdns.query(["_moonraker._tcp.local"], 1.6, [HOST, "192.0.2.1"])
    assert [address for _, address in sock.sent] == [(mdns.GROUP, mdns.PORT)] * 6    # 0, 0.5 and 1.5 s, 2 interfaces
    assert records and {r.source for r in records} == {"192.0.2.5"}
    assert mdns.accepted(("192.168.1.50", 5353)) and mdns.accepted(("169.254.1.2", 5353))
    assert not mdns.accepted(("192.0.2.5", 5354)) and not mdns.accepted(("8.8.8.8", 5353))
    assert not mdns.accepted(("fe80::1", 5353, 0, 0)) and not mdns.accepted(())


def test_an_mdns_query_keeps_at_most_max_records_and_survives_a_failing_socket(monkeypatch):
    monkeypatch.setattr(mdns, "MAX_RECORDS", 5)
    fake_network(monkeypatch, [(moonraker_answer(), ("192.0.2.5", 5353))] * 3)
    assert len(mdns.query(["_moonraker._tcp.local"], 0.3)) == 5

    def refuse(*args):
        raise OSError("too many open files")
    monkeypatch.setattr(mdns.socket, "socket", refuse)
    assert mdns.query(["_moonraker._tcp.local"], 0.2) == [] and mdns._listener([]) is None


def test_each_mdns_answer_is_checked_before_it_counts(monkeypatch):
    async def scenario():
        asked = []

        async def server_info(request):
            return web.json_response({"result": {"klippy_state": "ready"}})

        async def printer_info(request):
            return web.json_response({"result": {"hostname": "voron"}})

        async def rr_connect(request):
            asked.append(request.query.get("password"))
            return web.json_response({"err": 1})

        async def must_not_be_asked(request):
            raise AssertionError("a printer already set up is not probed")
        moon, duet = web.Application(), web.Application()
        moon.router.add_get("/server/info", server_info)
        moon.router.add_get("/printer/info", printer_info)
        duet.router.add_get("/rr_connect", rr_connect)

        async def creality(session, host, port=80):
            return {"type": "creality", "host": host, "name": "Creality K1C", "product": "Creality K1C"}
        monkeypatch.setattr(discovery, "creality_info", creality)
        async with TestServer(moon, host="127.0.0.1") as m, TestServer(duet, host="127.0.0.1") as d:
            R, local = mdns.Record, "127.0.0.1"
            records = [R("_moonraker._tcp.local", mdns.PTR, "Voron._moonraker._tcp.local", local),
                       R("voron._moonraker._tcp.local", mdns.SRV, (m.port, "voron.local"), local),
                       R("_http._tcp.local", mdns.PTR, "Duet3\x07._http._tcp.local", local),
                       R("duet3\x07._http._tcp.local", mdns.SRV, (d.port, "duet3.local"), local),
                       R("_octoprint._tcp.local", mdns.PTR, "Octo._octoprint._tcp.local", "192.0.2.80"),
                       R("octo._octoprint._tcp.local", mdns.SRV, (5000, "octopi.local"), "192.0.2.80"),
                       R("octo._octoprint._tcp.local", mdns.TXT, {"path": "/octoprint"}, "192.0.2.80"),
                       R(mdns.SERVICES, mdns.PTR, "_Creality-0011._udp.local", "192.0.2.81")]
            monkeypatch.setattr(discovery.mdns, "query", lambda names, seconds, interfaces: records)
            everything = {"moonraker": True, "reprap": True}
            found = {f["type"]: f for f in await discovery.find_mdns([HOST], everything)}
            assert set(found) == {"moonraker", "reprap", "octoprint", "creality"}
            assert found["moonraker"]["name"] == "voron" and found["moonraker"]["port"] == m.port
            assert found["reprap"] == {"type": "reprap", "host": local, "port": d.port, "name": "Duet3",
                                       "product": "Duet / RepRapFirmware", "password": True}
            assert found["octoprint"] == {"type": "octoprint", "host": "192.0.2.80", "port": 5000,
                                          "product": "OctoPrint", "name": "Octo", "path": "/octoprint"}
            assert asked == [""]                                     # an empty password, never a guessed one
            # a Duet already set up is left alone: the probe could end the session of AMPI's own driver
            found = await discovery.find_mdns([HOST], everything, frozenset({local}))
            assert "reprap" not in {f["type"] for f in found} and asked == [""]
            found = await discovery.find_mdns([HOST], {"moonraker": False, "reprap": False})
            assert {f["type"] for f in found} == {"octoprint", "creality"} and asked == [""]
    asyncio.run(scenario())


def test_a_duet_is_recognised_by_its_answer_to_rr_connect():
    async def scenario():
        board = {"err": 0, "sessionTimeout": 8000, "boardType": "duet3mb6hc"}
        answers, asked, closed = iter([{**board, "sessionKey": 1234}, board, {"err": 0}, {"err": True},
                                       {"err": "1"}, {"err": 2}, {"err": 1}]), [], []

        async def rr_connect(request):
            asked.append(dict(request.query))
            return web.json_response(next(answers))

        async def rr_disconnect(request):
            closed.append(request.headers.get("X-Session-Key"))
            return web.json_response({"err": 0})
        app = web.Application()
        app.router.add_get("/rr_connect", rr_connect)
        app.router.add_get("/rr_disconnect", rr_disconnect)
        async with TestServer(app, host="127.0.0.1") as s, aiohttp.ClientSession() as session:
            results = [await discovery.duet_info(session, "127.0.0.1", s.port) for _ in range(7)]
        assert asked[0] == {"password": "", "sessionKey": "yes"}       # no "time": that would set the board's clock
        assert results[0]["type"] == "reprap" and results[0]["password"] is False
        # only the session the search opened is closed (RRF 3.5+); without a key nothing is (one per address there)
        assert results[1]["password"] is False and closed == ["1234"]
        assert results[2:5] == [None, None, None]               # err 0 without a Duet's fields, not a number
        assert results[5]["password"] is None                   # err 2: no free session, the password is not known
        assert results[6]["password"] is True
    asyncio.run(scenario())


def test_a_search_request_reads_little_follows_no_redirect_and_survives_hostile_json():
    async def scenario():
        followed = []

        async def deep(request):
            return web.Response(text='{"err":' + "[" * 5000, content_type="application/json")

        async def big(request):
            return web.Response(text='{"err": 0, "pad": "' + "x" * discovery.MAX_BODY + '"}')

        async def redirect(request):
            raise web.HTTPFound("/rr_gcode?gcode=M112")

        async def gcode(request):
            followed.append(request.query_string)
            return web.json_response({"err": 0})

        async def pieces(request):              # a valid answer just under the limit, sent in many small pieces
            resp = web.StreamResponse()
            await resp.prepare(request)
            text = ('{"ok": true, "pad": "' + "x" * (discovery.MAX_BODY - 40) + '"}').encode()
            for i in range(0, len(text), 1000):
                await resp.write(text[i:i + 1000])
                await asyncio.sleep(0)
            await resp.write_eof()
            return resp
        app = web.Application()
        for path, handler in (("/deep", deep), ("/big", big), ("/redirect", redirect), ("/rr_gcode", gcode),
                              ("/pieces", pieces)):
            app.router.add_get(path, handler)
        app.router.add_get("/rr_connect", redirect)
        app.router.add_get("/info", deep)
        app.router.add_get("/server/info", big)
        async with TestServer(app, host="127.0.0.1") as s, aiohttp.ClientSession() as session:
            base = f"http://127.0.0.1:{s.port}"
            assert await discovery.get_json(session, f"{base}/deep") is None
            assert await discovery.get_json(session, f"{base}/big") is None
            assert await discovery.get_json(session, f"{base}/redirect") is None
            assert (await discovery.get_json(session, f"{base}/pieces"))["ok"] is True
            assert await discovery.duet_info(session, "127.0.0.1", s.port) is None
            assert (await discovery.creality_info(session, "127.0.0.1", s.port))["product"] == "Creality"
            assert await discovery.moonraker_info(session, "127.0.0.1", s.port) is None
        assert followed == []
    asyncio.run(scenario())


def test_each_address_is_checked_once_and_the_checks_are_capped(monkeypatch):
    async def scenario():
        checked = []

        async def moonraker_info(session, host, port):
            checked.append((host, port))
            return None
        monkeypatch.setattr(discovery, "moonraker_info", moonraker_info)
        R = mdns.Record
        records = []
        for i in range(60):                       # one sender announcing many instances, then many senders
            host = "192.0.2.5" if i < 20 else f"192.0.2.{i}"
            records += [R("_moonraker._tcp.local", mdns.PTR, f"m{i}._moonraker._tcp.local", host),
                        R(f"m{i}._moonraker._tcp.local", mdns.SRV, (7125, f"m{i}.local"), host)]
        records += [R(mdns.SERVICES, mdns.PTR, f"_Creality-{i:04x}._udp.local", f"192.0.2.{i + 100}")
                    for i in range(50)]
        monkeypatch.setattr(discovery.mdns, "query", lambda names, seconds, interfaces: records)
        found = await discovery.find_mdns([HOST], {"moonraker": True, "reprap": False})
        hosts = [host for host, _ in checked]
        assert len(set(hosts)) == len(hosts) // 2 == discovery.MAX_CHECKS     # ports 80 and 7125, each host once
        assert sum(f["type"] == "creality" for f in found) == discovery.MAX_CHECKS
    asyncio.run(scenario())


def test_creality_names_the_model_and_keeps_its_mac_address_to_itself():
    async def scenario():
        async def info(request):
            return web.json_response({"model": "K1C\n", "mac": "00:11:22:33:44:55"})
        app = web.Application()
        app.router.add_get("/info", info)
        async with TestServer(app, host="127.0.0.1") as s, aiohttp.ClientSession() as session:
            found = await discovery.creality_info(session, "127.0.0.1", s.port)
        assert found == {"type": "creality", "host": "127.0.0.1", "name": "Creality K1C", "product": "Creality K1C"}
    asyncio.run(scenario())


# --- merging and the whole search ---------------------------------------------------------------------------------

def test_one_entry_per_address_and_a_driver_wins():
    found = discovery.merge([{"type": "creality", "host": "192.0.2.81"},
                             {"type": "moonraker", "host": "192.0.2.81", "port": 7125},
                             {"type": "elegoo", "host": "192.0.2.91"},
                             {"type": "flashforge", "host": "192.0.2.92", "supported": False},
                             {"type": "moonraker", "host": "192.0.2.81", "port": 80},
                             {"type": "octoprint", "host": "192.0.2.92"}])
    assert [(f["type"], f["host"], f["supported"]) for f in found] == [
        ("moonraker", "192.0.2.81", True), ("elegoo", "192.0.2.91", False), ("octoprint", "192.0.2.92", True)]
    supported = discovery.merge([{"type": "octoprint", "host": "192.0.2.93"}, {"type": "prusalink", "host": "192.0.2.94"}])
    assert [(f["type"], f["supported"]) for f in supported] == [("octoprint", True), ("prusalink", True)]
    assert found[0]["port"] == 7125                             # of two equal answers the first stays


def test_the_whole_search_merges_and_marks_what_is_set_up(monkeypatch):
    calls = {}

    async def find_bambu():
        return [{"type": "bambu", "host": "192.0.2.51", "serial": "00M00A000000000", "name": "X1C"}]

    async def find_moonraker(nets):
        calls["nets"] = nets
        return [{"type": "moonraker", "host": HOST, "port": 80, "name": "U1"}]

    async def find_mdns(interfaces, want, skip):
        calls["interfaces"], calls["skip"] = interfaces, skip
        return [{"type": "moonraker", "host": HOST, "port": 7125, "name": "U1"},
                {"type": "octoprint", "host": "192.0.2.80", "port": 5000, "name": "Octo", "product": "OctoPrint"}]

    async def find_broadcast(nets, interfaces, want):
        return [discovery.parse_flashforge(ff_answer(), "192.0.2.90")]
    for name, fn in (("find_bambu", find_bambu), ("find_moonraker", find_moonraker), ("find_mdns", find_mdns),
                     ("find_broadcast", find_broadcast)):
        monkeypatch.setattr(discovery, name, fn)
    monkeypatch.setattr(discovery, "local_addresses", lambda: [HOST])
    result = asyncio.run(discovery.discover([{"name": "Snappy", "type": "moonraker", "host": HOST}]))
    assert result["networks"] == [str(HOME)] and calls["interfaces"] == [HOST]
    assert calls["nets"] == [HOME] and calls["skip"] == {HOST}
    summary = [(f["type"], f["host"], f["supported"], f["known"]) for f in result["printers"]]
    assert summary == [("moonraker", HOST, True, True), ("bambu", "192.0.2.51", True, False),
                       ("octoprint", "192.0.2.80", True, False), ("flashforge", "192.0.2.90", True, False)]
    assert result["printers"][0]["port"] == 80 and result["printers"][0]["known_name"] == "Snappy"


def test_one_failing_search_way_costs_only_its_own_results(monkeypatch):
    async def find_bambu():
        return [{"type": "bambu", "host": "192.0.2.51", "serial": "00M00A000000000", "name": "X1C"}]

    async def broken(*args):
        raise RecursionError("maximum recursion depth exceeded")
    monkeypatch.setattr(discovery, "find_bambu", find_bambu)
    for name in ("find_moonraker", "find_mdns", "find_broadcast"):
        monkeypatch.setattr(discovery, name, broken)
    monkeypatch.setattr(discovery, "local_addresses", lambda: [HOST])
    result = asyncio.run(discovery.discover([]))
    assert [f["host"] for f in result["printers"]] == ["192.0.2.51"]


def test_a_bambu_answer_counts_from_its_sender():
    announce = ("NOTIFY * HTTP/1.1\r\nLocation: 203.0.113.7\r\nNT: urn:bambulab-com:device:3dprinter:1\r\n"
                "USN: 00M00A000000000\r\nDevModel.bambu.com: C12\r\n\r\n")
    assert discovery.parse_bambu(announce, HOST)["host"] == HOST
    assert discovery.parse_bambu(announce, "")["host"] == "203.0.113.7"       # no sender known: what it claims
