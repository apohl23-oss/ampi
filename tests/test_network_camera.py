"""Network cameras (RTSP streams) for every printer type: stream capture with a login kept apart from the
address and scrubbed from every error line (ampi/local_camera.py), the sign-in settings in the config, the
reserved keys for building blocks, and the report anonymisation."""

import asyncio
import logging
import sys
import textwrap
import time
import types

import pytest

from ampi import config, diagnose, local_camera, plugins
from ampi.i18n import tr, tr_marked
from ampi.plugin_process.kinds.printer import own_settings
from ampi.printers.base import PrinterError

USER = "admin"
PASSWORD = "geheim"

LOGIN_TEXT = ("The camera refused the user name or password. Enter them under “Sign-in for a network camera” in "
              "the printer's settings.")
NO_STREAM_TEXT = ("The camera has no stream at this address. “Find a network camera” in the printer's settings "
                  "reads the right one from the camera.")
NO_ANSWER_TEXT = "The network camera does not answer at this address. Check that it is on and in the home network."

# A fake capture program: JPEG-like frames, like tests/test_local_camera.py's FAKE (copied, not imported).
FAKE = textwrap.dedent("""
    import sys, time
    count, delay = int(sys.argv[1]), float(sys.argv[2])
    size = int(sys.argv[3]) if len(sys.argv) > 3 else 40
    for i in range(count):
        frame = b"\\xff\\xd8" + str(i).encode() + b"x" * size + b"\\xff\\xd9"
        sys.stdout.buffer.write(frame[:20]); sys.stdout.buffer.flush()
        sys.stdout.buffer.write(frame[20:]); sys.stdout.buffer.flush()
        time.sleep(delay)
""")
FAILING = [sys.executable, "-c",
           "import sys; sys.stderr.write('rtsp://admin:geheim@192.0.2.60/s1: 401 Unauthorized\\n'); sys.exit(1)"]


@pytest.fixture(autouse=True)
def clear_cameras():
    local_camera.CAMERAS.clear()
    yield
    local_camera.CAMERAS.clear()


@pytest.fixture
def fake(tmp_path):
    script = tmp_path / "fake_capture.py"
    script.write_text(FAKE, encoding="utf-8")
    return lambda count=100000, delay=0.02, size=40: [sys.executable, str(script), str(count), str(delay),
                                                       str(size)]


def stream_camera(tools=("ffmpeg", None), user=USER, password=PASSWORD):
    return local_camera.LocalCamera("rtsp://192.0.2.60/s1", tools=lambda: tools, user=user, password=password)


# --- 1. Address kinds -------------------------------------------------------------------------------------------------
def test_rtsp_and_rtsps_are_streams_other_addresses_are_not():
    for address in ("rtsp://192.0.2.60/s1", "rtsps://192.0.2.60/s1", "RTSP://192.0.2.60/s1",
                    "RtsPs://192.0.2.60/s1", "  rtsp://192.0.2.60/s1", " rtsps://192.0.2.60/s1 "):
        assert local_camera.is_stream(address), address
        assert local_camera.captured(address), address
    for address in ("usb:USB Camera", "rpicam:0", "http://192.0.2.60/video", "https://192.0.2.60/",
                    "rtsp:192.0.2.60", "", None):
        assert not local_camera.is_stream(address), address
    assert local_camera.captured("usb:USB Camera") and local_camera.captured("rpicam:0")
    assert not local_camera.captured("http://192.0.2.60/video")


# --- 2. with_login ----------------------------------------------------------------------------------------------------
def test_with_login_percent_encodes_user_and_password():
    assert local_camera.with_login("rtsp://192.0.2.60:554/s1", USER, "p@ss:w/rd") == \
        "rtsp://admin:p%40ss%3Aw%2Frd@192.0.2.60:554/s1"
    assert local_camera.with_login("rtsps://192.0.2.60/s1", "a b", PASSWORD) == \
        "rtsps://a%20b:geheim@192.0.2.60/s1"


