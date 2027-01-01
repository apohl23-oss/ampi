"""Terminal data in backups (ADR 0011 'Backups', ADR 0010 section 4): the Marlin settings texts under
extensions/terminal/settings/<slug>/ and the sent history in ext_terminal_sents travel with a full backup
and with one without secrets, restore byte-identical on other systems, keep portable slugs, leave out
names no system can hold, and never hold a refused credential line."""

import json
import sqlite3
import struct
import zipfile
from pathlib import Path

import pytest

from ampi import backup
from ampi.extensions.terminal.history import SCHEMA
from ampi.extensions.terminal.routes import _slug
from ampi.hub import Hub
from tests.test_backup import stocked
from tests.test_terminal_service import Fake, make_service, run, wait_done

SETTINGS_NAME = "marlin-settings-20260101-120000.txt"
SETTINGS_TEXT = b"echo:Marlin settings\r\nM92 X80.00\r\n; Drucker K\xc3\xbcche\r\n"

ROWS = [(1700000000.0, "x1", "cmd-1", "M105", "ok"), (1700000001.5, "x1", "cmd-2", "G28", "ok")]


def add_terminal_data(folder: Path, slugs=("x1",), text=SETTINGS_TEXT) -> dict[str, Path]:
    """Terminal settings texts in a stocked data folder; returns the settings paths by slug."""
    paths = {}
    for slug in slugs:
        path = folder / "extensions" / "terminal" / "settings" / slug / SETTINGS_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text)
        paths[slug] = path
    return paths


def add_history(folder: Path, rows=ROWS) -> None:
    con = sqlite3.connect(folder / "ampi.db")
    try:
        con.executescript(SCHEMA)
        con.executemany("INSERT INTO ext_terminal_sents (ts, printer_id, command_id, line, outcome)"
                        " VALUES (?, ?, ?, ?, ?)", rows)
        con.commit()
    finally:
        con.close()


def history_rows(folder: Path) -> list[tuple]:
    con = sqlite3.connect(folder / "ampi.db")
    try:
        return con.execute("SELECT ts, printer_id, command_id, line, outcome FROM ext_terminal_sents"
                           " ORDER BY id").fetchall()
    finally:
        con.close()


def db_copy_rows(archive: Path, work: Path) -> list[tuple]:
    with zipfile.ZipFile(archive) as zf:
        (work / "copy.db").write_bytes(zf.read("data/ampi.db"))
    con = sqlite3.connect(work / "copy.db")
    try:
        return con.execute("SELECT ts, printer_id, command_id, line, outcome FROM ext_terminal_sents"
                           " ORDER BY id").fetchall()
    finally:
        con.close()


def assert_terminal_restored(folder: Path, slugs, rows=ROWS, text=SETTINGS_TEXT) -> None:
    for slug in slugs:
        restored = folder / "extensions" / "terminal" / "settings" / slug / SETTINGS_NAME
        assert restored.read_bytes() == text
    assert history_rows(folder) == rows


# --- 1. Full and secretless backups ---------------------------------------------------------

@pytest.mark.parametrize("secrets", [True, False])
def test_terminal_settings_and_history_travel_and_restore_byte_identical(tmp_path, secrets):
    folder = tmp_path / "data"
    hub = stocked(folder)
    add_terminal_data(folder)
    hub.db.conn.executescript(SCHEMA)
    hub.db.conn.executemany("INSERT INTO ext_terminal_sents (ts, printer_id, command_id, line, outcome)"
                            " VALUES (?, ?, ?, ?, ?)", ROWS)
    hub.db.conn.commit()
    archive = tmp_path / "b.zip"
    manifest = backup.create(folder, archive, secrets=secrets)
    rel = f"extensions/terminal/settings/x1/{SETTINGS_NAME}"
    assert rel in manifest["files"]
    assert not [w for w in manifest["warnings"] if "extensions/terminal" in w]
    with zipfile.ZipFile(archive) as zf:
        assert zf.read("data/" + rel) == SETTINGS_TEXT
    assert db_copy_rows(archive, tmp_path) == ROWS
    hub.db.close()
    other = tmp_path / "other"
    result = backup.restore(other, archive)
    assert not result["skipped"]
    assert_terminal_restored(other, ("x1",))


# --- 2. Portable slugs ----------------------------------------------------------------------

@pytest.mark.parametrize("pid, slug", [
    ("CON", "printer-con"), ("aux.1", "aux-1"), ("Drucker Küche", "drucker-kueche"),
    ("a/b", "a-b"), ("..", "printer")])
