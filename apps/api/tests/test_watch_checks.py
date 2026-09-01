"""Прохід перевірки стежень: машина станів і чотири типи подій.

БД справжня (та сама, що в решті тестів), а OLX підставний **на рівні
транспорту** — `FakeOfferApi` з `tests/test_tracking.py`, тобто справжній
`OlxClient` поверх `httpx.MockTransport`. Перевіряється весь ланцюг «статус
відповіді → виняток клієнта → `OfferCheck` → рядок у базі», а не його середина:
розбір 410 і 404 — це рівно те, на чому тримається логіка станів.

Що тут доводиться:

* кожен перехід таблиці станів, включно з повним циклом «зняли → відновили →
  зняли»: він має дати **чотири різні** події, а не дві й дві проковтнуті;
* межа 24 годин — **мітками часу в БД**, а не `sleep`;
* 404 не міняє стану й не запускає відстрочки;
* кожен прапорець `notify_*` глушить рівно свою подію й не чіпає сусідні;
* повторний прохід на незмінному оголошенні не створює других подій — це тест
  одразу на дві пастки хвилі 1: частковий індекс в `ON CONFLICT` і батчева
  вставка, яка ковтає сусідні події;
* `deleted` не потрапляє у вибірку взагалі.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fakeredis.aioredis import FakeRedis
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.locks import ListingCheckCooldown
from app.models import (
    REMOVED_GRACE_PERIOD,
    Listing,
    ListingWatch,
    Notification,
    NotificationType,
    User,
    WatchStatus,
)
from app.olx import Offer
from app.services.watches import (
    WATCH_GRACE_CHECK_INTERVAL,
    WatchChecker,
    content_event_key,
    grace_check_interval,
    price_event_key,
    select_due_watches,
)
from tests.test_polling import make_user, offer_payload
from tests.test_tracking import GONE_OLX_ID, FakeOfferApi, seed_listing

#: Оголошення, на якому їде більшість тестів.
OLX_ID = 1001

#: Поля самого стеження — решта kwargs `seed_watch()` іде в тіло оголошення.
_WATCH_FIELDS = frozenset(
    {
        "status",
        "is_active",
        "notify_price",
        "notify_content",
        "notify_removed",
        "check_interval_seconds",
        "last_checked_at",
        "removed_at",
    }
)


@pytest.fixture
def olx() -> FakeOfferApi:
    """Підставний `GET /offers/{id}/` — той самий, що в тестах трекінгу."""
    return FakeOfferApi()


# ─────────────────────────────── дані в БД ───────────────────────────────


async def make_watch(
    session: AsyncSession,
    user: User,
    listing: Listing,
    *,
    last_checked_at: datetime | None = None,
    **overrides: Any,
) -> ListingWatch:
    """Стеження, якому за замовчуванням уже пора на перевірку."""
    watch = ListingWatch(
        user_id=user.id,
        listing_id=listing.id,
        last_checked_at=last_checked_at,
        **overrides,
    )
    session.add(watch)
    await session.commit()
    return watch


async def seed_watch(
    session: AsyncSession,
    *,
    olx_id: int = OLX_ID,
    email: str = "watcher@example.com",
    price: float | None = 25000,
    **offer_fields: Any,
) -> tuple[ListingWatch, Listing]:
    """Користувач + оголошення в базі + стеження за ним.

    Оголошення засівається тим самим `offer_payload()`, яким потім відповідає
    підставний OLX, — тож перевірка з незміненим тілом не бачить НІЯКОЇ зміни.
    Інакше кожен тест про ціну ловив би ще й `content_change` на різниці між
    засіяним текстом і дефолтом payload-а.
    """
    watch_fields = {
        key: offer_fields.pop(key) for key in list(offer_fields) if key in _WATCH_FIELDS
    }
    listing = await seed_listing(session, olx_id, price=price, **offer_fields)
    user = await make_user(session, email)
    watch = await make_watch(session, user, listing, **watch_fields)
    return watch, listing


async def status_of(session: AsyncSession, watch: ListingWatch) -> WatchStatus:
    """Стан стеження в БАЗІ, а не в об'єкті сесії."""
    return (
        await session.scalars(select(ListingWatch.status).where(ListingWatch.id == watch.id))
    ).one()


