"""Backup and restore (ampi/backup.py): what goes into a backup and what stays out, secrets with and without, a
consistent copy of the database, restoring as a whole or not at all, refusing broken or foreign files, the restore
the web UI leaves for the next start, the folder lock, the command line, the HTTP side and the backup before an
update."""

import asyncio
import io
import json
import logging
import os
import sqlite3
import sys
import time
import zipfile
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ampi import __main__ as cli
from ampi import backup
from ampi import updater as up
from ampi.config import MASK
from ampi.hub import Hub
from ampi.web import create_app
from tests.test_server import add_fake_printer
from tests.test_updater import source_folder

PRINTER = {"id": "x1", "name": "X1C", "type": "bambu", "host": "192.168.1.50", "serial": "01S00A000000000",
           "access_code": "code-before"}
FULL = {"Authorization": "Bearer full-token"}
READ = {"Authorization": "Bearer read-token"}


def stocked(folder: Path) -> Hub:
    """A data folder with something of everything AMPI keeps, plus things that must stay out of a backup."""
    hub = Hub(folder)
    hub.config.update({"printers": [PRINTER], "server": {**hub.config.get("server"), "access_token": "full-token",
                                                         "read_token": "read-token"}})
    hub.spools.create({"vendor": "Sunlu", "material": "PLA", "color": "#FF0000", "notes": "shelf 2"})
    hub.db.add_event({"ts": time.time(), "printer_id": "x1", "kind": "error", "severity": "warn", "message": "x"})
    hub.db.add_job({"printer_id": "x1", "printer": "X1C", "file": "part.gcode", "started": 1.0, "ended": 2.0,
                    "duration_s": 1.0, "result": "done", "filament_mm": 100.0})
    hub.queue.add("x1", "part.gcode", b"G28\n")
    for name, data in {"bilder/a.jpg": b"\xff\xd8" * 50, "lightshow/settings.json": b"{}",
                       "lightshow/music.mp3": b"ID3" * 20, "plugins/own/plugin.json": b"{}",
                       "plugins/own/__pycache__/x.pyc": b"x", "auth/chatgpt/host.json": b'{"id": "h"}',
                       "maintenance.json": b"{}", "colour-catalogue.json": b"[]",
                       # what stays out: downloaded again, logs, own copies with secrets, older backups, leftovers
                       "hms/de.json": b"{}", "spoolmandb-filaments.json": b"[]", "ampi.log": b"log",
                       "config.json.before-voice": b'{"access_code": "old"}', "zugangstoken.txt": b"token",
                       "backups/filament-1.json": b"{}", "config.json.tmp": b"{}"}.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
    return hub


def config_of(folder: Path) -> dict:
    return json.loads((folder / "config.json").read_text(encoding="utf-8"))


def members(archive: Path) -> set[str]:
    with zipfile.ZipFile(archive) as zf:
        return set(zf.namelist())


