"""Сповіщення «ціна впала»: кому, коли й скільки разів.

БД справжня, OLX підставний — ті самі підробки, що в `test_tracking.py`
(поштучна перевірка оголошення) і `test_polling.py` (видача фільтра). Тобто
перевіряється весь ланцюг «відповідь OLX → зліпок → подія → повідомлення», а не
його середина.

Головне, що тут доводиться:

* подія створюється **тільки** тим фільтрам, які про це оголошення вже
  сповіщали, і тільки коли падіння перейшло поріг;
* серія дрібних знижень дає **одне** повідомлення, а не одне на кожен день, —
  бо відлік іде від ціни, про яку вже сповіщали;
* 🔴 перепост, дешевший за надіслане, пробиває глушіння дедупу, а рівноцінний
  і дорожчий — ні;
* подія їде в усі активні канали, і в кожному видно «було → стало».

⚠️ **Про час.** Тест живе в одній транзакції, а `now()` у Postgres — це час її
початку: усі зліпки й сповіщення дістали б однакову мітку, і «ціна на момент
сповіщення» перетворилася б на «ціна зараз». Тому між проходами історія
зсувається назад руками — `a_day_passes()`. У проді кожен прохід — окрема
транзакція, і зсув відтворює саме це.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import ColumnElement, literal_column, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.dedup import DuplicateDetector
from app.models import (
    ChannelType,
    DeliveryStatus,
    FilterMatch,
    Listing,
    ListingSnapshot,
    ListingWatch,
    Notification,
    NotificationType,
)
from app.olx import Offer
from app.services.listings import ListingStore
from app.services.polling import FilterPoller
from app.services.price_drop import DropThresholds, PriceDrop
from app.services.tracking import ListingTracker
from tests.channel_fakes import FakeChannelSender
from tests.delivery_helpers import make_channel, make_email_channel
from tests.delivery_helpers import make_listing as make_bare_listing
from tests.telegram_fakes import FakeTransport
from tests.test_dedup import HASH_A, HASH_B, listing_payload, set_hashes, twin
from tests.test_delivery import dispatcher
from tests.test_polling import FakeOlx, count, make_filter, make_user, offer_payload, search_payload
from tests.test_tracking import FakeOfferApi, notify, seed_listing

#: Нерозривний пробіл — саме ним у повідомленні розділені тисячі й валюта.
NBSP = " "

#: Скільки оголошенню «років» у всіх трекінгових сценаріях. Фіксуємо, бо від
#: віку залежить крок перевірки, а нас цікавить ціна, а не розклад.
AGE = timedelta(days=2)


@pytest.fixture
def olx() -> FakeOfferApi:
    return FakeOfferApi()


# ─────────────────────────────── хелпери ───────────────────────────────


async def a_day_passes(session: AsyncSession) -> None:
    """Зсунути всю наявну історію на добу назад.

    Єдиний спосіб отримати в тесті різні мітки часу: `now()` у Postgres — це
    час початку транзакції, а весь тест — одна транзакція (див. докстрінг
    модуля). Зсуваються зліпки, сповіщення й `last_seen_at` — тобто рівно те,
    що в проді розсунув би сам плин часу між проходами.
    """
    day: ColumnElement[timedelta] = literal_column("interval '1 day'")
    await session.execute(
        update(ListingSnapshot).values(captured_at=ListingSnapshot.captured_at - day)
    )
    await session.execute(update(Notification).values(created_at=Notification.created_at - day))
    await session.execute(update(Listing).values(last_seen_at=Listing.last_seen_at - day))
    await session.commit()


def offer_at(olx_id: int, price: float, **overrides: Any) -> dict[str, Any]:
    """Те саме оголошення за іншою ціною — дата створення не зсувається."""
    return offer_payload(olx_id, price=price, created=datetime.now(UTC) - AGE, **overrides)


async def price_drops(session: AsyncSession) -> list[Notification]:
    """Усі створені події «ціна впала», найстаріші згори."""
    return list(
        await session.scalars(
            select(Notification)
            .where(Notification.type == NotificationType.PRICE_DROP)
            .order_by(Notification.id)
        )
    )


async def store_listing(session: AsyncSession, payload: dict[str, Any]) -> Listing:
    """Покласти оголошення в базу поза будь-яким фільтром.

    Так у житті з'являється більшість перепостів: їх знаходить чужий фільтр,
    а наш бачить уже готовий рядок.
    """
    await ListingStore(session).save_many([Offer.from_api(payload)])
    await session.commit()
    return (await session.scalars(select(Listing).where(Listing.olx_id == payload["id"]))).one()


async def hashes_catch_up(session: AsyncSession, *listings: Listing) -> None:
    """Проставити оголошенням однакові хеші фото — так, як це робить хешування.

    До цього моменту перепост із іншою ціною дублікатом не вважається: без
    фотографій єдине правило, яке лишається, вимагає ще й однакової ціни
    (`app/dedup/signals.py`). Саме тому дешевші перепости й знаходяться пізніше
    — коли картинки наздогнали опитування.
    """
    for listing in listings:
        await set_hashes(session, listing, HASH_A, HASH_B)


# ────────────────────────────── саме правило ──────────────────────────────


@pytest.mark.parametrize(
    ("was", "now", "expected"),
    [
        # 800 → 550: справжнє зниження з бази хвилі 3 — 31% і 250 ₴.
        (800, 550, True),
        # 33 500 → 32 000: теж справжнє. Лише 4.5%, але півтори тисячі гривень —
        # кон'юнкція порогів відсіяла б саме його.
        (33_500, 32_000, True),
        # Рівно 5%: дешевий товар, де гривні мало важать.
        (200, 190, True),
        # 10 ₴ з 30 000 — шум, і за відсотками, і за грошима.
        (30_000, 29_990, False),
        (600, 599, False),
        # Ціна не змінилася або зросла — не наша подія.
        (550, 550, False),
        (550, 800, False),
    ],
)
def test_threshold_fires_on_percent_or_on_money(was: int, now: int, expected: bool) -> None:
    """Поріг подвійний і спрацьовує за будь-яким із двох — див. докстрінг модуля."""
    drop = PriceDrop(was=Decimal(was), now=Decimal(now), currency="UAH")

    # Порожній `resolve()` — це дефолти сервісу, тобто рівно ті числа, які цей
    # набір випадків і пінить. Пофільтрові пороги перевіряє
    # `tests/test_price_thresholds.py`.
    assert drop.worth_sending(DropThresholds.resolve()) is expected


def test_event_key_carries_both_prices() -> None:
    """Ключ події самодостатній: із нього відновлюється все повідомлення."""
    drop = PriceDrop(was=Decimal("29500"), now=Decimal("27800.00"), currency="UAH")

    assert drop.event_key == "29500.00→27800.00 UAH"
    assert PriceDrop.parse(drop.event_key) == drop
    assert drop.amount == Decimal("1700")
    assert drop.percent == Decimal("5.8")


@pytest.mark.parametrize("key", ["", "19999.00 UAH", "було→стало", "27800.00", "-1→2 UAH"])
def test_unreadable_event_key_is_not_a_crash(key: str) -> None:
    """Чужий або зіпсований ключ — це `None`, а не виняток посеред доставки."""
    assert PriceDrop.parse(key) is None


def test_event_key_without_currency_still_round_trips() -> None:
    """Оголошення без валюти — рідкість, але не привід ламати ключ."""
    drop = PriceDrop(was=Decimal("100.00"), now=Decimal("50.00"))

    assert drop.event_key == "100.00→50.00"
    assert PriceDrop.parse(drop.event_key) == drop


# ──────────────────── падіння у вже відомому оголошенні ────────────────────


async def test_drop_above_threshold_creates_an_event(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Справжній випадок із бази: 800 → 550. Той, кому писали, дізнається."""
    listing = await seed_listing(db_session, 1001, price=800, published_ago=AGE)
    notification = await notify(db_session, listing, email="drop@example.com")
    await a_day_passes(db_session)
    olx.set_active(1001, offer_at(1001, 550))

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.price_drops == 1
    (event,) = await price_drops(db_session)
    assert event.filter_id == notification.filter_id
    assert event.user_id == notification.user_id
    assert event.listing_id == listing.id
    assert event.event_key == "800.00→550.00 UAH"
    # Подія стає в чергу так само, як «знайдено нове»: доставка розведе її сама.
    assert event.delivery_status is DeliveryStatus.PENDING
    assert event.sent_at is None


