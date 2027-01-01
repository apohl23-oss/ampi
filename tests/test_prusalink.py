"""PrusaLink driver tests against an in-process aiohttp fake PrusaLink server (no network, no printer).

Payloads are built from PrusaLink's published /api/v1 shapes only; the password used is the obviously
fake ``test-password``. The fake verifies HTTP Digest itself (MD5, qop=auth) instead of trusting the
driver's own computation.
"""

import asyncio
import hashlib
import re

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ampi import i18n
from ampi.config import mask_secrets, normalize_printer
from ampi.model import PrinterState
from ampi.printers.base import NotSupported, PrinterError
from ampi.printers.prusalink import (PrusaLinkPrinter, apply_state, choose_storage, digest_header,
                                     looks_like_prusalink, map_status)

PASSWORD = "test-password"
REALM, NONCE = "test-realm", "testnonce42"
PNG = b"\x89PNG\r\n\x1a\nfake-png"


@pytest.fixture(autouse=True)
def english(german):
    i18n.set_language("en")
    yield
    i18n.set_language("de")


def md5(text):
    return hashlib.md5(text.encode()).hexdigest()


def digest_ok(request, method):
    """Independent Digest check: recompute the expected response from the client's fields."""
    header = request.headers.get("Authorization", "")
    if not header.startswith("Digest"):
        return False
    fields = {k: (a or b).strip() for k, a, b in re.findall(r'(\w+)=(?:"([^"]*)"|([^,]+))', header)}

    if fields.get("username") != "maker" or fields.get("nonce") != NONCE:
        return False
    ha1 = md5(f"maker:{REALM}:{PASSWORD}")
    ha2 = md5(f"{method}:{fields.get('uri', '')}")
    expected = md5(f"{ha1}:{NONCE}:{fields.get('nc', '')}:{fields.get('cnonce', '')}:auth:{ha2}")
    return fields.get("response") == expected


def challenge():
    return web.Response(status=401, headers={"WWW-Authenticate":
                                             f'Digest realm="{REALM}", nonce="{NONCE}", qop="auth", algorithm=MD5'})


def status_payload(state="IDLE", **printer_kw):
    printer = {"state": state, "temp_nozzle": 214.9, "target_nozzle": 215.0, "temp_bed": 59.5,
               "target_bed": 60.0, "axis_x": 10.0, "status_printer": {"ok": True, "message": ""}}
    printer.update(printer_kw)
    return {"printer": printer, "job": {"id": 420, "progress": 42.0, "time_printing": 120,
                                        "time_remaining": 600},
            "storage": {"name": "LOCAL", "path": "/local", "read_only": False, "free_space": 2_500_000_000}}


def job_payload():
    return {"id": 420, "state": "PRINTING", "progress": 42.0, "time_printing": 120, "time_remaining": 600,
            "file": {"name": "benchy.gcode", "display_name": "Benchy.gcode", "path": "/local/benchy.gcode",
                     "size": 1234, "m_timestamp": 1}}


