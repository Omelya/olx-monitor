"""Маршрут `POST /fetch`: контракт, коди помилок і межі.

Застосунок справжній, транспорт підставний. Це навмисна відмінність від
`test_rate_limit.py` і `test_cache.py`: там перевірялось, скільки разів ми
насправді сходили назовні, і потрібен був справжній сервер; тут перевіряється
форма відповіді й розкладка помилок, і зайва мережа лише сповільнила б прогін.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import httpx
import pytest
from fakeredis.aioredis import FakeRedis

from fetcher import deps
from fetcher.cache import ResponseCache
from fetcher.config import settings
from fetcher.main import app
from fetcher.ratelimit import DomainRateLimiter
from fetcher.service import FetchService
from fetcher.transport import FetchFailedError, FetchResult, Transport


class StubTransport(Transport):
    """Рушій, який віддає те, що йому сказали, і рахує звернення."""

    def __init__(self, *, status: int = 200, html: str = "<html></html>") -> None:
        self.status = status
        self.html = html
        self.calls: list[str] = []
        self.raises: Exception | None = None

    async def get(self, url: str) -> FetchResult:
        self.calls.append(url)
        if self.raises is not None:
            raise self.raises
        return FetchResult(status=self.status, html=self.html, fetched_at=datetime.now(UTC))

    async def aclose(self) -> None:
        return None


@pytest.fixture
def transport() -> StubTransport:
    return StubTransport()


@pytest.fixture
def client(redis: FakeRedis, transport: StubTransport) -> Iterator[httpx.AsyncClient]:
    """Застосунок з підставленими Redis і рушієм.

    ⚠️ `lifespan` навмисно НЕ запускається (`ASGITransport` його не піднімає):
    інакше кожен тест відкривав би справжній пул до `redis:6379` з конфігу.
    """

    def service_override() -> FetchService:
        return FetchService(
            cache=ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=60),
            limiter=DomainRateLimiter(redis, min_interval_seconds=0.0, max_wait_seconds=5.0),
            transport=transport,
            max_retries=1,
            backoff_seconds=0.01,
            backoff_max_seconds=0.05,
        )

    app.dependency_overrides[deps.get_service] = service_override
    app.dependency_overrides[deps.get_redis] = lambda: redis
    yield httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fetcher")
    app.dependency_overrides.clear()


async def test_fetch_returns_the_contract_from_roadmap(
    client: httpx.AsyncClient, transport: StubTransport
) -> None:
    """§2.6 називає контракт дослівно: `{url}` → `{status, html, fetched_at}`."""
    async with client:
        response = await client.post("/fetch", json={"url": "https://example.com/lot/1"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == 200
    assert body["html"] == "<html></html>"
    assert body["fetched_at"]
    assert body["cached"] is False
    assert body["host"] == "example.com"
    assert transport.calls == ["https://example.com/lot/1"]


async def test_repeat_is_served_from_cache(
    client: httpx.AsyncClient, transport: StubTransport
) -> None:
    """Той самий URL удруге — `cached: true` і жодного нового звернення."""
    async with client:
        await client.post("/fetch", json={"url": "https://example.com/lot/1"})
        second = await client.post("/fetch", json={"url": "https://example.com/lot/1"})

    assert second.json()["cached"] is True
    assert len(transport.calls) == 1


async def test_target_site_status_is_a_body_field_not_an_error(
    client: httpx.AsyncClient, transport: StubTransport
) -> None:
    """403 і 404 від сайту віддаються як `status`, а не як помилка маршруту.

    Споживач має бачити те, що бачили ми: 403 — це «нас упізнали», і
    перетворити його на 502 означало б сховати єдиний симптом, за яким цей
    сервіс узагалі діагностують.
    """
    async with client:
        for status in (403, 404, 500):
            transport.status = status
            response = await client.post(
                "/fetch", json={"url": f"https://example.com/{status}", "force": True}
            )
            assert response.status_code == 200
            assert response.json()["status"] == status


async def test_non_http_url_is_rejected(client: httpx.AsyncClient) -> None:
    """`file://` і подібне — 400. Без хоста немає ключа черги, а отже й ліміту."""
    async with client:
        for url in ("file:///etc/passwd", "ftp://example.com/x", "not-a-url"):
            response = await client.post("/fetch", json={"url": url})
            assert response.status_code == 400, url


async def test_transport_failure_becomes_502(
    client: httpx.AsyncClient, transport: StubTransport
) -> None:
    """Мережевий збій — 502, а не 500: винен не наш сервіс."""
    transport.raises = FetchFailedError("з'єднання розірвано")
    async with client:
        response = await client.post("/fetch", json={"url": "https://example.com/x"})
    assert response.status_code == 502


async def test_queue_overflow_becomes_429_with_retry_after(redis: FakeRedis) -> None:
    """Переповнена черга — 429 з `Retry-After`, а не тихий похід назовні."""
    transport = StubTransport()

    def service_override() -> FetchService:
        return FetchService(
            cache=ResponseCache(redis, ttl_seconds=0, negative_ttl_seconds=60),
            # Інтервал більший за дозволене очікування: другий запит гарантовано
            # не встигає у вікно.
            limiter=DomainRateLimiter(redis, min_interval_seconds=30.0, max_wait_seconds=1.0),
            transport=transport,
            max_retries=0,
            backoff_seconds=0.01,
            backoff_max_seconds=0.05,
        )

    app.dependency_overrides[deps.get_service] = service_override
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fetcher"
        ) as client:
            first = await client.post("/fetch", json={"url": "https://example.com/a"})
            assert first.status_code == 200
            second = await client.post("/fetch", json={"url": "https://example.com/b"})
    finally:
        app.dependency_overrides.clear()

    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1
    assert len(transport.calls) == 1, "другий запит назовні піти не мав"


async def test_token_guards_the_route_when_configured(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Заданий `FETCHER_AUTH_TOKEN` перевіряється на кожному запиті.

    ⚠️ Це ДРУГИЙ рубіж. Перший — те, що порт назовні не публікується
    (`tests/test_compose.py`).
    """
    monkeypatch.setattr(settings, "auth_token", "s3cret")
    async with client:
        without = await client.post("/fetch", json={"url": "https://example.com/a"})
        assert without.status_code == 401

        wrong = await client.post(
            "/fetch",
            json={"url": "https://example.com/a"},
            headers={"X-Fetcher-Token": "wrong-token"},
        )
        assert wrong.status_code == 401

        right = await client.post(
            "/fetch",
            json={"url": "https://example.com/a"},
            headers={"X-Fetcher-Token": "s3cret"},
        )
        assert right.status_code == 200


