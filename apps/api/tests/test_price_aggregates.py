"""Сховище цінових агрегатів: наповнення, ідемпотентність, строк зберігання.

Місія М8, §§1, 2 і 4 задачі. Сторож персональних даних (§3, критерій 2 місії)
живе окремо — `tests/test_price_aggregates_privacy.py`.

Головне, що тут доводиться: агрегат **переживає зникнення оголошень**, з яких
його зібрано, і числа в ньому від цього не змінюються. Це вся причина, з якої
таблиця існує, і саме її найлегше зламати непомітно — досить додати FK на
`listings` із каскадом, і тест нижче стане єдиним, що про це скаже.

Час скрізь зсувається параметром `now=` і датами в даних, а не сном — та сама
домовленість, що в `tests/test_listing_lifecycle.py`.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import Listing, ListingStatus, PriceAggregate
from app.services import price_aggregates
from app.services.lifecycle import archive_removed_listings, delete_archived_listings
from app.services.price_aggregates import (
    BUCKET_MAX_INDEX,
    BUCKET_MIN,
    bucket_bounds,
    bucket_index,
    build_price_aggregates,
    median_from_buckets,
    purge_expired_aggregates,
    run_price_aggregation,
)

TODAY = date(2026, 9, 4)
NOW = datetime.combine(TODAY, time(12, 0), tzinfo=UTC)


def _at(day: date) -> datetime:
    """Полудень UTC — щоб зріз потрапив саме в цю добу, а не в сусідню."""
    return datetime.combine(day, time(12, 0), tzinfo=UTC)


async def seed(
    session: AsyncSession,
    olx_id: int,
    *,
    price: float | None = 25000,
    currency: str | None = "UAH",
    day: date = TODAY,
    category_id: int | None = 85,
    region_id: int | None = 25,
    city_id: int | None = 268,
    status: ListingStatus = ListingStatus.ACTIVE,
    duplicate_of_id: int | None = None,
    published_at: datetime | None = None,
) -> Listing:
    """Оголошення просто в базу: агрегації потрібні лише ціна, ключ і дата."""
    listing = Listing(
        olx_id=olx_id,
        url=f"https://www.olx.ua/d/uk/obyavlenie/test-ID{olx_id}.html",
        title="Оголошення",
        price=None if price is None else Decimal(str(price)),
        currency=currency,
        category_id=category_id,
        region_id=region_id,
        city_id=city_id,
        status=status,
        duplicate_of_id=duplicate_of_id,
        published_at=published_at if published_at is not None else _at(day),
    )
    session.add(listing)
    await session.flush()
    return listing


async def counts(session: AsyncSession) -> dict[tuple[int | None, int, date], int]:
    """Агрегати як звичайний словник `(city, bucket, day) -> кількість`."""
    rows = (await session.scalars(select(PriceAggregate))).all()
    return {(row.city_id, row.bucket, row.day): row.listings for row in rows}


# ───────────────────────────── кошики ─────────────────────────────


def test_buckets_grow_with_price() -> None:
    """Номер кошика монотонний за ціною — інакше медіана з них не рахується."""
    previous = -1
    for price in (0, 50, 100, 200, 1000, 25000, 1_000_000):
        index = bucket_index(price)
        assert index >= previous, f"кошик поїхав назад на ціні {price}"
        previous = index


def test_cheap_and_free_land_in_the_first_bucket() -> None:
    """Нуль і копійки — у кошик 0, а не помилка: «0 грн» в OLX = «договірна»."""
    assert bucket_index(0) == 0
    assert bucket_index(-5) == 0
    assert bucket_index(BUCKET_MIN - 1) == 0
    assert bucket_index(BUCKET_MIN) == 1


def test_absurd_price_is_capped() -> None:
    """Ціна з зайвими нулями не розтягує розподіл на сотні порожніх кошиків."""
    assert bucket_index(10**15) == BUCKET_MAX_INDEX


def test_bounds_and_index_agree() -> None:
    """`bucket_bounds` — справді зворотний бік `bucket_index`.

    Дві функції мусять лишатися узгодженими; без цього тесту розбіжність
    виявилася б лише як тихо неправильна медіана в майбутнього читача.

    ⚠️ Перевіряється ціна трохи ВСЕРЕДИНІ кошика, а не рівно на його межі.
    Сама межа — число невизначене: `10 ** (k / 8)` у double не потрапляє в
    точку, де `log10` дає рівно `k`, тож ціна, обчислена як верхня межа
    кошика, може лишитися в ньому ж. Для лічильника це байдуже (кожна ціна
    все одно потрапляє рівно в один кошик), а вимагати від float точності на
    межі означало б перевіряти арифметику IEEE, а не свій код.
    """
    for index in range(1, BUCKET_MAX_INDEX):
        low, high = bucket_bounds(index)
        assert high is not None
        assert bucket_index(low * 1.001) == index, f"кошик {index} не тримає власну ціну"
        assert bucket_index(high * 1.001) == index + 1, (
            f"за межею кошика {index} має бути наступний"
        )
        assert low < high, f"межі кошика {index} переставлені"


async def test_sql_and_python_bucket_formulas_agree(db_session: AsyncSession) -> None:
    """🔴 Формула кошика написана двічі — у Python і в SQL. Вони мають збігатися.

    Це ціна рішення рахувати кошик у базі (тягнути мільйони цін у Python
    заради арифметики немає сенсу). Розбіжність між двома реалізаціями
    проявилася б не помилкою, а зсунутим на один кошик розподілом — тобто
    мовчки. Перевіряються ціни на самих межах, де ця розбіжність і живе.
    """
    prices: list[float] = [1, 99, 100, 101, 133, 177, 1000, 9999, 25000, 999_999]
    # Плюс по ціні трохи всередині кожного кошика на всій шкалі: якщо
    # `log()` у Postgres і `log10()` у Python розійдуться десь у середині
    # діапазону, десяток ручних чисел цього не побачить.
    prices += [round(bucket_bounds(index)[0] * 1.05, 2) for index in range(1, BUCKET_MAX_INDEX)]
    for offset, price in enumerate(prices):
        await seed(db_session, 1000 + offset, price=price, city_id=offset)

    await build_price_aggregates(db_session, days=1, now=NOW)

    stored = {row.city_id: row.bucket for row in (await db_session.scalars(select(PriceAggregate)))}
    for offset, price in enumerate(prices):
        assert stored[offset] == bucket_index(price), f"SQL і Python розійшлись на ціні {price}"


# ──────────────────────────── наповнення ────────────────────────────


async def test_listings_of_one_key_land_in_one_row(db_session: AsyncSession) -> None:
    """Три оголошення одного ключа й однієї ціни — один рядок із лічильником 3."""
    for olx_id in (1, 2, 3):
        await seed(db_session, olx_id, price=25000)

    written = await build_price_aggregates(db_session, days=1, now=NOW)

    assert written == 1
    assert await counts(db_session) == {(268, bucket_index(25000), TODAY): 3}


async def test_different_keys_do_not_mix(db_session: AsyncSession) -> None:
    """Різне місто — різний рядок: ключ на те й ключ."""
    await seed(db_session, 1, city_id=268)
    await seed(db_session, 2, city_id=5)

    await build_price_aggregates(db_session, days=1, now=NOW)

    assert len(await counts(db_session)) == 2


async def test_currency_is_part_of_the_key(db_session: AsyncSession) -> None:
    """Гривня й долар не складаються в один розподіл — курс дня зберігати ніде."""
    await seed(db_session, 1, price=1000, currency="UAH")
    await seed(db_session, 2, price=1000, currency="USD")

    await build_price_aggregates(db_session, days=1, now=NOW)

    rows = (await db_session.scalars(select(PriceAggregate))).all()
    assert {row.currency for row in rows} == {"UAH", "USD"}


async def test_listing_without_price_is_skipped(db_session: AsyncSession) -> None:
    """Оголошення без ціни в розподіл цін не потрапляє — рахувати нічого."""
    await seed(db_session, 1, price=None)

    assert await build_price_aggregates(db_session, days=1, now=NOW) == 0


async def test_listing_without_publication_date_is_skipped(db_session: AsyncSession) -> None:
    """Без `published_at` дня не існує — приписати рядок сьогодні було б брехнею."""
    listing = await seed(db_session, 1)
    listing.published_at = None
    await db_session.flush()

    assert await build_price_aggregates(db_session, days=1, now=NOW) == 0


async def test_duplicates_are_counted_once(db_session: AsyncSession) -> None:
    """Перепост — та сама ціна вдруге, і в лічильник вона йти не має."""
    original = await seed(db_session, 1)
    await seed(db_session, 2, duplicate_of_id=original.id)

    await build_price_aggregates(db_session, days=1, now=NOW)

    assert await counts(db_session) == {(268, bucket_index(25000), TODAY): 1}


async def test_window_covers_the_backfill_days_and_not_more(db_session: AsyncSession) -> None:
    """Вікно перебудови — рівно `days` діб назад, включно з сьогоднішньою."""
    await seed(db_session, 1, day=TODAY)
    await seed(db_session, 2, day=TODAY - timedelta(days=2))
    await seed(db_session, 3, day=TODAY - timedelta(days=9))

    await build_price_aggregates(db_session, days=3, now=NOW)

    days = {day for _, _, day in await counts(db_session)}
    assert days == {TODAY, TODAY - timedelta(days=2)}


async def test_zero_window_skips_instead_of_rebuilding_everything(
    db_session: AsyncSession,
) -> None:
    """Нуль у настройці — це помилка конфігу, а не «перебудувати все»."""
    await seed(db_session, 1)

    assert await build_price_aggregates(db_session, days=0, now=NOW) == 0
    assert await counts(db_session) == {}


# ───────────────────────── ідемпотентність ─────────────────────────


async def test_second_run_does_not_double_the_numbers(db_session: AsyncSession) -> None:
    """🔴 §2 задачі дослівно: повторний прогін за ту саму дату не подвоює числа."""
    for olx_id in (1, 2, 3):
        await seed(db_session, olx_id)

    await build_price_aggregates(db_session, days=1, now=NOW)
    first = await counts(db_session)
    for _ in range(3):
        await build_price_aggregates(db_session, days=1, now=NOW)

    assert await counts(db_session) == first == {(268, bucket_index(25000), TODAY): 3}


async def test_rerun_does_not_add_rows(db_session: AsyncSession) -> None:
    """Повторний прогін переписує рядки, а не додає нові поруч."""
    await seed(db_session, 1)
    await build_price_aggregates(db_session, days=1, now=NOW)

    await build_price_aggregates(db_session, days=1, now=NOW)

    assert await db_session.scalar(select(func.count()).select_from(PriceAggregate)) == 1


async def test_topping_up_a_day_makes_the_number_fuller_not_bigger(
    db_session: AsyncSession,
) -> None:
    """Доливання даних за той самий день: число стає повним, а не подвоєним.

    Це і є той сценарій, заради якого вікно перебудови ширше за добу:
    оголошення потрапляє в базу із затримкою, і вчорашній день дозбирується
    вже після того, як минув.
    """
    await seed(db_session, 1)
    await build_price_aggregates(db_session, days=1, now=NOW)
    assert await counts(db_session) == {(268, bucket_index(25000), TODAY): 1}

    await seed(db_session, 2)
    await build_price_aggregates(db_session, days=1, now=NOW)

    assert await counts(db_session) == {(268, bucket_index(25000), TODAY): 2}


# ──────────────── §4: агрегат переживає чистку оголошень ────────────────


async def test_a_pass_bigger_than_one_insert_chunk_still_adds_up(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Прохід, що не влазить в одну вставку, записує всі рядки й не двоїть їх.

    🔴 Межа не наша, а протоколу PostgreSQL: не більше 32767 параметрів на
    запит, тобто ~4000 рядків агрегату по вісім колонок. На живих обсягах один
    `GROUP BY` дає десятки тисяч рядків, тож прохід **зобов'язаний** різатися
    на пачки — інакше `InterfaceError` і жодного запису взагалі.

    Пачка тут зменшена до трьох, щоб не сіяти тисячі оголошень: перевіряється
    сам факт розрізання й склеювання, а він від розміру не залежить. Друге
    проходження тим самим шляхом доводить, що пачки не зламали ідемпотентність:
    межа пачки не збігається з межею ключа, і рядок на стику не має подвоїтись.
    """
    monkeypatch.setattr(price_aggregates, "_INSERT_CHUNK_ROWS", 3)
    prices = [100, 200, 400, 800, 1600, 3200, 6400]
    for olx_id, price in enumerate(prices, start=1):
        await seed(db_session, olx_id, price=price)

    written = await build_price_aggregates(db_session, days=1, now=NOW)
    await build_price_aggregates(db_session, days=1, now=NOW)

    assert written == len(prices), "частина рядків загубилася між пачками"
    rows = (await db_session.scalars(select(PriceAggregate))).all()
    assert len(rows) == len(prices), "рядок на межі пачки подвоївся"
    assert sum(row.listings for row in rows) == len(prices)


