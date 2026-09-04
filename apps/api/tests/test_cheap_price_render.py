"""Як подія «дешевше за типову» виглядає в каналах і в історії — і чому саме так.

🔴 **Місць рендеру два, і вони парні**: `app/services/delivery.py` (доставка в
канали) і `app/services/notifications.py` (історія в UI). Одне без другого дає
подію, яка або не доставляється, або не видна в історії, тож обидва перевіряє
цей файл — і саме на однаковості рішення.

Крім парності тут перевіряється **чесність тексту** (§7.32), і це головне:

* межі кошика друкуються **обидві**, а середина — ніколи;
* `median_high is None` читається як «і вище», а не як «даних немає»;
* `scope` видно в тексті: «в цьому місті» й «по Україні» — різні твердження.

Числа рендеру беруться з `CheapPrice`, а не пишуться руками, щоб тест не
перетворився на другу копію форматування.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DeliveryStatus, NotificationType
from app.notifications import NBSP
from app.schemas.price_benchmark import SegmentScope
from app.services.cheap_price import CheapPrice
from app.services.notifications import NotificationService
from tests.delivery_helpers import make_channel, make_filter, make_listing, make_notification
from tests.delivery_helpers import make_user as make_delivery_user
from tests.telegram_fakes import FakeTransport
from tests.test_delivery import dispatcher

#: Твердження-зразок: 18 000 проти кошика [23 713.74, 31 622.78) у Києві.
CHEAP = CheapPrice(
    price=Decimal("18000.00"),
    median_low=Decimal("23713.74"),
    median_high=Decimal("31622.78"),
    currency="UAH",
    scope=SegmentScope.CITY,
)

#: Те саме, але в останньому кошику шкали: стелі немає — «і вище».
OPEN_TOP = CheapPrice(
    price=Decimal("30000000.00"),
    median_low=Decimal("56234132.52"),
    median_high=None,
    currency="UAH",
    scope=SegmentScope.COUNTRY,
)


async def deliver(session: AsyncSession, cheap: CheapPrice, *, email: str) -> str:
    """Довести подію до тексту в каналі — рівно тим шляхом, що й у проді.

    Подія вставляється рядком у `notifications` з готовим `event_key`, далі
    працює справжній цикл доставки: саме він і читає ключ (`_cheap_price()`).
    """
    user = await make_delivery_user(session, email)
    instance = await make_filter(session, user)
    listing = await make_listing(session, 9001)
    await make_channel(session, user)
    await make_notification(
        session,
        user,
        instance,
        listing,
        type=NotificationType.CHEAP_PRICE,
        event_key=cheap.event_key,
    )

    transport = FakeTransport()
    report = await dispatcher(session, transport).run()

    assert report.sent == 1
    return str(transport.sent[0].text)


# ─────────────────────────── доставка в канал ───────────────────────────


async def test_channel_text_shows_both_bounds_and_scope(db_session: AsyncSession) -> None:
    """🔴 У тексті обидві межі кошика і зріз — і жодної середини.

    Середина `(23713.74 + 31622.78) / 2 ≈ 27 668` у повідомленні заборонена:
    кошик і є та точність, з якою медіана відома, і одне число на його місці
    було б обіцянкою точності, якої немає.
    """
    text = await deliver(db_session, CHEAP, email="cheap-telegram@example.com")

    assert "Дешевше за типову ціну в цьому місті" in text
    assert f"23{NBSP}713,74" in text
    assert f"31{NBSP}622,78" in text
    # Середина кошика — те, чого тут бути не може за жодних обставин.
    assert "27 668" not in text
    assert f"27{NBSP}668" not in text


async def test_channel_text_says_and_higher_for_the_open_bucket(
    db_session: AsyncSession,
) -> None:
    """🔴 `median_high is None` — це «від 56 234 132,52 грн», а не «немає даних».

    Останній кошик шкали не має стелі. Написати «даних немає» там, де дані є, —
    рівно та підміна, від якої застерігає докстрінг сервісу.
    """
    text = await deliver(db_session, OPEN_TOP, email="cheap-open@example.com")

    assert "від" in text
    assert f"56{NBSP}234{NBSP}132,52" in text
    assert "немає даних" not in text
    assert "невідомо" not in text


async def test_channel_text_names_the_country_scope(db_session: AsyncSession) -> None:
    """Зріз `country` читається як «по Україні», а не як «у цьому місті».

    Дві однаково надруковані фрази різної ваги — це введення в оману, тому
    тест перевіряє не лише наявність свого слова, а й **відсутність чужого**.
    """
    text = await deliver(db_session, OPEN_TOP, email="cheap-country@example.com")

    assert "по Україні" in text
    assert "в цьому місті" not in text


async def test_unreadable_key_still_delivers(db_session: AsyncSession) -> None:
    """Зіпсований ключ — повідомлення без блоку порівняння, а не втрачене.

    Мовчазна втрата сповіщення коштувала б людині більше, ніж повідомлення без
    однієї деталі. Те саме рішення, що для `price_drop` і `price_change`.

    ⚠️ Підпис «Дешевше за типову ціну» при цьому **лишається**, і це правильно:
    він береться з типу події, який відомий завжди, а не з ключа. Зникає саме
    те, чого без ключа не знаємо, — числа порівняння й зріз.
    """
    user = await make_delivery_user(db_session, "cheap-broken@example.com")
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 9002)
    await make_channel(db_session, user)
    await make_notification(
        db_session,
        user,
        instance,
        listing,
        type=NotificationType.CHEAP_PRICE,
        event_key="це не ключ",
    )

    transport = FakeTransport()
    report = await dispatcher(db_session, transport).run()

    assert report.sent == 1
    text = transport.sent[0].text
    # Блок порівняння зник цілком: ні зрізу, ні слова «типова», ні меж кошика.
    assert "в цьому місті" not in text
    assert "типова" not in text
    assert f"23{NBSP}713,74" not in text


# ─────────────────────────── історія в UI ───────────────────────────


async def test_history_carries_the_same_facts(db_session: AsyncSession) -> None:
    """🔴 Історія показує рівно те, що поїхало в канал, — і теж обома межами.

    Парність двох місць рендеру перевіряється тут по суті: ті самі числа з того
    самого ключа, без другого запиту в агрегати.
    """
    user = await make_delivery_user(db_session, "cheap-history@example.com")
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 9003)
    await make_notification(
        db_session,
        user,
        instance,
        listing,
        type=NotificationType.CHEAP_PRICE,
        event_key=CHEAP.event_key,
        delivery_status=DeliveryStatus.SENT,
    )

    page = await NotificationService(db_session).history(user.id)

    (row,) = page.items
    assert row.type is NotificationType.CHEAP_PRICE
    assert row.cheap_price is not None
    assert row.cheap_price.price == CHEAP.price
    assert row.cheap_price.median_low == CHEAP.median_low
    assert row.cheap_price.median_high == CHEAP.median_high
    assert row.cheap_price.currency == "UAH"
    assert row.cheap_price.scope is SegmentScope.CITY
    assert row.cheap_price.percent == CHEAP.percent


async def test_history_keeps_the_open_top_bucket_as_none(db_session: AsyncSession) -> None:
    """`median_high` лишається `null` — клієнт має прочитати це як «і вище».

    Підставити сюди число (хоч би й велике) означало б збрехати про стелю, якої
    в останнього кошика немає.
    """
    user = await make_delivery_user(db_session, "cheap-history-open@example.com")
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 9004)
    await make_notification(
        db_session,
        user,
        instance,
        listing,
        type=NotificationType.CHEAP_PRICE,
        event_key=OPEN_TOP.event_key,
        delivery_status=DeliveryStatus.SENT,
    )

    page = await NotificationService(db_session).history(user.id)

    (row,) = page.items
    assert row.cheap_price is not None
    assert row.cheap_price.median_high is None
    assert row.cheap_price.scope is SegmentScope.COUNTRY


@pytest.mark.parametrize("event_type", [NotificationType.NEW_LISTING, NotificationType.PRICE_DROP])
async def test_other_events_have_no_cheap_price_block(
    db_session: AsyncSession, event_type: NotificationType
) -> None:
    """🔴 Наявні типи поводяться біт у біт як досі: `cheap_price` у них `null`.

    Найтихіша з можливих поломок — коли новий блок починає з'являтися там, де
    його не має бути; для `new_listing` ключ узагалі порожній.
    """
    user = await make_delivery_user(db_session, f"other-{event_type.value}@example.com")
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 9005)
    await make_notification(
        db_session,
        user,
        instance,
        listing,
        type=event_type,
        event_key="" if event_type is NotificationType.NEW_LISTING else "29500.00→27800.00 UAH",
        delivery_status=DeliveryStatus.SENT,
    )

    page = await NotificationService(db_session).history(user.id)

    (row,) = page.items
    assert row.cheap_price is None
