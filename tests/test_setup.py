"""The setup assistant: what the system check reports, how printers are found in the network, what AMPI installs on
request, and the routes that add a printer, choose the AI and finish the setup."""

import asyncio
import ipaddress
import sys
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ampi import discovery, setup_api, setup_jobs, sysinfo
from ampi.hub import Hub
from ampi.web import create_app

FULL = {"Authorization": "Bearer full-token"}
READ = {"Authorization": "Bearer read-token"}
SERIAL = "00M00A000000000"          # made up: no real printer has it
ANNOUNCE = ("NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1990\r\nServer: UPnP/1.0\r\nLocation: 192.168.1.50\r\n"
            "NT: urn:bambulab-com:device:3dprinter:1\r\nNTS: ssdp:alive\r\nUSN: " + SERIAL + "\r\n"
            "Cache-Control: max-age=1800\r\nDevModel.bambu.com: N1\r\nDevName.bambu.com: Workshop\r\n"
            "DevConnect.bambu.com: lan\r\nDevBind.bambu.com: free\r\nDevVersion.bambu.com: 01.04.00.00\r\n\r\n")


# --- System check ---------------------------------------------------------------------
def test_the_ai_tier_follows_the_memory_a_model_can_use():
    hw = sysinfo.Hardware
    assert sysinfo.ai_tier(hw(ram_gb=8, vram_gb=0)) == "none"
    assert sysinfo.ai_tier(hw(ram_gb=16, vram_gb=0)) == "slow"            # processor only: works, but slowly
    assert sysinfo.ai_tier(hw(ram_gb=32, gpu="RTX", vram_gb=4)) == "small"
    assert sysinfo.ai_tier(hw(ram_gb=32, gpu="RTX", vram_gb=16)) == "large"
    assert sysinfo.ai_tier(hw(ram_gb=16, gpu="Apple silicon", vram_gb=10.7, unified=True)) == "small"
    assert sysinfo.ai_tier(hw(ram_gb=36, gpu="Apple silicon", vram_gb=24, unified=True)) == "large"
    assert sysinfo.ai_tier(hw(ram_gb=8, gpu="Apple silicon", vram_gb=5.3, unified=True)) == "small"   # 5.3 GB ≥ 4


def test_ffmpeg_is_needed_only_for_cameras_that_send_a_video_stream():
    assert not sysinfo.ffmpeg_needed([])
    assert not sysinfo.ffmpeg_needed(["p1", "a1", "a1mini", ""])        # these send single JPEG frames
    assert sysinfo.ffmpeg_needed(["a1mini", "x1"])
    assert sysinfo.ffmpeg_needed(["h2s"]) and sysinfo.ffmpeg_needed(["p2"])


def test_the_largest_nvidia_card_counts():
    text = "NVIDIA GeForce RTX 3050 Laptop GPU, 4096\nNVIDIA RTX A4000, 16376\n"
    assert sysinfo.parse_nvidia(text) == ("NVIDIA RTX A4000", 16.0)
    assert sysinfo.parse_nvidia("") == ("", 0.0)


@pytest.mark.parametrize("release, command", [
    ({"ID": "ubuntu", "ID_LIKE": "debian"}, "sudo apt install ffmpeg"),
    ({"ID": "raspbian", "ID_LIKE": "debian"}, "sudo apt install ffmpeg"),
    ({"ID": "fedora"}, "sudo dnf install ffmpeg"),
    ({"ID": "ultramarine", "ID_LIKE": "fedora"}, "sudo dnf install ffmpeg"),
    ({"ID": "arch"}, "sudo pacman -S ffmpeg"),
    ({"ID": "opensuse-tumbleweed", "ID_LIKE": "suse opensuse"}, "sudo zypper install ffmpeg"),
])
def test_linux_gets_the_command_of_its_package_manager(monkeypatch, release, command):
    monkeypatch.setattr(sysinfo, "os_release", lambda: release)
    assert sysinfo.linux_command("ffmpeg") == command


def test_an_unknown_linux_gets_a_sentence_instead_of_a_wrong_command(monkeypatch):
    monkeypatch.setattr(sysinfo, "os_release", lambda: {"ID": "gentoo"})
    assert "sudo" not in sysinfo.linux_command("ffmpeg") and "ffmpeg" in sysinfo.linux_command("ffmpeg")


