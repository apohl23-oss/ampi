"""Storage on the printers: listing and deleting over FTPS (Bambu), deleting AMPI's own upload after its print,
clearing out old cache files, and never touching the file of the running print or a system folder."""

import asyncio
import ftplib
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi.printer_files import (CHECK_EVERY_S, FIRST_CHECK_S, LINK_WINDOW_S, UploadLog, file_key, file_list,
                                normalize_settings, same_print, size_text)
from ampi.printers import bambu_files
from ampi.printers.bambu import BambuPrinter
from ampi.printers.base import PrinterError
from tests import test_queue as queue_tests
from tests.test_queue import GCODE, settle

DAY = 86400.0


# --- Listing lines and names -----------------------------------------------------
def test_list_lines_as_the_printer_sends_them():
    old = bambu_files.parse_list_line("-rw-rw-rw-   1 root  root   1189250 Jun 12 2026 XB3 Andy_plate_1.3mf")
    assert old["name"] == "XB3 Andy_plate_1.3mf" and old["size"] == 1189250                # spaces in the name
    assert time.localtime(old["modified"])[:3] == (2026, 6, 12)
    line = "-rw-rw-rw-   1 root  root    130000 Dec 13 20:58 Wuerfel.gcode.3mf"
    december = time.mktime((2026, 12, 14, 12, 0, 0, 0, 0, -1))
    january = time.mktime((2027, 1, 5, 12, 0, 0, 0, 0, -1))
    assert time.localtime(bambu_files.parse_list_line(line, december)["modified"])[:5] == (2026, 12, 13, 20, 58)
    assert time.localtime(bambu_files.parse_list_line(line, january)["modified"])[0] == 2026     # not next December
    assert bambu_files.parse_list_line("drw-rw-rw-   1 root  root         0 Jan 01 1980 logger") is None
    assert bambu_files.parse_list_line("total 12") is None
    odd = bambu_files.parse_list_line("-rw-rw-rw-   1 root  root   5 Foo 99 1:2x odd.gcode")
    assert odd["name"] == "odd.gcode" and odd["modified"] is None                            # no date: unknown age


def test_names_of_a_print_and_its_files():
    assert file_key("/cache/Clip_plate_1.gcode.3mf") == "clip_plate_1" and file_key("a.bgcode") == "a"
    assert same_print("/cache/plasmarifle_LOD0_plate_2.gcode", "plasmarifle_LOD0")      # project name vs. file
    assert same_print("/Wuerfel.gcode.3mf", "Wuerfel") and not same_print("/Zylinder.3mf", "Wuerfel")
    assert not same_print("/a.3mf", "") and not same_print("", "a")
    assert size_text(180_400_000) == "180,4 MB" and size_text(2_500_000_000) == "2,5 GB"
    assert file_list(["/a.3mf", "/cache/b.gcode"]) == "a.3mf, b.gcode"
    assert file_list([f"/{n}.3mf" for n in range(6)], shown=2) == "0.3mf, 1.3mf … (+4)"


def test_settings_are_kept_in_bounds():
    assert normalize_settings(None) == {"own_uploads": True, "cache_days": 0}
    assert normalize_settings({"own_uploads": False, "cache_days": "45"}) == {"own_uploads": False, "cache_days": 45}
    assert normalize_settings({"cache_days": 9999})["cache_days"] == 365
    assert normalize_settings({"cache_days": -3})["cache_days"] == 0
    assert normalize_settings({"cache_days": "viel"})["cache_days"] == 0


# --- Bambu: folders, paths, FTPS --------------------------------------------------
def bambu(control=True):
    printer = BambuPrinter({"id": "b1", "name": "A1", "type": "bambu", "host": "192.168.1.50", "serial": "X",
                            "access_code": "12345678", "model": "a1mini", "control": control}, lambda s: None)
    printer.state.can_manage_storage = control
    return printer


