"""Вміст чужого акаунта: фільтри людини й оголошення, які вони знайшли.

**Окремий сервіс, а не ще одна функція в `user_admin.py`, і межа тут не за
розміром файлу.** `user_admin.py` рахує **числа**: скільки фільтрів, скільки
оголошень у роботі, скільки запитів до OLX. Ці числа адміністратор бачить
щоразу, коли відкриває картку, і бачити їх йому можна — з «у людини 12
фільтрів» не випливає, що вона шукає. Тут же віддається **сам вміст**: як
фільтр називається, що саме в ньому шукають і які оголошення під нього
підійшли. Це різні за чутливістю дані, і тримати їх в одному модулі означало б
рано чи пізно отримати виклик збирача вмісту зі сторінки переліку — тобто
віддати вміст без сліду.

🔴 **Запити не вибирають колонок із секретами взагалі.** Не «вибирають і не
серіалізують» — саме не вибирають: `select(Filter)` поруч із `Filter.user`
одного `joinedload` від хеша пароля, а `Listing.raw` тягне сирий JSON від OLX,
у якому лежить усе, що віддав чужий API. Тому обидва запити перелічують
колонки поіменно (`select(Filter.id, Filter.name, ...)`) і повертають плоскі
кортежі: поле, якого в запиті немає, не може випадково поїхати у відповідь
через `model_dump()` чи новий `from_attributes`. Той самий підхід, що в
`app/schemas/admin.py`.

⚠️ Сервіс **не пише журнал і не комітить** — це робить маршрут
(`app/api/routes/admin_content.py`), і рівно тому, що межі транзакції знає він.
Правило те саме, що в `change_role()` (`app/services/roles.py`) і в
`record_admin_action()`: хто знає межі операції, той нею й керує.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Filter, FilterMatch, Listing, User

#: Скільки фільтрів віддає сторінка, якщо не сказано інакше.
DEFAULT_PAGE_SIZE: Final = 20
#: Стеля сторінки фільтрів. Пропорція та сама, що в `user_admin.py`.
MAX_PAGE_SIZE: Final = 100

#: Скільки оголошень показувати під **кожним** фільтром сторінки.
#:
#: Це не пагінація, а зріз: перегляд вмісту відповідає на питання «що ця
#: людина шукає і що їй знаходиться», і десяти найсвіжіших знахідок на фільтр
#: для цього досить. Повний перелік знахідок — це тисячі рядків на активний
#: фільтр, і віддавати їх адміністраторові одним запитом означало б
#: перетворити «подивитися» на «вивантажити».
LISTINGS_PER_FILTER: Final = 10


@dataclass(frozen=True, slots=True)
class ListingPreview:
    """Оголошення так, як його бачить адміністратор під час перегляду вмісту.

    Підмножина `Listing`, зібрана поіменно. `raw`, `description`, координат і
    даних продавця тут немає навмисно: щоб зрозуміти, що знайшов чужий фільтр,
    достатньо заголовка, ціни, місця й посилання. Решта — чужі персональні
    дані без питання, на яке вони відповідають.
    """

    id: int
    olx_id: int
    url: str
    title: str
    price: Decimal | None
    currency: str | None
    city_name: str | None
    status: str
    published_at: datetime | None
    matched_at: datetime


@dataclass(frozen=True, slots=True)
class FilterContent:
    """Один фільтр людини разом зі зрізом його знахідок.

    `params` тут є — і це саме те, заради чого маршрут вимагає причину. Це
    пошуковий запит людини: що вона шукає, у якому діапазоні цін, у якому
    місті. Найчутливіше поле всієї відповіді, і воно ж єдина причина, з якої
    перегляд вмісту взагалі буває корисним.
    """

    id: int
    name: str
    is_active: bool
    params: dict[str, Any]
    check_interval_seconds: int
    created_at: datetime
    last_checked_at: datetime | None
    #: Скільки всього оголошень знайшов цей фільтр — на відміну від `listings`,
    #: це повне число, а не довжина зрізу.
    listings_total: int = 0
    listings: Sequence[ListingPreview] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class UserContent:
    """Сторінка вмісту акаунта: фільтри з їхніми знахідками плюс `total`."""

    filters: Sequence[FilterContent]
    total: int
    limit: int
    offset: int


#: Форма рядка, який повертає `_filters_query()`, — колонка в колонку.
#:
#: Аліас, а не тип у сигнатурі: сімка параметрів у `Select[...]` не вміщується
#: в рядок і, головне, ховає те, заради чого запит написаний поіменно, — сам
#: перелік колонок.
FilterRow = tuple[int, str, bool, dict[str, Any], int, datetime, datetime | None]


def _filters_query(user_id: int) -> Select[FilterRow]:
    """Колонки фільтра — поіменно, без `select(Filter)`.

    `select(Filter)` повернув би ORM-об'єкти з живим `.user`, і будь-який
    майбутній `model_dump()` над ними дотягнувся б до хеша пароля власника
    одним лінивим завантаженням. Перелік колонок робить це неможливим на рівні
    SQL, а не на рівні уважності того, хто писатиме схему наступного разу.
    """
    return (
        select(
            Filter.id,
            Filter.name,
            Filter.is_active,
            Filter.params,
            Filter.check_interval_seconds,
            Filter.created_at,
            Filter.last_checked_at,
        )
        .where(Filter.user_id == user_id)
        # Найсвіжіші згори, `id` другим ключем — з тієї ж причини, що в
        # `list_user_history()`: `created_at` у пакетно створених фільтрах
        # збігається, і без другого ключа сторінки перетинаються.
        .order_by(Filter.created_at.desc(), Filter.id.desc())
    )


async def _listings_for(
    session: AsyncSession, filter_ids: Sequence[int]
) -> dict[int, list[ListingPreview]]:
    """Зріз знахідок для всіх фільтрів сторінки — **одним запитом**.

    🔴 Запит на фільтр перетворив би сторінку з двадцяти фільтрів на двадцять
    один похід у базу, і зростало б це разом зі стелею сторінки. Тому тут
    віконна функція: `row_number()` нумерує знахідки всередині кожного фільтра
    за свіжістю, а зовнішній `WHERE` лишає перші `LISTINGS_PER_FILTER`. Та сама
    форма, що і в агрегатах `user_admin._collect_aggregates()` — один запит на
    всю сторінку, скільки б у ній не було рядків.
    """
    if not filter_ids:
        return {}

    ranked = (
        select(
            FilterMatch.filter_id.label("filter_id"),
            FilterMatch.matched_at.label("matched_at"),
            Listing.id.label("listing_id"),
            Listing.olx_id,
            Listing.url,
            Listing.title,
            Listing.price,
            Listing.currency,
            Listing.city_name,
            Listing.status,
            Listing.published_at,
            func.row_number()
            .over(
                partition_by=FilterMatch.filter_id,
                order_by=(FilterMatch.matched_at.desc(), FilterMatch.id.desc()),
            )
            .label("rank"),
        )
        .join(Listing, Listing.id == FilterMatch.listing_id)
        .where(FilterMatch.filter_id.in_(filter_ids))
        .subquery()
    )

    rows = await session.execute(
        select(ranked).where(ranked.c.rank <= LISTINGS_PER_FILTER).order_by(ranked.c.rank)
    )

    grouped: dict[int, list[ListingPreview]] = {}
    for row in rows:
        grouped.setdefault(row.filter_id, []).append(
            ListingPreview(
                id=row.listing_id,
                olx_id=row.olx_id,
                url=row.url,
                title=row.title,
                price=row.price,
                currency=row.currency,
                city_name=row.city_name,
                status=str(row.status),
                published_at=row.published_at,
                matched_at=row.matched_at,
            )
        )
    return grouped


async def _match_counts(session: AsyncSession, filter_ids: Sequence[int]) -> dict[int, int]:
    """Скільки всього знахідок у кожного фільтра сторінки — теж одним запитом.

    Потрібне саме повне число, а не довжина зрізу: різниця між «фільтр знайшов
    три оголошення» і «фільтр знайшов три тисячі, ось десять» — це різниця між
    налаштованим фільтром і тим, що з'їдає квоту. Без цього числа зріз
    виглядав би як увесь результат.
    """
    if not filter_ids:
        return {}
    rows = await session.execute(
        select(FilterMatch.filter_id, func.count())
        .where(FilterMatch.filter_id.in_(filter_ids))
        .group_by(FilterMatch.filter_id)
    )
    return {filter_id: int(count) for filter_id, count in rows}


async def get_user_content(
    session: AsyncSession, user: User, *, limit: int = DEFAULT_PAGE_SIZE, offset: int = 0
) -> UserContent:
    """Зібрати вміст акаунта: сторінку фільтрів і зріз знахідок під кожним.

    Сталою кількістю запитів — чотири на будь-яку сторінку: `total`, самі
    фільтри, їхні знахідки й лічильники знахідок. Це властивість, а не
    випадковість: маршрут, який робив би запит на фільтр, віддавав би ті самі
    дані, тож твердженням про результат така помилка не ловиться (та сама
    причина, з якої `tests/test_admin_users.py` рахує запити лічильником).
    """
    capped = min(max(limit, 1), MAX_PAGE_SIZE)
    skipped = max(offset, 0)

    total = int(
        await session.scalar(
            select(func.count()).select_from(Filter).where(Filter.user_id == user.id)
        )
        or 0
    )

    rows = (await session.execute(_filters_query(user.id).limit(capped).offset(skipped))).all()
    filter_ids = [row.id for row in rows]
    listings = await _listings_for(session, filter_ids)
    counts = await _match_counts(session, filter_ids)

    return UserContent(
        filters=[
            FilterContent(
                id=row.id,
                name=row.name,
                is_active=row.is_active,
                params=row.params or {},
                check_interval_seconds=row.check_interval_seconds,
                created_at=row.created_at,
                last_checked_at=row.last_checked_at,
                listings_total=counts.get(row.id, 0),
                listings=tuple(listings.get(row.id, ())),
            )
            for row in rows
        ],
        total=total,
        limit=capped,
        offset=skipped,
    )
