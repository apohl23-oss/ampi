"""Update check and update (updater.py): what is installed, what GitHub says, and installing safely."""

import asyncio
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ampi import _build
from ampi import updater as up
from ampi.hub import Hub
from ampi.web import create_app
from tests.test_server import add_fake_printer

OLD, NEW1, NEW2 = "a" * 40, "b" * 40, "c" * 40
HAS_GIT = shutil.which("git") is not None


def source_folder(root: Path, version: str = "old") -> Path:
    (root / "ampi").mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text('[project]\nname = "ampi"\n', encoding="utf-8")
    (root / "ampi" / "__init__.py").write_text(f'VERSION = "{version}"\n', encoding="utf-8")
    return root


def fake_github(compare: dict | None = None, release: dict | None = None, archive: bytes = b"",
                files: dict | None = None) -> web.Application:
    app = web.Application()

    async def latest(request):
        return web.json_response(release) if release else web.json_response({"message": "Not Found"}, status=404)

    async def compare_view(request):
        return web.json_response(compare) if compare else web.json_response({"message": "Not Found"}, status=404)

    async def archive_view(request):
        return web.Response(body=archive, content_type="application/gzip")

    async def file_view(request):
        return web.Response(body=(files or {})[request.match_info["name"]])
    app.router.add_get("/releases/latest", latest)
    app.router.add_get("/compare/{spec}", compare_view)
    app.router.add_get("/archive/{sha}.tar.gz", archive_view)
    app.router.add_get("/files/{name}", file_view)
    return app


def commit(sha: str, title: str) -> dict:
    return {"sha": sha, "commit": {"message": f"{title}\n\nbody", "committer": {"date": "2026-12-13T10:00:00Z"}}}


async def checked(hub: Hub, root: Path, app: web.Application) -> tuple[up.Updater, dict, list]:
    server = TestServer(app)
    await server.start_server()
    sent = []

    async def broadcast(message):
        sent.append(message)
    hub.broadcast = broadcast
    updater = up.Updater(hub, root)
    updater.api = str(server.make_url("")).rstrip("/")
    try:
        return updater, await updater.check(), sent
    finally:
        await server.close()


# --- What is installed ---------------------------------------------------------
def test_install_kind(tmp_path, monkeypatch):
    monkeypatch.delenv("AMPI_DOCKER", raising=False)
    monkeypatch.setattr(up.Path, "exists", lambda self: self.name == ".git" and (self.parent / "git-here").exists()
                        if self.name in (".git", ".dockerenv") else Path.is_file(self) or Path.is_dir(self))
    assert up.install_kind(source_folder(tmp_path / "src")) == "source"
    (tmp_path / "plain").mkdir()
    assert up.install_kind(tmp_path / "plain") == "pip"
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "git-here").touch()
    assert up.install_kind(tmp_path / "repo") == "git"
    monkeypatch.setenv("AMPI_DOCKER", "1")
    assert up.install_kind(tmp_path / "repo") == "docker"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert up.install_kind(tmp_path / "repo") == "installer"


def test_installed_commit_from_build_stamp(tmp_path, monkeypatch):
    monkeypatch.setattr(_build, "COMMIT", OLD)
    assert up.installed_commit("source", tmp_path) == OLD
    monkeypatch.setattr(_build, "COMMIT", "$Format:%H$")              # a plain checkout leaves the placeholder
    assert up.installed_commit("source", tmp_path) == ""


