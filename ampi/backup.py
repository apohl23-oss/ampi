"""Backup and restore of AMPI's data folder.

A backup is one zip file: manifest.json (format, version, what is inside, size and SHA-256 of every file) and the
files under data/. What goes in is a fixed list (FILES, FOLDERS), not "everything in the folder": people put copies
there themselves (an old config with its access codes, a token file for a script), and those must not leave with a
backup whose secrets were taken out. Things AMPI downloads again by itself (SpoolmanDB, HMS texts), logs and older
backups stay out. The database is copied with SQLite's backup API, which reads one consistent state while AMPI goes
on writing; a plain copy of a WAL database can miss what still sits in its -wal file.

Secrets: a backup holds either all of them (`ampi backup`, the automatic ones before an update or a restore; such a
file is readable for its owner only) or none (the download in the web UI, `ampi backup --without-secrets`): every
secret in the configuration becomes the placeholder the settings page shows, and the ChatGPT sign-in stays out.
Restoring a backup without secrets keeps the ones set now, matched by printer, provider and webhook id
(config.restore_secrets), so a restore never locks anybody out.

Restoring replaces the listed items as a whole. Everything is unpacked and checked in a folder next to them first,
then the current state is saved as an automatic backup, then each item is swapped by renaming; a failure on the way
puts back what was swapped already. AMPI must not use the folder meanwhile: `ampi restore` refuses while a server
holds the folder's lock (DataLock), and the web UI leaves the file for the next start (PENDING) and restarts.
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile
import zlib
from pathlib import Path
from typing import Any

from . import __version__
from .config import mask_secrets, restore_secrets
from .extensions import BUILTIN_KEYS
from .i18n import tr
from .storage import write_json

log = logging.getLogger(__name__)

FORMAT = "ampi-backup"
VERSION = 1
MANIFEST = "manifest.json"
PREFIX = "data/"
CONFIG = "config.json"
DATABASE = "ampi.db"
FILES = (CONFIG, DATABASE, "maintenance.json", "colour-catalogue.json")
# queue, event images, music, own blocks, camera references, extension data
FOLDERS = ("queue", "bilder", "lightshow", "plugins", "camera-references", "extensions")
SECRET_FOLDERS = ("auth/chatgpt", "auth/webpush")       # only in a backup with secrets
SKIP_PARTS = {"__pycache__"}
SKIP_SUFFIXES = (".tmp", ".lock", ".pyc")
STORED = (".jpg", ".jpeg", ".png", ".webp", ".mp3", ".m4a", ".aac", ".ogg", ".3mf", ".zip", ".gz")  # packed already

BACKUP_DIR = "backups"
PENDING = "restore-pending.zip"
LOCK = ".ampi.lock"
KEEP_AUTO = 5                  # automatic backups kept in backups/ before an update or a restore
KEEP_SETTING = 3               # … and before a setting the assistant changed, counted on their own
PENDING_MAX_AGE = 600          # a restore left for the next start is only done when that start follows soon
MAX_FILES = 50_000
MAX_TOTAL = 8 * 1024 ** 3      # unpacked, all files together
MAX_UPLOAD = 4 * 1024 ** 3     # a backup sent through the web UI
REASONS = ("update", "restore", "setting")
AUTO_NAME = re.compile(r"auto-(?:update|restore|setting)-\d{8}-\d{6}(?:-\d+)?\.zip")
CHUNK = 256 * 1024
# A backup moves between Windows, Linux, macOS and a Raspberry Pi; Windows is the strictest about names, and Windows
# and macOS do not tell upper from lower case. What this system cannot hold is skipped on restore (older backups).
NOT_PORTABLE = frozenset('<>:"\\|?*')
WINDOWS_DEVICES = frozenset({"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)),
                             *(f"lpt{n}" for n in range(1, 10))})
STRICT_NAMES = os.name == "nt"
FOLDED_CASE = os.name == "nt" or sys.platform == "darwin"


def portable(rel: str) -> bool:
    """A path every system AMPI runs on can hold: no part with <>:"\\|?* or a control character, none ending in a
    dot or a space, none named like a Windows device (CON, NUL, COM1 …)."""
    for part in rel.split("/"):
        if (not part or part[-1] in ". " or NOT_PORTABLE & set(part) or not part.isprintable()
                or part.split(".")[0].rstrip(" ").lower() in WINDOWS_DEVICES):
            return False
    return True


# --- Writing ---------------------------------------------------------------------
def _members(folder: Path, secrets: bool) -> list[str]:
    """The files of folder that belong in a backup, as paths relative to it with "/"."""
    out = [name for name in FILES if (folder / name).is_file()]
    for top in FOLDERS + (SECRET_FOLDERS if secrets else ()):
        base = folder / top
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            rel = path.relative_to(folder).as_posix()
            if not secrets and top == "extensions" and rel.split("/")[1] not in BUILTIN_KEYS:
                continue          # without secrets only reviewed built-in extension folders go in (ADR 0011)
            if (path.is_file() and not path.is_symlink() and not SKIP_PARTS & set(rel.split("/"))
                    and not rel.endswith(SKIP_SUFFIXES)):
                out.append(rel)
    return out


def _snapshot(source: Path, target: Path) -> dict[str, int]:
    """One consistent copy of the database (SQLite backup API) as a single file, and what it holds."""
    src = sqlite3.connect(source, timeout=30)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")       # a file of its own, without -wal and -shm
        counts = {}
        for name, sql in (("spools", "SELECT COUNT(*) FROM spools WHERE archived = 0"),
                          ("jobs", "SELECT COUNT(*) FROM jobs"), ("events", "SELECT COUNT(*) FROM events"),
                          ("queue", "SELECT COUNT(*) FROM queue")):
            try:
                counts[name] = dst.execute(sql).fetchone()[0]
            except sqlite3.Error:                        # a table this database does not have yet
                counts[name] = 0
        return counts
    finally:
        dst.close()
        src.close()


def _ext_name_kept(name: str) -> bool:
    """An ext_ name of a built-in extension: its tables hold no secrets and may travel without secrets."""
    return any(name.startswith(f"ext_{key}_") for key in BUILTIN_KEYS)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _scrub_extension_tables(db_path: Path) -> None:
    """Drops every ext_* table/index of a non-built-in extension from a database copy. A backup without
    secrets must not carry them: a folder/package extension's tables may hold secrets (design rule of
    2026-12-30). VACUUM rewrites the file, so dropped rows do not linger in free pages."""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA secure_delete=ON")
        rows = conn.execute("SELECT type, name FROM sqlite_master").fetchall()
        for kind, name in rows:
            if kind == "table" and name.startswith("ext_") and not _ext_name_kept(name):
                conn.execute(f"DROP TABLE IF EXISTS {_quote(name)}")
        for kind, name in rows:      # indexes on other tables that survived with an ext_ name
            if kind == "index" and name.startswith("ext_") and not _ext_name_kept(name):
                conn.execute(f"DROP INDEX IF EXISTS {_quote(name)}")
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


def _keep_extension_tables(current_db: Path, new_db: Path) -> None:
    """A restore without secrets keeps the system's own ext_* tables of non-built-in extensions: copy them
    from the current database over the restored one (which a scrubbed backup does not carry), like
    SECRET_FOLDERS are kept. Anything the backup itself brought for them is replaced by the local copy."""
    if not Path(current_db).is_file():
        return
    src = sqlite3.connect(current_db)
    conn = sqlite3.connect(new_db)
    try:
        schemas = {row[0]: row[1] for row in src.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND sql IS NOT NULL")
            if row[0].startswith("ext_") and not row[0].startswith("sqlite_") and not _ext_name_kept(row[0])}
        if not schemas:
            return
        for name, sql in schemas.items():
            conn.execute(f"DROP TABLE IF EXISTS {_quote(name)}")
            conn.execute(sql)
            rows = src.execute(f"SELECT * FROM {_quote(name)}")
            columns = len(rows.description)
            marks = ", ".join("?" * columns)
            while chunk := rows.fetchmany(1000):
                conn.executemany(f"INSERT INTO {_quote(name)} VALUES ({marks})", chunk)
        for tbl, name, sql in src.execute(
                "SELECT tbl_name, name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"):
            if tbl in schemas:
                conn.execute(f"DROP INDEX IF EXISTS {_quote(name)}")
                conn.execute(sql)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'").fetchone() \
                and src.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                                "AND name = 'sqlite_sequence'").fetchone():
            for name in schemas:
                conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (name,))
                seq = src.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (name,)).fetchone()
                if seq is not None:
                    conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (name, seq[0]))
        conn.commit()
    except sqlite3.Error as exc:      # fail the restore before anything is swapped, not after it
        raise ValueError(tr("The extension tables of this system could not be kept over the restore.")) from exc
    finally:
        conn.close()
        src.close()


def _summary(folder: Path, config: Any, counts: dict[str, int], members: list[str]) -> dict[str, Any]:
    printers = config.get("printers") if isinstance(config, dict) else None
    return {"printers": len(printers) if isinstance(printers, list) else 0, **counts,
            "images": sum(m.startswith("bilder/") for m in members),
            "music": any(m.startswith("lightshow/") and m != "lightshow/settings.json" for m in members),
            "plugins": len({m.split("/")[1] for m in members if m.startswith("plugins/") and m.count("/") > 1})}


def create(folder: Path, target: Path, *, secrets: bool = True, reason: str = "manual") -> dict[str, Any]:
    """Writes a backup of folder to target and returns its manifest. The file appears complete or not at all, and
    only its owner may read it (with secrets it holds every access code, and the others are nobody's business)."""
    folder, target = Path(folder), Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict[str, Any]] = {}
    config: Any = None
    counts: dict[str, int] = {}
    warnings: list[str] = []
    members, seen = [], set()
    for rel in _members(folder, secrets):        # a backup must restore on every system, not only on this one
        if not portable(rel):
            warnings.append(f"{rel} was left out: its name does not work on every system")
        elif rel.casefold() in seen:
            warnings.append(f"{rel} was left out: another file has the same name apart from upper and lower case")
        else:
            seen.add(rel.casefold())
            members.append(rel)
    partial = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    partial.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="ampi-backup-") as work:
        try:
            fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as fh, zipfile.ZipFile(fh, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                for rel in members:
                    source = folder / rel
                    if rel == DATABASE:
                        source = Path(work) / DATABASE
                        try:
                            counts = _snapshot(folder / DATABASE, source)
                        except sqlite3.OperationalError:
                            raise                        # busy or locked: a copy now would not be consistent
                        except sqlite3.DatabaseError:    # damaged: kept as it is – a restore needs that the most
                            if not secrets:             # fail closed: an unscubbed copy could carry secrets
                                raise ValueError(tr("A backup without secrets was not written: the database "
                                                      "copy could not be made safe.")) from None
                            warnings.append("ampi.db is damaged and was copied as it is")
                            source = folder / DATABASE
                        else:
                            if not secrets:
                                try:
                                    _scrub_extension_tables(source)
                                except sqlite3.Error as exc:
                                    raise ValueError(tr(
                                        "A backup without secrets was not written: the database copy "
                                        "could not be made safe.")) from exc
                    elif rel == CONFIG:
                        raw = (folder / CONFIG).read_bytes()
                        try:
                            config = json.loads(raw.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            config = None
                        if not secrets:
                            if not isinstance(config, dict):     # unreadable: its secrets cannot be taken out
                                warnings.append("config.json is not readable JSON and was left out")
                                continue
                            raw = json.dumps(mask_secrets(config), ensure_ascii=False, indent=2).encode("utf-8")
                        files[rel] = _write(zf, PREFIX + rel, io.BytesIO(raw))   # no second copy on disk
                        continue
                    try:
                        files[rel] = _add(zf, PREFIX + rel, source)
                    except FileNotFoundError:            # an old camera image AMPI removed meanwhile
                        continue
                manifest = {"format": FORMAT, "version": VERSION, "app_version": __version__,
                            "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "secrets": secrets,
                            "reason": reason, "summary": _summary(folder, config, counts, list(files)),
                            "warnings": warnings, "files": files}
                zf.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2))
            os.replace(partial, target)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
    return manifest


