"""Життєвий цикл оголошення: архів через два тижні, видалення через три місяці.

До цього модуля з `listings` **не видалялося нічого й ніколи**. Оголошення,
знайдене торік, лежало б у базі й через десять років — разом із `seller_name`,
який дописується кожним проходом опитування (`_listing_values`). Тепер у рядка
є кінець::

    active ──(410 від OLX)─→ removed ──(+2 тижні)─→ archived ──(+3 міс.)─→ DELETE
       ↑                                               │
       └───────────(оголошення повернулось в OLX)──────┘

**Архівування — не «глибше removed», а межа персональних даних.** Крок
`removed → archived` стирає `seller_name` і залишки `raw`, і саме він закриває
§12.1 `docs/competitors.md`: ім'я продавця-фізособи живе в базі два тижні після
того, як оголошення зникло, а не вічно. Видалення через три місяці після цього
— уже питання місця на диску, а не права.

Оголошення в архіві **лишається читним**: назва, ціна, історія змін
(`listing_snapshots`), збіги з фільтрами. Зникає рівно те, чого ми не читаємо
ніде в коді.

⚠️ **`listing_max_age_days` — це не про це.** Та настройка обмежує свіжість
видачі (які оголошення фетчер бере з OLX), а не строк життя рядка. Плутати їх
не можна: строк життя — `LISTING_ARCHIVE_AFTER_DAYS` / `LISTING_DELETE_AFTER_DAYS`.

🔴 **Видалення обриває історію — і це свідоме рішення людини.** Разом із рядком
`listings` каскадом зникають:

* `listing_photos` — фотографії з їхніми перцептивними хешами;
* `listing_snapshots` — уся історія змін ціни й змісту;
* `filter_matches` — «цей фільтр колись це знайшов»;
* `notifications` і їхні `notification_deliveries` — факт, що ми про це писали;
* `listing_watches` — стеження за цим оголошенням (разом з `deleted`).

Денормалізованих копій «щоб історія лишилася» ми навмисно не тримаємо: це
означало б зберігати те саме за іншим ім'ям і зводити нанівець сам строк.

⚠️ **`unknown` в архів не веде.** `unknown` — це «перевірку зробити не
вдалося» (мережа, 5xx, бан), а не «зникло»: бан, що протривав два тижні, інакше
стер би персональні дані **живих** оголошень і поховав би їх у архіві. Дозріває
лише `removed`, у якого є чесний `removed_at` від 410. Та сама доктрина, що в
`ListingStatus` і в `ListingStore.mark_status`.

**Строк видалення рахується від `archived_at`, а не від `removed_at`.** Тобто
повний шлях рядка — два тижні плюс три місяці, а не три місяці загалом. Так
строк зберігання читається як обіцянка («в архіві оголошення лежить три
місяці»), і зміна строку архіву не з'їдає мовчки строк архівного зберігання.

**Бюджет проходу обов'язковий.** Перший прохід на живій базі побачить усе, що
накопичилося за весь час роботи сервісу, і без бюджету спробував би переписати
й видалити це однією транзакцією — на таблицях, потрібних воркеру просто зараз.
Залишок поїде наступного проходу: строк уже вийшов, поспішати нікуди.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import Listing, ListingStatus

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class LifecycleReport:
    """Що зробив прохід прибиральника."""

    archived: int = 0
    deleted: int = 0

    def as_dict(self) -> dict[str, int]:
        return {"archived": self.archived, "deleted": self.deleted}


async def run_listing_lifecycle(
    session: AsyncSession,
    *,
    limit: int | None = None,
    now: datetime | None = None,
) -> LifecycleReport:
    """Один прохід: заархівувати дозріле, видалити прострочене.

    Два кроки в одній задачі, бо вони — послідовні ділянки одного конвеєра, і
    рознесення їх у різні задачі дало б лише два розклади замість одного.
    Бюджет у кожного свій і рахується окремо: крок видалення не має
    голодувати через те, що архівування вибрало весь ліміт.
    """
    moment = now or datetime.now(UTC)
    batch = limit if limit is not None else settings.listing_lifecycle_batch_size
    return LifecycleReport(
        archived=await archive_removed_listings(session, limit=batch, now=moment),
        deleted=await delete_archived_listings(session, limit=batch, now=moment),
    )


async def archive_removed_listings(
    session: AsyncSession, *, limit: int, now: datetime | None = None
) -> int:
    """`removed` → `archived` з вичищенням персональних даних. Скільки зроблено.

    Це головний крок модуля: саме він, а не видалення, закриває §12.1.

    Стирається `seller_name` і `raw` **цілком**. `raw` після місії М1 містить
    лише `RAW_KEPT_KEYS` (`id`, `params`), тобто вже не персональні дані, — але
    порожній об'єкт тут чесніший за «майже порожній»: колонка існує рівно для
    того, щоб `Offer.from_api` мав куди покласти сире тіло, і в архівного рядка
    сирого тіла більше немає. `seller_id` і `seller_is_business` лишаються:
    перший — це числовий ключ для пошуку перепостів (`app/dedup/detector.py`),
    другий — ознака «фізособа чи компанія». Ім'я — те єдине, що прочитала б
    людина.

    ⚠️ **`WHERE status = 'removed'`, а не `!= 'active'`.** `unknown` під другу
    умову теж підпадав би — див. докстрінг модуля.
    """
    if limit <= 0:
        return 0

    days = settings.listing_archive_after_days
    if days <= 0:
        # Нуль або менше — «архівувати одразу» звучало б як розумне читання, але
        # від помилки в конфізі це не відрізнити, а ціна помилки — стерті
        # персональні дані щойно знятих оголошень. Та сама стриманість, що в
        # `purge_poll_runs`.
        logger.warning("LISTING_ARCHIVE_AFTER_DAYS=%s — архівування пропущено", days)
        return 0

    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    # Спершу `SELECT` id, потім `UPDATE ... WHERE id IN (...)`: `UPDATE` з
    # `LIMIT` у Postgres немає, а підзапит із `LIMIT` без сортування дав би
    # неповторюваний набір між планами. Той самий прийом, що в
    # `purge_expired_accounts`.
    mature = list(
        await session.scalars(
            select(Listing.id)
            .where(
                Listing.status == ListingStatus.REMOVED,
                Listing.removed_at.is_not(None),
                Listing.removed_at < cutoff,
            )
            .order_by(Listing.removed_at)
            .limit(limit)
        )
    )
    if not mature:
        return 0

    await session.execute(
        update(Listing)
        .where(Listing.id.in_(mature))
        .values(
            status=ListingStatus.ARCHIVED,
            archived_at=func.now(),
            # ⚠️ Ось воно — відповідь на §12.1. Не «колись потім», а рівно тут.
            seller_name=None,
            raw={},
        )
    )
    await session.commit()
    logger.info("Заархівовано оголошень: %s (зняті раніше за %s днів тому)", len(mature), days)
    return len(mature)


async def delete_archived_listings(
    session: AsyncSession, *, limit: int, now: datetime | None = None
) -> int:
    """Видалити архівні, у яких вийшов строк зберігання. Скільки видалено.

    🔴 Разом із рядком зникає його історія — перелік каскадів у докстрінгу
    модуля. Це рішення людини, а не побічний ефект.

    Строк рахується від `archived_at`: рядок без цієї дати не видаляється
    ніколи, навіть якщо якимось чином опинився в `archived` — краще зайвий
    рядок у базі, ніж видалення за датою, якої немає.
    """
    if limit <= 0:
        return 0

    days = settings.listing_delete_after_days
    if days <= 0:
        logger.warning("LISTING_DELETE_AFTER_DAYS=%s — видалення пропущено", days)
        return 0

    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    expired = list(
        await session.scalars(
            select(Listing.id)
            .where(
                Listing.status == ListingStatus.ARCHIVED,
                Listing.archived_at.is_not(None),
                Listing.archived_at < cutoff,
            )
            .order_by(Listing.archived_at)
            .limit(limit)
        )
    )
    if not expired:
        return 0

    # `DELETE` з БД, а не `session.delete()` по одному: каскади прописані в
    # схемі (`ondelete="CASCADE"`), тож база зробить це одним запитом і без
    # завантаження рядків у пам'ять. `duplicate_of_id` при цьому стає NULL у
    # клонів (`SET NULL`) — клон лишається, просто перестає бути клоном.
    await session.execute(delete(Listing).where(Listing.id.in_(expired)))
    await session.commit()
    logger.info(
        "Видалено архівних оголошень: %s (в архіві понад %s днів, id=%s)",
        len(expired),
        days,
        expired,
    )
    return len(expired)
