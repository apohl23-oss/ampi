"""OctoPrint driver tests against an in-process aiohttp fake OctoPrint server (no network, no printer).

Payloads are built from OctoPrint's documented API shapes only; the key used is the obviously fake
``test-key``.
"""

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ampi import i18n

from ampi.config import mask_secrets, normalize_printer
from ampi.model import PrinterState
from ampi.printers.base import NotSupported, PrinterError
from ampi.printers.octoprint import (OctoPrintPrinter, apply_state, camera_urls, map_status, poll_appkey,
                                     poll_appkey_once, probe_appkeys, request_appkey, same_origin_url)

KEY = "test-key"


@pytest.fixture(autouse=True)
def english(german):
    i18n.set_language("en")
    yield
    i18n.set_language("de")
JPEG = b"\xff\xd8fake-jpeg\xff\xd9"


def printer_payload(text="Operational", **flags):
    base = {"operational": False, "ready": False, "printing": False, "paused": False, "pausing": False,
            "cancelling": False, "error": False, "closedOrError": False}
    base.update(flags)
    return {"state": {"text": text, "flags": base},
            "temperature": {"tool0": {"actual": 201.5, "target": 210.0}, "bed": {"actual": 59.0, "target": 60.0}}}


def job_payload(state="Operational", completion=0.0, **kw):
    job = {"state": state, "error": kw.get("error"),
           "file": {"name": "benchy.gcode", "display": "Benchy.gcode"},
           "progress": {"completion": completion, "printTime": 120, "printTimeLeft": 600}}
    return job


class FakeOctoPrint:
    def __init__(self):
        self.version_status = 200
        self.version = {"text": "OctoPrint 2.0.3", "server": "2.0.3", "api": "0.1"}
        self.printer = printer_payload(operational=True, ready=True)
        self.printer_status = 200
        self.job = job_payload()
        self.settings_status = 200
        self.settings = {"webcam": {"webcams": [{"compat": {"stream": "/webcam/?action=stream",
                                                            "snapshot": "/webcam/?action=snapshot"}}]}}
        self.upload_status = 201
        self.start_status = 204
        self.job_command_status = 204
        self.appkeys_probe = 204
        self.poll_results = [202, 202, 200]        # consumed one per poll; the last one repeats
        self.poll_key = KEY
        self.job_status = 200
        self.redirect_to = ""                 # when set, /api/version and the upload answer 302 there
        self.poll_location = "/plugin/appkeys/poll/xyz"   # the Location of the pairing request's answer
        self.requests = []                          # {"method", "path", "headers", "json", "form"}
        self.decision_called = False
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)
        self.app = app

    async def handle(self, request):
        path = request.path
        body = None
        if request.method == "POST" and path.endswith("/api/files/local"):
            form = {}
            reader = await request.multipart()
            while (part := await reader.next()) is not None:
                form[part.name] = {"filename": part.filename, "data": await part.read()}
            self.requests.append({"method": request.method, "path": request.path_qs, "headers": request.headers,
                                  "json": None, "form": form})
            if self.redirect_to:
                return web.Response(status=302, headers={"Location": self.redirect_to})
            return web.json_response({"done": True}, status=self.upload_status)
        if request.method == "POST" and request.content_type == "application/json":
            body = await request.json()
        self.requests.append({"method": request.method, "path": request.path_qs, "headers": request.headers,
                              "json": body, "form": None})
        if "decision" in path:
            self.decision_called = True
        if path.endswith("/api/version"):
            if self.redirect_to:
                return web.Response(status=302, headers={"Location": self.redirect_to})
            return web.json_response(self.version, status=self.version_status)
        if path.endswith("/api/printer"):
            return web.json_response(self.printer, status=self.printer_status)
        if path.endswith("/api/job") and request.method == "GET":
            return web.json_response(self.job, status=self.job_status)
        if path.endswith("/api/job") and request.method == "POST":
            return web.Response(status=self.job_command_status)
        if path.endswith("/api/settings"):
            return web.json_response(self.settings, status=self.settings_status)
        if "/api/files/local/" in path and request.method == "POST":
            return web.Response(status=self.start_status)
        if path.endswith("/plugin/appkeys/probe"):
            return web.Response(status=self.appkeys_probe)
        if path.endswith("/plugin/appkeys/request"):
            return web.json_response({"app_token": "tok-1", "auth_dialog": f"{request.scheme}://{request.host}/login"},
                                     status=201, headers={"Location": self.poll_location})
        if "/plugin/appkeys/poll/" in path:
            status = self.poll_results.pop(0) if len(self.poll_results) > 1 else self.poll_results[0]
            if status == 200:
                return web.json_response({"api_key": self.poll_key} if self.poll_key is not None else {})
            return web.Response(status=status)
        if path.startswith("/webcam"):
            return web.Response(body=JPEG, content_type="image/jpeg")
        return web.Response(status=404)

    def sent(self, suffix, method=None):
        return [r for r in self.requests if r["path"].endswith(suffix)
                and (method is None or r["method"] == method)]