def _add(zf: zipfile.ZipFile, name: str, source: Path) -> dict[str, Any]:
    with source.open("rb") as src:
        return _write(zf, name, src)


def _write(zf: zipfile.ZipFile, name: str, src) -> dict[str, Any]:
    info = zipfile.ZipInfo(name, date_time=time.localtime()[:6])       # zip has no dates before 1980
    info.compress_type = zipfile.ZIP_STORED if name.lower().endswith(STORED) else zipfile.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    digest, size = hashlib.sha256(), 0
    with zf.open(info, "w", force_zip64=True) as dst:
        while block := src.read(CHUNK):
            digest.update(block)
            size += len(block)
            dst.write(block)
    return {"size": size, "sha256": digest.hexdigest()}


# --- Reading and checking ------------------------------------------------------------
def _allowed(rel: str, secrets: bool) -> bool:
    """A path a backup may contain: relative, without "..", inside the listed files and folders."""
    parts = rel.split("/")
    if (not rel or len(rel) > 400 or "\\" in rel or ":" in rel or rel.startswith("/")
            or any(p in ("", ".", "..") for p in parts) or not all(ch.isprintable() for ch in rel)):
        return False
    if rel in FILES:
        return True
    if not secrets and rel.startswith("extensions/"):
        return len(parts) > 1 and parts[1] in BUILTIN_KEYS
    tops = FOLDERS + (SECRET_FOLDERS if secrets else ())
    return any(rel.startswith(top + "/") for top in tops)