def test_settings_slug_is_portable_and_survives_backup_and_restore(tmp_path, pid, slug):
    assert _slug(pid) == slug
    rel = f"extensions/terminal/settings/{slug}/{SETTINGS_NAME}"
    assert backup.portable(rel)
    folder = tmp_path / "data"
    hub = stocked(folder)
    add_terminal_data(folder, slugs=(slug,))
    hub.db.close()
    add_history(folder)
    archive = tmp_path / "b.zip"
    manifest = backup.create(folder, archive)
    assert rel in manifest["files"]
    assert not [w for w in manifest["warnings"] if rel in w or slug in w]
    other = tmp_path / "other"
    result = backup.restore(other, archive)
    assert not result["skipped"]
    assert_terminal_restored(other, (slug,))


# --- 3. Archives written on another platform ------------------------------------------------

def write_foreign_archive(source: Path, target: Path, *, create_system: int, separator: str,
                          platform: str, external_attr: int, directory_entries=(), extra_members=()) -> None:
    """Rewrites a backup with another platform's zip shape: its own member separator, create_system
    (0 = Windows/FAT, 3 = Unix) and external attributes, stored without compression, and a platform field
    in the manifest (the current manifest carries none; a reader must not choke on one). This simulates
    zip writers, not AMPI itself: AMPI writes through zipfile, which stores '/' members on every platform
    (create_system 0 on Windows, 3 on Unix). directory_entries are stored names as given (trailing
    separator included); extra_members are (stored name, bytes) pairs added without a manifest entry."""
    with zipfile.ZipFile(source) as zf:
        files = [(n.removeprefix("data/"), zf.read(n)) for n in zf.namelist() if n != backup.MANIFEST]
        manifest = json.loads(zf.read(backup.MANIFEST))
    manifest["platform"] = platform
    members = [(("data/" + rel if rel != backup.MANIFEST else rel).replace("/", separator), data)
               for rel, data in files]
    members.append((backup.MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2).encode()))
    members += [(name, b"") for name in directory_entries] + list(extra_members)
    dos_date, dos_time = ((2026 - 1980) << 9) | (1 << 5) | 1, 12 << 11
    body, central = bytearray(), bytearray()
    for stored_name, data in members:
        name = stored_name.encode()
        crc, offset = zipfile.crc32(data) & 0xFFFFFFFF, len(body)
        body += struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0x800, 0, dos_time, dos_date,
                            crc, len(data), len(data), len(name), 0) + name + data
        central += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, (create_system << 8) | 20, 20, 0x800, 0,
                               dos_time, dos_date, crc, len(data), len(data), len(name), 0, 0, 0, 0,
                               external_attr, offset) + name
    end = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(members), len(members), len(central), len(body), 0)
    target.write_bytes(bytes(body) + bytes(central) + end)


# AMPI through zipfile stores '/' members everywhere; only create_system/external attributes differ by OS
# (macOS writes like Linux here, so it has no row of its own). The backslash row is a third-party re-zip.
@pytest.mark.parametrize("create_system, separator, platform, external_attr", [
    (0, "/", "windows-ampi", 0),              # AMPI on Windows: create_system 0, '/' members
    (3, "/", "linux-ampi", 0o644 << 16),          # AMPI on Linux/macOS: Unix create_system and mode
    (0, "\\", "windows-rezip", 0)])           # third-party Windows re-zip: backslash separators
def test_a_foreign_archive_restores_on_this_platform(tmp_path, create_system, separator, platform, external_attr):
    folder = tmp_path / "data"
    hub = stocked(folder)
    add_terminal_data(folder)
    hub.db.conn.executescript(SCHEMA)
    hub.db.conn.executemany("INSERT INTO ext_terminal_sents (ts, printer_id, command_id, line, outcome)"
                            " VALUES (?, ?, ?, ?, ?)", ROWS)
    hub.db.conn.commit()
    hub.db.close()
    made = tmp_path / "made.zip"
    backup.create(folder, made)
    foreign = tmp_path / "foreign.zip"
    write_foreign_archive(made, foreign, create_system=create_system, separator=separator,
                          platform=platform, external_attr=external_attr,
                          directory_entries=("data/extensions/", "data\\extensions\\terminal\\settings\\x1\\"))
    with zipfile.ZipFile(foreign) as zf:
        assert json.loads(zf.read(backup.MANIFEST))["platform"] == platform
        assert all(i.create_system == create_system for i in zf.infolist())
    stored = foreign.read_bytes()      # the raw headers carry the writer's own separator, whatever this host reads
    assert ("data" + separator + "extensions").encode() in stored
    other = tmp_path / "other"
    result = backup.restore(other, foreign)
    assert not result["skipped"]
    # The CRLF settings text comes back byte-exact: a restore never translates line endings.
    assert_terminal_restored(other, ("x1",))


