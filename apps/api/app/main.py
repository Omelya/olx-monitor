"""Точка входу FastAPI-застосунку."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute

from app.api.router import api_router
from app.core.config import settings
from app.core.db import dispose_engine
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.redis import close_redis

logger = logging.getLogger(__name__)

#: Описи тегів у Swagger. Фронтенд наступної задачі генерує клієнт саме з цієї
#: схеми, тому теги — це ще й імена майбутніх модулів клієнта.
OPENAPI_TAGS = [
    {"name": "system", "description": "Службові ендпоінти: стан сервісу та залежностей."},
    {
        "name": "auth",
        "description": (
            "Реєстрація, вхід, оновлення й відкликання токенів. "
            "Автентифікація — JWT у заголовку `Authorization: Bearer <access_token>`."
        ),
    },
    {"name": "users", "description": "Профіль поточного користувача."},
    {
        "name": "mfa",
        "description": (
            "Двофакторна автентифікація власного акаунта: підключення, підтвердження, "
            "коди відновлення, вимикання. **Опційна для звичайних людей і обов'язкова "
            "для адміністраторів** — адмінські маршрути без неї відповідають `403 "
            "admin_mfa_required` і ведуть саме сюди. Самі ці маршрути за адмінським "
            "гейтом не ховаються, інакше вийшло б замкнене коло."
        ),
    },
    {
        "name": "filters",
        "description": (
            "Пошукові запити, поставлені на моніторинг. Користувач бачить і змінює "
            "**тільки свої** фільтри; чужі — 404."
        ),
    },
    {
        "name": "watches",
        "description": (
            "Стеження за **конкретними оголошеннями**: людина вставляє посилання й "
            "отримує сповіщення про зміну ціни, правку опису чи зняття з публікації. "
            "Сусід фільтра, а не його режим: фільтр приносить те, що з'явилося, "
            "стеження — те, що сталося з уже знайденим. Ізоляція та сама: чуже "
            "стеження — 404."
        ),
    },
    {
        "name": "listings",
        "description": (
            "Питання про конкретне знайдене оголошення. Поки одне: чи ця ціна вища "
            "чи нижча за типову для свого сегмента — категорії в тому самому місті. "
            "Видно лише свої оголошення: ті, що знайшов фільтр або за якими стежать."
        ),
    },
    {
        "name": "channels",
        "description": (
            "Канали доставки сповіщень і прив'язка Telegram. Ізоляція така сама, "
            "як у фільтрах: чужий канал — 404."
        ),
    },
    {
        "name": "notifications",
        "description": (
            "Історія сповіщень: що надсилали, чим закінчилася доставка і що з тим "
            "оголошенням стало потім — ще продається, зникло чи змінилася ціна."
        ),
    },
    {
        "name": "plans",
        "description": (
            "Сітка тарифів: обидва тарифи з їхніми лімітами. **Єдиний публічний "
            "довідник** — це прайс-лист, і його видно **до** реєстрації. Числа "
            "**свого** тарифу клієнт бере з `GET /me`, а не тлумачить назву тарифу "
            "через цю сітку."
        ),
    },
    {
        "name": "admin",
        "description": (
            "Дії адміністратора сервісу над **чужими** акаунтами. Стоять за "
            "роллю `users.role` (`superadmin`, а для читання метрик і модерації — "
            "ще й `moderator`); усім іншим — `403 admin_required`, однаковий для "
            "існуючого й неіснуючого користувача **і для модератора, якому "
            "забракло рівня**, щоб маршрути не стали оракулом ні по чужих "
            "акаунтах, ні по власних правах. Ролі жодним маршрутом поки **не "
            "видаються** — першого суперадміна заводять скриптом на сервері "
            "(`scripts/grant_role.py`)."
        ),
    },
    {
        "name": "dictionaries",
        "description": (
            "Довідники OLX для форми фільтра: області → міста → райони і дерево "
            "категорій. Проксі через наш бекенд, бо з браузера OLX недосяжний "
            "(CORS + WAF). Дані кешуються надовго, при недоступному OLX віддається "
            "протухлий кеш або закомічений снімок."
        ),
    },
]

API_DESCRIPTION = """
Бекенд сервісу моніторингу оголошень OLX.

### Автентифікація

1. `POST /auth/register` — створити обліковий запис.
2. `POST /auth/login` — отримати пару токенів.
3. Додавати `Authorization: Bearer <access_token>` до кожного запиту.
4. Коли access протух — `POST /auth/refresh` (він **ротує** пару: старий refresh гасне).
5. `POST /auth/logout` — відкликати токени.

### Формат помилок

Будь-яка невдала відповідь має один конверт — з машиночитним `code`, на який
можна робити `switch`, не парсячи текст:

```json
{"error": {"code": "filter_not_found", "message": "Фільтр не знайдено", "details": null}}
```
"""


def custom_operation_id(route: APIRoute) -> str:
    """Ім'я операції = ім'я функції-обробника.

    Дефолтне ім'я FastAPI (`read_me__me_get`) перетворюється у згенерованому
    клієнті на такий самий нечитабельний метод.
    """
    return route.name


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Налаштовує логування на старті й акуратно закриває пули на зупинці."""
    configure_logging()
    logger.info(
        "%s v%s стартує (environment=%s)",
        settings.app_name,
        settings.app_version,
        settings.environment,
    )
    yield
    logger.info("Зупинка: закриваємо з'єднання з БД і Redis")
    await dispose_engine()
    await close_redis()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=API_DESCRIPTION,
    openapi_tags=OPENAPI_TAGS,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
    openapi_url="/openapi.json",
    generate_unique_id_function=custom_operation_id,
)

register_exception_handlers(app)

# Origin-и фронтенду беруться з env (CORS_ORIGINS), а не хардкодяться.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.get("/", tags=["system"], summary="Службова інформація про сервіс")
async def root() -> dict[str, str]:
    """Мінімальний ендпоінт, щоб швидко впевнитись, що сервіс відповідає."""
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment,
        "docs": "/docs",
    }