def _bad(text: str) -> ValueError:
    return ValueError(tr("This is not a usable AMPI backup: {reason}", reason=text))


def _manifest(zf: zipfile.ZipFile) -> dict[str, Any]:
    try:
        manifest = json.loads(zf.read(MANIFEST).decode("utf-8"))
    except KeyError:
        raise _bad(tr("manifest.json is missing.")) from None
    except (UnicodeDecodeError, json.JSONDecodeError, zipfile.BadZipFile):
        raise _bad(tr("manifest.json cannot be read.")) from None
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise _bad(tr("the file was not made by AMPI."))
    version = manifest.get("version")
    if not isinstance(version, int) or version < 1:
        raise _bad(tr("the format version is missing."))
    if version > VERSION:
        raise ValueError(tr("This backup was made by a newer AMPI ({version}). Update AMPI first, then restore it.",
                            version=manifest.get("app_version") or "?"))
    if not isinstance(manifest.get("files"), dict) or not isinstance(manifest.get("secrets"), bool):
        raise _bad(tr("the list of files is missing."))
    return manifest


def inspect(archive: Path) -> dict[str, Any]:
    """Checks a backup completely (every file against its size and SHA-256) without unpacking it and returns its
    manifest; a ValueError carries a text for people."""
    try:
        zf = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError):
        raise _bad(tr("the file is not a zip archive.")) from None
    with zf:
        manifest = _manifest(zf)
        files, secrets = manifest["files"], manifest["secrets"]
        if len(files) > MAX_FILES:
            raise _bad(tr("it holds too many files."))
        # A zip writer on Windows may store member names with "\\" separators; AMPI's manifest always names
        # files with "/", so member names are compared in that form on every system (zipfile only translates
        # them on Windows itself).
        raw = [i for i in zf.infolist() if not i.filename.endswith(('/', '\\'))]
        infos = {i.filename.replace('\\', '/'): i for i in raw}
        if len(infos) != len(raw):
            raise _bad(tr("its contents do not match its list of files."))
        names = set(infos) - {MANIFEST}
        if names != {PREFIX + rel for rel in files}:
            raise _bad(tr("its contents do not match its list of files."))
        total = 0
        for rel, entry in files.items():
            if not _allowed(rel, secrets):
                raise _bad(tr("it contains a file AMPI does not restore: {name}", name=rel))
            entry = entry if isinstance(entry, dict) else {}
            size, digest = entry.get("size"), entry.get("sha256")
            if (not isinstance(size, int) or size < 0 or not isinstance(digest, str)
                    or infos[PREFIX + rel].file_size != size):
                raise _bad(tr("the entry for {name} is broken.", name=rel))
            total += size
        if total > MAX_TOTAL:
            raise _bad(tr("it is too large."))
        for rel, entry in files.items():
            _copy(zf, rel, entry, None)
    return manifest


