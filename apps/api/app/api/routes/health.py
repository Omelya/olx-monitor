"""`GET /health` — реальна перевірка залежностей, а не заглушка.

Ендпоінт справді відкриває з'єднання з PostgreSQL і Redis. Якщо хоч одна
залежність недоступна — статус `degraded` і HTTP 503, щоб оркестратор
(Docker healthcheck, балансувальник) бачив проблему.

🔴 **`polling` — окреме поле, і воно НІКОЛИ не впливає на код відповіді.**
Заблокований WAF-ом OLX не означає, що API нездоровий: якби вердикт сторожа
(`app/services/poll_health.py`) потрапив у `components`, 403-я від чужого
сервісу перетворилася б на 503 нашого, docker healthcheck почав би
перезапускати контейнер, і з попередження вийшла б аварія. Тому це поле поруч
із `components`, а не всередині: воно розповідає, а не вирішує.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from time import perf_counter
from typing import Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import check_database, get_session
from app.core.redis import check_redis, get_redis
from app.services.poll_health import PollHealthState, PollHealthStore

logger = logging.getLogger(__name__)

router = APIRouter(tags=["system"])

#: Довгі трейси в HTTP-відповіді не потрібні — вистачить короткої причини.
_MAX_ERROR_LENGTH = 200


class ComponentHealth(BaseModel):
    """Стан однієї зовнішньої залежності."""

    status: Literal["ok", "error"]
    latency_ms: float | None = Field(default=None, description="Час відповіді, мс")
    error: str | None = Field(default=None, description="Причина, якщо status=error")


class PollingHealth(BaseModel):
    """Вердикт сторожа частки успішних походів в OLX — довідково, не діагноз."""

    state: PollHealthState
    success_rate: float | None = Field(default=None, description="Частка успішних, 0…1")
    total: int = Field(description="Скільки слідів проходів було у вікні")
    window_minutes: int
    checked_at: datetime
    changed_at: datetime = Field(description="Відколи стан саме такий")
    stale: bool = Field(description="Сторож давно не оновлював вердикт — йому не можна вірити")


class HealthResponse(BaseModel):
    """Відповідь `GET /health`."""

    status: Literal["ok", "degraded"]
    environment: str
    version: str
    components: dict[str, ComponentHealth]
    #: ⚠️ Не входить у `status` і не міняє код відповіді — див. докстрінг модуля.
    #: `None` — сторож іще не відпрацював або Redis не відповів.
    polling: PollingHealth | None = None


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


async def _polling(redis: Redis) -> PollingHealth | None:
    """Останній вердикт сторожа з Redis. Будь-який збій — `None`, і крапка.

    Читання не має права зіпсувати health: ендпоінт існує, щоб оркестратор знав
    про БД і Redis, а не щоб падати через довідкове поле.
    """
    try:
        health = await PollHealthStore(redis).read()
    except Exception as exc:  # той самий принцип, що й у `_probe`: ловимо все
        logger.warning("не вдалося прочитати стан сторожа опитування: %s", exc)
        return None
    if health is None:
        return None
    return PollingHealth(
        state=health.state,
        success_rate=health.success_rate,
        total=health.total,
        window_minutes=health.window_minutes,
        checked_at=health.checked_at,
        changed_at=health.changed_at,
        stale=health.is_stale(datetime.now(UTC)),
    )


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Стан сервісу та його залежностей",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthResponse}},
)
async def health(
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
) -> HealthResponse:
    """Повертає 200, якщо БД і Redis відповідають, інакше 503."""
    database, redis_health = await asyncio.gather(
        _probe("database", lambda: check_database(session)),
        _probe("redis", lambda: check_redis(redis)),
    )
    components = {"database": database, "redis": redis_health}

    healthy = all(component.status == "ok" for component in components.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status="ok" if healthy else "degraded",
        environment=settings.environment,
        version=settings.app_version,
        components=components,
        # ⚠️ Свідомо ПІСЛЯ того, як код відповіді вже вирішено: щоб зробити
        # заблокований OLX причиною 503, довелося б переписати рядки вище.
        polling=await _polling(redis),
    )