async def test_small_drop_stays_silent(db_session: AsyncSession, olx: FakeOfferApi) -> None:
    """10 ₴ з 30 000 — це шум: історія його бачить, користувач — ні."""
    listing = await seed_listing(db_session, 1001, price=30_000, published_ago=AGE)
    await notify(db_session, listing, email="noise@example.com")
    await a_day_passes(db_session)
    olx.set_active(1001, offer_at(1001, 29_990))

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.changed == 1, "зліпок пишеться як завжди — це історія, а не сповіщення"
    assert report.price_drops == 0
    assert await price_drops(db_session) == []


async def test_price_rise_is_never_an_event(db_session: AsyncSession, olx: FakeOfferApi) -> None:
    """Подорожчання видне в історії, і повідомлення про нього нікому не потрібне."""
    listing = await seed_listing(db_session, 1001, price=25_000, published_ago=AGE)
    await notify(db_session, listing, email="up@example.com")
    await a_day_passes(db_session)
    olx.set_active(1001, offer_at(1001, 31_000))

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.changed == 1
    assert report.price_drops == 0


async def test_a_series_of_small_drops_is_one_notification(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """🔴 Продавець знижує ціну щодня — користувач отримує одне повідомлення.

    Кожен окремий крок дрібний, а разом вони врешті набирають поріг. Якби
    відлік ішов від попереднього зліпка, не спрацював би жоден крок; якби від
    попереднього — спрацював кожен. Відлік іде від ціни, про яку сповіщали.
    """
    listing = await seed_listing(db_session, 1001, price=600, published_ago=AGE)
    await notify(db_session, listing, email="series@example.com")

    async with olx.client() as client:
        for price in (590, 580, 575):
            await a_day_passes(db_session)
            olx.set_active(1001, offer_at(1001, price))
            report = await ListingTracker(db_session, client).run(budget=10)
            assert report.changed == 1, f"{price}: зліпок пишеться щоразу"
            assert report.price_drops == 0, f"{price}: крок дрібний — писати нема про що"

        await a_day_passes(db_session)
        olx.set_active(1001, offer_at(1001, 560))
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.price_drops == 1
    # Ключ показує, від чого рахували: від сповіщених 600, а не від учорашніх 575.
    assert [event.event_key for event in await price_drops(db_session)] == ["600.00→560.00 UAH"]

    # І наступна дрібна знижка — уже від 560, тобто теж мовчить.
    await a_day_passes(db_session)
    olx.set_active(1001, offer_at(1001, 555))
    async with olx.client() as client:
        assert (await ListingTracker(db_session, client).run(budget=10)).price_drops == 0


async def test_the_same_price_is_not_announced_twice(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Ціна стрибнула вгору й повернулася — це не нова знижка."""
    listing = await seed_listing(db_session, 1001, price=800, published_ago=AGE)
    await notify(db_session, listing, email="bounce@example.com")

    async with olx.client() as client:
        for price in (550, 800, 550):
            await a_day_passes(db_session)
            olx.set_active(1001, offer_at(1001, price))
            await ListingTracker(db_session, client).run(budget=10)

    assert len(await price_drops(db_session)) == 1


async def test_listing_nobody_was_notified_about_creates_nothing(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """«Ціна впала на те, чого ти не бачив» — повідомлення нізвідки."""
    await seed_listing(db_session, 1001, price=800, published_ago=AGE)
    await a_day_passes(db_session)
    olx.set_active(1001, offer_at(1001, 550))

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.changed == 1
    assert report.price_drops == 0
    assert await count(db_session, Notification) == 0


async def test_only_the_filter_that_was_notified_gets_the_event(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Збіг у `filter_matches` — ще не сповіщення, і події він не дає."""
    listing = await seed_listing(db_session, 1001, price=800, published_ago=AGE)
    notification = await notify(db_session, listing, email="watched@example.com")
    quiet_user = await make_user(db_session, "quiet@example.com")
    quiet_filter = await make_filter(db_session, quiet_user, name="той, хто лише бачив")
    db_session.add(FilterMatch(filter_id=quiet_filter.id, listing_id=listing.id))
    await db_session.commit()
    await a_day_passes(db_session)
    olx.set_active(1001, offer_at(1001, 550))

    async with olx.client() as client:
        await ListingTracker(db_session, client).run(budget=10)

    (event,) = await price_drops(db_session)
    assert event.filter_id == notification.filter_id


async def test_a_watch_event_is_not_mistaken_for_a_notified_filter(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """🔴 Стеження в `notifications` не має ставати «фільтром, якому вже писали».

    Вибірка «кому вже писали про це оголошення» бере останнє сповіщення
    кожного фільтра через `DISTINCT ON (filter_id)`, а в події стеження
    `filter_id` порожній — і для `DISTINCT ON` NULL це окреме значення, тобто
    така подія проходить у вихід нарівні з фільтрами.

    Наслідок не косметичний, і саме тому цей тест сторожить **фільтр**, а не
    стеження. Подія з такого рядка створюється без джерела взагалі
    (`filter_id` і `watch_id` обидва NULL), `CHECK (num_nonnulls(...) = 1)`
    відхиляє **весь** батч, а `except IntegrityError` в `_insert` ковтає це як
    «події вже створені». Тобто справжній фільтр, якому падіння належало,
    мовчки лишається без сповіщення — і винним виглядає він, а не сусіднє
    стеження.
    """
    listing = await seed_listing(db_session, 1001, price=800, published_ago=AGE)
    entitled = await notify(db_session, listing, email="entitled-filter@example.com")
    watcher = await make_user(db_session, "watcher@example.com")
    watch = ListingWatch(user_id=watcher.id, listing_id=listing.id)
    db_session.add(watch)
    await db_session.flush()
    db_session.add(
        Notification(
            user_id=watcher.id,
            watch_id=watch.id,
            listing_id=listing.id,
            type=NotificationType.PRICE_CHANGE,
        )
    )
    await db_session.commit()
    await a_day_passes(db_session)
    olx.set_active(1001, offer_at(1001, 550))

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    # Рівно одна подія, і вона фільтрова: стеження свої події отримує від
    # трекінгу, а не звідси (`app/services/price_drop.py`).
    assert report.price_drops == 1
    (event,) = await price_drops(db_session)
    assert event.filter_id == entitled.filter_id
    assert event.watch_id is None


async def test_currency_change_is_not_a_drop(db_session: AsyncSession, olx: FakeOfferApi) -> None:
    """25 000 UAH → 600 USD дешевшим не стало — порівнювати нічого."""
    listing = await seed_listing(db_session, 1001, price=25_000, published_ago=AGE)
    await notify(db_session, listing, email="currency@example.com")
    await a_day_passes(db_session)
    olx.set_active(1001, offer_at(1001, 600, currency="USD"))

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.changed == 1
    assert report.price_drops == 0


# ──────────────────────── дешевший перепост ────────────────────────
# 🔴 Найважливіша частина файлу: до цієї задачі перепост із нижчою ціною
# глушився мовчки, і це була найпомітніша можлива втрата.


def repost_payload(olx_id: int, *, price: float) -> dict[str, Any]:
    """Перевиставлене оголошення: той самий товар, нові файли фото, своя ціна.

    Ціна — параметр, бо саме вона тут і перевіряється, а решта збігається з
    оригіналом: `twin()` для того й існує.
    """
    return twin(olx_id, photos=("c", "d"), price=price)


async def notified_about_the_original(
    db_session: AsyncSession, email: str, *, price: float
) -> tuple[Any, FilterPoller, FakeOlx, dict[str, Any]]:
    """Спільний пролог: фільтр отримав сповіщення про оригінал за `price`.

    Вік оригіналу — `AGE`, і це не дрібниця. Він має бути **старшим** за
    перепост, інакше дедуплікація визнає оригіналом якраз перепост
    (`DuplicateDetector.apply`), але водночас лишатися в межах
    `listing_max_age_days`: за старіше опитування не сповіщає взагалі
    (вторинна відсічка новизни), і сповіщати про падіння ціни було б нікому.
    """
    filler = listing_payload(8100, seller_id=900, title="Зарядний кабель USB-C")
    original = twin(8101, created=datetime.now(UTC) - AGE, photos=("a", "b"), price=price)

    user = await make_user(db_session, email)
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([filler]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)  # тихе засіяння
    olx.set_pages(search_payload([original, filler]))
    await poller.poll(instance.id)  # сповіщення про оригінал
    assert await count(db_session, Notification) == 1
    return instance, poller, olx, original


async def repost_appears(
    db_session: AsyncSession, payload: dict[str, Any], *, original_olx_id: int = 8101
) -> Listing:
    """Перепост у базі, уже позначений дублікатом, — як після хешування.

    Приймає **готовий** payload, а не ціну: рівно те саме оголошення потім
    повертається у видачі фільтра. Зібрані окремо, вони розійшлися б у ціні —
    і тест перевіряв би не те, про що написано в його назві.
    """
    clone = await store_listing(db_session, payload)
    original = (
        await db_session.scalars(select(Listing).where(Listing.olx_id == original_olx_id))
    ).one()
    await hashes_catch_up(db_session, original, clone)
    match = await DuplicateDetector(db_session).resolve(clone.id)
    await db_session.commit()
    assert match is not None, "перепост має бути визнаний перепостом"
    return clone


async def test_cheaper_repost_breaks_through_the_dedup_silence(db_session: AsyncSession) -> None:
    """🔴 Той самий товар перевиставили дешевше — це подія, а не мовчання."""
    instance, poller, olx, original = await notified_about_the_original(
        db_session, "cheaper@example.com", price=29_500
    )
    await a_day_passes(db_session)
    repost = repost_payload(8102, price=27_800)
    clone = await repost_appears(db_session, repost)

    olx.set_pages(search_payload([repost, original]))
    result = await poller.poll(instance.id)

    assert result.suppressed == 1, "дедуп спрацював як завжди"
    assert result.notifications == 0, "«знайдено нове» не створюється — це той самий товар"
    assert result.price_drops == 1, "але й мовчання не сталося"
    (event,) = await price_drops(db_session)
    assert event.listing_id == clone.id
    assert event.filter_id == instance.id
    assert event.event_key == "29500.00→27800.00 UAH"
    # Дублікатом він від цього бути не перестав: це ставлення до сповіщення, а
    # не до факту дублювання.
    assert await db_session.scalar(
        select(Listing.duplicate_of_id).where(Listing.id == clone.id)
    ) == await db_session.scalar(select(Listing.id).where(Listing.olx_id == 8101))


@pytest.mark.parametrize(("price", "why"), [(29_500, "рівноцінний"), (31_000, "дорожчий")])
async def test_repost_without_a_better_price_stays_silent(
    db_session: AsyncSession, price: int, why: str
) -> None:
    """Виняток саме на дешевшу ціну: решта перепостів мовчить, як і мовчала."""
    instance, poller, olx, original = await notified_about_the_original(
        db_session, f"same-{price}@example.com", price=29_500
    )
    await a_day_passes(db_session)
    repost = repost_payload(8102, price=price)
    await repost_appears(db_session, repost)

    olx.set_pages(search_payload([repost, original]))
    result = await poller.poll(instance.id)

    assert result.suppressed == 1
    assert result.notifications == 0
    assert result.price_drops == 0, f"{why} перепост — не привід писати"
    assert await count(db_session, Notification) == 1


async def test_a_barely_cheaper_repost_is_still_noise(db_session: AsyncSession) -> None:
    """Поріг для перепосту той самий: 100 ₴ з 29 500 — це не новина."""
    instance, poller, olx, original = await notified_about_the_original(
        db_session, "barely@example.com", price=29_500
    )
    await a_day_passes(db_session)
    repost = repost_payload(8102, price=29_400)
    await repost_appears(db_session, repost)

    olx.set_pages(search_payload([repost, original]))
    result = await poller.poll(instance.id)

    assert result.suppressed == 1
    assert result.price_drops == 0


# ────────────────────────────── доставка ──────────────────────────────


async def test_price_drop_reaches_every_active_channel(db_session: AsyncSession) -> None:
    """Подія розводиться по всіх каналах, і в кожному це «було → стало»."""
    user = await make_user(db_session, "channels@example.com")
    instance = await make_filter(db_session, user, name="iPhone 15")
    await make_channel(db_session, user)
    await make_email_channel(db_session, user)
    listing = await make_bare_listing(db_session, 3001, price=Decimal("27800.00"))
    db_session.add(
        Notification(
            user_id=user.id,
            filter_id=instance.id,
            listing_id=listing.id,
            type=NotificationType.PRICE_DROP,
            event_key="29500.00→27800.00 UAH",
        )
    )
    await db_session.commit()
    transport = FakeTransport()
    email = FakeChannelSender(ChannelType.EMAIL)

    report = await dispatcher(db_session, transport, email).run()

    assert report.sent == 2, "два активні канали — дві доставки"
    assert len(email.sent) == 1
    text = transport.sent[0].text
    assert text.startswith("📉")
    assert f"<s>29{NBSP}500{NBSP}грн</s>" in text
    assert f"<b>27{NBSP}800{NBSP}грн</b>" in text
    assert f"Дешевше на 1{NBSP}700{NBSP}грн (5,8%)" in text
    assert "🆕" not in text, "це не «знайдено нове»"
