"""Celery-задача перевірки стежень за окремими оголошеннями.

Логіка живе в `app/services/watches.py`; тут — координація, якої в сервісі бути
не повинно, і вона та сама, що в трекінгу (`app/tasks/tracking.py`):

* **лок на весь прохід** (Redis, TTL). Прохід один на сервіс, і два одночасні
  боролися б за ті самі стеження — тобто платили б за них подвійним трафіком
  до OLX;
* **слот запиту** (`OlxRequestSlot`) — той самий, що в опитуванні фільтрів і в
  трекінгу, з тією ж глобальною межею. Береться він на **кожен** запит окремо,
  тож опитування чекає щонайбільше один запит стеження;
* **резерв смуги під опитування.** Стеженням віддаються не всі слоти, а всі,
  крім одного: опитування знаходить нове, а ми уточнюємо вже обране;
* **пауза перевірки** (`ListingCheckCooldown`) — ⚠️ та сама, що читає трекінг.
  Обидва проходи дивляться на ті самі `listings`, і без спільної паузи за одне
  оголошення сервіс платив би двічі.

Задача свідомо **одна на весь прохід**, а не по задачі на стеження: бюджет
проходу неможливо дотримати, якщо задачі не знають одна про одну.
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
from app.services.watches import WatchChecker, WatchReport

logger = logging.getLogger(__name__)

#: Один ключ на весь прохід — перевірка стежень не ділиться на незалежні шматки.
WATCH_CHECK_LOCK_KEY: Final = "olx:lock:watches"


@shared_task(name="app.tasks.watches.check_listing_watches", ignore_result=True)
def check_listing_watches() -> dict[str, Any]:
    """Перевірити пачку стежень: зникло / повернулося / змінилося."""
    return run_async(_check()).as_dict()


async def _check() -> WatchReport:
    lock = RedisLock(
        redis_client, WATCH_CHECK_LOCK_KEY, ttl_seconds=settings.watch_check_lock_ttl_seconds
    )
    if not await lock.acquire():
        logger.debug("Перевірка стежень уже виконується — виходжу")
        return WatchReport()

    try:
        # Клієнт створюється на прохід: він тримає пул з'єднань і власну паузу
        # ввічливості, тож усі запити проходу йдуть не частіше, ніж вона дозволяє.
        async with OlxClient() as olx, session_factory() as session:
            checker = WatchChecker(
                session,
                olx,
                gate=OlxRequestSlot(
                    redis_client,
                    slots=_watch_slots(),
                    ttl_seconds=settings.olx_request_slot_ttl_seconds,
                ),
                cooldown=ListingCheckCooldown(redis_client),
            )
            return await checker.run(budget=settings.watch_check_batch_size)
    finally:
        await lock.release()


def _watch_slots() -> int:
    """Скільки слотів дозволено займати перевірці стежень.

    Усі, крім одного, — рівно те саме правило, що й у трекінгу
    (`app/tasks/tracking.py`): `OlxRequestSlot` займає перший вільний слот за
    порядком, тож остання смуга лишається під опитування, і воно ніколи не
    чекає на нас. Загальна межа при цьому не змінюється: слоти ті самі
    (`OLX_MAX_CONCURRENT_REQUESTS`).
    """
    return max(settings.olx_max_concurrent_requests - 1, 1)