async def test_aggregate_survives_the_listing_cleanup(db_session: AsyncSession) -> None:
    """🔴 §4 задачі: оголошень уже немає — агрегат на місці й числа ті самі.

    Проганяється справжня чистка з `app/services/lifecycle.py`, а не
    `DELETE` руками: перевіряти треба саме той код, який видаляє рядки в
    проді, — разом з усіма каскадами, які на `listings` навішані.
    """
    for olx_id in (1, 2, 3):
        listing = await seed(db_session, olx_id, day=TODAY - timedelta(days=1))
        listing.status = ListingStatus.REMOVED
        listing.removed_at = NOW - timedelta(days=settings.listing_archive_after_days + 1)
    await db_session.flush()

    await build_price_aggregates(db_session, days=3, now=NOW)
    before = await counts(db_session)
    assert before, "агрегат має існувати ще до чистки, інакше тест нічого не доводить"

    # Обидва кроки життєвого циклу: архівування, потім видалення назавжди.
    assert await archive_removed_listings(db_session, limit=100, now=NOW) == 3

    # 🔴 Два різні годинники, і це навмисно. `archive_removed_listings` ставить
    # `archived_at=func.now()` — годинником БД, спільним для всього проходу
    # (`app/services/lifecycle.py`), а не переданим `now`. Тож «пізніше» треба
    # рахувати від справжньої мітки, а не від замороженого `NOW`: інакше вікно
    # видалення прив'язується до календарної дати й тест гниє від плину часу —
    # рівно те, що сталося 05.09.2026 (§7.9 п. 47 `docs/roadmap.md`).
    archived_at = await db_session.scalar(select(func.min(Listing.archived_at)))
    assert archived_at is not None, "архівування не проставило `archived_at`"
    later = archived_at + timedelta(days=settings.listing_delete_after_days + 1)
    assert await delete_archived_listings(db_session, limit=100, now=later) == 3
    assert await db_session.scalar(select(func.count()).select_from(Listing)) == 0

    assert await counts(db_session) == before, "чистка оголошень зачепила агрегат"