def test_with_login_keeps_an_address_that_has_a_login_and_leaves_an_unlogged_one_unchanged():
    url = "rtsp://someone:elsewhere@192.0.2.60/s1"
    assert local_camera.with_login(url, USER, PASSWORD) == url
    assert local_camera.with_login("rtsp://192.0.2.60/s1", "", "") == "rtsp://192.0.2.60/s1"
    assert local_camera.with_login("rtsp://192.0.2.60/s1", USER, "") == "rtsp://admin@192.0.2.60/s1"


# --- 3. stream_commands -----------------------------------------------------------------------------------------------
def test_stream_commands_try_tcp_first_and_write_mjpeg_to_stdout():
    url = "rtsp://admin:geheim@192.0.2.60/s1"
    ways = local_camera.stream_commands(url, "ffmpeg")
    assert len(ways) == 2
    first, second = ways[0][1], ways[1][1]
    assert first[first.index("-rtsp_transport") + 1] == "tcp"
    assert "-rtsp_transport" not in second
    for argv in (first, second):
        assert argv[argv.index("-i") + 1] == url
        assert "-timeout" not in argv
        assert argv[argv.index("-f") + 1] == "mjpeg" and argv[-1] == "-"
    assert local_camera.stream_commands(url, None) == []
    assert local_camera.stream_commands(url, "") == []
    assert local_camera.stream_commands("", "ffmpeg") == []
    assert local_camera.stream_commands(None, "ffmpeg") == []


# --- 4. scrub_stream ----------------------------------------------------------------------------------------------------
def test_scrub_stream_removes_every_secret_and_keeps_host_and_path():
    line = "[rtsp @ 0x55d1234] Server returned 401 for rtsp://admin:geheim%40x@192.0.2.60:554/s1"
    scrubbed = local_camera.scrub_stream(line, ["geheim@x", "admin"])
    assert "geheim" not in scrubbed and "geheim%40x" not in scrubbed and "admin" not in scrubbed
    assert "192.0.2.60" in scrubbed and "/s1" in scrubbed
    assert "[rtsp" not in scrubbed and "0x55d1234" not in scrubbed


# --- 5. explain_stream --------------------------------------------------------------------------------------------------
def test_explain_stream_says_what_the_errors_mean():
    assert local_camera.explain_stream(["Server returned 401 Unauthorized"]) == tr(LOGIN_TEXT)
    assert local_camera.explain_stream(["401 Unauthorized"]) == tr(LOGIN_TEXT)
    assert local_camera.explain_stream(["404 Not Found"]) == tr(NO_STREAM_TEXT)
    for line in ("Connection refused", "Connection timed out", local_camera.NO_IMAGE):
        assert local_camera.explain_stream([line]) == tr(NO_ANSWER_TEXT), line
    assert local_camera.explain_stream(["Invalid data found when processing input"]) == ""
    assert local_camera.explain_stream([]) == ""


# --- 6. LocalCamera basics --------------------------------------------------------------------------------------------
def test_a_stream_without_ffmpeg_names_the_missing_program_and_reports_its_mode():
    cam = stream_camera(tools=(None, None))
    assert cam.stream
    assert cam.missing_tool() == tr_marked(local_camera.STREAM_NOTE)
    assert cam.info()["mode"] == "stream-rtsp"
    assert stream_camera(tools=("ffmpeg", None)).missing_tool() == ""
    secure = local_camera.LocalCamera("rtsps://192.0.2.60/s1", tools=lambda: (None, None))
    assert secure.info()["mode"] == "stream-rtsps"


# --- 7./8. Capture --------------------------------------------------------------------------------------------------------
def test_a_stream_is_captured_with_its_login_and_without_a_warm_up_delay(fake, monkeypatch):
    recorded = []

    def fake_commands(url, ffmpeg):
        recorded.append(url)
        return [("encode", fake(delay=0.01))]
    monkeypatch.setattr(local_camera, "stream_commands", fake_commands)
    monkeypatch.setattr(local_camera, "WARMUP_S", 5.0)      # a USB camera would wait this long; a stream must not
    monkeypatch.setattr(local_camera, "KEEP_S", 0.4)
    cam = stream_camera()

    async def scenario():
        start = time.monotonic()
        body = await cam.capture_one()
        assert body.startswith(b"\xff\xd8") and body.endswith(b"\xff\xd9")
        assert time.monotonic() - start < 2.0               # no warm-up delay for a stream
        await cam.stop()
    asyncio.run(scenario())
    assert recorded == [local_camera.with_login("rtsp://192.0.2.60/s1", USER, PASSWORD)]


