"""Async Redis-клієнт (той самий інстанс, що й брокер Celery)."""

from __future__ import annotations

from redis.asyncio import Redis

from app.core.config import settings

#: Пул з'єднань лінивий, тому створювати клієнт на імпорті безпечно.
redis_client: Redis = Redis.from_url(
    settings.redis_url,
    decode_responses=True,
    socket_connect_timeout=settings.health_check_timeout_seconds,
    health_check_interval=30,
)


def get_redis() -> Redis:
    """FastAPI-залежність: спільний Redis-клієнт."""
    return redis_client


async def check_redis(redis: Redis | None = None) -> None:
    """Пінг Redis. Кидає виняток, якщо з'єднання недоступне."""
    client = redis if redis is not None else redis_client
    await client.ping()


async def close_redis() -> None:
    """Закрити пул з'єднань (викликається на shutdown)."""
    await redis_client.aclose()