# --- What GitHub says ------------------------------------------------------------
def test_new_commits_on_main_are_offered(tmp_path, monkeypatch):
    monkeypatch.setattr(_build, "COMMIT", OLD)
    monkeypatch.delenv("AMPI_DOCKER", raising=False)
    compare = {"status": "ahead", "ahead_by": 2, "html_url": "https://example.invalid/compare",
               "commits": [commit(NEW1, "fix: one"), commit(NEW2, "feat: two")]}

    async def scenario():
        hub = Hub(tmp_path / "data")
        server = TestServer(fake_github(compare))
        await server.start_server()
        sent = []

        async def broadcast(message):
            sent.append(message)
        hub.broadcast = broadcast
        try:
            updater = up.Updater(hub, source_folder(tmp_path / "src"))
            updater.api = str(server.make_url("")).rstrip("/")
            status = await updater.check()
            assert updater.kind == "source" and status["channel"] == "commits"
            assert status["available"] and status["can_apply"] and status["target"] == NEW2
            assert [c["title"] for c in status["changes"]] == ["feat: two", "fix: one"]   # newest first
            assert len(sent) == 1 and sent[0]["type"] == "update"                         # the browsers learn it
            again = await updater.check()
            assert again["available"] and len(sent) == 1                                  # no news, no message
        finally:
            await server.close()
    asyncio.run(scenario())


def test_up_to_date_and_unknown_development_state(tmp_path, monkeypatch):
    monkeypatch.setattr(_build, "COMMIT", OLD)
    monkeypatch.delenv("AMPI_DOCKER", raising=False)

    async def scenario():
        hub = Hub(tmp_path / "data")
        root = source_folder(tmp_path / "src")
        _, same, _ = await checked(hub, root, fake_github({"status": "identical", "ahead_by": 0, "commits": []}))
        assert not same["available"] and not same["error"] and same["checked"]
        _, local, _ = await checked(hub, root, fake_github(None))                      # GitHub does not know OLD
        assert not local["available"] and "nicht auf GitHub" in local["error"]
    asyncio.run(scenario())


def test_installers_and_docker_follow_releases(tmp_path, monkeypatch):
    monkeypatch.setattr(_build, "COMMIT", OLD)
    release = {"tag_name": "v9.0.0", "name": "AMPI 9", "html_url": "https://example.invalid/r",
               "assets": [{"name": "AMPI-Setup-9.0.0.exe", "browser_download_url": "x"},
                          {"name": "SHA256SUMS", "browser_download_url": "y"}]}

    async def scenario():
        hub = Hub(tmp_path / "data")
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        _, status, _ = await checked(hub, tmp_path, fake_github(release=release))
        assert status["channel"] == "releases" and status["available"] and status["target"] == "v9.0.0"
        assert status["can_apply"] == (sys.platform == "win32")                         # only Windows installs it
        monkeypatch.delattr(sys, "frozen")
        monkeypatch.setenv("AMPI_DOCKER", "1")
        _, docker, _ = await checked(hub, tmp_path, fake_github(release=release))
        assert docker["available"] and not docker["can_apply"] and "docker compose pull" in docker["manual"]
        _, old, _ = await checked(hub, tmp_path, fake_github(release={**release, "tag_name": "v0.0.1"}))
        assert not old["available"]
    asyncio.run(scenario())