def with_printer(fake, scenario, **cfg):
    async def main():
        server = TestServer(fake.app)
        await server.start_server()
        printer = OctoPrintPrinter({"id": "op", "name": "OP", "type": "octoprint", "host": "127.0.0.1",
                                    "port": 80, "api_key": KEY, **cfg}, lambda s: None)
        printer.base = str(server.make_url("")).rstrip("/")
        try:
            return await scenario(printer, server)
        finally:
            await printer.close()
            await server.close()
    return asyncio.run(main())


def test_base_includes_port_and_path():
    printer = OctoPrintPrinter({"id": "op", "name": "OP", "type": "octoprint", "host": "192.0.2.50",
                                "port": 8080, "path": "/octoprint/", "api_key": KEY}, lambda s: None)
    assert printer.base == "http://192.0.2.50:8080/octoprint"
    assert printer._headers["X-Api-Key"] == KEY
    assert printer._headers["X-OctoPrint-Api-Version"] == "2.0.0"


def test_version_probe_accepts_and_rejects():
    fake = FakeOctoPrint()

    async def scenario(p, server):
        task = asyncio.create_task(p.run())
        await asyncio.sleep(0.3)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return p.state.online, p.state.can_upload
    online, can_upload = with_printer(fake, scenario)
    assert online and can_upload
    assert fake.sent("/api/version")[0]["headers"]["X-Api-Key"] == KEY

    fake2 = FakeOctoPrint()
    fake2.version = {"text": "Something else", "server": "1"}

    async def reject(p, server):
        await asyncio.wait_for(p.run(), 3)
        return p.state.message
    assert "does not look like an OctoPrint" in with_printer(fake2, reject)


def test_auth_failure_sets_message():
    fake = FakeOctoPrint()
    fake.version_status = 403

    async def scenario(p, server):
        await asyncio.wait_for(p.run(), 3)
        return p.state.message, p.state.online
    message, online = with_printer(fake, scenario)
    assert message == "Sign-in failed: check the API key."
    assert not online


def state_from(printer, job, **kw):
    state = PrinterState(id="op", name="OP", kind="octoprint")
    apply_state(state, printer, job, **kw)
    return state


