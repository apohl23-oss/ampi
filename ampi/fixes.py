"""The printer settings the AI assistant may propose to change (propose_setting_fix): a fixed list in code, each key
with its own check, for the printer types it belongs to. A proposal only takes effect once the user confirms it,
after a backup; it can be undone for a while.

Addresses, serial numbers, access codes, passwords and API keys are never on the list: a changed address would send
the printer's credentials to another device, and a secret never passes through a model. For the same reason a camera
address may only move to another host while no camera password is saved. A camera address the
assistant proposes must stay in the home network (the printer's own host, a private address or a .local name), and
it is shown masked wherever it appears (confirmation, undo, events), as it may hold a password itself."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .config import MAX_HOURS_BEFORE, camera_host, print_hours_before
from .discovery import clean
from .i18n import N_, tr, tr_marked
from .setup_api import BAMBU_SERIES

FLASHFORGE_MODELS = ("creator5", "creator5pro")
CAMERA_RE = re.compile(r"(?:https?|rtsps?)://[^\s]{1,300}", re.IGNORECASE)
# user=admin_password=x in a path (some IP cameras take their login there)
PATH_SECRET = re.compile(r"(user(?:name)?|pass(?:word|wd)?|pwd|token|key|auth)=([^_&/;?#]+)", re.IGNORECASE)
MAX_NAME = 60
HIDDEN = "<hidden>"

# key: (label for the confirmation, printer types it applies to; None = every type)
FIXABLE: dict[str, tuple[str, tuple[str, ...] | None]] = {
    "name": (N_("display name"), None),
    "camera_url": (N_("camera address"), None),
    "model": (N_("model series"), ("bambu", "flashforge")),
    "port": (N_("port"), ("moonraker", "reprap")),
    "print_hours_before": (N_("print hours before AMPI"), ("bambu", "reprap")),
}


def keys_for(printer_type: str) -> list[str]:
    """The keys the assistant may propose for a printer of this type."""
    return [key for key, (_label, types) in FIXABLE.items() if types is None or printer_type in types]


def label(key: str) -> str:
    return tr_marked(FIXABLE[key][0]) if key in FIXABLE else key


def mask_url(url: str) -> str:
    """A camera address without user name, password, the values of its query or logins in its path."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return HIDDEN
    netloc = parts.netloc
    if "@" in netloc:
        netloc = "***@" + netloc.rsplit("@", 1)[1]
    query = urlencode([(k, "***") for k, _v in parse_qsl(parts.query, keep_blank_values=True)], safe="*")
    return urlunsplit((parts.scheme, netloc, PATH_SECRET.sub(r"\1=***", parts.path), query, ""))


def shown(key: str, value) -> str:
    """A value as the confirmation, the undo bar and the event list show it: camera addresses masked."""
    if value in ("", None):
        return "–"
    return mask_url(str(value)) if key == "camera_url" else str(value)


def in_home_network(url: str, printer_host: str) -> bool:
    """Whether a camera address points at the printer's own host or into the home network."""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host == (printer_host or "").strip().lower() or host.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False                         # a name that resolves who knows where
    # not global: private, loopback, link-local and the shared range a tailnet uses
    return not address.is_global and not address.is_multicast


def _text(value) -> str:
    """A value as one line of text: control and format characters become spaces, spaces collapse."""
    return clean("" if value is None else value, 400)


def check(cfg: dict, key: str, value) -> tuple[object, object]:
    """(value now, new value) for a proposed change of a printer's setting; ValueError when the key is not on the
    list for this printer, the value does not pass its check or nothing would change."""
    kind = str(cfg.get("type") or "")
    if key not in keys_for(kind):
        raise ValueError(tr("This setting cannot be changed by the assistant: {key}. It can change: {keys}.",
                            key=_text(key)[:40], keys=", ".join(keys_for(kind))))
    before = cfg.get(key, "" if key != "print_hours_before" else 0)
    text = _text(value)
    if key == "name":
        new: object = text[:MAX_NAME].strip()        # the settings drop a space the cut left at the end
        if not new:
            raise ValueError(tr("The display name cannot be empty."))
    elif key == "camera_url":
        new = text
        if new and not CAMERA_RE.fullmatch(new):
            raise ValueError(tr("A camera address starts with http://, https:// or rtsp:// (or stays empty)."))
        if "***" in new:                    # the masked address the assistant saw (mask_url)
            raise ValueError(tr("The camera address contains a hidden part (***). Enter it in Settings instead."))
        if new and not in_home_network(new, str(cfg.get("host") or "")):
            # AMPI fetches the image from there (some drivers with the printer's key): never from outside
            raise ValueError(tr("The assistant may only set a camera address in the home network. Enter other "
                                "addresses in Settings."))
        if new and cfg.get("camera_password") and camera_host(new) != camera_host(before):
            # the saved camera password belongs to the camera's host: it would go to the new device with the address
            raise ValueError(tr("The camera's saved password belongs to its current address. Enter the address of "
                                "another camera in Settings, together with its password."))
    elif key == "model":
        new = text.lower().replace(" ", "")
        allowed = BAMBU_SERIES if kind == "bambu" else FLASHFORGE_MODELS
        if new not in allowed:
            raise ValueError(tr("Unknown model series {value}. Possible: {allowed}.", value=text[:20],
                                allowed=", ".join(allowed)))
    elif key == "port":
        try:
            new = int(text)
        except ValueError:
            new = 0
        if not 0 < new < 65536:
            raise ValueError(tr("Invalid port."))
    else:                                   # print_hours_before
        try:
            number = float(text.replace(",", ".")) if text else 0.0
        except ValueError:
            number = -1.0
        if not 0 <= number <= MAX_HOURS_BEFORE:     # NaN fails this too
            raise ValueError(tr("The print hours are a number from 0 to {max}.", max=MAX_HOURS_BEFORE))
        new = print_hours_before(text)
    if new == before:
        raise ValueError(tr("{setting} is {value} already.", setting=label(key), value=shown(key, before)))
    return before, new