def test_an_archive_with_members_colliding_after_normalization_is_refused(tmp_path):
    """The settings member stored twice, once with '/' and once with '\\': after normalization the two names
    are one, so the archive's contents no longer match its manifest list and inspect/restore refuse it."""
    folder = tmp_path / "data"
    hub = stocked(folder)
    add_terminal_data(folder)
    hub.db.close()
    made = tmp_path / "made.zip"
    backup.create(folder, made)
    foreign = tmp_path / "foreign.zip"
    write_foreign_archive(made, foreign, create_system=0, separator="/", platform="windows-rezip",
                          external_attr=0,
                          extra_members=[("data\\extensions\\terminal\\settings\\x1\\" + SETTINGS_NAME, b"dup")])
    with pytest.raises(ValueError, match=r"passt nicht"):
        backup.inspect(foreign)
    with pytest.raises(ValueError, match=r"passt nicht"):
        backup.restore(tmp_path / "other", foreign)
    assert not (tmp_path / "other").exists()


def test_member_name_maps_backslash_stored_members_without_this_hosts_help():
    """ZipInfo itself translates separators when reading on Windows, so on that host the restore above cannot
    tell whether AMPI's own mapping works; a stub whose members keep their backslashes can (as on Linux)."""
    class Member:
        def __init__(self, filename):
            self.filename = filename

    class StubZip:
        def __init__(self):
            self.members = [Member(r'data\extensions\terminal\settings\x1\f.txt'), Member('data/config.json')]
            self.calls = 0

        def infolist(self):
            self.calls += 1
            return self.members

    zf = StubZip()
    rel = 'extensions/terminal/settings/x1/f.txt'
    assert backup._member_name(zf, rel) == r'data\extensions\terminal\settings\x1\f.txt'
    assert backup._member_name(zf, rel) == r'data\extensions\terminal\settings\x1\f.txt'
    assert zf.calls == 1                     # the mapping is built once, not per file
    assert backup._member_name(zf, 'config.json') == 'data/config.json'
    with pytest.raises(ValueError, match='passt nicht'):
        backup._member_name(zf, 'nope.txt')  # a miss is refused, not handed to zipfile.open as a bare KeyError
    colliding = StubZip()
    colliding.members.append(Member('data/extensions/terminal/settings/x1/f.txt'))
    with pytest.raises(ValueError, match='passt nicht'):
        backup._member_name(colliding, rel)  # two stored names, one normalized name: refused on the spot


# --- 4. Names no system can hold ------------------------------------------------------------

def test_a_nonportable_terminal_file_is_left_out_with_a_warning(tmp_path, monkeypatch):
    """Windows cannot even create some of these names and strips a trailing dot or space, and other systems
    allow all of them: the names are handed to the backup as members (as on Linux/macOS), and the backup must
    leave each out with a warning instead of failing or producing an unrestorable archive."""
    folder = tmp_path / "data"
    hub = stocked(folder)
    add_terminal_data(folder)
    hub.db.close()
    add_history(folder)
    base = "extensions/terminal/settings/x1"
    odd = [f"{base}/bad:name.txt", f"{base}/trail.", f"{base}/space "]
    real = backup._members
    monkeypatch.setattr(backup, "_members", lambda f, s: real(f, s) + odd)
    archive = tmp_path / "b.zip"
    manifest = backup.create(folder, archive)
    assert [w.split(" was left out")[0] for w in manifest["warnings"]] == odd
    assert not set(odd) & set(manifest["files"])
    good = f"{base}/{SETTINGS_NAME}"
    assert good in manifest["files"]
    other = tmp_path / "other"
    result = backup.restore(other, archive)
    assert not result["skipped"]
    assert_terminal_restored(other, ("x1",))


# --- 5. Built-in extension treatment (ADR 0011 'Backups') -----------------------------------

def add_other_extension(folder: Path, secret: bytes = b"other-secret-now") -> None:
    path = folder / "extensions" / "other" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(secret)
    con = sqlite3.connect(folder / "ampi.db")
    try:
        con.execute("CREATE TABLE IF NOT EXISTS ext_other_notes (id INTEGER PRIMARY KEY, note TEXT)")
        con.execute("DELETE FROM ext_other_notes")
        con.execute("INSERT INTO ext_other_notes (note) VALUES (?)", (secret.decode(),))
        con.commit()
    finally:
        con.close()