def test_a_failing_stream_says_the_login_is_refused_and_shows_no_secret(monkeypatch, caplog):
    monkeypatch.setattr(local_camera, "stream_commands", lambda url, ffmpeg: [("encode", list(FAILING))])
    cam = stream_camera()

    async def scenario():
        with caplog.at_level(logging.INFO, logger="ampi.local_camera"):
            with pytest.raises(PrinterError) as error:
                await cam.capture_one()
        return str(error.value)
    message = asyncio.run(scenario())
    assert message == tr(LOGIN_TEXT)
    assert "geheim" not in cam.error and "admin" not in cam.error
    assert "geheim" not in caplog.text and "admin" not in str(message)


# --- 9. camera() registry -----------------------------------------------------------------------------------------------
def test_camera_registers_one_capture_per_address_and_login_not_per_secret_text():
    first = local_camera.camera("rtsp://192.0.2.60/s1", USER, PASSWORD)
    assert local_camera.camera("rtsp://192.0.2.60/s1", USER, PASSWORD) is first
    assert local_camera.camera("rtsp://192.0.2.60/s1", USER, "anderen") is not first
    assert local_camera.camera("rtsp://192.0.2.60/s1") is not first
    for key in local_camera.CAMERAS:
        assert PASSWORD not in key and USER not in key


# --- 10. attach -----------------------------------------------------------------------------------------------------------
def make_driver(cfg, kind="moonraker"):
    driver = types.SimpleNamespace(cfg=dict(cfg), kind=kind, state=types.SimpleNamespace(camera=True,
                                                                                          camera_note=""),
                                   on_update=lambda state: None)
    driver.snapshot, driver.frames, driver.camera_info = "eigene", "eigene", "eigene"
    return driver


def test_attach_gives_a_stream_drivers_camera_to_the_driver_with_its_login():
    driver = make_driver({"camera_url": "rtsp://192.0.2.60/s1", "camera_user": USER,
                          "camera_password": PASSWORD})
    local_camera.attach(driver)
    cam = local_camera.camera("rtsp://192.0.2.60/s1", USER, PASSWORD)
    assert driver.snapshot == cam.snapshot and driver.frames == cam.frames
    assert driver.camera_info() == cam.info()
    assert driver.camera_info()["mode"] == "stream-rtsp"
    assert (cam._user, cam._password) == (USER, PASSWORD)


def test_attach_leaves_a_demo_driver_and_an_http_camera_alone():
    for driver in (make_driver({"camera_url": "rtsp://192.0.2.60/s1", "camera_user": USER,
                                "camera_password": PASSWORD}, kind="demo"),
                   make_driver({"camera_url": "http://192.0.2.60/video", "camera_user": USER,
                                "camera_password": PASSWORD})):
        local_camera.attach(driver)
        assert driver.snapshot == "eigene" and driver.frames == "eigene" and driver.camera_info == "eigene"


# --- 11. normalize_printer ----------------------------------------------------------------------------------------------
def printer(**changes):
    data = {"id": "drucker1", "name": "Drucker 1", "type": "moonraker"}
    data.update(changes)
    return config.normalize_printer(data, set())


def test_normalize_printer_keeps_the_camera_login_for_every_printer_type():
    for kind in ("moonraker", "bambu", "reprap", "beispiel"):        # "beispiel" is a building block's type
        out = printer(type=kind, camera_user="  admin  ", camera_password="  geheim  ")
        assert out["camera_user"] == "admin", kind                    # the user name is stripped
        assert out["camera_password"] == "  geheim  ", kind           # the password is not