def test_bambu_touches_only_its_storage_folders():
    check = BambuPrinter._storage_path
    assert check("/cache/a.gcode") == "/cache/a.gcode" and check("/a.gcode.3mf") == "/a.gcode.3mf"
    assert check("/timelapse/video_2026-12-13.mp4")
    for bad in ("/logger/x.log", "/cache/sub/x.gcode", "/cache/..", "cache/a.gcode", "/", "/cache/", "/ipcam/a",
                "/model/a.3mf", "/cache\\..\\x"):
        with pytest.raises(PrinterError, match="fasst"):
            check(bad)


def test_bambu_lists_in_one_connection_and_deletes_what_is_there(monkeypatch):
    class FakeFTP:
        def __init__(self):
            self.listed, self.deleted, self.closed = [], [], False

        def retrlines(self, cmd, callback):
            folder = cmd.split(" ", 1)[1]
            self.listed.append(folder)
            if folder == "/timelapse":
                raise ftplib.error_perm("550 no such folder")
            callback("drw-rw-rw-   1 root  root         0 Jan 01 1980 sub")
            callback(f"-rw-rw-rw-   1 root  root      2000 Jun 12 2026 {folder.strip('/') or 'root'}.3mf")

        def delete(self, path):
            if "missing" in path:
                raise ftplib.error_perm("550 not found")
            self.deleted.append(path)

        def quit(self):
            self.closed = True

    ftp = FakeFTP()
    monkeypatch.setattr(bambu_files, "_session", lambda host, code, timeout: ftp)
    printer = bambu()
    folders = asyncio.run(printer.list_storage())
    assert ftp.listed == ["/", "/cache", "/timelapse"] and ftp.closed                     # one session for all
    assert [(f["path"], f["label"]) for f in folders] == [("/", "Hauptordner"), ("/cache", "Cache")]   # no timelapse
    assert folders[1]["files"][0]["path"] == "/cache/cache.3mf" and len(folders[0]["files"]) == 1   # no subfolder
    with pytest.raises(PrinterError):
        asyncio.run(printer.list_storage(["/logger"]))
    deleted = asyncio.run(printer.delete_storage(["/root.3mf", "/cache/missing.3mf"]))
    assert deleted == ["/root.3mf"] == ftp.deleted                                         # a missing file is skipped
    with pytest.raises(PrinterError):
        asyncio.run(printer.delete_storage(["/logger/x.log"]))
    assert ftp.deleted == ["/root.3mf"]                                                    # refused before connecting


def test_bambu_in_cloud_mode_has_no_storage():
    printer = bambu(control=False)
    assert printer.upload_path("a.3mf") == "/a.3mf" and printer.cache_folder() == "/cache"
    with pytest.raises(Exception, match="Nur Überwachung"):
        asyncio.run(printer.delete_storage(["/a.3mf"]))


# --- Uploads AMPI sent ---------------------------------------------------------------
def test_upload_log_links_only_a_fitting_print(tmp_path):
    from ampi.db import Database
    log = UploadLog(Database(tmp_path / "ampi.db"))
    log.add("p1", "/clip.gcode.3mf", now=1000.0)
    log.add("p1", "/other.gcode.3mf", now=1010.0)
    assert not log.link("p1", "job-x", "Wuerfel", now=1020.0)                 # no file of that name
    assert log.link("p1", "job-1", "clip", now=1020.0)
    assert not log.link("p1", "job-2", "other", now=1010.0 + LINK_WINDOW_S + 1)   # too long after sending
    assert log.paths("p1") == {"/clip.gcode.3mf", "/other.gcode.3mf"} and log.paths("p2") == set()
    assert log.take("p1", "job-1") == ["/clip.gcode.3mf"] and log.take("p1", "job-1") == []
    assert log.take("p1", "") == []


