"""Celery-задача періодичного імпорту реєстру розшуку (`CarsWanted.json`).

Логіка — у `app/services/stolen_vehicles.py`; тут лише координація, якої в
сервісі бути не повинно: **лок на прохід** (Redis, TTL), **коміт** і
**порівняння з попереднім знімком**. Та сама конструкція, що в
`app/tasks/vehicle_registry.py` і `app/tasks/price_aggregates.py`.

Лок — про трафік, а не про коректність. Сама заміна знімка ідемпотентна й
захищена транзакцією (`replace_snapshot`), тож два одночасні проходи дали б
правильний результат; вони дали б його, скачавши **35 МБ двічі** й побившись за
`DELETE` на одній таблиці. TTL — десять хвилин, як у більшості задач, а не
години, як у реєстру МВС: живий прохід займає 7,3 с на 79 365 записів.

⚠️ **Власних меж часу тут немає навмисно.** Спільні `task_time_limit=600`
(`app/worker.py`) покривають виміряний прохід із запасом у ~80 разів, а верхня
межа завантаження й так задана окремо (`DATAGOVUA_DOWNLOAD_TIMEOUT_SECONDS=600`
на качання). Ставити власні межі означало б дублювати вже наявне число новим
ім'ям. Реєстр МВС — інша історія лише тому, що там **рік за тік** і 50-115 МБ.

🔴 Тихий дрейф джерела
──────────────────────
Поріг `CARSWANTED_MIN_ROWS` зупиняє прохід на **обрізаному** файлі (300 рядків
замість 54 тис.), але нічого не каже про файл, який просто схуд на чверть:
40 тис. рядків проходять поріг у 5 000 без жодного шуму. Тому задача бере
`rows` попереднього проходу з `registry_imports` **до** імпорту й після нього
порівнює — і якщо падіння перевищило `CARSWANTED_SHRINK_WARN_RATIO`, пише
`warning` з обома числами.

Це саме координація, а не робота сервісу: сервіс знає, що він залив, і не
зобов'язаний знати, що було до нього.

⚠️ Попередження **не скасовує заливання**. Реєстр розшуку справді зменшується,
коли авто знаходять; відмовитися залити означало б лишити користувача зі
стухлим знімком через нормальне коливання. Відмовляється тут лише поріг
`carswanted_min_rows` — і лише на катастрофі.

Мережа тут є, але слот запиту в OLX не береться: це інший хост, і межа
одночасності OLX до нього не стосується.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from celery import shared_task
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import session_factory
from app.core.locks import RedisLock
from app.core.loop import run_async
from app.core.redis import redis_client
from app.models import RegistryImport
from app.models.registry_import import REGISTRY_STOLEN_VEHICLES
from app.services.stolen_vehicles import StolenVehicleImportReport, import_stolen_vehicles

logger = logging.getLogger(__name__)

#: Власний ключ, окремий від локу реєстру МВС: набори різні, качаються з різною
#: частотою, і немає причини, щоб один блокував другий.
STOLEN_VEHICLES_LOCK_KEY: Final = "olx:lock:stolen-vehicles-import"


@shared_task(name="app.tasks.stolen_vehicles.import_stolen_vehicles", ignore_result=True)
def import_stolen_vehicles_task() -> dict[str, Any]:
    """Перезалити знімок реєстру розшуку цілком."""
    return run_async(_run()).as_dict()


async def _run() -> StolenVehicleImportReport:
    lock = RedisLock(
        redis_client,
        STOLEN_VEHICLES_LOCK_KEY,
        ttl_seconds=settings.carswanted_import_lock_ttl_seconds,
    )
    if not await lock.acquire():
        logger.debug("Імпорт реєстру розшуку вже виконується — виходжу")
        # Порожній звіт: задача нічого не робила. Нулі тут означають «проходу
        # не було», а не «джерело віддало порожньо» — порожнє джерело до цього
        # місця не доходить, його відсікає `carswanted_min_rows` винятком.
        return StolenVehicleImportReport()

    try:
        async with session_factory() as session:
            previous = await _previous_rows(session)
            report = await import_stolen_vehicles(session)
            # 🔴 Коміт тут, а не в сервісі: `replace_snapshot` навмисно лишає
            # транзакцію відкритою, щоб `DELETE`, `INSERT` і мітка свіжості
            # закрилися одним рішенням викликача.
            await session.commit()

        _warn_on_shrink(previous, report.stored)
        logger.info(
            "реєстр розшуку: %d записів у файлі, %d збережено, %d без валідного VIN",
            report.records,
            report.stored,
            report.skipped,
        )
        return report
    finally:
        await lock.release()


async def _previous_rows(session: AsyncSession) -> int | None:
    """Скільки рядків лягло минулого разу, або `None`, якщо проходу ще не було.

    `None` і `0` тут різні стани: перший прохід порівнювати немає з чим, і
    попередження на ньому було б шумом, а не сигналом.
    """
    record = await session.get(RegistryImport, REGISTRY_STOLEN_VEHICLES)
    return record.rows if record is not None else None


def _warn_on_shrink(previous: int | None, stored: int) -> None:
    """Знімок помітно схуд проти попереднього — сказати про це в лог.

    Саме `warning`, а не `error`: дані залито, продукт працює, і рішення
    «джерело зламалося чи авто знайшли» ухвалює людина, подивившись на обидва
    числа.
    """
    ratio = settings.carswanted_shrink_warn_ratio
    if not ratio or previous is None or previous <= 0:
        return

    drop = (previous - stored) / previous
    if drop <= ratio:
        return

    logger.warning(
        "реєстр розшуку схуд на %.1f%%: було %d рядків, стало %d — "
        "дані залито, але джерело варто перевірити",
        drop * 100,
        previous,
        stored,
    )
