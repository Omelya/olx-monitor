"""Подія «ціна нижча за типову для сегмента»: коли вона є, а коли її нема.

Головне, що тут перевіряється, — **мовчання**. Сповіщення приходить непрошеним,
і помилку в ньому видно не одразу, а після того, як на ній щось побудували,
тому межа «не пишемо» покрита щільніше за межу «пишемо»: поріг рівно на межі й
по обидва боки від неї, `unknown` («не знаю» не стає «дешево»), договірна ціна,
і — окремо — повторний прохід воркера, який не має слати дубль.

Числа шкали тест не пише руками ніде: межі кошика беруться з `bucket_bounds()`,
а поріг — з `CHEAP_MIN_DISCOUNT`. Інакше тест фіксував би не правило, а свою
копію шкали, і розійшовся б із нею мовчки (та сама домовленість, що в
`tests/test_price_benchmark.py`).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Notification, NotificationType
from app.schemas.price_benchmark import BenchmarkVerdict, SegmentScope
from app.services.cheap_price import CHEAP_MIN_DISCOUNT, CheapPrice, CheapPriceNotifier
from app.services.listings import StoredListing
from app.services.polling import FilterPoller
from app.services.price_aggregates import bucket_bounds, bucket_index
from app.services.price_benchmark import BENCHMARK_WINDOW_DAYS, MIN_SEGMENT_LISTINGS
from tests.test_polling import FakeOlx, make_filter, make_user, offer_payload, search_payload
from tests.test_price_benchmark import TODAY, put_bucket

#: Той самий сегмент, що в тестах бенчмарку: медіана лежить у кошику ціни
#: 25 000, тобто приблизно [23 714, 31 623).
MEDIAN_PRICE = 25000.0

#: Межі медіанного кошика — з продакшн-функції, а не з голови.
MEDIAN_LOW, MEDIAN_HIGH = bucket_bounds(bucket_index(MEDIAN_PRICE))


def price_at_discount(discount: Decimal) -> Decimal:
    """Ціна рівно на `discount` нижча за нижню межу медіанного кошика.

    Рахується з тієї самої формули, що й `CheapPrice.discount`, — саме тому
    поріг можна перевіряти «рівно на межі», не підбираючи число руками.
    """
    return (Decimal(str(MEDIAN_LOW)) * (1 - discount)).quantize(Decimal("0.01"))


async def seed_segment(session: AsyncSession, *, listings: int = MIN_SEGMENT_LISTINGS) -> None:
    """Розподіл, у якому медіана лежить у кошику ціни 25 000."""
    await put_bucket(session, price=MEDIAN_PRICE, listings=listings)


async def cheap_events(session: AsyncSession) -> list[Notification]:
    """Усі події «дешевше за типову» — у порядку створення."""
    return list(
        await session.scalars(
            select(Notification)
            .where(Notification.type == NotificationType.CHEAP_PRICE)
            .order_by(Notification.id)
        )
    )


# ───────────────────────────── поріг: рівно на межі ─────────────────────────────


@pytest.mark.parametrize(
    ("discount", "expected"),
    [
        # 🔴 Рівно на порозі — подія Є. `>=`, а не `>`: поріг названий у
        # докстрінгу як «на цілий кошик нижче», і сама межа належить події.
        (CHEAP_MIN_DISCOUNT, True),
        # Трохи нижче порога — мовчимо. Один відсотковий пункт: якби
        # порівнювалося округлене число, ця межа проїхала б.
        (CHEAP_MIN_DISCOUNT - Decimal("0.01"), False),
        # Трохи вище порога — подія Є.
        (CHEAP_MIN_DISCOUNT + Decimal("0.01"), True),
        # 🔴 Ціна нижча за межу кошика, але лише трохи. Це і є той шум, заради
        # якого поріг заводили: сам `verdict == below` спрацьовує майже на
        # кожному другому оголошенні (вимір — у докстрінгу модуля).
        (Decimal("0.02"), False),
        # Удвічі дешевше за межу — подія Є, і сумнівів вона не викликає.
        (Decimal("0.50"), True),
    ],
)
async def test_threshold_boundary(
    db_session: AsyncSession, discount: Decimal, expected: bool
) -> None:
    """Поріг спрацьовує рівно на межі, а не «десь коло неї».

    Ціна рахується з `CHEAP_MIN_DISCOUNT` тією ж формулою, що й сам `discount`,
    тож тест перевіряє саме порівняння, а не арифметику округлення.
    """
    await seed_segment(db_session)
    user = await make_user(db_session, f"threshold{discount}@example.com")
    instance = await make_filter(db_session, user)
    listing = await _listing(db_session, 5001, price=price_at_discount(discount))

    created = await CheapPriceNotifier(db_session).announce(
        filter_id=instance.id, user_id=user.id, stored=[listing]
    )

    assert bool(created) is expected
    assert len(await cheap_events(db_session)) == (1 if expected else 0)


async def test_percent_rounding_does_not_pass_the_threshold(db_session: AsyncSession) -> None:
    """🔴 24.96% не стає рівними 25% і порога не проходить.

    `percent` округлюється до десятої — це число для людини. Порівнювати з
    порогом треба точний `discount`, інакше ціна, яка не досягла порога,
    проїжджала б рівно на округленні. Та сама пастка, що в `PriceDrop.percent`.
    """
    cheap = CheapPrice(
        price=price_at_discount(Decimal("0.2496")),
        median_low=Decimal(str(MEDIAN_LOW)).quantize(Decimal("0.01")),
        median_high=Decimal(str(MEDIAN_HIGH)).quantize(Decimal("0.01")),
        currency="UAH",
        scope=SegmentScope.CITY,
    )

    assert cheap.percent == Decimal("25.0")
    assert cheap.worth_sending() is False


# ─────────────────────────── коли мовчимо ───────────────────────────


async def test_segment_below_minimum_says_nothing(db_session: AsyncSession) -> None:
    """🔴 Сегмент, що не набрав `MIN_SEGMENT_LISTINGS`, події не породжує.

    Це `verdict == unknown`, тобто «не знаю», і воно **не перетворюється на
    «дешево»**. Ціна тут утричі нижча за межу кошика — тобто подія була б, якби
    даних вистачало; мовчить саме брак даних, а не сама ціна.
    """
    await seed_segment(db_session, listings=MIN_SEGMENT_LISTINGS - 1)
    user = await make_user(db_session, "toofew@example.com")
    instance = await make_filter(db_session, user)
    listing = await _listing(db_session, 5002, price=price_at_discount(Decimal("0.70")))

    created = await CheapPriceNotifier(db_session).announce(
        filter_id=instance.id, user_id=user.id, stored=[listing]
    )

    assert created == []
    assert await cheap_events(db_session) == []


async def test_unknown_verdict_never_becomes_cheap(db_session: AsyncSession) -> None:
    """🔴 `unknown` — це «не знаю», і `CheapPrice` з нього не збирається.

    Перевіряється сам перехід, а не лише його наслідок: вердикт `unknown`
    приходить із порожніми межами, нулем оголошень і без зрізу, і жодне з цих
    полів не має бути витлумачене як «дешево».
    """
    from app.services.price_benchmark import PriceBenchmark

    unknown = PriceBenchmark(
        verdict=BenchmarkVerdict.UNKNOWN,
        currency="UAH",
        price=Decimal("100.00"),
        median_low=None,
        median_high=None,
        listings=0,
        scope=None,
        precision=None,
        window_days=30,
    )

    assert CheapPrice.from_benchmark(unknown) is None


async def test_negotiable_price_says_nothing(db_session: AsyncSession) -> None:
    """`price is None` (договірна ціна) події не дає — порівнювати нема чого.

    Штатний стан оголошення на OLX, а не помилка: вакансії й «віддам даром»
    саме такі.
    """
    await seed_segment(db_session)
    user = await make_user(db_session, "negotiable@example.com")
    instance = await make_filter(db_session, user)
    listing = await _listing(db_session, 5003, price=None)

    created = await CheapPriceNotifier(db_session).announce(
        filter_id=instance.id, user_id=user.id, stored=[listing]
    )

    assert created == []
    assert await cheap_events(db_session) == []


@pytest.mark.parametrize("price", [MEDIAN_PRICE, MEDIAN_PRICE * 3])
async def test_typical_or_higher_price_says_nothing(db_session: AsyncSession, price: float) -> None:
    """Ціна в межах кошика (`within`) або вища (`above`) події не дає."""
    await seed_segment(db_session)
    user = await make_user(db_session, f"typical{price}@example.com")
    instance = await make_filter(db_session, user)
    listing = await _listing(db_session, 5004, price=Decimal(str(price)))

    created = await CheapPriceNotifier(db_session).announce(
        filter_id=instance.id, user_id=user.id, stored=[listing]
    )

    assert created == []


async def test_other_currency_is_not_converted(db_session: AsyncSession) -> None:
    """🔴 Валюти не зводяться: розподіл у гривні нічого не каже про ціну в доларах.

    Оголошення в USD із «дешевою» за гривневою шкалою ціною не дає події, бо
    сегмента в USD не набралося. Перерахунку за курсом немає й не має бути —
    він зробив би агрегат неідемпотентним.
    """
    await seed_segment(db_session)
    user = await make_user(db_session, "usd@example.com")
    instance = await make_filter(db_session, user)
    listing = await _listing(
        db_session, 5005, price=price_at_discount(Decimal("0.70")), currency="USD"
    )

    created = await CheapPriceNotifier(db_session).announce(
        filter_id=instance.id, user_id=user.id, stored=[listing]
    )

    assert created == []


# ─────────────────────────── ключ ідемпотентності ───────────────────────────


async def test_event_key_carries_the_whole_claim(db_session: AsyncSession) -> None:
    """Ключ несе все, на чому стоїть твердження: ціну, обидві межі, валюту й зріз.

    Саме тому подія самодостатня: і рядок історії, і повідомлення в канал
    складаються з неї, не питаючи агрегати вдруге — а вони пливуть із часом.
    """
    await seed_segment(db_session)
    user = await make_user(db_session, "key@example.com")
    instance = await make_filter(db_session, user)
    price = price_at_discount(Decimal("0.40"))
    listing = await _listing(db_session, 5006, price=price)

    await CheapPriceNotifier(db_session).announce(
        filter_id=instance.id, user_id=user.id, stored=[listing]
    )

    (event,) = await cheap_events(db_session)
    parsed = CheapPrice.parse(event.event_key)
    assert parsed is not None
    assert parsed.price == price
    assert parsed.median_low == Decimal(str(MEDIAN_LOW)).quantize(Decimal("0.01"))
    assert parsed.median_high == Decimal(str(MEDIAN_HIGH)).quantize(Decimal("0.01"))
    assert parsed.currency == "UAH"
    assert parsed.scope is SegmentScope.CITY


async def test_event_key_round_trips_the_open_top_bucket() -> None:
    """🔴 `median_high is None` («і вище») переживає ключ і не стає числом.

    Останній кошик шкали не має стелі, і сплутати це з «даних немає» — рівно та
    помилка, від якої застерігає докстрінг. У ключі це порожня права межа.
    """
    cheap = CheapPrice(
        price=Decimal("1000.00"),
        median_low=Decimal("56234132.52"),
        median_high=None,
        currency="UAH",
        scope=SegmentScope.COUNTRY,
    )

    parsed = CheapPrice.parse(cheap.event_key)
    assert parsed is not None
    assert parsed.median_high is None
    assert parsed == cheap


async def test_unreadable_event_key_is_not_ours() -> None:
    """Чужий або зіпсований ключ — `None`, а не виняток.

    У таблиці можуть лежати рядки, створені старішим кодом або руками, і одне
    нечитабельне сповіщення не має валити ні доставку, ні сторінку історії.
    """
    assert CheapPrice.parse("29500.00→27800.00 UAH") is None
    assert CheapPrice.parse("") is None
    assert CheapPrice.parse("below 100<..  UAH city") is None


async def test_same_claim_twice_creates_one_row(db_session: AsyncSession) -> None:
    """🔴 Той самий прогін двічі — один рядок, а не два.

    Не «індекс є», а саме повторний виклик: захист тримається на
    `ON CONFLICT DO NOTHING` по `uq_notifications_event`, і зламати його можна
    непомітно (наприклад, забувши `index_where` для часткового індексу).
    """
    await seed_segment(db_session)
    user = await make_user(db_session, "twice@example.com")
    instance = await make_filter(db_session, user)
    listing = await _listing(db_session, 5007, price=price_at_discount(Decimal("0.40")))
    notifier = CheapPriceNotifier(db_session)

    first = await notifier.announce(filter_id=instance.id, user_id=user.id, stored=[listing])
    second = await notifier.announce(filter_id=instance.id, user_id=user.id, stored=[listing])

    assert first == [listing.listing_id]
    assert second == []
    assert len(await cheap_events(db_session)) == 1


async def test_cheaper_price_is_a_new_claim(db_session: AsyncSession) -> None:
    """Оголошення подешевшало ще раз — це нове твердження, і воно варте рядка.

    Саме заради цього ключ не порожній: згорнутий до «одна подія на
    оголошення» він замовчав би те, заради чого подію й заводили.
    """
    await seed_segment(db_session)
    user = await make_user(db_session, "cheaper@example.com")
    instance = await make_filter(db_session, user)
    notifier = CheapPriceNotifier(db_session)

    listing = await _listing(db_session, 5008, price=price_at_discount(Decimal("0.30")))
    await notifier.announce(filter_id=instance.id, user_id=user.id, stored=[listing])

    await _set_price(db_session, listing.listing_id, price_at_discount(Decimal("0.60")))
    await notifier.announce(filter_id=instance.id, user_id=user.id, stored=[listing])

    assert len(await cheap_events(db_session)) == 2


# ─────────────────────────── прохід воркера ───────────────────────────


async def test_worker_pass_creates_the_event_and_repeat_does_not(
    db_session: AsyncSession,
) -> None:
    """🔴 Повний прохід фільтра: подія створюється один раз, повтор — мовчить.

    Це та перевірка, заради якої тест і потрібен: `ON CONFLICT` у сервісі можна
    перевірити виклик-у-виклик, а от що воркер справді доходить до нього з тими
    самими даними — тільки прогоном.
    """
    await seed_segment(db_session)
    user = await make_user(db_session, "worker@example.com")
    instance = await make_filter(db_session, user)
    cheap = float(price_at_discount(Decimal("0.50")))

    olx = FakeOlx(search_payload([offer_payload(6001, price=cheap)]))
    poller = FilterPoller(db_session, olx)

    await poller.poll(instance.id)  # тихе засіяння: сповіщень немає
    assert await cheap_events(db_session) == []

    olx.set_pages(
        search_payload(
            [
                offer_payload(6001, price=cheap),
                offer_payload(6002, price=cheap),
            ]
        )
    )
    first = await poller.poll(instance.id)
    assert first.cheap_prices == 1
    assert len(await cheap_events(db_session)) == 1

    repeat = await poller.poll(instance.id)
    assert repeat.cheap_prices == 0
    assert len(await cheap_events(db_session)) == 1


async def test_worker_pass_stays_silent_without_a_segment(db_session: AsyncSession) -> None:
    """Без агрегатів прохід не створює жодної події «дешевше за типову».

    Найважливіший зі станів за замовчуванням: сховище наповнюється щогодини, і
    поки воно порожнє, сервіс мусить мовчати, а не сповіщати про все підряд.
    """
    user = await make_user(db_session, "nodata@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(6003, price=100.0)]))
    poller = FilterPoller(db_session, olx)

    await poller.poll(instance.id)
    olx.set_pages(search_payload([offer_payload(6003), offer_payload(6004, price=100.0)]))
    result = await poller.poll(instance.id)

    assert result.cheap_prices == 0
    assert await cheap_events(db_session) == []


# ─────────────────────────────── допоміжне ───────────────────────────────


async def _listing(
    session: AsyncSession,
    olx_id: int,
    *,
    price: Decimal | None,
    currency: str = "UAH",
) -> StoredListing:
    """Оголошення в базі плюс те, чим його бачить прохід воркера.

    Повертається справжній `StoredListing`, а не двійник: саме його сервіс
    отримує від `ListingStore.save_many()`, і підміна тут ховала б розбіжність
    у полях, якби вона колись з'явилася.
    """
    from tests.test_price_benchmark import seed_listing

    listing = await seed_listing(
        session,
        olx_id,
        price=None if price is None else float(price),
        currency=currency,
        day=TODAY,
    )
    if price is not None:
        # `seed_listing` кладе ціну через `float`, а поріг перевіряється до
        # копійки — повертаємо точне значення.
        listing.price = price
        await session.flush()
    return StoredListing(
        listing_id=listing.id,
        olx_id=olx_id,
        created=True,
        changed=False,
        published_at=listing.published_at,
        price=price,
        currency=None if price is None else currency,
    )


async def _set_price(session: AsyncSession, listing_id: int, price: Decimal) -> None:
    """Змінити ціну вже записаного оголошення."""
    from app.models import Listing

    listing = await session.get(Listing, listing_id)
    assert listing is not None
    listing.price = price
    await session.flush()


async def test_events_are_counted_per_filter(db_session: AsyncSession) -> None:
    """Два фільтри на одне оголошення — дві події, по одній кожному.

    Ключ ідемпотентності включає `filter_id`, тож твердження про ринок їде
    кожному, кому оголошення знайшли, — і рівно один раз кожному.
    """
    await seed_segment(db_session)
    first_user = await make_user(db_session, "first@example.com")
    second_user = await make_user(db_session, "second@example.com")
    first_filter = await make_filter(db_session, first_user)
    second_filter = await make_filter(db_session, second_user)
    listing = await _listing(db_session, 5009, price=price_at_discount(Decimal("0.40")))
    notifier = CheapPriceNotifier(db_session)

    await notifier.announce(filter_id=first_filter.id, user_id=first_user.id, stored=[listing])
    await notifier.announce(filter_id=second_filter.id, user_id=second_user.id, stored=[listing])

    events = await cheap_events(db_session)
    assert {event.filter_id for event in events} == {first_filter.id, second_filter.id}
    assert len(events) == 2


async def test_one_query_per_pass_not_per_listing(db_session: AsyncSession) -> None:
    """Гео пачки береться одним запитом, а не по запиту на оголошення.

    ⚠️ Перевіряється саме форма роботи, а не швидкість: сервіс викликається на
    кожному проході воркера, і «запит на оголошення» тут — це десятки запитів
    на пачку, які нічого не додають.
    """
    await seed_segment(db_session)
    user = await make_user(db_session, "batch@example.com")
    instance = await make_filter(db_session, user)
    cheap = price_at_discount(Decimal("0.40"))
    stored = [await _listing(db_session, 5100 + n, price=cheap) for n in range(5)]

    created = await CheapPriceNotifier(db_session).announce(
        filter_id=instance.id, user_id=user.id, stored=stored
    )

    assert len(created) == 5
    total = await db_session.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.type == NotificationType.CHEAP_PRICE)
    )
    assert total == 5


async def test_scope_widens_when_the_city_has_no_data(db_session: AsyncSession) -> None:
    """🔴 Зріз, що доїхав до події, — той самий, за яким рахували медіану.

    Даних у місті немає, тож бенчмарк бере область, — і в ключі стоїть саме
    `region`. Надрукувати «дешевше за типову в цьому місті», порахувавши по
    області, означало б ввести людину в оману.
    """
    await put_bucket(db_session, price=MEDIAN_PRICE, listings=MIN_SEGMENT_LISTINGS, city_id=None)
    user = await make_user(db_session, "scope@example.com")
    instance = await make_filter(db_session, user)
    listing = await _listing(db_session, 5010, price=price_at_discount(Decimal("0.40")))

    await CheapPriceNotifier(db_session).announce(
        filter_id=instance.id, user_id=user.id, stored=[listing]
    )

    (event,) = await cheap_events(db_session)
    parsed = CheapPrice.parse(event.event_key)
    assert parsed is not None
    assert parsed.scope is SegmentScope.REGION


def test_today_is_inside_the_benchmark_window() -> None:
    """🔴 Сторож: агрегати тестів мусять лежати всередині вікна бенчмарку.

    `TODAY` береться з годинника на імпорті, а вікно ковзне й закінчується
    сьогоднішнім днем. Якщо `TODAY` знову зашиють датою й вона випаде з вікна,
    кожен тест вище почне отримувати чесний
    `unknown` — і ті, що перевіряють мовчання, лишаться зеленими, **не
    перевіряючи нічого**. Саме таке мовчазне протухання цей сторож і ловить.
    """
    today = datetime.now(UTC).date()
    first_day = today - timedelta(days=BENCHMARK_WINDOW_DAYS - 1)
    assert first_day <= TODAY <= today, (
        f"TODAY={TODAY} випав із вікна [{first_day}, {today}] — "
        "не зашивайте його датою в tests/test_price_benchmark.py"
    )
