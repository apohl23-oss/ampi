"""Updates: AMPI asks GitHub several times a day whether there is something newer than what runs here, shows what
changed and installs it with one click – never while a printer prints or preheats.

How "newer" is decided and how an update is installed depends on how AMPI was installed. That is detected, not
configured:

- git        a git checkout: the commits on main since HEAD. Installed with `git pull --ff-only`, and only on a
             clean working tree on main – a development tree is never touched.
- source     a source folder without git, e.g. unpacked with `git archive`: the commits on main since the commit in
             _build.py. Installed by unpacking that commit's GitHub archive over the folder (data stays); the files
             git removed since the installed commit are removed too, as GitHub's comparison names them.
- pip        a package in site-packages: the commits on main since the installed commit (PEP 610 or _build.py).
             Installed with pip from that commit's archive.
- installer  a PyInstaller bundle: only releases are built for it. Windows: the release's setup, checked against
             the release's SHA256SUMS, installed silently, then AMPI starts again. Linux and macOS: the release link.
- docker     only releases; a container cannot replace itself, so AMPI shows the command that pulls the new image.

Only the project's own repository is asked. Nothing about this installation is sent beyond what any web request
carries (address, user agent with the AMPI version).
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import importlib.metadata
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import aiohttp

from . import __version__, _build, backup
from .i18n import tr
from .model import ACTIVE
from .proc import no_window

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger(__name__)

REPO = "apohl23-oss/ampi"
API = f"https://api.github.com/repos/{REPO}"
ARCHIVE = f"https://github.com/{REPO}/archive/{{sha}}.tar.gz"
BRANCH = "main"
ROOT = Path(__file__).resolve().parents[1]          # the folder that holds the ampi package
DEFAULT_INTERVAL_H = 6
FIRST_CHECK_S = 60                                   # the first check runs a minute after the start
MAX_DOWNLOAD = 200 * 1024 * 1024
SHA = re.compile(r"[0-9a-f]{40}")
KEEP = {"data", ".venv", "venv", ".git", "dist", "build", ".private-words"}   # left alone when unpacking a source
SETUP = re.compile(r"AMPI-Setup-[\w.\-]+\.exe")
COMMIT_KINDS = ("git", "source", "pip")
# Every file git removed from the project before 0.15.1. The updater of a source folder only copied over until then,
# so a folder kept up to date that way may still hold them; none of them is part of this version (tests check that).
LEFTOVERS = ("ampi/hub.py", "ampi/web/app.js", "docs/images/overview.jpg", "docs/images/video-de.jpg",
             "docs/images/video-en.jpg", "docs/images/video-install-de.jpg", "docs/images/video-install-en.jpg",
             "website/assets/video-de.jpg", "website/assets/video-en.jpg", "website/assets/video-install-de.jpg",
             "website/assets/video-install-en.jpg")


class UpdateError(ValueError):
    """An update that cannot be checked or installed; the text is shown to the user."""


# --- What is installed -------------------------------------------------------
def install_kind(root: Path = ROOT) -> str:
    if getattr(sys, "frozen", False):
        return "installer"
    if os.environ.get("AMPI_DOCKER") or Path("/.dockerenv").exists():
        return "docker"
    if (root / ".git").exists():
        return "git"
    if (root / "pyproject.toml").is_file() and (root / "ampi").is_dir():
        return "source"
    return "pip"


def run(args: list[str], cwd: Path | None = None, timeout: float = 120) -> str:
    """Runs a command; its output, or an UpdateError with the end of its error output."""
    try:
        done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, **no_window())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateError(tr("{command} could not run: {error}", command=args[0], error=exc)) from exc
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip().splitlines()[-3:]
        raise UpdateError(tr("{command} failed: {error}", command=" ".join(args[:3]), error=" ".join(detail)))
    return done.stdout.strip()


@functools.lru_cache(maxsize=8)
def _git_head(root: Path) -> str:
    """HEAD of a git checkout; asked once per process (an update restarts AMPI anyway)."""
    try:
        commit = run(["git", "rev-parse", "HEAD"], cwd=root, timeout=10)
    except UpdateError:
        return ""
    return commit if SHA.fullmatch(commit) else ""


def installed_commit(kind: str, root: Path = ROOT) -> str:
    """The commit this copy was built from, or "" if it cannot be told (then only releases are compared)."""
    if kind == "git":
        return _git_head(root)
    if SHA.fullmatch(_build.COMMIT):
        return _build.COMMIT
    if kind == "pip":
        try:
            origin = json.loads(importlib.metadata.distribution("ampi").read_text("direct_url.json") or "{}")
            commit = (origin.get("vcs_info") or {}).get("commit_id", "")
            return commit if SHA.fullmatch(commit) else ""
        except (importlib.metadata.PackageNotFoundError, ValueError):
            return ""
    return ""


def version_key(text: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", text or "")[:3]) or (0,)


# --- Unpacking and checking downloads ------------------------------------------
def safe_extract(archive: Path, target: Path) -> Path:
    """Unpacks a GitHub source archive and returns its top folder; refuses links and paths that leave the target."""
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        for member in members:
            path = Path(member.name)
            if path.is_absolute() or ".." in path.parts or member.issym() or member.islnk() or member.isdev():
                raise UpdateError(tr("The download contains an unsafe entry: {name}", name=member.name))
        tops = {Path(m.name).parts[0] for m in members if m.name}
        if len(tops) != 1:
            raise UpdateError(tr("The download does not look like an AMPI source archive."))
        if hasattr(tarfile, "data_filter"):           # Python's own safety filter, where available (3.11.4+)
            tar.extractall(target, filter="data")
        else:
            tar.extractall(target)
    top = target / tops.pop()
    if not (top / "ampi" / "__init__.py").is_file():
        raise UpdateError(tr("The download does not look like an AMPI source archive."))
    return top


def copy_over(source: Path, root: Path) -> None:
    """Copies the unpacked source over the installed folder; data, virtual environments and git stay as they are."""
    for item in source.iterdir():
        if item.name in KEEP:
            continue
        dest = root / item.name
        if item.is_dir():
            shutil.copytree(item, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(item, dest)


KEEP_FOLDED = frozenset(name.casefold() for name in KEEP)  # Windows and macOS do not tell "Data" from "data"
# A part of a path no file of the project has and Windows would read otherwise: a drive ("C:"), a stream ("a:b"),
# characters Windows does not allow, control characters, or a dot or space at its end (Windows drops those)
UNSAFE_PART = re.compile(r'[\x00-\x1f<>:"|?*\\]|[. ]$')


def _safe_relative(name: object) -> PurePosixPath | None:
    """A relative path as GitHub writes it ("/" between the parts), or None when it could reach anything else."""
    if not isinstance(name, str):
        return None
    rel = PurePosixPath(name)
    if rel.is_absolute() or not rel.parts or rel.parts[0].casefold() in KEEP_FOLDED:
        return None
    if any(part == ".." or UNSAFE_PART.search(part) for part in rel.parts):
        return None
    return rel


def remove_gone(root: Path, paths: Iterable[object], source: Path | None = None) -> list[str]:
    """Removes files the project no longer has, so a module that became a package or a script that was split does
    not stay behind: copying over adds and replaces, it never removes. `paths` are relative, with "/" as GitHub
    writes them. Left alone: a path the new source still has, one into a folder in KEEP (in any case), one with a
    part Windows would read otherwise, links, folders, and a file whose real place is not its path (a link or
    junction on the way, into data or out of the folder). After a file its compiled copies go, then each folder
    left empty. Nothing here stops an update or a start: a file that cannot be removed is logged and stays.
    Returns the paths removed."""
    base, gone = root.resolve(), []
    for name in paths:
        rel = _safe_relative(name)
        if rel is None:
            continue
        path = base.joinpath(*rel.parts)
        try:
            if source is not None and source.joinpath(*rel.parts).exists():
                continue
            if path.is_symlink() or not path.is_file() or path.resolve(strict=True) != path:
                continue
            path.unlink()
        except (OSError, ValueError, RuntimeError) as exc:
            log.warning("Could not remove %s, which this version no longer has: %s", rel, exc)
            continue
        gone.append(str(rel))
        _tidy_after(path, base, module=rel.suffix == ".py")
    if gone:
        log.info("Removed %d file(s) this version no longer has: %s", len(gone), ", ".join(gone))
    return gone


def _tidy_after(path: Path, base: Path, module: bool) -> None:
    """After a removed file: a module's compiled copies in __pycache__, then each folder left empty, up to the root
    (which stays)."""
    try:
        cache = path.parent / "__pycache__"
        if module and cache.is_dir() and not cache.is_symlink():
            for item in cache.iterdir():
                if item.name.startswith(path.stem + ".") and item.suffix == ".pyc" and not item.is_symlink() \
                        and item.is_file():
                    item.unlink()
            if not any(cache.iterdir()):
                cache.rmdir()
        folder = path.parent
        while folder != base and folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent
    except (OSError, ValueError, RuntimeError) as exc:
        log.info("Tidying up after removing %s stopped: %s", path.name, exc)


def removed_in(files: list) -> list[str]:
    """The paths a GitHub comparison removed or renamed away (its "files": status, filename, previous_filename)."""
    out = []
    for item in files or []:
        if not isinstance(item, dict):
            continue
        name = item.get("filename") if item.get("status") == "removed" else \
            item.get("previous_filename") if item.get("status") == "renamed" else None
        if isinstance(name, str) and name and name not in out:
            out.append(name)
    return out


def checksum_of(sums: str, name: str) -> str:
    """The SHA-256 for a file name from a SHA256SUMS text ("<hash>  <name>" per line)."""
    for line in sums.splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and parts[1].lstrip("*") == name and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            return parts[0]
    return ""


def windows_script(setup: Path, executable: str, args: list[str]) -> str:
    """Batch file that waits until AMPI has exited, installs silently and starts AMPI again the same way."""
    quoted = " ".join(f'"{a}"' if " " in a else a for a in args)
    return ("@echo off\r\n"
            "timeout /t 3 /nobreak >nul\r\n"
            f'"{setup}" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS\r\n'
            f'start "" "{executable}" {quoted}\r\n')


# --- The updater ---------------------------------------------------------------
class Updater:
    def __init__(self, hub: "Hub", root: Path = ROOT):
        self.hub = hub
        self.root = root
        self.kind = install_kind(root)
        self.commit = installed_commit(self.kind, root)
        if self.kind == "source":     # at every start; finds what an updater before 0.15.1 left, afterwards nothing
            remove_gone(root, LEFTOVERS)
        self.status = self._base()
        self._next = time.time() + FIRST_CHECK_S
        self._lock = asyncio.Lock()
        self.api = API                      # tests point these at a fake server
        self.archive = ARCHIVE

    @property
    def cfg(self) -> dict:
        return self.hub.config.get("updates") or {}

    @property
    def channel(self) -> str:
        """Commits for installations made from the source, releases for installers and containers."""
        return "commits" if self.kind in COMMIT_KINDS and self.commit else "releases"

    def _base(self) -> dict:
        commit_date = _build.COMMIT_DATE if not _build.COMMIT_DATE.startswith("$") else ""
        return {"kind": self.kind, "version": __version__, "commit": self.commit, "commit_date": commit_date,
                "channel": self.channel, "available": False, "can_apply": False, "manual": "", "checked": None,
                "error": "", "ahead_by": 0, "changes": [], "target": "", "release": None, "compare_url": "",
                "removed": [], "enabled": bool(self.cfg.get("check", True))}

    def due(self, now: float) -> bool:
        return bool(self.cfg.get("check", True)) and now >= self._next and not self._lock.locked()

    async def check(self) -> dict:
        """Asks GitHub; returns the status that the web UI shows."""
        async with self._lock:
            interval = max(1.0, float(self.cfg.get("interval_h") or DEFAULT_INTERVAL_H))
            self._next = time.time() + interval * 3600
            before = (self.status.get("available"), self.status.get("target"))
            status = self._base()
            try:
                headers = {"Accept": "application/vnd.github+json", "User-Agent": f"AMPI/{__version__}"}
                async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=30)) as s:
                    status["release"] = await self._latest_release(s)
                    if self.channel == "commits":
                        status.update(await self._compare(s))
                    elif status["release"] and version_key(status["release"]["version"]) > version_key(__version__):
                        status.update(available=True, target=status["release"]["tag"])
            except (aiohttp.ClientError, asyncio.TimeoutError, UpdateError, ValueError) as exc:
                status["error"] = tr("GitHub could not be reached: {error}", error=exc) \
                    if not isinstance(exc, UpdateError) else str(exc)
                log.info("Update check failed: %s", exc)
            status["checked"] = time.time()
            status.update(self._how(status))
            self.status = status
            if (status["available"], status["target"]) != before:
                await self.hub.broadcast({"type": "update", "update": status})
            return status

    async def _get(self, session: aiohttp.ClientSession, path: str):
        async with session.get(self.api + path) as resp:
            if resp.status == 404:
                return None
            if resp.status == 403:
                raise UpdateError(tr("GitHub is limiting requests right now; AMPI tries again later."))
            resp.raise_for_status()
            return await resp.json()

    async def _latest_release(self, session: aiohttp.ClientSession) -> dict | None:
        data = await self._get(session, "/releases/latest")
        if not data:
            return None
        return {"tag": data.get("tag_name", ""), "version": str(data.get("tag_name", "")).lstrip("v"),
                "name": data.get("name") or data.get("tag_name", ""), "url": data.get("html_url", ""),
                "published": data.get("published_at", ""),
                "assets": [{"name": a.get("name", ""), "url": a.get("browser_download_url", ""),
                            "size": a.get("size")} for a in data.get("assets") or []]}

    async def _compare(self, session: aiohttp.ClientSession) -> dict:
        data = await self._get(session, f"/compare/{self.commit}...{BRANCH}")
        if data is None:                    # a commit GitHub does not know: a local development state
            return {"error": tr("This version is not on GitHub (a local development state), so there is nothing "
                                "to compare.")}
        state, ahead = data.get("status"), int(data.get("ahead_by") or 0)
        commits = data.get("commits") or []
        changes = [{"sha": c.get("sha", "")[:7], "title": ((c.get("commit") or {}).get("message") or "").split("\n")[0],
                    "date": ((c.get("commit") or {}).get("committer") or {}).get("date", "")}
                   for c in reversed(commits[-20:])]
        # The files git removed on the way, for a source folder to remove too. GitHub lists at most 300 files: past
        # that some removed files may be missing, and only those stay behind (what is listed is still right).
        out = {"ahead_by": ahead, "changes": changes, "compare_url": data.get("html_url", ""),
               "removed": removed_in(data.get("files") or [])}
        if state == "ahead" and ahead and commits:
            out.update(available=True, target=commits[-1].get("sha", ""))
        elif state == "diverged":
            out["error"] = tr("This installation has changes that are not on GitHub; AMPI does not update it.")
        return out

    def _how(self, status: dict) -> dict:
        """Whether the button can install the update here, otherwise what to do by hand."""
        if not status["available"]:
            return {"can_apply": False, "manual": ""}
        if self.kind in COMMIT_KINDS:
            return {"can_apply": True, "manual": ""}
        release = status.get("release") or {}
        if self.kind == "installer" and sys.platform == "win32":
            names = {a["name"] for a in release.get("assets", [])}
            if "SHA256SUMS" in names and any(SETUP.fullmatch(n) for n in names):
                return {"can_apply": True, "manual": ""}
        if self.kind == "docker":
            return {"can_apply": False, "manual": tr("Pull the new image and start the container again, e.g. "
                                                     "docker compose pull && docker compose up -d")}
        return {"can_apply": False, "manual": tr("Download and install it from {url}", url=release.get("url", ""))}

    # --- Installing ----------------------------------------------------------
    async def apply(self) -> str:
        status = self.status
        if not status.get("available") or not status.get("can_apply"):
            raise UpdateError(status.get("manual") or tr("There is no update to install."))
        busy = [s.name for s in self.hub.states.values() if s.status in ACTIVE]
        if busy:
            raise UpdateError(tr("Not while {names} is printing. Update after the print.", names=", ".join(busy)))
        if self.hub.preheater.active:
            raise UpdateError(tr("Not while a printer is preheating."))
        async with self._lock:
            # The data as it was, so a release that handles it wrongly costs nothing (backup.py). No backup, no update.
            try:
                saved = await asyncio.to_thread(backup.auto_backup, self.hub.data_dir, "update")
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise UpdateError(tr("AMPI could not save a backup of its data first, so it did not install the "
                                     "update: {error}", error=exc)) from exc
            log.info("Saved a backup before the update: %s", saved)
            if self.kind == "git":
                await asyncio.to_thread(self._apply_git)
            elif self.kind == "source":
                await self._apply_source(status["target"], status.get("removed") or [])
            elif self.kind == "pip":
                await asyncio.to_thread(self._apply_pip, status["target"])
            else:
                await self._apply_windows(status["release"])
                self.restart_soon(exit_only=True)
                return tr("The installer runs now; AMPI starts again in about a minute.")
        self.restart_soon()
        return tr("Update installed. AMPI starts again; the page reloads by itself.")

    def _apply_git(self) -> None:
        branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=self.root, timeout=10)
        if branch != BRANCH:
            raise UpdateError(tr("The git checkout is on branch {branch}, not on {main}; AMPI leaves it as it is.",
                                 branch=branch, main=BRANCH))
        if run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=self.root, timeout=10):
            raise UpdateError(tr("The git checkout has local changes; AMPI leaves it as it is."))
        before = run(["git", "rev-parse", "HEAD"], cwd=self.root, timeout=10)
        run(["git", "pull", "--ff-only", "origin", BRANCH], cwd=self.root, timeout=180)
        if run(["git", "diff", "--name-only", before, "HEAD", "--", "pyproject.toml"], cwd=self.root, timeout=10):
            self._pip_editable()

    def _apply_pip(self, sha: str) -> None:
        """An installed package (pip, pipx as in the Raspberry Pi guide): pip installs the source archive of the
        commit into the same environment. GitHub stamps _build.py in that archive, so the next check knows it.

        pip leaves a remote archive alone when its version is installed already, and a commit between two releases
        keeps the version: so AMPI asks a fresh interpreter which commit is installed now and, while it is still the
        old one, reinstalls AMPI itself (the first step already brought the dependencies up to date)."""
        url = self.archive.format(sha=sha)
        run([sys.executable, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check", url],
            None, 600)                                  # a Raspberry Pi 3B needs a few minutes
        if self._pip_commit() == sha:
            return
        run([sys.executable, "-m", "pip", "install", "--force-reinstall", "--no-deps", "--disable-pip-version-check",
             url], None, 600)
        if self._pip_commit() != sha:
            raise UpdateError(tr("pip finished, but commit {sha} is not installed; AMPI keeps running the version it "
                                 "has.", sha=sha[:7]))

    @staticmethod
    def _pip_commit() -> str:
        """The commit of the installed package, asked of a fresh interpreter: this one still runs the old code. -P
        keeps a folder named ampi in the working directory out of the import."""
        try:
            return run([sys.executable, "-P", "-c", "from ampi import _build; print(_build.COMMIT)"], None, 60)
        except UpdateError:
            return ""

    async def _download(self, url: str, path: Path) -> None:
        async with aiohttp.ClientSession(headers={"User-Agent": f"AMPI/{__version__}"},
                                         timeout=aiohttp.ClientTimeout(total=600)) as session:
            async with session.get(url) as resp:
                resp.raise_for_status()
                size = 0
                with path.open("wb") as fh:
                    async for chunk in resp.content.iter_chunked(1 << 16):
                        size += len(chunk)
                        if size > MAX_DOWNLOAD:
                            raise UpdateError(tr("The download is larger than expected; AMPI stops."))
                        fh.write(chunk)

    async def _apply_source(self, sha: str, removed: Iterable[str] = ()) -> None:
        if not SHA.fullmatch(sha or ""):
            raise UpdateError(tr("There is no update to install."))
        with tempfile.TemporaryDirectory(prefix="ampi-update-") as tmp:
            archive = Path(tmp) / "source.tar.gz"
            await self._download(self.archive.format(sha=sha), archive)
            before = self._dependencies()

            def install() -> None:
                top = safe_extract(archive, Path(tmp) / "unpacked")
                # first remove, then copy: a package that becomes a module again (hub/ -> hub.py) would otherwise
                # be copied into the old folder
                remove_gone(self.root, removed, source=top)
                copy_over(top, self.root)
                if self._dependencies() != before:
                    self._pip_editable()
            await asyncio.to_thread(install)

    def _dependencies(self) -> bytes:
        """pyproject.toml with line endings unified: a Windows copy (CRLF) of an unchanged file is not "new"."""
        path = self.root / "pyproject.toml"
        return path.read_bytes().replace(b"\r\n", b"\n") if path.is_file() else b""

    def _pip_editable(self) -> None:
        """New dependencies: installs the folder again (editable, as the installation was made)."""
        run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-e", str(self.root)],
            timeout=600)

    async def _apply_windows(self, release: dict) -> None:
        assets = {a["name"]: a["url"] for a in (release or {}).get("assets", [])}
        name = next((n for n in assets if SETUP.fullmatch(n)), "")
        if not name or "SHA256SUMS" not in assets:
            raise UpdateError(tr("The release has no Windows installer with a checksum."))
        folder = Path(tempfile.gettempdir()) / "ampi-update"
        folder.mkdir(exist_ok=True)
        sums_path, setup = folder / "SHA256SUMS", folder / name
        await self._download(assets["SHA256SUMS"], sums_path)
        await self._download(assets[name], setup)
        expected = checksum_of(sums_path.read_text(encoding="utf-8", errors="replace"), name)
        actual = hashlib.sha256(setup.read_bytes()).hexdigest()
        if not expected or actual != expected:
            setup.unlink(missing_ok=True)
            raise UpdateError(tr("The installer does not match its checksum; it was deleted and not run."))
        script = folder / "update.cmd"
        script.write_text(windows_script(setup, sys.executable, sys.argv[1:]), encoding="utf-8")
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(["cmd", "/c", str(script)], creationflags=flags, close_fds=True)

    # --- Starting again ----------------------------------------------------------
    def restart_soon(self, delay: float = 1.5, exit_only: bool = False) -> None:
        """After the answer has gone out: stop the printers' connections, then start this process again (or only
        exit, when the Windows installer starts AMPI afterwards)."""
        loop = asyncio.get_running_loop()
        loop.call_later(delay, lambda: loop.create_task(self._restart(exit_only)))

    async def _restart(self, exit_only: bool) -> None:
        try:
            await self.hub.stop()
        except Exception as exc:
            log.warning("Stopping before the restart failed: %s", exc)
        logging.shutdown()
        if exit_only:
            os._exit(0)
            return
        # the installed app is its own program: "ampi.exe -m ampi" would be an unknown option there
        args = [sys.executable, *sys.argv[1:]] if getattr(sys, "frozen", False) else \
            [sys.executable, "-m", "ampi", *sys.argv[1:]]
        if os.name == "nt":                  # execv is unreliable with spaces on Windows: a helper waits for the port
            script = Path(tempfile.gettempdir()) / "ampi-restart.cmd"
            quoted = " ".join(f'"{a}"' for a in args)
            script.write_text(f"@echo off\r\ntimeout /t 2 /nobreak >nul\r\nstart \"\" {quoted}\r\n", encoding="utf-8")
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(["cmd", "/c", str(script)], creationflags=flags, close_fds=True)
            os._exit(0)
            return
        os.execv(sys.executable, args)       # same process id: systemd and launchd keep watching it
