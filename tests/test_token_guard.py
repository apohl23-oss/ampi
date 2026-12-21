"""The token guard: free guesses, then a growing wait; repeats of one wrong token never count."""

import pytest

from ampi import token_guard
from ampi.token_guard import FREE, MAX_WAIT, WINDOW, TokenGuard


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


def _guess(guard, client, n, start=0):
    for i in range(start, start + n):
        guard.failed(client, f"wrong-{i}")


def test_free_guesses_then_a_wait_that_doubles_up_to_the_limit(clock):
    guard = TokenGuard(clock)
    _guess(guard, "a", FREE)
    assert guard.wait("a", "next") == 0
    waits = []
    for i in range(FREE, FREE + 9):
        guard.failed("a", f"wrong-{i}")
        waits.append(guard.wait("a", "next"))
        clock.now += waits[-1]               # the client waits as asked, then guesses again
    assert waits == [1, 2, 4, 8, 16, 32, MAX_WAIT, MAX_WAIT, MAX_WAIT]


def test_the_same_wrong_token_never_makes_anybody_wait(clock):
    """A browser with an old cookie or a dashboard with an old token repeats the same one."""
    guard = TokenGuard(clock)
    for _ in range(100):
        guard.failed("a", "old-token")
    assert guard.wait("a", "the-right-one") == 0


def test_a_token_already_found_wrong_is_answered_at_once_while_waiting(clock):
    guard = TokenGuard(clock)
    _guess(guard, "a", FREE + 3)
    assert guard.wait("a", "new") > 0
    assert guard.wait("a", "wrong-0") == 0   # tells the client nothing it does not know


def test_clients_are_counted_apart(clock):
    guard = TokenGuard(clock)
    _guess(guard, "a", FREE + 2)
    assert guard.wait("a", "x") > 0
    assert guard.wait("b", "x") == 0


def test_a_quiet_client_starts_from_zero(clock):
    guard = TokenGuard(clock)
    _guess(guard, "a", FREE + 6)
    clock.now += WINDOW + MAX_WAIT + 1
    assert guard.wait("a", "x") == 0
    _guess(guard, "a", FREE, start=100)
    assert guard.wait("a", "x") == 0         # the free guesses are back


def test_a_successful_sign_in_clears_the_client(clock):
    guard = TokenGuard(clock)
    _guess(guard, "a", FREE + 2)
    guard.succeeded("a")
    assert guard.wait("a", "x") == 0


def test_memory_stays_bounded(clock, monkeypatch):
    monkeypatch.setattr(token_guard, "MAX_CLIENTS", 3)
    guard = TokenGuard(clock)
    for name in ("a", "b", "c", "d"):
        clock.now += 1
        guard.failed(name, "x")
    assert set(guard._clients) == {"b", "c", "d"}     # the client quiet for longest went


def test_a_patient_guesser_does_not_overflow_the_wait(clock):
    """2.0 ** 1024 does not fit a float: without a bound the 1030th wrong token raised and ended the wait."""
    guard = TokenGuard(clock)
    for i in range(1100):
        guard.failed("a", f"wrong-{i}")
        clock.now += guard.wait("a", "next")
    guard.failed("a", "one-more")
    assert guard.wait("a", "next") == MAX_WAIT


def test_a_credential_that_passed_never_waits(clock):
    """Several people behind one address: the signed-in ones keep working while one of them guesses."""
    guard = TokenGuard(clock)
    guard.valid("cookie-of-a-signed-in-browser")
    _guess(guard, "shared", FREE + 3)
    assert guard.wait("shared", "cookie-of-a-signed-in-browser") == 0
    assert guard.wait("shared", "a-new-guess") > 0


def test_remembered_credentials_stay_bounded(clock, monkeypatch):
    monkeypatch.setattr(token_guard, "MAX_GOOD", 2)
    guard = TokenGuard(clock)
    for token in ("a", "b", "a", "c"):         # "a" again: it moves to the end and outlives "b"
        guard.valid(token)
    _guess(guard, "x", FREE + 2)
    assert [guard.wait("x", t) == 0 for t in ("a", "b", "c")] == [True, False, True]


def test_memory_bound_forgets_a_waiting_client_last(clock, monkeypatch):
    monkeypatch.setattr(token_guard, "MAX_CLIENTS", 2)
    guard = TokenGuard(clock)
    _guess(guard, "waiting", FREE + 3)         # quiet for longest, but still waiting
    clock.now += 1
    guard.failed("quiet", "x")
    clock.now += 1
    guard.failed("new", "x")
    assert set(guard._clients) == {"waiting", "new"}