def other_rows(folder: Path) -> list[tuple]:
    con = sqlite3.connect(folder / "ampi.db")
    try:
        return con.execute("SELECT note FROM ext_other_notes ORDER BY id").fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()


def stocked_terminal(tmp_path: Path, *, with_other: bool) -> tuple[Path, Path]:
    folder = tmp_path / "data"
    hub = stocked(folder)
    add_terminal_data(folder)
    hub.db.conn.executescript(SCHEMA)
    hub.db.conn.executemany("INSERT INTO ext_terminal_sents (ts, printer_id, command_id, line, outcome)"
                            " VALUES (?, ?, ?, ?, ?)", ROWS)
    hub.db.conn.commit()
    hub.db.close()
    if with_other:
        add_other_extension(folder, b"other-secret-in-backup")
    return folder, tmp_path / "b.zip"


def populated_other(tmp_path: Path) -> Path:
    folder = tmp_path / "target"
    hub = Hub(folder)
    hub.config.update({"printers": []})
    hub.db.close()
    add_terminal_data(folder, text=b"stale terminal settings\r\n")
    add_history(folder, rows=[(1.0, "x1", "old", "M105", "ok")])
    add_other_extension(folder, b"other-secret-now")
    return folder


def test_without_secrets_the_terminal_travels_but_a_foreign_extension_does_not(tmp_path):
    folder, archive = stocked_terminal(tmp_path, with_other=True)
    manifest = backup.create(folder, archive, secrets=False)
    assert f"extensions/terminal/settings/x1/{SETTINGS_NAME}" in manifest["files"]
    assert not any(n.startswith("extensions/other/") for n in manifest["files"])
    assert db_copy_rows(archive, tmp_path) == ROWS        # ext_terminal_sents is a built-in table
    with zipfile.ZipFile(archive) as zf:
        db_bytes = zf.read("data/ampi.db")
        (tmp_path / "copy.db").write_bytes(db_bytes)
    assert b"other-secret-in-backup" not in db_bytes      # scrubbed table, and no secret left in free pages
    con = sqlite3.connect(tmp_path / "copy.db")
    try:
        names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        con.close()
    assert "ext_other_notes" not in names
    target = populated_other(tmp_path)
    result = backup.restore(target, archive)
    assert not result["skipped"]
    assert_terminal_restored(target, ("x1",))             # builtin folder and table replaced
    assert (target / "extensions" / "other" / "settings.json").read_bytes() == b"other-secret-now"
    assert other_rows(target) == [("other-secret-now",)]  # foreign table kept from this system


def test_with_secrets_the_terminal_and_a_foreign_extension_both_travel(tmp_path):
    folder, archive = stocked_terminal(tmp_path, with_other=True)
    manifest = backup.create(folder, archive, secrets=True)
    assert "extensions/other/settings.json" in manifest["files"]
    target = populated_other(tmp_path)
    result = backup.restore(target, archive)
    assert not result["skipped"]
    assert_terminal_restored(target, ("x1",))
    assert (target / "extensions" / "other" / "settings.json").read_bytes() == b"other-secret-in-backup"
    assert other_rows(target) == [("other-secret-in-backup",)]


# --- 6. A refused credential line never reaches the history or a backup ---------------------

@pytest.mark.parametrize("secrets", [True, False])
def test_a_refused_credential_line_is_not_in_the_backup_database(tmp_path, secrets):
    folder = tmp_path / "data"
    hub, service, driver = make_service(folder, driver=Fake({"id": "p1", "name": "Fake"}, lambda state: None))

    async def scenario():
        await service.start()
        try:
            assert (await service.send_terminal("p1", "M105"))["status"] == "accepted"
            await wait_done(service)
            refused = await service.send_terminal("p1", 'M587 S"alice" P"hunter2-secret"')
            assert refused["status"] == "refused"
            assert driver.sent == ["M105"]
            assert [r["line"] for r in service.history.recent_sents("p1")] == ["M105"]
        finally:
            await service.stop()

    run(scenario())
    hub.db.close()
    archive = tmp_path / "b.zip"
    backup.create(folder, archive, secrets=secrets)
    lines = [row[3] for row in db_copy_rows(archive, tmp_path)]
    assert lines == ["M105"]
    with zipfile.ZipFile(archive) as zf:     # the extracted database, not the compressed zip, holds plain text
        db_bytes = zf.read("data/ampi.db")
    assert b"hunter2-secret" not in db_bytes and b"M587" not in db_bytes