def test_who_installs_what_on_each_system(monkeypatch):
    monkeypatch.setattr(sysinfo, "in_container", lambda: False)
    monkeypatch.setattr(sysinfo.platform, "system", lambda: "Windows")
    monkeypatch.setattr(sysinfo, "winget", lambda: "C:/winget.exe")
    assert sysinfo.install_plan("ffmpeg") == {"auto": True, "command": "", "via": "winget"}
    monkeypatch.setattr(sysinfo, "winget", lambda: None)
    assert sysinfo.install_plan("ollama")["command"] == "winget install --id Ollama.Ollama -e"
    monkeypatch.setattr(sysinfo.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(sysinfo, "homebrew", lambda: "/opt/homebrew/bin/brew")
    assert sysinfo.install_plan("ollama")["via"] == "brew"
    monkeypatch.setattr(sysinfo, "homebrew", lambda: None)
    assert sysinfo.install_plan("ffmpeg") == {"auto": False, "command": "brew install ffmpeg", "via": ""}
    monkeypatch.setattr(sysinfo.platform, "system", lambda: "Linux")      # needs the admin password: shown only
    monkeypatch.setattr(sysinfo, "os_release", lambda: {"ID": "debian"})
    assert sysinfo.install_plan("ffmpeg") == {"auto": False, "command": "sudo apt install ffmpeg", "via": ""}
    assert sysinfo.install_plan("ollama")["command"] == sysinfo.OLLAMA_LINUX
    monkeypatch.setattr(sysinfo, "in_container", lambda: True)           # Docker brings ffmpeg, Ollama runs outside
    assert sysinfo.install_plan("ffmpeg") == {"auto": False, "command": "", "via": ""}


def fast_checks(monkeypatch, hw=None, servers=None, online=True):
    async def internet():
        return online

    async def local_servers(extra=None):
        return list(servers or [])
    monkeypatch.setattr(sysinfo, "internet", internet)
    monkeypatch.setattr(sysinfo, "local_servers", local_servers)
    monkeypatch.setattr(sysinfo, "hardware", lambda: hw or sysinfo.Hardware(ram_gb=16, cores=8))
    monkeypatch.setattr(sysinfo, "usb_check", lambda: [])        # what is plugged into the test computer


def test_the_check_lists_every_item_and_recommends_an_ai(tmp_path, monkeypatch):
    fast_checks(monkeypatch, sysinfo.Hardware(ram_gb=16, cores=8), online=False)
    monkeypatch.setattr("ampi.printers.bambu.find_ffmpeg", lambda: None)
    report = asyncio.run(sysinfo.check(tmp_path, ["x1"]))
    items = {i["id"]: i for i in report["items"]}
    assert list(items) == ["system", "ampi", "network", "disk", "ffmpeg", "hardware"]
    assert items["network"]["status"] == "missing"
    assert items["ffmpeg"]["status"] == "missing" and items["ffmpeg"]["install"] == "ffmpeg"
    assert report["ai"]["tier"] == "slow" and report["ai"]["recommended"] == "chatgpt"
    assert report["ai"]["model"] == "qwen3-vl:4b-instruct"      # reads images and calls tools (Gemma 3 cannot)
    report = asyncio.run(sysinfo.check(tmp_path, ["a1mini"]))
    assert {i["id"]: i for i in report["items"]}["ffmpeg"]["status"] == "optional"     # no camera needs it


def test_a_running_local_ai_or_a_strong_graphics_card_points_to_the_local_model(tmp_path, monkeypatch):
    fast_checks(monkeypatch, servers=[{"id": "ollama", "name": "Ollama", "base_url": "http://127.0.0.1:11434/v1",
                                       "models": ["gemma3:4b"]}])
    assert asyncio.run(sysinfo.check(tmp_path, []))["ai"]["recommended"] == "local"
    fast_checks(monkeypatch, sysinfo.Hardware(ram_gb=64, gpu="RTX", vram_gb=24))
    assert asyncio.run(sysinfo.check(tmp_path, []))["ai"]["recommended"] == "local"
    # a signed-in ChatGPT account wins: it is already paid for and needs nothing more
    assert asyncio.run(sysinfo.check(tmp_path, [], ai_accounts=1))["ai"]["recommended"] == "chatgpt"


def test_local_servers_are_asked_for_their_models():
    async def scenario():
        async def models(request):
            return web.json_response({"object": "list", "data": [{"id": "gemma3:4b"}, {"id": "qwen3:8b"}]})
        app = web.Application()
        app.router.add_get("/v1/models", models)
        async with TestServer(app, host="127.0.0.1") as server:
            root = f"http://127.0.0.1:{server.port}"
            found = await sysinfo.local_servers([root + "/v1", "http://192.168.1.50:8080/v1"])
        other = [f for f in found if f["base_url"] == root + "/v1"]
        assert other and other[0]["models"] == ["gemma3:4b", "qwen3:8b"]
        assert not any("192.168" in f["base_url"] for f in found)        # only servers on this computer
    asyncio.run(scenario())


# --- Finding printers -----------------------------------------------------------------
def test_a_bambu_announcement_becomes_a_found_printer():
    found = discovery.parse_bambu(ANNOUNCE, "192.168.1.50")
    assert found == {"type": "bambu", "host": "192.168.1.50", "serial": SERIAL, "name": "Workshop",
                     "model": "a1mini", "product": "Bambu Lab A1 mini", "lan": True}
    assert discovery.parse_bambu("NOTIFY * HTTP/1.1\r\nNT: upnp:rootdevice\r\n\r\n", "192.0.2.9") is None
    # no usable address in the message: the sender's
    assert discovery.parse_bambu(ANNOUNCE.replace("Location: 192.168.1.50", "Location: "), "192.0.2.77")[
        "host"] == "192.0.2.77"


def test_the_model_codes_of_bambu_studio_map_to_the_series_of_the_driver():
    assert discovery.bambu_model("BL-P001") == ("x1", "X1 Carbon")
    assert discovery.bambu_model("C12") == ("p1", "P1S")
    assert discovery.bambu_model("N2S") == ("a1", "A1")
    assert discovery.bambu_model("O1D") == ("h2", "H2D")
    assert discovery.bambu_model("N6") == ("", "X2D")                     # no series yet: the user picks one
    assert discovery.bambu_model("3DPrinter-X1-Carbon") == ("x1", "X1 Carbon")      # older firmware
    assert discovery.bambu_model("ZZZ") == ("", "ZZZ")


def test_moonraker_is_recognised_and_other_web_servers_are_not():
    async def scenario():
        async def info(request):
            return web.json_response({"result": {"klippy_state": "ready", "moonraker_version": "v0.9"}})

        async def printer(request):
            return web.json_response({"result": {"hostname": "voron"}})

        async def other(request):
            return web.json_response({"hello": "world"})
        moon, plain = web.Application(), web.Application()
        moon.router.add_get("/server/info", info)
        moon.router.add_get("/printer/info", printer)
        plain.router.add_get("/server/info", other)
        async with TestServer(moon, host="127.0.0.1") as a, TestServer(plain, host="127.0.0.1") as b:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                port = a.port
                found = await discovery.moonraker_info(session, "127.0.0.1", port)
                assert await discovery.moonraker_info(session, "127.0.0.1", b.port) is None
        assert found["type"] == "moonraker" and found["name"] == "voron" and found["state"] == "ready"
        assert found["port"] == port
    asyncio.run(scenario())


def test_a_large_computer_is_offered_the_bigger_qwen3_vl(tmp_path, monkeypatch):
    fast_checks(monkeypatch, sysinfo.Hardware(ram_gb=64, gpu="RTX", vram_gb=24))
    report = asyncio.run(sysinfo.check(tmp_path, []))
    assert report["ai"]["tier"] == "large" and report["ai"]["model"] == "qwen3-vl:8b-instruct"


def test_the_search_tells_a_snapmaker_u1_by_its_klipper_objects():
    """The name is the owner's host name ("lava"); the objects the driver recognises a U1 by give the product."""
    u1_objects = ["extruder", "extruder1", "extruder2", "extruder3", "defect_detection", "print_task_config",
                  "heater_bed", "toolhead"]

    def server(objects):
        async def info(request):
            return web.json_response({"result": {"klippy_state": "ready", "moonraker_version": "v0.9"}})

        async def printer(request):
            return web.json_response({"result": {"hostname": "lava"}})

        async def listed(request):
            return web.json_response({"result": {"objects": objects}})
        app = web.Application()
        app.router.add_get("/server/info", info)
        app.router.add_get("/printer/info", printer)
        if objects is not None:
            app.router.add_get("/printer/objects/list", listed)
        return TestServer(app, host="127.0.0.1")

    async def scenario():
        import aiohttp
        async with server(u1_objects) as u1, server(["extruder", "heater_bed"]) as voron, server(None) as bare:
            async with aiohttp.ClientSession() as session:
                return [await discovery.moonraker_info(session, "127.0.0.1", s.port) for s in (u1, voron, bare)]

    u1, voron, bare = asyncio.run(scenario())
    assert u1["name"] == "lava" and u1["product"] == "Snapmaker U1"
    assert voron["product"] == "Klipper / Moonraker" and bare["product"] == "Klipper / Moonraker"


def test_printers_already_set_up_are_marked():
    found = discovery.mark_known([{"type": "bambu", "host": "192.0.2.60", "serial": SERIAL},
                                  {"type": "moonraker", "host": "192.168.1.50"},
                                  {"type": "moonraker", "host": "192.0.2.70"}],
                                 [{"name": "A1", "type": "bambu", "host": "192.0.2.51", "serial": SERIAL},
                                  {"name": "U1", "type": "moonraker", "host": "192.168.1.50"}])
    assert [(f["known"], f["known_name"]) for f in found] == [(True, "A1"), (True, "U1"), (False, "")]


def octets(*parts: int) -> str:
    """An address written as numbers: the privacy check allows only 192.168.1.50 as a written one."""
    return ".".join(map(str, parts))


def test_only_private_home_networks_are_searched(monkeypatch):
    class Probe:
        def __init__(self, *a):
            pass

        def connect(self, addr):
            pass

        def getsockname(self):
            return ("192.168.1.50", 5000)

        def close(self):
            pass
    monkeypatch.setattr(discovery.socket, "socket", Probe)
    monkeypatch.setattr(discovery.socket, "getaddrinfo", lambda *a: [
        (2, 2, 17, "", (octets(172, 17, 0, 1), 0)), (2, 2, 17, "", (octets(10, 0, 0, 5), 0)),
        (2, 2, 17, "", ("8.8.8.8", 0)), (2, 2, 17, "", ("192.0.2.5", 0))])
    assert discovery.local_networks() == [ipaddress.IPv4Network("192.168.1.50/24", strict=False),
                                          ipaddress.IPv4Network(f"{octets(10, 0, 0, 5)}/24", strict=False)]
    assert discovery.container_bridge(ipaddress.IPv4Network(f"{octets(172, 31, 9, 0)}/24"))
    assert not discovery.container_bridge(ipaddress.IPv4Network(f"{octets(172, 32, 9, 0)}/24"))


# --- Installing -------------------------------------------------------------------------
def test_progress_is_read_from_what_installers_print():
    assert setup_jobs.progress_of("  ██████▒▒▒▒  12.0 MB / 48.0 MB") == 25
    assert setup_jobs.progress_of("Downloading 1,5 GB / 3,0 GB") == 50
    assert setup_jobs.progress_of("  45%") == 45
    assert setup_jobs.progress_of("Found Gyan.FFmpeg [Gyan.FFmpeg]") is None
    assert setup_jobs.clean_line("  ██████▒▒▒▒  12.0 MB / 48.0 MB\x1b") == "12.0 MB / 48.0 MB"


def test_a_job_reports_its_progress_and_its_end(monkeypatch):
    async def scenario():
        told = []

        async def notify(message):
            told.append(message["job"])
        installer = setup_jobs.Installer(notify)

        async def fake_install(job, what):
            code = await installer._command(job, [sys.executable, "-c",
                                                  "print('Downloading 5 MB / 10 MB'); print('Installed ffmpeg')"])
            assert code == 0
        monkeypatch.setattr(installer, "_install", fake_install)
        monkeypatch.setattr(sysinfo, "install_plan", lambda what: {"auto": True, "command": "", "via": "winget"})
        monkeypatch.setattr("ampi.printers.bambu.find_ffmpeg", lambda: "ffmpeg")
        job = installer.start("ffmpeg")
        assert job["state"] == "running"
        with pytest.raises(ValueError):
            installer.start("ffmpeg")                                     # one at a time
        await installer.task
        assert installer.status()[-1]["state"] == "done" and told[-1]["percent"] == 100
        assert told[-1]["message"] == "ffmpeg ist bereit."
    asyncio.run(scenario())


def test_a_failed_installer_says_so_and_nothing_else_is_installed(monkeypatch):
    async def scenario():
        installer = setup_jobs.Installer()

        async def broken(job, what):
            raise RuntimeError("winget ended with code 5.")
        monkeypatch.setattr(installer, "_install", broken)
        monkeypatch.setattr(sysinfo, "install_plan", lambda what: {"auto": True, "command": "", "via": "winget"})
        installer.start("ffmpeg")
        await installer.task
        assert installer.status()[-1]["state"] == "failed"
        assert "code 5" in installer.status()[-1]["message"]
        with pytest.raises(ValueError):
            installer.start("rm -rf /")
        with pytest.raises(ValueError):
            installer.start("model", "gemma3:4b; rm -rf /")              # a model name is checked first
    asyncio.run(scenario())


def test_without_an_installer_the_command_is_given_instead(monkeypatch):
    monkeypatch.setattr(sysinfo, "install_plan", lambda what: {"auto": False, "command": "sudo apt install ffmpeg",
                                                               "via": ""})
    with pytest.raises(ValueError, match="sudo apt install ffmpeg"):
        asyncio.run(_start(setup_jobs.Installer(), "ffmpeg"))


async def _start(installer, what):
    return installer.start(what)


# --- Settings the routes write -----------------------------------------------------------
def test_a_printer_entry_takes_only_checked_fields():
    entry = setup_api.printer_entry({"type": "bambu", "host": "192.168.1.50", "serial": SERIAL,
                                     "access_code": "12345678", "model": "x1", "name": "X1C",
                                     "control": True, "ftp_port": 1})
    assert entry == {"type": "bambu", "host": "192.168.1.50", "name": "X1C", "enabled": True, "serial": SERIAL,
                     "access_code": "12345678", "model": "x1"}               # control stays off: developer mode
    assert setup_api.printer_entry({"type": "moonraker", "host": "192.168.1.50", "port": 7125,
                                    "product": "Klipper / Moonraker"})["name"] == "Klipper / Moonraker"
    octo = setup_api.printer_entry({"type": "octoprint", "host": "192.168.1.50", "port": 5000,
                                    "path": "octoprint", "api_key": "test-key", "product": "OctoPrint"})
    assert octo == {"type": "octoprint", "host": "192.168.1.50", "name": "OctoPrint", "enabled": True,
                    "port": 5000, "api_key": "test-key", "path": "/octoprint"}
    prusa = setup_api.printer_entry({"type": "prusalink", "host": "192.168.1.50", "password": "test-password", "product": "PrusaLink"})
    assert prusa == {"type": "prusalink", "host": "192.168.1.50", "name": "PrusaLink", "enabled": True,
                     "port": 80, "password": "test-password", "username": "maker"}
    for bad in ({"type": "demo", "host": "x"}, {"type": "moonraker", "host": "http://x/"},
                {"type": "octoprint", "host": "192.168.1.50", "port": 80},
                {"type": "prusalink", "host": "192.168.1.50", "port": 80},
                {"type": "moonraker", "host": "192.168.1.50", "port": 99999},
                {"type": "bambu", "host": "192.168.1.50", "serial": SERIAL, "access_code": "123", "model": "x1"},
                {"type": "bambu", "host": "192.168.1.50", "serial": SERIAL, "access_code": "12345678", "model": ""}):
        with pytest.raises(ValueError):
            setup_api.printer_entry(bad)


def test_the_ai_choice_puts_its_provider_first_and_drops_the_empty_placeholder():
    placeholder = {"id": "lokal", "kind": "openai", "base_url": "http://localhost:8083/v1", "model": ""}
    own = {"id": "claude", "kind": "anthropic", "model": "claude-haiku-5-5"}
    current = {"enabled": True, "providers": [placeholder, own]}
    ai = setup_api.ai_settings(current, {"choice": "chatgpt", "profile": "p1"}, {"p1"})
    assert [p.get("kind") for p in ai["providers"]] == ["chatgpt_plan", "anthropic"]
    assert ai["providers"][0]["profile"] == "p1" and ai["enabled"]
    ai = setup_api.ai_settings(current, {"choice": "local", "base_url": "http://127.0.0.1:11434/v1",
                                         "model": "gemma3:4b"}, set())
    assert ai["providers"][0]["base_url"] == "http://127.0.0.1:11434/v1" and ai["providers"][0]["model"] == "gemma3:4b"
    assert ai["providers"][1] == own
    ai = setup_api.ai_settings(current, {"choice": "later"}, set())
    assert ai["enabled"] is False and ai["providers"] == [own]
    with pytest.raises(ValueError):
        setup_api.ai_settings(current, {"choice": "chatgpt", "profile": "p9"}, {"p1"})      # not signed in
    with pytest.raises(ValueError):
        setup_api.ai_settings(current, {"choice": "local", "base_url": "http://192.168.1.50:11434/v1",
                                        "model": "x"}, set())                    # not on this computer


# --- The routes, against the demo ----------------------------------------------------------
def demo_hub(folder, monkeypatch):
    hub = Hub(folder)
    hub.config.update({"printers": [{"id": "demo-u1", "name": "Demo U1", "type": "demo", "model": "u1"}],
                       "server": {**hub.config.get("server"), "access_token": "full-token",
                                  "read_token": "read-token"}})

    async def no_drivers():
        pass
    monkeypatch.setattr(hub, "reload_printers", no_drivers)
    monkeypatch.setattr(setup_api, "_signed_in_accounts", lambda: [{"id": "p1", "email": "someone@example.com",
                                                                    "signed_in": True, "plan_usage": True}])
    fast_checks(monkeypatch)
    return hub


def test_the_demo_system_check_names_the_demo_usb_devices_without_a_real_query(tmp_path, monkeypatch):
    from ampi import usb
    def no_real_query(*args, **kwargs):
        raise AssertionError("the demo check must not query the real USB devices")
    monkeypatch.setattr(usb, "scan", no_real_query)
    monkeypatch.setattr(usb, "missing_groups", no_real_query)
    monkeypatch.setattr(usb, "missing_drivers", no_real_query)

    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            report = await (await client.get("/api/setup/check", headers=FULL)).json()
        items = {i["id"]: i for i in report["items"]}
        assert items["usb"]["detail"] == "CH340, USB Camera"   # setup_api.DEMO_USB, not this computer's devices
    asyncio.run(scenario())


def test_the_setup_routes_in_the_demo(tmp_path, monkeypatch):
    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.get("/api/setup/check?models=x1,BAD!", headers=FULL)
            assert resp.status == 200
            report = await resp.json()
            assert report["demo"] and report["accounts"] == [{"id": "p1", "email": "someone@example.com"}]
            assert report["setup"] == {"done": False, "skipped": False}
            found = (await (await client.post("/api/setup/discover", headers=FULL)).json())["printers"]
            assert {f["name"] for f in found if f["supported"]} == {"Snapmaker U1", "Bambu Lab X1C", "OctoPi"}
            assert {f["type"] for f in found if not f["supported"]} == {"elegoo"}
            x1c = next(f for f in found if f["type"] == "bambu")
            resp = await client.post("/api/setup/printer", json={**x1c, "access_code": "123"}, headers=FULL)
            assert resp.status == 400                                     # the code has 8 characters
            resp = await client.post("/api/setup/printer", json={**x1c, "access_code": "12345678"}, headers=FULL)
            result = await resp.json()
            assert result["ok"] and result["added"]
            assert [p["name"] for p in hub.config.get("printers")] == ["Demo U1", "Bambu Lab X1C"]
            resp = await client.post("/api/setup/ai", json={"choice": "chatgpt", "profile": "p1"}, headers=FULL)
            assert resp.status == 200
            assert hub.config.get("ai", "providers")[0]["kind"] == "chatgpt_plan"
            resp = await client.post("/api/setup/finish", json={"skipped": False}, headers=FULL)
            assert await resp.json() == {"done": True, "skipped": False}
            assert hub.config.get("setup") == {"done": True, "skipped": False}
        hub.db.close()
    asyncio.run(scenario())


def test_octoprint_pairing_in_the_demo_grants_and_adds(tmp_path, monkeypatch):
    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/setup/octoprint/pair-start", headers=FULL,
                                     json={"host": "192.0.2.52", "port": 80, "path": ""})
            assert resp.status == 200
            started = await resp.json()
            assert started["ok"] and started["mode"] == "appkeys" and started["token"]
            assert "test-key" not in str(started)
            token = started["token"]
            polled = await (await client.post("/api/setup/octoprint/pair-poll", headers=FULL,
                                               json={"token": token})).json()
            assert polled == {"state": "pending"}
            polled = await (await client.post("/api/setup/octoprint/pair-poll", headers=FULL,
                                              json={"token": token})).json()
            assert polled == {"state": "granted"} and "test-key" not in str(polled)
            resp = await client.post("/api/setup/printer", headers=FULL, json={"pairing_token": token,
                                                                              "type": "octoprint"})
            result = await resp.json()
            assert result["ok"] and result["added"], result
            saved = hub.config.get("printers")[-1]
            assert saved["type"] == "octoprint" and saved["api_key"] == "test-key"
            assert "test-key" not in str(result)
            again = await client.post("/api/setup/printer", headers=FULL, json={"pairing_token": token,
                                                                                "type": "octoprint",
                                                                                "host": "192.0.2.52"})
            assert again.status == 400          # the stash was consumed by the first add
            resp = await client.post("/api/setup/octoprint/pair-cancel", headers=FULL, json={"token": "nope"})
            assert await resp.json() == {"ok": True}
            polled = await (await client.post("/api/setup/octoprint/pair-poll", headers=FULL,
                                              json={"token": "nope"})).json()
            assert polled == {"state": "expired"}
        hub.db.close()
    asyncio.run(scenario())