def rewrite(archive: Path, change) -> None:
    """Changes a backup the way a damaged or forged file would look: change(files: dict, manifest: dict)."""
    with zipfile.ZipFile(archive) as zf:
        files = {n: zf.read(n) for n in zf.namelist() if n != backup.MANIFEST}
        manifest = json.loads(zf.read(backup.MANIFEST))
    change(files, manifest)
    with zipfile.ZipFile(archive, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
        zf.writestr(backup.MANIFEST, json.dumps(manifest))


# --- What goes in -----------------------------------------------------------------------
def test_a_backup_holds_the_listed_data_and_nothing_else(tmp_path):
    hub = stocked(tmp_path / "data")
    manifest = backup.create(tmp_path / "data", tmp_path / "full.zip")
    expected = {"data/config.json", "data/ampi.db", "data/maintenance.json", "data/colour-catalogue.json",
                "data/bilder/a.jpg", "data/lightshow/settings.json", "data/lightshow/music.mp3",
                "data/plugins/own/plugin.json", "data/auth/chatgpt/host.json", backup.MANIFEST}
    queued = {f"data/{p.relative_to(tmp_path / 'data').as_posix()}" for p in (tmp_path / "data" / "queue").rglob("*")
              if p.is_file()}
    assert queued and members(tmp_path / "full.zip") == expected | queued
    assert manifest["secrets"] and manifest["format"] == backup.FORMAT and manifest["app_version"]
    assert manifest["summary"] == {"printers": 1, "spools": 1, "jobs": 1, "events": 1, "queue": 1, "images": 1,
                                   "music": True, "plugins": 1}
    with zipfile.ZipFile(tmp_path / "full.zip") as zf:
        assert json.loads(zf.read("data/config.json"))["printers"][0]["access_code"] == "code-before"
    if os.name != "nt":
        assert (tmp_path / "full.zip").stat().st_mode & 0o077 == 0          # only the owner may read it
    hub.db.close()


def test_a_backup_without_secrets_masks_them_and_leaves_the_sign_in_out(tmp_path):
    hub = stocked(tmp_path / "data")
    manifest = backup.create(tmp_path / "data", tmp_path / "masked.zip", secrets=False)
    assert not manifest["secrets"]
    assert not any(n.startswith("data/auth/") for n in members(tmp_path / "masked.zip"))
    with zipfile.ZipFile(tmp_path / "masked.zip") as zf:
        config = json.loads(zf.read("data/config.json"))
    assert config["printers"][0]["access_code"] == MASK and config["server"]["access_token"] == MASK
    assert config["printers"][0]["host"] == "192.168.1.50"                  # everything else stays
    assert b"code-before" not in (tmp_path / "masked.zip").read_bytes()
    hub.db.close()


def test_the_database_copy_is_consistent_while_ampi_writes(tmp_path):
    """Rows still in the -wal file belong in the backup, and the copy is one file of its own."""
    hub = stocked(tmp_path / "data")
    hub.db.conn.execute("PRAGMA wal_autocheckpoint=0")
    for n in range(50):
        hub.spools.create({"vendor": f"V{n}", "material": "PETG"})
    assert (tmp_path / "data" / "ampi.db-wal").stat().st_size > 0
    backup.create(tmp_path / "data", tmp_path / "b.zip")
    with zipfile.ZipFile(tmp_path / "b.zip") as zf:
        (tmp_path / "copy.db").write_bytes(zf.read("data/ampi.db"))
    con = sqlite3.connect(tmp_path / "copy.db")
    assert con.execute("SELECT COUNT(*) FROM spools").fetchone()[0] == 51
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    con.close()
    hub.db.close()


def test_every_file_ampi_writes_is_either_backed_up_or_known_to_stay_out(tmp_path):
    """A tripwire for new data files: put them in backup.FILES / FOLDERS, or here with the reason they stay out."""
    folder = tmp_path / "data"
    hub = Hub(folder)
    hub.config.update({"printers": [PRINTER]})
    hub.spools.create({"vendor": "Sunlu", "material": "PLA"})
    hub.queue.add("x1", "part.gcode", b"G28\n")
    stays_out = {"ampi.db-wal", "ampi.db-shm",      # part of the database copy
                 "hms", "spoolmandb-filaments.json", "spoolmandb-materials.json",       # downloaded again
                 "ampi.log", "backups", backup.LOCK, backup.PENDING}
    kept = set(backup.FILES) | set(backup.FOLDERS) | {"auth"}
    unknown = {p.name for p in folder.iterdir()} - kept - stays_out
    assert not unknown, f"classify these data files in backup.py: {unknown}"
    hub.db.close()


# --- Restoring -----------------------------------------------------------------------------
def test_restoring_without_secrets_keeps_the_current_ones(tmp_path):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "masked.zip", secrets=False)
    hub.config.update({"printers": [{**PRINTER, "name": "Renamed", "access_code": "code-now"}]})
    (folder / "auth" / "chatgpt" / "host.json").write_bytes(b'{"id": "now"}')
    hub.db.close()
    result = backup.restore(folder, tmp_path / "masked.zip")
    config = config_of(folder)
    assert config["printers"][0]["name"] == "X1C" and config["printers"][0]["access_code"] == "code-now"
    assert config["server"]["access_token"] == "full-token"                 # nobody is locked out
    assert (folder / "auth" / "chatgpt" / "host.json").read_bytes() == b'{"id": "now"}'
    assert not result["secrets"] and Path(result["saved"]).is_file()


def test_a_complete_restore_brings_back_secrets_and_sign_in(tmp_path):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "full.zip")
    hub.config.update({"printers": [{**PRINTER, "access_code": "code-now"}]})
    (folder / "auth" / "chatgpt" / "host.json").write_bytes(b'{"id": "now"}')
    hub.db.close()
    backup.restore(folder, tmp_path / "full.zip")
    assert config_of(folder)["printers"][0]["access_code"] == "code-before"
    assert (folder / "auth" / "chatgpt" / "host.json").read_bytes() == b'{"id": "h"}'
    if os.name != "nt":
        assert (folder / "config.json").stat().st_mode & 0o077 == 0


