# ADR 0006: AMPI on the phone – installable web app with Web Push

- Status: accepted
- Date: 2026-12-22

## Context

AMPI is a web page served by the AMPI server. On a phone it is reached in the home network or, from outside, through
a private network such as Tailscale (`tailscale serve` gives the server an HTTPS address with a valid certificate).
`ampi/web/manifest.webmanifest` already lets a browser add AMPI to the home screen, but there is no service worker:
nothing reaches the phone while the page is closed. Today the only way to get a message on the phone is an outgoing
webhook in the ntfy format and the ntfy app.

A native app (Swift/Kotlin, or a shell around the web page) would need an Apple developer account for anything but
the developer's own devices, a store review, and – for messages while the app is closed – Apple's and Google's push
services with a key that belongs to the project. A self-hosted server cannot use the project's key without a relay
run by the project, which does not fit a local tool.

Web Push (RFC 8030) needs none of that. The browser gets an address at its push service (Apple, Google, Mozilla,
Microsoft) and AMPI sends there itself, end-to-end encrypted (RFC 8291, content coding `aes128gcm` of RFC 8188) and
signed with its own key pair (VAPID, RFC 8292). The push service only forwards; it cannot read the message. Facts:

- A service worker and the Push API need a secure context: HTTPS, or `localhost`. `http://192.168.…` is not one.
- iOS and iPadOS 16.4 and later support Web Push only for a web app added to the home screen, and ask for
  permission only after a tap. Every push must show a notification (`userVisibleOnly`): Safari revokes a
  subscription that keeps receiving pushes without one, Chrome shows a notification of its own instead.
- An encrypted push carries at most 4096 bytes. `TTL` is required; `Urgency` and `Topic` are optional (a newer
  message with the same `Topic` replaces one the push service has not delivered yet).
- The Python standard library has no P-256 elliptic curves and no AES-GCM.

## Decision

### Installable web app

- A service worker `/sw.js` (served from the root, so its scope covers the whole page; a public path like
  `/manifest.webmanifest`). It answers page loads network-first and falls back to the cached page shell, so a phone
  without a connection shows AMPI with its "server not reachable" state instead of a browser error. It never caches
  `/api/…`, the camera or uploads. The cache name carries the AMPI version; a new version replaces the old cache.
- The manifest gets `id` and `scope`; the page links `icon-180.png` as `apple-touch-icon`.
- `app.js` opens a printer from `?printer=<id>`, the address a tapped notification opens.

### Web Push

- New module `ampi/webpush.py` on the library `cryptography` (a new required dependency): VAPID key pair, the
  RFC 8291 encryption, the VAPID token (ES256, valid 12 hours) and sending with aiohttp. About 150 lines of our own
  instead of `pywebpush`, which brings `requests` and blocking calls into the event loop.
- `data/auth/webpush/state.json` (mode 600, like the config) holds the private key, the devices
  `{"id", "label", "endpoint", "p256dh", "auth", "events", "created", "last_ok", "last_error"}` and the address last
  used for pairing. It holds a private key, so it is part of a backup with secrets only (`backup.SECRET_FOLDERS`,
  like `auth/chatgpt`): restoring one keeps the phones, restoring a backup without secrets keeps the current state.
- A device chooses a preset of `webhooks.PRESETS` (`important` by default, `jobs`, `all`). `Hub` hands every event
  record to `push.dispatch(record)` next to `webhooks.dispatch(record)`; sending runs in the background and never
  blocks or fails AMPI. Events AMPI only catches up on after a restart (`catch_up`) are not pushed, as they are not
  announced either: an update would otherwise wake every phone with old news.
- The message: title = printer name, text = the event text, `tag` per printer and kind of event (a newer message on
  the same printer replaces the older one on the screen; alerts and errors keep their own tag), the address to open,
  and the number of printers that need attention for the app badge (`setAppBadge`). No pictures in the first stage:
  a camera picture would need its own authorisation.
- `TTL` 4 hours; `Urgency: high` for `print_error`, `printer_alert`, `vision_alert`, `temp_limit`, `normal` otherwise;
  a `Topic` per printer only for job events, never for alerts.
- Answers of the push service: 201 ok; 404 or 410 removes the device (the browser has dropped the subscription);
  429, 5xx and anything else keep the device and record the error. The text is shortened before sending so the
  message fits one record of 4096 bytes.
- VAPID `sub` is the project address (`https://github.com/apohl23-oss/ampi`), fixed. It is the contact the push
  services see; no address of the user's own is needed.

### Pairing a phone with a QR code

Typing a long access token on a phone is the hard part, and on iOS twice: a web app added to the home screen keeps
its own cookies, apart from Safari's. So the server shows a QR code (made locally with `segno`, a new required
dependency, pure Python):