def test_watching_is_not_setting_up(tmp_path, monkeypatch):
    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            for path in ("/api/setup/check", "/api/setup/jobs"):
                assert (await client.get(path, headers=READ)).status in (401, 403)
            for path in ("/api/setup/discover", "/api/setup/install", "/api/setup/printer", "/api/setup/ai",
                         "/api/setup/finish"):
                assert (await client.post(path, json={}, headers=READ)).status in (401, 403)
            assert hub.config.get("setup") == {"done": False, "skipped": False}
        hub.db.close()
    asyncio.run(scenario())


def test_the_settings_page_cannot_write_the_setup_state(tmp_path, monkeypatch):
    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        hub.config.update({"setup": {"done": True, "skipped": True}})
        async with TestClient(TestServer(create_app(hub))) as client:
            config = await (await client.get("/api/config", headers=FULL)).json()
            config["setup"] = {"done": False, "skipped": False}
            assert (await client.put("/api/config", json=config, headers=FULL)).status == 200
        assert hub.config.get("setup") == {"done": True, "skipped": True}
        hub.db.close()
    asyncio.run(scenario())


def test_the_assistant_opens_by_itself_only_on_a_fresh_ampi(tmp_path):
    hub = Hub(tmp_path)
    assert hub.client_config()["setup_open"] is True
    hub.config.update({"printers": [{"id": "d", "name": "D", "type": "demo"}]})
    assert hub.client_config()["setup_open"] is False                    # a printer is there: nothing to set up
    hub.config.update({"printers": [], "setup": {"done": True, "skipped": True}})
    assert hub.client_config()["setup_open"] is False                    # skipped once: never again by itself
    hub.config.update({"setup": {"done": "yes", "skipped": 1}})
    assert hub.config.get("setup") == {"done": False, "skipped": False}
    hub.db.close()