def test_state_mapping_flags_table():
    printing = printer_payload(operational=True, printing=True)
    assert state_from(printing, job_payload("Printing")).status == "printing"
    paused = printer_payload(operational=True, paused=True)
    assert state_from(paused, job_payload("Paused")).status == "paused"
    pausing = printer_payload(text="Pausing", operational=True, pausing=True)
    state = state_from(pausing, job_payload("Pausing"))
    assert (state.status, state.message) == ("unknown", "Pausing")      # neither a start nor an end
    cancelling = printer_payload(text="Cancelling", operational=True, cancelling=True)
    assert state_from(cancelling, job_payload()).status == "unknown"       # neither an end nor a start
    error = printer_payload(text="Printer halted", operational=True, error=True)
    state = state_from(error, job_payload(error="boom"))
    assert (state.status, state.error) == ("error", "Printer halted")
    heating = printer_payload(text="Heating", operational=True, ready=False)
    assert state_from(heating, job_payload()).status == "busy"
    ready = printer_payload(operational=True, ready=True)
    assert state_from(ready, job_payload()).status == "standby"
    # unknown job vocabulary: busy, text kept verbatim, never an unknown status
    state = state_from({}, {"state": "FirmwareSomething"})
    assert (state.status, state.message) == ("busy", "FirmwareSomething")
    # 409 on /api/printer: keep the previous status for this poll
    state = state_from({}, job_payload("Printing"), previous_status="printing", not_operational=True)
    assert state.status == "printing"
    assert state.message == "The printer is not operational."


def test_complete_one_cycle_after_printing():
    ready = printer_payload(operational=True, ready=True)
    state = PrinterState(id="op", name="OP", kind="octoprint", status="printing")
    apply_state(state, ready, job_payload("Operational", 100.0), previous_status="printing", had_job=True)
    assert state.status == "complete" and state.progress == 1.0 and state.remaining_s == 0
    apply_state(state, ready, job_payload("Operational", 100.0), previous_status="complete", had_job=True)
    assert state.status == "standby"


def test_progress_percent_becomes_fraction_and_times():
    printing = printer_payload(operational=True, printing=True)
    state = state_from(printing, job_payload("Printing", 42.0))
    assert state.progress == 0.42
    assert state.elapsed_s == 120 and state.remaining_s == 600
    assert state.filename == "Benchy.gcode"          # display name wins over the internal name


def test_heaters_from_temperature_payload():
    payload = printer_payload(operational=True, ready=True)
    payload["temperature"] = {"tool0": {"actual": 24.0, "target": None},
                              "tool1": {"actual": 201.0, "target": 210.0},
                              "bed": {"actual": 59.5, "target": 60.0},
                              "chamber": {"actual": 30.0, "target": 0}}
    state = state_from(payload, job_payload())
    heaters = {h.id: h for h in state.heaters}
    assert heaters["tool0"].target == 0.0 and heaters["tool0"].label == "Head 1"
    assert heaters["tool1"].label == "Head 2" and heaters["tool1"].actual == 201.0
    assert heaters["bed"].kind == "bed"
    assert all(not h.settable for h in state.heaters)
    assert "chamber" not in heaters
    single = state_from(printer_payload(operational=True, ready=True), job_payload())
    assert single.heaters[0].label == "Nozzle"


def test_camera_url_shapes():
    stream, snapshot = camera_urls({"webcam": {"webcams": [{"compat": {"stream": "/s", "snapshot": "/snap"}}]}})
    assert (stream, snapshot) == ("/s", "/snap")
    stream, snapshot = camera_urls({"webcam": {"webcams": [{"stream": "/plain"}]}})
    assert stream == "/plain" and snapshot is None
    stream, snapshot = camera_urls({"webcam": {"stream": "/classic", "snapshot": "/shot"}})
    assert (stream, snapshot) == ("/classic", "/shot")
    assert camera_urls({"webcam": {"webcams": [], "stream": None}}) == (None, None)
    assert camera_urls({}) == (None, None)


def test_camera_detect_and_snapshot_same_host():
    fake = FakeOctoPrint()

    async def scenario(p, server):
        await p._detect_camera()
        shot = await p.snapshot()
        return p.state.camera, p._stream_url, p._snapshot_url, shot[0] if shot else None
    camera, stream, snapshot, body = with_printer(fake, scenario)
    assert camera and stream.endswith("/webcam/?action=stream") and snapshot.endswith("action=snapshot")
    assert body == JPEG
    snap_request = fake.sent("/webcam/?action=snapshot")[0]
    assert snap_request["headers"]["X-Api-Key"] == KEY