class FakePrusaLink:
    def __init__(self):
        self.info = {"serial": "test-serial-1", "name": "Test", "hostname": "testhost", "nozzle_diameter": 0.4}
        self.info_status = 200
        self.version = {"api": "1.0.0", "version": "0.7.0", "printer": "1.3.1", "text": "PrusaLink 0.7.0",
                        "firmware": "6.0.0", "capabilities": {"upload-by-put": True}}
        self.status = status_payload()
        self.job = job_payload()
        self.job_status = 200                      # 204 = no job
        self.storage = {"storage_list": [
            {"name": "USB", "type": "USB", "path": "/usb", "available": True, "read_only": False},
            {"name": "Store", "type": "LOCAL", "path": "/local", "available": True, "read_only": False}]}
        self.upload_status = 201
        self.start_status = 204
        self.command_status = 204
        self.cameras_status = 200
        self.cameras = [{"camera_id": "cam1"}]
        self.snap_status = 200
        self.always_401 = False
        self.requests = []                         # {"method", "path", "headers", "body", "json"}
        app = web.Application()
        app.router.add_route("*", "/api/{tail:.*}", self.handle)
        app.router.add_get("/api/v1/cameras/{cid}/snap", self.handle)
        self.app = app

    async def handle(self, request):
        path = request.path
        body = await request.read() if request.method in ("PUT", "POST", "DELETE") else b""
        self.requests.append({"method": request.method, "path": path, "headers": request.headers, "body": body})
        if self.always_401 or not digest_ok(request, request.method):
            return challenge()
        if path == "/api/v1/info":
            return web.json_response(self.info, status=self.info_status)
        if path == "/api/version":
            return web.json_response(self.version)
        if path == "/api/v1/status":
            return web.json_response(self.status)
        if path == "/api/v1/job" and request.method == "GET":
            if self.job_status == 204:
                return web.Response(status=204)
            return web.json_response(self.job, status=self.job_status)
        if path == "/api/v1/storage":
            return web.json_response(self.storage)
        if path == "/api/v1/cameras" and request.method == "GET":
            return web.json_response(self.cameras, status=self.cameras_status)
        if path.endswith("/snap"):
            if self.snap_status == 200:
                return web.Response(body=PNG, content_type="image/png")
            return web.Response(status=self.snap_status)
        if "/api/v1/files/" in path and request.method == "PUT":
            return web.Response(status=self.upload_status)
        if "/api/v1/files/" in path and request.method == "POST":
            return web.Response(status=self.start_status)
        if "/api/v1/job/" in path:
            return web.Response(status=self.command_status)
        return web.Response(status=404)

    def sent(self, suffix, method=None):
        return [r for r in self.requests if r["path"].endswith(suffix)
                and (method is None or r["method"] == method)]


def with_printer(fake, scenario, **cfg):
    async def main():
        server = TestServer(fake.app)
        await server.start_server()
        printer = PrusaLinkPrinter({"id": "pl", "name": "PL", "type": "prusalink", "host": "127.0.0.1",
                                    "port": 80, "username": "maker", "password": PASSWORD, **cfg},
                                   lambda s: None)
        printer.base = str(server.make_url("")).rstrip("/")
        try:
            return await scenario(printer, server)
        finally:
            await printer.close()
            await server.close()
    return asyncio.run(main())


async def run_briefly(printer, seconds=0.3, settle=10.0):
    """Runs the driver for `seconds`, and then on until its first poll is done (it sets `online` last) or `run()`
    gave up, at most `settle` seconds in all: on a slow CI runner the digest handshake, the version query and the
    storage and camera checks can take longer than 0.3 s, and a cut-off connect left `_can_put` unset."""
    task = asyncio.create_task(printer.run())
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settle
    await asyncio.sleep(seconds)
    while not (task.done() or printer.state.online) and loop.time() < deadline:
        await asyncio.sleep(0.02)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def test_digest_header_known_vector():
    # RFC 7616 example (MD5, qop=auth): Mufasa / Circle of Life, nc 00000001, cnonce 0a4f113b
    challenge_dict = {"realm": "testrealm@host.com", "nonce": "dcd98b7102dd2f0e8b11d0f600bfb0c093",
                      "qop": "auth", "algorithm": "MD5"}
    header = digest_header("GET", "/dir/index.html", "Mufasa", "Circle Of Life", challenge_dict,
                           1, "0a4f113b")
    assert 'response="6629fae49393a05397450978507c4ef1"' in header
    assert 'username="Mufasa"' in header and "nc=00000001" in header


def test_digest_challenge_retry_then_permanent_401_message():
    fake = FakePrusaLink()

    async def scenario(p, server):
        await run_briefly(p)
        return p.state.online, p.serial, p.state.nozzle_diameter
    online, serial, nozzle = with_printer(fake, scenario)
    assert online and serial == "test-serial-1" and nozzle == 0.4
    assert any(r["headers"].get("Authorization", "").startswith("Digest") for r in fake.sent("/api/v1/info"))

    fake2 = FakePrusaLink()
    fake2.always_401 = True

    async def refuse(p, server):
        await asyncio.wait_for(p.run(), 3)
        return p.state.message, p.state.online
    message, online = with_printer(fake2, refuse)
    assert message == "Sign-in failed: check the user name and password."
    assert not online


