"""Command line: ``ampi [serve|open|install|uninstall]``.

- ``ampi serve`` (default) runs the server; ``python -m ampi --port 8770`` keeps working without "serve".
- ``ampi open`` opens the web UI and starts AMPI first if it is not running (used by all shortcuts).
- ``ampi install`` registers autostart and shortcuts for the current user (Linux, macOS, Windows).
- A frozen app started without arguments (double-click) behaves like ``ampi open``.
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import logging.handlers
import os
import secrets
import sys
import webbrowser

from . import __version__

COMMANDS = ("serve", "open", "install", "uninstall", "diagnose", "token", "mcp", "plugin-host")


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

    mcp = sub.add_parser("mcp", help="MCP over stdio for Claude Desktop and other clients (needs a running AMPI)")
    mcp.add_argument("--url", default=f"http://127.0.0.1:{os.environ.get('AMPI_PORT', '8770')}/mcp",
                     help="MCP endpoint of the running AMPI (default: %(default)s)")
    mcp.add_argument("--data", help="data folder with config.json, for the access token")

    uninstall = sub.add_parser("uninstall", help="remove autostart and shortcuts (keeps your data)")
    uninstall.add_argument("--dry-run", action="store_true")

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
        printers = Config(path).data.get("printers") or []
        wanted = {p.lower() for p in args.printer or []}
        configs = [p for p in printers if p.get("type") in ("moonraker", "bambu", "flashforge", "reprap")
                   and (not wanted or {str(p.get("id", "")).lower(), str(p.get("name", "")).lower()} & wanted)]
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


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(_normalize_argv(sys.argv[1:] if argv is None else argv))
    if args.command == "serve":
        serve(args)
        return
    if args.command == "diagnose":
        sys.exit(diagnose(args))
    if args.command == "token":
        sys.exit(show_token(args))
    if args.command == "mcp":
        sys.exit(mcp_bridge(args))
    if args.command == "plugin-host":
        from .plugin_process.host import main as host_main
        sys.exit(host_main(args.id))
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