def test_camera_key_never_to_foreign_host():
    printer = OctoPrintPrinter({"id": "op", "name": "OP", "type": "octoprint", "host": "192.0.2.50",
                                "api_key": KEY}, lambda s: None)
    assert printer._camera_headers("http://192.0.2.50/webcam/?action=stream")["X-Api-Key"] == KEY
    assert printer._camera_headers("http://192.0.2.99/cam") == {}


def test_camera_forbidden_settings_still_online():
    fake = FakeOctoPrint()
    fake.settings_status = 403

    async def scenario(p, server):
        await p._detect_camera()
        return p.state.camera, p.state.camera_note
    camera, note = with_printer(fake, scenario)
    assert not camera and "no camera" in note


def test_upload_multipart_and_both_success_codes():
    for status in (200, 201):
        fake = FakeOctoPrint()
        fake.upload_status = status

        async def scenario(p, server):
            await p.upload("benchy.gcode", b"G28\n")
        with_printer(fake, scenario)
        sent = fake.sent("/api/files/local", "POST")[0]
        form = sent["form"]
        assert form["file"]["filename"] == "benchy.gcode" and form["file"]["data"] == b"G28\n"
        assert form["select"]["data"] == b"false" and form["print"]["data"] == b"false"
        assert sent["headers"]["X-Api-Key"] == KEY


def test_upload_errors_and_bad_names():
    fake = FakeOctoPrint()
    fake.upload_status = 409

    async def busy(p, server):
        await p.upload("benchy.gcode", b"G28")
    try:
        with_printer(fake, busy)
        raise AssertionError("expected PrinterError")
    except PrinterError as exc:
        assert "busy" in str(exc)
    fake415 = FakeOctoPrint()
    fake415.upload_status = 415
    try:
        with_printer(fake415, busy)
        raise AssertionError("expected PrinterError")
    except PrinterError as exc:
        assert "did not accept" in str(exc)

    async def bad(p, server):
        for name in ("model.stl", "sub/model.gcode", "bad\\name.gcode"):
            try:
                await p.upload(name, b"G28")
                raise AssertionError(name)
            except PrinterError:
                pass
    with_printer(FakeOctoPrint(), bad)


def test_start_print_selects_with_print_true():
    fake = FakeOctoPrint()

    async def scenario(p, server):
        await p.start_print("benchy.gcode")
        p.state.status = "printing"
        try:
            await p.start_print("benchy.gcode")
            raise AssertionError("expected PrinterError")
        except PrinterError as exc:
            assert "already printing" in str(exc)
    with_printer(fake, scenario)
    sent = [r for r in fake.requests if "/api/files/local/" in r["path"]][0]
    assert sent["json"] == {"command": "select", "print": True}
    assert sent["path"].endswith("/api/files/local/benchy.gcode")

    fake2 = FakeOctoPrint()
    fake2.start_status = 409

    async def conflict(p, server):
        await p.start_print("benchy.gcode")
    try:
        with_printer(fake2, conflict)
        raise AssertionError("expected PrinterError")
    except PrinterError as exc:
        assert "cannot start" in str(exc)


def test_pause_resume_cancel_send_explicit_action():
    fake = FakeOctoPrint()

    async def scenario(p, server):
        await p.pause()
        await p.resume()
        await p.cancel()
        p.state.status = "printing"
        fake.job_command_status = 409
        for call in (p.pause, p.resume, p.cancel):
            try:
                await call()
                raise AssertionError("expected PrinterError")
            except PrinterError as exc:
                assert "cannot" in str(exc)
    with_printer(fake, scenario)
    bodies = [r["json"] for r in fake.sent("/api/job", "POST")]
    assert bodies[:3] == [{"command": "pause", "action": "pause"},
                          {"command": "pause", "action": "resume"},
                          {"command": "cancel"}]


