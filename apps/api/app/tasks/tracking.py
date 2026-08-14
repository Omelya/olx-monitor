"""Celery-задача трекінгу стану відомих оголошень.

Логіка живе в `app/services/tracking.py`; тут — координація, якої в сервісі
бути не повинно:

* **лок на весь прохід** (Redis, TTL). Прохід один на сервіс, і два одночасні
  боролися б за ті самі оголошення — тобто платили б за них подвійним трафіком
  до OLX;
* **слот запиту** (`OlxRequestSlot`) — той самий, що в опитуванні фільтрів, і
  з тією ж глобальною межею. Береться він на **кожен** запит окремо, тож
  опитування чекає щонайбільше один запит трекінгу;
* **резерв смуги під опитування.** Трекінгу віддаються не всі слоти, а всі,
  крім одного: опитування знаходить нове, трекінг лише уточнює старе, і
  голодувати має другий, а не перший.
* **пауза перевірки** (`ListingCheckCooldown`) — щоб перевірене не поверталося
  у вибірку наступного ж проходу.

Задача свідомо **одна на весь прохід**, а не по задачі на оголошення (як у
опитуванні фільтрів): бюджет проходу неможливо дотримати, якщо задачі не
знають одна про одну.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from celery import shared_task

from app.core.config import settings
from app.core.db import session_factory
from app.core.locks import ListingCheckCooldown, OlxRequestSlot, RedisLock
from app.core.loop import run_async
from app.core.redis import redis_client
from app.olx import OlxClient
from app.services.tracking import ListingTracker, TrackReport

logger = logging.getLogger(__name__)

#: Один ключ на весь прохід — трекінг не ділиться на незалежні шматки.
TRACKING_LOCK_KEY: Final = "olx:lock:tracking"


@shared_task(name="app.tasks.tracking.track_known_listings", ignore_result=True)
def track_known_listings() -> dict[str, Any]:
    """Перевірити пачку відомих оголошень: активне / зникло / змінилося."""
    return run_async(_track()).as_dict()


async def _track() -> TrackReport:
    lock = RedisLock(
        redis_client, TRACKING_LOCK_KEY, ttl_seconds=settings.listing_tracker_lock_ttl_seconds
    )
    if not await lock.acquire():
        logger.debug("Трекінг уже виконується — виходжу")
        return TrackReport()

    try:
        # Клієнт створюється на прохід: він тримає пул з'єднань і власну паузу
        # ввічливості, тож усі запити проходу йдуть не частіше, ніж вона дозволяє.
        async with OlxClient() as olx, session_factory() as session:
            tracker = ListingTracker(
                session,
                olx,
                gate=OlxRequestSlot(
                    redis_client,
                    slots=_tracker_slots(),
                    ttl_seconds=settings.olx_request_slot_ttl_seconds,
                ),
                cooldown=ListingCheckCooldown(redis_client),
            )
            return await tracker.run(budget=settings.listing_tracker_batch_size)
    finally:
        await lock.release()


def _tracker_slots() -> int:
    """Скільки слотів дозволено займати трекінгу.

    Усі, крім одного: `OlxRequestSlot` займає перший вільний слот за порядком,
    тож остання смуга лишається під опитування — і воно ніколи не чекає на
    трекінг. Загальна межа при цьому не змінюється: слоти ті самі
    (`OLX_MAX_CONCURRENT_REQUESTS`), просто трекінг бачить не всі.

    Виняток — конфіг із єдиним слотом: там резервувати нічого, і задачі
    ділять його чесно. Прохід від цього не стає нечемним: слот береться на
    один запит, а не на всю пачку.
    """
    return max(settings.olx_max_concurrent_requests - 1, 1)