def test_normalize_printer_stores_no_empty_camera_login_not_even_for_a_block():
    for kind in ("moonraker", "beispiel"):
        out = printer(type=kind, camera_user="   ", camera_password="")
        assert "camera_user" not in out and "camera_password" not in out, kind
        out = printer(type=kind)
        assert "camera_user" not in out and "camera_password" not in out, kind


def test_normalize_printer_cuts_the_camera_login_to_the_maximum_length():
    out = printer(camera_user="u" * (config.MAX_CAMERA_LOGIN + 20),
                  camera_password="p" * (config.MAX_CAMERA_LOGIN + 20))
    assert len(out["camera_user"]) == config.MAX_CAMERA_LOGIN
    assert len(out["camera_password"]) == config.MAX_CAMERA_LOGIN


# --- 12. mask_secrets / restore_secrets ---------------------------------------------------------------------------------
def test_mask_secrets_masks_the_camera_password_but_not_the_user_name():
    assert "camera_password" in config.SECRET_KEYS and "camera_user" not in config.SECRET_KEYS
    masked = config.mask_secrets([{"id": "drucker1", "camera_user": USER, "camera_password": PASSWORD}])
    assert masked == [{"id": "drucker1", "camera_user": USER, "camera_password": config.MASK}]


def test_restore_secrets_puts_the_saved_camera_password_back_by_printer_id():
    saved = [{"id": "drucker1", "camera_password": "erstes-geheimnis"},
             {"id": "drucker2", "camera_password": "zweites-geheimnis"}]
    masked = config.mask_secrets(saved)
    restored = config.restore_secrets(list(reversed(masked)), saved)     # other order: the id decides
    assert [p["camera_password"] for p in restored] == ["zweites-geheimnis", "erstes-geheimnis"]


# --- 13. Reserved keys / manifest / own_settings ------------------------------------------------------------------------
def manifest_data(**changes):
    data = {"id": "printer.beispiel", "kind": "printer", "key": "beispiel", "name": "Beispiel",
            "version": "1.0.0", "api": ">=1.0,<2", "entry": "beispiel_driver:Beispiel"}
    data.update(changes)
    return data


def test_the_camera_login_keys_are_reserved_for_printer_building_blocks():
    assert {"camera_user", "camera_password"} <= set(plugins.RESERVED_FIELD_KEYS["printer"])
    for key in ("camera_password", "camera_user"):
        with pytest.raises(plugins.PluginError):
            plugins.Manifest.from_dict(manifest_data(fields=[{"key": key, "label": "Kamera"}]))


def test_own_settings_never_passes_the_camera_login_to_a_block():
    manifest = plugins.Manifest(id="printer.beispiel", kind="printer", key="beispiel", name="Beispiel",
                                  version="1.0.0", api=">=1.0,<2", entry="beispiel_driver:Beispiel",
                                  fields=(plugins.Field(key="eigenes_feld", label="Eigen"),))
    cfg = {"id": "drucker1", "name": "Drucker 1", "host": "192.168.1.50", "camera_url": "rtsp://192.0.2.60/s1",
           "camera_user": USER, "camera_password": PASSWORD, "eigenes_feld": "wert"}
    settings = own_settings(cfg, manifest)
    assert "camera_user" not in settings and "camera_password" not in settings
    assert settings["eigenes_feld"] == "wert" and settings["camera_url"] == "rtsp://192.0.2.60/s1"


# --- 14. diagnose ---------------------------------------------------------------------------------------------------------
def test_diagnose_hides_the_camera_login_from_reports():
    cfg = {"host": "192.168.1.50", "camera_url": "rtsp://192.0.2.60/s1", "camera_user": "admin123",
           "camera_password": "geheim123"}
    secrets = diagnose.secrets_of(cfg)
    assert "admin123" in secrets and "geheim123" in secrets
    report = diagnose.sanitize("Kamera admin123 lehnt geheim123 ab (192.0.2.60)", secrets)
    assert "admin123" not in report and "geheim123" not in report
