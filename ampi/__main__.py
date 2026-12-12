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
import sys
import webbrowser

from . import __version__

COMMANDS = ("serve", "open", "install", "uninstall")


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

    uninstall = sub.add_parser("uninstall", help="remove autostart and shortcuts (keeps your data)")
    uninstall.add_argument("--dry-run", action="store_true")
    return parser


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
    if not _is_loopback(args.host) and not hub.config.get("server", "access_token"):
        log.warning("The web UI is reachable on the network WITHOUT an access token. Anyone on the network can "
                    "control your printers. Set a token under Settings → Server.")
    url = f"http://{'localhost' if args.host in ('0.0.0.0', '::', '127.0.0.1') else args.host}:{args.port}/"
    log.info("AMPI %s – data in %s – web UI: %s", __version__, folder, url)

    app = create_app(hub)
    if args.open:
        async def _open(_app):
            webbrowser.open(url)
        app.on_startup.append(_open)
    try:
        web.run_app(app, host=args.host, port=args.port, print=None, access_log=None)
    except OSError as exc:
        log.error("Server could not start: %s", exc)
        sys.exit(1)


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(_normalize_argv(sys.argv[1:] if argv is None else argv))
    if args.command == "serve":
        serve(args)
        return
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