def test_a_restore_replaces_items_as_a_whole_and_leaves_foreign_files(tmp_path):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "b.zip")
    hub.spools.create({"vendor": "Later", "material": "ABS"})
    (folder / "bilder" / "later.jpg").write_bytes(b"x")
    hub.db.close()
    (folder / "ampi.db-wal").write_bytes(b"left over from a crash")   # would be read into the restored database
    backup.restore(folder, tmp_path / "b.zip")
    assert sorted(p.name for p in (folder / "bilder").iterdir()) == ["a.jpg"]
    assert not (folder / "ampi.db-wal").exists()
    con = sqlite3.connect(folder / "ampi.db")
    assert [r[0] for r in con.execute("SELECT vendor FROM spools")] == ["Sunlu"]
    con.close()
    assert (folder / "config.json.before-voice").is_file() and (folder / "zugangstoken.txt").is_file()
    assert not list(folder.glob(".restore-*"))                              # the work folder is gone


def test_the_swap_takes_the_side_files_of_the_old_database_along(tmp_path):
    """SQLite would read a -wal file left next to the old database into the restored one. (In a restore the copy
    of the state before usually checkpoints it already; the swap must not rely on that.)"""
    folder, new, old = tmp_path / "data", tmp_path / "new", tmp_path / "old"
    for path, data in ((folder / "ampi.db", b"old"), (folder / "ampi.db-wal", b"old wal"),
                       (folder / "ampi.db-shm", b"shm"), (new / "ampi.db", b"new")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    backup._swap(folder, new, old, ["ampi.db"])
    assert (folder / "ampi.db").read_bytes() == b"new" and (old / "ampi.db-wal").read_bytes() == b"old wal"
    assert not (folder / "ampi.db-wal").exists() and not (folder / "ampi.db-shm").exists()


def test_every_restore_saves_the_state_before_and_five_are_kept(tmp_path):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "b.zip")
    hub.db.close()
    saved = [backup.restore(folder, tmp_path / "b.zip")["saved"] for _ in range(7)]
    autos = backup.list_auto(folder)
    assert len(autos) == backup.KEEP_AUTO and autos[0]["name"] == Path(saved[-1]).name
    assert {a["reason"] for a in autos} == {"restore"} and all(a["secrets"] for a in autos)
    assert (folder / "backups" / "filament-1.json").is_file()               # other files there stay


@pytest.mark.parametrize("damage, message", [
    (lambda f, m: m.update(format="other"), "nicht von AMPI"),
    (lambda f, m: m.update(version=2, app_version="9.0.0"), r"neueren AMPI \(9\.0\.0\)"),
    (lambda f, m: f.update({"data/../evil.txt": b"x"}) or m["files"].update(
        {"../evil.txt": {"size": 1, "sha256": "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"}}),
     "nicht wiederherstellt"),
    (lambda f, m: f.update({"data/extra.txt": b"x"}), "passt nicht"),
    (lambda f, m: f.update({"data/config.json": f["data/config.json"].replace(b"X1C", b"X2C")}),
     "config.json ist beschädigt"),                                     # same size, other content
    (lambda f, m: m["files"]["config.json"].update(size=1), "fehlerhaft"),
    (lambda f, m: m.update(secrets=False), "nicht wiederherstellt: auth/chatgpt/host.json"),
])
def test_broken_or_forged_backups_are_refused_and_change_nothing(tmp_path, damage, message):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "b.zip")
    hub.db.close()
    rewrite(tmp_path / "b.zip", damage)
    before = (folder / "config.json").read_bytes()
    with pytest.raises(ValueError, match=message):
        backup.restore(folder, tmp_path / "b.zip")
    assert (folder / "config.json").read_bytes() == before and not list((folder / "backups").glob("auto-*"))


def test_files_that_are_no_backup_are_refused(tmp_path):
    (tmp_path / "x.zip").write_bytes(b"not a zip")
    with pytest.raises(ValueError, match="kein ZIP-Archiv"):
        backup.inspect(tmp_path / "x.zip")
    with zipfile.ZipFile(tmp_path / "y.zip", "w") as zf:
        zf.writestr("hello.txt", "hi")
    with pytest.raises(ValueError, match="manifest.json fehlt"):
        backup.inspect(tmp_path / "y.zip")