def test_setpoints_not_supported():
    async def scenario(p, server):
        for call in (lambda: p.set_temperature("tool0", 210), lambda: p.set_fan("fan0", 0.5), p.heaters_off):
            try:
                await call()
                raise AssertionError("expected NotSupported")
            except NotSupported:
                pass
    with_printer(FakeOctoPrint(), scenario)


async def _no_sleep(_seconds):
    return None


def test_appkeys_probe_request_poll_grant_and_deny():
    fake = FakeOctoPrint()

    async def scenario(server):
        base = str(server.make_url("")).rstrip("/")
        assert await probe_appkeys(base) is True
        asked = await request_appkey(base)
        assert asked["token"] == "tok-1" and asked["poll_url"] == base + "/plugin/appkeys/poll/xyz"
        assert asked["auth_dialog"]
        key = await poll_appkey(base, asked["poll_url"], timeout_s=5, sleep=_no_sleep)
        return key
    server = TestServer(fake.app)
    key = asyncio.run(_run_with(server, scenario))
    assert key == KEY
    assert len([r for r in fake.requests if "appkeys/poll" in r["path"]]) >= 3
    assert not fake.decision_called

    fake2 = FakeOctoPrint()
    fake2.appkeys_probe = 404
    fake2.poll_results = [404]
    server2 = TestServer(fake2.app)

    async def deny(server):
        base = str(server.make_url("")).rstrip("/")
        assert await probe_appkeys(base) is False
        asked = await request_appkey(base)
        return await poll_appkey(base, asked["poll_url"], timeout_s=5, sleep=_no_sleep)
    assert asyncio.run(_run_with(server2, deny)) is None


async def _run_with(server, scenario):
    await server.start_server()
    try:
        return await scenario(server)
    finally:
        await server.close()


def test_appkeys_poll_expires():
    fake = FakeOctoPrint()
    fake.poll_results = [202]
    server = TestServer(fake.app)

    async def scenario(srv):
        base = str(srv.make_url("")).rstrip("/")
        asked = await request_appkey(base)
        await poll_appkey(base, asked["poll_url"], timeout_s=0.05, sleep=_no_sleep)
    try:
        asyncio.run(_run_with(server, scenario))
        raise AssertionError("expected PrinterError")
    except PrinterError as exc:
        assert "Pairing expired" in str(exc)


def test_poll_publishes_and_goes_offline_on_transport_error():
    fake = FakeOctoPrint()
    fake.printer = printer_payload(operational=True, printing=True)
    fake.job = job_payload("Printing", 10.0)
    seen = []

    async def main():
        server = TestServer(fake.app)
        await server.start_server()
        printer = OctoPrintPrinter({"id": "op", "name": "OP", "type": "octoprint", "host": "127.0.0.1",
                                    "api_key": KEY}, lambda s: seen.append(s.status))
        printer.base = str(server.make_url("")).rstrip("/")
        try:
            await printer._poll_once()
            assert printer.state.status == "printing" and printer.state.progress == 0.1
            await server.close()
            try:
                await printer._poll_once()
                raise AssertionError("expected transport error")
            except (Exception,) as exc:
                assert type(exc).__name__ in ("ClientConnectorError", "ClientError", "TimeoutError",
                                              "ServerDisconnectedError")
        finally:
            await printer.close()
            await server.close()
    asyncio.run(main())
    assert "printing" in seen


def test_config_normalizes_octoprint_and_masks_key():
    out = normalize_printer({"type": "octoprint", "name": "OP", "host": "192.0.2.50", "port": 8080,
                             "path": "octoprint/", "api_key": KEY}, set())
    assert out["port"] == 8080 and out["path"] == "/octoprint" and out["api_key"] == KEY
    masked = mask_secrets(out)
    assert masked["api_key"] == "********"          # the key stays a secret like the other access codes
    for bad in ("/x?y=1", "/x//y", "/x y", "/x#frag"):
        broken = normalize_printer({"type": "octoprint", "name": "OP", "host": "192.0.2.50",
                                    "path": bad, "api_key": KEY}, set())
        assert broken["path"] == ""


