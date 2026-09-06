"""Стрічка одного фільтра: усе, що він знайшов, порціями під нескінченне гортання.

Правило ізоляції те саме, що у фільтрах, каналах і сповіщеннях: власник входить
у `WHERE` запиту, а не перевіряється окремим `if` після вибірки. Чужий (як і
неіснуючий) фільтр — **404**, а не 403 і не порожня сторінка: 403 підтвердив би,
що об'єкт існує, а порожня сторінка виглядала б як «фільтр нічого не знайшов».

**Пагінація тут курсорна, і це відрізняється від `/notifications` навмисно.**
Стрічка поповнюється **згори**: поки людина гортає, воркер дописує в
`filter_matches` свіжі збіги. `OFFSET` рахує рядки від початку вибірки, тобто
описує *номер*, а не *місце*: одна вставка згори між запитами зсуває все вікно
на рядок, і `offset=20` віддає рядок, який уже був двадцятим на першій сторінці.
Гортання довгою стрічкою активного фільтра перетворюється на дублі й пропуски.

Курсор описує саме місце в порядку — «рядки, строго старіші за оце»:

```sql
WHERE (matched_at, id) < (:cursor_matched_at, :cursor_id)
ORDER BY matched_at DESC, id DESC
```

Скільки б рядків не додалося згори, ця умова відсікає рівно те саме, що й до
вставки. Порівняння **кортежів**, а не `matched_at <= … AND id < …`: збіги
одного проходу воркера мають однаковий `matched_at` (`now()` у Postgres — час
початку транзакції), тож без другого ключа сторінка могла б розірватися
всередині такої групи. Кортеж `(matched_at DESC, id DESC)` строго
впорядковує їх і при цьому лягає на індекс `ix_filter_matches_filter_id_matched_at`
(`id` дочитується з тих самих рядків).

В історії сповіщень offset лишається — і теж навмисно: там є фільтри й `total`,
тобто нумерована навігація «1–20 зі 137», якої курсор не дає, а стрічка згори
поповнюється рідше, ніж її гортають.

**Один запит на сторінку, не один на рядок.** Перше фото дістається
`LEFT JOIN LATERAL (… ORDER BY position LIMIT 1)` по
`uq_listing_photos_listing_position` — рівно один індексний пошук на рядок
сторінки, як в історії сповіщень (`app/services/notifications.py`). Звичайний
`JOIN` тут не годиться подвійно: він розмножив би оголошення на кількість фото,
і `LIMIT 20` перестав би означати «двадцять оголошень», а `INNER` ще й викинув
би зі стрічки оголошення без жодного фото.

**Нового індексу не треба — це перевірено `EXPLAIN`, а не на око.** На 20 000
збігах план сторінки такий:

```
Limit  (rows=21)  Buffers: shared hit=145
  Incremental Sort  Sort Key: matched_at DESC, id DESC  Presorted Key: matched_at
    Nested Loop Left Join
      Index Scan using ix_filter_matches_filter_id_matched_at
        Index Cond: ((filter_id = $1) AND (matched_at <= …))
      Index Scan using pk_listings                        (loops=22)
      Limit → Index Scan using uq_listing_photos_listing_position (loops=22)
```

Тобто: наявний індекс і відпрацьовує курсор (`filter_id` + межа за
`matched_at`), і одразу віддає рядки в потрібному порядку — доводиться лише
досортувати `id` всередині однієї мітки часу (`Incremental Sort` над двома
десятками рядків). Фото і оголошення — по одному індексному пошуку на рядок
сторінки, `loops=22` при `LIMIT 21`. 145 буферів на сторінку, 0.2 мс.
"""

from __future__ import annotations

import binascii
from base64 import urlsafe_b64decode, urlsafe_b64encode
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Row, Select, literal, select, true, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import LateralFromClause

from app.core.errors import ValidationError
from app.models import FilterMatch, Listing, ListingPhoto
from app.olx import render_photo_url
from app.schemas.filter_listing import (
    CARD_PHOTO_SIZE,
    DEFAULT_PAGE_SIZE,
    FilterListingPage,
    FilterListingRead,
)
from app.services.filters import FilterService
from app.services.listings import watch_id_of


class InvalidCursorError(ValidationError):
    """Курсор не читається — зіпсований при передачі або вигаданий вручну.

    422, а не мовчазний перший рядок стрічки: непрозорий курсор клієнт нізвідки
    не бере, крім нашої ж попередньої відповіді, тож нечитаний курсор — це
    помилка клієнта, і показати її краще одразу, ніж віддати не ту порцію.
    """

    code = "invalid_cursor"
    message = "Курсор недійсний"


