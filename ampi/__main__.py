"""Command line: ``ampi [serve|open|install|uninstall]``.

- ``ampi serve`` (default) runs the server; ``python -m ampi --port 8770`` keeps working without "serve".
- ``ampi open`` opens the web UI and starts AMPI first if it is not running (used by all shortcuts).
- ``ampi install`` registers autostart and shortcuts for the current user (Linux, macOS, Windows).
- ``ampi auth chatgpt …`` signs in with a ChatGPT plan (login, export, import, status, logout) for a server or
  another data folder; AMPI on this computer has the same sign-in in its AI settings.
- A frozen app started without arguments (double-click) behaves like ``ampi open``.
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import logging.handlers
import os
import secrets
import sqlite3
import sys
import webbrowser

from . import __version__

COMMANDS = ("serve", "open", "install", "uninstall", "diagnose", "token", "mcp", "plugin-host", "auth",
            "backup", "restore", "config")


def _is_loopback(host: str) -> bool:
    if host in ("localhost", ""):
        return host == "localhost"
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _normalize_argv(argv: list[str]) -> list[str]:
    argv = [a for a in argv if not a.startswith("-psn_")]   # macOS Finder adds a process serial number
    if not argv:
        return ["open"] if getattr(sys, "frozen", False) else ["serve"]
    if argv[0] in ("-h", "--help", "--version") or argv[0] in COMMANDS:
        return argv
    return ["serve", *argv]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ampi", description="AMPI – AI Multi-Printer Interface")
    parser.add_argument("--version", action="version", version=f"AMPI {__version__}")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="run the server (default)")
    serve.add_argument("--host", default=os.environ.get("AMPI_HOST", "127.0.0.1"),
                       help="address to listen on (0.0.0.0 = all networks)")
    serve.add_argument("--port", type=int, default=int(os.environ.get("AMPI_PORT", "8770")))
    serve.add_argument("--data", help="data folder (default: user data folder or AMPI_DATA)")
    serve.add_argument("--open", action="store_true", help="open the web UI in the browser after starting")
    serve.add_argument("--log-level", default=os.environ.get("AMPI_LOG", "INFO"))
    serve.add_argument("--log-file", action="store_true", help="also log to ampi.log in the data folder")
    serve.add_argument("--demo", action="store_true",
                       help="try AMPI with simulated printers (uses a temporary data folder unless --data is given)")

    sub.add_parser("open", help="open the web UI, starting AMPI first if needed")

    install = sub.add_parser("install", help="start AMPI automatically and add shortcuts")
    install.add_argument("--host", default="127.0.0.1")
    install.add_argument("--port", type=int, default=8770)
    install.add_argument("--data", help="data folder for the autostarted server (default: user data folder)")
    install.add_argument("--no-autostart", action="store_true")
    install.add_argument("--no-shortcuts", action="store_true")
    install.add_argument("--dry-run", action="store_true", help="only show what would be done")

    diag = sub.add_parser("diagnose", help="write an anonymised report of your printers for compatibility checks")
    diag.add_argument("--printer", action="append", help="name or id of a configured printer (default: all)")
    diag.add_argument("--host", help="address of a Klipper/Moonraker printer that is not set up in AMPI")
    diag.add_argument("--port", type=int, default=80, help="Moonraker port for --host (80 or 7125)")
    diag.add_argument("--data", help="data folder with config.json (default: user data folder or AMPI_DATA)")
    diag.add_argument("--out", default=".", help="folder for the report files (default: current folder)")
    diag.add_argument("--replay", nargs="+", metavar="FILE", help="show what AMPI makes of existing reports")
    diag.add_argument("--update", action="store_true", help="with --replay: store the current result as expected")

    token = sub.add_parser("token", help="show the access token (AMPI creates one when it listens on the network)")
    token.add_argument("--data", help="data folder with config.json (default: user data folder or AMPI_DATA)")
    token.add_argument("--mcp", action="store_true",
                       help="show the token for AI clients at /mcp (creates one if none is set)")
    token.add_argument("--qr", action="store_true",
                       help="print a terminal QR code that pairs a phone (asks the running server for a code; "
                            "never prints the token)")
    token.add_argument("--url", default=f"http://127.0.0.1:{os.environ.get('AMPI_PORT', '8770')}",
                       help="address of the running AMPI (default: %(default)s)")
    token.add_argument("--address", default="",
                       help="address the phone reaches AMPI at (default: --url)")

    mcp = sub.add_parser("mcp", help="MCP over stdio for Claude Desktop and other clients (needs a running AMPI)")
    mcp.add_argument("--url", default=f"http://127.0.0.1:{os.environ.get('AMPI_PORT', '8770')}/mcp",
                     help="MCP endpoint of the running AMPI (default: %(default)s)")
    mcp.add_argument("--data", help="data folder with config.json, for the access token")

    backup = sub.add_parser("backup", help="save settings, filament library, history and queue to one file")
    backup.add_argument("--data", help="data folder (default: user data folder or AMPI_DATA)")
    backup.add_argument("--out", default=".", help="file or folder for the backup (default: current folder)")
    backup.add_argument("--without-secrets", action="store_true",
                        help="leave out access codes, keys, tokens and the ChatGPT sign-in (a copy to pass on)")

    restore = sub.add_parser("restore", help="replace the data with a backup (quit AMPI first)")
    restore.add_argument("file", metavar="FILE", help="backup written by ampi backup or the web UI")
    restore.add_argument("--data", help="data folder (default: user data folder or AMPI_DATA)")
    restore.add_argument("--yes", action="store_true", help="do not ask before replacing the data")

    conf = sub.add_parser("config", help="show or change one setting, also while AMPI runs")
    conf_sub = conf.add_subparsers(dest="config_command", required=True)
    g = conf_sub.add_parser("get", help="print one setting (secrets are masked unless --show-secrets)")
    g.add_argument("key", help="dotted key, e.g. setup.done or web.theme")
    s = conf_sub.add_parser("set", help="set one setting; the value is parsed as JSON, else taken as text")
    s.add_argument("key"); s.add_argument("value")
    for p in (g, s):
        p.add_argument("--data", help="data folder with config.json (default: user data folder or AMPI_DATA)")
        p.add_argument("--url", default=f"http://127.0.0.1:{os.environ.get('AMPI_PORT', '8770')}",
                       help="address of the running AMPI (default: %(default)s)")
        p.add_argument("--show-secrets", action="store_true", help="do not mask secret values")

    uninstall = sub.add_parser("uninstall", help="remove autostart and shortcuts (keeps your data)")
    uninstall.add_argument("--dry-run", action="store_true")

    auth = sub.add_parser("auth", help="sign in with a ChatGPT plan (login, import, status, logout)")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True)
    chatgpt = auth_sub.add_parser("chatgpt", help="ChatGPT account used instead of an API key")
    chatgpt_sub = chatgpt.add_subparsers(dest="chatgpt_command", required=True)
    g_login = chatgpt_sub.add_parser("login", help="sign in with ChatGPT on this computer (opens the browser)")
    g_login.add_argument("--port", type=int, default=1455,
                         help="local callback port the sign-in comes back to (default: %(default)s)")
    g_login.add_argument("--export", metavar="FILE",
                         help="write the account to FILE (mode 0600) to import it on a server; this computer must "
                              "not use the account any more then")
    g_login.add_argument("--data", help="data folder (default: user data folder or AMPI_DATA)")
    g_import = chatgpt_sub.add_parser("import", help="import an exported account from another computer")
    g_import.add_argument("file", metavar="FILE", help="file written by login --export")
    g_import.add_argument("--data", help="data folder (default: user data folder or AMPI_DATA)")
    g_status = chatgpt_sub.add_parser("status", help="show the saved ChatGPT accounts")
    g_status.add_argument("--data", help="data folder (default: user data folder or AMPI_DATA)")
    g_logout = chatgpt_sub.add_parser("logout", help="sign a saved ChatGPT account out")
    g_logout.add_argument("profile", metavar="PROFILE", help="profile id shown by status (e.g. p12ab34cd)")
    g_logout.add_argument("--data", help="data folder (default: user data folder or AMPI_DATA)")

    # Started by AMPI itself for a building block in its own process; talks JSON-RPC on stdin/stdout
    host = sub.add_parser("plugin-host", help=argparse.SUPPRESS)
    host.add_argument("--id", required=True, help="id of the building block (for the log)")
    return parser


def ensure_network_token(hub, network: bool) -> bool:
    """AMPI never listens on the network without an access token: creates one if needed (True = created).

    The token is not written to the log; `ampi token` shows it."""
    if not network or hub.config.get("server", "access_token"):
        return False
    hub.config.update({"server": {**hub.config.get("server"), "access_token": secrets.token_urlsafe(18)}})
    return True


_DATA_LOCK = None     # held while the server runs, so `ampi restore` can tell (backup.DataLock)


def serve(args: argparse.Namespace) -> None:
    from aiohttp import web

    if args.demo and not args.data:
        import tempfile
        args.data = tempfile.mkdtemp(prefix="ampi-demo-")
    if args.data:
        os.environ["AMPI_DATA"] = args.data
    from .storage import data_dir

    if args.demo:
        from .printers.demo import seed
        seed(data_dir())

    folder = data_dir()
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if args.log_file:
        handlers.append(logging.handlers.RotatingFileHandler(folder / "ampi.log", maxBytes=1_000_000, backupCount=3,
                                                             encoding="utf-8"))
    logging.basicConfig(level=args.log_level.upper(), handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("ampi")

    from . import backup
    global _DATA_LOCK
    _DATA_LOCK = backup.DataLock(folder)
    if (restored := backup.take_folder(folder, _DATA_LOCK)) is not None:
        log.warning("Restored the backup of %s; the state before it is saved in %s.", restored["created"],
                    restored["saved"])

    from .hub import Hub
    from .web import create_app

    hub = Hub(folder)
    network = not _is_loopback(args.host)
    if ensure_network_token(hub, network):
        hint = "ampi token" if not (args.data or args.demo) else f'ampi token --data "{folder}"'
        log.warning("AMPI is reachable on the network, so it created an access token for the web UI. "
                    "Show it with: %s", hint)
    url = f"http://{'localhost' if args.host in ('0.0.0.0', '::', '127.0.0.1') else args.host}:{args.port}/"
    log.info("AMPI %s – data in %s – web UI: %s", __version__, folder, url)

    app = create_app(hub, network=network)
    if args.open:
        async def _open(_app):
            webbrowser.open(url)
        app.on_startup.append(_open)
    try:
        web.run_app(app, host=args.host, port=args.port, print=None, access_log=None)
    except OSError as exc:
        log.error("Server could not start: %s", exc)
        sys.exit(1)


def diagnose(args: argparse.Namespace) -> int:
    import asyncio
    import json
    from pathlib import Path

    from . import diagnose as diag

    if args.replay:
        changed = 0
        for name in args.replay:
            expected, current = diag.replay_file(Path(name), update=args.update)
            same = expected == current
            changed += not same
            print(f"{name}: {'unchanged' if same else 'CHANGED'}")
            if not same:
                for key in sorted(set(expected) | set(current)):
                    if expected.get(key) != current.get(key):
                        print(f"  {key}: {json.dumps(expected.get(key))} -> {json.dumps(current.get(key))}")
        return 1 if changed and not args.update else 0

    if args.host:
        configs = [{"id": "adhoc", "name": "Klipper printer", "type": "moonraker", "host": args.host, "port": args.port}]
    else:
        if args.data:
            os.environ["AMPI_DATA"] = args.data
        from .config import Config
        from .storage import data_dir

        path = data_dir() / "config.json"
        if not path.is_file():                 # a report must not create a configuration
            print(f"No AMPI configuration in {path.parent}. Use --data or --host.")
            return 1
        config = Config(path)
        printers = config.data.get("printers") or []
        wanted = {p.lower() for p in args.printer or []}
        configs = [p for p in printers if p.get("type") in ("moonraker", "bambu", "flashforge", "reprap")
                   and (not wanted or {str(p.get("id", "")).lower(), str(p.get("name", "")).lower()} & wanted)]
        # A printer whose building block is switched off in AMPI is not contacted from here either
        from . import plugins
        from .printers import unavailable_reason

        plugins.REGISTRY.configure(config.data.get("plugins"))
        skipped = [(p.get("name", "?"), unavailable_reason(p)) for p in configs if unavailable_reason(p)]
        configs = [p for p in configs if not unavailable_reason(p)]
        for name, reason in skipped:
            print(f"  {name}: skipped – {reason}")
        if not configs and skipped:
            return 1
        if not configs:
            print("No matching Klipper, Bambu, FlashForge or RepRapFirmware printer in the configuration. "
                  "Use --host for a Klipper printer that is not set up in AMPI.")
            return 1
    print(f"Reading {len(configs)} printer(s) – this only reads, nothing is changed on the printer …")
    results = asyncio.run(diag.run_cli(configs, Path(args.out)))
    for name, outcome in results:
        print(f"  {name}: {outcome}")
    print(f"\nAddresses, serial numbers, codes, file names and user paths are removed. Please look into the file "
          f"before you share it, then attach it to a printer report:\n  {diag.REPORT_URL}")
    return 0 if all(not o.startswith("failed") for _, o in results) else 1


def show_token(args: argparse.Namespace) -> int:
    """Prints the access token and, if set, the monitoring token of the local configuration."""
    if args.data:
        os.environ["AMPI_DATA"] = args.data
    from .config import Config
    from .storage import data_dir

    path = data_dir() / "config.json"
    if not path.is_file():
        print(f"No AMPI configuration in {path.parent}. Use --data.")
        return 1
    server = Config(path).data.get("server") or {}
    if not server.get("access_token"):
        print("No access token is set. AMPI creates one when it listens on the network.")
        return 1
    print(f"Access token:     {server['access_token']}")
    if server.get("read_token"):
        print(f"Monitoring token: {server['read_token']}")
    return 0


def show_mcp_token(args: argparse.Namespace) -> int:
    """Prints the token for AI clients at /mcp; creates one when none is set, like the access token on the network.

    The token is only valid at /mcp, so it is the one to hand to an AI client – also through Tailscale Funnel."""
    if args.data:
        os.environ["AMPI_DATA"] = args.data
    from .config import Config
    from .storage import data_dir

    path = data_dir() / "config.json"
    if not path.is_file():
        print(f"No AMPI configuration in {path.parent}. Use --data.")
        return 1
    config = Config(path)
    server = config.data.get("server") or {}
    if not server.get("mcp_token"):
        config.update({"server": {**server, "mcp_token": secrets.token_urlsafe(24)}})
        print("No MCP token was set, so AMPI created one.")
    print(f"MCP token:        {config.data['server']['mcp_token']}")
    return 0


def show_token_qr(args: argparse.Namespace, opener=None, printer=print) -> int:
    """Asks the running server for a pairing code and prints it as a terminal QR code (ADR 0006/0008).

    The token stays in the Authorization header: the QR code and the output hold only the short pairing code."""
    import io
    import json
    import urllib.error
    import urllib.request

    if args.data:
        os.environ["AMPI_DATA"] = args.data
    from . import pairing
    from .config import Config
    from .storage import data_dir

    path = data_dir() / "config.json"
    if not path.is_file():
        printer(f"No AMPI configuration in {path.parent}. Use --data.")
        return 1
    server = Config(path).data.get("server") or {}
    token = server.get("access_token") or ""
    if not token:
        printer("No access token is set. AMPI creates one when it listens on the network.")
        return 1
    url = str(getattr(args, "url", "") or "http://127.0.0.1:8770").rstrip("/")
    address = str(getattr(args, "address", "") or url)
    unreachable = f"AMPI is not reachable at {url} — start it first (ampi serve), then try again."
    try:
        address = pairing.clean_url(address)
    except ValueError:
        print(unreachable, file=sys.stderr)
        return 1
    fetch = opener or urllib.request.urlopen
    # Never hand the token to whatever listens at the address: ask the public /api/auth first whether it is an AMPI.
    probe = urllib.request.Request(f"{url}/api/auth", method="GET")
    not_ampi = f"The server at {url} did not identify as AMPI (no version in /api/auth) — no token was sent."
    try:
        with fetch(probe, timeout=15) as resp:
            probe_body = resp.read()
    except urllib.error.HTTPError:
        print(not_ampi, file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError, TimeoutError):
        print(unreachable, file=sys.stderr)
        return 1
    try:
        identity = json.loads(probe_body.decode("utf-8"))
    except ValueError:
        identity = None
    if not isinstance(identity, dict) or not identity.get("version"):
        print(not_ampi, file=sys.stderr)
        return 1
    body = json.dumps({"url": address, "level": "full"}).encode("utf-8")
    request = urllib.request.Request(f"{url}/api/pair", data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {token}"})
    try:
        with fetch(request, timeout=15) as resp:
            answer = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError):
        print(unreachable, file=sys.stderr)
        return 1
    code = str(answer.get("code") or "") if isinstance(answer, dict) else ""
    link = str(answer.get("link") or "") if isinstance(answer, dict) else ""
    if not code or not link:
        print(unreachable, file=sys.stderr)
        return 1
    printer(f"Pairing code: {code}")
    printer(f"Address:      {link}")
    if pairing.qr_available():
        import segno
        buf = io.StringIO()
        segno.make(link, error="m").terminal(out=buf, border=1)
        printer(buf.getvalue())
    else:
        printer("The QR code needs the Python package segno (pip install segno).")
    return 0


def mcp_bridge(args: argparse.Namespace) -> int:
    """MCP over stdio: forwards each JSON-RPC line to the /mcp endpoint of the running AMPI.

    Only JSON-RPC goes to stdout (the stdio transport requires that); messages for people go to stderr."""
    import json
    import urllib.error
    import urllib.request

    if args.data:
        os.environ["AMPI_DATA"] = args.data
    from .config import Config
    from .storage import data_dir

    path = data_dir() / "config.json"
    token = (Config(path).data.get("server") or {}).get("access_token", "") if path.is_file() else ""
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            mid = json.loads(line).get("id")
        except (ValueError, AttributeError):
            mid = None
        request = urllib.request.Request(args.url, data=line.encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=300) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            if not body.strip().startswith("{"):
                body = json.dumps({"jsonrpc": "2.0", "id": mid,
                                   "error": {"code": -32000, "message": f"AMPI answered HTTP {exc.code}"}})
        except (urllib.error.URLError, OSError) as exc:
            print(f"AMPI not reachable at {args.url}: {exc}", file=sys.stderr)
            body = json.dumps({"jsonrpc": "2.0", "id": mid,
                               "error": {"code": -32000, "message": f"AMPI not reachable: {exc}"}})
        if body.strip() and mid is not None:
            print(body.strip(), flush=True)
    return 0


def _size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB" if n >= 100 * 1024 else f"{max(1, round(n / 1024))} kB"


def _contents(info: dict) -> str:
    s = info.get("summary") or {}
    parts = [f"{s.get('printers', 0)} printer(s)", f"{s.get('spools', 0)} spool(s)", f"{s.get('jobs', 0)} print(s)",
             f"{s.get('events', 0)} event(s)", f"{s.get('queue', 0)} in the queue",
             f"{s.get('images', 0)} camera image(s)"]
    if s.get("music"):
        parts.append("light show music")
    if s.get("plugins"):
        parts.append(f"{s['plugins']} own building block(s)")
    return ", ".join(parts)


def make_backup(args: argparse.Namespace) -> int:
    """Writes a backup of the data folder: with secrets unless --without-secrets."""
    import time
    from pathlib import Path

    from . import backup
    from .storage import data_dir

    folder = Path(args.data) if args.data else Path(data_dir())
    if not ((folder / "config.json").is_file() or (folder / "ampi.db").is_file()):
        print(f"No AMPI data in {folder}. Use --data.")
        return 1
    out = Path(args.out)
    if out.is_dir() or args.out.endswith(("/", "\\")):
        out = out / f"ampi-backup-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    if out.exists():
        print(f"{out} exists already. Choose another name.")
        return 1
    secrets = not args.without_secrets
    try:
        manifest = backup.create(folder, out, secrets=secrets, reason="manual")
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"The backup failed: {exc}")
        return 1
    print(f"Backup written: {out.resolve()} ({_size(out.stat().st_size)})")
    print(f"  {_contents(manifest)}")
    for warning in manifest.get("warnings") or []:
        print(f"  Note: {warning}")
    if secrets:
        print("  It holds every access code, key and token: keep it as private as the data folder.")
    else:
        print("  Without access codes, keys and tokens: restoring it keeps the ones set at that place.")
    return 0


def restore_backup(args: argparse.Namespace) -> int:
    """Replaces the data folder with a backup, after a look at what it holds; never while AMPI runs on the folder."""
    from pathlib import Path

    from . import backup
    from .storage import data_dir

    folder = Path(args.data) if args.data else Path(data_dir())
    try:
        info = backup.describe(backup.inspect(Path(args.file)))
    except FileNotFoundError:
        print(f"{args.file} does not exist.")
        return 1
    except (OSError, ValueError) as exc:
        print(str(exc))
        return 1
    print(f"Backup of {info['created']} by AMPI {info['app_version']} ({_size(info['size'])} unpacked)")
    print(f"  {_contents(info)}")
    print("  With access codes, keys and tokens: they replace the ones set now." if info["secrets"] else
          "  Without access codes, keys and tokens: the ones set now are kept.")
    if info["newer"]:
        print(f"  Made by a newer AMPI than this one ({__version__}): settings only the newer one knows may be lost.")
    lock = backup.DataLock(folder)
    if lock.acquire() is False:
        print(f"AMPI is running with the data folder {folder}. Quit it first, or restore the backup in the web UI "
              "under Settings → Backup.")
        return 1
    try:
        if not args.yes:
            try:
                answer = input(f"Replace the data in {folder} with this backup? Everything changed since then is "
                               "replaced. [y/N] ")
            except EOFError:
                answer = ""
            if answer.strip().lower() not in ("y", "yes", "j", "ja"):
                print("Nothing was changed.")
                return 1
        try:
            result = backup.restore(folder, Path(args.file))
        except backup.HalfRestored as exc:
            print(exc)
            return 1
        except (OSError, ValueError, sqlite3.Error) as exc:
            print(f"The restore failed, nothing was changed: {exc}")
            return 1
    finally:
        lock.release()
    print(f"Restored. The data as it was before is saved in {result['saved']}.")
    if result.get("skipped"):
        print("Left out, because this system cannot store a file under that name: " + ", ".join(result["skipped"]))
    return 0


def _chatgpt_auth(args: argparse.Namespace):
    """The ChatGPT account store in the data folder of --data (or AMPI_DATA / the user data folder)."""
    from pathlib import Path

    from . import openai_oauth
    from .storage import data_dir

    # the folder is passed on directly: changing AMPI_DATA would outlive this call inside the same process
    folder = Path(args.data) if args.data else Path(data_dir())
    return openai_oauth.ChatGPTAuth(folder / "auth" / "chatgpt")


def _chatgpt_login(args: argparse.Namespace) -> int:
    """Signs in on this computer: opens the system browser and waits for the callback on 127.0.0.1.

    Only a browser on this computer can finish the sign-in (the answer comes back to 127.0.0.1). With --export the
    account is written to FILE (mode 0600) for another computer, e.g. a server."""
    import asyncio
    import stat
    from pathlib import Path

    from . import openai_oauth

    auth = _chatgpt_auth(args)
    try:
        async def run() -> str:
            attempt = await auth.start_login(None, port=args.port)
            # Only the address goes to the browser, never into logs or files; the callback comes to 127.0.0.1
            try:
                opened = webbrowser.open(attempt.url)
            except Exception:       # noqa: BLE001 - a headless machine has no browser: print the address instead
                opened = False
            if not opened:
                print("Open this address in the browser of this computer to sign in:")
                print(attempt.url)
            print("Waiting for the sign-in … (Ctrl+C to stop)")
            return await attempt.wait()

        profile_id = asyncio.run(run())
    except KeyboardInterrupt:
        print("Sign-in stopped.")
        return 1
    except openai_oauth.AuthError as exc:
        print(f"ChatGPT sign-in failed: {exc.message}")
        return 1
    account = auth.profile(profile_id) or {}
    print(f"Signed in as {account.get('email') or '?'} (ChatGPT account).")
    if account.get("plan_usage"):
        print("Plan usage was allowed.")
    else:
        print("Plan usage was NOT allowed: AMPI cannot use the ChatGPT plan with this account.")
    print("Pick this account in AMPI's AI settings (ChatGPT account); do not sign in again there.")
    if args.export:
        target = Path(args.export)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            # the mode above only applies to a new file: tighten an existing one before any secret goes in
            os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(auth.export_profile(profile_id))
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        try:
            os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        print(f"\nAccount written to {target}.")
        print("Copy the file to the server and import it there with: ampi auth chatgpt import <file> --data <folder>")
        print("This computer must not use this account any more: remove the profile file from its data folder "
              "(or sign out here and sign in again on the server's computer).")
        print(f"Then pick the account id {profile_id} in the AI settings of the server.")
    return 0


def _chatgpt_import(args: argparse.Namespace) -> int:
    """Imports an account exported on another computer; prints the profile id to pick in the settings."""
    from pathlib import Path

    from . import openai_oauth

    auth = _chatgpt_auth(args)
    try:
        text = Path(args.file).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"Cannot read {args.file}: {exc.strerror or exc}")
        return 1
    try:
        profile_id = auth.import_profile(text)
    except openai_oauth.AuthError as exc:
        print(f"Import failed: {exc.message}")
        return 1
    account = auth.profile(profile_id) or {}
    email = account.get("email") or "?"
    if not account.get("plan_usage") and not account.get("signed_in"):
        print("The exported account is no longer signed in. Sign in again with: ampi auth chatgpt login --export FILE")
        return 1
    print(f"Imported the ChatGPT account {email} (profile {profile_id}).")
    print(f"Enter this profile id in AMPI's AI settings under ChatGPT account: {profile_id}")
    if not account.get("plan_usage"):
        print("Note: plan usage was not allowed when this account signed in.")
    return 0


def _chatgpt_status(args: argparse.Namespace) -> int:
    """Lists the saved ChatGPT accounts; never prints tokens."""
    auth = _chatgpt_auth(args)
    profiles = auth.profiles()
    if not profiles:
        print("No ChatGPT account is saved. Sign in with: ampi auth chatgpt login")
        return 1
    for p in profiles:
        if not p.get("signed_in"):
            state = "signed out – sign in again"
        elif p.get("plan_usage"):
            state = "plan usage allowed"
        else:
            state = "signed in, but plan usage was not allowed"
        print(f"{p.get('id')}  {p.get('email') or '?'}  ({state})")
    return 0


def _chatgpt_logout(args: argparse.Namespace) -> int:
    """Revokes the account's refresh token at the issuer and clears the saved tokens."""
    import asyncio

    from . import openai_oauth

    auth = _chatgpt_auth(args)
    try:
        revoked = asyncio.run(auth.logout(args.profile))
    except openai_oauth.AuthError as exc:
        print(f"Sign-out failed: {exc.message}")
        return 1
    print(f"Signed out {args.profile}." + (" The sign-in was revoked at ChatGPT." if revoked
                                             else " ChatGPT did not confirm the revocation; the local tokens are gone."))
    return 0


