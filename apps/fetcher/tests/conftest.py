"""Спільна обв'язка тестів фетчера.

Два рішення, які варто пояснити.

**Redis фальшивий — `fakeredis`.** Та сама причина, що в `apps/api/tests/
conftest.py`: він дає ту саму семантику (включно з TTL і, що тут головне,
виконанням Lua-скриптів), не вимагаючи зовнішнього сервісу. Інстанс свій на
кожен тест — інакше черга, вичерпана одним тестом, ламала б наступний.

**Підставний сервер — справжній, на локальному порту.** §2.6 п. 5 вимагає тест,
який падає, коли сервіс ходить назовні частіше за поріг, і вимога «проти
підставного сервера, а не проти bidfax» у задачі #934 записана прямо. Мок
транспорту тут не годився б: він перевіряв би, що ми правильно викликаємо
власний код, а не що назовні справді пішло N запитів за T секунд. Сервер у
`tests/stand.py` рахує реальні HTTP-звернення і час між ними.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fakeredis.aioredis import FakeRedis

from fetcher.cache import ResponseCache
from fetcher.ratelimit import DomainRateLimiter


@pytest.fixture
async def redis() -> AsyncIterator[FakeRedis]:
    """Свіжий фальшивий Redis на кожен тест."""
    client = FakeRedis(decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
def cache(redis: FakeRedis) -> ResponseCache:
    """Кеш із дефолтними строками: вдале — назавжди, ненайдене — 30 діб."""
    return ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=30 * 24 * 60 * 60)


@pytest.fixture
def limiter(redis: FakeRedis) -> DomainRateLimiter:
    """Черга з інтервалом, придатним для тесту: досить великим, щоб порушення
    було видно, і досить малим, щоб прогін не тривав хвилини."""
    return DomainRateLimiter(redis, min_interval_seconds=0.3, max_wait_seconds=30.0)