def _member_name(zf: zipfile.ZipFile, rel: str) -> str:
    """The stored member name of rel, whichever separator the writer of the archive used. The mapping is
    built once per opened archive (a backup may hold tens of thousands of members). A member that is missing
    or collides with another under normalization is refused here as well, so a direct caller of _blocks/_copy
    is safe without a preceding inspect() (inspect() itself checks the same conditions for a whole archive)."""
    names = getattr(zf, '_ampi_member_names', None)
    if names is None:
        names = {}
        for info in zf.infolist():
            key = info.filename.replace('\\', '/')
            if key in names and names[key] != info.filename:
                raise _bad(tr("its contents do not match its list of files."))
            names[key] = info.filename
        try:
            zf._ampi_member_names = names        # type: ignore[attr-defined]
        except AttributeError:
            pass                                 # a ZipFile that takes no attribute: rebuild next time
    try:
        return names[PREFIX + rel]
    except KeyError:
        raise _bad(tr("its contents do not match its list of files.")) from None


def _blocks(zf: zipfile.ZipFile, rel: str):
    """The bytes of one file of the backup; a damaged archive (bad header, bad data, wrong CRC) says so in words."""
    try:
        with zf.open(_member_name(zf, rel)) as src:
            while block := src.read(CHUNK):
                yield block
    except (zipfile.BadZipFile, EOFError, zlib.error, NotImplementedError, RuntimeError):
        raise _bad(tr("{name} is damaged.", name=rel)) from None