def test_inconclusive_flags_fall_through_to_job_state():
    # review IMPORTANT-3: partial flags must never keep the previous status forever
    printer = {"state": {"text": "Offline", "flags": {"operational": False, "ready": False, "sdReady": False}}}
    assert map_status(printer, {"state": "Offline"}, "printing")[0] == "error"
    assert map_status(printer, {"state": "Printing"}, "standby")[0] == "printing"
    assert map_status(printer, {}, "printing")[0] == "busy"
    closed = printer_payload(text="Closed", closedOrError=True, operational=False)
    assert map_status(closed, job_payload())[0] == "error"
    both = printer_payload(operational=True, pausing=True, paused=True)
    assert map_status(both, job_payload("Paused"))[0] == "paused"


def test_settings_500_camera_probe_is_not_fatal():
    fake = FakeOctoPrint()
    fake.settings_status = 500

    async def scenario(p, server):
        await p._detect_camera()
        assert not p.state.camera and "no camera" in p.state.camera_note
        await p._poll_once()
        return p.state.status
    assert with_printer(fake, scenario) == "standby"


def test_mid_poll_auth_failure_and_read_only_control():
    fake = FakeOctoPrint()
    fake.job_status = 403

    async def auth(p, server):
        await p._poll_once()
    try:
        with_printer(fake, auth)
        raise AssertionError("expected _AuthFailed")
    except Exception as exc:
        assert type(exc).__name__ == "_AuthFailed"
    control_fake = FakeOctoPrint()
    control_fake.job_command_status = 403

    async def pause(p, server):
        await p.pause()
    try:
        with_printer(control_fake, pause)
        raise AssertionError("expected PrinterError")
    except PrinterError as exc:
        assert "may not control" in str(exc)


def test_start_print_rejects_paths_and_poll_keyless_grant_is_denied():
    fake = FakeOctoPrint()

    async def start(p, server):
        try:
            await p.start_print("folder/job.gcode")
            raise AssertionError("expected PrinterError")
        except PrinterError as exc:
            assert "not valid" in str(exc)
        base = str(server.make_url("")).rstrip("/")
        fake.poll_results = [200]
        fake.poll_key = None
        assert await poll_appkey_once(base, "/plugin/appkeys/poll/xyz") == ("denied", None)
        assert await poll_appkey(base, "/plugin/appkeys/poll/xyz", timeout_s=5, sleep=_no_sleep) is None
    with_printer(fake, start)


def test_refresh_keeps_one_cycle_complete():
    state = PrinterState(id="op", name="OP", kind="octoprint", status="printing")
    ready = printer_payload(operational=True, ready=True)
    apply_state(state, ready, job_payload("Operational", 100.0), previous_status="printing", had_job=True)
    assert state.status == "complete"
    printer = OctoPrintPrinter({"id": "op", "name": "OP", "type": "octoprint", "host": "127.0.0.1", "api_key": KEY},
                               lambda s: None)
    printer.state = state
    printer._last = (ready, job_payload("Operational", 100.0))
    printer.refresh()
    assert printer.state.status == "complete"


def test_camera_key_never_to_same_hostname_different_port():
    printer = OctoPrintPrinter({"id": "op", "name": "OP", "type": "octoprint", "host": "127.0.0.1",
                                "port": 5099, "api_key": KEY}, lambda s: None)
    assert printer._camera_headers("http://127.0.0.1:5099/webcam/?action=snapshot")["X-Api-Key"] == KEY
    assert printer._camera_headers("http://127.0.0.1:5098/snap") == {}      # same host, other origin
    assert printer._camera_headers("https://127.0.0.1:5099/snap") == {}     # other scheme
    assert printer._camera_headers("http://127.0.0.1/snap") == {}            # default port 80 != 5099


