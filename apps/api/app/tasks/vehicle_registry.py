"""Celery-задача періодичного імпорту реєстру МВС «Відомості про ТЗ та їх власників».

Логіка — у `app/services/vehicle_registry_import.py`; тут лише координація,
якої в сервісі бути не повинно: **вибір року на цей тік** і **лок на прохід**
(Redis, TTL), щоб два воркери не взялися качати той самий рік одночасно. Та
сама конструкція, що в `app/tasks/price_aggregates.py`.

🔴 **Лок тут важить більше, ніж у сусідів.** У них подвійний прохід коштує
зайвий `SELECT`; тут — **50–115 МБ трафіку й мільйони `INSERT`** дарма. Тому
TTL локу міряється годинами (`MVS_IMPORT_LOCK_TTL_SECONDS`), а не десятьма
хвилинами, як у решти задач: лок мусить пережити найдовший рік, інакше він
протухне посеред роботи й другий воркер почне качати той самий файл поверх.

Один рік за тік
───────────────
Задача бере **рівно один рік** (`select_pending_year`) і виходить. Це відповідь
одразу на три біди, які інакше з'їли б перше наповнення:

* `task_time_limit=600` у `app/worker.py:60` уб'є задачу, що качає всі шість
  років, — і вбиватиме щоразу, тобто 2021-й не заллється ніколи;
* після падіння наступний тік бере наступний незалитий рік, а не починає все
  з початку;
* місячний ритм не має значення для наповнення: доки є незалиті роки, кожен
  тік просувається на один. Шість тіків — шість місяців, і це надто повільно,
  тому **на час наповнення** період ставлять коротшим (`MVS_IMPORT_INTERVAL_SECONDS`
  у `.env`), а після — повертають місячний.

⚠️ **Час на задачу задано явно.** Спільний `task_time_limit=600` розрахований
на опитування фільтра — «кілька сторінок із ретраями». Рік реєстру — це
десятки хвилин, тож задача перебиває обидві межі власними
(`soft_time_limit`/`time_limit` з налаштувань). М'яка межа приходить винятком
усередину задачі, і Python встигає зняти лок і прибрати тимчасовий ZIP; жорстка
(на годину більша) — це вже страховка від зависання в C-коді.

Мережа тут є, але слот запиту в OLX не береться: це інший хост, і межа
одночасності OLX до нього не стосується.

Чого тут ще немає
─────────────────
⚠️ **Другої задачі — на реєстр розшуку (`stolen_vehicles`, `CarsWanted.json`)
— у цьому модулі немає, бо немає й сервісу, який вона мала б викликати.** У
гілці лежить лише модель (`app/models/stolen_vehicle.py`) і міграція; коду, що
качає й розбирає той набір, не існує (перевірено пошуком по `app/`). Задача
без сервісу була б порожньою обгорткою, тому її тут навмисно не заведено.

Коли сервіс з'явиться, місце для неї вже підготовлене й вимагає трьох дрібниць,
а не проєктування: свій ключ локу поруч із `REGISTRY_IMPORT_LOCK_KEY`, свої
`*_interval_seconds`/`*_lock_ttl_seconds` у `settings` і запис у `beat_schedule`.
Ритм для неї — **раз на добу**: набір оновлюється частіше за добу, але файл
цілий (35 МБ, 79 тис. записів) і перебудовується зі знімка повністю, тобто
частіший тік коштував би трафік, а давав би години свіжості на сигналі, де
мірою є доба. Межі часу їй не потрібні: 35 МБ у спільні 600 с укладаються.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from app.core.config import settings
from app.core.db import session_factory
from app.core.locks import RedisLock
from app.core.loop import run_async
from app.core.redis import redis_client
from app.services.vehicle_registry_import import (
    RegistryImportReport,
    import_registry_year,
    select_pending_year,
)

logger = logging.getLogger(__name__)

#: Один ключ на весь імпорт, а не ключ на рік. Роки тут не є незалежними
#: шматками, які мало б сенс качати паралельно: два одночасні проходи — це
#: подвійний трафік і бійка за ті самі сторінки в `vehicle_registrations`, а
#: виграшу немає, бо впирається все в канал і в базу, а не в кількість задач.
REGISTRY_IMPORT_LOCK_KEY: Final = "olx:lock:vehicle-registry-import"


@shared_task(
    name="app.tasks.vehicle_registry.import_vehicle_registry",
    ignore_result=True,
    # Власні межі часу замість спільних десяти хвилин — див. докстрінг модуля.
    soft_time_limit=settings.mvs_import_soft_time_limit_seconds,
    time_limit=settings.mvs_import_time_limit_seconds,
)
def import_vehicle_registry_task() -> dict[str, Any]:
    """Залити один рік реєстру МВС — найраніший незалитий або поточний."""
    return run_async(_run()).as_dict()


async def _run() -> RegistryImportReport:
    lock = RedisLock(
        redis_client,
        REGISTRY_IMPORT_LOCK_KEY,
        ttl_seconds=settings.mvs_import_lock_ttl_seconds,
    )
    if not await lock.acquire():
        logger.debug("Імпорт реєстру МВС уже виконується — виходжу")
        # Порожній звіт із нульовим роком: задача нічого не робила. Рік `0`
        # тут — «року не було», а не 0-й рік: `select_pending_year` навіть не
        # викликався, бо для цього треба сесія, а брати її під чужим локом
        # немає сенсу.
        return RegistryImportReport(year=0, skipped_closed=True)

    try:
        async with session_factory() as session:
            year = await select_pending_year(session)
            if year is None:
                logger.warning("Реєстр МВС: немає року, який має сенс качати")
                return RegistryImportReport(year=0, skipped_closed=True)
            return await import_registry_year(session, year)
    except SoftTimeLimitExceeded:
        # М'яка межа існує саме заради цього `finally` нижче: лок знімається, і
        # наступний тік бере той самий рік і дозаллє його з того ж місця
        # (`ON CONFLICT DO NOTHING`). Без перехоплення виняток пішов би нагору
        # так само, але в логах лишилася б лише трасування Celery без пояснення.
        logger.warning("Реєстр МВС: імпорт не вклався у м'яку межу часу — зніму лок і вийду")
        raise
    finally:
        await lock.release()
