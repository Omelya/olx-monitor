"""`GET /health` — реальна перевірка залежностей, а не заглушка.

Ендпоінт справді відкриває з'єднання з PostgreSQL і Redis. Якщо хоч одна
залежність недоступна — статус `degraded` і HTTP 503, щоб оркестратор
(Docker healthcheck, балансувальник) бачив проблему.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from time import perf_counter
from typing import Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.db import check_database
from app.core.redis import check_redis

logger = logging.getLogger(__name__)

router = APIRouter(tags=["system"])

#: Довгі трейси в HTTP-відповіді не потрібні — вистачить короткої причини.
_MAX_ERROR_LENGTH = 200


class ComponentHealth(BaseModel):
    """Стан однієї зовнішньої залежності."""

    status: Literal["ok", "error"]
    latency_ms: float | None = Field(default=None, description="Час відповіді, мс")
    error: str | None = Field(default=None, description="Причина, якщо status=error")


class HealthResponse(BaseModel):
    """Відповідь `GET /health`."""

    status: Literal["ok", "degraded"]
    environment: str
    version: str
    components: dict[str, ComponentHealth]


async def _probe(name: str, check: Callable[[], Awaitable[None]]) -> ComponentHealth:
    started = perf_counter()
    try:
        async with asyncio.timeout(settings.health_check_timeout_seconds):
            await check()
    except Exception as exc:  # health не має падати сам — ловимо все
        reason = f"{type(exc).__name__}: {exc}".strip()[:_MAX_ERROR_LENGTH]
        logger.warning("healthcheck '%s' не пройшов: %s", name, reason)
        return ComponentHealth(status="error", error=reason)
    elapsed_ms = round((perf_counter() - started) * 1000, 2)
    return ComponentHealth(status="ok", latency_ms=elapsed_ms)


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Стан сервісу та його залежностей",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthResponse}},
)
async def health(response: Response) -> HealthResponse:
    """Повертає 200, якщо БД і Redis відповідають, інакше 503."""
    database, redis = await asyncio.gather(
        _probe("database", check_database),
        _probe("redis", check_redis),
    )
    components = {"database": database, "redis": redis}

    healthy = all(component.status == "ok" for component in components.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status="ok" if healthy else "degraded",
        environment=settings.environment,
        version=settings.app_version,
        components=components,
    )