# --- Hub -------------------------------------------------------------------------------
class StoragePrinter(queue_tests.TestPrinter):
    """A test printer with a card: files by path with (size, modified)."""

    def __init__(self, cfg, on_update):
        super().__init__(cfg, on_update)
        self.state.can_manage_storage = True
        self.files: dict[str, tuple[int, float | None]] = {}
        self.deleted: list[str] = []

    def upload_path(self, filename):
        return "/" + filename

    def cache_folder(self):
        return "/cache"

    def storage_folders(self):
        return [("/", "Hauptordner"), ("/cache", "Cache")]

    async def upload(self, filename, data):
        await super().upload(filename, data)
        self.files["/" + filename] = (len(data), time.time())

    async def list_storage(self, folders=None):
        out = []
        for path, label in self.storage_folders():
            if folders and path not in folders:
                continue
            files = [{"name": p.rpartition("/")[2], "path": p, "size": size, "modified": mod}
                     for p, (size, mod) in self.files.items() if (p.rpartition("/")[0] or "/") == path]
            out.append({"path": path, "label": label, "files": files})
        return out

    async def delete_storage(self, paths):
        gone = [p for p in paths if self.files.pop(p, None) is not None]
        self.deleted += gone
        return gone


def with_storage_hub(tmp_path, scenario):
    async def main():
        from ampi.hub import Hub
        hub = Hub(tmp_path)
        printer = StoragePrinter({"id": "p1", "name": "P1"}, hub._on_state)
        hub.drivers["p1"], hub.states["p1"] = printer, printer.state
        hub.config.data["printers"] = [{"id": "p1", "name": "P1", "type": "demo"}]
        return await scenario(hub, printer)
    return asyncio.run(main())


async def print_once(hub, printer, end="complete"):
    printer.go("standby")                  # AMPI knows the printer before the print (a first report is no start)
    await settle()
    await hub.send_file("p1", "part.gcode", GCODE, start=True)
    printer.go("printing")
    await settle()
    printer.go(end)
    await settle()


def test_own_upload_is_deleted_after_its_print_only(tmp_path):
    async def scenario(hub, printer):
        await print_once(hub, printer)
        after_finish = list(printer.deleted)
        await print_once(hub, printer, end="cancelled")              # kept: it may be started again
        after_cancel = list(printer.deleted)
        hub.set_storage_settings("p1", {"own_uploads": False})
        await print_once(hub, printer)
        return after_finish, after_cancel, list(printer.deleted), hub.uploads.paths("p1")
    finished, cancelled, switched_off, known = with_storage_hub(tmp_path, scenario)
    assert finished == ["/part.gcode"] and cancelled == ["/part.gcode"] and switched_off == ["/part.gcode"]
    assert known == {"/part.gcode"}                         # the cancelled print's file is still AMPI's own


def test_the_running_print_keeps_its_file(tmp_path):
    async def scenario(hub, printer):
        printer.files = {"/cache/part_plate_1.gcode": (10, time.time()), "/cache/other.gcode": (20, time.time())}
        printer.go("printing")                               # filename "part"
        await settle()
        overview = await hub.storage_overview("p1")
        with pytest.raises(PrinterError, match="laufenden Druck"):
            await hub.delete_storage("p1", ["/cache/other.gcode", "/cache/part_plate_1.gcode"])
        refused = list(printer.deleted)
        deleted = await hub.delete_storage("p1", ["/cache/other.gcode"])
        printer.state.filename = ""                          # printing, file unknown: nothing may go
        with pytest.raises(PrinterError):
            await hub.delete_storage("p1", ["/cache/part_plate_1.gcode"])
        with pytest.raises(ValueError):
            await hub.delete_storage("p1", [])
        return overview, refused, deleted, [e["text"] for e in hub.events if e["kind"] == "action"]
    overview, refused, deleted, actions = with_storage_hub(tmp_path, scenario)
    cache = next(f for f in overview["folders"] if f["path"] == "/cache")
    assert {f["name"]: f["in_use"] for f in cache["files"]} == {"part_plate_1.gcode": True, "other.gcode": False}
    assert cache["total"] == 30 and overview["cache_folder"] == "/cache"
    assert refused == [] and deleted == ["/cache/other.gcode"]                # all or nothing
    assert actions[-1] == "Ausgeführt (Nutzer): P1: auf dem Drucker löschen: other.gcode"