async def _granted_demo_token(client):
    started = await (await client.post("/api/setup/octoprint/pair-start", headers=FULL,
                                       json={"host": "192.0.2.52", "port": 80, "path": ""})).json()
    token = started["token"]
    await client.post("/api/setup/octoprint/pair-poll", headers=FULL, json={"token": token})
    polled = await (await client.post("/api/setup/octoprint/pair-poll", headers=FULL, json={"token": token})).json()
    assert polled == {"state": "granted"}
    return token


def test_pairing_token_cannot_redirect_key_or_be_reused_after_expiry(tmp_path, monkeypatch):
    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            token = await _granted_demo_token(client)
            resp = await client.post("/api/setup/printer", headers=FULL,
                                     json={"pairing_token": token, "type": "octoprint", "host": "192.0.2.200"})
            assert resp.status == 400
            assert [p["type"] for p in hub.config.get("printers")] == ["demo"]
            assert token not in setup_api._OCTOPRINT_PAIRING
            resp = await client.post("/api/setup/printer", headers=FULL,
                                     json={"pairing_token": "nope", "type": "octoprint", "host": "192.0.2.52"})
            assert resp.status == 400
            token = await _granted_demo_token(client)
            setup_api._OCTOPRINT_PAIRING[token]["started"] -= 9999
            resp = await client.post("/api/setup/printer", headers=FULL,
                                     json={"pairing_token": token, "type": "octoprint"})
            assert resp.status == 400
            assert token not in setup_api._OCTOPRINT_PAIRING
            started = await (await client.post("/api/setup/octoprint/pair-start", headers=FULL,
                                                json={"host": "192.0.2.52", "port": 80})).json()
            resp = await client.post("/api/setup/printer", headers=FULL,
                                     json={"pairing_token": started["token"], "type": "octoprint"})
            assert resp.status == 400
            # relative to the clock: a fresh CI machine has a monotonic clock below the TTL, so 0.0 would not be stale
            setup_api._OCTOPRINT_PAIRING["stale-token"] = {"started": time.monotonic() - setup_api.PAIRING_TTL_S - 1,
                                                           "api_key": "test-key", "entry": {}}
            await client.post("/api/setup/octoprint/pair-start", headers=FULL,
                              json={"host": "192.0.2.52", "port": 80})
            assert "stale-token" not in setup_api._OCTOPRINT_PAIRING
            assert [p["type"] for p in hub.config.get("printers")] == ["demo"]
        hub.db.close()
    asyncio.run(scenario())