def test_info_fingerprint_and_modern_version_shape():
    assert looks_like_prusalink({"api": "1.0.0", "printer": "1.3.1", "firmware": "6"})
    assert not looks_like_prusalink({"api": "0.1", "server": "2.0.3", "text": "OctoPrint 2.0.3"})
    fake = FakePrusaLink()
    fake.version = {"text": "OctoPrint 1.1.0", "server": "1.1.0", "original": "PrusaLink", "firmware": "3.10.0",
                    "api": "0.1"}

    async def scenario(p, server):
        await asyncio.wait_for(p.run(), 3)
        return p.state.message
    assert with_printer(fake, scenario) == "This does not look like a PrusaLink printer."

    fake2 = FakePrusaLink()
    fake2.info = {"name": "no serial here"}

    async def scenario2(p, server):
        await asyncio.wait_for(p.run(), 3)
        return p.state.message
    assert with_printer(fake2, scenario2) == "This does not look like a PrusaLink printer."


def test_state_mapping_enum_table():
    table = {"IDLE": "standby", "READY": "standby", "BUSY": "busy", "PRINTING": "printing",
             "PAUSED": "paused", "FINISHED": "complete", "STOPPED": "cancelled", "ERROR": "error",
             "ATTENTION": "busy", "SOMETHING_NEW": "busy"}
    for word, expected in table.items():
        status, _message, _error = map_status({"state": word, "status_printer": {"message": "note"}})
        assert status == expected, word
    status, message, _error = map_status({"state": "ATTENTION", "status_printer": {"message": "Filament runout"}})
    assert (status, message) == ("busy", "Filament runout")
    status, message, error = map_status({"state": "ERROR", "status_printer": {"message": "Halted"}})
    assert (status, message, error) == ("error", "Halted", "Halted")


def test_status_payload_fills_temps_progress_times():
    state = PrinterState(id="pl", name="PL", kind="prusalink")
    apply_state(state, status_payload("PRINTING"), job_payload(), previous_status="printing")
    assert state.status == "printing"
    assert state.progress == 0.42 and state.elapsed_s == 120 and state.remaining_s == 600
    assert state.filename == "Benchy.gcode"
    assert [(h.id, h.actual, h.target, h.settable) for h in state.heaters] == [
        ("tool0", 214.9, 215.0, False), ("bed", 59.5, 60.0, False)]
    assert state.position is None                     # axis fields are not mapped
    assert state.disk_free_gb == 2.5


def test_storage_resolution_prefers_local_then_usb_then_sdcard():
    entries = [{"type": "SDCARD", "path": "/sdcard", "available": True, "read_only": False},
               {"type": "USB", "path": "usb/", "available": True, "read_only": False},
               {"type": "LOCAL", "path": "/local", "available": True, "read_only": True},
               {"type": "LOCAL", "path": "/offline", "available": False, "read_only": False}]
    assert choose_storage(entries) == "usb"
    assert choose_storage(entries + [{"type": "LOCAL", "path": "/local", "available": True,
                                      "read_only": False}]) == "local"
    assert choose_storage([]) is None


def test_upload_put_rfc8941_headers_and_201():
    fake = FakePrusaLink()

    async def scenario(p, server):
        await run_briefly(p)
        await p.upload("benchy.bgcode", b"; fake gcode")
        return p
    with_printer(fake, scenario)
    put = fake.sent("/files/local/benchy.bgcode", "PUT")
    assert len(put) == 1 and put[0]["body"] == b"; fake gcode"
    assert put[0]["headers"]["Overwrite"] == "?1"
    assert put[0]["headers"]["Print-After-Upload"] == "?0"
    assert put[0]["headers"]["Content-Type"] == "application/octet-stream"


