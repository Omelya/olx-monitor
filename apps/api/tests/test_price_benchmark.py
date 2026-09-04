"""Бенчмарк ціни: вердикт, межі кошика, вибір сегмента й чесне «не знаю».

Місія М8, критерій 5 — споживач сховища `price_aggregates`. Саме сховище й
його наповнення перевіряє `tests/test_price_aggregates.py`; тут — **читач**.

Три речі, які тут доводяться і які найлегше зламати «зручнішим» кодом:

1. **Межі кошика доїжджають назовні нерозмитими.** Не середина, не округлення,
   не одне число — рівно `[median_low, median_high)`, як їх повернув
   `median_from_buckets()`. Ціна всередині цих меж дає `within`, а не
   вимушений вибір між «вище» й «нижче».
2. **Валюти не зводяться.** Медіана для оголошення в USD рахується лише за
   рядками `currency = 'USD'`; чужа валюта в розподіл не підмішується навіть
   тоді, коли своєї бракує.
3. **Сегмент без даних дає названий стан `unknown`**, а не нуль і не порожній
   діапазон.

Дані кладуться **прямо в `price_aggregates`**, а не збираються з оголошень:
перевіряється читач, і зайвий прохід агрегації робив би тест ще й тестом
письменника — тобто ламався б від чужих змін. Виняток — один тест наскрізного
шляху, де агрегати справді будуються з оголошень.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Filter, FilterMatch, Listing, ListingWatch, PriceAggregate, User
from app.schemas.price_benchmark import BenchmarkVerdict, SegmentScope
from app.services.price_aggregates import bucket_bounds, bucket_index, build_price_aggregates
from app.services.price_benchmark import (
    BENCHMARK_WINDOW_DAYS,
    MIN_SEGMENT_LISTINGS,
    ListingNotFoundError,
    PriceBenchmarkService,
)
from tests.conftest import auth_headers, create_user_with_tokens, error_code

TODAY = date(2026, 9, 4)
NOW = datetime.combine(TODAY, time(12, 0), tzinfo=UTC)

CATEGORY = 85
REGION = 25
CITY = 268


def _at(day: date) -> datetime:
    """Полудень UTC — щоб доба була однозначною в будь-якому поясі сесії."""
    return datetime.combine(day, time(12, 0), tzinfo=UTC)


async def put_bucket(
    session: AsyncSession,
    *,
    price: float,
    listings: int,
    currency: str = "UAH",
    day: date = TODAY,
    category_id: int | None = CATEGORY,
    region_id: int | None = REGION,
    city_id: int | None = CITY,
) -> int:
    """Покласти в сховище `listings` оголошень із ціною десь коло `price`.

    Кошик рахує та сама `bucket_index`, що й письменник: тест не має права
    знати номери напам'ять — інакше він розійшовся б зі шкалою мовчки.
    """
    index = bucket_index(price)
    session.add(
        PriceAggregate(
            category_id=category_id,
            region_id=region_id,
            city_id=city_id,
            currency=currency,
            day=day,
            bucket=index,
            listings=listings,
        )
    )
    await session.flush()
    return index


async def seed_listing(
    session: AsyncSession,
    olx_id: int,
    *,
    price: float | None = 25000,
    currency: str | None = "UAH",
    category_id: int | None = CATEGORY,
    region_id: int | None = REGION,
    city_id: int | None = CITY,
    day: date = TODAY,
) -> Listing:
    listing = Listing(
        olx_id=olx_id,
        url=f"https://www.olx.ua/d/uk/obyavlenie/test-ID{olx_id}.html",
        title="Оголошення",
        price=None if price is None else Decimal(str(price)),
        currency=currency,
        category_id=category_id,
        region_id=region_id,
        city_id=city_id,
        published_at=_at(day),
    )
    session.add(listing)
    await session.flush()
    return listing


def service(session: AsyncSession) -> PriceBenchmarkService:
    return PriceBenchmarkService(session)


# ───────────────────────── вердикт і межі кошика ─────────────────────────


@pytest.mark.parametrize(
    ("price", "expected"),
    [
        # Медіана лежить у кошику ціни 25 000; його межі — приблизно
        # [23 714, 31 623). Точні числа тест не пише руками (див. нижче), а
        # бере з `bucket_bounds` — інакше він фіксував би шкалу, а не читача.
        (5000, BenchmarkVerdict.BELOW),
        (25000, BenchmarkVerdict.WITHIN),
        (200000, BenchmarkVerdict.ABOVE),
    ],
)
async def test_verdict_against_median_bucket(
    db_session: AsyncSession, price: float, expected: BenchmarkVerdict
) -> None:
    """Нижче кошика — `below`, усередині — `within`, вище — `above`."""
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS)

    result = await service(db_session).for_price(
        price=Decimal(str(price)),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.verdict is expected


async def test_bounds_are_the_bucket_itself(db_session: AsyncSession) -> None:
    """🔴 Назовні йдуть саме межі кошика — не середина й не одне число.

    Це головна вимога задачі: `median_from_buckets()` повертає діапазон, і
    згладити його до «медіана ≈ 27 668» означало б збрехати про точність.
    """
    index = await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS)
    low, high = bucket_bounds(index)

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.median_low == low
    assert result.median_high == high
    # Ціна всередині меж — і саме тому вердикт «у межах типової».
    assert low <= 25000 < (high if high is not None else float("inf"))
    assert result.verdict is BenchmarkVerdict.WITHIN


async def test_price_inside_median_bucket_is_within_not_above_or_below(
    db_session: AsyncSession,
) -> None:
    """Будь-яка ціна з медіанного кошика — `within`, хоч би де в ньому стояла.

    Окремо від тесту вище, бо перевіряє саме те, що всередині кошика немає
    «ближчої до верху» половини: кошик неподільний.
    """
    index = await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS)
    low, high = bucket_bounds(index)
    assert high is not None

    benchmark = service(db_session)
    for price in (low, (low + high) / 2, high - 1):
        result = await benchmark.for_price(
            price=Decimal(str(price)),
            currency="UAH",
            category_id=CATEGORY,
            region_id=REGION,
            city_id=CITY,
            now=NOW,
        )
        assert result.verdict is BenchmarkVerdict.WITHIN, price


async def test_median_bucket_is_the_middle_of_the_distribution(db_session: AsyncSession) -> None:
    """Медіана — саме медіана: важить кількість оголошень, а не кількість кошиків."""
    # Один дешевий кошик з великою вагою переважує два дорогі з малою.
    cheap = await put_bucket(db_session, price=5000, listings=100)
    await put_bucket(db_session, price=25000, listings=5, day=TODAY - timedelta(days=1))
    await put_bucket(db_session, price=90000, listings=5, day=TODAY - timedelta(days=2))

    result = await service(db_session).for_price(
        price=Decimal("5000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert (result.median_low, result.median_high) == bucket_bounds(cheap)
    assert result.listings == 110
    assert result.verdict is BenchmarkVerdict.WITHIN


async def test_buckets_of_different_days_are_summed(db_session: AsyncSession) -> None:
    """Кошики днів складаються за номером — уся суть обраної форми сховища."""
    for offset in range(3):
        await put_bucket(db_session, price=25000, listings=20, day=TODAY - timedelta(days=offset))

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.listings == 60


async def test_top_bucket_has_no_ceiling(db_session: AsyncSession) -> None:
    """Медіана в останньому кошику — `median_high: None`, тобто «і вище».

    І будь-яка ціна в ньому — `within`: стелі немає, отже «дорожче за типову»
    сказати нема відносно чого.
    """
    await put_bucket(db_session, price=10**9, listings=MIN_SEGMENT_LISTINGS)

    result = await service(db_session).for_price(
        price=Decimal("10000000000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.median_high is None
    assert result.verdict is BenchmarkVerdict.WITHIN


# ───────────────────────────── чесне «не знаю» ─────────────────────────────


async def test_empty_segment_is_unknown(db_session: AsyncSession) -> None:
    """🔴 Сегмент без даних — названий стан, а не нуль і не порожній діапазон."""
    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.verdict is BenchmarkVerdict.UNKNOWN
    assert result.median_low is None
    assert result.median_high is None
    assert result.listings == 0
    assert result.scope is None
    # Ціну й валюту відповідь усе одно несе: питання ставили саме про них.
    assert result.price == Decimal("25000")
    assert result.currency == "UAH"


async def test_thin_segment_is_unknown(db_session: AsyncSession) -> None:
    """Даних менше за поріг — теж «не знаю»: медіана трьох рядків це не бенчмарк."""
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS - 1)

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.verdict is BenchmarkVerdict.UNKNOWN
    assert result.listings == 0


async def test_threshold_is_inclusive(db_session: AsyncSession) -> None:
    """Рівно поріг — уже відповідь: межа названа, і вона не «строго більше»."""
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS)

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.verdict is not BenchmarkVerdict.UNKNOWN
    assert result.listings == MIN_SEGMENT_LISTINGS


async def test_listing_without_price_is_unknown(db_session: AsyncSession) -> None:
    """Ціни немає («договірна») — порівнювати нічого, і це не помилка."""
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS)

    result = await service(db_session).for_price(
        price=None,
        currency=None,
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.verdict is BenchmarkVerdict.UNKNOWN
    assert result.price is None


async def test_data_outside_window_does_not_count(db_session: AsyncSession) -> None:
    """Старше за вікно — не в розподілі: бенчмарк про теперішній ринок."""
    await put_bucket(
        db_session,
        price=25000,
        listings=MIN_SEGMENT_LISTINGS * 10,
        day=TODAY - timedelta(days=BENCHMARK_WINDOW_DAYS),
    )

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.verdict is BenchmarkVerdict.UNKNOWN


async def test_window_edge_day_still_counts(db_session: AsyncSession) -> None:
    """Найдавніший день вікна — усередині: межа включна з обох боків."""
    await put_bucket(
        db_session,
        price=25000,
        listings=MIN_SEGMENT_LISTINGS,
        day=TODAY - timedelta(days=BENCHMARK_WINDOW_DAYS - 1),
    )

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.listings == MIN_SEGMENT_LISTINGS


# ───────────────────────────────── валюти ─────────────────────────────────


async def test_other_currency_is_not_mixed_in(db_session: AsyncSession) -> None:
    """🔴 Розподіл чужої валюти не підмішується — навіть коли своєї бракує.

    Найважливіший тест файлу. Шкала кошиків спільна для всіх валют, тож
    USD 1000 і UAH 1000 лягають в один кошик; складені разом вони дали б
    відповідь, яка виглядає як бенчмарк і не є ним.
    """
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS * 10, currency="UAH")

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="USD",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.verdict is BenchmarkVerdict.UNKNOWN
    assert result.listings == 0
    assert result.currency == "USD"


async def test_each_currency_answers_from_its_own_rows(db_session: AsyncSession) -> None:
    """Дві валюти в одному сегменті — дві відповіді, кожна за своїми рядками."""
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS, currency="UAH")
    await put_bucket(db_session, price=700, listings=MIN_SEGMENT_LISTINGS, currency="USD")

    benchmark = service(db_session)
    uah = await benchmark.for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )
    usd = await benchmark.for_price(
        price=Decimal("700"),
        currency="USD",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert uah.verdict is BenchmarkVerdict.WITHIN
    assert usd.verdict is BenchmarkVerdict.WITHIN
    # Різні шкали — різні межі; якби валюти складались, вони б збіглися.
    assert uah.median_low != usd.median_low
    assert uah.listings == usd.listings == MIN_SEGMENT_LISTINGS


# ──────────────────────────── вибір сегмента ────────────────────────────


async def test_city_segment_is_preferred(db_session: AsyncSession) -> None:
    """Дані по місту є — беремо їх, а не ширший зріз."""
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS, city_id=CITY)
    await put_bucket(db_session, price=90000, listings=MIN_SEGMENT_LISTINGS * 10, city_id=None)

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.scope is SegmentScope.CITY
    assert result.listings == MIN_SEGMENT_LISTINGS


async def test_falls_back_to_region_when_city_is_thin(db_session: AsyncSession) -> None:
    """Даних у місті замало — зріз розширюється до області, і це видно в `scope`.

    ⚠️ Зріз по області — це рядки з `city_id IS NULL`, а **не** сума міст:
    `NULL` у гео — власний ключ (`app/models/price_aggregate.py`).
    """
    await put_bucket(db_session, price=25000, listings=3, city_id=CITY)
    await put_bucket(db_session, price=90000, listings=MIN_SEGMENT_LISTINGS, city_id=None)

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.scope is SegmentScope.REGION
    # Три оголошення міста в область не долились: зрізи не складаються.
    assert result.listings == MIN_SEGMENT_LISTINGS
    assert result.verdict is BenchmarkVerdict.BELOW


async def test_falls_back_to_country_when_region_is_thin(db_session: AsyncSession) -> None:
    """Ні місто, ні область не набрали — лишається зріз без гео."""
    await put_bucket(db_session, price=25000, listings=3, city_id=CITY)
    await put_bucket(db_session, price=25000, listings=3, city_id=None)
    await put_bucket(
        db_session,
        price=90000,
        listings=MIN_SEGMENT_LISTINGS,
        region_id=None,
        city_id=None,
    )

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.scope is SegmentScope.COUNTRY
    assert result.listings == MIN_SEGMENT_LISTINGS


async def test_listing_without_city_starts_from_region(db_session: AsyncSession) -> None:
    """🔴 В оголошення без міста немає зрізу «місто» — і підставляти його нічим.

    Це відповідь на «а якщо гео бракує»: зріз по місту не вигадується, беруть
    наступний за шириною, і клієнт бачить `scope: region`, тобто знає, що
    відповідь ширша.
    """
    await put_bucket(db_session, price=5000, listings=MIN_SEGMENT_LISTINGS * 10, city_id=CITY)
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS, city_id=None)

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=None,
        now=NOW,
    )

    assert result.scope is SegmentScope.REGION
    # Рядки міста не потрапили в зріз, хоч їх і більше.
    assert result.listings == MIN_SEGMENT_LISTINGS


async def test_listing_without_any_geo_uses_country(db_session: AsyncSession) -> None:
    """Ні міста, ні області — лишається сама категорія."""
    await put_bucket(
        db_session,
        price=25000,
        listings=MIN_SEGMENT_LISTINGS,
        region_id=None,
        city_id=None,
    )

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=None,
        city_id=None,
        now=NOW,
    )

    assert result.scope is SegmentScope.COUNTRY
    assert result.verdict is BenchmarkVerdict.WITHIN


async def test_category_is_never_dropped(db_session: AsyncSession) -> None:
    """Категорія не відкидається ніколи: медіана по всьому OLX ні з чим не порівнюють."""
    await put_bucket(
        db_session,
        price=25000,
        listings=MIN_SEGMENT_LISTINGS * 10,
        category_id=None,
        region_id=None,
        city_id=None,
    )

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.verdict is BenchmarkVerdict.UNKNOWN


async def test_other_category_is_not_borrowed(db_session: AsyncSession) -> None:
    """Чужа категорія в зріз не потрапляє — це інший ринок."""
    await put_bucket(
        db_session, price=25000, listings=MIN_SEGMENT_LISTINGS * 10, category_id=CATEGORY + 1
    )

    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        now=NOW,
    )

    assert result.verdict is BenchmarkVerdict.UNKNOWN


# ──────────────────────────────── видимість ────────────────────────────────


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def test_listing_seen_through_own_filter(db_session: AsyncSession) -> None:
    """Оголошення, яке знайшов фільтр людини, — видиме."""
    user = await _user(db_session, "seen-filter@example.com")
    listing = await seed_listing(db_session, 1001)
    own = Filter(user_id=user.id, name="Свій", params={})
    db_session.add(own)
    await db_session.flush()
    db_session.add(FilterMatch(filter_id=own.id, listing_id=listing.id))
    await db_session.flush()
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS)

    result = await service(db_session).for_listing(user.id, listing.id)

    assert result.verdict is BenchmarkVerdict.WITHIN


async def test_listing_seen_through_own_watch(db_session: AsyncSession) -> None:
    """Оголошення, за яким людина стежить, — теж видиме: шляхів рівно два."""
    user = await _user(db_session, "seen-watch@example.com")
    listing = await seed_listing(db_session, 1002)
    db_session.add(ListingWatch(user_id=user.id, listing_id=listing.id))
    await db_session.flush()
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS)

    result = await service(db_session).for_listing(user.id, listing.id)

    assert result.verdict is BenchmarkVerdict.WITHIN


async def test_someone_elses_listing_is_not_found(db_session: AsyncSession) -> None:
    """Чуже оголошення нерозрізненне від неіснуючого — 404, а не 403."""
    owner = await _user(db_session, "owner@example.com")
    stranger = await _user(db_session, "stranger@example.com")
    listing = await seed_listing(db_session, 1003)
    own = Filter(user_id=owner.id, name="Чужий", params={})
    db_session.add(own)
    await db_session.flush()
    db_session.add(FilterMatch(filter_id=own.id, listing_id=listing.id))
    await db_session.flush()

    with pytest.raises(ListingNotFoundError):
        await service(db_session).for_listing(stranger.id, listing.id)


async def test_missing_listing_is_not_found(db_session: AsyncSession) -> None:
    """Неіснуюче оголошення — той самий 404."""
    user = await _user(db_session, "nobody@example.com")

    with pytest.raises(ListingNotFoundError):
        await service(db_session).for_listing(user.id, 999_999)


async def test_listing_visible_through_several_filters_is_one_answer(
    db_session: AsyncSession,
) -> None:
    """Три фільтри знайшли те саме оголошення — відповідь одна, не три.

    `EXISTS`, а не `JOIN`: інакше `scalar()` віддав би перший рядок з трьох
    однакових, і помилка сховалася б за правильною відповіддю.
    """
    user = await _user(db_session, "many-filters@example.com")
    listing = await seed_listing(db_session, 1004)
    for name in ("Перший", "Другий", "Третій"):
        own = Filter(user_id=user.id, name=name, params={})
        db_session.add(own)
        await db_session.flush()
        db_session.add(FilterMatch(filter_id=own.id, listing_id=listing.id))
    await db_session.flush()
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS)

    result = await service(db_session).for_listing(user.id, listing.id)

    assert result.listings == MIN_SEGMENT_LISTINGS


# ────────────────────────────── наскрізний шлях ──────────────────────────────


async def test_end_to_end_from_listings_through_aggregates(db_session: AsyncSession) -> None:
    """Оголошення → агрегація → бенчмарк, без підкладання рядків руками.

    Єдиний тест, який іде повним шляхом: він доводить, що читач і письменник
    домовились про ключ і про шкалу — тобто що дві реалізації формули кошика
    дають той самий номер не лише в тесті письменника.
    """
    for index in range(MIN_SEGMENT_LISTINGS):
        await seed_listing(db_session, 2000 + index, price=25000)
    await build_price_aggregates(db_session, days=1, now=NOW)

    cheap = await seed_listing(db_session, 3000, price=5000)
    user = await _user(db_session, "e2e@example.com")
    db_session.add(ListingWatch(user_id=user.id, listing_id=cheap.id))
    await db_session.flush()

    result = await service(db_session).for_listing(user.id, cheap.id)

    assert result.verdict is BenchmarkVerdict.BELOW
    assert result.scope is SegmentScope.CITY
    assert result.listings == MIN_SEGMENT_LISTINGS
    assert result.median_low is not None


# ─────────────────────────────────── HTTP ───────────────────────────────────


async def _watched_listing(
    session: AsyncSession, email: str, olx_id: int, *, price: float
) -> Listing:
    """Оголошення, за яким щойно зареєстрована людина стежить, — вхід для HTTP-тесту.

    Стеження, а не фільтр: шлях коротший на дві сутності, а видимість дає ту
    саму (обидва шляхи вже перевірені вище, на рівні сервісу).
    """
    listing = await seed_listing(session, olx_id, price=price)
    user_id = await session.scalar(select(User.id).where(User.email == email))
    assert user_id is not None
    session.add(ListingWatch(user_id=user_id, listing_id=listing.id))
    await session.flush()
    return listing


async def test_endpoint_returns_bounds(client: AsyncClient, db_session: AsyncSession) -> None:
    """Ендпоінт віддає рівно межі кошика — перевірка контракту, а не логіки."""
    email = "http-benchmark@example.com"
    tokens = await create_user_with_tokens(client, email)
    listing = await _watched_listing(db_session, email, 4001, price=5000)
    index = await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS)
    await db_session.commit()

    response = await client.get(
        f"/listings/{listing.id}/price-benchmark",
        headers=auth_headers(tokens["access_token"]),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    low, high = bucket_bounds(index)
    assert body["verdict"] == "below"
    assert body["median_low"] == pytest.approx(low)
    assert body["median_high"] == pytest.approx(high)
    assert body["scope"] == "city"
    assert body["listings"] == MIN_SEGMENT_LISTINGS
    assert body["window_days"] == BENCHMARK_WINDOW_DAYS


async def test_endpoint_unknown_segment(client: AsyncClient, db_session: AsyncSession) -> None:
    """Сегмент без даних — 200 і `unknown`, а не 404 і не порожній діапазон."""
    email = "http-unknown@example.com"
    tokens = await create_user_with_tokens(client, email)
    listing = await _watched_listing(db_session, email, 4002, price=5000)
    await db_session.commit()

    response = await client.get(
        f"/listings/{listing.id}/price-benchmark",
        headers=auth_headers(tokens["access_token"]),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verdict"] == "unknown"
    assert body["median_low"] is None
    assert body["median_high"] is None
    assert body["scope"] is None
    assert body["listings"] == 0


async def test_endpoint_requires_auth(client: AsyncClient) -> None:
    """Без токена — 401, як і всюди."""
    response = await client.get("/listings/1/price-benchmark")

    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


async def test_endpoint_hides_foreign_listing(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Чуже оголошення — 404 із власним кодом помилки."""
    tokens = await create_user_with_tokens(client, "http-stranger@example.com")
    listing = await seed_listing(db_session, 4003, price=5000)
    await db_session.commit()

    response = await client.get(
        f"/listings/{listing.id}/price-benchmark",
        headers=auth_headers(tokens["access_token"]),
    )

    assert response.status_code == 404
    assert error_code(response) == "listing_not_found"
