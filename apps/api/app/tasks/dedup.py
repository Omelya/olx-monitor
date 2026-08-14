"""Celery-задачі дедуплікації: хешування фото й пошук перепостів.

Логіка живе в `app/dedup/`; тут — координація, якої в сервісі бути не повинно.

**`hash_pending_photos` — прохід за бюджетом.** Бере пачку фото без хеша,
вантажить картинки з CDN у малому розмірі, пише хеші. Лок на всю задачу: два
воркери інакше тягли б ті самі картинки, а це чужий трафік. Одразу після
хешування задача повторює пошук дублікатів для зачеплених оголошень — саме тієї
ознаки їм і бракувало, коли вони щойно з'явилися.

⚠️ **Хешування навмисно відстає від опитування.** Завантажити двадцять картинок
означало б додати десяток секунд до кожного проходу фільтра — під локом і зі
зайнятим слотом запиту до OLX. Тому рішення про дублікат приймається за тим, що
відомо на момент опитування (`app/services/polling.py`), а хеші наздоганяють
пізніше й впливають уже на наступні перепости. Пропустити дублікат дешевше, ніж
затримати всі сповіщення.

**`detect_duplicates` — ручний backfill, а не розклад.** У beat її немає
навмисно: живий шлях закривають опитування (нові оголошення) і
`hash_pending_photos` (нові хеші), а періодичний скан щоразу перебирав би ті
самі неунікальні оголошення без жодного нового висновку. Потрібна вона рівно
двічі: після заливки історичних даних і при зміні порогів. Запуск:

    docker compose exec worker \\
        celery -A app.worker.celery_app call app.tasks.dedup.detect_duplicates
"""

from __future__ import annotations

import logging
from typing import Any, Final

from celery import shared_task
from sqlalchemy import select

from app.core.config import settings
from app.core.db import session_factory
from app.core.locks import RedisLock
from app.core.loop import run_async
from app.core.redis import redis_client
from app.dedup import DuplicateDetector, HashingReport, PhotoFetcher, PhotoHasher
from app.models import Listing

logger = logging.getLogger(__name__)

#: Один ключ на весь прохід: черга фото спільна й на шматки не ділиться.
PHOTO_HASH_LOCK_KEY: Final = "olx:lock:photo-hash"

#: Скільки оголошень бере один прохід backfill-у. Стеля тут не про пам'ять, а
#: про час: кожне оголошення — це три індексовані вибірки й один агрегат.
_BACKFILL_BATCH: Final = 500


@shared_task(name="app.tasks.dedup.hash_pending_photos", ignore_result=True)
def hash_pending_photos() -> dict[str, Any]:
    """Порахувати перцептивні хеші для пачки фото без `phash`."""
    return run_async(_hash_photos())


@shared_task(name="app.tasks.dedup.detect_duplicates")
def detect_duplicates(limit: int = _BACKFILL_BATCH) -> dict[str, Any]:
    """Перебрати оголошення без `duplicate_of_id` і пошукати їм оригінал."""
    return run_async(_detect(limit))


async def _hash_photos() -> dict[str, Any]:
    lock = RedisLock(
        redis_client, PHOTO_HASH_LOCK_KEY, ttl_seconds=settings.photo_hash_lock_ttl_seconds
    )
    if not await lock.acquire():
        logger.debug("Хешування фото вже виконується — виходжу")
        return HashingReport().as_dict()

    try:
        async with PhotoFetcher() as fetcher, session_factory() as session:
            report = await PhotoHasher(session, fetcher).run()
            # Хеші щойно з'явилися — саме тієї ознаки бракувало цим оголошенням
            # у момент, коли вони потрапили в базу.
            rechecked = 0
            if report.listing_ids:
                rechecked = len(await DuplicateDetector(session).resolve_many(report.listing_ids))
                await session.commit()
    finally:
        await lock.release()

    if rechecked:
        logger.info("Після хешування знайдено перепостів: %s", rechecked)
    return {**report.as_dict(), "duplicates_found": rechecked}


async def _detect(limit: int) -> dict[str, Any]:
    """Backfill: пройтися по оголошеннях, які ще не мають оригіналу."""
    async with session_factory() as session:
        listing_ids = list(
            await session.scalars(
                select(Listing.id)
                .where(Listing.duplicate_of_id.is_(None))
                .order_by(Listing.id.desc())
                .limit(limit)
            )
        )
        matches = await DuplicateDetector(session).resolve_many(listing_ids)
        await session.commit()

    logger.info("Backfill дедуплікації: перевірено %s, знайдено %s", len(listing_ids), len(matches))
    return {
        "checked": len(listing_ids),
        "duplicates": len(matches),
        "rules": _rule_counts(matches),
    }


def _rule_counts(matches: list[Any]) -> dict[str, int]:
    """Скільки дублікатів дало кожне правило — головна цифра для калібрування."""
    counts: dict[str, int] = {}
    for match in matches:
        counts[match.rule] = counts.get(match.rule, 0) + 1
    return counts
