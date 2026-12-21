"""Slows down guessing an access token.

Every request that brings a token (the sign-in form, a session cookie, an Authorization header) and matches none is a
guess. A client gets FREE wrong guesses, then waits before each further one: 1 s, 2 s, 4 s … up to MAX_WAIT. Only
different wrong tokens count: a browser with an old cookie or a dashboard with an old token repeats the same one, so it
never locks anybody out, and asking again with a token already found wrong tells nothing new. A client that guesses
nothing for WINDOW seconds starts from zero; a successful sign-in clears it at once. A credential that has already
passed a check (a signed-in browser's cookie) never waits, so several people behind one address keep working while
one of them guesses; only a right token gets onto that list, so it answers nothing about a guess.

AMPI's own tokens are long and random (144 bits and more), so this protects the short ones people choose themselves.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field

FREE = 5                  # wrong tokens a client may try without waiting
WINDOW = 15 * 60          # seconds without a wrong token after which a client starts from zero
MAX_WAIT = 60.0           # the longest wait between two guesses
MAX_CLIENTS = 1000        # memory bound: beyond it the client quiet for longest is forgotten
MAX_REMEMBERED = 64       # wrong tokens remembered per client to recognise repeats
MAX_GOOD = 256            # credentials that passed a check, remembered so they never wait


@dataclass
class _Client:
    wrong: set[str] = field(default_factory=set)
    count: int = 0
    last: float = 0.0     # when it last brought a wrong token
    until: float = 0.0    # no new token is checked before this


class TokenGuard:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._clients: dict[str, _Client] = {}
        self._good: dict[str, None] = {}      # insertion-ordered: the oldest goes first

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()[:32]

    def _entry(self, client: str) -> _Client | None:
        entry = self._clients.get(client)
        now = self._clock()
        if entry and now - entry.last > WINDOW and now >= entry.until:
            del self._clients[client]
            return None
        return entry

    def wait(self, client: str, token: str) -> float:
        """Seconds the client has to wait before this token may be checked; 0 means check it now."""
        entry = self._entry(client)
        if entry is None:
            return 0.0
        digest = self._digest(token)
        if digest in entry.wrong or digest in self._good:
            return 0.0
        return max(0.0, entry.until - self._clock())

    def failed(self, client: str, token: str) -> None:
        entry, now = self._entry(client), self._clock()
        if entry is None:
            if len(self._clients) >= MAX_CLIENTS:     # the one quiet for longest, one that waits only if all do
                del self._clients[min(self._clients, key=lambda c: (self._clients[c].until > now,
                                                                     self._clients[c].last))]
            entry = self._clients[client] = _Client()
        entry.last = now
        digest = self._digest(token)
        if digest in entry.wrong:
            return
        if len(entry.wrong) < MAX_REMEMBERED:
            entry.wrong.add(digest)
        entry.count += 1
        if entry.count > FREE:      # the exponent stays small: 2.0 ** 1024 no longer fits a float
            entry.until = now + min(2.0 ** min(entry.count - FREE - 1, 16), MAX_WAIT)

    def succeeded(self, client: str) -> None:
        self._clients.pop(client, None)

    def valid(self, token: str) -> None:
        """A credential passed a check: it never waits from now on."""
        digest = self._digest(token)
        self._good.pop(digest, None)
        self._good[digest] = None
        if len(self._good) > MAX_GOOD:
            del self._good[next(iter(self._good))]