def chatgpt_auth(args: argparse.Namespace) -> int:
    if args.auth_command != "chatgpt":
        return 1
    if args.chatgpt_command == "login":
        return _chatgpt_login(args)
    if args.chatgpt_command == "import":
        return _chatgpt_import(args)
    if args.chatgpt_command == "status":
        return _chatgpt_status(args)
    if args.chatgpt_command == "logout":
        return _chatgpt_logout(args)
    return 1


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(_normalize_argv(sys.argv[1:] if argv is None else argv))
    if args.command == "serve":
        serve(args)
        return
    if args.command == "diagnose":
        sys.exit(diagnose(args))
    if args.command == "token":
        if args.qr and args.mcp:
            print("Use only one of --qr and --mcp.", file=sys.stderr)
            sys.exit(2)
        sys.exit(show_token_qr(args) if args.qr else show_mcp_token(args) if args.mcp else show_token(args))
    if args.command == "mcp":
        sys.exit(mcp_bridge(args))
    if args.command == "plugin-host":
        from .plugin_process.host import main as host_main
        sys.exit(host_main(args.id))
    if args.command == "auth":
        sys.exit(chatgpt_auth(args))
    if args.command == "backup":
        sys.exit(make_backup(args))
    if args.command == "restore":
        sys.exit(restore_backup(args))
    if args.command == "config":
        from . import config_cli
        sys.exit(config_cli.main(args))
    from . import installer

    if args.command == "open":
        sys.exit(installer.open_ui())
    if args.command == "install":
        for line in installer.install(args.host, args.port, autostart=not args.no_autostart,
                                      shortcuts=not args.no_shortcuts, dry_run=args.dry_run, data=args.data):
            print(line)
        return
    if args.command == "uninstall":
        for line in installer.uninstall(dry_run=args.dry_run):
            print(line)


if __name__ == "__main__":
    main()
