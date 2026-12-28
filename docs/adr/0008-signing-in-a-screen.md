# ADR 0008: Signing in a screen from another device

- Status: proposed
- Date: 2026-12-28

## Context

AMPI on a Raspberry Pi with a 5-inch HDMI touchscreen (800x480) runs headless in a kiosk
(cage + Chromium `--kiosk`, no desktop, phase 9 part G). There is no physical keyboard. Phase 9 part A
gives the page its own on-screen keyboard, which covers typing everywhere *except* one thing: the screen
itself is not signed in yet, and typing a long access token on a touch pad — or reading it off another
device — is exactly the error-prone path the kiosk exists to avoid. Restarting the kiosk browser also
loses the session cookie, so this is not a one-time setup step.

ADR 0006 already solved the mirror problem: a *signed-in* device shows a QR code with AMPI's address and
a short pairing code (`ampi/pairing.py`), and a phone that opens it signs in like after typing the token
(`POST /api/login`, `ampi/web.py`). Phase 9 needs the opposite direction:

- the screen that is **not** signed in asks for a sign-in,
- a device that **is** signed in with full access approves,
- the screen then receives the session — without anyone typing or showing a token anywhere.

Facts that constrain the design (all already true of the existing code):

- A session is a cookie set by the server after a token check (`_set_session`, `ampi/web.py:163`:
  `ampi_session`, HttpOnly, SameSite=Strict, Secure when the page is HTTPS). "Signed in exactly as a
  login does" therefore means: the server sets this same cookie, with the token of the chosen level.
- Only *full* access may hand out sign-ins: monitoring (`read`) tokens cannot pair a phone today
  (`READ_ONLY_DENIED`, `ampi/web.py:76`), and reading the configuration (which holds the tokens) is
  denied to them (line 71). Approving a screen is handing out a sign-in, so the same rule must hold.
- Wrong tokens already slow down through one guard (`TokenGuard`, `ampi/token_guard.py`, used in
  `login()` at `ampi/web.py:357`): 5 free wrong guesses per client, then exponential waits up to 60 s.
  A new guessable secret must count against the same guard, not a second one.
- Pairing codes are 8 characters from a 32-symbol alphabet without I/O/0/1 (`pairing.ALPHABET`,
  `pairing.LENGTH`), displayed `XXXX-XXXX`, compared in constant time. A person reading a code off a
  kiosk screen and typing it on a phone is the same physical act as the pairing flow, so the same
  alphabet and length fit.
- Without an access token AMPI is open locally (`access_level()`, `ampi/web.py:178`). In that mode
  there is nothing to approve and no sign-in screen at all; the feature must not exist, not merely
  be hidden.

## Decision

### A sign-in request the screen does not show

The login screen gets "Sign in from another device". Pressing it creates a **sign-in request** in
memory on the server (`ampi/screen_signin.py`, class `ScreenSignIn`):

- a long random **request id** (`secrets.token_urlsafe(32)`) — the collect-secret. Only the screen
  that asked holds it; only presenting it can collect the session. The server stores only its SHA-256
  hash and compares in constant time (`hmac.compare_digest` on the hex digests, the same `_same`
  pattern as `ampi/web.py:100`).
- a short **code** (same alphabet and length as pairing, displayed `XXXX-XXXX`) — identifies the
  request to the approver. The code alone can *approve* (by a signed-in device) but can never
  *collect* a session.
- the requesting client's address (`_client()`, `ampi/web.py:105`), shown to the approver so they can
  tell *which* screen is asking; creation time and expiry.

Requests live **5 minutes**, are **single-use** (a poll that collects an approval deletes the request
before answering), are limited to **3 concurrent** pending requests server-wide and **1 per client**
(asking again replaces your own), and exist only in memory — a restart forgets them, like a pairing
code (`Pairing.cancel()`, `ampi/pairing.py:55`).

The screen polls (`POST /api/signin-request/poll`, id in the JSON body — never in a URL, so no access
log or proxy log can leak it) every few seconds. `pending` keeps it waiting; `approved` answers with
the level the approver chose and sets the session cookie exactly as a login does (`_set_session` with
the full or the monitoring token); `denied` and `expired`/`unknown` end the wait with a message.
Expiry, denial and a collected approval all delete the request, so every id works at most once.

### Approval needs full access

In Settings -> Phone and notifications ("Sign in a screen ...") — and directly from the QR link below —
a signed-in device sees the pending requests (code, client address, minutes left; **never request ids**)
and can **Approve** (full access to the screen), **Approve monitoring only** (only when a monitoring
token is set), or **Deny**. All three routes are full-access only, enforced twice: the paths are in
`READ_ONLY_DENIED` so a monitoring token gets 403 from the middleware like `/api/pair`, and the handlers
check the level themselves. A wrong code is a guess like any other: it counts against the same
`TokenGuard` as wrong tokens (429 `Retry-After` past the free tries), using the `_too_many`/
`guard.failed`/`guard.succeeded` pattern of `login()`.

If the screen also shows a QR code (made locally with `segno`, as in ADR 0006), it
holds AMPI's address with the short code after `#signin=` — never the request id, never a token. A
signed-in phone that scans it lands with the approval dialog already open and the code filled in; it
still has to tap Approve. A fragment never reaches a server or its log, so the code does not end up
in logs either.

### Nothing exists without an access token

When no access token is set, creating a request answers 404 and the login screen's block stays hidden
(the login screen itself never appears). There is no anonymous approval path to bypass later.

### `ampi token --qr`

