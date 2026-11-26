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
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Filter, FilterMatch, Listing, ListingWatch, PriceAggregate, User
from app.schemas.price_benchmark import BenchmarkPrecision, BenchmarkVerdict, SegmentScope
from app.services.price_aggregates import bucket_bounds, bucket_index, build_price_aggregates
from app.services.price_benchmark import (
    BENCHMARK_WINDOW_DAYS,
    MIN_SEGMENT_LISTINGS,
    ListingNotFoundError,
    PriceBenchmarkService,
)
from tests.conftest import auth_headers, create_user_with_tokens, error_code

#: Не фіксована дата: частина тестів (ендпоінт, `CheapPriceNotifier`) рахує
#: вікно від справжнього «зараз», і зашита дата через `BENCHMARK_WINDOW_DAYS`
#: днів випадала з нього — так 2026-09-04 поклала 23 тести наприкінці листопада.
TODAY = datetime.now(UTC).date()
NOW = datetime.combine(TODAY, time(12, 0), tzinfo=UTC)

CATEGORY = 85
REGION = 25
CITY = 268

#: Марка з гілки «Легкові автомобілі» (108) — саме такий id лежить у живих
#: авто-оголошеннях, і саме на ньому спрацьовує конфіг підсегментів; сама 108
#: в оголошенні не буває. Той самий id, що у `tests/test_price_subsegments.py`.
KIA = 1037
#: Категорія поза будь-яким конфігом підсегментів: її поведінка не сміє
#: змінитись. 1 — «Нерухомість», корінь власної гілки.
UNCONFIGURED_CATEGORY = 1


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
    subsegment: str | None = None,
) -> int:
    """Покласти в сховище `listings` оголошень із ціною десь коло `price`.

    Кошик рахує та сама `bucket_index`, що й письменник: тест не має права
    знати номери напам'ять — інакше він розійшовся б зі шкалою мовчки.

    `subsegment` за замовчуванням `None` — тобто базовий сегмент категорії,
    рівно те, що було до появи підсегментів. Тести, які про підсегмент нічого
    не кажуть, і далі описують ту саму поведінку.
    """
    index = bucket_index(price)
    session.add(
        PriceAggregate(
            category_id=category_id,
            region_id=region_id,
            city_id=city_id,
            subsegment=subsegment,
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


# ─────────────────── сходинка точності ключа (`precision`) ───────────────────
#
# 🔴 Постановка власника дослівно: Ceed і Sportage — та сама марка, той самий
# рік, різні цінові рівні — мусять дати **різні** медіани, кожен проти своєї
# моделі. До появи підсегмента в ключі читача вони давали одну медіану на
# двох, бо `category_id` для авто — це марка, а не модель.


def _car_params(model: str, year: str) -> list[dict[str, Any]]:
    """`params[]` тієї форми, у якій його віддає OLX і зберігає `raw`.

    Та сама форма, що у фікстурі `tests/test_price_subsegments.py`: рік
    приходить із `type="input"` (перевірено на 37 037 живих рядках), решта —
    `select`. Тест спирається саме на форму значення, а не на заявлений тип.
    """
    return [
        {
            "key": "model",
            "name": "Модель",
            "type": "select",
            "value": {"key": model, "label": model.upper()},
        },
        {
            "key": "motor_year",
            "name": "Рік випуску",
            "type": "input",
            "value": {"key": year, "label": year},
        },
    ]


async def _car(
    session: AsyncSession,
    olx_id: int,
    *,
    price: float,
    model: str | None = "ceed",
    year: str = "2015",
    category_id: int | None = KIA,
) -> Listing:
    """Авто-оголошення з моделлю й роком у `raw->'params'`, видиме його власнику.

    Видимість тут дає стеження — найкоротший із двох шляхів; сам вибір шляху
    перевірено окремо в блоці «видимість».
    """
    listing = await seed_listing(
        session, olx_id, price=price, category_id=category_id, city_id=CITY, region_id=REGION
    )
    listing.raw = {"id": olx_id, "params": [] if model is None else _car_params(model, year)}
    await session.flush()
    return listing


async def _watch(session: AsyncSession, user_id: int, listing: Listing) -> None:
    session.add(ListingWatch(user_id=user_id, listing_id=listing.id))
    await session.flush()


async def test_two_models_of_one_make_get_their_own_medians(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Ceed і Sportage тієї самої марки й року — **різні** медіани.

    Головний тест задачі, і він навмисно йде через `for_listing()`, а не через
    `for_price()`: підсегмент має бути **прочитаний з оголошення** тим самим
    виразом, яким його писав агрегат. На старому коді (ключ без підсегмента)
    обидва оголошення отримали б медіану марки, тобто одну на двох, — тест
    падав би саме на цьому `!=`.
    """
    email = "two-models@example.com"
    await create_user_with_tokens(client, email)
    user_id = await db_session.scalar(select(User.id).where(User.email == email))
    assert user_id is not None

    # Два сегменти однієї марки, рознесені по ціні: Ceed дешевший, Sportage
    # дорожчий — так вони й стоять на ринку.
    await put_bucket(
        db_session,
        price=12000,
        listings=MIN_SEGMENT_LISTINGS,
        category_id=KIA,
        subsegment="model=ceed;year=2014-2015",
    )
    await put_bucket(
        db_session,
        price=40000,
        listings=MIN_SEGMENT_LISTINGS,
        category_id=KIA,
        subsegment="model=sportage;year=2014-2015",
    )
    # І «уся марка» теж набирає даних — саме цей рядок обидва брали раніше.
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS, category_id=KIA)

    ceed = await _car(db_session, 5101, price=12000, model="ceed")
    sportage = await _car(db_session, 5102, price=40000, model="sportage")
    await _watch(db_session, user_id, ceed)
    await _watch(db_session, user_id, sportage)
    await db_session.commit()

    benchmark = service(db_session)
    ceed_result = await benchmark.for_listing(user_id, ceed.id)
    sportage_result = await benchmark.for_listing(user_id, sportage.id)

    # Головне твердження: медіани різні, і кожна — проти своєї моделі.
    assert ceed_result.median_low != sportage_result.median_low
    assert ceed_result.median_low == bucket_bounds(bucket_index(12000))[0]
    assert sportage_result.median_low == bucket_bounds(bucket_index(40000))[0]
    # Обидва — проти власного точного ключа, і обидва це кажуть.
    assert ceed_result.precision is BenchmarkPrecision.EXACT
    assert sportage_result.precision is BenchmarkPrecision.EXACT
    # Кожен стоїть у межах типової **для своєї** моделі — а не «дешевий» і
    # «дорогий» проти спільної медіани марки, як було до задачі.
    assert ceed_result.verdict is BenchmarkVerdict.WITHIN
    assert sportage_result.verdict is BenchmarkVerdict.WITHIN


async def test_rare_model_falls_back_to_model_level(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """«Модель+рік» не набрала — відповідь із рівня «модель», і `precision` це каже."""
    email = "rare-model@example.com"
    await create_user_with_tokens(client, email)
    user_id = await db_session.scalar(select(User.id).where(User.email == email))
    assert user_id is not None

    # Рік — на один рядок менше за поріг, сама модель — рівно поріг.
    await put_bucket(
        db_session,
        price=12000,
        listings=MIN_SEGMENT_LISTINGS - 1,
        category_id=KIA,
        subsegment="model=ceed;year=2014-2015",
    )
    await put_bucket(
        db_session,
        price=30000,
        listings=MIN_SEGMENT_LISTINGS,
        category_id=KIA,
        subsegment="model=ceed",
    )

    listing = await _car(db_session, 5103, price=12000, model="ceed")
    await _watch(db_session, user_id, listing)
    await db_session.commit()

    result = await service(db_session).for_listing(user_id, listing.id)

    assert result.precision is BenchmarkPrecision.MODEL
    assert result.median_low == bucket_bounds(bucket_index(30000))[0]
    assert result.listings == MIN_SEGMENT_LISTINGS
    # Вужчий рівень не «долився» ширшим: зрізи не складаються.
    assert result.listings != MIN_SEGMENT_LISTINGS * 2 - 1


async def test_listing_without_model_starts_at_category(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Моделі в оголошення немає — сходинка починається з базового рівня.

    І жодного мовчазного підставляння: рядок «модель невідома» — це **окремий
    ключ**, а не «будь-яка модель». Тому сегмент `model=ceed`, навіть маючи
    вдосталь даних, цьому оголошенню не дістається.
    """
    email = "no-model@example.com"
    await create_user_with_tokens(client, email)
    user_id = await db_session.scalar(select(User.id).where(User.email == email))
    assert user_id is not None

    # Чужий сегмент із надлишком даних — саме той, якого брати не можна.
    await put_bucket(
        db_session,
        price=99000,
        listings=MIN_SEGMENT_LISTINGS * 3,
        category_id=KIA,
        subsegment="model=ceed",
    )
    # Свій, базовий.
    await put_bucket(db_session, price=25000, listings=MIN_SEGMENT_LISTINGS, category_id=KIA)

    listing = await _car(db_session, 5104, price=25000, model=None)
    await _watch(db_session, user_id, listing)
    await db_session.commit()

    result = await service(db_session).for_listing(user_id, listing.id)

    assert result.precision is BenchmarkPrecision.CATEGORY
    assert result.median_low == bucket_bounds(bucket_index(25000))[0]
    assert result.listings == MIN_SEGMENT_LISTINGS


async def test_category_without_subsegments_behaves_as_before(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Категорія без списку параметрів — поведінка **рівно як зараз**.

    Це і є сумісність: жодна категорія не змінює відповіді, поки її гілку не
    внесли в `SUBSEGMENTS` явно. Відповідь та сама, що була, плюс чесне
    `precision: category`.
    """
    email = "no-config@example.com"
    await create_user_with_tokens(client, email)
    user_id = await db_session.scalar(select(User.id).where(User.email == email))
    assert user_id is not None

    await put_bucket(
        db_session, price=25000, listings=MIN_SEGMENT_LISTINGS, category_id=UNCONFIGURED_CATEGORY
    )
    listing = await _car(
        db_session, 5105, price=25000, model="ceed", category_id=UNCONFIGURED_CATEGORY
    )
    await _watch(db_session, user_id, listing)
    await db_session.commit()

    result = await service(db_session).for_listing(user_id, listing.id)

    # Модель у `params` є, але категорія поза конфігом — підсегмент не
    # рахується взагалі, і ключ лишається тим самим, що до задачі.
    assert result.precision is BenchmarkPrecision.CATEGORY
    assert result.scope is SegmentScope.CITY
    assert result.median_low == bucket_bounds(bucket_index(25000))[0]


async def test_geo_rollup_runs_inside_each_precision_level(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Гео-роллап програється **на кожному рівні ключа окремо**.

    Тут точний ключ є лише по країні, а розмитий — у самому місті. Береться
    точний по країні: тонший ключ важливіший за вужче гео (вимір — у
    докстрінгу `_segments()`). `scope` при цьому лишається чесно гео.
    """
    email = "geo-per-level@example.com"
    await create_user_with_tokens(client, email)
    user_id = await db_session.scalar(select(User.id).where(User.email == email))
    assert user_id is not None

    # Точний ключ — лише на рівні країни (без гео).
    await put_bucket(
        db_session,
        price=12000,
        listings=MIN_SEGMENT_LISTINGS,
        category_id=KIA,
        subsegment="model=ceed;year=2014-2015",
        region_id=None,
        city_id=None,
    )
    # Базовий ключ — у самому місті, тобто найвужче гео, яке буває.
    await put_bucket(db_session, price=90000, listings=MIN_SEGMENT_LISTINGS, category_id=KIA)

    listing = await _car(db_session, 5106, price=12000, model="ceed")
    await _watch(db_session, user_id, listing)
    await db_session.commit()

    result = await service(db_session).for_listing(user_id, listing.id)

    # Два виміри незалежні: ключ точний, гео — найширше.
    assert result.precision is BenchmarkPrecision.EXACT
    assert result.scope is SegmentScope.COUNTRY
    assert result.median_low == bucket_bounds(bucket_index(12000))[0]


async def test_precision_reaches_the_endpoint(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """`precision` доїжджає в тіло відповіді — перевірка контракту, не логіки."""
    email = "precision-http@example.com"
    tokens = await create_user_with_tokens(client, email)
    user_id = await db_session.scalar(select(User.id).where(User.email == email))
    assert user_id is not None

    await put_bucket(
        db_session,
        price=12000,
        listings=MIN_SEGMENT_LISTINGS,
        category_id=KIA,
        subsegment="model=ceed;year=2014-2015",
    )
    listing = await _car(db_session, 5107, price=12000, model="ceed")
    await _watch(db_session, user_id, listing)
    await db_session.commit()

    response = await client.get(
        f"/listings/{listing.id}/price-benchmark",
        headers=auth_headers(tokens["access_token"]),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["precision"] == "exact"
    # `scope` лишається суто гео — наявні клієнти не ламаються.
    assert body["scope"] == "city"


async def test_year_without_model_never_claims_model_precision(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Рік без моделі — це не рівень «модель», і `precision` так не каже.

    `_compose()` пропускає **відсутні** сходинки, не зсуваючи решту, тож в
    оголошення з роком, але без моделі підсегмент має вигляд `year=2022-2023`
    — сам собою. На живих даних таких рядків 742. Наївний «перший шматок до
    `;`» оголосив би цей ключ рівнем «модель», тобто збрехав би саме тим
    полем, яке заводили заради чесності.
    """
    email = "year-only@example.com"
    await create_user_with_tokens(client, email)
    user_id = await db_session.scalar(select(User.id).where(User.email == email))
    assert user_id is not None

    await put_bucket(
        db_session,
        price=12000,
        listings=MIN_SEGMENT_LISTINGS,
        category_id=KIA,
        subsegment="year=2022-2023",
    )

    listing = await seed_listing(
        db_session, 5108, price=12000, category_id=KIA, region_id=REGION, city_id=CITY
    )
    # Рік у параметрах є, моделі немає — саме та форма, що дає `year=…`.
    listing.raw = {
        "id": 5108,
        "params": [
            {
                "key": "motor_year",
                "name": "Рік випуску",
                "type": "input",
                "value": {"key": "2022", "label": "2022"},
            }
        ],
    }
    await db_session.flush()
    await _watch(db_session, user_id, listing)
    await db_session.commit()

    result = await service(db_session).for_listing(user_id, listing.id)

    # Ключ узято повністю — він і є весь відомий підсегмент, і рівня «модель»
    # тут не виникло ні на мить: саме його приписав би наївний префікс.
    assert result.precision is BenchmarkPrecision.EXACT
    assert result.median_low == bucket_bounds(bucket_index(12000))[0]


async def test_unknown_carries_no_precision(db_session: AsyncSession) -> None:
    """Жоден зріз не набрав даних — `precision` теж `None`, як і `scope`."""
    result = await service(db_session).for_price(
        price=Decimal("25000"),
        currency="UAH",
        category_id=CATEGORY,
        region_id=REGION,
        city_id=CITY,
        subsegment="model=ceed;year=2014-2015",
        now=NOW,
    )

    assert result.verdict is BenchmarkVerdict.UNKNOWN
    assert result.precision is None
    assert result.scope is None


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