def test_old_cache_files_are_cleared_out_between_prints(tmp_path):
    async def scenario(hub, printer):
        now = time.time()
        printer.files = {"/cache/old.gcode": (100_000_000, now - 40 * DAY), "/cache/new.gcode": (5, now - DAY),
                         "/cache/no_clock.gcode": (5, 315532800.0), "/cache/no_date.gcode": (5, None),
                         "/old_root.gcode.3mf": (5, now - 90 * DAY)}
        hub._storage_tick(now)                                     # no limit set: nothing to do
        hub.set_storage_settings("p1", {"cache_days": 30})
        hub._storage_tick(now)                                     # not yet: first look shortly after the start
        await settle()
        early = list(printer.deleted)
        printer.go("printing")
        hub._storage_tick(now + FIRST_CHECK_S + 1)                 # due, but a print runs
        await settle()
        during = list(printer.deleted)
        printer.go("standby")
        hub._storage_tick(now + FIRST_CHECK_S + 2)
        await settle()
        hub._storage_tick(now + FIRST_CHECK_S + 3)                 # just looked: not again for hours
        await settle()
        return early, during, list(printer.deleted), [e["text"] for e in hub.events if e["kind"] == "action"]
    early, during, deleted, actions = with_storage_hub(tmp_path, scenario)
    assert early == [] and during == [] and deleted == ["/cache/old.gcode"]   # not new, undated or outside the cache
    assert actions == ["Ausgeführt (Speicherpflege): P1: Cache aufräumen – 1 Datei(en) älter als 30 Tage, 100,0 MB"]
    assert CHECK_EVERY_S > FIRST_CHECK_S + 3


def test_storage_settings_survive_saving_the_settings_page(tmp_path):
    async def scenario(hub, printer):
        hub.config.data["server"].update(access_token="full-token", read_token="read-token")
        async with TestClient(TestServer(__import__("ampi.web", fromlist=["create_app"]).create_app(hub))) as client:
            hub.drivers["p1"], hub.states["p1"] = printer, printer.state     # the app start reloads the config
            printer.files = {"/cache/a.gcode": (10, time.time()), "/b.gcode.3mf": (20, time.time())}
            read = {"Authorization": "Bearer read-token"}
            full = {"Authorization": "Bearer full-token"}
            listed = await client.get("/api/printers/p1/storage", headers=read)
            overview = await listed.json()
            denied = await client.post("/api/printers/p1/storage/delete", json={"paths": ["/b.gcode.3mf"]},
                                       headers=read)
            deleted = await client.post("/api/printers/p1/storage/delete", json={"paths": ["/b.gcode.3mf"]},
                                        headers=full)
            setting = await client.put("/api/printers/p1/storage/settings", json={"cache_days": 14}, headers=full)
            page = hub.config.public()
            page["storage"] = {"p1": {"own_uploads": False, "cache_days": 0}}     # an old copy of the settings
            await client.put("/api/config", json=page, headers=full)
            return (listed.status, overview, denied.status, deleted.status, (await deleted.json())["deleted"],
                    (await setting.json())["settings"], hub.storage_settings("p1"))
    status, overview, denied, del_status, deleted, setting, kept = with_storage_hub(tmp_path, scenario)
    assert status == 200 and [f["path"] for f in overview["folders"]] == ["/", "/cache"]
    assert denied in (401, 403) and del_status == 200 and deleted == ["/b.gcode.3mf"]
    assert setting == {"own_uploads": True, "cache_days": 14} == kept