def test_a_damaged_database_is_found_before_anything_is_replaced(tmp_path):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "b.zip")
    hub.db.close()

    def garbage(files, manifest):
        data = b"SQLite format 3\x00" + b"\x00" * 200
        files["data/ampi.db"] = data
        import hashlib
        manifest["files"]["ampi.db"] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    rewrite(tmp_path / "b.zip", garbage)
    before = (folder / "ampi.db").read_bytes()
    with pytest.raises(ValueError, match="ampi.db ist beschädigt"):
        backup.restore(folder, tmp_path / "b.zip")
    assert (folder / "ampi.db").read_bytes() == before and not list((folder / "backups").glob("auto-*"))


def test_a_failure_while_swapping_puts_everything_back(tmp_path, monkeypatch):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "b.zip")
    hub.config.update({"printers": [{**PRINTER, "name": "Now"}]})
    hub.db.close()
    before = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
              if p.is_file() and "backups" not in p.parts}
    real, swapped = os.replace, []

    def flaky(src, dst):
        if ".restore-" in str(src) and str(dst).startswith(str(folder)) and "old" not in Path(src).parts:
            swapped.append(src)
            if len(swapped) == 3:                         # two items are in place already, the third fails once
                raise OSError("disk gone")
        return real(src, dst)
    monkeypatch.setattr(backup.os, "replace", flaky)
    with pytest.raises(OSError, match="disk gone"):
        backup.restore(folder, tmp_path / "b.zip")
    monkeypatch.setattr(backup.os, "replace", real)
    after = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
             if p.is_file() and "backups" not in p.parts}
    assert after == before and config_of(folder)["printers"][0]["name"] == "Now"


def test_a_swap_that_cannot_be_undone_keeps_what_did_not_go_back(tmp_path, monkeypatch, caplog):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "b.zip")
    hub.db.close()
    current = (folder / "config.json").read_bytes()
    real, forward = os.replace, []

    def broken(src, dst):
        src, dst = Path(src), Path(dst)
        if ".restore-" in str(src) and "new" in src.parts and str(dst).startswith(str(folder)):
            forward.append(src)
            if len(forward) == 3:
                raise OSError("disk gone")
        if "old" in src.parts and src.name == "config.json":
            raise OSError("still gone")                  # and moving the configuration back fails as well
        return real(src, dst)
    monkeypatch.setattr(backup.os, "replace", broken)
    with pytest.raises(backup.HalfRestored, match="auto-restore-") as caught:
        backup.restore(folder, tmp_path / "b.zip")
    monkeypatch.setattr(backup.os, "replace", real)
    stage = next(folder.glob(".restore-*"))
    assert str(stage) in str(caught.value)
    assert (stage / "old" / "config.json").read_bytes() == current       # not deleted with the stage
    with caplog.at_level(logging.ERROR, logger="ampi.backup"):
        assert backup.apply_pending(folder) is None                      # the next start leaves it there
    assert stage.is_dir() and "stopped halfway" in caplog.text


def test_a_damaged_database_does_not_stand_in_the_way_of_restoring(tmp_path):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "b.zip")
    hub.db.close()
    for side in ("ampi.db-wal", "ampi.db-shm"):
        (folder / side).unlink(missing_ok=True)
    broken = b"this is no database" * 100
    (folder / "ampi.db").write_bytes(broken)
    saved = backup.restore(folder, tmp_path / "b.zip")["saved"]
    con = sqlite3.connect(folder / "ampi.db")
    assert [r[0] for r in con.execute("SELECT vendor FROM spools")] == ["Sunlu"]
    con.close()
    with zipfile.ZipFile(saved) as zf:                   # the state before is kept as it was, for whoever needs it
        assert zf.read("data/ampi.db") == broken
        assert json.loads(zf.read(backup.MANIFEST))["warnings"] == ["ampi.db is damaged and was copied as it is"]


# --- Between systems (Windows, Linux, macOS, Raspberry Pi) --------------------------------------
@pytest.mark.parametrize("rel, ok", [
    ("queue/3-part.gcode", True), ("bilder/20261229-063000-x1.jpg", True), ("plugins/own/.hidden", True),
    ("plugins/own/con1.txt", True), ("queue/3-a:b.gcode", False), ("plugins/own/what?.txt", False),
    ('plugins/own/"x".json', False), ("plugins/own/a|b", False), ("plugins/own/aux.json", False),
    ("plugins/own/COM1", False), ("plugins/own/trail.", False), ("plugins/own/space ", False),
    ("plugins/own/tab\tname", False), ("plugins/a\\b", False)])
