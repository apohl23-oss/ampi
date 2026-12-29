"""Constants and aiohttp keys shared by the route modules (defined once; re-exported by ampi.web)."""

from __future__ import annotations

from pathlib import Path

from aiohttp import web

from .. import pairing, screen_signin
from ..hub import Hub
from ..token_guard import TokenGuard

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
COOKIE = "ampi_session"
PUBLIC_PATHS = {"/", "/api/login", "/api/logout", "/api/auth", "/manifest.webmanifest", "/favicon.svg", "/sw.js",
                "/api/signin-request", "/api/signin-request/poll", "/api/signin-request/cancel"}
PUBLIC_PREFIXES = ("/static/", "/vision/frame/")   # frames: random one-time addresses for the Obico ML API
SESSION_DAYS = 30          # a browser stays signed in this long after its last visit; the page renews it on start
# Sent with every answer. No foreign page may show AMPI in a frame and trick clicks on it, links to other sites do not
# tell them AMPI's address, and a file is only ever run as the type it is served as.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Content-Security-Policy": "frame-ancestors 'self'",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(self), microphone=(self), geolocation=(), payment=(), usb=()",
}
ACTIONS = ("pause", "resume", "cancel", "heaters_off", "set_temperature", "set_fan", "start_print",
           "reconnect", "disconnect", "emergency_stop", "jog", "home", "extrude", "set_speed", "set_light", "preheat", "set_z_offset",
           "set_auto_off", "set_slot", "skip_objects", "firmware_restart", "calibrate", "apply_calibration",
           "answer_prompt", "run_macro")   # of the device-panel actions the AI only gets the light (at once) and homing (to confirm)

HUB = web.AppKey("hub", Hub)
NETWORK = web.AppKey("network", bool)          # listening on the network, not only on this computer
GUARD = web.AppKey("token_guard", TokenGuard)  # slows down guessing a token
PAIRING = web.AppKey("pairing", pairing.Pairing)   # the code a phone signs in with (ADR 0006)
SCREEN_SIGNIN = web.AppKey("screen_signin", screen_signin.ScreenSignIn)   # signing in a screen (ADR 0008)
# GET requests a monitoring token must not make: the config holds keys, the account list shows e-mail addresses
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")   # what a web page may send to any server, and only reads
READ_ONLY_DENIED = {"/api/config", "/api/tts/voices", "/api/ai/chatgpt",
                    "/api/spools/export",     # the whole library with prices and notes: no monitoring download
                    "/api/backup", "/api/backups",     # all data of this AMPI, and what is kept of it
                    "/api/setup/check", "/api/setup/jobs",     # the setup assistant: for whoever sets AMPI up
                    "/api/cameras/local",     # the cameras on AMPI's computer: for whoever sets up a printer
                    "/api/pair",             # pairing a phone hands out sign-ins: full access only
                    "/api/signin-requests", "/api/signin-requests/approve", "/api/signin-requests/deny"}
READ_ONLY_DENIED_ENDS = ("/storage/download",)  # … nor these: the files on the printers stay with full access
# A phone signed in for monitoring may still get notifications: it manages its own push subscription (ADR 0006)
READ_ONLY_PUSH = "/api/push/devices"
# Tailscale Funnel sets this on every request that comes through it and removes client copies of it
# (tailscale ipn/ipnlocal/serve.go, addTailscaleIdentityHeaders), so it marks an internet request.
FUNNEL_HEADER = "Tailscale-Funnel-Request"
# The access level auth_middleware worked out for a request, once: "full", "read" or "" (handlers read only this)
LEVEL = web.RequestKey("ampi_level", str) if hasattr(web, "RequestKey") else "ampi_level"   # aiohttp < 3.12: a str
_REFUSED_ORIGINS: set[str] = set()     # foreign web pages already named in the log