def _copy(zf: zipfile.ZipFile, rel: str, entry: dict[str, Any], target: Path | None) -> None:
    """Reads one file of the backup, checks it against its size and SHA-256 and writes it to target (None: only
    checks). A write that fails (a full disk) stays an OSError."""
    digest, size = hashlib.sha256(), 0
    out = None
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                     0o600 if _private(rel) else 0o644)
        out = os.fdopen(fd, "wb")
    try:
        for block in _blocks(zf, rel):
            size += len(block)
            if size > entry["size"]:
                break
            digest.update(block)
            if out is not None:
                out.write(block)
    finally:
        if out is not None:
            out.close()
    if size != entry["size"] or digest.hexdigest() != entry["sha256"]:
        raise _bad(tr("{name} is damaged.", name=rel))


def _private(rel: str) -> bool:
    return rel == CONFIG or rel.startswith("auth/")


def describe(manifest: dict[str, Any]) -> dict[str, Any]:
    """What the web UI and the command show before a restore."""
    newer = _version_key(str(manifest.get("app_version") or "")) > _version_key(__version__)
    return {"created": manifest.get("created"), "app_version": manifest.get("app_version"),
            "secrets": manifest.get("secrets"), "reason": manifest.get("reason"),
            "summary": manifest.get("summary") or {}, "newer": newer,
            "size": sum(e.get("size") for e in manifest["files"].values()
                        if isinstance(e, dict) and isinstance(e.get("size"), int))}