def test_only_names_every_system_can_hold_are_portable(rel, ok):
    assert backup.portable(rel) is ok


def test_a_backup_leaves_out_what_another_system_could_not_restore(tmp_path, monkeypatch):
    """Linux and macOS allow names Windows does not, and Linux tells upper from lower case: such a file would make the
    backup fail on Windows (with a colon: everywhere), so it stays out with a warning and the rest moves anywhere."""
    hub = stocked(tmp_path / "data")
    odd = ["plugins/own/what?.txt", "plugins/own/aux.json", "queue/9-a:b.gcode", "plugins/own/PLUGIN.json"]
    real = backup._members
    monkeypatch.setattr(backup, "_members", lambda folder, secrets: real(folder, secrets) + odd)
    manifest = backup.create(tmp_path / "data", tmp_path / "b.zip")
    assert [w.split(" was left out")[0] for w in manifest["warnings"]] == odd
    assert not set(odd) & set(manifest["files"]) and "plugins/own/plugin.json" in manifest["files"]
    hub.db.close()
    result = backup.restore(tmp_path / "other", tmp_path / "b.zip")
    assert result["skipped"] == [] and result["summary"]["spools"] == 1
    assert config_of(tmp_path / "other")["printers"][0]["access_code"] == "code-before"


def test_an_older_backup_with_names_this_system_cannot_hold_restores_without_them(tmp_path, monkeypatch):
    """A backup an AMPI before 0.15 made on Linux may hold such a name; on Windows (and for upper/lower case also on
    macOS) that one file stays out instead of the restore failing halfway through unpacking."""
    import hashlib
    hub = stocked(tmp_path / "data")
    backup.create(tmp_path / "data", tmp_path / "linux.zip")
    hub.db.close()
    extra = {"plugins/own/what?.txt": b"question", "plugins/own/PLUGIN.json": b"{}"}

    def add(files, manifest):
        for rel, data in extra.items():
            files["data/" + rel] = data
            manifest["files"][rel] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    rewrite(tmp_path / "linux.zip", add)
    monkeypatch.setattr(backup, "STRICT_NAMES", True)
    monkeypatch.setattr(backup, "FOLDED_CASE", True)
    result = backup.restore(tmp_path / "windows", tmp_path / "linux.zip")
    assert sorted(result["skipped"]) == sorted(extra)
    assert (tmp_path / "windows" / "plugins" / "own" / "plugin.json").is_file()
    assert result["summary"]["spools"] == 1 and (tmp_path / "windows" / "ampi.db").is_file()


# --- The restore left for the next start ---------------------------------------------------------
def test_a_staged_restore_runs_at_the_next_start(tmp_path):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "b.zip", secrets=False)
    hub.config.update({"printers": [{**PRINTER, "name": "Now"}]})
    hub.db.close()
    backup.stage(folder, tmp_path / "b.zip", move=False)
    result = backup.apply_pending(folder)
    assert result and config_of(folder)["printers"][0]["name"] == "X1C"
    assert not (folder / backup.PENDING).exists() and backup.apply_pending(folder) is None


def test_a_staged_restore_that_waited_too_long_is_not_done(tmp_path):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "b.zip")
    hub.config.update({"printers": [{**PRINTER, "name": "Now"}]})
    hub.db.close()
    pending = backup.stage(folder, tmp_path / "b.zip", move=False)
    old = time.time() - backup.PENDING_MAX_AGE - 60
    os.utime(pending, (old, old))
    assert backup.apply_pending(folder) is None
    assert config_of(folder)["printers"][0]["name"] == "Now" and not pending.exists()
    assert list((folder / "backups").glob("restore-not-done-*.zip"))


def test_a_staged_restore_that_fails_changes_nothing_and_is_set_aside(tmp_path):
    folder = tmp_path / "data"
    hub = stocked(folder)
    hub.db.close()
    (folder / backup.PENDING).write_bytes(b"not a zip")
    before = (folder / "config.json").read_bytes()
    assert backup.apply_pending(folder) is None
    assert (folder / "config.json").read_bytes() == before and not (folder / backup.PENDING).exists()
    assert list((folder / "backups").glob("restore-failed-*.zip"))