def test_upload_409_no_retry_and_404_reresolves_once():
    fake = FakePrusaLink()

    async def conflict(p, server):
        await run_briefly(p)
        with pytest.raises(PrinterError) as caught:
            await p.upload("a.gcode", b"x")
        return str(caught.value)
    fake.upload_status = 409
    assert "busy right now" in with_printer(fake, conflict)
    assert len(fake.sent("/files/local/a.gcode", "PUT")) == 1

    fake2 = FakePrusaLink()
    calls = {"n": 0}
    original = fake2.handle

    async def flaky(request):
        if request.method == "PUT" and "/files/" in request.path:
            calls["n"] += 1
            fake2.upload_status = 404 if calls["n"] == 1 else 201
        return await original(request)
    app2 = web.Application()
    app2.router.add_route("*", "/api/{tail:.*}", flaky)
    app2.router.add_get("/api/v1/cameras/{cid}/snap", flaky)
    fake2.app = app2
    async def retry_ok(p, server):
        await run_briefly(p)
        await p.upload("a.gcode", b"x")
        return calls["n"]
    assert with_printer(fake2, retry_ok) == 2


def test_start_print_posts_to_file_endpoint():
    fake = FakePrusaLink()

    async def scenario(p, server):
        await run_briefly(p)
        await p.start_print("benchy.gcode")
        return p._job_id
    assert with_printer(fake, scenario) == 420
    assert fake.sent("/files/local/benchy.gcode", "POST")

    fake2 = FakePrusaLink()
    fake2.start_status = 409

    async def conflict(p, server):
        await run_briefly(p)
        with pytest.raises(PrinterError) as caught:
            await p.start_print("benchy.gcode")
        return str(caught.value)
    assert "cannot start the print" in with_printer(fake2, conflict)


def test_pause_resume_cancel_use_job_id():
    fake = FakePrusaLink()

    async def scenario(p, server):
        await run_briefly(p)
        p._job_id = None                       # unknown: must be fetched first
        await p.pause()
        await p.resume()
        await p.cancel()
        return [(r["method"], r["path"]) for r in fake.requests if "/job/" in r["path"]]
    calls = with_printer(fake, scenario)
    assert calls == [("PUT", "/api/v1/job/420/pause"), ("PUT", "/api/v1/job/420/resume"),
                     ("DELETE", "/api/v1/job/420")]

    fake2 = FakePrusaLink()
    fake2.job_status = 204                     # no job: no DELETE is sent

    async def nojob(p, server):
        await run_briefly(p)
        p._job_id = None
        with pytest.raises(PrinterError) as caught:
            await p.cancel()
        return str(caught.value), [r for r in fake2.requests if r["method"] == "DELETE"]
    message, deletes = with_printer(fake2, nojob)
    assert message == "No print is running on this printer." and deletes == []


def test_camera_snapshot_only_and_204_403_503():
    fake = FakePrusaLink()

    async def scenario(p, server):
        await run_briefly(p)
        shot = await p.snapshot()
        return p.state.camera, shot
    camera, shot = with_printer(fake, scenario)
    assert camera and shot == (PNG, "image/png")
    assert fake.sent("/snap")

    fake2 = FakePrusaLink()
    fake2.snap_status = 204

    async def no_image(p, server):
        await run_briefly(p)
        return p.state.camera, await p.snapshot()
    assert with_printer(fake2, no_image) == (True, None)

    for code in (403, 503):
        fake3 = FakePrusaLink()
        fake3.cameras_status = code

        async def unsupported(p, server):
            await run_briefly(p)
            return p.state.online, p.state.camera, p.state.camera_note
        online, camera, note = with_printer(fake3, unsupported)
        assert online and not camera and "no camera AMPI can use" in note


def test_upload_by_put_false_disables_upload():
    fake = FakePrusaLink()
    fake.version = {**fake.version, "capabilities": {}}

    async def scenario(p, server):
        await run_briefly(p)
        online, can_upload = p.state.online, p.state.can_upload
        with pytest.raises(NotSupported) as caught:
            await p.upload("a.gcode", b"x")
        return online, can_upload, str(caught.value)
    online, can_upload, message = with_printer(fake, scenario)
    assert online and not can_upload
    assert "cannot upload files" in message
    assert not fake.sent("/files/local/a.gcode", "PUT")