def test_storage_settings_of_removed_printers_are_dropped(tmp_path):
    from ampi.config import Config
    cfg = Config(tmp_path / "config.json")
    cfg.update({"printers": [{"id": "p1", "name": "P1", "type": "demo"}],
                "storage": {"p1": {"cache_days": 7}, "gone": {"cache_days": 7}}})
    assert cfg.get("storage") == {"p1": {"own_uploads": True, "cache_days": 7}}


def test_demo_bambu_printers_have_a_card():
    from ampi.printers.demo import DemoPrinter
    a1 = DemoPrinter({"id": "a", "name": "A1", "model": "a1mini"}, lambda s: None)
    a1.refresh()
    folders = asyncio.run(a1.list_storage())
    assert a1.state.can_manage_storage and [f["path"] for f in folders] == ["/", "/cache", "/timelapse"]
    assert asyncio.run(a1.delete_storage(["/cache/gear_set_plate_2.gcode", "/cache/gone.gcode"])) == \
        ["/cache/gear_set_plate_2.gcode"]
    with pytest.raises(PrinterError):
        asyncio.run(a1.delete_storage(["/logger/x.log"]))
    u1 = DemoPrinter({"id": "u", "name": "U1", "model": "u1"}, lambda s: None)
    u1.refresh()
    assert not u1.state.can_manage_storage and u1.upload_path("a.gcode") == ""


# --- Downloading files of the storage --------------------------------------------------
def test_blocks_from_a_thread_arrive_in_order_and_an_early_end_stops_the_reader():
    import threading

    from ampi.printer_files import stream_blocking

    async def main():
        ended = threading.Event()

        def reader(deliver):
            try:
                deliver(1000)                                # the size first, then the blocks
                for i in range(1000):
                    deliver(bytes([i % 256]))
            finally:
                ended.set()

        got = [item async for item in stream_blocking(reader)]
        assert got[0] == 1000 and b"".join(got[1:]) == bytes(i % 256 for i in range(1000))
        ended.clear()
        blocks = stream_blocking(reader, ahead=2)
        assert await anext(blocks) == 1000
        await blocks.aclose()                                # the browser went away after the first block
        assert await asyncio.to_thread(ended.wait, 5)        # the reader stopped, 999 blocks were never read

        def broken(deliver):
            deliver(None)
            raise OSError("connection reset")
        with pytest.raises(OSError, match="reset"):
            [item async for item in stream_blocking(broken)]
    asyncio.run(main())


class CardFTP:
    """A Bambu card over FTPS as far as reading goes: LIST, SIZE and RETR."""

    def __init__(self):
        self.commands, self.closed = [], False
        self.files = {"/a.gcode.3mf": b"PK-root", "/cache/b.gcode.3mf": b"PK-cache", "/cache/c.gcode": b"G1"}

    def retrlines(self, cmd, callback):
        folder = cmd.split(" ", 1)[1]
        stamps = {"/a.gcode.3mf": "Jun 12 2026", "/cache/b.gcode.3mf": "Jul 01 2026", "/cache/c.gcode": "Jul 02 2026"}
        for path, data in self.files.items():
            if (path.rpartition("/")[0] or "/") == folder:
                callback(f"-rw-rw-rw-   1 root  root  {len(data):8d} {stamps[path]} {path.rpartition('/')[2]}")

    def voidcmd(self, cmd):
        self.commands.append(cmd)

    def size(self, path):
        if path not in self.files:
            raise ftplib.error_perm("550 Could not get file size.")
        return len(self.files[path])

    def retrbinary(self, cmd, callback, blocksize=8192):
        path = cmd.split(" ", 1)[1]
        self.commands.append(cmd)
        if path not in self.files:
            raise ftplib.error_perm("550 Failed to open file.")
        data = self.files[path]
        for start in range(0, len(data), 3):
            callback(data[start:start + 3])

    def quit(self):
        self.closed = True