async def test_aggregate_outlives_listing_max_age_days(db_session: AsyncSession) -> None:
    """Той самий §4 з іншого боку: строк агрегату — не `listing_max_age_days`.

    Порядок величини строку зберігання агрегату — місяці, а не дні; тест
    прив'язаний до настройки, а не до числа, щоб не ламатися від її зміни.
    """
    assert settings.price_aggregate_retention_days > settings.listing_max_age_days * 10

    old = TODAY - timedelta(days=settings.listing_max_age_days + 30)
    await seed(db_session, 1, day=old)
    await build_price_aggregates(db_session, days=40, now=NOW)

    assert await purge_expired_aggregates(db_session, now=NOW) == 0
    assert {day for _, _, day in await counts(db_session)} == {old}


# ─────────────────────────── строк зберігання ───────────────────────────


async def test_expired_aggregates_are_purged(db_session: AsyncSession) -> None:
    """Агрегат, старший за строк, зникає — строк явний і кінцевий."""
    expired = TODAY - timedelta(days=settings.price_aggregate_retention_days + 1)
    db_session.add(PriceAggregate(currency="UAH", day=expired, bucket=1, listings=5))
    db_session.add(PriceAggregate(currency="UAH", day=TODAY, bucket=1, listings=7))
    await db_session.flush()

    assert await purge_expired_aggregates(db_session, now=NOW) == 1

    rows = (await db_session.scalars(select(PriceAggregate))).all()
    assert [row.day for row in rows] == [TODAY]