def test_a_staged_restore_broken_off_is_set_aside_too(tmp_path, monkeypatch):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "b.zip")
    hub.db.close()
    backup.stage(folder, tmp_path / "b.zip", move=False)

    def interrupted(*_):
        raise KeyboardInterrupt
    monkeypatch.setattr(backup, "restore", interrupted)
    with pytest.raises(KeyboardInterrupt):
        backup.apply_pending(folder)
    assert not (folder / backup.PENDING).exists()
    assert list((folder / "backups").glob("restore-failed-*.zip"))


def test_a_staged_restore_waits_while_another_ampi_has_the_folder(tmp_path):
    folder = tmp_path / "data"
    hub = stocked(folder)
    backup.create(folder, tmp_path / "b.zip")
    hub.config.update({"printers": [{**PRINTER, "name": "Now"}]})
    hub.db.close()
    backup.stage(folder, tmp_path / "b.zip", move=False)
    running, starting = backup.DataLock(folder), backup.DataLock(folder)
    assert running.acquire() is True
    assert backup.take_folder(folder, starting, wait=0.3) is None
    assert config_of(folder)["printers"][0]["name"] == "Now" and (folder / backup.PENDING).exists()
    running.release()                                    # the AMPI before has gone: the next start does it
    assert backup.take_folder(folder, starting, wait=0)["created"]
    starting.release()
    assert config_of(folder)["printers"][0]["name"] == "X1C"


def test_what_an_interrupted_restore_left_is_tidied_at_the_next_start(tmp_path, caplog):
    folder = tmp_path / "data"
    for stage, files in {".restore-a": ["new/config.json"],                    # unpacked only
                         ".restore-b": ["old/ampi.db", "new/queue/x.gcode"],   # stopped while swapping
                         ".restore-c": ["old/ampi.db"]}.items():               # swapped, not removed yet
        for rel in files:
            (folder / stage / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / stage / rel).write_bytes(b"x")
    (folder / ".restore-c" / "new" / "queue").mkdir(parents=True)
    with caplog.at_level(logging.ERROR, logger="ampi.backup"):
        assert backup.apply_pending(folder) is None
    assert [p.name for p in folder.iterdir()] == [".restore-b"] and ".restore-b" in caplog.text


def test_the_data_lock_tells_whether_ampi_uses_the_folder(tmp_path):
    first, second = backup.DataLock(tmp_path), backup.DataLock(tmp_path)
    assert first.acquire() is True
    assert second.acquire() is False
    first.release()
    assert second.acquire() is True
    second.release()
    (tmp_path / "file").write_text("x")                  # no folder to put the lock in: it cannot tell
    assert backup.DataLock(tmp_path / "file").acquire() is None


# --- Command line -------------------------------------------------------------------------------------
def run(*argv: str) -> int:
    with pytest.raises(SystemExit) as stop:
        cli.main(list(argv))
    return stop.value.code


def test_command_line_backup_and_restore(tmp_path, capsys, monkeypatch):
    folder, target = tmp_path / "data", tmp_path / "other"
    stocked(folder).db.close()
    assert run("backup", "--data", str(folder), "--out", str(tmp_path)) == 0
    out = capsys.readouterr().out
    written = next(tmp_path.glob("ampi-backup-*.zip"))
    assert "every access code" in out and "1 spool(s)" in out
    assert run("backup", "--data", str(folder), "--out", str(tmp_path / "m.zip"), "--without-secrets") == 0
    assert "Without access codes" in capsys.readouterr().out
    assert run("backup", "--data", str(folder), "--out", str(tmp_path / "m.zip")) == 1          # never overwrites

    monkeypatch.setattr("builtins.input", lambda prompt: (_ for _ in ()).throw(EOFError))
    assert run("restore", str(written), "--data", str(target)) == 1
    assert "Nothing was changed" in capsys.readouterr().out and not (target / "config.json").exists()
    assert run("restore", str(written), "--data", str(target), "--yes") == 0
    assert config_of(target)["printers"][0]["access_code"] == "code-before"
    assert "saved in" in capsys.readouterr().out


def test_command_line_restore_refuses_while_ampi_runs(tmp_path, capsys):
    folder = tmp_path / "data"
    stocked(folder).db.close()
    backup.create(folder, tmp_path / "b.zip")
    lock = backup.DataLock(folder)
    assert lock.acquire()
    try:
        assert run("restore", str(tmp_path / "b.zip"), "--data", str(folder), "--yes") == 1
        assert "AMPI is running" in capsys.readouterr().out
        assert not list((folder / "backups").glob("auto-*"))
    finally:
        lock.release()