def test_bambu_lists_its_print_files_and_reads_them_back(monkeypatch):
    ftp = CardFTP()
    monkeypatch.setattr(bambu_files, "_session", lambda host, code, timeout: ftp)
    printer = bambu()

    async def main():
        files = await printer.list_files()
        assert [(f["name"], f["path"], f["folder"]) for f in files] == [
            ("cache/b.gcode.3mf", "/cache/b.gcode.3mf", "Cache"), ("a.gcode.3mf", "/a.gcode.3mf", "Hauptordner")]
        assert await printer.download("cache/b.gcode.3mf") == b"PK-cache"           # for the check before printing
        for bad, text in (("timelapse/video.mp4", "fasst"), ("../etc/x.3mf", "fasst"), ("cache/c.gcode", "3MF"),
                          ("logger/x.3mf", "fasst")):
            with pytest.raises(PrinterError, match=text):
                await printer.download(bad)
        with pytest.raises(PrinterError, match="gibt es auf dem Drucker nicht"):
            await printer.download("gone.gcode.3mf")
        blocks = [item async for item in printer.read_storage("/cache/b.gcode.3mf")]
        assert blocks[0] == 8 and b"".join(blocks[1:]) == b"PK-cache"
        assert "RETR /cache/b.gcode.3mf" in ftp.commands and ftp.closed
        with pytest.raises(PrinterError, match="gibt es auf dem Drucker nicht"):
            [item async for item in printer.read_storage("/cache/gone.gcode.3mf")]
        with pytest.raises(PrinterError, match="fasst"):
            [item async for item in printer.read_storage("/logger/x.log")]
    asyncio.run(main())
    cloud = bambu(control=False)
    with pytest.raises(Exception, match="Nur Überwachung"):
        asyncio.run(cloud.download("a.gcode.3mf"))


def test_names_of_downloads_survive_umlauts_and_quotes():
    from ampi.web import attachment
    assert attachment("Würfel (2).gcode.3mf") == ("attachment; filename=\"W_rfel _2_.gcode.3mf\"; "
                                                  "filename*=UTF-8''W%C3%BCrfel%20%282%29.gcode.3mf")
    assert 'filename="a_b.3mf"' in attachment('a"b.3mf')


def test_storage_download_over_the_web(tmp_path):
    from ampi.hub import Hub
    from ampi.printers.demo import DemoPrinter
    from ampi.web import create_app

    async def main():
        hub = Hub(tmp_path)
        hub.config.data["server"] = {"access_token": "full-token", "read_token": "watch-token"}
        full, watch = {"Authorization": "Bearer full-token"}, {"Authorization": "Bearer watch-token"}
        url, path = "/api/printers/a/storage/download", "/timelapse/video_demo.mp4"
        async with TestClient(TestServer(create_app(hub))) as client:
            a1 = DemoPrinter({"id": "a", "name": "A1", "model": "a1mini"}, hub._on_state)
            a1.refresh()
            hub.drivers["a"], hub.states["a"] = a1, a1.state
            look = await client.get(url, params={"path": path, "check": "1"}, headers=full)
            assert (await look.json())["name"] == "video_demo.mp4"
            resp = await client.get(url, params={"path": path}, headers=full)
            body = await resp.read()
            assert resp.status == 200 and body.startswith(b"; HEADER_BLOCK_START")
            assert resp.headers["Content-Length"] == str(len(body)) and resp.content_type == "video/mp4"
            assert resp.headers["Content-Disposition"].startswith('attachment; filename="video_demo.mp4"')
            gone = await client.get(url, params={"path": "/cache/gone.gcode"}, headers=full)
            assert gone.status == 400 and "gibt es auf dem Drucker nicht" in (await gone.json())["error"]
            system = await client.get(url, params={"path": "/logger/x.log"}, headers=full)
            assert system.status == 400 and "fasst" in (await system.json())["error"]
            assert (await client.get("/api/printers/a/storage", headers=watch)).status == 200    # watching: the list
            assert (await client.get(url, params={"path": path}, headers=watch)).status == 403   # not the files
    asyncio.run(main())
