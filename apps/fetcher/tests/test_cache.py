"""Кеш: повтор не породжує жодного нового запиту назовні.

🔴 Це критерій 5 місії М100 дослівно — «повторний показ того самого VIN не
породжує жодного нового запиту до bidfax». Досі він виконувався вакуумно (запитів
не було взагалі); з появою цього сервісу його тримає рівно кеш, і тримає його
рівно цей файл.

Перевірка тут така сама за духом, що в `test_rate_limit.py`: рахує **справжній
підставний сервер**, а не лічильник у моці. Питання «чи був похід назовні»
має ставитись тому, хто його побачив би.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fakeredis.aioredis import FakeRedis

from fetcher.cache import CachedPage, ResponseCache, cache_key
from fetcher.ratelimit import DomainRateLimiter
from fetcher.service import FetchService
from fetcher.transport import HttpxTransport
from tests.stand import Stand


def build_service(
    redis: FakeRedis, transport: HttpxTransport, *, negative_ttl: int = 60
) -> FetchService:
    """Сервіс без пауз: цей файл перевіряє кеш, а не чергу."""
    return FetchService(
        cache=ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=negative_ttl),
        limiter=DomainRateLimiter(redis, min_interval_seconds=0.0, max_wait_seconds=5.0),
        transport=transport,
        max_retries=1,
        backoff_seconds=0.01,
        backoff_max_seconds=0.05,
    )


async def test_repeat_costs_no_external_request(redis: FakeRedis) -> None:
    """🔴 Головний тест файлу: п'ять читань того самого URL — один похід назовні."""
    with Stand() as stand:
        async with HttpxTransport(
            user_agent="test", timeout_seconds=10.0, max_response_bytes=1 << 20
        ) as transport:
            service = build_service(redis, transport)
            url = stand.url("/lot/vin-12345")

            first = await service.fetch(url)
            assert first.cached is False
            assert stand.journal.count == 1

            for _ in range(4):
                again = await service.fetch(url)
                assert again.cached is True, "повтор мусив прийти з кеша"
                assert again.html == first.html
                assert again.fetched_at == first.fetched_at

        assert stand.journal.count == 1, (
            f"назовні пішло {stand.journal.count} запитів замість одного — "
            "кеш не тримає критерій 5 М100"
        )


async def test_force_goes_outside_again(redis: FakeRedis) -> None:
    """`force=True` читає назовні — і оновлює кеш."""
    with Stand() as stand:
        async with HttpxTransport(
            user_agent="test", timeout_seconds=10.0, max_response_bytes=1 << 20
        ) as transport:
            service = build_service(redis, transport)
            url = stand.url("/lot/1")

            await service.fetch(url)
            forced = await service.fetch(url, force=True)
            assert forced.cached is False
            assert stand.journal.count == 2

            # Кеш після примусового оновлення віддає СВІЖУ відповідь, а не стару.
            after = await service.fetch(url)
            assert after.cached is True
            assert after.html == forced.html
        assert stand.journal.count == 2


async def test_max_age_makes_stale_entry_a_miss(redis: FakeRedis) -> None:
    """Споживач, якому потрібна свіжість, просить її на запиті.

    Запис фізично лишається в Redis — «протухлість» тут логічна, як двоярусна
    свіжість довідників у `apps/api`.
    """
    cache = ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=60)
    url = "https://example.com/old"
    await cache.set(
        url,
        CachedPage(status=200, html="<old>", fetched_at=datetime.now(UTC) - timedelta(hours=2)),
    )

    assert await cache.get(url) is not None, "без max_age вік не має значення"
    assert await cache.get(url, max_age_seconds=60) is None, "дві години > хвилини"
    assert await cache.get(url, max_age_seconds=3 * 60 * 60) is not None


async def test_not_found_is_cached_negatively(redis: FakeRedis) -> None:
    """404 кешується — і зі своїм, коротшим строком (30 діб за замовчуванням)."""
    cache = ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=1234)
    url = "https://example.com/missing"
    await cache.set(url, CachedPage(status=404, html="", fetched_at=datetime.now(UTC)))

    assert (await cache.get(url)) is not None
    ttl = await redis.ttl(cache_key(url))
    assert 0 < ttl <= 1234, "негативний запис мусить мати власний строк життя"


async def test_success_is_cached_forever(redis: FakeRedis) -> None:
    """Дефолт для вдалої відповіді — назавжди: історія проданого лоту не міняється.

    `-1` у Redis означає «ключ є, строку немає». Саме цього вимагає §2.6, і
    саме це найлегше зламати необережним `setex(..., 0, ...)`.
    """
    cache = ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=60)
    url = "https://example.com/sold-lot"
    await cache.set(url, CachedPage(status=200, html="<p>", fetched_at=datetime.now(UTC)))

    assert await redis.ttl(cache_key(url)) == -1


async def test_transient_failures_are_not_cached(redis: FakeRedis) -> None:
    """5xx, 429 і 403 у кеш не лягають — розбір у докстрінгу `cache.py`.

    403 тут найважливіший: це стан НАШОЇ сторони (IP, відбиток, проксі), а не
    властивість URL. Закешований 403 пережив би заміну проксі й брехав би далі.
    """
    cache = ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=60)
    for status in (403, 429, 500, 502, 503):
        url = f"https://example.com/{status}"
        await cache.set(url, CachedPage(status=status, html="x", fetched_at=datetime.now(UTC)))
        assert await cache.get(url) is None, f"{status} не має потрапляти в кеш"


async def test_corrupted_entry_is_a_miss_not_a_crash(redis: FakeRedis) -> None:
    """Зіпсований запис — промах, а не 500. Форма з `DictionaryService`."""
    cache = ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=60)
    url = "https://example.com/broken"
    await redis.set(cache_key(url), "{зовсім не json")
    assert await cache.get(url) is None


async def test_different_urls_do_not_share_an_entry(redis: FakeRedis) -> None:
    """Ключ рахується з повного URL — параметри запиту входять у нього."""
    cache = ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=60)
    a, b = "https://example.com/p?vin=1", "https://example.com/p?vin=2"
    await cache.set(a, CachedPage(status=200, html="перший", fetched_at=datetime.now(UTC)))

    assert (await cache.get(b)) is None
    cached_a = await cache.get(a)
    assert cached_a is not None
    assert cached_a.html == "перший"


async def test_byte_mode_redis_fails_loudly_instead_of_never_hitting() -> None:
    """Redis без `decode_responses=True` має падати гучно, а не мовчки промахуватись.

    🔴 Тихий вічний промах — найгірший з можливих наслідків: сервіс виглядає
    здоровим, а кожен показ іде назовні, тобто критерій 5 М100 порушується
    непомітно. Краще виняток у логах, ніж трафік у чужий продакшн.
    """
    from fakeredis.aioredis import FakeRedis as RawRedis

    raw = RawRedis(decode_responses=False)
    try:
        cache = ResponseCache(raw, ttl_seconds=0, negative_ttl_seconds=60)
        url = "https://example.com/x"
        await cache.set(url, CachedPage(status=200, html="<p>", fetched_at=datetime.now(UTC)))
        with pytest.raises(TypeError, match="decode_responses"):
            await cache.get(url)
    finally:
        await raw.aclose()