def test_pausing_wins_over_printing_flags():
    payload = printer_payload(text="Pausing", operational=True, printing=True, pausing=True, paused=False)
    assert map_status(payload, job_payload("Pausing")) == ("unknown", "Pausing", "")
    paused = printer_payload(operational=True, printing=True, pausing=True, paused=True)
    assert map_status(paused, job_payload("Paused"))[0] == "paused"


def test_complete_with_null_file_while_printing():
    fake = FakeOctoPrint()
    null_file = {"state": "Printing", "error": None,
                 "file": {"name": None, "display": None, "path": None, "size": None, "date": None},
                 "progress": {"completion": 55.0, "printTime": 20, "printTimeLeft": 10}}

    async def scenario(p, server):
        fake.job = null_file
        fake.printer = printer_payload(operational=True, printing=True)
        await p._poll_once()
        assert p.state.status == "printing" and p._had_job
        fake.job = {**null_file, "state": "Operational",
                    "file": {"name": "benchy.gcode", "display": "Benchy.gcode"},
                    "progress": {"completion": 100.0, "printTime": 39, "printTimeLeft": 0}}
        fake.printer = printer_payload(operational=True, ready=True)
        await p._poll_once()
        assert p.state.status == "complete" and p.state.progress == 1.0 and p.state.remaining_s == 0
        await p._poll_once()
        assert p.state.status == "standby"
    with_printer(fake, scenario)


def test_job_commands_reject_unexpected_200():
    fake = FakeOctoPrint()
    fake.job_command_status = 200

    async def scenario(p, server):
        with pytest.raises(PrinterError):
            await p.pause()
        fake.start_status = 200
        with pytest.raises(PrinterError):
            await p.start_print("benchy.gcode")
    with_printer(fake, scenario)


def test_redirect_never_carries_api_key_or_upload_to_another_origin():
    fake = FakeOctoPrint()
    seen = []

    async def scenario(p, server):
        app = web.Application()

        async def collect(request):
            seen.append({"key": request.headers.get("X-Api-Key"), "body": await request.text()})
            return web.Response(status=200)
        app.router.add_route("*", "/collect", collect)
        collector = TestServer(app)
        await collector.start_server()
        try:
            fake.redirect_to = str(collector.make_url("/collect"))
            with pytest.raises(PrinterError):
                await p._request("GET", "/api/version")
            with pytest.raises(PrinterError):
                await p.upload("benchy.gcode", b"G1 X1\n")
            assert seen == []
        finally:
            await collector.close()
    with_printer(fake, scenario)


def test_same_origin_url_resolves_prefix_and_rejects_foreign_origins():
    base = "http://192.0.2.50:8080/printer"
    assert same_origin_url(base, "/plugin/appkeys/auth/token") == "http://192.0.2.50:8080/printer/plugin/appkeys/auth/token"
    assert same_origin_url(base, "plugin/appkeys/auth") == "http://192.0.2.50:8080/printer/plugin/appkeys/auth"
    assert same_origin_url(base, "http://192.0.2.50:8080/printer/login") == "http://192.0.2.50:8080/printer/login"
    assert same_origin_url("http://192.0.2.50", "/loginp") == "http://192.0.2.50/loginp"
    assert same_origin_url(base, "https://192.0.2.200/login") is None
    assert same_origin_url(base, "http://192.0.2.50:9999/printer/login") is None
    assert same_origin_url(base, "javascript:alert(1)") is None
    assert same_origin_url(base, "ftp://192.0.2.50/printer/x") is None
    assert same_origin_url(base, "http://user:pass@192.0.2.50:8080/printer/login") is None
    assert same_origin_url(base, None) is None
    assert same_origin_url(base, "") is None