async def events(session: AsyncSession, watch: ListingWatch) -> list[tuple[str, str]]:
    """Події стеження — тип і ключ, у порядку створення."""
    rows = await session.execute(
        select(Notification.type, Notification.event_key)
        .where(Notification.watch_id == watch.id)
        .order_by(Notification.id)
    )
    return [(row.type.value, row.event_key) for row in rows]


async def run_check(session: AsyncSession, olx: FakeOfferApi, *, budget: int = 10) -> Any:
    async with olx.client() as client:
        return await WatchChecker(session, client).run(budget=budget)


async def set_removed_at(session: AsyncSession, watch: ListingWatch, moment: datetime) -> None:
    """Пересунути мітку зняття в БД — саме так перевіряються межі відстрочки.

    ⚠️ Мітками часу, а не `sleep`: чекати добу в тесті неможливо, а підміняти
    `now()` означало б перевіряти заглушку, а не логіку.
    """
    await session.execute(
        update(ListingWatch).where(ListingWatch.id == watch.id).values(removed_at=moment)
    )
    await session.commit()


# ──────────────────────────── формат ключів подій ────────────────────────────


def test_price_event_key_matches_price_drop_format() -> None:
    """Той самий формат, що в `PriceDrop.event_key`, — наступна задача його парситиме."""
    from app.services.price_drop import PriceDrop

    key = price_event_key(Decimal("29500"), Decimal("27800"), was_currency="UAH", currency="UAH")
    assert key == "29500.00→27800.00 UAH"
    # Формат збігається знак у знак — той, хто вже парсить `price_drop`, нічого
    # не помітить.
    assert PriceDrop(was=Decimal("29500"), now=Decimal("27800"), currency="UAH").event_key == key


def test_price_event_key_marks_currency_change_on_both_sides() -> None:
    """Зміна валюти не мовчить, але й не вдає порівнянну зміну ціни."""
    key = price_event_key(Decimal("500"), Decimal("500"), was_currency="USD", currency="UAH")
    assert key == "500.00 USD→500.00 UAH"


def test_price_event_key_survives_missing_price() -> None:
    """«Віддам даром» → ціна: ключ читабельний, а не `→500.00 UAH`."""
    key = price_event_key(None, Decimal("500"), was_currency=None, currency="UAH")
    assert key == "—→500.00 UAH"


def test_price_change_up_and_down_give_different_keys() -> None:
    """Підняли й повернули назад — це дві різні події, а не одна проковтнута."""
    up = price_event_key(Decimal("100"), Decimal("200"), was_currency="UAH", currency="UAH")
    down = price_event_key(Decimal("200"), Decimal("100"), was_currency="UAH", currency="UAH")
    assert up != down


def test_content_event_key_is_deterministic_and_distinguishes_field_boundary() -> None:
    """Хеш стабільний, а («ab», «c») і («a», «bc») — різні ключі."""
    assert content_event_key("a", "b") == content_event_key("a", "b")
    assert content_event_key("ab", "c") != content_event_key("a", "bc")
    # Порожній опис і його відсутність — те саме й для `ListingStore`
    #  (`description or None`), тож і ключ тут свідомо один.
    assert content_event_key("a", None) == content_event_key("a", "")
    assert content_event_key("a", "b") != content_event_key("b", "a")


def test_grace_interval_keeps_the_chosen_period_as_the_lower_bound() -> None:
    """У відстрочці крок — сходинка за віком зняття, але не частіше, ніж просили.

    ⚠️ Це навмисно **не** те, що було: раніше тут стояв `min`, тобто добовий
    період у відстрочці прискорювався до години. Тепер період людини —
    нижня межа, а сходинки лише не дають графіку розтягнутися.

    Самі сходинки з їхніми числами — у `tests/test_watch_grace_schedule.py`.
    """
    assert grace_check_interval(timedelta(hours=1)) == WATCH_GRACE_CHECK_INTERVAL
    # Добовий період лишається добовим і на початку відстрочки, і в кінці.
    assert grace_check_interval(timedelta(days=1)) == timedelta(days=1)
    assert grace_check_interval(timedelta(days=1), timedelta(days=10)) == timedelta(days=1)


# ─────────────────────────── переходи машини станів ───────────────────────────