def _version_key(text: str) -> tuple:
    return tuple(int(part) if part.isdigit() else 0 for part in re.split(r"[.\-+]", text)[:3])


# --- Restoring ---------------------------------------------------------------------------
def restore(folder: Path, archive: Path) -> dict[str, Any]:
    """Replaces the data in folder with the backup; AMPI must not run on folder meanwhile. Returns what describe()
    says about the backup and where the state before was saved ("saved")."""
    folder = Path(folder)
    manifest = inspect(archive)
    stage = folder / f".restore-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    new, old = stage / "new", stage / "old"
    keep = False
    skipped, seen = [], set()
    try:
        with zipfile.ZipFile(archive) as zf:
            for rel, entry in manifest["files"].items():
                # an older backup from Linux or macOS may hold a name this system cannot: that file stays out
                if (STRICT_NAMES and not portable(rel)) or (FOLDED_CASE and rel.casefold() in seen):
                    skipped.append(rel)
                    continue
                seen.add(rel.casefold())
                _copy(zf, rel, entry, new / rel)
        if skipped:
            log.warning("These files of the backup cannot be stored on this system and were left out: %s",
                        ", ".join(skipped))
        if (new / DATABASE).is_file():
            _check_database(new / DATABASE)
        if not manifest["secrets"] and (new / CONFIG).is_file():
            _keep_secrets(new / CONFIG, folder / CONFIG)
        if not manifest["secrets"] and (new / DATABASE).is_file():
            _keep_extension_tables(folder / DATABASE, new / DATABASE)
        saved = auto_backup(folder, "restore")
        try:
            items = list(FILES + FOLDERS + (SECRET_FOLDERS if manifest["secrets"] else ()))
            if not manifest["secrets"] and "extensions" in items:
                # a restore without secrets replaces only the built-in extension folders and keeps the
                # folders of folder/package extensions on this system, like SECRET_FOLDERS (ADR 0011)
                at = items.index("extensions")
                items[at:at + 1] = [f"extensions/{key}" for key in BUILTIN_KEYS]
            _swap(folder, new, old, items)
        except HalfRestored as exc:
            keep = True                      # old/ holds what could not go back: it must not be deleted
            raise HalfRestored(tr(
                "Restoring the backup stopped halfway and AMPI could not put everything back. The data as it was "
                "is saved in {saved}; restore that with “ampi restore”. The files that are not back in place are "
                "in {stage}.", saved=saved, stage=stage)) from exc
    finally:
        if not keep:
            shutil.rmtree(stage, ignore_errors=True)
    return {**describe(manifest), "saved": str(saved), "skipped": skipped}


class HalfRestored(OSError):
    """A swap failed and so did moving everything back: the data folder is part old, part new."""


def _tidy(folder: Path) -> None:
    """Removes what an interrupted restore left (AMPI or the computer stopped meanwhile) – unless it stopped while
    swapping: then old/ holds data that is not back in place, and it stays until somebody looks at it."""
    def has_files(path: Path) -> bool:
        return path.is_dir() and any(p.is_file() for p in path.rglob("*"))

    for stage in folder.glob(".restore-*"):
        if not stage.is_dir():
            continue
        if has_files(stage / "old") and has_files(stage / "new"):
            log.error("A restore stopped halfway: the files that are not back in place are in %s, the data as it was "
                      "before is in the newest %s/auto-restore-*.zip.", stage, BACKUP_DIR)
        else:                                # unpacked only, or swapped completely: nothing in it is needed
            shutil.rmtree(stage, ignore_errors=True)


def _check_database(path: Path) -> None:
    try:
        con = sqlite3.connect(path)
        try:
            ok = con.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            con.close()
    except sqlite3.Error:
        ok = False
    if not ok:
        raise _bad(tr("{name} is damaged.", name=DATABASE))


