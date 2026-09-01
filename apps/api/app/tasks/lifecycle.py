"""Celery-задача життєвого циклу оголошень.

Логіка — у `app/services/lifecycle.py`; тут лише координація, якої в сервісі
бути не повинно: **лок на прохід** (Redis, TTL), щоб два воркери не взялися за
той самий список одночасно.

Раз на добу цього досить: обидва строки міряються днями, і оголошення, яке
проживе в базі на кілька годин довше за свої два тижні, нікому не заважає.

На відміну від трекінгу й хешування фото, слот запиту в OLX тут не потрібен: у
задачі немає жодного зовнішнього запиту, лише `UPDATE` і `DELETE` у власній
базі. Та сама конструкція, що в `app/tasks/accounts.py`.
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
from app.services.lifecycle import LifecycleReport, run_listing_lifecycle

logger = logging.getLogger(__name__)

#: Один ключ на весь прохід — прибирання не ділиться на незалежні шматки.
LIFECYCLE_LOCK_KEY: Final = "olx:lock:listing-lifecycle"


@shared_task(name="app.tasks.lifecycle.run_listing_lifecycle", ignore_result=True)
def run_listing_lifecycle_task() -> dict[str, Any]:
    """Заархівувати дозріле, видалити прострочене."""
    return run_async(_run()).as_dict()


async def _run() -> LifecycleReport:
    lock = RedisLock(
        redis_client, LIFECYCLE_LOCK_KEY, ttl_seconds=settings.listing_lifecycle_lock_ttl_seconds
    )
    if not await lock.acquire():
        logger.debug("Прибирання оголошень уже виконується — виходжу")
        return LifecycleReport()

    try:
        async with session_factory() as session:
            return await run_listing_lifecycle(session)
    finally:
        await lock.release()
