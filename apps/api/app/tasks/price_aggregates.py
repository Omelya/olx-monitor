"""Celery-задача побудови цінових агрегатів.

Логіка — у `app/services/price_aggregates.py`; тут лише координація, якої в
сервісі бути не повинно: **лок на прохід** (Redis, TTL), щоб два воркери не
взялися будувати ті самі дні одночасно.

Лок тут не про коректність, а про марну роботу: прохід ідемпотентний, тож два
одночасні дали б однакові числа, а не подвійні. Але вони прочитали б ту саму
пачку `listings` двічі й побилися б за один і той самий рядок в `ON CONFLICT`
— заради нічого.

Зовнішнього запиту в задачі немає, лише `SELECT`, `INSERT` і `DELETE` у власній
базі, тож слот запиту в OLX не потрібен. Та сама конструкція, що в
`app/tasks/lifecycle.py`.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from celery import shared_task

from app.core.config import settings
from app.core.db import session_factory
from app.core.locks import RedisLock
from app.core.loop import run_async
from app.core.redis import redis_client
from app.services.price_aggregates import PriceAggregateReport, run_price_aggregation

logger = logging.getLogger(__name__)

#: Один ключ на весь прохід: перебудова вікна днів не ділиться на незалежні
#: шматки, які мали б сенс окремо.
PRICE_AGGREGATE_LOCK_KEY: Final = "olx:lock:price-aggregates"


@shared_task(name="app.tasks.price_aggregates.build_price_aggregates", ignore_result=True)
def build_price_aggregates_task() -> dict[str, Any]:
    """Перебудувати свіже вікно днів, прибрати прострочені агрегати."""
    return run_async(_run()).as_dict()


async def _run() -> PriceAggregateReport:
    lock = RedisLock(
        redis_client,
        PRICE_AGGREGATE_LOCK_KEY,
        ttl_seconds=settings.price_aggregate_lock_ttl_seconds,
    )
    if not await lock.acquire():
        logger.debug("Побудова цінових агрегатів уже виконується — виходжу")
        return PriceAggregateReport()

    try:
        async with session_factory() as session:
            return await run_price_aggregation(session)
    finally:
        await lock.release()