@dataclass(frozen=True, slots=True)
class Cursor:
    """Місце в порядку `(matched_at DESC, id DESC)` — межа вже відданого.

    Ззовні це непрозорий рядок, і таким має лишитися: усередині — мітка часу й
    id рядка `filter_matches`, і клієнт, який навчиться їх складати сам,
    приб'є нас до цієї пари назавжди.
    """

    matched_at: datetime
    id: int

    def encode(self) -> str:
        """`<ISO-8601>|<id>` у base64url без вирівнювання.

        Base64url, а не голий текст: у курсорі є `+` часового зсуву, і в рядку
        запиту він означає пробіл — тобто курсор ламався б рівно там, де його
        передають. Підпису немає навмисно: курсор не дає жодних прав, а
        підроблена мітка часу здатна лише зсунути власну ж стрічку.
        """
        raw = f"{self.matched_at.isoformat()}|{self.id}".encode()
        return urlsafe_b64encode(raw).decode().rstrip("=")

    @classmethod
    def decode(cls, value: str) -> Cursor:
        """Розібрати курсор або кинути `InvalidCursorError`.

        Вирівнювання `=` дописується назад: його прибрали при кодуванні, щоб
        курсор не обростав у URL відсотковими послідовностями.
        """
        try:
            padded = value + "=" * (-len(value) % 4)
            matched_at, _, identifier = urlsafe_b64decode(padded).decode().rpartition("|")
            parsed = datetime.fromisoformat(matched_at)
            return cls(
                matched_at=parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC),
                id=int(identifier),
            )
        except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
            raise InvalidCursorError from exc


class FilterListingService:
    """Оголошення, знайдені фільтром, у межах одного користувача."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._filters = FilterService(session)

    async def page(
        self,
        user_id: int,
        filter_id: int,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
    ) -> FilterListingPage:
        """Порція стрічки фільтра, найсвіжіші знахідки згори.

        Чужий або неіснуючий фільтр — `FilterNotFoundError` (404). Фільтр без
        жодного збігу — порожній список і `next_cursor: null`: новий фільтр ще
        нічого не знайшов, і це не помилка.
        """
        await self._filters.get_owned(user_id, filter_id)

        after = Cursor.decode(cursor) if cursor else None
        # На рядок більше, ніж просили: наявність «зайвого» і є відповідь на
        # питання «чи є куди гортати далі» — без окремого COUNT(*).
        rows = (
            await self._session.execute(_page(user_id, filter_id, after=after, limit=limit + 1))
        ).all()

        has_more = len(rows) > limit
        rows = rows[:limit]
        return FilterListingPage(
            items=[_to_read(row) for row in rows],
            next_cursor=(
                Cursor(matched_at=rows[-1].matched_at, id=rows[-1].match_id).encode()
                if has_more and rows
                else None
            ),
            limit=limit,
        )


# ─────────────────────────────── запит ───────────────────────────────


def _first_photo() -> LateralFromClause:
    """Перше фото оголошення — один рядок на рядок сторінки, по індексу позицій."""
    return (
        select(ListingPhoto.url.label("url"))
        .where(ListingPhoto.listing_id == FilterMatch.listing_id)
        .order_by(ListingPhoto.position)
        .limit(1)
        .lateral("first_photo")
    )


def _page(user_id: int, filter_id: int, *, after: Cursor | None, limit: int) -> Select[Any]:
    """Сама сторінка: збіг + оголошення + перше фото.

    `LEFT JOIN` на фото, а не `JOIN`: оголошення без жодної картинки — штатний
    випадок (OLX їх допускає), і зникати зі стрічки воно не має.

    `filter_matches.id` віддається окремою колонкою (`match_id`) не для показу,
    а щоб зібрати курсор наступної сторінки: другий ключ порядку — саме він, а
    не `listings.id`, бо порядок стрічки задає таблиця збігів.

    `user_id` потрібен рівно для однієї колонки — `watch_id`, позначки «в
    обраному» (`watch_id_of()`, `app/services/listings.py`). Сама стрічка від
    того, хто дивиться, не залежить: фільтр уже свій, і його збіги однакові.
    Тому власник входить сюди **не у `WHERE`**, а лише в підзапит; перевірку
    прав, як і раніше, робить `get_owned()` до цього запиту.
    """
    photo = _first_photo()
    statement = (
        select(
            FilterMatch.id.label("match_id"),
            FilterMatch.matched_at,
            Listing.id.label("listing_id"),
            Listing.olx_id,
            Listing.title,
            Listing.url,
            Listing.price,
            Listing.currency,
            Listing.status,
            Listing.published_at,
            photo.c.url.label("photo_template"),
            watch_id_of(user_id, FilterMatch.listing_id).label("watch_id"),
        )
        .join(Listing, Listing.id == FilterMatch.listing_id)
        .outerjoin(photo, true())
        .where(FilterMatch.filter_id == filter_id)
        .order_by(FilterMatch.matched_at.desc(), FilterMatch.id.desc())
        .limit(limit)
    )
    if after is not None:
        # Порівняння кортежів цілком: `matched_at < :ts OR (matched_at = :ts
        # AND id < :id)`, тільки одним виразом, який Postgres уміє звести до
        # пошуку по `ix_filter_matches_filter_id_matched_at`.
        statement = statement.where(
            tuple_(FilterMatch.matched_at, FilterMatch.id)
            < tuple_(literal(after.matched_at), literal(after.id))
        )
    return statement


# ─────────────────────────────── відповідь ───────────────────────────────


def _to_read(row: Row[Any]) -> FilterListingRead:
    return FilterListingRead(
        id=row.listing_id,
        olx_id=row.olx_id,
        title=row.title,
        url=row.url,
        photo_url=(
            render_photo_url(row.photo_template, CARD_PHOTO_SIZE, CARD_PHOTO_SIZE)
            if row.photo_template
            else None
        ),
        price=row.price,
        currency=row.currency,
        status=row.status,
        published_at=row.published_at,
        matched_at=row.matched_at,
        watch_id=row.watch_id,
    )
