"""Склейка `FetchService`: порядок кроків і поведінка на межах.

Транспорт тут підставний — на відміну від `test_rate_limit.py`, де він
справжній: цей файл перевіряє рішення сервісу, а не фактичну кількість походів
назовні.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fakeredis.aioredis import FakeRedis

from fetcher.cache import ResponseCache
from fetcher.ratelimit import DomainRateLimiter, QueueTimeoutError
from fetcher.service import FetchService
from fetcher.transport import FetchFailedError, FetchResult, Transport


class CountingTransport(Transport):
    """Рушій, який віддає задану послідовність статусів і рахує звернення."""

    def __init__(self, statuses: list[int] | None = None) -> None:
        self.statuses = statuses or [200]
        self.calls = 0

    async def get(self, url: str) -> FetchResult:
        status = self.statuses[min(self.calls, len(self.statuses) - 1)]
        self.calls += 1
        if status == 0:
            raise FetchFailedError("мережа впала")
        return FetchResult(status=status, html=f"<p>{status}</p>", fetched_at=datetime.now(UTC))

    async def aclose(self) -> None:
        return None


def build(
    redis: FakeRedis,
    transport: Transport,
    *,
    interval: float = 0.0,
    max_wait: float = 30.0,
    max_retries: int = 2,
) -> FetchService:
    return FetchService(
        cache=ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=60),
        limiter=DomainRateLimiter(redis, min_interval_seconds=interval, max_wait_seconds=max_wait),
        transport=transport,
        max_retries=max_retries,
        backoff_seconds=0.01,
        backoff_max_seconds=0.05,
    )


async def test_queue_overflow_after_a_paid_request_returns_the_answer(
    redis: FakeRedis,
) -> None:
    """🔴 Якщо чергу переповнив РЕТРАЙ, віддаємо здобуте, а не 429.

    Ситуація реальна: сайт віддав 503, бекоф відсунув слот далі, ніж споживач
    готовий чекати. Відповідь у нас на руках, і за неї вже заплачено запитом до
    чужого сайту. Підняти тут `429` означало б викинути роботу — а повтор
    почався б з нуля й сайт отримав би ті самі запити ще раз.
    """
    transport = CountingTransport([503, 503, 503])
    # ⚠️ Інтервал НЕ нульовий: при нулі `reserve()` віддає слот одразу, не
    # заглядаючи в чергу, тож записане покарання ніхто б не прочитав і
    # переповнення не сталося б узагалі (перша версія цього тесту саме на це
    # й наткнулась — 6 походів назовні замість одного).
    #
    # Бекоф (30 с) свідомо більший за вікно очікування (1 с): після 503 слот
    # відсувається далі, ніж споживач готовий чекати.
    service = FetchService(
        cache=ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=60),
        limiter=DomainRateLimiter(redis, min_interval_seconds=0.5, max_wait_seconds=1.0),
        transport=transport,
        max_retries=5,
        backoff_seconds=30.0,
        backoff_max_seconds=60.0,
    )

    outcome = await service.fetch("https://example.com/flaky")

    assert outcome.status == 503, "мусимо віддати те, що справді отримали"
    assert outcome.cached is False
    assert transport.calls == 1, "другого походу назовні не було"


async def test_queue_overflow_before_any_request_still_raises(redis: FakeRedis) -> None:
    """А ось ДО першого походу переповнена черга — це чесний `QueueTimeoutError`.

    Зворотний бік попереднього тесту: там ми рятували вже оплачену роботу, тут
    рятувати нічого, і мовчки йти назовні повз чергу не можна.
    """
    transport = CountingTransport([200])
    limiter = DomainRateLimiter(redis, min_interval_seconds=30.0, max_wait_seconds=1.0)
    service = FetchService(
        cache=ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=60),
        limiter=limiter,
        transport=transport,
        max_retries=0,
        backoff_seconds=0.01,
        backoff_max_seconds=0.05,
    )

    await limiter.reserve("example.com")  # хвіст на +30 с — вікно вичерпане

    with pytest.raises(QueueTimeoutError):
        await service.fetch("https://example.com/a")
    assert transport.calls == 0, "назовні не ходили жодного разу"


async def test_retry_budget_matches_the_house_clients(redis: FakeRedis) -> None:
    """`max_retries=N` — це 1 початковий запит плюс N повторів.

    Та сама арифметика, що в `app/olx/client.py` і `app/autoria/client.py`:
    два клієнти до чужих продакшенів мають рахувати ввічливість однаково.
    """
    transport = CountingTransport([503])
    service = build(redis, transport, max_retries=2)

    outcome = await service.fetch("https://example.com/always-503")

    assert transport.calls == 3, "1 початковий + 2 повтори"
    assert outcome.attempts == 3
    assert outcome.status == 503, "вичерпані ретраї віддають статус, а не помилку"


async def test_exhausted_network_failure_raises(redis: FakeRedis) -> None:
    """Мережевий збій після всіх спроб — виняток, бо відповіді немає взагалі."""
    transport = CountingTransport([0])
    service = build(redis, transport, max_retries=1)

    with pytest.raises(FetchFailedError):
        await service.fetch("https://example.com/dead")
    assert transport.calls == 2, "1 початковий + 1 повтор"


async def test_retryable_status_is_not_cached(redis: FakeRedis) -> None:
    """Вичерпаний 503 віддається, але в кеш не лягає — інакше збій житиме вічно."""
    transport = CountingTransport([503])
    service = build(redis, transport, max_retries=0)

    await service.fetch("https://example.com/broken")
    assert transport.calls == 1

    await service.fetch("https://example.com/broken")
    assert transport.calls == 2, "503 не мав закешуватись"