# --- Installing ------------------------------------------------------------------
def test_no_update_while_printing_or_preheating(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        driver = add_fake_printer(hub)                                   # status printing
        hub.updater.status.update(available=True, can_apply=True, target=NEW1)
        with pytest.raises(up.UpdateError, match="druckt"):
            await hub.updater.apply()
        driver.state.status = "standby"
        hub.preheater.active["u1"] = {"targets": {}}
        with pytest.raises(up.UpdateError, match="vorheizt"):
            await hub.updater.apply()
    asyncio.run(scenario())


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=AMPI test", "-c", "user.email=test@example.invalid", *args],
                          cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


@pytest.mark.skipif(not HAS_GIT, reason="needs git")
def test_git_checkout_is_fast_forwarded_only_when_clean(tmp_path, monkeypatch):
    origin, work, installed = tmp_path / "origin.git", tmp_path / "work", tmp_path / "installed"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", str(origin), str(work))
    source_folder(work)
    git(work, "checkout", "-b", "main")
    git(work, "add", ".")
    git(work, "commit", "-m", "first")
    git(work, "push", "origin", "main")
    git(tmp_path, "clone", str(origin), str(installed))
    (work / "ampi" / "__init__.py").write_text('VERSION = "new"\n', encoding="utf-8")
    git(work, "commit", "-am", "second")
    git(work, "push", "origin", "main")

    async def scenario():
        hub = Hub(tmp_path / "data")
        updater = up.Updater(hub, installed)
        restarts = []
        monkeypatch.setattr(updater, "restart_soon", lambda **kw: restarts.append(kw))
        assert updater.kind == "git" and updater.commit == git(installed, "rev-parse", "HEAD")
        updater.status.update(available=True, can_apply=True, target=git(work, "rev-parse", "HEAD"))
        (installed / "ampi" / "__init__.py").write_text("changed locally\n", encoding="utf-8")
        with pytest.raises(up.UpdateError, match="lokale Änderungen"):          # a working tree is never touched
            await updater.apply()
        git(installed, "checkout", "--", ".")
        git(installed, "checkout", "-b", "feature")
        with pytest.raises(up.UpdateError, match="Zweig feature"):
            await updater.apply()
        git(installed, "checkout", "main")
        assert "Update installiert" in await updater.apply()
        assert git(installed, "rev-parse", "HEAD") == git(work, "rev-parse", "HEAD") and restarts
    asyncio.run(scenario())


def tarball(top: str, files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{top}/{name}" if top else name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_source_folder_is_unpacked_over_and_keeps_its_data(tmp_path, monkeypatch):
    monkeypatch.setattr(_build, "COMMIT", OLD)
    monkeypatch.delenv("AMPI_DOCKER", raising=False)
    root = source_folder(tmp_path / "src")
    (root / "data").mkdir()
    (root / "data" / "config.json").write_text('{"keep": true}', encoding="utf-8")
    archive = tarball(f"ampi-{NEW1}", {"pyproject.toml": (root / "pyproject.toml").read_text(encoding="utf-8"),
                                       "ampi/__init__.py": 'VERSION = "new"\n', "ampi/added.py": "X = 1\n",
                                       "data/config.json": '{"keep": false}'})

    async def scenario():
        hub = Hub(tmp_path / "data")
        server = TestServer(fake_github(archive=archive))
        await server.start_server()
        try:
            updater = up.Updater(hub, root)
            updater.archive = str(server.make_url("")).rstrip("/") + "/archive/{sha}.tar.gz"
            restarts = []
            monkeypatch.setattr(updater, "restart_soon", lambda **kw: restarts.append(kw))
            updater.status.update(available=True, can_apply=True, target=NEW1)
            await updater.apply()
        finally:
            await server.close()
        assert (root / "ampi" / "added.py").is_file() and 'VERSION = "new"' in (root / "ampi" / "__init__.py").read_text()
        assert (root / "data" / "config.json").read_text(encoding="utf-8") == '{"keep": true}' and restarts
    asyncio.run(scenario())


def test_source_update_removes_what_git_removed_and_nothing_else(tmp_path, monkeypatch):
    """Copying over never removes: the comparison GitHub sends for the check names the files git removed or renamed
    away, and those go after the copy – unless the new source still has them, or they are data or outside."""
    monkeypatch.setattr(_build, "COMMIT", OLD)
    monkeypatch.delenv("AMPI_DOCKER", raising=False)
    root = source_folder(tmp_path / "src")
    old = {"ampi/core.py": "OLD = 1\n", "ampi/web/main.js": "old();\n", "ampi/gone/only.py": "X = 1\n",
           "ampi/back.py": "B = 1\n", "ampi/mine.py": "MINE = 1\n", "data/config.json": "{}"}
    for name, text in old.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    (tmp_path / "outside.txt").write_text("stays", encoding="utf-8")
    files = [{"status": "renamed", "filename": "ampi/core/__init__.py", "previous_filename": "ampi/core.py"},
             {"status": "removed", "filename": "ampi/web/main.js"}, {"status": "added", "filename": "ampi/web/boot.js"},
             {"status": "removed", "filename": "ampi/gone/only.py"},
             {"status": "removed", "filename": "ampi/back.py"},          # removed, then added again: in the archive
             {"status": "removed", "filename": "data/config.json"}, {"status": "removed", "filename": "../outside.txt"},
             {"status": "modified", "filename": "ampi/__init__.py"}]
    compare = {"status": "ahead", "ahead_by": 1, "html_url": "https://example.invalid/compare",
               "commits": [commit(NEW1, "refactor: split the core")], "files": files}
    archive = tarball(f"ampi-{NEW1}", {"pyproject.toml": (root / "pyproject.toml").read_text(encoding="utf-8"),
                                       "ampi/__init__.py": 'VERSION = "new"\n', "ampi/core/__init__.py": "NEW = 1\n",
                                       "ampi/web/boot.js": "boot();\n", "ampi/back.py": "B = 2\n"})

    async def scenario():
        hub = Hub(tmp_path / "data")
        server = TestServer(fake_github(compare, archive=archive))
        await server.start_server()
        try:
            updater = up.Updater(hub, root)
            base = str(server.make_url("")).rstrip("/")
            updater.api, updater.archive = base, base + "/archive/{sha}.tar.gz"
            monkeypatch.setattr(updater, "restart_soon", lambda **kw: None)

            async def broadcast(message):
                pass
            hub.broadcast = broadcast
            status = await updater.check()
            assert status["target"] == NEW1 and status["removed"] == [
                "ampi/core.py", "ampi/web/main.js", "ampi/gone/only.py", "ampi/back.py", "data/config.json",
                "../outside.txt"]
            await updater.apply()
        finally:
            await server.close()
    asyncio.run(scenario())
    assert not (root / "ampi" / "core.py").exists() and (root / "ampi" / "core" / "__init__.py").is_file()
    assert not (root / "ampi" / "web" / "main.js").exists() and (root / "ampi" / "web" / "boot.js").is_file()
    assert not (root / "ampi" / "gone").exists()                         # the folder that became empty went too
    assert (root / "ampi" / "back.py").read_text(encoding="utf-8") == "B = 2\n"
    assert (root / "ampi" / "mine.py").is_file() and (root / "data" / "config.json").is_file()
    assert (tmp_path / "outside.txt").read_text(encoding="utf-8") == "stays"


def test_remove_gone_refuses_paths_that_leave_the_folder(tmp_path):
    root = tmp_path / "root"
    (root / "ampi").mkdir(parents=True)
    (root / "ampi" / "old.py").write_text("x", encoding="utf-8")
    (tmp_path / "victim.txt").write_text("x", encoding="utf-8")
    bad = [str(tmp_path / "victim.txt"), "../victim.txt", "ampi\\..\\..\\victim.txt", "", "ampi", ".git/config",
           ".private-words", None, 7]
    assert up.remove_gone(root, bad) == [] and (tmp_path / "victim.txt").is_file()
    assert up.remove_gone(root, ["ampi/old.py", "ampi/old.py", "ampi/missing.py"]) == ["ampi/old.py"]
    assert not (root / "ampi").exists() and root.is_dir()               # an emptied folder goes, the root stays


def test_remove_gone_never_reaches_kept_folders_in_any_spelling(tmp_path):
    """Windows and macOS do not tell DATA from data; Windows reads "C:data" as a drive and drops a dot or space at
    the end of a name. None of these may reach data or .git."""
    root = tmp_path / "root"
    for name in ("data/config.json", ".git/config", "ampi/x.py"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x", encoding="utf-8")
    names = ["DATA/config.json", "Data/config.json", ".GIT/config", "C:data/config.json", "C:/data/config.json",
             "data /config.json", "data./config.json", "ampi/x.py.", "ampi/x.py ", "ampi/x\x00.py", "a:b/x.py"]
    assert up.remove_gone(root, names) == []
    assert all((root / n).is_file() for n in ("data/config.json", ".git/config", "ampi/x.py"))


def _link_folder(link: Path, target: Path) -> None:
    """A folder link: a junction on Windows (no admin rights needed), a symbolic link elsewhere."""
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_remove_gone_does_not_follow_a_link_on_the_way(tmp_path):
    """A folder in the path that is a link or junction (into data, or out of the folder): the file is not ours."""
    root = tmp_path / "root"
    (root / "data" / "images").mkdir(parents=True)
    (root / "data" / "images" / "overview.jpg").write_bytes(b"mine")
    (root / "docs").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "old.py").write_text("theirs", encoding="utf-8")
    links = [root / "docs" / "images", root / "ampi"]
    _link_folder(links[0], root / "data" / "images")
    _link_folder(links[1], outside)
    try:
        assert up.remove_gone(root, ["docs/images/overview.jpg", "ampi/old.py"]) == []
        assert (root / "data" / "images" / "overview.jpg").read_bytes() == b"mine"
        assert (outside / "old.py").read_text(encoding="utf-8") == "theirs"
    finally:
        for link in links:                       # the link itself, never what it points to
            os.rmdir(link) if sys.platform == "win32" else link.unlink()


def test_source_update_turns_a_package_back_into_a_module(tmp_path, monkeypatch):
    """Remove first, then copy: copied first, the new pkg.py would land inside the old pkg/ folder. A removed
    module's compiled copies go too, so its folders can go."""
    monkeypatch.setattr(_build, "COMMIT", OLD)
    monkeypatch.delenv("AMPI_DOCKER", raising=False)
    root = source_folder(tmp_path / "src")
    for name in ("ampi/pkg/__init__.py", "ampi/pkg/part.py", "ampi/pkg/__pycache__/__init__.cpython-312.pyc",
                 "ampi/pkg/__pycache__/part.cpython-312.opt-1.pyc", "ampi/old.py", "ampi/__pycache__/old.cpython-312.pyc",
                 "ampi/kept.py", "ampi/__pycache__/kept.cpython-312.pyc"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x", encoding="utf-8")
    archive = tarball(f"ampi-{NEW1}", {"pyproject.toml": (root / "pyproject.toml").read_text(encoding="utf-8"),
                                       "ampi/__init__.py": 'VERSION = "new"\n', "ampi/pkg.py": "P = 1\n",
                                       "ampi/kept.py": "K = 1\n"})

    async def scenario():
        server = TestServer(fake_github(archive=archive))
        await server.start_server()
        try:
            updater = up.Updater(Hub(tmp_path / "data"), root)
            updater.archive = str(server.make_url("")).rstrip("/") + "/archive/{sha}.tar.gz"
            monkeypatch.setattr(updater, "restart_soon", lambda **kw: None)
            updater.status.update(available=True, can_apply=True, target=NEW1,
                                  removed=["ampi/pkg/__init__.py", "ampi/pkg/part.py", "ampi/old.py"])
            await updater.apply()
        finally:
            await server.close()
    asyncio.run(scenario())
    assert (root / "ampi" / "pkg.py").read_text(encoding="utf-8") == "P = 1\n" and not (root / "ampi" / "pkg").exists()
    assert not (root / "ampi" / "old.py").exists() and not (root / "ampi" / "__pycache__" / "old.cpython-312.pyc").exists()
    assert (root / "ampi" / "__pycache__" / "kept.cpython-312.pyc").is_file()


def test_removed_files_of_a_comparison():
    files = [{"status": "removed", "filename": "a.py"}, {"status": "renamed", "filename": "b/__init__.py",
             "previous_filename": "b.py"}, {"status": "modified", "filename": "c.py"},
             {"status": "added", "filename": "d.py"}, {"status": "removed", "filename": "a.py"}, "junk",
             {"status": "renamed", "filename": "e.py"}]
    assert up.removed_in(files) == ["a.py", "b.py"] and up.removed_in(None) == []


def test_leftovers_of_earlier_source_updates_go_on_the_first_start(tmp_path, monkeypatch):
    """Updaters before 0.15.1 only copied over: a source folder kept up to date by them still holds every file git
    removed since. The first start of this version removes them; a git checkout is git's business."""
    monkeypatch.setattr(_build, "COMMIT", OLD)
    monkeypatch.delenv("AMPI_DOCKER", raising=False)
    for kind in ("source", "git"):
        root = source_folder(tmp_path / kind)
        if kind == "git":
            (root / ".git").mkdir()
        for name in (*up.LEFTOVERS, "ampi/hub/__init__.py", "docs/images/kept.jpg"):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("x", encoding="utf-8")
        updater = up.Updater(Hub(tmp_path / f"data-{kind}"), root)
        assert updater.kind == kind
        left = [name for name in up.LEFTOVERS if (root / name).exists()]
        assert left == ([] if kind == "source" else list(up.LEFTOVERS))
        assert (root / "ampi" / "hub" / "__init__.py").is_file() and (root / "docs" / "images" / "kept.jpg").is_file()


def test_leftovers_are_not_part_of_this_version():
    """A file named in LEFTOVERS would be removed at every start of a source folder: none may come back."""
    project = Path(up.__file__).resolve().parents[1]
    assert [name for name in up.LEFTOVERS if (project / name).exists()] == []


def test_pipx_install_is_upgraded_from_the_commit_archive(tmp_path, monkeypatch):
    """As in the Raspberry Pi guide (pipx install git+…): pip in the same environment installs the new commit."""
    monkeypatch.delenv("AMPI_DOCKER", raising=False)
    (tmp_path / "site-packages").mkdir()
    commands = []

    def fake_run(args, cwd=None, timeout=60):
        commands.append(args)
        return NEW1 if "-c" in args else ""          # a new version: the first install brings the new commit
    monkeypatch.setattr(up, "run", fake_run)

    async def scenario():
        hub = Hub(tmp_path / "data")
        updater = up.Updater(hub, tmp_path / "site-packages")
        assert updater.kind == "pip"
        restarts = []
        monkeypatch.setattr(updater, "restart_soon", lambda **kw: restarts.append(kw))
        updater.status.update(available=True, can_apply=True, target=NEW1)
        assert "Update installiert" in await updater.apply()
        assert restarts == [{}]
    asyncio.run(scenario())
    assert commands == [[sys.executable, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check",
                         f"https://github.com/apohl23-oss/ampi/archive/{NEW1}.tar.gz"], PIP_COMMIT_PROBE]


PIP_COMMIT_PROBE = [sys.executable, "-P", "-c", "from ampi import _build; print(_build.COMMIT)"]


def _pip_updater(tmp_path, monkeypatch, answers):
    """A pip install whose commit probe answers in turn from `answers`; returns the updater, commands, restarts."""
    monkeypatch.delenv("AMPI_DOCKER", raising=False)
    (tmp_path / "site-packages").mkdir()
    commands, answers = [], list(answers)

    def fake_run(args, cwd=None, timeout=60):
        commands.append(args)
        return answers.pop(0) if "-c" in args else ""
    monkeypatch.setattr(up, "run", fake_run)
    updater = up.Updater(Hub(tmp_path / "data"), tmp_path / "site-packages")
    restarts = []
    monkeypatch.setattr(updater, "restart_soon", lambda **kw: restarts.append(kw))
    updater.status.update(available=True, can_apply=True, target=NEW1)
    return updater, commands, restarts


def test_pip_update_between_releases_reinstalls_ampi_itself(tmp_path, monkeypatch):
    """A commit between two releases keeps the version: pip skipped the archive and the old commit stayed (seen on
    a Raspberry Pi 5, 0.13.1 to 0.13.1). AMPI then reinstalls itself, without the dependencies."""
    updater, commands, restarts = _pip_updater(tmp_path, monkeypatch, [OLD, NEW1])
    assert "Update installiert" in asyncio.run(updater.apply())
    url = f"https://github.com/apohl23-oss/ampi/archive/{NEW1}.tar.gz"
    assert commands == [
        [sys.executable, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check", url], PIP_COMMIT_PROBE,
        [sys.executable, "-m", "pip", "install", "--force-reinstall", "--no-deps", "--disable-pip-version-check",
         url], PIP_COMMIT_PROBE]
    assert restarts == [{}]


def test_pip_update_that_leaves_the_old_commit_says_so_and_does_not_restart(tmp_path, monkeypatch):
    updater, commands, restarts = _pip_updater(tmp_path, monkeypatch, [OLD, OLD])
    with pytest.raises(up.UpdateError, match=f"Commit {NEW1[:7]} ist nicht installiert"):
        asyncio.run(updater.apply())
    assert len(commands) == 4 and restarts == []


def test_pip_install_from_git_knows_its_commit(monkeypatch):
    """pip records the commit of a git+ install in direct_url.json (PEP 610); the update check compares it."""
    monkeypatch.setattr(_build, "COMMIT", "$Format:%H$")

    class Dist:
        def read_text(self, name):
            return '{"url": "https://github.com/apohl23-oss/ampi", "vcs_info": {"vcs": "git", "commit_id": "%s"}}' % OLD
    monkeypatch.setattr(up.importlib.metadata, "distribution", lambda name: Dist())
    assert up.installed_commit("pip") == OLD


def test_unsafe_archives_are_refused(tmp_path):
    for evil in ({"../escape.py": "x"}, {"/abs.py": "x"}):
        path = tmp_path / "evil.tar.gz"
        path.write_bytes(tarball("", evil))
        with pytest.raises(up.UpdateError):
            up.safe_extract(path, tmp_path / "out")
    path.write_bytes(tarball("not-ampi", {"readme.txt": "x"}))
    with pytest.raises(up.UpdateError, match="AMPI-Quellarchiv"):
        up.safe_extract(path, tmp_path / "out2")


def test_windows_installer_checksum_and_script(tmp_path):
    setup = b"MZ installer"
    digest = hashlib.sha256(setup).hexdigest()
    sums = f"{'0' * 64}  AMPI-1.0.0-linux.tar.gz\n{digest} *AMPI-Setup-1.0.0.exe\n"
    assert up.checksum_of(sums, "AMPI-Setup-1.0.0.exe") == digest and up.checksum_of(sums, "missing.exe") == ""
    script = up.windows_script(Path("C:/Temp/AMPI-Setup-1.0.0.exe"), "C:/Program Files/AMPI/ampiw.exe",
                               ["serve", "--log-file"])
    assert "/VERYSILENT" in script and '"C:/Program Files/AMPI/ampiw.exe" serve --log-file' in script
    assert script.index("timeout") < script.index("VERYSILENT") < script.index("start ")


def test_restart_starts_the_same_command_again(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(sys, "argv", ["ampi", "serve", "--port", "8770"])
    monkeypatch.setattr(up.os, "execv", lambda exe, args: calls.append(("execv", args)))
    monkeypatch.setattr(up.os, "_exit", lambda code: calls.append(("exit", code)))
    monkeypatch.setattr(up.subprocess, "Popen", lambda args, **kw: calls.append(("popen", args)))
    monkeypatch.setattr(up.logging, "shutdown", lambda: None)

    async def scenario():
        hub = Hub(tmp_path)
        await hub.updater._restart(exit_only=False)
    asyncio.run(scenario())
    if sys.platform == "win32":                     # a helper script waits for the port, then starts it again
        assert calls[0][0] == "popen" and calls[-1] == ("exit", 0)
        script = (Path(up.tempfile.gettempdir()) / "ampi-restart.cmd").read_text(encoding="utf-8")
        assert '"-m" "ampi" "serve" "--port" "8770"' in script
    else:
        assert calls == [("execv", [sys.executable, "-m", "ampi", "serve", "--port", "8770"])]


# --- Web ---------------------------------------------------------------------------
def test_update_api_needs_full_access(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        hub.config.data["server"].update(access_token="full-token", read_token="read-token")
        hub.updater.status.update(available=True, can_apply=True, target=NEW1)
        async with TestClient(TestServer(create_app(hub))) as client:
            add_fake_printer(hub)                   # after the start, which loads only configured printers
            read = {"Authorization": "Bearer read-token"}
            full = {"Authorization": "Bearer full-token"}
            assert (await (await client.get("/api/update", headers=read)).json())["available"]
            assert (await client.post("/api/update/apply", headers=read)).status == 403
            resp = await client.post("/api/update/apply", headers=full)                  # printing: refused
            assert resp.status == 400 and "druckt" in (await resp.json())["error"]
            assert hub.hello()["update"]["target"] == NEW1
    asyncio.run(scenario())