def test_command_line_says_why_a_file_cannot_be_restored(tmp_path, capsys):
    (tmp_path / "x.zip").write_bytes(b"nope")
    assert run("restore", str(tmp_path / "x.zip"), "--data", str(tmp_path / "data"), "--yes") == 1
    assert "kein ZIP-Archiv" in capsys.readouterr().out


# --- Over HTTP ----------------------------------------------------------------------------------------
def served(folder: Path, monkeypatch) -> Hub:
    """The stocked hub for a test server, without connecting to the Bambu printer of its settings."""
    hub = stocked(folder)

    async def no_drivers():
        pass
    monkeypatch.setattr(hub, "reload_printers", no_drivers)
    return hub


def test_the_download_needs_full_access_and_holds_no_secrets(tmp_path, monkeypatch):
    async def scenario():
        hub = served(tmp_path / "data", monkeypatch)
        async with TestClient(TestServer(create_app(hub))) as client:
            assert (await client.get("/api/backup", headers=READ)).status in (401, 403)
            assert (await client.get("/api/backups", headers=READ)).status in (401, 403)
            resp = await client.get("/api/backup", headers=FULL)
            assert resp.status == 200 and resp.content_type == "application/zip"
            assert "ampi-backup-" in resp.headers["Content-Disposition"]
            body = await resp.read()
        hub.db.close()
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            assert not any(n.startswith("data/auth/") for n in zf.namelist())
            assert json.loads(zf.read("data/config.json"))["printers"][0]["access_code"] == MASK
        assert b"code-before" not in body and b"full-token" not in body
        assert not list((tmp_path / "data" / "backups").glob(".download-*"))   # the file was only on its way
    asyncio.run(scenario())


def test_a_restore_over_http_is_checked_first_then_done_at_the_restart(tmp_path, monkeypatch):
    async def scenario():
        folder = tmp_path / "data"
        hub = served(folder, monkeypatch)
        backup.create(folder, tmp_path / "b.zip", secrets=False)
        hub.config.update({"printers": [{**PRINTER, "name": "Now"}]})
        restarts = []
        monkeypatch.setattr(hub.updater, "restart_soon", lambda **kw: restarts.append(kw))
        body = (tmp_path / "b.zip").read_bytes()
        async with TestClient(TestServer(create_app(hub))) as client:
            assert (await client.post("/api/backup/restore?dry_run=1", data=body, headers=READ)).status in (401, 403)
            r = await client.post("/api/backup/restore?dry_run=1", data=body, headers=FULL)
            info = await r.json()
            assert r.status == 200 and info["dry_run"] and info["summary"]["spools"] == 1 and not info["secrets"]
            assert not (folder / backup.PENDING).exists() and not restarts
            refused = await client.post("/api/backup/restore", data=body,
                                        headers={**FULL, "Origin": "https://evil.example"})
            assert refused.status == 403
            r = await client.post("/api/backup/restore", data=body, headers=FULL)
            assert r.status == 200 and "startet neu" in (await r.json())["message"]
        assert (folder / backup.PENDING).is_file() and restarts
        assert not list((folder / "backups").glob(".upload-*"))
        hub.db.close()
        backup.apply_pending(folder)                     # what the next start does first
        assert config_of(folder)["printers"][0]["name"] == "X1C"
    asyncio.run(scenario())


def test_no_restore_while_a_printer_prints_or_preheats(tmp_path, monkeypatch):
    async def scenario():
        folder = tmp_path / "data"
        hub = served(folder, monkeypatch)
        backup.create(folder, tmp_path / "b.zip")
        restarts = []
        monkeypatch.setattr(hub.updater, "restart_soon", lambda **kw: restarts.append(kw))
        body = (tmp_path / "b.zip").read_bytes()
        async with TestClient(TestServer(create_app(hub))) as client:
            driver = add_fake_printer(hub)                              # status printing
            r = await client.post("/api/backup/restore", data=body, headers=FULL)
            assert r.status == 400 and "druckt" in (await r.json())["error"]
            driver.state.status = "standby"
            hub.preheater.active["u1"] = {"targets": {}}
            r = await client.post("/api/backup/restore", data=body, headers=FULL)
            assert r.status == 400 and "vorheizt" in (await r.json())["error"]
        assert not (folder / backup.PENDING).exists() and not restarts
        hub.db.close()
    asyncio.run(scenario())


