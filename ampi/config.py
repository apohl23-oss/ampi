"""Configuration: defaults, loading/saving, masking of secrets."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from . import costs
from .i18n import N_, tr, tr_marked
from .materials import DEFAULT_HOLD_MIN, DEFAULT_MATERIALS, normalize_materials
from .plugins import (CAMERA_LOGIN_KEYS, FIELD_KEY_PATTERN, ID_PATTERN, KEY_PATTERN, RESERVED_FIELD_KEYS,
                      RESERVED_KEYS, RUNTIMES)
from .printer_files import normalize_settings as normalize_storage
from .printers import BUILT_IN as BUILT_IN_DRIVERS
from .storage import read_json, restrict, slugify, write_json

log = logging.getLogger(__name__)

MASK = "********"
SECRET_KEYS = {"access_code", "api_key", "access_token", "read_token", "mcp_token", "password", "secret",
               "obico_token", "camera_password"}
MAX_CAMERA_LOGIN = 128      # characters of a network camera's user name and of its password
THEME_NAMES = ("industrial", "classic", "light", "terminal", "neon", "ai", "lime", "cobalt", "studio")

# The printer types that come with AMPI, as printers.BUILT_IN lists them; anything else that is a key stands for a
# building block (plugins.py).
BUILT_IN_TYPES = tuple(key for _plugin_id, key, *_rest in BUILT_IN_DRIVERS)
MAX_PLUGIN_FIELDS = 30      # extra settings a printer of a building block keeps
MAX_PLUGIN_TEXT = 500       # characters of one such setting

_PLUGIN_ID_RE = re.compile(ID_PATTERN)
_PLUGIN_KEY_RE = re.compile(KEY_PATTERN)
_PLUGIN_FIELD_RE = re.compile(FIELD_KEY_PATTERN)

DEFAULTS: dict[str, Any] = {
    "general": {"language": "auto"},     # "de", "en" or "auto" (AMPI_LANG, the setup language, then the system locale)
    "web": {"theme": ""},     # design for screens that have not chosen one ("" = built-in default)
    # The setup assistant: done = finished or skipped, so it no longer opens by itself (its own routes write this)
    "setup": {"done": False, "skipped": False},
    "printers": [],
    "ai": {
        "enabled": True,
        # order = fallback chain: the first active provider answers, the next one on errors
        "providers": [{"id": "lokal", "name": N_("Local model"), "kind": "openai",
                       "base_url": "http://localhost:8083/v1", "api_key": "", "model": "", "enabled": True,
                       "send_temperature": True, "effort": ""}],
        "timeout_s": 240,
        "temperature": 0.4,
        "max_tokens": 900,
        "use_tools": True,
        "extra_instructions": "",
        # Provider id asked first about an image (camera checks, a look at a camera, label photos, the picture of the
        # report after a print); the other active providers follow in their order. "" = the order of the chain.
        "image_provider": "",
    },
    "tts": {
        # browser = speech output of the browser, openai = /v1/audio/speech, ssh = command on a remote machine,
        # elevenlabs = the ElevenLabs cloud
        "provider": "browser",
        "spell_numbers": True,
        "browser_voice": "",
        "openai": {"base_url": "", "api_key": "", "model": "", "voice": "", "format": "mp3", "extra": {}},
        "elevenlabs": {"api_key": "", "voice_id": "", "model": "eleven_multilingual_v2", "format": "mp3_44100_128",
                       "extra": {}},
        "ssh": {
            "host": "",
            "key_file": "",
            "remote_command": "tts",
            "stdin": "json",          # json = payload with an "input" field; text = plain text
            "payload": {},            # extra fields of the JSON payload (model, reference voice …)
            "timeout_s": 180,
        },
    },
    "stt": {
        # browser = speech recognition of the browser, openai = /v1/audio/transcriptions, ssh = WAV via stdin
        "provider": "browser",
        "language": "",                  # empty = follow the AMPI language
        "openai": {"base_url": "", "api_key": "", "model": ""},
        "elevenlabs": {"api_key": "", "model": "scribe_v2"},
        "ssh": {"host": "", "key_file": "", "remote_command": "stt {lang}", "timeout_s": 120},
    },
    "announce": {
        "enabled": True,
        "speak_chat_replies": True,
        "quiet_hours": {"enabled": False, "start": "22:00", "end": "07:00", "allow_critical": True},
        "events": {
            "print_started": True,
            "print_finished": True,
            "print_paused": True,
            "print_resumed": False,
            "print_cancelled": True,
            "print_error": True,
            "printer_alert": True,
            "vision_alert": True,
            "printer_offline": True,
            "printer_online": False,
            "milestone": True,
            "temp_warning": True,
            "temp_limit": True,
            "heating_idle": True,
            "fan_stalled": True,          # a hotend fan with a tachometer is switched on but does not turn
            "ams_humid": True,            # the humidity in an AMS crossed the limit (rules.ams_humidity)
            "maintenance_due": True,
            "preheat_ready": True,
            "preheat_end": True,
            "calibration_done": True,    # a calibration started in AMPI finished or failed
            "queue_added": False,
            "queue_started": False,
            "queue_next": True,          # a copy is done: somebody has to clear the plate
            "queue_done": True,
            "queue_failed": True,
            "process_alert": True,       # AI watcher: a print makes no progress, a spool runs out
            "print_report": False,       # AI watcher: the report after a print is ready (it is long, so not read out)
            "emergency_stop": True,
        },
    },
    "rules": {
        "offline_after_s": 60,
        "milestones": [50, 90],
        "temp_deviation": {"enabled": True, "delta_c": 15, "after_s": 120, "action": "none"},
        "temp_limit": {"enabled": True, "nozzle_c": 300, "bed_c": 110, "chamber_c": 65,
                       "action": "pause_heaters_off"},
        "heating_idle": {"enabled": True, "after_min": 15, "action": "none"},
        "fan_watch": {"enabled": True, "after_s": 20, "action": "none"},
        "ams_humidity": {"enabled": True, "max_pct": 40},
    },
    # Material profiles for preheating (materials.py); hold_min: keep warm after "ready", then heaters off
    "materials": {"hold_min": DEFAULT_HOLD_MIN, "profiles": copy.deepcopy(DEFAULT_MATERIALS)},
    # access_token: full access; read_token: monitoring only (status, camera, history – no control, no settings)
    # mcp_token: for AI clients, valid only at /mcp (e.g. through Tailscale Funnel); counts like the access token there
    # allowed_origins (only in config.json, optional): further addresses of AMPI's page behind a reverse proxy that
    # changes the Host header, e.g. ["https://ampi.example.org"] (see web._origin_allowed)
    "server": {"access_token": "", "read_token": "", "mcp_token": ""},
    # Outgoing webhooks: {id, name, url, enabled, format: json|ntfy|discord|slack, events: important|jobs|all, secret}
    "webhooks": [],
    # Independent failure detection on the camera images, while a print runs
    "vision": {
        "enabled": False,
        "backend": "ai",          # ai = a vision-capable model of the AI providers; obico = self-hosted Obico ML API
        "interval_s": 120,        # seconds between two checks of one printer (Obico: 10–20, AI: 60 or more)
        "obico_url": "",          # e.g. http://192.168.1.50:3333
        "obico_token": "",        # only if the ML API was started with ML_API_TOKEN
        "frame_url": "",          # how the Obico container reaches AMPI, e.g. http://192.168.1.50:8770
        "sensitivity": 1.0,
        "action": "none",         # none = announce only; pause = also pause the print
    },
    # AI watcher beyond the images (watch.py): the course of every print and a report with suggestions at its end
    "watch": {
        "process": True,          # report a print without progress and a spool that runs out
        "stall_min": 30,          # minutes without progress (at least three times the longest layer so far)
        "low_filament_g": 25,     # grams left on the assigned spool of a slot that prints
        "report": True,           # AI report after every print (needs an active AI provider)
        "report_min_min": 10,     # shorter prints get no report
    },
    # Live camera in the large view (camera.py): images a second of the one feed AMPI keeps open while someone watches
    "camera": {"live_fps": 5},
    # Update check (updater.py): asks GitHub every interval_h hours whether there is something newer
    "updates": {"check": True, "interval_h": 6},
    # Bambu Lab: load the texts of HMS messages and print errors from Bambu Lab when a printer reports one
    "bambu": {"hms_texts": True},
    # Printer storage by printer id: {own_uploads: delete AMPI's upload after its print, cache_days: 0 = keep}.
    # Changed only through /api/printers/{id}/storage/settings, never by saving the settings page.
    "storage": {},
    # Printer building blocks by plugin id: {"<id>": {"enabled": bool}}; one from outside starts switched off.
    # Changed only through /api/plugins/{id}, never by saving the settings page (like storage).
    "plugins": {},
    # Printers locked by the user by printer id: {"reason": str, "since": unix time} – AMPI does not heat, move or start
    # them (policy.py). Changed only through /api/printers/{id}/lock, never by saving the settings page (like storage).
    "locks": {},
    # Print costs of the G-code check (costs.py): prices, currency, VAT and values per printer; empty = demo prices
    "costs": {},
}


def localized_defaults() -> dict[str, Any]:
    """DEFAULTS with the default names in the current language (they are stored that way)."""
    data = copy.deepcopy(DEFAULTS)
    for provider in data["ai"]["providers"]:
        provider["name"] = tr_marked(provider["name"])
    return data


def deep_merge(base: dict, override: dict) -> dict:
    """Fills in missing keys from base; values from override win."""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def make_printer_id(name: str, existing: set[str]) -> str:
    base = slugify(name, "drucker")
    ident, n = base, 2
    while ident in existing:
        ident, n = f"{base}-{n}", n + 1
    return ident


def plugin_key(value, built_ins: tuple[str, ...], fallback: str, reserved: tuple[str, ...] = ()) -> str:
    """A config value naming a building block: a built-in stays, another valid key stays, everything else becomes
    the fallback. A reserved key (plugins.RESERVED_KEYS) can never name a block, so it is junk as well."""
    if value in built_ins:
        return str(value)
    valid = isinstance(value, str) and _PLUGIN_KEY_RE.fullmatch(value) and value not in reserved
    return value if valid else fallback


def printer_type(value) -> str:
    """The type as AMPI stores it: a built-in driver, the key of a printer building block (plugins.py), or
    Moonraker for everything that is neither."""
    return plugin_key(value, BUILT_IN_TYPES, "moonraker")


def keep_plugin_fields(raw: dict, out: dict, reserved: tuple[str, ...] = ()) -> dict:
    """The extra settings a building block keeps: plain values under a sensible key, no key AMPI manages, at most
    MAX_PLUGIN_FIELDS of them. NaN and infinity are no plain values: JSON has no word for them, and the browser
    would refuse the whole settings document."""
    copied = 0
    for key, value in raw.items():
        if copied >= MAX_PLUGIN_FIELDS:
            break
        if key in out or key in reserved or not _PLUGIN_FIELD_RE.fullmatch(str(key)):
            continue
        if isinstance(value, float) and not math.isfinite(value):
            continue
        if isinstance(value, (bool, int, float)) or (isinstance(value, str) and len(value) <= MAX_PLUGIN_TEXT):
            out[key] = value
            copied += 1
    return out


def camera_host(address: Any) -> str:
    """The host a camera address names, in lower case ("" for none): a saved camera password belongs to it."""
    try:
        return (urlsplit(str(address or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def split_camera_login(url: str) -> tuple[str, str, str]:
    """An rtsp:// or rtsps:// address with a login in it: (the address without it, user, password), decoded. Any other
    address comes back as it is, with an empty login (an http:// camera may need its login where it is)."""
    scheme, sep, rest = url.partition("://")      # by hand: a login comes out of a malformed address too
    if not sep or scheme.lower() not in ("rtsp", "rtsps"):
        return url, "", ""
    cut = min((i for i in (rest.find(c) for c in "/?#") if i >= 0), default=len(rest))
    login, at, host = rest[:cut].rpartition("@")
    if not at:
        return url, "", ""
    user, _, password = login.partition(":")
    return f"{scheme}://{host}{rest[cut:]}", unquote(user), unquote(password)


def normalize_printer(p: dict, existing: set[str]) -> dict:
    out = {
        "id": p.get("id") or make_printer_id(p.get("name", ""), existing),
        "name": (p.get("name") or tr("Printer")).strip(),
        "type": printer_type(p.get("type", "moonraker")),
        "enabled": bool(p.get("enabled", True)),
        "host": (p.get("host") or "").strip(),
        "camera_url": (p.get("camera_url") or "").strip(),
    }
    # A network camera's sign-in, apart from its address so that the password is masked like every secret; for
    # every printer type, and only when set (a printer without a network camera stays as it was). A login typed
    # into an rtsp:// address moves here; the fields win over it.
    out["camera_url"], url_user, url_password = split_camera_login(out["camera_url"])
    user = (str(p.get("camera_user") or "").strip() or url_user.strip())[:MAX_CAMERA_LOGIN]
    password = str(p.get("camera_password") or url_password or "")[:MAX_CAMERA_LOGIN]
    if user:
        out["camera_user"] = user
    if password:
        out["camera_password"] = password
    if out["type"] == "moonraker":
        out["port"] = int(p.get("port") or 80)
        out["api_key"] = p.get("api_key", "")
    elif out["type"] == "octoprint":    # OctoPrint over its HTTP API; api_key is a secret (SECRET_KEYS)
        out["port"] = int(p.get("port") or 80)
        out["api_key"] = p.get("api_key", "")
        raw_path = str(p.get("path") or "").strip()
        if any(c in raw_path for c in "?#") or "//" in raw_path or any(c.isspace() for c in raw_path):
            raw_path = ""        # a hand-edited path must not smuggle a query or whitespace into request paths
        out["path"] = "/" + raw_path.strip("/") if raw_path.strip("/") else ""
        if p.get("demo"):       # the OctoPi of the demo search (ampi serve --demo): simulated, nothing is reached
            out["demo"] = True
    elif out["type"] == "prusalink":    # PrusaLink over Digest; password is a secret (SECRET_KEYS)
        out["port"] = int(p.get("port") or 80)
        out["username"] = (str(p.get("username") or "maker").strip() or "maker")[:64]
        out["password"] = p.get("password", "")
        out["serial"] = (p.get("serial") or "").strip()   # from /api/v1/info, for de-duplication like Bambu
    elif out["type"] == "reprap":       # Duet / RepRapFirmware, standalone or SBC mode
        out["port"] = int(p.get("port") or 80)
        out["password"] = p.get("password", "")
    elif out["type"] == "marlin":      # Marlin over USB serial (ADR 0007); explicit Connect only
        out["port"] = str(p.get("port") or "").strip()
        try:
            baud = int(p.get("baud") or 115200)
        except (TypeError, ValueError):
            baud = 115200
        out["baud"] = baud if baud in (115200, 250000) else 115200
        out["allow_unverified_port"] = bool(p.get("allow_unverified_port", False))
        out["thermal_risk_accepted"] = bool(p.get("thermal_risk_accepted", False))
        if p.get("demo"):       # only the seeded demo printer (ampi serve --demo): simulated, no port is opened
            out["demo"] = True
    elif out["type"] == "flashforge":   # Creator 5 / 5 Pro over the LAN API; access_code holds the check code
        out["serial"] = (p.get("serial") or "").strip()
        out["access_code"] = p.get("access_code", "")
        model = (p.get("model") or "").strip().lower()
        out["model"] = model if model in ("creator5", "creator5pro") else "creator5"
        # Sending files as a supervised test (firmware 2.0.2 or later, see flashforge.UPLOAD_LOCKED); off by default
        out["send_test"] = bool(p.get("send_test", False))
    elif out["type"] == "demo":       # simulated printer (ampi serve --demo)
        out["model"] = (p.get("model") or "u1").strip().lower()
        out["scenario"] = p.get("scenario") if p.get("scenario") in ("printing", "alert", "idle") else "idle"
        if p.get("camera") is False:  # a demo printer without a camera (shows the "Add a camera" advice)
            out["camera"] = False
        if p.get("cameras") == 2 and not isinstance(p.get("cameras"), bool):   # two cameras, like an H3C
            out["cameras"] = 2
        try:                          # a spool swap without a tag after this many seconds (demo X1C, off by default)
            swap = float(p.get("spool_swap_s") or 0)
        except (TypeError, ValueError):
            swap = 0.0
        if swap > 0 and math.isfinite(swap):
            out["spool_swap_s"] = swap
    elif out["type"] == "bambu":      # Bambu Lab over the LAN interface; extra settings per model series
        out["serial"] = (p.get("serial") or "").strip()
        out["access_code"] = p.get("access_code", "")
        out["model"] = (p.get("model") or "p1").strip().lower()
        # Bambu firmware only accepts control commands in developer mode; in cloud mode only monitor
        out["control"] = bool(p.get("control", False))
    else:
        # A printer from a building block: its extra settings stay, but only plain values under a sensible key,
        # so an old or hand-edited file cannot keep whatever the plugin form once sent. An empty camera sign-in is
        # no field of the block either.
        keep_plugin_fields(p, out, CAMERA_LOGIN_KEYS)
    if out["type"] in HOURS_BEFORE_TYPES:
        hours = print_hours_before(p.get("print_hours_before"))
        if hours:
            out["print_hours_before"] = hours
    return out


# Printers that report no lifetime print time over the LAN (Bambu Lab, RepRapFirmware): the user enters the hours the
# printer had before AMPI once, and AMPI adds every print it records (Maintenance.print_hours) to them. The demo
# printers keep it too, so that the demo X1C shows it.
HOURS_BEFORE_TYPES = ("bambu", "reprap", "demo")
MAX_HOURS_BEFORE = 1_000_000


def print_hours_before(value: Any) -> float:
    """The entered hours as a number of hours, 0 for anything empty, negative, too large or not a number."""
    try:
        hours = round(float(str(value).replace(",", ".")), 1) if value not in (None, "") else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return hours if 0 < hours <= MAX_HOURS_BEFORE else 0.0


def normalize_plugins(raw: Any) -> dict:
    """The building block settings as they are stored: {"<id>": {"enabled": bool, "runtime": "process" |
    "inprocess"}}, each part optional, everything else dropped.

    Only the plugin endpoints write this section, never the settings page (like storage). A building block
    from outside AMPI stays switched off until a user turns it on."""
    out: dict[str, dict] = {}
    if not isinstance(raw, dict):
        return out
    for plugin_id, choice in raw.items():
        if not isinstance(choice, dict) or not _PLUGIN_ID_RE.fullmatch(str(plugin_id)):
            continue
        kept: dict = {}
        if isinstance(choice.get("enabled"), bool):
            kept["enabled"] = choice["enabled"]
        if choice.get("runtime") in RUNTIMES:
            kept["runtime"] = choice["runtime"]
        if kept:
            out[str(plugin_id)] = kept
    return out


WEBHOOK_FORMATS = ("json", "ntfy", "discord", "slack")
WEBHOOK_EVENTS = ("important", "jobs", "all")


def normalize_webhook(w: dict, existing: set[str]) -> dict:
    name = (w.get("name") or "Webhook").strip()
    ident = w.get("id") or slugify(name, "webhook")
    base, n = ident, 2
    while ident in existing:
        ident, n = f"{base}-{n}", n + 1
    out = {"id": ident, "name": name, "url": (w.get("url") or "").strip(), "enabled": bool(w.get("enabled", True)),
           "format": plugin_key(w.get("format"), WEBHOOK_FORMATS, "json"),
           "events": w.get("events") if w.get("events") in WEBHOOK_EVENTS else "important",
           "secret": w.get("secret", "")}
    # A format from a building block may bring settings of its own; a built-in keeps exactly its fields.
    if out["format"] not in WEBHOOK_FORMATS:
        keep_plugin_fields(w, out, RESERVED_FIELD_KEYS["notify"])
    return out


def normalize_vision(v: dict) -> dict:
    out = dict(v)
    backend = plugin_key(v.get("backend"), ("ai", "obico"), "ai", RESERVED_KEYS["vision"])
    out["backend"] = backend
    out["action"] = v.get("action") if v.get("action") in ("none", "pause") else "none"
    try:
        out["interval_s"] = min(3600, max(10, int(v.get("interval_s") or 120)))
        out["sensitivity"] = min(2.0, max(0.5, float(v.get("sensitivity") or 1.0)))
    except (TypeError, ValueError):
        out["interval_s"], out["sensitivity"] = 120, 1.0
    for key in ("obico_url", "frame_url"):
        out[key] = str(v.get(key) or "").strip().rstrip("/")
    out["enabled"] = bool(v.get("enabled"))
    if backend not in ("ai", "obico"):
        # A backend from a building block keeps its own settings in vision.<key>, filtered like a printer's.
        raw = v.get(backend)
        out[backend] = keep_plugin_fields(raw if isinstance(raw, dict) else {}, {})
    return out


VOICE_PROVIDERS = ("browser", "openai", "ssh", "elevenlabs")


def normalize_voice_section(section: Any, built_ins: tuple[str, ...] = VOICE_PROVIDERS,
                            reserved: tuple[str, ...] = ()) -> dict:
    """A tts/stt section: the provider is a built-in, the key of a voice building block, or the fallback. For a
    non-built-in provider its settings dict is filtered like a printer's extra settings; a built-in section stays
    exactly as it is."""
    out = dict(section) if isinstance(section, dict) else {}
    provider = plugin_key(out.get("provider"), built_ins, "browser", reserved)
    out["provider"] = provider
    if provider not in built_ins:
        raw = out.get(provider)
        out[provider] = keep_plugin_fields(raw if isinstance(raw, dict) else {}, {})
    return out


def normalize_tts(section: Any) -> dict:
    return normalize_voice_section(section, VOICE_PROVIDERS, RESERVED_KEYS["tts"])


def normalize_stt(section: Any) -> dict:
    return normalize_voice_section(section, VOICE_PROVIDERS, RESERVED_KEYS["stt"])


def normalize_watch(v: dict) -> dict:
    def number(key: str, default: int, low: int, high: int) -> int:
        try:
            return min(high, max(low, int(v.get(key) if v.get(key) is not None else default)))
        except (TypeError, ValueError):
            return default
    return {"process": v.get("process", True) is not False, "report": v.get("report", True) is not False,
            "stall_min": number("stall_min", 30, 5, 600), "low_filament_g": number("low_filament_g", 25, 0, 1000),
            "report_min_min": number("report_min_min", 10, 0, 600)}


def normalize_camera(v: dict) -> dict:
    """The live camera setting: live_fps 1–15, default 5 (as the hub and the UI read it)."""
    try:
        fps = int(v.get("live_fps") if v.get("live_fps") is not None else 5)
    except (TypeError, ValueError):
        fps = 5
    return {"live_fps": min(15, max(1, fps))}


PROVIDER_KINDS = ("openai", "anthropic", "chatgpt_plan")   # built-in kinds; anything else is a building block's key
EFFORTS = ("", "none", "low", "medium", "high", "xhigh", "max")      # "none": OpenAI-compatible servers only


def migrate_ai(raw_ai: dict) -> dict:
    """Moves an older configuration with a single server (ai.base_url) into the provider list."""
    if not isinstance(raw_ai, dict) or "providers" in raw_ai or "base_url" not in raw_ai:
        return raw_ai
    ai = {k: v for k, v in raw_ai.items() if k not in ("base_url", "api_key", "model")}
    ai["providers"] = [{"id": "lokal", "name": tr("Local model"), "kind": "openai",
                        "base_url": raw_ai.get("base_url", ""), "api_key": raw_ai.get("api_key", ""),
                        "model": raw_ai.get("model", ""), "enabled": True}]
    return ai


def normalize_provider(p: dict, existing: set[str]) -> dict:
    kind = plugin_key(p.get("kind"), PROVIDER_KINDS, "openai")
    name = (p.get("name") or ("Claude" if kind == "anthropic" else "ChatGPT" if kind == "chatgpt_plan"
                              else tr("AI server"))).strip()
    effort = p.get("effort") if p.get("effort") in EFFORTS else ""
    if kind == "anthropic" and effort == "none":
        effort = ""
    ident = p.get("id") or slugify(name, "ki")
    base, n = ident, 2
    while ident in existing:
        ident, n = f"{base}-{n}", n + 1
    out = {"id": ident, "name": name, "kind": kind, "enabled": bool(p.get("enabled", True))}
    if kind not in PROVIDER_KINDS:
        # A provider from a building block keeps its own settings, filtered like a printer's. Its model, base_url or
        # effort are its own fields, of its own type: the rules of the built-in kinds below do not apply to them.
        return keep_plugin_fields(p, out, RESERVED_FIELD_KEYS["ai"])
    if kind == "chatgpt_plan":
        # Sign in with ChatGPT: a saved account (profile id) and a model slug; no API key and no server address
        out.update({"profile": str(p.get("profile") or "").strip(), "model": str(p.get("model") or "").strip()})
        return out
    out.update({"base_url": (p.get("base_url") or "").strip(), "api_key": p.get("api_key", ""),
                "model": (p.get("model") or "").strip(), "send_temperature": bool(p.get("send_temperature", True)),
                "effort": effort or ("low" if kind == "anthropic" and "effort" not in p else effort)})
    return out


def mask_secrets(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: (MASK if k in SECRET_KEYS and v else mask_secrets(v)) for k, v in data.items()}
    if isinstance(data, list):
        return [mask_secrets(v) for v in data]
    return data


def restore_secrets(new: Any, old: Any) -> Any:
    """Replaces MASK placeholders in new with the stored values from old. A camera password only comes back for the
    same camera host: one saved with a new camera address would go to whatever device that address names. Any other
    secret only comes back while the entry keeps its type: an OctoPrint key must not reach a printer switched to
    Moonraker (both use api_key), nor a PrusaLink password one switched to RepRap (both use password)."""
    if isinstance(new, dict):
        old = old if isinstance(old, dict) else {}
        same_type = new.get("type") == old.get("type") or "type" not in new or "type" not in old
        out = {}
        for k, v in new.items():
            if k in SECRET_KEYS and v == MASK:
                if k == "camera_password":
                    same = camera_host(new.get("camera_url")) == camera_host(old.get("camera_url"))
                else:
                    same = same_type
                out[k] = old.get(k, "") if same else ""
            else:
                out[k] = restore_secrets(v, old.get(k))
        return out
    if isinstance(new, list):
        by_id = {}
        if isinstance(old, list):
            by_id = {x.get("id"): x for x in old if isinstance(x, dict) and x.get("id")}
        return [restore_secrets(x, by_id.get(x.get("id")) if isinstance(x, dict) else None) for x in new]
    return new


MAX_LOCK_REASON = 200


def normalize_locks(raw, printers: set[str]) -> dict:
    """The printer locks: {printer id: {"reason": str, "since": float}}, only for printers that exist."""
    out: dict[str, dict] = {}
    for pid, lock in (raw.items() if isinstance(raw, dict) else []):
        if pid not in printers or not isinstance(lock, dict):
            continue
        reason = " ".join(str(lock.get("reason") or "").split())[:MAX_LOCK_REASON]
        try:
            since = float(lock.get("since") or 0)
        except (TypeError, ValueError):
            since = 0.0
        if not math.isfinite(since):     # NaN or infinity: JSON cannot carry it to the browser
            since = 0.0
        out[pid] = {"reason": reason, "since": since}
    return out


# Sections with routes of their own: PUT /api/config drops them (a settings page opened earlier holds old values), so
# they are not part of the revision either – changing one never makes a settings page's save stale.
OWN_ROUTE_SECTIONS = ("storage", "plugins", "locks", "setup")


class Config:
    def __init__(self, path: Path, create: bool = True):
        self.path = path
        self.data = self._normalize(read_json(path, {}))
        self.listeners: list[Callable[[], None]] = []    # called after every update, e.g. to tell the open pages
        if not create:                   # read-only use (ampi config get): never create or chmod the file
            return
        if not path.exists():
            write_json(path, self.data, private=True)
        elif restrict(path):             # older AMPI versions saved it readable for everyone on the machine
            log.info("%s was readable for other users; it is now readable for its owner only.", path)

    def _normalize(self, raw: dict) -> dict:
        raw = dict(raw) if isinstance(raw, dict) else {}
        if "ai" in raw:
            raw["ai"] = migrate_ai(raw["ai"])
        data = deep_merge(localized_defaults(), raw)
        known: set[str] = set()
        providers = []
        for p in data["ai"].get("providers") or []:
            if isinstance(p, dict):
                norm = normalize_provider(p, known)
                known.add(norm["id"])
                providers.append(norm)
        data["ai"]["providers"] = providers
        image = str(data["ai"].get("image_provider") or "")
        data["ai"]["image_provider"] = image if image in known else ""    # a removed provider: the chain again
        seen: set[str] = set()
        printers = []
        for p in data.get("printers") or []:
            if not isinstance(p, dict):
                continue
            norm = normalize_printer(p, seen)
            if norm["id"] in seen:
                norm["id"] = make_printer_id(norm["name"], seen)
            seen.add(norm["id"])
            printers.append(norm)
        data["printers"] = printers
        hooks: list[dict] = []
        for w in data.get("webhooks") or []:
            if isinstance(w, dict):
                hooks.append(normalize_webhook(w, {h["id"] for h in hooks}))
        data["webhooks"] = hooks
        data["vision"] = normalize_vision(data.get("vision") or {})
        data["tts"] = normalize_tts(data.get("tts"))
        data["stt"] = normalize_stt(data.get("stt"))
        data["watch"] = normalize_watch(data.get("watch") if isinstance(data.get("watch"), dict) else {})
        data["camera"] = normalize_camera(data.get("camera") if isinstance(data.get("camera"), dict) else {})
        data["materials"] = normalize_materials(data.get("materials") or {})
        bambu = data.get("bambu") if isinstance(data.get("bambu"), dict) else {}
        data["bambu"] = {"hms_texts": bambu.get("hms_texts", True) is not False}
        storage = data.get("storage") if isinstance(data.get("storage"), dict) else {}
        data["storage"] = {pid: normalize_storage(v) for pid, v in storage.items() if pid in seen}
        data["locks"] = normalize_locks(data.get("locks"), seen)
        data["plugins"] = normalize_plugins(data.get("plugins"))   # building block switches, see plugins.py
        data["costs"] = costs.normalize(data.get("costs"))
        setup = data.get("setup") if isinstance(data.get("setup"), dict) else {}
        data["setup"] = {"done": setup.get("done") is True, "skipped": setup.get("skipped") is True}
        web_theme = data.get("web") if isinstance(data.get("web"), dict) else {}
        data["web"] = {"theme": web_theme.get("theme") if web_theme.get("theme") in THEME_NAMES else ""}
        return data

    def get(self, *keys: str, default: Any = None) -> Any:
        cur: Any = self.data
        for k in keys:
            if not isinstance(cur, dict) or k not in cur:
                return default
            cur = cur[k]
        return cur

    def public(self) -> dict:
        return mask_secrets(self.data)

    @property
    def revision(self) -> str:
        """A fingerprint of the saved settings. A settings page sends back the one it loaded, so the server can
        refuse a save that would overwrite what somebody else saved in the meantime. Taken from the content, it
        stays the same across restarts and does not change when nothing did."""
        page = {k: v for k, v in self.data.items() if k not in OWN_ROUTE_SECTIONS}
        text = json.dumps(page, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    @property
    def revision_full(self) -> str:
        """Like ``revision`` but covering every section, own-route ones included. Only the local
        ``ampi config`` CLI asks for it (through its header), so a save that targets an own-route
        section (e.g. ``setup.done``) is refused as stale when that section changed in the meantime."""
        text = json.dumps(self.data, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    def update(self, incoming: dict) -> dict:
        before = self.revision
        merged = restore_secrets(incoming, self.data)
        # Replace whole sections so that deleted printers really disappear.
        new = copy.deepcopy(self.data)
        for key, value in merged.items():
            if key in DEFAULTS:
                new[key] = value
        if isinstance(merged.get("costs"), dict):
            # Print costs: a section with only some keys (a script, an older page) changes only those keys
            new["costs"] = costs.normalize(merged["costs"], self.data.get("costs"))
        self.data = self._normalize(new)
        write_json(self.path, self.data, private=True)
        for listener in list(self.listeners) if self.revision != before else []:   # only news is news
            try:
                listener()
            except Exception:            # telling others may not undo a save that worked
                log.exception("Settings listener failed")
        return self.data

    def printer(self, printer_id: str) -> dict | None:
        return next((p for p in self.data["printers"] if p["id"] == printer_id), None)