async def test_zero_retention_skips_instead_of_wiping(db_session: AsyncSession) -> None:
    """Нуль у строку — помилка конфігу, а не наказ стерти все сховище."""
    db_session.add(PriceAggregate(currency="UAH", day=TODAY, bucket=1, listings=7))
    await db_session.flush()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings, "price_aggregate_retention_days", 0)
        assert await purge_expired_aggregates(db_session, now=NOW) == 0

    assert await db_session.scalar(select(func.count()).select_from(PriceAggregate)) == 1


async def test_full_pass_reports_what_it_did(db_session: AsyncSession) -> None:
    """`run_price_aggregation` — це обидва кроки й підсумок по кожному."""
    await seed(db_session, 1)
    db_session.add(
        PriceAggregate(
            currency="UAH",
            day=TODAY - timedelta(days=settings.price_aggregate_retention_days + 1),
            bucket=1,
            listings=5,
        )
    )
    await db_session.flush()

    report = await run_price_aggregation(db_session, days=2, now=NOW)

    assert report.as_dict() == {"days": 2, "rows": 1, "purged": 1}


# ───────────────────── форма відповідає на питання ─────────────────────


def test_median_falls_into_the_bucket_that_holds_it() -> None:
    """Заради цього обрано гістограму: медіана рахується з кошиків, і вона там.

    Розподіл із важким хвостом — той самий випадок, у якому середнє бреше, а
    медіана ні: одне оголошення за мільйон не має зсувати «типову ціну».
    """
    counts_by_bucket = {bucket_index(1000): 9, bucket_index(1_000_000): 1}

    low, high = median_from_buckets(counts_by_bucket)  # type: ignore[misc]

    assert high is not None
    assert low <= 1000 < high, "медіана має лежати в кошику тисячі, а не поїхати за хвостом"