- It holds the address for the phone and, when AMPI asks for a sign-in, a pairing code after `#pair=` – never the
  token, so a photo of the screen is worth nothing ten minutes later. A fragment never reaches a server or its log.
- The code (`ampi/pairing.py`): 8 characters without I/O/0/1, valid 10 minutes and 3 times (the browser that opened
  the QR code, the home screen app, one more try), one at a time, ended when the dialog closes. It is entered where
  the token is (`POST /api/login`), sets the same session cookie as the token it stands for, and counts against the
  same guard against guessing. It is shown in the dialog as `XXXX-XXXX` for typing it in the home screen app.
- A code for "full access" or "monitoring only" (when a monitoring token is set). Only full access may pair.
- The address: the one used last, else the one `tailscale serve` gives this AMPI (`tailscale serve status --json`,
  read only: a web handler for `/` that forwards to this computer at AMPI's port), else the page's own HTTPS address.
- After the sign-in the phone shows what comes next: add AMPI to the home screen (the steps for iOS, the browser's
  install prompt elsewhere) and switch on notifications.

### API and settings

| Route | Does |
|---|---|
| `GET /api/push` | whether Web Push works on this server, the public key, the devices |
| `POST /api/push/devices` | adds this browser (`endpoint`, `keys`, `label`, `events`) |
| `PATCH /api/push/devices/{id}` | renames it or changes its preset |
| `DELETE /api/push/devices/{id}` | removes it |
| `POST /api/push/devices/{id}/test` | sends a test message |
| `GET /api/pair` | the address to offer, whether AMPI asks for a sign-in and has a monitoring token |
| `POST /api/pair` | a pairing code and the QR code for `{"url", "level"}`; saves the address |
| `DELETE /api/pair` | ends the code |

All need the login like every other `/api/…` route. `/api/pair` needs full access; a phone signed in for monitoring
may still manage push devices (`/api/push/devices…`), as it needs its own subscription. An endpoint must be `https://` on a known push service
(`*.push.apple.com`, `fcm.googleapis.com`, `*.push.services.mozilla.com`, `*.notify.windows.com`), so a
subscription cannot make AMPI post to other addresses; at most 20 devices.

Settings → Notifications & system gets "Phone and notifications": connect a phone (the QR code dialog) and the
devices with their preset, last delivery or error, a test message and removal. The Events tab gets "Notifications on
this device" – there, because a phone signed in for monitoring has no settings: switch on (asks for permission), pick
the preset, send a test message, switch off. When it cannot work, it says why instead of showing a dead switch: no
HTTPS (with the hint to `tailscale serve`), iPhone or iPad not added to the home screen yet (with the steps),
permission denied (where to allow it again).

### Not in this stage

Action buttons in the notification (pause a print from the lock screen: a control command stays behind opening
AMPI, and iOS shows no web notification actions), pictures, widgets, progress on the lock screen, a store app.

## Consequences

- Phones get messages from AMPI with no account at Apple or Google, no relay and no app store; the same works on the
  desktop (Chrome, Edge, Firefox, Safari).
- HTTPS becomes the way to use AMPI on a phone. docs/setup.md explains `tailscale serve` and a reverse proxy with a
  certificate (for example on a Synology); the plain LAN address keeps working for everything but push.
- `cryptography` makes the installers a few MB larger and is watched by the weekly dependency audit; `segno` adds
  little. Without them (an old installation started before `pip install`) AMPI runs on and says what is missing.
- The push services see when a message goes to which device and how large it is, not what it says.
- A native app can come later on top of this: the API, the device list and the presets stay the same.

## Tests

- The encryption against the example in RFC 8291 Appendix A (fixed keys and salt give the exact message).
- The VAPID token verifies with the public key; header and claims as RFC 8292 wants them.
- A browser could decrypt each message (the receiving side written independently in the test).
- The endpoint check, the device limit, renewing a subscription, removing a device on 404/410, keeping it on 429 and
  network errors, the presets, no push for catch-up events, a text shortened to fit 4096 bytes, the state written
  with mode 600 and part of a backup with secrets only.
- Pairing: a code works three times within ten minutes, not after closing the dialog, not for a monitoring sign-in;
  it signs in at the right level and never carries the token; the `tailscale serve` address is found.
- `/sw.js` and the manifest are public, `/api/push/…` and `/api/pair` are not; new texts in both catalogues.
- In the browser: `ampi serve --demo` on `localhost` in Chrome – the service worker registers, the dialog shows the
  QR code, the link with the code signs a signed-out browser in and shows the next steps. Delivery through a real
  push service: on the owner's phone, over the server's HTTPS address.
