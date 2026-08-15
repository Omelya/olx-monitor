"""Примітиви координації воркерів: лок на фільтр, слоти запитів, бекоф.

Redis тут `fakeredis` — семантика `SET NX EX`, `MGET`, `INCR` і TTL у нього та
сама, а зовнішній сервіс для перевірки логіки не потрібен.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fakeredis.aioredis import FakeRedis

from app.core.locks import FilterBackoff, OlxRequestSlot, filter_lock


@pytest.fixture
async def redis() -> AsyncIterator[FakeRedis]:
    client = FakeRedis(decode_responses=True)
    yield client
    await client.aclose()


# ────────────────────────────── лок на фільтр ──────────────────────────────


async def test_second_poll_of_same_filter_does_not_get_the_lock(redis: FakeRedis) -> None:
    first = filter_lock(redis, 7, ttl_seconds=60)
    second = filter_lock(redis, 7, ttl_seconds=60)

    assert await first.acquire() is True
    assert await second.acquire() is False


async def test_lock_is_free_again_after_release(redis: FakeRedis) -> None:
    first = filter_lock(redis, 7, ttl_seconds=60)
    await first.acquire()
    await first.release()

    assert await filter_lock(redis, 7, ttl_seconds=60).acquire() is True


async def test_different_filters_do_not_block_each_other(redis: FakeRedis) -> None:
    assert await filter_lock(redis, 1, ttl_seconds=60).acquire() is True
    assert await filter_lock(redis, 2, ttl_seconds=60).acquire() is True


async def test_release_does_not_touch_a_lock_taken_by_someone_else(redis: FakeRedis) -> None:
    """Прострочений лок міг перехопити інший воркер — знімати його не можна."""
    stale = filter_lock(redis, 7, ttl_seconds=60)
    await stale.acquire()
    await redis.delete(stale.key)  # імітація протухання за TTL
    fresh = filter_lock(redis, 7, ttl_seconds=60)
    await fresh.acquire()

    await stale.release()

    assert await redis.get(fresh.key) is not None
    assert await filter_lock(redis, 7, ttl_seconds=60).acquire() is False


async def test_lock_expires_by_ttl(redis: FakeRedis) -> None:
    lock = filter_lock(redis, 7, ttl_seconds=30)
    await lock.acquire()

    assert 0 < await redis.ttl(lock.key) <= 30


# ───────────────────────── слоти запитів до OLX ─────────────────────────


async def test_slots_cap_concurrent_requests(redis: FakeRedis) -> None:
    slots = [OlxRequestSlot(redis, slots=2, ttl_seconds=60) for _ in range(3)]

    assert await slots[0].acquire() is True
    assert await slots[1].acquire() is True
    # Третій охочий не чекає в черзі, а одразу отримує відмову.
    assert await slots[2].acquire() is False


async def test_released_slot_is_reused(redis: FakeRedis) -> None:
    busy = OlxRequestSlot(redis, slots=1, ttl_seconds=60)
    await busy.acquire()
    await busy.release()

    assert await OlxRequestSlot(redis, slots=1, ttl_seconds=60).acquire() is True


# ──────────────────────────────── бекоф ────────────────────────────────


async def test_failure_pauses_the_filter(redis: FakeRedis) -> None:
    backoff = FilterBackoff(redis, max_delay_seconds=3600)

    delay = await backoff.register_failure(7, base_delay_seconds=300)

    assert delay == 300
    assert await backoff.paused([7, 8]) == {7}


async def test_pause_grows_with_each_failure(redis: FakeRedis) -> None:
    backoff = FilterBackoff(redis, max_delay_seconds=3600)

    delays = [await backoff.register_failure(7, base_delay_seconds=300) for _ in range(3)]

    assert delays == [300, 600, 1200]


async def test_pause_never_exceeds_the_ceiling(redis: FakeRedis) -> None:
    backoff = FilterBackoff(redis, max_delay_seconds=900)

    for _ in range(10):
        delay = await backoff.register_failure(7, base_delay_seconds=300)

    assert delay == 900


async def test_success_forgets_the_failure_streak(redis: FakeRedis) -> None:
    backoff = FilterBackoff(redis, max_delay_seconds=3600)
    await backoff.register_failure(7, base_delay_seconds=300)
    await backoff.register_failure(7, base_delay_seconds=300)

    await backoff.reset(7)

    assert await backoff.paused([7]) == set()
    assert await backoff.register_failure(7, base_delay_seconds=300) == 300


async def test_paused_on_empty_input_makes_no_call(redis: FakeRedis) -> None:
    assert await FilterBackoff(redis, max_delay_seconds=60).paused([]) == set()