async def test_gone_moves_watch_to_gone_and_notifies(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """`active` + 410 → `gone`, `removed_at` проставлено, подія про зняття."""
    watch, _ = await seed_watch(db_session, olx_id=GONE_OLX_ID)
    olx.set_gone(GONE_OLX_ID)

    report = await run_check(db_session, olx)

    assert report.removed == 1
    await db_session.refresh(watch)
    assert watch.status is WatchStatus.GONE
    assert watch.removed_at is not None
    created = await events(db_session, watch)
    assert [type_ for type_, _ in created] == [NotificationType.LISTING_REMOVED.value]
    # Ключ — ISO-мітка саме того зняття.
    assert created[0][1].startswith(watch.removed_at.isoformat()[:19])


async def test_restore_within_grace_returns_watch_to_active(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """`gone` + 200 → `active`, `removed_at = NULL`, подія про відновлення."""
    watch, _ = await seed_watch(db_session, olx_id=GONE_OLX_ID)
    olx.set_gone(GONE_OLX_ID)
    await run_check(db_session, olx)
    await db_session.refresh(watch)
    removed_at = watch.removed_at
    assert removed_at is not None

    # Оголошення повернулося.
    await _due_again(db_session, watch)
    olx.gone.discard(GONE_OLX_ID)
    olx.set_active(GONE_OLX_ID, offer_payload(GONE_OLX_ID))
    report = await run_check(db_session, olx)

    assert report.restored == 1
    await db_session.refresh(watch)
    assert watch.status is WatchStatus.ACTIVE
    assert watch.removed_at is None
    types = [type_ for type_, _ in await events(db_session, watch)]
    assert types == [
        NotificationType.LISTING_REMOVED.value,
        NotificationType.LISTING_RESTORED.value,
    ]


async def test_grace_expiry_closes_watch_without_a_request_or_a_notification(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Відстрочка минула → `deleted`: без запиту в OLX і без сповіщення.

    Обидві половини важливі. Запиту немає тому, що стеження й так закривається;
    сповіщення — тому, що людині вже написали «знято», і «остаточно знято» це
    не новина, а друге повідомлення про те саме.
    """
    watch, _ = await seed_watch(db_session, olx_id=GONE_OLX_ID)
    olx.set_gone(GONE_OLX_ID)
    await run_check(db_session, olx)
    calls_after_removal = olx.calls
    events_after_removal = await events(db_session, watch)

    # Межа відстрочки — міткою в БД, а не очікуванням.
    await set_removed_at(
        db_session, watch, datetime.now(UTC) - REMOVED_GRACE_PERIOD - timedelta(minutes=1)
    )
    await db_session.execute(
        update(ListingWatch).where(ListingWatch.id == watch.id).values(last_checked_at=None)
    )
    await db_session.commit()

    report = await run_check(db_session, olx)

    assert report.deleted == 1
    assert olx.calls == calls_after_removal, "закриття по відстрочці не має коштувати запиту"
    await db_session.refresh(watch)
    assert watch.status is WatchStatus.DELETED
    # Мітка зняття лишається — людина має бачити, коли саме воно сталося.
    assert watch.removed_at is not None
    assert await events(db_session, watch) == events_after_removal


async def test_watch_inside_grace_is_still_checked(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Відстрочка ще не минула — стеження перевіряється далі: його можуть відновити."""
    watch, _ = await seed_watch(db_session, olx_id=GONE_OLX_ID)
    olx.set_gone(GONE_OLX_ID)
    await run_check(db_session, olx)

    await set_removed_at(
        db_session, watch, datetime.now(UTC) - REMOVED_GRACE_PERIOD + timedelta(hours=1)
    )
    await db_session.execute(
        update(ListingWatch).where(ListingWatch.id == watch.id).values(last_checked_at=None)
    )
    await db_session.commit()

    report = await run_check(db_session, olx)

    assert report.deleted == 0
    await db_session.refresh(watch)
    assert watch.status is WatchStatus.GONE


async def test_deleted_watch_is_never_selected(db_session: AsyncSession, olx: FakeOfferApi) -> None:
    """`deleted` — термінальний стан: у вибірку не потрапляє взагалі."""
    watch, _ = await seed_watch(db_session, olx_id=GONE_OLX_ID, status=WatchStatus.DELETED)
    olx.set_gone(GONE_OLX_ID)

    assert await select_due_watches(db_session, limit=10) == []

    report = await run_check(db_session, olx)
    assert report.checked == 0
    assert olx.calls == 0
    await db_session.refresh(watch)
    assert watch.status is WatchStatus.DELETED


async def test_not_found_changes_nothing_and_starts_no_grace(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """404 неоднозначний: ні стану, ні `removed_at`, ні подій."""
    watch, _ = await seed_watch(db_session, olx_id=2002)
    # `FakeOfferApi` віддає 404 на будь-який id, якого не знає.

    report = await run_check(db_session, olx)

    assert report.unknown == 1
    assert report.removed == 0
    await db_session.refresh(watch)
    assert watch.status is WatchStatus.ACTIVE
    assert watch.removed_at is None
    assert await events(db_session, watch) == []
    # Але мітка перевірки зсунулася — інакше стеження крутилося б без пауз.
    assert watch.last_checked_at is not None


async def test_full_cycle_gives_four_distinct_events(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """🔴 «Зняли → відновили → зняли → відновили» — чотири РІЗНІ події.

    Саме заради цього ключем `listing_removed` є ISO-мітка `removed_at`, а
    ключем `listing_restored` — мітка того зняття, з якого повернулися. Якби
    ключі були сталими, друга пара подій мовчки зникла б на `ON CONFLICT`.
    """
    watch, _ = await seed_watch(db_session, olx_id=GONE_OLX_ID)
    payload = offer_payload(GONE_OLX_ID)

    for _ in range(2):
        # Зняли.
        olx.set_gone(GONE_OLX_ID)
        await _due_again(db_session, watch)
        await run_check(db_session, olx)
        # Відновили.
        olx.gone.discard(GONE_OLX_ID)
        olx.set_active(GONE_OLX_ID, payload)
        await _due_again(db_session, watch)
        await run_check(db_session, olx)

    created = await events(db_session, watch)
    assert [type_ for type_, _ in created] == [
        NotificationType.LISTING_REMOVED.value,
        NotificationType.LISTING_RESTORED.value,
        NotificationType.LISTING_REMOVED.value,
        NotificationType.LISTING_RESTORED.value,
    ]
    # Чотири РІЗНІ рядки в таблиці: у другої пари власна мітка зняття, тож на
    # `ON CONFLICT` не зникає нічого. Ключ при цьому спільний усередині пари —
    # `listing_restored` навмисно посилається на те зняття, з якого повернулися.
    assert len(set(created)) == 4
    assert len({key for _, key in created}) == 2


async def _due_again(session: AsyncSession, watch: ListingWatch) -> None:
    """Зробити стеження знову простроченим, не чекаючи його періоду."""
    await session.execute(
        update(ListingWatch).where(ListingWatch.id == watch.id).values(last_checked_at=None)
    )
    await session.commit()


# ──────────────────────────────── події з діфа ────────────────────────────────


async def test_price_change_fires_in_both_directions(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Будь-яка зміна ціни, і вниз, і вгору, — без порогів.

    Це не `price_drop`: у того пороги проти спаму й відлік від уже сповіщеної
    ціни. Людина, яка свідомо обрала одне оголошення, хоче знати про зміну.
    """
    watch, _ = await seed_watch(db_session, price=25000)

    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=19999))
    await run_check(db_session, olx)

    await _due_again(db_session, watch)
    # Тепер вгору — і це теж подія.
    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=27000))
    await run_check(db_session, olx)

    created = await events(db_session, watch)
    assert [type_ for type_, _ in created] == [NotificationType.PRICE_CHANGE.value] * 2
    assert [key for _, key in created] == [
        "25000.00→19999.00 UAH",
        "19999.00→27000.00 UAH",
    ]


async def test_currency_change_is_not_silent(db_session: AsyncSession, olx: FakeOfferApi) -> None:
    """500 USD проти 500 UAH порівнювати немає чого — але й мовчати не можна."""
    watch, _ = await seed_watch(db_session, price=500)
    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=500, currency="USD"))

    await run_check(db_session, olx)

    assert await events(db_session, watch) == [
        (NotificationType.PRICE_CHANGE.value, "500.00 UAH→500.00 USD")
    ]


async def test_title_and_description_give_one_content_event(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Заголовок І опис — одна подія на обоє: два повідомлення були б спамом."""
    watch, _ = await seed_watch(db_session, title="Було", description="Старий опис")
    olx.set_active(OLX_ID, offer_payload(OLX_ID, title="Стало", description="Новий опис"))

    await run_check(db_session, olx)

    created = await events(db_session, watch)
    assert [type_ for type_, _ in created] == [NotificationType.CONTENT_CHANGE.value]
    assert created[0][1] == content_event_key("Стало", "Новий опис")


async def test_description_only_change_is_a_content_event(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Змінився лише опис — подія та сама."""
    watch, _ = await seed_watch(db_session, title="Назва", description="Старий опис")
    olx.set_active(OLX_ID, offer_payload(OLX_ID, title="Назва", description="Новий опис"))

    await run_check(db_session, olx)

    assert [type_ for type_, _ in await events(db_session, watch)] == [
        NotificationType.CONTENT_CHANGE.value
    ]


async def test_price_and_content_change_together_give_two_events(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Ціна й вміст — різні події, і розрізняє їх не `StoredListing.changed`."""
    watch, _ = await seed_watch(db_session, price=25000, title="Було")
    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=19999, title="Стало"))

    report = await run_check(db_session, olx)

    assert report.events == 2
    assert sorted(type_ for type_, _ in await events(db_session, watch)) == sorted(
        [NotificationType.PRICE_CHANGE.value, NotificationType.CONTENT_CHANGE.value]
    )


# ───────────────────────────── прапорці notify_* ─────────────────────────────


@pytest.mark.parametrize(
    ("flag", "silenced", "expected"),
    [
        (
            "notify_price",
            NotificationType.PRICE_CHANGE.value,
            [NotificationType.CONTENT_CHANGE.value],
        ),
        (
            "notify_content",
            NotificationType.CONTENT_CHANGE.value,
            [NotificationType.PRICE_CHANGE.value],
        ),
    ],
)
async def test_notify_flag_silences_exactly_its_own_event(
    db_session: AsyncSession,
    olx: FakeOfferApi,
    flag: str,
    silenced: str,
    expected: list[str],
) -> None:
    """Кожен прапорець глушить рівно свою подію й не чіпає сусідні."""
    flags: dict[str, Any] = {flag: False}
    watch, _ = await seed_watch(db_session, price=25000, title="Було", **flags)
    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=19999, title="Стало"))

    await run_check(db_session, olx)

    created = [type_ for type_, _ in await events(db_session, watch)]
    assert created == expected
    assert silenced not in created


async def test_notify_removed_silences_removal_and_restore(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Прапорець один на зняття й відновлення — хто не хоче першого, не хоче й другого.

    Але сам стан машини він не чіпає: стеження все одно йде в `gone` і назад.
    """
    watch, _ = await seed_watch(db_session, olx_id=GONE_OLX_ID, notify_removed=False)
    olx.set_gone(GONE_OLX_ID)
    await run_check(db_session, olx)
    assert await status_of(db_session, watch) is WatchStatus.GONE

    await _due_again(db_session, watch)
    olx.gone.discard(GONE_OLX_ID)
    olx.set_active(GONE_OLX_ID, offer_payload(GONE_OLX_ID))
    await run_check(db_session, olx)

    assert await status_of(db_session, watch) is WatchStatus.ACTIVE
    assert await events(db_session, watch) == []


# ────────────────────────────── ідемпотентність ──────────────────────────────


async def test_second_pass_on_unchanged_listing_creates_no_events(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """🔴 Повторний прохід на незмінному оголошенні не створює других подій.

    Тест одразу на дві пастки хвилі 1:

    1. `ON CONFLICT` мусить повторювати умову часткового індексу
       (`index_where=watch_id IS NOT NULL`) — без цього перша ж вставка впала б
       із «no unique or exclusion constraint matching the ON CONFLICT
       specification», тобто прохід не створив би нічого взагалі;
    2. подія, побачена двічі, дає той самий `event_key`, тобто один рядок.
    """
    watch, _ = await seed_watch(db_session, price=25000, title="Було")
    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=19999, title="Стало"))

    first = await run_check(db_session, olx)
    after_first = await events(db_session, watch)
    assert first.events == 2

    # Другий прохід на тому самому (вже записаному) оголошенні.
    await _due_again(db_session, watch)
    second = await run_check(db_session, olx)

    assert second.events == 0
    assert await events(db_session, watch) == after_first


async def test_repeated_identical_price_change_is_one_event(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Та сама зміна ціни, побачена двічі, — один рядок.

    ⚠️ **Наслідок, який варто знати.** Ключ — це пара «було → стало», тож
    коливання ціни туди-сюди між двома значеннями дає рівно дві події, а не
    нову на кожен рух: третій перехід `25000→19999` повторює перший ключ і
    глушиться як дубль.

    Це свідомий бік детермінованого ключа. Альтернатива — домішати до ключа
    час, — зробила б повторний прохід на незміненому оголошенні джерелом
    нескінченного спаму, а це набагато гірша відмова: продавець, який щодня
    ставить ціну туди-сюди, отримає від нас дві події замість тридцяти.
    """
    watch, _ = await seed_watch(db_session, price=25000)

    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=19999))
    await run_check(db_session, olx)
    await _due_again(db_session, watch)
    await run_check(db_session, olx)

    assert [key for _, key in await events(db_session, watch)] == ["25000.00→19999.00 UAH"]

    # Ціна повернулася назад — це ІНША пара «було → стало», тобто своя подія.
    await _due_again(db_session, watch)
    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=25000))
    await run_check(db_session, olx)

    assert [key for _, key in await events(db_session, watch)] == [
        "25000.00→19999.00 UAH",
        "19999.00→25000.00 UAH",
    ]

    # А третій перехід повторює ключ першого — і глушиться як дубль.
    await _due_again(db_session, watch)
    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=19999))
    report = await run_check(db_session, olx)

    assert report.events == 0
    assert len(await events(db_session, watch)) == 2