def test_buckets_of_two_days_add_up() -> None:
    """🔴 Чому форма переживає доливання: кошики двох днів складаються.

    Перцентилі так не вміють — медіану за два дні не дістати з двох денних
    медіан. Ця перевірка й є доказом, що обрана форма відповідає на питання
    «за тиждень», а не лише «за добу».
    """
    monday = {bucket_index(1000): 3, bucket_index(2000): 1}
    tuesday = {bucket_index(1000): 1, bucket_index(2000): 5}

    merged = {index: monday.get(index, 0) + tuesday.get(index, 0) for index in monday | tuesday}

    assert median_from_buckets(merged) == bucket_bounds(bucket_index(2000))


def test_empty_distribution_has_no_median() -> None:
    """Порожній розподіл — `None`, а не нуль: «нуль гривень» тут неправда."""
    assert median_from_buckets({}) is None


async def test_utc_range_hint_does_not_change_rows(db_session: AsyncSession) -> None:
    """Надлишкові межі по `published_at` не відкидають нічого — навіть на краю доби.

    🔴 Сторож підказки планувальнику. Вибірку визначає `cast(published_at,
    Date)`, а межі по сирій колонці стоять поруч лише для того, щоб
    планувальник узяв `ix_listings_price_aggregation` (по виразу
    `timestamptz → date` індексу не збудувати: він STABLE). Запас там ±1 доба
    саме тому, що `cast` рахується в часовому поясі сесії, а межі — в UTC, і
    зійтися вони зобов'язані в будь-якому поясі.

    Найнебезпечніше місце — не середина доби, а її край: оголошення о 00:00 і
    о 23:59 першого й останнього дня вікна. Якби запас колись зрізали до нуля,
    впало б саме тут, а не на рівних числах.
    """
    first_day = TODAY - timedelta(days=2)
    edges = {
        # Перша й остання мить першого дня вікна…
        1: datetime.combine(first_day, time(0, 0), tzinfo=UTC),
        2: datetime.combine(first_day, time(23, 59, 59), tzinfo=UTC),
        # …і останнього.
        3: datetime.combine(TODAY, time(0, 0), tzinfo=UTC),
        4: datetime.combine(TODAY, time(23, 59, 59), tzinfo=UTC),
    }
    for olx_id, moment in edges.items():
        await seed(db_session, olx_id, published_at=moment)

    await build_price_aggregates(db_session, days=3, now=NOW)

    # Усі чотири на місці: жодну крайню мить межі не з'їли.
    assert sum((await counts(db_session)).values()) == len(edges)
