"""Celery-задача прибирання видалених акаунтів.

Логіка — у `app/services/accounts.py`; тут лише координація, якої в сервісі
бути не повинно: **лок на прохід** (Redis, TTL), щоб два воркери не взялися за
той самий список одночасно.

Раз на добу цього досить: строк відновлення міряється днями, і акаунт, який
проживе в базі на кілька годин довше за свої два тижні, нікому не заважає —
увійти в нього вже не можна (`AuthService.authenticate`), сповіщень він не
отримує, а адресу звільняє перша ж спроба зареєструватися на неї
(`AuthService.register`).

На відміну від трекінгу й хешування фото, слот запиту в OLX тут не потрібен: у
задачі немає жодного зовнішнього запиту, лише `DELETE` у власній базі.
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
from app.services.accounts import PurgeReport, purge_expired_accounts

logger = logging.getLogger(__name__)

#: Один ключ на весь прохід — прибирання не ділиться на незалежні шматки.
PURGE_LOCK_KEY: Final = "olx:lock:account-purge"


@shared_task(name="app.tasks.accounts.purge_deleted_accounts", ignore_result=True)
def purge_deleted_accounts() -> dict[str, Any]:
    """Видалити назавжди акаунти, у яких вийшло вікно відновлення."""
    return run_async(_purge()).as_dict()


async def _purge() -> PurgeReport:
    lock = RedisLock(
        redis_client, PURGE_LOCK_KEY, ttl_seconds=settings.account_purge_lock_ttl_seconds
    )
    if not await lock.acquire():
        logger.debug("Прибирання акаунтів уже виконується — виходжу")
        return PurgeReport()

    try:
        async with session_factory() as session:
            return await purge_expired_accounts(session)
    finally:
        await lock.release()