`ampi token --qr` prints a terminal QR code for pairing a *phone* (ADR 0006) without putting the token
into it: it reads the access token from the local config (the same file `ampi token` reads), asks the
**running** server for a pairing code (`POST /api/pair` with the token as Bearer — pairing is
full-access only, so the access token is the right credential), and prints the address, the code and
the QR (segno terminal output; without segno, link and code as text). If the server does not answer,
it says so and exits non-zero; it never invents a local code and never prints the token. This exists
because the settings pairing dialog needs a signed-in browser, which a fresh headless install may not
have yet — the terminal is the one place the token is already legitimately shown.

### API

| Route | Does |
|---|---|
| `POST /api/signin-request` | public; body `{"url"}` optional (address the approver's device must reach, cleaned by `pairing.clean_url`). Answers `{id, code, expires_in, link, qr}`; 404 without an access token; 409 when 3 requests are already pending |
| `POST /api/signin-request/poll` | public; body `{"id"}`. Answers `{status: pending\|approved\|denied\|expired}`; on `approved` sets the session cookie of the chosen level and consumes the request |
| `POST /api/signin-request/cancel` | public; body `{"id"}`. Deletes that request; always `{ok: true}` |
| `GET /api/signin-requests` | full access only. The pending requests `{code, client, expires_in}` — no ids |
| `POST /api/signin-requests/approve` | full access only; body `{code, level}`. Wrong code: 401 and a guard strike |
| `POST /api/signin-requests/deny` | full access only; body `{code}` |

The three public routes are added to `PUBLIC_PATHS` (`ampi/web.py:48`); everything else keeps the
normal login requirement. Level resolution at collection time uses the *current* tokens: if the
access token was cleared or the monitoring token deleted between approval and collection, the poll
answers `expired` and sets no cookie.

### Not in this stage

- Approving from a monitoring-only device, approving by typing the code into the login screen of
  another *unsigned* screen (two unsigned screens cannot bootstrap each other), remembering requests
  across restarts, push notification when a screen asks, and any named/registered device list.
  A screen that asks often is expected to start a new request each time; that is the price of
  keeping the state in memory and single-use.

## Threat model

Who we defend against, and what each defence costs:

| Threat | Defence |
|---|---|
| Guessing the short code to approve an attacker's screen | 40-bit code space (32^8), 5-minute life, max 3 live codes, and every wrong approval counts against the existing token guard (exponential waits, 429). Expected work is bounded by the guard, not by the code alone |
| Guessing or stealing the request id to collect a session approved for someone else | The id is 256 bits of `secrets` randomness, stored only as a SHA-256 hash, compared in constant time, sent only in JSON bodies (never URLs/logs), shown nowhere (not in the QR, not in the approval list). Anyone who photographs the kiosk screen holds only the short code, which cannot collect anything |
| A stranger's screen asking and waiting for a careless tap | Requests are capped (3 total, 1 per client) and expire in 5 minutes; the approval dialog shows the requesting client address and must be opened deliberately (or via a QR link the approver chose to scan); approve and deny are explicit buttons, and the dialog text says to approve only a screen you started |
| A monitoring token escalating itself (or a monitoring phone being tricked into handing out full access) | Approval routes are full-access only, enforced by `READ_ONLY_DENIED` *and* an in-handler level check; approving "monitoring only" for a screen requires the approver to already hold full access |
| A photographed/offline code replayed later | Codes identify requests for approval only; requests are single-use, expire, and the collected session is bound to the unguessable id. After collection the code is worthless |
| Approval racing token changes (token rotated or deleted mid-request) | Nothing is minted at approval time; the level is recorded and resolved against the *current* token at collection. Missing token -> `expired`, no cookie |
| Poll/response loss handing out a second session | Collection pops the request from the store *before* the cookie is set in the response — exactly one response ever carries a session for a given id. The accepted cost: a lost response means starting over |
| A hostile screen showing a QR code that leads to another site (phishing for the approval code) | The screen is untrusted by definition: it can draw any QR code it likes, with or without AMPI, so the QR target is no security boundary. AMPI only builds QR codes for its own addresses as a convenience. The defence is on the approving side: approval happens only in AMPI's own page, which shows the requesting client's address and needs an explicit choice of level and a confirmation; a code typed into another site grants nothing |
| Spam: flooding requests to lock out the real user's slot | 1 pending per client + 3 server-wide + 5-minute expiry bound the memory and the lockout window; a flood from one client only replaces its own slot |

Residual risks, accepted: a person who holds a signed-in full-access device can approve anything —
that *is* the capability, same as pairing a phone. Someone standing at the kiosk can see a pending
code if they are fast, but still needs an approver to act within 5 minutes. And the client's address
shown to the approver is only as truthful as `_client()` behind proxies already is elsewhere in AMPI
(a configured reverse proxy makes clients share an identity; that is documented there, not fixed here).

## Consequences

- A touch kiosk signs itself in with no keyboard and no token display, and re-signs-in after a browser
  restart the same way. The pattern is the exact reverse of phone pairing, so users meet one
  mental model (code + QR + explicit approval) instead of two.
- The surface added is small and memory-only: three public routes that mint no session without a
  full-access approval, three full-access routes, one module shaped like `pairing.py`. No config key,
  no file, no migration; deleting the feature is deleting the module and the routes.
- `ampi token --qr` gives headless installs a pairing path that never prints or encodes the token,
  at the cost of requiring the server to be running (which is when pairing is possible anyway).
- The login screen gains a second way in; its security now rests on the approver actually reading
  which client asks. The UI therefore shows the client address and asks for an explicit tap — the
  same "only approve what you started" bargain ADR 0006's QR photo warning already relies on.