async def test_empty_token_leaves_the_route_open_inside_the_network(
    client: httpx.AsyncClient,
) -> None:
    """Порожній токен — штатний стан стека, де сервіс живе лише в `backend`."""
    assert settings.auth_token is None
    async with client:
        response = await client.post("/fetch", json={"url": "https://example.com/a"})
    assert response.status_code == 200


async def test_health_reports_the_configured_interval(
    client: httpx.AsyncClient, redis: FakeRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`GET /health` показує поріг частоти — щоб його можна було звірити з живим стеком.

    ⚠️ Redis тут перевіряється через МОДУЛЬНИЙ клієнт, а не через залежність
    (та сама форма, що в `apps/api/app/api/routes/health.py`), тому підміна
    робиться monkeypatch-ем на `fetcher.main.redis_client`. `app.dependency_
    overrides[get_redis]` на цей маршрут НЕ діє — ім'я прив'язане імпортом.
    """
    monkeypatch.setattr("fetcher.main.redis_client", redis)
    async with client:
        response = await client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["redis"] == "ok"
    assert body["engine"] == "httpx"
    assert body["min_request_interval_seconds"] == settings.min_request_interval_seconds


async def test_health_is_503_when_redis_is_down(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без Redis сервіс працює, але деградовано — і каже про це оркестратору."""

    class DeadRedis:
        async def ping(self) -> None:
            raise OSError("connection refused")

    monkeypatch.setattr("fetcher.main.redis_client", DeadRedis())
    async with client:
        response = await client.get("/health")

    assert response.status_code == 503
    assert response.json()["status"] == "degraded"
