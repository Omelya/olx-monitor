"""Залежності FastAPI: спільний Redis і зібраний з нього `FetchService`.

Той самий підхід, що в `apps/api/app/api/deps.py`: клієнт Redis живе на рівні
модуля (пул лінивий, тому створення на імпорті безпечне), а все інше збирається
поверх нього залежностями — і саме тому тест підмінює `get_redis` і `get_service`
одним рядком `app.dependency_overrides[...]`.
"""

from __future__ import annotations

import logging
import threading
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from redis.asyncio import Redis

from fetcher.cache import ResponseCache
from fetcher.config import settings
from fetcher.ratelimit import DomainRateLimiter
from fetcher.service import FetchService
from fetcher.transport import FlareSolverrTransport, HttpxTransport, Transport

logger = logging.getLogger(__name__)

redis_client: Redis = Redis.from_url(
    settings.redis_url,
    decode_responses=True,
    socket_connect_timeout=5.0,
    health_check_interval=30,
)

#: Рушій один на процес: `httpx.AsyncClient` тримає пул з'єднань, і створювати
#: його на кожен запит означало б новий TLS-хендшейк щоразу — тобто і повільніше,
#: і помітніше для чужого WAF.
_transport: Transport | None = None
#: Лок навколо лінивої ініціалізації — розбір у `get_transport`.
_transport_lock = threading.Lock()


def get_redis() -> Redis:
    """Спільний Redis-клієнт."""
    return redis_client


def get_transport() -> Transport:
    """Спільний рушій. Створюється лінивно, закривається в `lifespan`.

    ⚠️ Лок обов'язковий, і це не перестраховка. Залежність синхронна, тож
    FastAPI виконує її в threadpool — два перші одночасні запити обидва
    побачили б `None` і обидва збудували б `HttpxTransport`. Переможений
    осів би витоком: власний пул з'єднань і власний `ssl.SSLContext`, якого
    вже ніхто не закриє (`close_transport` закрив би лише той, що лишився в
    глобалі).
    """
    global _transport  # один процес — один пул з'єднань
    with _transport_lock:
        if _transport is None:
            _transport = build_transport()
        return _transport


def build_transport() -> Transport:
    """Зібрати рушій, названий конфігом. Єдине місце, де робиться цей вибір.

    🔴 Вибір рушія — це вибір **ціни**, і обидві вітки її називають: легкий
    відповідає за частки секунди й тримає 78 МБ, важкий коштує ~12 с на запит і
    піднімає Chromium на 600+ МБ (виміри #934/#936/#940 — таблиця в докстрінгу
    `fetcher/transport.py`). Тому дефолт `httpx`, а важкий вмикається явно.
    """
    if settings.engine == "flaresolverr":
        if not settings.flaresolverr_url:
            # Падаємо голосно й одразу. Мовчки відкотитись на `httpx` було б
            # гірше за помилку: рушій обрали саме тому, що легкий цю ціль не
            # пробиває, і тихий відкат дав би 403 замість зрозумілої причини.
            raise RuntimeError(
                "FETCHER_ENGINE=flaresolverr, але FETCHER_FLARESOLVERR_URL порожній — "
                "рушію нікуди йти (див. сервіс `flaresolverr` у docker-compose.yml)"
            )
        logger.info(
            "рушій flaresolverr: %s (сесія: %s, таймаут %.0f с)",
            settings.flaresolverr_url,
            "так" if settings.flaresolverr_session else "ні",
            settings.flaresolverr_timeout_seconds,
        )
        return FlareSolverrTransport(
            base_url=settings.flaresolverr_url,
            timeout_seconds=settings.flaresolverr_timeout_seconds,
            max_response_bytes=settings.max_response_bytes,
            use_session=settings.flaresolverr_session,
        )

    return HttpxTransport(
        user_agent=settings.user_agent,
        timeout_seconds=settings.timeout_seconds,
        max_response_bytes=settings.max_response_bytes,
        proxy_url=settings.proxy_url,
    )


async def close_transport() -> None:
    """Закрити пул з'єднань рушія (викликається на shutdown)."""
    global _transport
    with _transport_lock:
        transport, _transport = _transport, None
    if transport is not None:
        await transport.aclose()


RedisDep = Annotated[Redis, Depends(get_redis)]
TransportDep = Annotated[Transport, Depends(get_transport)]


def get_service(redis: RedisDep, transport: TransportDep) -> FetchService:
    """Зібрати сервіс із кеша, черги й рушія."""
    return FetchService(
        cache=ResponseCache(
            redis,
            ttl_seconds=settings.cache_ttl_seconds,
            negative_ttl_seconds=settings.negative_cache_ttl_seconds,
        ),
        limiter=DomainRateLimiter(
            redis,
            min_interval_seconds=settings.min_request_interval_seconds,
            max_wait_seconds=settings.max_queue_wait_seconds,
        ),
        transport=transport,
        max_retries=settings.max_retries,
        backoff_seconds=settings.backoff_seconds,
        backoff_max_seconds=settings.backoff_max_seconds,
    )


ServiceDep = Annotated[FetchService, Depends(get_service)]


async def require_token(
    x_fetcher_token: Annotated[str | None, Header()] = None,
) -> None:
    """Другий рубіж доступу: спільний секрет у заголовку.

    🔴 Саме **другий**. Перший — те, що порт сервісу назовні не публікується
    (`docker-compose.yml`): відкритий `POST /fetch` у світ — це відкритий проксі,
    і жоден токен цього факту не виправить.

    Порожній `FETCHER_AUTH_TOKEN` — штатний стан для стека, де сервіс живе лише
    в мережі `backend`. Заданий — перевіряється на кожному запиті.
    """
    expected = settings.auth_token
    if not expected:
        return
    if x_fetcher_token != expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="невірний або відсутній X-Fetcher-Token",
        )