def _keep_secrets(new_config: Path, current_config: Path) -> None:
    """A backup without secrets: the access codes, keys and tokens set now stay."""
    try:
        current = json.loads(current_config.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        current = {}
    data = json.loads(new_config.read_text(encoding="utf-8"))
    write_json(new_config, restore_secrets(data, current), private=True)


def _swap(folder: Path, new: Path, old: Path, items: list[str]) -> None:
    """Puts each item of new in place of the one in folder (the current one goes to old). An item the backup does
    not have is removed – except the configuration, which a backup lacks only when it could not read it. A failure
    moves everything back."""
    done: list[tuple[Path, Path]] = []

    def move(src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(src, dst)
        done.append((src, dst))

    try:
        for rel in items:
            fresh = new / rel
            if rel == CONFIG and not fresh.exists():
                continue
            # a -wal file left next to the old database would be read into the new one
            for name in [rel, *((DATABASE + "-wal", DATABASE + "-shm") if rel == DATABASE else ())]:
                if (folder / name).exists():
                    move(folder / name, old / name)
            if fresh.exists():
                move(fresh, folder / rel)
    except OSError as exc:
        stuck = False
        for src, dst in reversed(done):
            try:
                os.replace(dst, src)
            except OSError:
                log.exception("Could not move %s back to %s", dst, src)
                stuck = True
        if stuck:
            raise HalfRestored(str(exc)) from exc
        raise


# --- Automatic backups --------------------------------------------------------------------
def _free(path: Path) -> Path:
    number = 1
    candidate = path
    while candidate.exists():
        number += 1
        candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
    return candidate


def auto_backup(folder: Path, reason: str) -> Path:
    """A complete backup in backups/ before an update, a restore or a setting the assistant changed (see fixes.py);
    only the newest KEEP_AUTO of the first two and the newest KEEP_SETTING of the last are kept."""
    if reason not in REASONS:
        raise ValueError(reason)
    folder = Path(folder)
    target = _free(folder / BACKUP_DIR / f"auto-{reason}-{time.strftime('%Y%m%d-%H%M%S')}.zip")
    create(folder, target, secrets=True, reason=reason)
    prune(folder)
    return target


def prune(folder: Path) -> None:
    """Removes automatic backups beyond KEEP_AUTO (before an update or a restore) and KEEP_SETTING (before a setting
    change), and leftovers of interrupted downloads and uploads. Setting changes are counted apart, so a few of them
    never push out the backup made before an update."""
    base = Path(folder) / BACKUP_DIR
    if not base.is_dir():
        return
    autos = sorted((p for p in base.iterdir() if AUTO_NAME.fullmatch(p.name)),
                   key=lambda p: (p.stat().st_mtime, p.name))
    settings = [p for p in autos if p.name.startswith("auto-setting-")]
    others = [p for p in autos if not p.name.startswith("auto-setting-")]
    for path in others[:-KEEP_AUTO] + settings[:-KEEP_SETTING]:
        path.unlink(missing_ok=True)
    for path in base.iterdir():
        if path.name.startswith(".") and path.suffix in (".zip", ".tmp") and time.time() - path.stat().st_mtime > 3600:
            path.unlink(missing_ok=True)


def list_auto(folder: Path) -> list[dict[str, Any]]:
    """The automatic backups, newest first, as describe() tells them (read from their manifest, not checked)."""
    base = Path(folder) / BACKUP_DIR
    out = []
    for path in base.iterdir() if base.is_dir() else ():
        if not AUTO_NAME.fullmatch(path.name):
            continue
        try:
            with zipfile.ZipFile(path) as zf:
                info = describe(_manifest(zf))
        except (ValueError, OSError, zipfile.BadZipFile):
            continue
        stat = path.stat()
        out.append((stat.st_mtime, {**info, "name": path.name, "file_size": stat.st_size}))
    out.sort(key=lambda pair: (pair[1].get("created") or "", pair[0]), reverse=True)    # two in one second
    return [item for _mtime, item in out]


def auto_path(folder: Path, name: str) -> Path:
    """The automatic backup of that name; anything else is refused. The path is the one found in the folder, never
    one built from the name."""
    if AUTO_NAME.fullmatch(name or ""):
        for path in (Path(folder) / BACKUP_DIR).glob("auto-*.zip"):
            if path.name == name and path.is_file():
                return path
    raise ValueError(tr("There is no such automatic backup."))


# --- Restoring at the next start -----------------------------------------------------------
def stage(folder: Path, archive: Path, *, move: bool) -> Path:
    """Leaves a checked backup for the next start of AMPI, which restores it before it opens any file."""
    target = Path(folder) / PENDING
    partial = target.with_name(PENDING + ".tmp")
    if move:
        os.replace(archive, partial)
    else:
        shutil.copyfile(archive, partial)
    os.utime(partial)                    # the age decides whether the next start still restores it
    os.replace(partial, target)
    return target


def apply_pending(folder: Path) -> dict[str, Any] | None:
    """Called at start before anything opens the data: restores a backup the web UI left. One that waited too
    long (AMPI did not start again soon) or failed is moved to backups/ instead, so it never runs by surprise."""
    folder = Path(folder)
    _tidy(folder)
    pending = folder / PENDING
    if not pending.is_file():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if time.time() - pending.stat().st_mtime > PENDING_MAX_AGE:
        aside = _free(folder / BACKUP_DIR / f"restore-not-done-{stamp}.zip")
        aside.parent.mkdir(parents=True, exist_ok=True)
        os.replace(pending, aside)
        log.warning("A restore was waiting from an earlier start and was not done; the backup is in %s", aside)
        return None
    try:
        return restore(folder, pending)
    except BaseException as exc:             # Ctrl+C as well: the backup is set aside, never left to run by surprise
        aside = _free(folder / BACKUP_DIR / f"restore-failed-{stamp}.zip")
        aside.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(pending, aside)
        except OSError:
            pending.unlink(missing_ok=True)
        if isinstance(exc, HalfRestored):
            log.error("%s The backup that was being restored is in %s", exc, aside)
        elif isinstance(exc, Exception):     # failing before the swap, or a swap that was undone, changes nothing
            log.exception("Restoring the backup failed; the data was not changed. The backup is in %s", aside)
        else:
            log.warning("The restore was interrupted; the backup is in %s", aside)
            raise
        return None
    finally:
        pending.unlink(missing_ok=True)


def take_folder(folder: Path, lock: "DataLock", wait: float = 5) -> dict[str, Any] | None:
    """What the server does first: take the data folder, then do a restore the web UI left. Not while another AMPI
    has the folder – the AMPI before a restart may still be on its way out, so it waits a little for that."""
    if lock.acquire(wait) is False:
        log.warning("Another AMPI seems to be running with the data folder %s; a restore waiting there is not done.",
                    folder)
        return None
    return apply_pending(folder)


# --- Who uses the folder -----------------------------------------------------------------
class DataLock:
    """The server holds this lock on its data folder while it runs, so `ampi restore` can tell. A lock of the
    operating system, not a file that says "running": it goes away with the process, also after a crash."""

    def __init__(self, folder: Path):
        self.path = Path(folder) / LOCK
        self._fh = None

    def acquire(self, wait: float = 0) -> bool | None:
        """True: this process has the folder. False: another one has it (after trying for wait seconds). None: the
        file system cannot tell."""
        deadline = time.monotonic() + wait
        while (held := self._try()) is False and time.monotonic() < deadline:
            time.sleep(0.25)
        return held

    def _try(self) -> bool | None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(self.path, "a+b")
        except OSError as exc:               # a folder AMPI cannot write to fails later, with a clearer message
            log.debug("No lock file in %s: %s", self.path.parent, exc)
            return None
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            fh.close()
            held = (errno.EACCES, errno.EAGAIN, getattr(errno, "EDEADLOCK", errno.EDEADLK), errno.EDEADLK)
            return False if isinstance(exc, BlockingIOError) or exc.errno in held else None
        self._fh = fh
        return True

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        fh.close()