def test_appkey_poll_keeps_path_prefix():
    fake = FakeOctoPrint()

    async def scenario(p, server):
        fake.poll_results = [200]
        base = str(server.make_url("")).rstrip("/") + "/printer"
        state, key = await poll_appkey_once(base, "/plugin/appkeys/poll/xyz")
        assert (state, key) == ("granted", KEY)
        assert fake.requests[-1]["path"].startswith("/printer/plugin/appkeys/poll/")
    with_printer(fake, scenario)


# --- A type change does not carry a masked credential to the new protocol ---------------------------------------
def _restore_one(new_printer, old_printer):
    from ampi import config as config_module
    new = {"printers": [new_printer]}
    old = {"printers": [old_printer]}
    return config_module.restore_secrets(new, old)["printers"][0]


@pytest.mark.parametrize("old_type,new_type,key", [
    ("octoprint", "moonraker", "api_key"),       # both send X-Api-Key
    ("prusalink", "reprap", "password"),         # both use a password field
    ("bambu", "flashforge", "access_code"),      # both use access_code
])
def test_a_type_change_drops_the_masked_secret(old_type, new_type, key):
    from ampi.config import MASK
    out = _restore_one({"id": "p1", "type": new_type, "host": "192.0.2.60", key: MASK},
                       {"id": "p1", "type": old_type, "host": "192.0.2.50", key: "old-secret"})
    assert out[key] == ""


def test_the_same_type_keeps_the_masked_secret_and_the_camera_password_follows_the_camera():
    from ampi.config import MASK
    old = {"id": "p1", "type": "octoprint", "host": "192.0.2.50", "api_key": "k1",
           "camera_url": "rtsp://192.0.2.70/s1", "camera_password": "cam"}
    same = _restore_one({**old, "host": "192.0.2.51", "api_key": MASK, "camera_password": MASK}, old)
    assert same["api_key"] == "k1" and same["camera_password"] == "cam"
    # another printer type, same camera: the camera's password stays, the printer's key does not
    other = _restore_one({**old, "type": "moonraker", "api_key": MASK, "camera_password": MASK}, old)
    assert other["api_key"] == "" and other["camera_password"] == "cam"


def test_saving_an_octoprint_printer_as_moonraker_clears_its_key(tmp_path):
    from ampi.config import MASK, Config
    cfg = Config(tmp_path / "config.json")
    cfg.update({"printers": [{"id": "p1", "name": "P1", "type": "octoprint", "host": "192.0.2.50",
                              "api_key": "octo-key"}]})
    assert cfg.printer("p1")["api_key"] == "octo-key"
    cfg.update({"printers": [{"id": "p1", "name": "P1", "type": "moonraker", "host": "192.0.2.60",
                              "port": 7125, "api_key": MASK}]})
    assert cfg.printer("p1")["type"] == "moonraker"
    assert cfg.printer("p1")["api_key"] == ""


# --- The pairing poll goes to the printer only ----------------------------------------------------------------
@pytest.mark.parametrize("location", ["{foreign}/collect", "//192.0.2.200:8080/collect", "", "ftp://{host}/poll",
                                      "http://user:pw@{host}/plugin/appkeys/poll/xyz"])
def test_a_pairing_poll_address_elsewhere_is_refused_before_any_request(location):
    fake, collector = FakeOctoPrint(), FakeOctoPrint()

    async def scenario():
        server, other = TestServer(fake.app), TestServer(collector.app)
        await server.start_server()
        await other.start_server()
        try:
            base = str(server.make_url("")).rstrip("/")
            host = base.split("//", 1)[1]
            fake.poll_location = location.format(foreign=str(other.make_url("")).rstrip("/"), host=host)
            with pytest.raises(PrinterError):
                await request_appkey(base)
            with pytest.raises(PrinterError):            # a stash from older code: refused again before polling
                await poll_appkey_once(base, fake.poll_location or "")
        finally:
            await server.close()
            await other.close()
    asyncio.run(scenario())
    assert collector.requests == []
    assert not [r for r in fake.requests if "appkeys/poll" in r["path"]]