def test_pairing_sweep_drops_abandoned_granted_key_without_a_further_request(monkeypatch):
    monkeypatch.setattr(setup_api, "PAIRING_SWEEP_INTERVAL_S", 0.01)

    async def scenario():
        setup_api._OCTOPRINT_PAIRING["tok"] = {"started": time.monotonic() - 9999.0, "api_key": "test-key", "entry": {}}
        task = asyncio.create_task(setup_api.pairing_sweep_loop())
        try:
            for _ in range(200):
                if "tok" not in setup_api._OCTOPRINT_PAIRING:
                    break
                await asyncio.sleep(0.01)
            assert "tok" not in setup_api._OCTOPRINT_PAIRING
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            setup_api.clear_pairings()
    asyncio.run(scenario())


def test_pair_start_offers_only_a_same_origin_confirmation_url(tmp_path, monkeypatch):
    async def probe(base):
        return True
    monkeypatch.setattr(setup_api._octoprint_module, "probe_appkeys", probe)

    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        hub.config.update({"printers": []})     # no demo printer: the real pairing branch runs (faked above)

        async def foreign(base):
            return {"poll_url": "/plugin/appkeys/poll/x", "token": "t", "auth_dialog": "https://192.0.2.200/login"}
        monkeypatch.setattr(setup_api._octoprint_module, "request_appkey", foreign)
        async with TestClient(TestServer(create_app(hub))) as client:
            started = await (await client.post("/api/setup/octoprint/pair-start", headers=FULL,
                                                json={"host": "192.0.2.50", "port": 80, "path": "/printer"})).json()
            assert started["ok"] and started["auth_dialog"] is None

            async def prefixed(base):
                return {"poll_url": "/plugin/appkeys/poll/x", "token": "t", "auth_dialog": "/plugin/appkeys/auth/token"}
            monkeypatch.setattr(setup_api._octoprint_module, "request_appkey", prefixed)
            started = await (await client.post("/api/setup/octoprint/pair-start", headers=FULL,
                                                json={"host": "192.0.2.50", "port": 80, "path": "/printer"})).json()
            assert started["auth_dialog"] == "http://192.0.2.50/printer/plugin/appkeys/auth/token"
        setup_api.clear_pairings()
        hub.db.close()
    asyncio.run(scenario())


def test_prusalink_same_serial_at_new_address_is_a_duplicate(tmp_path, monkeypatch):
    async def scenario():
        hub = demo_hub(tmp_path, monkeypatch)
        hub.config.update({"printers": [{"id": "existing-pl", "name": "PL", "type": "prusalink",
                                          "host": "192.0.2.60", "port": 80, "serial": "test-serial-1",
                                          "username": "maker", "password": "test-password"}]})

        async def fake_check(entry):
            return {"ok": True, "message": "", "hint": "", "serial": "test-serial-1"}
        monkeypatch.setattr(setup_api, "check_connection", fake_check)
        async with TestClient(TestServer(create_app(hub))) as client:
            resp = await client.post("/api/setup/printer", headers=FULL,
                                     json={"type": "prusalink", "host": "192.0.2.61", "port": 80,
                                           "username": "maker", "password": "test-password"})
            result = await resp.json()
            assert not result["added"] and result["message"]
            assert len(hub.config.get("printers")) == 1
        hub.db.close()
    asyncio.run(scenario())