async def test_one_duplicate_event_does_not_swallow_its_neighbour(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """🔴 Проковтнутий дубль забирає з собою рівно себе, а не сусідню подію.

    У задачі 556 батчева вставка під `except IntegrityError` ковтала весь батч:
    один відхилений рядок читався як «уже створено», і сусідня справжня подія
    зникала безшумно. Тут кожна подія вставляється поодинці, у власному
    savepoint, тож конфлікт на одній не торкається іншої.

    Сценарій: подія про вміст уже існує — рівно з тим ключем, який складе
    прохід, — а ціна змінилася вперше. Має вціліти саме подія про ціну.
    """
    watch, listing = await seed_watch(db_session, price=25000, title="Було")
    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=19999, title="Стало"))

    # Ключ рахуємо з того самого тіла, яким відповість підставний OLX, — інакше
    # колізії не буде й тест перевірятиме не те, що обіцяє.
    payload = offer_payload(OLX_ID, price=19999, title="Стало")
    expected = Offer.from_api(payload)
    db_session.add(
        Notification(
            user_id=watch.user_id,
            watch_id=watch.id,
            listing_id=listing.id,
            type=NotificationType.CONTENT_CHANGE,
            event_key=content_event_key(expected.title, expected.description),
        )
    )
    await db_session.commit()

    report = await run_check(db_session, olx)

    # Подія про вміст — дубль і мовчить; сусідня про ціну створена.
    assert report.events == 1
    types = [type_ for type_, _ in await events(db_session, watch)]
    assert types.count(NotificationType.PRICE_CHANGE.value) == 1
    assert types.count(NotificationType.CONTENT_CHANGE.value) == 1