def test_set_temperature_fan_and_heaters_off_not_supported():
    printer = PrusaLinkPrinter({"id": "pl", "name": "PL", "host": "192.0.2.50", "password": PASSWORD},
                               lambda s: None)

    async def main():
        for call in (printer.set_temperature("tool0", 200), printer.set_fan("fan0", 0.5), printer.heaters_off()):
            with pytest.raises(NotSupported):
                await call
    asyncio.run(main())


def test_config_normalizes_and_masks_prusalink():
    entry = normalize_printer({"type": "prusalink", "name": "PL", "host": "192.0.2.50", "port": 80,
                               "username": "  maker ", "password": PASSWORD}, set())
    assert entry["username"] == "maker" and entry["password"] == PASSWORD and entry["port"] == 80
    masked = mask_secrets(entry)
    assert masked["password"] == "*********"[:len(masked["password"])] or masked["password"]
    assert PASSWORD not in str(masked)
    default = normalize_printer({"type": "prusalink", "name": "PL", "host": "192.0.2.51",
                                 "password": PASSWORD}, set())
    assert default["username"] == "maker"


def test_digest_sha256_sess_uses_sha256_and_unknown_algorithm_rejected():
    import hashlib as hl
    from ampi.printers.prusalink import _hash
    assert _hash("SHA-256-SESS", "x") == hl.sha256(b"x").hexdigest()
    assert _hash("SHA-256", "x") == _hash("SHA-256-SESS", "x")
    assert _hash("MD5-SESS", "x") == hl.md5(b"x").hexdigest()
    with pytest.raises(ValueError):
        _hash("SHA-512", "x")
    header = digest_header("GET", "/api/v1/job", "maker", PASSWORD,
                           {"realm": REALM, "nonce": NONCE, "qop": "auth", "algorithm": "SHA-256-SESS"}, 1, "abc")
    assert "algorithm=SHA-256-SESS" in header


def test_finished_reported_once_three_polls():
    fake = FakePrusaLink()
    fake.status = status_payload("FINISHED")

    async def scenario(p, server):
        await p._poll_once()
        assert p.state.status == "complete"
        await p._poll_once()
        assert p.state.status == "standby"
        await p._poll_once()
        assert p.state.status == "standby"
    with_printer(fake, scenario)


def test_fresh_status_progress_wins_over_cached_job():
    state = PrinterState(id="pl", name="PL", kind="prusalink", status="printing")
    payload = status_payload("PRINTING")
    payload["job"] = {"id": 420, "progress": 20.0, "time_printing": 40, "time_remaining": 80}
    apply_state(state, payload, job_payload(), previous_status="printing")   # cached job says 42/120
    assert state.progress == 0.20 and state.elapsed_s == 40 and state.remaining_s == 80
    assert state.filename == "Benchy.gcode"


def test_printing_without_job_id_fetches_job():
    fake = FakePrusaLink()
    fake.status = {"printer": {"state": "PRINTING", "temp_nozzle": 200.0, "target_nozzle": 200.0}}

    async def scenario(p, server):
        await p._poll_once()
        assert p.state.status == "printing"
        assert p.state.filename == "Benchy.gcode" and p._job_id == 420
        assert fake.sent("/api/v1/job", "GET")
    with_printer(fake, scenario)