def test_automatic_backups_are_listed_and_can_be_restored(tmp_path, monkeypatch):
    async def scenario():
        folder = tmp_path / "data"
        hub = served(folder, monkeypatch)
        saved = backup.auto_backup(folder, "update")
        monkeypatch.setattr(hub.updater, "restart_soon", lambda **kw: None)
        async with TestClient(TestServer(create_app(hub))) as client:
            listed = await (await client.get("/api/backups", headers=FULL)).json()
            assert [b["name"] for b in listed["backups"]] == [saved.name] and listed["keep"] == backup.KEEP_AUTO
            assert listed["backups"][0]["reason"] == "update" and listed["backups"][0]["file_size"] > 0
            r = await client.post(f"/api/backup/restore?dry_run=1&auto={saved.name}", headers=FULL)
            assert r.status == 200 and (await r.json())["secrets"]
            for name in ("../config.json", "filament-1.json", "auto-update-x.zip"):
                r = await client.post(f"/api/backup/restore?dry_run=1&auto={name}", headers=FULL)
                assert r.status == 400
            r = await client.post(f"/api/backup/restore?auto={saved.name}", headers=FULL)
            assert r.status == 200
        assert (folder / backup.PENDING).is_file() and saved.is_file()          # copied, the original stays
        hub.db.close()
    asyncio.run(scenario())


def test_an_upload_larger_than_allowed_is_refused(tmp_path, monkeypatch):
    async def scenario():
        hub = served(tmp_path / "data", monkeypatch)
        monkeypatch.setattr(backup, "MAX_UPLOAD", 1000)
        async with TestClient(TestServer(create_app(hub))) as client:
            r = await client.post("/api/backup/restore?dry_run=1", data=b"x" * 5000, headers=FULL)
            assert r.status == 400 and "MB" in (await r.json())["error"]
        assert not list((tmp_path / "data" / "backups").glob(".upload-*"))
        hub.db.close()
    asyncio.run(scenario())


# --- Before an update ------------------------------------------------------------------------------------
def test_an_update_saves_a_backup_first_and_is_not_installed_without_one(tmp_path, monkeypatch):
    monkeypatch.delenv("AMPI_DOCKER", raising=False)
    root = source_folder(tmp_path / "src")

    async def scenario():
        hub = Hub(tmp_path / "data")
        updater = up.Updater(hub, root)
        applied, restarts = [], []

        async def fake_apply(sha, removed=()):
            applied.append(sha)
        monkeypatch.setattr(updater, "_apply_source", fake_apply)
        monkeypatch.setattr(updater, "restart_soon", lambda **kw: restarts.append(kw))
        updater.status.update(available=True, can_apply=True, target="abc")
        await updater.apply()
        autos = backup.list_auto(tmp_path / "data")
        assert applied == ["abc"] and [a["reason"] for a in autos] == ["update"]

        def broken(folder, reason):
            raise OSError("disk full")
        monkeypatch.setattr(backup, "auto_backup", broken)
        with pytest.raises(up.UpdateError, match="keine Sicherung.*disk full"):
            await updater.apply()
        assert applied == ["abc"]
        hub.db.close()
    asyncio.run(scenario())


def test_the_installed_app_restarts_as_its_own_program(tmp_path, monkeypatch):
    """ampi.exe is AMPI itself: "-m ampi" would be an unknown option there (a restore restarts it)."""
    async def scenario():
        hub = Hub(tmp_path / "data")

        async def stop():
            pass
        monkeypatch.setattr(hub, "stop", stop)
        started = []
        monkeypatch.setattr(up.sys, "frozen", True, raising=False)
        monkeypatch.setattr(up.sys, "argv", ["C:/AMPI/ampiw.exe", "serve", "--port", "8770"])
        monkeypatch.setattr(up.logging, "shutdown", lambda: None)
        monkeypatch.setattr(up.tempfile, "gettempdir", lambda: str(tmp_path))
        monkeypatch.setattr(up.subprocess, "Popen", lambda args, **kw: started.append(args))
        monkeypatch.setattr(up.os, "execv", lambda path, args: started.append(args))
        monkeypatch.setattr(up.os, "_exit", lambda code: started.append(("exit", code)))
        await hub.updater._restart(exit_only=False)
        if os.name == "nt":
            script = (tmp_path / "ampi-restart.cmd").read_text(encoding="utf-8")
            assert f'"{sys.executable}" "serve" "--port" "8770"' in script and '"-m"' not in script
        else:
            assert started == [[sys.executable, "serve", "--port", "8770"]]
        hub.db.close()
    asyncio.run(scenario())
