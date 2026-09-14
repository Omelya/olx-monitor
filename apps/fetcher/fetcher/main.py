"""Сервіс М12: читання сторінок, які віддають 403 звичайному HTTP-клієнту.

Окремий сервіс у compose поруч із `api`/`worker`/`bot`/`web`, а не модуль
всередині `api`. Чотири причини перелічені в §2.6 `docs/roadmap.md`; практично
вирішальна — перша: рушій обходу має власний бюджет пам'яті, і всередині `api`
він з'їдає її бюджет (пор. OOM `next dev` під E2E на 8-ГБ вузлі). Який рушій
обрано й чому саме він — у докстрінгу `fetcher/transport.py`.

🔴 **Назовні цей сервіс не стирчить.** Порт у `docker-compose.yml` не
публікується — тільки мережа `backend`. Відкритий `POST /fetch` у світ — це
відкритий проксі, і це не фігура мови: сервіс за задумом ходить куди скажуть.

──────────────────────────── що він робить і чого не робить ───────────────────

Робить: `POST /fetch {url}` → `{status, html, fetched_at}`, з жорстким rate
limit на **домен** (`fetcher/ratelimit.py`) і кешем (`fetcher/cache.py`).

Не робить:
* **не ходить у bidfax** — задача #934 свідомо перевіряється проти власного
  підставного сервера; живе зіткнення це задача 3;
* **не має проксі** — конфіг під них є (`FETCHER_PROXY_URL`), жодного платного
  сервісу не підключено: це витрата, і вона не узгоджена;
* **не перетягує на себе наявних клієнтів** (`app/olx/`, `app/autoria/`,
  `app/mvs/`). §2.6 п. 4 цього хоче, але це окрема робота з власним ризиком —
  вони сьогодні працюють.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Response, status
from redis.exceptions import RedisError

from fetcher.config import settings
from fetcher.deps import ServiceDep, close_transport, redis_client, require_token
from fetcher.ratelimit import QueueTimeoutError
from fetcher.schemas import FetchRequest, FetchResponse, HealthResponse
from fetcher.service import UnsupportedUrlError
from fetcher.transport import FetchFailedError

logger = logging.getLogger(__name__)


def configure_logging() -> None:
    """Логування одним рядком — як у `apps/api/app/core/logging.py`, але без обв'язки."""
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Налаштовує логування на старті й акуратно закриває пули на зупинці."""
    configure_logging()
    logger.info(
        "%s v%s стартує (environment=%s, engine=%s, інтервал на домен=%.1f с)",
        settings.app_name,
        settings.app_version,
        settings.environment,
        settings.engine,
        settings.min_request_interval_seconds,
    )
    if settings.proxy_url:
        logger.info("проксі заданий конфігом")
    yield
    logger.info("Зупинка: закриваємо пули рушія і Redis")
    await close_transport()
    await redis_client.aclose()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "Внутрішній сервіс М12. **Назовні не публікується** — тільки мережа "
        "`backend` (див. `docker-compose.yml`)."
    ),
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
)


@app.post(
    "/fetch",
    response_model=FetchResponse,
    dependencies=[Depends(require_token)],
    summary="Прочитати сторінку — з кеша або назовні",
)
async def fetch(request: FetchRequest, service: ServiceDep) -> FetchResponse:
    """Єдиний змістовний маршрут сервісу.

    Коди відповідей, які походять від **нас**, а не від цільового сайту:

    * `400` — URL, у який сервіс не піде (не http(s) або без хоста);
    * `429` — черга до цього домену довша за дозволене очікування. Це наш
      власний rate limit, а не відмова сайту: `Retry-After` каже, коли
      повернутися;
    * `502` — зовнішній запит не вдався так, що відповіді немає взагалі.

    Статус самого сайту (`403`, `404`, `500`) віддається в тілі як `status`, а
    не перетворюється на помилку: споживач має бачити те, що бачили ми.
    """
    try:
        outcome = await service.fetch(
            request.url,
            max_age_seconds=request.max_age_seconds,
            force=request.force,
        )
    except UnsupportedUrlError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except QueueTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(max(int(exc.wait_seconds), 1))},
        ) from exc
    except FetchFailedError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return FetchResponse(
        status=outcome.status,
        html=outcome.html,
        fetched_at=outcome.fetched_at,
        cached=outcome.cached,
        host=outcome.host,
        waited_seconds=outcome.waited_seconds,
        attempts=outcome.attempts,
    )


@app.get("/health", response_model=HealthResponse, summary="Стан сервісу і Redis")
async def health(response: Response) -> HealthResponse:
    """Чи живий сервіс і чи бачить він Redis.

    ⚠️ Redis перевіряється **напряму через модульний клієнт**, а не через
    залежність — свідомо, і це та сама форма, що в `apps/api/app/api/routes/
    health.py`. Наслідок для тестів той самий і його варто знати наперед: підмінити
    Redis тут можна лише monkeypatch-ем на `fetcher.main.redis_client`, бо ім'я
    прив'язане імпортом.
    """
    redis_state = "ok"
    try:
        await redis_client.ping()
    except (RedisError, OSError) as exc:
        redis_state = "unavailable"
        logger.warning("Redis недоступний: %s", exc)
        # Не 500: сервіс без Redis працює — з процес-локальною чергою й без
        # кеша (розбір у `ratelimit.py`). Але це деградація, і оркестратор має
        # її бачити.
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status="degraded" if redis_state != "ok" else "ok",
        version=settings.app_version,
        engine=settings.engine,
        redis=redis_state,
        min_request_interval_seconds=settings.min_request_interval_seconds,
    )