def test_id_less_active_status_never_reuses_previous_job_id():
    fake = FakePrusaLink()
    fake.status = status_payload("PRINTING")
    fake.status["job"] = {"id": 41, "progress": 1.0}
    fake.job = job_payload()
    fake.job["id"] = 41
    fake.job["file"] = {"name": "old.gcode", "display_name": "Old.gcode", "path": "/local/old.gcode"}

    async def scenario(p, server):
        await p._poll_once()
        assert p._job_id == 41 and p.state.filename == "Old.gcode"
        # a new print: status is non-empty and PRINTING but carries no usable id
        fake.status = {"printer": {"state": "PRINTING", "temp_nozzle": 200.0, "target_nozzle": 200.0,
                                   "temp_bed": 60.0, "target_bed": 60.0},
                       "job": {"progress": 5.0}}
        fake.job = job_payload()
        fake.job["id"] = 99
        fake.job["file"] = {"name": "new.gcode", "display_name": "New.gcode", "path": "/local/new.gcode"}
        await p._poll_once()
        assert p._job_id == 99 and p.state.filename == "New.gcode"
        await p.pause()
        assert [r["path"] for r in fake.sent("/api/v1/job/99/pause", "PUT")]
        assert not fake.sent("/api/v1/job/41/pause", "PUT")
    with_printer(fake, scenario)


def test_job_command_401_without_challenge_and_200_are_errors():
    fake = FakePrusaLink()

    async def scenario(p, server):
        p._job_id = 420
        fake.command_status = 401
        with pytest.raises(PrinterError):
            await p.pause()
        fake.command_status = 200
        with pytest.raises(PrinterError):
            await p.pause()
        fake.command_status = 204
        await p.pause()                       # documented success still passes
        fake.start_status = 200
        with pytest.raises(PrinterError):
            await p.start_print("benchy.gcode")
    with_printer(fake, scenario)


def test_camera_digest_only_to_same_origin():
    printer = PrusaLinkPrinter({"id": "pl", "name": "PL", "host": "127.0.0.1", "port": 5099,
                                "password": PASSWORD}, lambda s: None)
    assert printer._same_host("http://127.0.0.1:5099/cam/snap")
    assert not printer._same_host("http://127.0.0.1:5098/snap")
    assert not printer._same_host("https://127.0.0.1:5099/snap")
    assert not printer._same_host("http://127.0.0.1/snap")


def test_foreign_camera_override_fetched_without_digest():
    fake = FakePrusaLink()
    seen = []

    async def scenario(p, server):
        cam_app = web.Application()

        async def snap(request):
            seen.append(request.headers.get("Authorization", ""))
            return web.Response(body=PNG, content_type="image/png")
        cam_app.router.add_get("/snap", snap)
        cam = TestServer(cam_app)
        await cam.start_server()
        try:
            p.cfg["camera_url"] = str(cam.make_url("/snap"))
            p._challenge = {"realm": REALM, "nonce": NONCE, "qop": "auth", "algorithm": "MD5"}
            shot = await p.snapshot()
            assert shot and shot[0] == PNG
            assert seen == [""]            # foreign origin: no Digest credential sent
        finally:
            await cam.close()
    with_printer(fake, scenario)


def test_a_new_job_id_never_shows_the_previous_prints_file():
    fake = FakePrusaLink()
    fake.status = status_payload("PRINTING")
    fake.status["job"] = {"id": 41, "progress": 1.0}
    fake.job = job_payload()
    fake.job["id"] = 41
    fake.job["file"] = {"name": "old.gcode", "display_name": "Old.gcode", "path": "/local/old.gcode"}

    async def scenario(p, server):
        await p._poll_once()
        assert p.state.filename == "Old.gcode"
        fake.status["job"] = {"id": 42, "progress": 1.0}
        fake.job_status = 204                     # the new job's details are not there yet
        await p._poll_once()
        assert p._job_id == 42 and p.state.filename == ""
    with_printer(fake, scenario)


def test_a_sign_in_failure_while_refreshing_after_409_is_the_sign_in_error():
    from ampi.printers import prusalink as prusalink_module
    fake = FakePrusaLink()
    fake.status = status_payload("PRINTING")
    fake.status["job"] = {"id": 41, "progress": 1.0}
    fake.command_status = 409

    async def scenario(p, server):
        await p._poll_once()

        async def refused():
            raise prusalink_module._AuthFailed()
        p._fetch_job = refused
        with pytest.raises(PrinterError) as caught:
            await p.pause()
        assert str(caught.value) == prusalink_module.tr_marked(prusalink_module.AUTH_TEXT)
    with_printer(fake, scenario)