# ──────────────────────────────── вибірка ────────────────────────────────


async def test_paused_and_foreign_watches_are_not_selected(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Призупинене стеження й стеження неживого користувача воркера не цікавлять."""
    listing = await seed_listing(db_session, OLX_ID)
    paused_user = await make_user(db_session, "paused@example.com")
    await make_watch(db_session, paused_user, listing, is_active=False)

    dead_user = await make_user(db_session, "dead@example.com", is_active=False)
    await make_watch(db_session, dead_user, listing)

    deleted_user = await make_user(db_session, "deleted@example.com")
    deleted_user.deleted_at = datetime.now(UTC)
    await db_session.commit()
    await make_watch(db_session, deleted_user, listing)

    assert await select_due_watches(db_session, limit=10) == []


async def test_watch_is_not_checked_before_its_interval_elapses(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Період обирає людина — і до його кінця стеження в вибірку не потрапляє."""
    _, listing = await seed_watch(
        db_session, check_interval_seconds=1800, last_checked_at=datetime.now(UTC)
    )
    watch_id = (
        await db_session.scalars(
            select(ListingWatch.id).where(ListingWatch.listing_id == listing.id)
        )
    ).one()

    assert await select_due_watches(db_session, limit=10) == []

    # Пів години минуло — час настав.
    await db_session.execute(
        update(ListingWatch)
        .where(ListingWatch.id == watch_id)
        .values(last_checked_at=datetime.now(UTC) - timedelta(minutes=31))
    )
    await db_session.commit()
    assert len(await select_due_watches(db_session, limit=10)) == 1


async def test_grace_uses_its_own_schedule_for_a_rare_chosen_period(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """У відстрочці добовий період не прискорюється — він і є нижня межа.

    ⚠️ Це протилежне до того, що робив старий `min`: раніше стеження з добовим
    періодом у відстрочці перевірялося раз на годину. Людина, яка обрала добу,
    обрала її свідомо, і зняття оголошення не привід ходити за неї частіше.
    """
    watch, _ = await seed_watch(
        db_session,
        olx_id=GONE_OLX_ID,
        check_interval_seconds=int(timedelta(days=1).total_seconds()),
    )
    olx.set_gone(GONE_OLX_ID)
    await run_check(db_session, olx)
    await db_session.refresh(watch)
    assert watch.status is WatchStatus.GONE

    await _checked_ago(db_session, watch, timedelta(hours=2))
    assert await select_due_watches(db_session, limit=10) == [], "добовий період — нижня межа"

    await _checked_ago(db_session, watch, timedelta(hours=25))
    assert len(await select_due_watches(db_session, limit=10)) == 1


async def test_grace_step_grows_with_the_age_of_the_removal(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """🔴 SQL знає ті самі сходинки, що й Python, — інакше графіки розійшлися б.

    Тут перевіряється рівно те, чого не видно з чистих функцій: `select_due_watches`
    рахує крок сам, у Postgres, і його `CASE` має давати ту саму сходинку, що
    `grace_step()`. Три віки зняття, і на кожному — пара «ще рано / вже пора».

    Період стеження тут погодинний (дефолтний), тож нижня межа не втручається.
    """
    watch, _ = await seed_watch(db_session, olx_id=GONE_OLX_ID)
    olx.set_gone(GONE_OLX_ID)
    await run_check(db_session, olx)
    await db_session.refresh(watch)
    assert watch.status is WatchStatus.GONE

    cases = (
        # вік зняття, очікуваний крок
        (timedelta(hours=3), timedelta(hours=1)),
        (timedelta(days=3), timedelta(hours=6)),
        (timedelta(days=10), timedelta(days=1)),
    )
    for age, step in cases:
        await set_removed_at(db_session, watch, datetime.now(UTC) - age)

        await _checked_ago(db_session, watch, step - timedelta(minutes=5))
        assert await select_due_watches(db_session, limit=10) == [], f"вік {age}: ще рано"

        await _checked_ago(db_session, watch, step + timedelta(minutes=5))
        assert len(await select_due_watches(db_session, limit=10)) == 1, f"вік {age}: вже пора"


async def test_watch_restored_on_the_tenth_day_returns_to_active(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Головна обіцянка задачі: повернення на 10-й день ще помічається.

    До подовження відстрочки таке стеження вже давно було б `deleted`, і людина
    не дізналася б нічого. Тепер воно живе, перевіряється (рідше, але живе) — і
    повернення дає `active`, знятий `removed_at` і подію про відновлення.
    """
    watch, _ = await seed_watch(db_session, olx_id=GONE_OLX_ID)
    olx.set_gone(GONE_OLX_ID)
    await run_check(db_session, olx)
    assert await status_of(db_session, watch) is WatchStatus.GONE

    # Десятий день відстрочки: закриватися ще рано, крок — добовий.
    await set_removed_at(db_session, watch, datetime.now(UTC) - timedelta(days=10))
    await _checked_ago(db_session, watch, timedelta(days=1, hours=1))
    assert len(await select_due_watches(db_session, limit=10)) == 1

    olx.gone.discard(GONE_OLX_ID)
    olx.set_active(GONE_OLX_ID, offer_payload(GONE_OLX_ID))
    report = await run_check(db_session, olx)

    assert report.restored == 1
    assert report.deleted == 0
    await db_session.refresh(watch)
    assert watch.status is WatchStatus.ACTIVE
    assert watch.removed_at is None
    types = [type_ for type_, _ in await events(db_session, watch)]
    assert NotificationType.LISTING_RESTORED.value in types


async def _checked_ago(db_session: AsyncSession, watch: ListingWatch, ago: timedelta) -> None:
    """Пересунути `last_checked_at` у минуле — щоб не чекати на годинник."""
    await db_session.execute(
        update(ListingWatch)
        .where(ListingWatch.id == watch.id)
        .values(last_checked_at=datetime.now(UTC) - ago)
    )
    await db_session.commit()


async def test_budget_limits_the_pass(db_session: AsyncSession, olx: FakeOfferApi) -> None:
    """Прохід із бюджетом 2 коштує рівно 2 запити — і крапка."""
    user = await make_user(db_session, "many@example.com")
    for index in range(4):
        listing = await seed_listing(db_session, 3000 + index)
        olx.set_active(3000 + index, offer_payload(3000 + index))
        await make_watch(db_session, user, listing)

    report = await run_check(db_session, olx, budget=2)

    assert report.checked == 2
    assert olx.calls == 2


async def test_failure_still_moves_last_checked_at(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Збій не має лишати стеження в нескінченному циклі перевірок."""
    watch, _ = await seed_watch(db_session)
    olx.set_broken(OLX_ID)

    report = await run_check(db_session, olx)

    assert report.errors == 1
    await db_session.refresh(watch)
    assert watch.last_checked_at is not None
    assert await select_due_watches(db_session, limit=10) == []


async def test_one_failure_does_not_break_the_rest_of_the_pass(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Збій на одному стеженні не зриває решту проходу."""
    user = await make_user(db_session, "mixed@example.com")
    broken = await seed_listing(db_session, 4001)
    healthy = await seed_listing(db_session, 4002, price=25000)
    await make_watch(db_session, user, broken)
    watch = await make_watch(db_session, user, healthy)
    olx.set_broken(4001)
    olx.set_active(4002, offer_payload(4002, price=19999))

    report = await run_check(db_session, olx)

    assert report.errors == 1
    assert report.active == 1
    assert [type_ for type_, _ in await events(db_session, watch)] == [
        NotificationType.PRICE_CHANGE.value
    ]


async def test_blocked_stops_the_whole_pass(db_session: AsyncSession, olx: FakeOfferApi) -> None:
    """403 стосується всього воркера — довбати OLX рештою пачки не можна."""
    import httpx

    user = await make_user(db_session, "blocked@example.com")
    for index in range(3):
        listing = await seed_listing(db_session, 5000 + index)
        await make_watch(db_session, user, listing)

    def handle(request: httpx.Request) -> httpx.Response:
        olx.asked.append(0)
        return httpx.Response(403, text="blocked")

    from app.olx import OlxClient

    async with OlxClient(
        base_url="https://olx.test",
        transport=httpx.MockTransport(handle),
        min_request_interval=0,
        max_retries=0,
    ) as client:
        report = await WatchChecker(db_session, client).run(budget=10)

    assert report.stopped == "blocked"
    assert report.checked == 1, "після 403 решта пачки не перевіряється"


async def test_cooldown_is_shared_with_the_tracker(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """⚠️ Пауза перевірки — та сама, що читає трекінг.

    Інакше за одне оголошення сервіс платив би двічі: раз стеженням, раз
    трекером.
    """
    _, listing = await seed_watch(db_session)
    olx.set_active(OLX_ID, offer_payload(OLX_ID))
    redis = FakeRedis(decode_responses=True)
    cooldown = ListingCheckCooldown(redis)
    try:
        async with olx.client() as client:
            await WatchChecker(db_session, client, cooldown=cooldown).run(budget=10)
        # Трекінг, який спитає про це оголошення, побачить його на паузі.
        assert await cooldown.due([listing.id]) == []
    finally:
        await redis.aclose()


async def test_report_counts_everything_the_pass_did(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Підсумок проходу — те, за чим його читають у логах."""
    await seed_watch(db_session, price=25000)
    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=19999))

    report = await run_check(db_session, olx)

    assert report.as_dict() == {
        "checked": 1,
        "active": 1,
        "removed": 0,
        "restored": 0,
        "deleted": 0,
        "unknown": 0,
        "events": 1,
        "errors": 0,
        "stopped": None,
    }


async def test_notifications_stay_unique_per_watch(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Двоє людей стежать за одним оголошенням — події в кожного свої."""
    listing = await seed_listing(db_session, OLX_ID, price=25000)
    first = await make_user(db_session, "first@example.com")
    second = await make_user(db_session, "second@example.com")
    watch_one = await make_watch(db_session, first, listing)
    watch_two = await make_watch(db_session, second, listing)
    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=19999))

    await run_check(db_session, olx)

    assert len(await events(db_session, watch_one)) == 1
    assert len(await events(db_session, watch_two)) == 1
    total = await db_session.scalar(
        select(func.count()).select_from(Notification).where(Notification.watch_id.isnot(None))
    )
    assert int(total or 0) == 2
