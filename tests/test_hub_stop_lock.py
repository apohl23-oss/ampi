"""Hub.stop() waits for a reload in progress, but not for ever (ADR 0011 transaction, restart after an update)."""

import asyncio

from ampi.hub.common import _held_briefly


def test_the_lock_is_held_for_the_block_and_released_after():
    async def scenario():
        lock = asyncio.Lock()
        async with _held_briefly(lock, 1):
            assert lock.locked()
        assert not lock.locked()

    asyncio.run(scenario())


def test_a_hanging_reload_does_not_keep_stop_waiting():
    async def scenario():
        lock = asyncio.Lock()
        await lock.acquire()                     # a reload whose driver start never returns
        ran = []
        async with _held_briefly(lock, 0.05):
            ran.append(lock.locked())            # the block runs, the lock still belongs to the reload
        assert ran == [True]
        lock.release()                           # stop() did not release what it never took
        assert not lock.locked()

    asyncio.run(scenario())


def test_an_error_in_the_block_releases_the_lock():
    async def scenario():
        lock = asyncio.Lock()
        try:
            async with _held_briefly(lock, 1):
                raise RuntimeError("driver stop failed")
        except RuntimeError:
            pass
        assert not lock.locked()

    asyncio.run(scenario())
