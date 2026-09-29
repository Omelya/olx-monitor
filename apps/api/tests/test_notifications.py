"""Історія сповіщень: `GET /notifications` і `GET /notifications/listings/{id}`.

БД справжня, дані розкладаються руками — саме тому, що перевіряється тут не
«чи повертається список», а збіг двох зрізів одного оголошення: яким воно було,
коли ми написали користувачу, і яким стало потім.

Списків два, і плутати їх не можна. `GET /notifications` — рядок на
**оголошення**: остання зміна плюс `events_total`. `GET
/notifications/listings/{id}` — рядок на **подію** одного оголошення. Тести на
вміст рядка живуть у першому (він і є те, що людина бачить першим), тести на
«три події — три рядки» — у другому.

Головне, що доводиться:

* оголошення з трьома подіями — це **один** рядок списку, і в ньому остання;
* порядок — за останньою зміною, а не за появою оголошення в історії;
* `limit`/`offset`/`total` рахують оголошення, а не сповіщення;
* історія сусіда невидима, а фільтрація за його `filter_id` дає 404, не порожню
  сторінку;
* «ціна на момент сповіщення» береться зі зліпка **не пізніше** сповіщення, а
  не з найсвіжішого взагалі — інакше «було/стало» показувало б «стало/стало»;
* оголошення без жодного зліпка лишається в історії, а не зникає з неї і не
  обростає вигаданими ознаками змін;
* `failed` через непідключений Telegram відрізняється від справжнього збою
  доставки машиночитно, а не текстом.

⚠️ Часові мітки скрізь виставляються явно. Тест живе в одній транзакції, а
`now()` у Postgres — це час її початку: покластися на `server_default` означало
б отримати всі рядки з однаковим `created_at` і не перевірити ні порядок, ні
відсічку зліпків.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    REMOVED_GRACE_PERIOD,
    ChannelType,
    DeliveryFailure,
    DeliveryStatus,
    Filter,
    FilterMatch,
    Listing,
    ListingPhoto,
    ListingSnapshot,
    ListingStatus,
    ListingWatch,
    Notification,
    NotificationChannel,
    NotificationDelivery,
    NotificationType,
    User,
)
from app.services.delivery import NO_CHANNEL_ERROR
from tests.conftest import auth_headers, create_user_with_tokens, error_code

#: Точка відліку всіх міток у тестах — щоб «до» і «після» читалися очима.
NOW = datetime(2026, 8, 13, 18, 0, tzinfo=UTC)

PHOTO_TEMPLATE = "https://ireland.apollo.olxcdn.com:443/v1/files/x-UA/image;s={width}x{height}"


# ───────────────────────────── дані в базі ─────────────────────────────


async def make_filter(session: AsyncSession, user: User, *, name: str = "iPhone 15") -> Filter:
    instance = Filter(user_id=user.id, name=name, params={"query": "iphone 15"})
    session.add(instance)
    await session.commit()
    return instance


async def make_listing(session: AsyncSession, olx_id: int, **overrides: Any) -> Listing:
    values: dict[str, Any] = {
        "olx_id": olx_id,
        "url": f"https://www.olx.ua/d/uk/obyavlenie/test-ID{olx_id}.html",
        "title": "iPhone 15 Pro 256GB",
        "description": "Продам терміново",
        "price": Decimal("25000.00"),
        "currency": "UAH",
        "published_at": NOW - timedelta(hours=2),
        "raw": {},
    }
    values.update(overrides)
    listing = Listing(**values)
    session.add(listing)
    await session.commit()
    return listing


async def make_snapshot(
    session: AsyncSession, listing: Listing, *, captured_at: datetime, **overrides: Any
) -> ListingSnapshot:
    """Зліпок оголошення. За замовчуванням — копія його поточного стану."""
    values: dict[str, Any] = {
        "listing_id": listing.id,
        "captured_at": captured_at,
        "price": listing.price,
        "currency": listing.currency,
        "title": listing.title,
        "description": listing.description,
        "status": listing.status,
    }
    values.update(overrides)
    snapshot = ListingSnapshot(**values)
    session.add(snapshot)
    await session.commit()
    return snapshot


async def make_notification(
    session: AsyncSession,
    user: User,
    instance: Filter,
    listing: Listing,
    *,
    created_at: datetime = NOW,
    **overrides: Any,
) -> Notification:
    values: dict[str, Any] = {
        "user_id": user.id,
        "filter_id": instance.id,
        "listing_id": listing.id,
        "created_at": created_at,
        "delivery_status": DeliveryStatus.PENDING,
    }
    values.update(overrides)
    notification = Notification(**values)
    session.add(notification)
    await session.commit()
    return notification


async def make_watch(session: AsyncSession, user: User, listing: Listing) -> ListingWatch:
    """Стеження за оголошенням — рядком, бо сервісу до нього ще немає."""
    watch = ListingWatch(user_id=user.id, listing_id=listing.id)
    session.add(watch)
    await session.commit()
    return watch


async def make_watch_notification(
    session: AsyncSession,
    user: User,
    watch: ListingWatch,
    listing: Listing,
    *,
    created_at: datetime = NOW,
    **overrides: Any,
) -> Notification:
    """Подія зі стеження: заповнений `watch_id`, порожній `filter_id`."""
    values: dict[str, Any] = {
        "user_id": user.id,
        "watch_id": watch.id,
        "listing_id": listing.id,
        "created_at": created_at,
        "type": NotificationType.PRICE_CHANGE,
        "delivery_status": DeliveryStatus.PENDING,
    }
    values.update(overrides)
    notification = Notification(**values)
    session.add(notification)
    await session.commit()
    return notification


async def make_delivery(
    session: AsyncSession,
    notification: Notification,
    *,
    channel: NotificationChannel | None = None,
    status: DeliveryStatus = DeliveryStatus.SENT,
    **overrides: Any,
) -> NotificationDelivery:
    """Рядок доставки події в один канал."""
    values: dict[str, Any] = {
        "notification_id": notification.id,
        "channel_id": None if channel is None else channel.id,
        "channel_type": None if channel is None else channel.type,
        "status": status,
    }
    values.update(overrides)
    delivery = NotificationDelivery(**values)
    session.add(delivery)
    await session.commit()
    return delivery


async def make_channel(
    session: AsyncSession, user: User, *, channel_type: ChannelType = ChannelType.TELEGRAM
) -> NotificationChannel:
    channel = NotificationChannel(user_id=user.id, type=channel_type, config={"chat_id": 42})
    session.add(channel)
    await session.commit()
    return channel


async def get_user(session: AsyncSession, email: str) -> User:
    user = await session.scalar(select(User).where(User.email == email))
    assert user is not None
    return user


# ────────────────────────────── фікстури ──────────────────────────────


class Actor:
    """Користувач разом із заголовком авторизації — щоб не тягати обидва."""

    def __init__(self, user: User, headers: dict[str, str]) -> None:
        self.user = user
        self.headers = headers


async def make_actor(client: AsyncClient, session: AsyncSession, email: str) -> Actor:
    tokens = await create_user_with_tokens(client, email)
    return Actor(await get_user(session, email), auth_headers(tokens["access_token"]))


@pytest.fixture
async def owner(client: AsyncClient, db_session: AsyncSession) -> Actor:
    return await make_actor(client, db_session, "owner@example.com")


@pytest.fixture
async def stranger(client: AsyncClient, db_session: AsyncSession) -> Actor:
    return await make_actor(client, db_session, "stranger@example.com")


async def history(client: AsyncClient, actor: Actor, **params: Any) -> dict[str, Any]:
    """Згрупований список — рядок на оголошення."""
    response = await client.get("/notifications", params=params, headers=actor.headers)
    assert response.status_code == 200, response.text
    return dict(response.json())


async def listing_history(
    client: AsyncClient, actor: Actor, listing: Listing, **params: Any
) -> dict[str, Any]:
    """Повна історія одного оголошення — рядок на подію."""
    response = await client.get(
        f"/notifications/listings/{listing.id}", params=params, headers=actor.headers
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


# ───────────────────────────── доступ ─────────────────────────────


async def test_requires_authentication(client: AsyncClient) -> None:
    response = await client.get("/notifications")
    assert response.status_code == 401


async def test_history_of_another_user_is_invisible(
    client: AsyncClient, db_session: AsyncSession, owner: Actor, stranger: Actor
) -> None:
    """Сусідні сповіщення не видно ні в списку, ні в лічильнику."""
    mine = await make_filter(db_session, owner.user, name="мій")
    theirs = await make_filter(db_session, stranger.user, name="чужий")
    listing = await make_listing(db_session, 111)
    await make_notification(db_session, owner.user, mine, listing)
    await make_notification(db_session, stranger.user, theirs, listing)

    page = await history(client, owner)

    assert page["total"] == 1
    assert [item["source"]["name"] for item in page["items"]] == ["мій"]


async def test_foreign_filter_id_is_not_found(
    client: AsyncClient, db_session: AsyncSession, owner: Actor, stranger: Actor
) -> None:
    """Чужий фільтр — 404, а не порожня сторінка: інакше це виглядало б як «історія порожня»."""
    theirs = await make_filter(db_session, stranger.user)

    response = await client.get(
        "/notifications", params={"filter_id": theirs.id}, headers=owner.headers
    )

    assert response.status_code == 404
    assert error_code(response) == "filter_not_found"


async def test_unknown_filter_id_is_not_found(client: AsyncClient, owner: Actor) -> None:
    response = await client.get(
        "/notifications", params={"filter_id": 999_999}, headers=owner.headers
    )
    assert response.status_code == 404


# ───────────────────────────── вміст рядка ─────────────────────────────


async def test_row_carries_listing_filter_and_delivery(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Усе, що показує картка: оголошення, фото, фільтр, час і підсумок доставки."""
    instance = await make_filter(db_session, owner.user, name="iPhone 15 у Києві")
    listing = await make_listing(db_session, 222)
    db_session.add(ListingPhoto(listing_id=listing.id, url=PHOTO_TEMPLATE, position=0))
    db_session.add(ListingPhoto(listing_id=listing.id, url=PHOTO_TEMPLATE + "second", position=1))
    await db_session.commit()
    await make_snapshot(db_session, listing, captured_at=NOW)
    notification = await make_notification(
        db_session,
        owner.user,
        instance,
        listing,
        delivery_status=DeliveryStatus.SENT,
        sent_at=NOW + timedelta(seconds=4),
    )
    channel = await make_channel(db_session, owner.user)
    await make_delivery(
        db_session, notification, channel=channel, sent_at=NOW + timedelta(seconds=4)
    )

    [item] = (await history(client, owner))["items"]

    assert item["source"] == {"kind": "filter", "id": instance.id, "name": "iPhone 15 у Києві"}
    assert item["type"] == "new_listing"
    assert item["delivery_status"] == "sent"
    assert item["sent_at"] is not None
    assert item["failure"] is None
    assert item["deliveries"] == [
        {
            "channel_id": channel.id,
            "channel_type": "telegram",
            "status": "sent",
            "sent_at": item["sent_at"],
            "failure": None,
        }
    ]
    assert item["listing"]["olx_id"] == 222
    assert item["listing"]["title"] == "iPhone 15 Pro 256GB"
    assert item["listing"]["status"] == "active"
    # Перше фото — і вже з підставленим розміром, а не шаблоном CDN.
    assert item["listing"]["photo_url"] == PHOTO_TEMPLATE.replace("{width}x{height}", "400x400")


async def test_listing_without_photos_has_no_photo_url(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 223)
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["listing"]["photo_url"] is None


async def test_newest_first(client: AsyncClient, db_session: AsyncSession, owner: Actor) -> None:
    instance = await make_filter(db_session, owner.user)
    for index in range(3):
        listing = await make_listing(db_session, 300 + index)
        await make_notification(
            db_session, owner.user, instance, listing, created_at=NOW + timedelta(minutes=index)
        )

    page = await history(client, owner)

    assert [item["listing"]["olx_id"] for item in page["items"]] == [302, 301, 300]


async def test_sorted_by_last_change_not_by_first_event(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """🔴 Згори — оголошення з найсвіжішою **зміною**, а не з найсвіжішою появою.

    Дослівна вимога критерію, і найлегша її підміна — відсортувати за
    `created_at` **першої** події оголошення: на даних, де кожне оголошення має
    рівно одну подію, різниці немає взагалі, і помилка проходить непоміченою.
    Тому тут `old` знайдено раніше за `fresh`, але подешевшало пізніше — і має
    стояти вище.
    """
    instance = await make_filter(db_session, owner.user)
    old = await make_listing(db_session, 310)
    fresh = await make_listing(db_session, 311)

    await make_notification(db_session, owner.user, instance, old, created_at=NOW)
    await make_notification(
        db_session, owner.user, instance, fresh, created_at=NOW + timedelta(hours=1)
    )
    # …а потім у старішого впала ціна.
    await make_notification(
        db_session,
        owner.user,
        instance,
        old,
        created_at=NOW + timedelta(hours=2),
        type=NotificationType.PRICE_DROP,
        event_key="25000.00→20000.00 UAH",
    )

    page = await history(client, owner)

    assert olx_ids(page) == [310, 311]
    assert page["items"][0]["type"] == "price_drop"


# ───────────────────────── подія і її доставки ─────────────────────────


async def test_row_shows_every_channel_separately(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Дві доставки однієї події — два рядки подробиць, а не один «останній»."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 230)
    telegram = await make_channel(db_session, owner.user, channel_type=ChannelType.TELEGRAM)
    email = await make_channel(db_session, owner.user, channel_type=ChannelType.EMAIL)
    notification = await make_notification(
        db_session, owner.user, instance, listing, delivery_status=DeliveryStatus.SENT, sent_at=NOW
    )
    await make_delivery(db_session, notification, channel=telegram, sent_at=NOW)
    await make_delivery(
        db_session,
        notification,
        channel=email,
        status=DeliveryStatus.FAILED,
        error="SMTP 550",
        failure=DeliveryFailure.SEND_FAILED,
    )

    [item] = (await history(client, owner))["items"]

    # Підсумок — «доїхало хоч кудись», подробиці — по каналах.
    assert item["delivery_status"] == "sent"
    assert [(row["channel_type"], row["status"]) for row in item["deliveries"]] == [
        ("telegram", "sent"),
        ("email", "failed"),
    ]
    assert item["deliveries"][1]["failure"] == "send_failed"


#: Дослівна відповідь релея на недійсний ключ Resend — те, що лежить у колонці
#: `error` після реального інциденту й чого не має бути у відповіді.
RELAY_REJECTION = "535 5.7.8 Resend: invalid API key"


async def test_history_never_shows_the_relay_answer(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Сирий текст чужого сервісу лишається в БД, але не в тілі відповіді.

    Колонка `notification_deliveries.error` навмисно збережена: без неї нічим
    розбирати інциденти. А от у відповідь вона не йде — інакше історія
    сповіщень стала б другим (і непомітнішим) шляхом того самого витоку, який
    закритий у `POST /channels/email`. Клієнту вистачає `failure`.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 231)
    email = await make_channel(db_session, owner.user, channel_type=ChannelType.EMAIL)
    notification = await make_notification(
        db_session,
        owner.user,
        instance,
        listing,
        delivery_status=DeliveryStatus.FAILED,
    )
    delivery = await make_delivery(
        db_session,
        notification,
        channel=email,
        status=DeliveryStatus.FAILED,
        error=RELAY_REJECTION,
        failure=DeliveryFailure.SEND_FAILED,
    )

    response = await client.get("/notifications", headers=owner.headers)

    assert response.status_code == 200, response.text
    assert "Resend" not in response.text
    assert "535" not in response.text
    [item] = response.json()["items"]
    assert "error" not in item
    assert "error" not in item["deliveries"][0]
    # Причина невдачі нікуди не поділася — лише стала машиночитною.
    assert item["failure"] == "send_failed"

    # У БД сирий текст лишається: він і є матеріал для розбору інциденту.
    await db_session.refresh(delivery)
    assert delivery.error == RELAY_REJECTION


async def test_two_events_about_one_listing_are_one_row(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Різні типи подій про одне оголошення — один рядок списку і два в історії.

    Стара схема двох подій узагалі не вміла: `UNIQUE (filter_id, listing_id)`
    фізично не давала вставити другий рядок. Тепер вміє — і саме тому список
    групує: інакше одне оголошення розтягувало б стрічку на стільки карток,
    скільки разів у ньому щось змінилося.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 231)
    await make_notification(db_session, owner.user, instance, listing, created_at=NOW)
    await make_notification(
        db_session,
        owner.user,
        instance,
        listing,
        created_at=NOW + timedelta(hours=1),
        type=NotificationType.PRICE_DROP,
        event_key="25000.00→20000.00 UAH",
    )

    page = await history(client, owner)

    assert page["total"] == 1
    (item,) = page["items"]
    assert item["type"] == "price_drop", "у рядку остання подія, а не перша"
    assert item["events_total"] == 2

    # А обидві події лишилися — просто рівнем нижче.
    full = await listing_history(client, owner, listing)
    assert [row["type"] for row in full["items"]] == ["price_drop", "new_listing"]


async def test_price_drop_row_carries_both_prices(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Рядок «ціна впала» самодостатній: «було → стало» береться з самої події.

    Саме з події, а не з поточних цін: поки вона стояла в черзі, оголошення
    могло подешевшати ще раз, а історія має показувати те, що ми надіслали.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 233, price=Decimal("27800.00"))
    await make_notification(
        db_session,
        owner.user,
        instance,
        listing,
        type=NotificationType.PRICE_DROP,
        event_key="29500.00→27800.00 UAH",
    )

    [item] = (await history(client, owner))["items"]

    assert item["type"] == "price_drop"
    assert item["price_drop"] == {
        "was": "29500.00",
        "now": "27800.00",
        "currency": "UAH",
        # Валюта «було» порожня, поки вона не змінилася, — а в падінні ціни
        # вона не змінюється ніколи (`PriceDrop.between()`).
        "was_currency": None,
        "amount": "1700.00",
        "percent": "5.8",
    }


async def test_new_listing_row_has_no_price_drop(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """⚠️ «Ціна змінилася» — не «ми сповістили про падіння».

    У цього оголошення ціна після сповіщення справді впала, і `price_changed`
    це показує. Але події про падіння не було, тож `price_drop` порожній: одне
    — те, що ми помітили, друге — те, про що написали.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 234, price=Decimal("20000.00"))
    await make_snapshot(
        db_session, listing, captured_at=NOW - timedelta(hours=1), price=Decimal("25000.00")
    )
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["type"] == "new_listing"
    assert item["price_changed"] is True
    assert item["price_drop"] is None


async def test_unreadable_event_key_keeps_the_row(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Ключ, створений старішим кодом або руками, не валить сторінку."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 235)
    await make_notification(
        db_session,
        owner.user,
        instance,
        listing,
        type=NotificationType.PRICE_DROP,
        event_key="подешевшало",
    )

    [item] = (await history(client, owner))["items"]

    assert item["type"] == "price_drop"
    assert item["price_drop"] is None


async def test_event_without_deliveries_has_an_empty_list(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Подію ще не встигли розвести по каналах — це порожній список, не `null`."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 232)
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["delivery_status"] == "pending"
    assert item["deliveries"] == []


# ───────────────────────── ціна на момент сповіщення ─────────────────────────


async def test_price_change_is_detected(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Було 25 000, стало 20 000 — і в рядку видно обидві цифри.

    Зліпок після сповіщення тут не випадковий: якби запит брав просто
    найсвіжіший зліпок, «ціна на момент сповіщення» дорівнювала б поточній і
    зміна не помітилася б ніколи.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 400, price=Decimal("20000.00"))
    await make_snapshot(
        db_session, listing, captured_at=NOW - timedelta(hours=1), price=Decimal("25000.00")
    )
    await make_snapshot(db_session, listing, captured_at=NOW + timedelta(hours=1))
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["price_at_notification"] == "25000.00"
    assert item["listing"]["price"] == "20000.00"
    assert item["price_changed"] is True
    assert item["description_changed"] is False


async def test_same_price_is_not_a_change(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """4500 і 4500.00 — та сама ціна: порівнюється значення, а не текст."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 401, price=Decimal("4500.00"))
    await make_snapshot(
        db_session, listing, captured_at=NOW - timedelta(hours=1), price=Decimal("4500")
    )
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["price_changed"] is False


async def test_currency_change_counts_as_price_change(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """500 USD замість 500 UAH — це зміна ціни, а не збіг чисел."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 402, price=Decimal("500.00"), currency="USD")
    await make_snapshot(db_session, listing, captured_at=NOW - timedelta(hours=1), currency="UAH")
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["currency_at_notification"] == "UAH"
    assert item["price_changed"] is True


async def test_description_change_is_detected(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 403, description="Ціна знижена, терміново")
    await make_snapshot(
        db_session, listing, captured_at=NOW - timedelta(hours=1), description="Продам терміново"
    )
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["description_changed"] is True
    assert item["price_changed"] is False


async def test_listing_without_snapshots_survives(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Ні зліпків, ні вигаданих змін — але рядок в історії лишається."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 404)
    await make_notification(db_session, owner.user, instance, listing)

    page = await history(client, owner)

    assert page["total"] == 1
    [item] = page["items"]
    assert item["price_at_notification"] is None
    assert item["currency_at_notification"] is None
    assert item["price_changed"] is False
    assert item["description_changed"] is False


async def test_snapshot_after_notification_is_ignored(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Зліпок, зроблений уже після сповіщення, ціною «на той момент» не є."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 405, price=Decimal("18000.00"))
    await make_snapshot(db_session, listing, captured_at=NOW + timedelta(minutes=1))
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["price_at_notification"] is None
    assert item["price_changed"] is False


# ───────────────────────────── версії оголошення ─────────────────────────────


async def test_row_carries_the_version_it_is_about(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Рядок несе заголовок і опис **тієї** версії, а не сьогоднішні.

    Це головна обіцянка розділу: подія про зміну опису має показувати опис,
    який був тоді, а не той, що стоїть в оголошенні зараз, — інакше вся
    стрічка виглядає однаково.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(
        db_session, 420, title="iPhone 15 Pro Max", description="Уже проданий", price=Decimal("1")
    )
    await make_snapshot(
        db_session,
        listing,
        captured_at=NOW,
        title="iPhone 15 Pro 256GB",
        description="Продам терміново",
        price=Decimal("25000.00"),
    )
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["version"]["title"] == "iPhone 15 Pro 256GB"
    assert item["version"]["description"] == "Продам терміново"
    assert item["version"]["price"] == "25000.00"
    # Поточний стан лишається окремо — рядок показує обидва зрізи.
    assert item["listing"]["title"] == "iPhone 15 Pro Max"


async def test_previous_version_is_the_one_this_event_replaced(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """«До» — попередній зліпок, а не той, що через дві зміни звідси."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 421)
    await make_snapshot(
        db_session,
        listing,
        captured_at=NOW - timedelta(hours=3),
        title="Айфон",
        price=Decimal("30000.00"),
    )
    await make_snapshot(
        db_session,
        listing,
        captured_at=NOW - timedelta(hours=2),
        title="iPhone 15",
        price=Decimal("27000.00"),
    )
    await make_snapshot(
        db_session,
        listing,
        captured_at=NOW,
        title="iPhone 15 Pro 256GB",
        price=Decimal("25000.00"),
    )
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["version"]["title"] == "iPhone 15 Pro 256GB"
    assert item["previous"]["title"] == "iPhone 15"
    assert item["previous"]["price"] == "27000.00"
    assert item["title_changed"] is True
    assert item["price_changed_here"] is True


async def test_each_event_gets_its_own_pair_of_versions(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Дві події одного оголошення — дві різні пари «до → після».

    Саме тут стара історія й брехала: обидва рядки показували останню назву.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 422, title="Третя назва")
    await make_snapshot(db_session, listing, captured_at=NOW - timedelta(hours=3), title="Перша")
    await make_snapshot(db_session, listing, captured_at=NOW - timedelta(hours=2), title="Друга")
    await make_snapshot(db_session, listing, captured_at=NOW - timedelta(hours=1), title="Третя")
    await make_notification(
        db_session,
        owner.user,
        instance,
        listing,
        created_at=NOW - timedelta(hours=2),
        type=NotificationType.CONTENT_CHANGE,
        event_key="a1b2c3d4e5f6",
    )
    await make_notification(
        db_session,
        owner.user,
        instance,
        listing,
        created_at=NOW - timedelta(hours=1),
        type=NotificationType.CONTENT_CHANGE,
        event_key="f6e5d4c3b2a1",
    )

    page = await listing_history(client, owner, listing)

    newest, older = page["items"]
    assert (newest["previous"]["title"], newest["version"]["title"]) == ("Друга", "Третя")
    assert (older["previous"]["title"], older["version"]["title"]) == ("Перша", "Друга")


async def test_first_version_has_nothing_before_it(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """До першого зліпка нічого не було — і зміни в ньому не вигадуються."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 423)
    await make_snapshot(db_session, listing, captured_at=NOW)
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["version"] is not None
    assert item["previous"] is None
    assert item["title_changed"] is False
    assert item["description_changed_here"] is False
    assert item["price_changed_here"] is False


async def test_snapshot_of_the_same_pass_is_not_the_previous_one(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Зліпок і сповіщення пишуться разом — і мітка в них одна.

    Порівняння за самим `captured_at` брало б «попередньою» цю ж версію, і
    «до → після» показувало б те саме двічі. Ключ лексикографічний саме тому.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 424)
    await make_snapshot(db_session, listing, captured_at=NOW, title="Було")
    await make_snapshot(db_session, listing, captured_at=NOW, title="Стало")
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["version"]["title"] == "Стало"
    assert item["previous"]["title"] == "Було"


async def test_untouched_fields_are_not_marked_as_changed(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Змінився лише опис — заголовок і ціна про зміну не звітують."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 425)
    await make_snapshot(
        db_session, listing, captured_at=NOW - timedelta(hours=1), description="Старий опис"
    )
    await make_snapshot(db_session, listing, captured_at=NOW, description="Новий опис")
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["description_changed_here"] is True
    assert item["previous"]["description"] == "Старий опис"
    assert item["title_changed"] is False
    assert item["price_changed_here"] is False


async def test_listing_without_snapshots_has_no_versions(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Зліпків немає — версій теж, і жодна не вигадується з `listings`."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 426)
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["version"] is None
    assert item["previous"] is None


# ───────────────────────────── стан оголошення ─────────────────────────────


async def test_removed_listing_is_marked_removed(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(
        db_session,
        500,
        status=ListingStatus.REMOVED,
        removed_at=NOW + timedelta(hours=3),
    )
    await make_snapshot(db_session, listing, captured_at=NOW - timedelta(hours=1))
    await make_notification(db_session, owner.user, instance, listing)

    [item] = (await history(client, owner))["items"]

    assert item["listing"]["status"] == "removed"
    assert item["listing"]["removed_at"] is not None


# ───────────────────────────── фільтри вибірки ─────────────────────────────


@pytest.fixture
async def mixed(client: AsyncClient, db_session: AsyncSession, owner: Actor) -> dict[str, Any]:
    """Чотири рядки, у кожного своя особливість — по одному на кожен фільтр.

    Повертає id фільтрів, щоб перевірка `filter_id` не залежала від порядку.
    """
    phones = await make_filter(db_session, owner.user, name="телефони")
    bikes = await make_filter(db_session, owner.user, name="велосипеди")

    channel = await make_channel(db_session, owner.user)

    # 1. Звичайний доставлений рядок, нічого не змінилося.
    plain = await make_listing(db_session, 600)
    await make_snapshot(db_session, plain, captured_at=NOW - timedelta(hours=1))
    delivered = await make_notification(
        db_session,
        owner.user,
        phones,
        plain,
        created_at=NOW,
        delivery_status=DeliveryStatus.SENT,
        sent_at=NOW,
    )
    await make_delivery(db_session, delivered, channel=channel, sent_at=NOW)

    # 2. Ціна впала.
    cheaper = await make_listing(db_session, 601, price=Decimal("20000.00"))
    await make_snapshot(
        db_session, cheaper, captured_at=NOW - timedelta(hours=1), price=Decimal("25000.00")
    )
    await make_notification(
        db_session, owner.user, phones, cheaper, created_at=NOW + timedelta(minutes=1)
    )

    # 3. Опис переписали, а саме оголошення зникло.
    gone = await make_listing(
        db_session,
        602,
        description="Уже продано",
        status=ListingStatus.REMOVED,
        removed_at=NOW + timedelta(hours=2),
    )
    await make_snapshot(
        db_session, gone, captured_at=NOW - timedelta(hours=1), description="Продам терміново"
    )
    no_channel = await make_notification(
        db_session,
        owner.user,
        phones,
        gone,
        created_at=NOW + timedelta(minutes=2),
        delivery_status=DeliveryStatus.FAILED,
        error=NO_CHANNEL_ERROR,
    )
    await make_delivery(
        db_session,
        no_channel,
        status=DeliveryStatus.FAILED,
        error=NO_CHANNEL_ERROR,
        failure=DeliveryFailure.NO_CHANNEL,
    )

    # 4. Інший фільтр — щоб `filter_id` було що відсікати.
    other = await make_listing(db_session, 603)
    await make_snapshot(db_session, other, captured_at=NOW - timedelta(hours=1))
    send_failed = await make_notification(
        db_session,
        owner.user,
        bikes,
        other,
        created_at=NOW + timedelta(minutes=3),
        delivery_status=DeliveryStatus.FAILED,
        error="Telegram відповів 400",
    )
    await make_delivery(
        db_session,
        send_failed,
        channel=channel,
        status=DeliveryStatus.FAILED,
        error="Telegram відповів 400",
        failure=DeliveryFailure.SEND_FAILED,
    )

    return {"phones": phones.id, "bikes": bikes.id, "channel": channel.id}


def olx_ids(page: dict[str, Any]) -> list[int]:
    return [item["listing"]["olx_id"] for item in page["items"]]


async def test_filter_by_filter_id(
    client: AsyncClient, owner: Actor, mixed: dict[str, Any]
) -> None:
    page = await history(client, owner, filter_id=mixed["bikes"])

    assert page["total"] == 1
    assert olx_ids(page) == [603]


async def test_filter_by_listing_status(
    client: AsyncClient, owner: Actor, mixed: dict[str, Any]
) -> None:
    removed = await history(client, owner, listing_status="removed")
    active = await history(client, owner, listing_status="active")

    assert olx_ids(removed) == [602]
    assert removed["total"] == 1
    assert 602 not in olx_ids(active)
    assert active["total"] == 3


async def test_filter_by_change(client: AsyncClient, owner: Actor, mixed: dict[str, Any]) -> None:
    price = await history(client, owner, changed="price")
    description = await history(client, owner, changed="description")
    any_change = await history(client, owner, changed="any")

    assert olx_ids(price) == [601]
    assert olx_ids(description) == [602]
    # Найновіші згори: опис правили пізніше, ніж падала ціна.
    assert olx_ids(any_change) == [602, 601]
    assert any_change["total"] == 2


async def test_filter_by_type_is_not_filter_by_change(
    client: AsyncClient, db_session: AsyncSession, owner: Actor, mixed: dict[str, Any]
) -> None:
    """🔴 `type=price_drop` і `changed=price` відбирають **різні** рядки.

    У фікстурі є оголошення, яке подешевшало після сповіщення (601), — але
    сповіщали про нього як про нове. Додаємо подію про падіння на іншому
    оголошенні: перший запит має знайти те, про що ми написали, другий — те,
    що ми лише помітили.
    """
    phones = await db_session.get(Filter, mixed["phones"])
    assert phones is not None
    dropped = await make_listing(db_session, 604, price=Decimal("27800.00"))
    await make_notification(
        db_session,
        owner.user,
        phones,
        dropped,
        created_at=NOW + timedelta(minutes=4),
        type=NotificationType.PRICE_DROP,
        event_key="29500.00→27800.00 UAH",
    )

    announced = await history(client, owner, type="price_drop")
    noticed = await history(client, owner, changed="price")

    assert olx_ids(announced) == [604]
    assert announced["total"] == 1
    assert olx_ids(noticed) == [601]
    # Решта історії — «знайдено нове», і подія про падіння в неї не потрапляє.
    assert olx_ids(await history(client, owner, type="new_listing")) == [603, 602, 601, 600]


async def test_filter_by_delivery_status(
    client: AsyncClient, owner: Actor, mixed: dict[str, Any]
) -> None:
    failed = await history(client, owner, delivery_status="failed")
    sent = await history(client, owner, delivery_status="sent")

    assert olx_ids(failed) == [603, 602]
    assert olx_ids(sent) == [600]


# ───────────────────────── вкладки по типу оголошення ─────────────────────────
#
# 🔴 Тут пиниться головне: **`category_id` авто-оголошення — це марка, а не
# «Легкові автомобілі»**. У живій базі з 37 037 авто-оголошень жодне не лежало
# під самим 108 — усі під марками (973 — BMW, 1037 — Kia). Реалізація, що
# порівнює `category_id` з коренем гілки, віддала б порожню вкладку «Авто» на
# повній базі, і тест без марки в даних був би зелений і при ній.


@pytest.fixture
async def by_type(client: AsyncClient, db_session: AsyncSession, owner: Actor) -> None:
    """Авто під **маркою**, квартира під продажем, оренда квартири і «решта»."""
    catalogue = await make_filter(db_session, owner.user, name="усе підряд")

    # BMW (973) — не 108. Саме цей рядок і ламає наївну реалізацію.
    bmw = await make_listing(db_session, 700, category_id=973, title="BMW 320d")
    await make_notification(db_session, owner.user, catalogue, bmw, created_at=NOW)

    # Kia (1037) — друга марка, щоб «авто» не виглядало збігом з однією.
    kia = await make_listing(db_session, 701, category_id=1037, title="Kia Ceed")
    await make_notification(
        db_session, owner.user, catalogue, kia, created_at=NOW + timedelta(minutes=1)
    )

    # Продаж квартир (1758) — те, що вживає e2e-фікстура.
    flat = await make_listing(db_session, 702, category_id=1758, title="2к квартира")
    await make_notification(
        db_session, owner.user, catalogue, flat, created_at=NOW + timedelta(minutes=2)
    )

    # Довгострокова оренда квартир (1760): інша підгілка того самого 1757, і
    # вкладка «Квартири» мусить брати обидві — інакше половина квартир зникає.
    rented = await make_listing(db_session, 703, category_id=1760, title="Оренда 1к")
    await make_notification(
        db_session, owner.user, catalogue, rented, created_at=NOW + timedelta(minutes=3)
    )

    # Монітори (83, гілка «Електроніка») — ні авто, ні квартира. Категорія
    # навмисно справжня зі снімка: неіснуючий id потрапив би в «Інше» й тоді,
    # коли гілки рахуються неправильно, і тест був би зелений задарма.
    laptop = await make_listing(db_session, 704, category_id=83, title="Монітор Dell")
    await make_notification(
        db_session, owner.user, catalogue, laptop, created_at=NOW + timedelta(minutes=4)
    )

    # Без категорії взагалі — має потрапити в «Інше», а не зникнути з усіх вкладок.
    nowhere = await make_listing(db_session, 705, category_id=None, title="Без категорії")
    await make_notification(
        db_session, owner.user, catalogue, nowhere, created_at=NOW + timedelta(minutes=5)
    )


async def test_car_tab_takes_listings_filed_under_a_brand(
    client: AsyncClient, owner: Actor, by_type: None
) -> None:
    """🔴 Серце задачі: авто лежать під марками, і вкладка мусить їх зібрати.

    `WHERE category_id = 108` віддав би тут порожньо, бо 108 у колонці немає
    ні в кого — є 973 і 1037.
    """
    page = await history(client, owner, listing_type="car")

    assert olx_ids(page) == [701, 700]
    assert page["total"] == 2


async def test_apartment_tab_covers_both_sale_and_rent(
    client: AsyncClient, owner: Actor, by_type: None
) -> None:
    """1757 цілком, а не лише 1758: оренда квартири — теж квартира."""
    page = await history(client, owner, listing_type="apartment")

    assert olx_ids(page) == [703, 702]
    assert page["total"] == 2


async def test_other_tab_keeps_listings_without_a_category(
    client: AsyncClient, owner: Actor, by_type: None
) -> None:
    """`NOT IN` на `NULL` дає `NULL` — без явного `IS NULL` рядок 705 зник би.

    А зник би він з **усіх** вкладок одразу, тобто історія мовчки губила б
    оголошення, яких у жодному зрізі не видно.
    """
    page = await history(client, owner, listing_type="other")

    assert olx_ids(page) == [705, 704]
    assert page["total"] == 2


async def test_type_tabs_partition_the_history(
    client: AsyncClient, owner: Actor, by_type: None
) -> None:
    """Три вкладки не перетинаються й разом дають рівно «Усі».

    Саме це робить їх вкладками, а не трьома незалежними фільтрами: сума
    їхніх `total` мусить збігатися з повною історією, інакше десь є рядок,
    якого не видно ніде.
    """
    everything = await history(client, owner)
    pages = {
        kind: await history(client, owner, listing_type=kind)
        for kind in ("car", "apartment", "other")
    }

    assert sum(page["total"] for page in pages.values()) == everything["total"]
    seen = [olx_id for page in pages.values() for olx_id in olx_ids(page)]
    assert sorted(seen) == sorted(olx_ids(everything))


async def test_listing_type_combines_with_event_filters(
    client: AsyncClient, db_session: AsyncSession, owner: Actor, by_type: None
) -> None:
    """Вісь товару й вісь події перемножуються, а не заміщають одна одну.

    «Авто, у яких упала ціна» — законний запит, і саме на ньому видно, що
    `listing_type` не склеїли з чипсами подій в один параметр.
    """
    catalogue = await make_filter(db_session, owner.user, name="ще один")
    dropped = await make_listing(db_session, 706, category_id=973, title="BMW X5")
    await make_notification(
        db_session,
        owner.user,
        catalogue,
        dropped,
        created_at=NOW + timedelta(minutes=6),
        type=NotificationType.PRICE_DROP,
        event_key="706:price_drop",
    )

    page = await history(client, owner, listing_type="car", type="price_drop")

    assert olx_ids(page) == [706]
    assert page["total"] == 1


async def test_unknown_listing_type_is_rejected(
    client: AsyncClient, owner: Actor, by_type: None
) -> None:
    """Значення поза переліком — 422, а веб такого й не надішле: він звіряє сам."""
    response = await client.get(
        "/notifications", params={"listing_type": "; drop table"}, headers=owner.headers
    )

    assert response.status_code == 422


async def test_filters_combine(client: AsyncClient, owner: Actor, mixed: dict[str, Any]) -> None:
    """Фільтри звужують один одного, а не заміщають."""
    page = await history(client, owner, filter_id=mixed["phones"], delivery_status="failed")

    assert olx_ids(page) == [602]


async def test_failure_reason_separates_missing_channel_from_real_error(
    client: AsyncClient, owner: Actor, mixed: dict[str, Any]
) -> None:
    """«Telegram не підключений» — це підказка, а не збій, і UI має їх розрізняти."""
    page = await history(client, owner, delivery_status="failed")
    by_olx_id = {item["listing"]["olx_id"]: item for item in page["items"]}

    assert by_olx_id[602]["failure"] == "no_channel"
    assert by_olx_id[603]["failure"] == "send_failed"


# ───────────────── фільтри в згрупованому списку ─────────────────
#
# 🔴 Тут пиниться ухвалене значення фільтрів за подією в групованому списку:
#
#     фільтр відбирає оголошення, у якого є **хоч одна** підхожа подія,
#     і показує в ньому останню **з підхожих** — не останню взагалі.
#
# Мовчазна альтернатива («оголошення, чия остання подія така») теж читається як
# розумна, тому кожен із трьох подієвих фільтрів має свій тест саме на
# оголошенні, де ці два трактування розходяться: підхожа подія є, але вона не
# остання. Без такого оголошення в даних тест зелений у обох реалізаціях і
# не пинить нічого.


@pytest.fixture
async def layered(client: AsyncClient, db_session: AsyncSession, owner: Actor) -> Listing:
    """Одне оголошення, три події, і остання — не та, що шукатимуть фільтри.

    Порядок подій: спершу падіння ціни (доставлене), потім «нове оголошення»
    (провалене), і останнім — знову «нове оголошення», доставлене. Тобто:

    * `type=price_drop` має знайти це оголошення, хоч остання подія інша;
    * `delivery_status=failed` — теж, хоч остання доставка вдала;
    * у кожному випадку в рядку має стояти **та** подія, яку шукали.
    """
    instance = await make_filter(db_session, owner.user, name="шари")
    listing = await make_listing(db_session, 720)
    await make_notification(
        db_session,
        owner.user,
        instance,
        listing,
        created_at=NOW,
        type=NotificationType.PRICE_DROP,
        event_key="29500.00→27800.00 UAH",
        delivery_status=DeliveryStatus.SENT,
        sent_at=NOW,
    )
    await make_notification(
        db_session,
        owner.user,
        instance,
        listing,
        created_at=NOW + timedelta(minutes=1),
        type=NotificationType.LISTING_REMOVED,
        event_key="removed",
        delivery_status=DeliveryStatus.FAILED,
    )
    await make_notification(
        db_session,
        owner.user,
        instance,
        listing,
        created_at=NOW + timedelta(minutes=2),
        type=NotificationType.LISTING_RESTORED,
        event_key="restored",
        delivery_status=DeliveryStatus.SENT,
        sent_at=NOW + timedelta(minutes=2),
    )
    return listing


async def test_unfiltered_row_shows_the_latest_event(
    client: AsyncClient, owner: Actor, layered: Listing
) -> None:
    """Без фільтрів — остання подія оголошення і повний лічильник."""
    (row,) = (await history(client, owner))["items"]

    assert row["type"] == "listing_restored"
    assert row["events_total"] == 3


async def test_type_filter_keeps_the_listing_and_shows_that_event(
    client: AsyncClient, owner: Actor, layered: Listing
) -> None:
    """`type` відбирає оголошення з такою подією — і показує саме її."""
    page = await history(client, owner, type="price_drop")

    (row,) = page["items"]
    assert page["total"] == 1
    assert row["type"] == "price_drop", "показана подія, яку шукали, а не остання взагалі"
    assert row["events_total"] == 1, "лічильник рахує лише підхожі події"
    assert row["price_drop"]["was"] == "29500.00"


async def test_delivery_status_filter_keeps_the_listing_and_shows_that_event(
    client: AsyncClient, owner: Actor, layered: Listing
) -> None:
    """`delivery_status` — так само: остання **провалена**, хоч потім усе доїхало."""
    page = await history(client, owner, delivery_status="failed")

    (row,) = page["items"]
    assert page["total"] == 1
    assert row["type"] == "listing_removed"
    assert row["delivery_status"] == "failed"
    assert row["events_total"] == 1


async def test_changed_filter_keeps_the_listing_and_shows_that_event(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """`changed` теж відбирає по події, а не по останньому рядку оголошення.

    Ознака «ціна змінилася» рахується **на подію**: вона порівнює ціну зараз зі
    зліпком не пізніше саме цієї події. Тому в одного оголошення частина подій
    підходить під `changed=price`, а частина ні — і фільтр має лишити
    оголошення, показавши останню з підхожих.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 721, price=Decimal("20000.00"))
    # Зліпок до першої події — з іншою ціною: для неї «ціна змінилася».
    await make_snapshot(
        db_session, listing, captured_at=NOW - timedelta(hours=1), price=Decimal("25000.00")
    )
    early = await make_notification(db_session, owner.user, instance, listing, created_at=NOW)
    # Зліпок з уже поточною ціною — для наступної події зміни немає.
    await make_snapshot(db_session, listing, captured_at=NOW + timedelta(minutes=1))
    late = await make_notification(
        db_session,
        owner.user,
        instance,
        listing,
        created_at=NOW + timedelta(minutes=2),
        type=NotificationType.PRICE_DROP,
        event_key="20000.00→20000.00 UAH",
    )

    unfiltered = await history(client, owner)
    page = await history(client, owner, changed="price")

    assert unfiltered["items"][0]["id"] == late.id, "без фільтра — остання подія"
    (row,) = page["items"]
    assert page["total"] == 1
    assert row["id"] == early.id, "показана підхожа подія, хоч вона не остання"
    assert row["price_changed"] is True
    assert row["events_total"] == 1


async def test_filter_id_groups_within_one_filter(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """`filter_id` звужує до подій одного фільтра — і групує вже їх.

    Одне оголошення може знайти два фільтри; тоді без `filter_id` це один рядок
    із подіями обох, а з `filter_id` — той самий рядок, але з подіями лише
    свого фільтра.
    """
    phones = await make_filter(db_session, owner.user, name="телефони")
    cheap = await make_filter(db_session, owner.user, name="дешеве")
    listing = await make_listing(db_session, 722)
    await make_notification(db_session, owner.user, phones, listing, created_at=NOW)
    theirs = await make_notification(
        db_session, owner.user, cheap, listing, created_at=NOW + timedelta(minutes=1)
    )

    both = await history(client, owner)
    only_phones = await history(client, owner, filter_id=phones.id)

    assert both["total"] == 1
    assert both["items"][0]["events_total"] == 2
    assert both["items"][0]["id"] == theirs.id

    (row,) = only_phones["items"]
    assert only_phones["total"] == 1
    assert row["events_total"] == 1
    assert row["source"]["name"] == "телефони"


async def test_listing_status_filter_drops_the_whole_listing(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """`listing_status` — фільтр про саме оголошення, тож відсікає його цілком.

    На відміну від подієвих фільтрів, тут нема чого «показати останню
    підхожу»: статус у оголошення один, і або воно в вибірці з усіма своїми
    подіями, або його немає взагалі.
    """
    instance = await make_filter(db_session, owner.user)
    alive = await make_listing(db_session, 723)
    gone = await make_listing(
        db_session, 724, status=ListingStatus.REMOVED, removed_at=NOW + timedelta(hours=1)
    )
    for index in range(2):
        await make_notification(
            db_session,
            owner.user,
            instance,
            gone,
            created_at=NOW + timedelta(minutes=index),
            type=NotificationType.PRICE_DROP,
            event_key=f"25000.00→{24000 - index}.00 UAH",
        )
    await make_notification(db_session, owner.user, instance, alive, created_at=NOW)

    removed = await history(client, owner, listing_status="removed")

    assert removed["total"] == 1
    assert olx_ids(removed) == [724]
    assert removed["items"][0]["events_total"] == 2, "події оголошення лишаються всі"


# ────────────────────── архівне оголошення в історії ──────────────────────
#
# `ListingStatus.ARCHIVED` додала хвиля 1, але API про нього не знало. Історія —
# перше місце, де людина його побачить, тож він має і віддаватися в рядку, і
# прийматися фільтром.


async def test_archived_listing_is_visible_in_the_history(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Архівне оголошення не зникає з історії — воно просто інакше позначене."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(
        db_session,
        730,
        status=ListingStatus.ARCHIVED,
        removed_at=NOW - timedelta(days=20),
        seller_name=None,
    )
    await make_notification(db_session, owner.user, instance, listing)

    (row,) = (await history(client, owner))["items"]

    assert row["listing"]["status"] == "archived"


async def test_filter_by_archived_status(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """🔴 `listing_status=archived` приймається і відбирає саме архівні.

    Окремо від `removed`: архів — це не «глибше знято», а межа персональних
    даних, і зсипати їх в одну купу означало б приховати від людини те, що
    з рядка вже вичищене ім'я продавця.
    """
    instance = await make_filter(db_session, owner.user)
    archived = await make_listing(
        db_session, 731, status=ListingStatus.ARCHIVED, removed_at=NOW - timedelta(days=20)
    )
    removed = await make_listing(
        db_session, 732, status=ListingStatus.REMOVED, removed_at=NOW - timedelta(days=1)
    )
    await make_notification(db_session, owner.user, instance, archived, created_at=NOW)
    await make_notification(
        db_session, owner.user, instance, removed, created_at=NOW + timedelta(minutes=1)
    )

    page = await history(client, owner, listing_status="archived")

    assert page["total"] == 1
    assert olx_ids(page) == [731]
    assert olx_ids(await history(client, owner, listing_status="removed")) == [732]


# ────────────────────────── друге джерело: стеження ──────────────────────────


async def test_notification_from_a_watch_is_in_the_history(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Подія стеження видима в історії — і в рядках, і в лічильнику.

    Це найтихіша з трьох поломок припущення «фільтр є завжди»: `join` на
    `filters` не падав з помилкою, він **мовчки** викидав такі події зі
    сторінки, і зникнення сповіщень виглядало б як «нам просто не писали».
    """
    listing = await make_listing(db_session, 700, title="iPhone 15 Pro 256GB")
    watch = await make_watch(db_session, owner.user, listing)
    await make_watch_notification(db_session, owner.user, watch, listing)

    page = await history(client, owner)

    assert page["total"] == 1
    [item] = page["items"]
    assert item["source"] == {
        "kind": "watch",
        "id": watch.id,
        "name": "iPhone 15 Pro 256GB",
    }
    assert item["type"] == "price_change"
    assert item["listing"]["olx_id"] == 700


async def test_both_sources_share_one_page(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Фільтр і стеження в одній історії — і кожен зі своїм джерелом."""
    instance = await make_filter(db_session, owner.user, name="телефони")
    watched = await make_listing(db_session, 701)
    found = await make_listing(db_session, 702)
    watch = await make_watch(db_session, owner.user, watched)
    await make_watch_notification(
        db_session, owner.user, watch, watched, created_at=NOW + timedelta(minutes=1)
    )
    await make_notification(db_session, owner.user, instance, found, created_at=NOW)

    page = await history(client, owner)

    assert page["total"] == 2
    assert [item["source"]["kind"] for item in page["items"]] == ["watch", "filter"]


async def test_watch_events_do_not_leak_into_a_filter_page(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """`filter_id` працює рівно як досі: чуже джерело в його вибірку не потрапляє."""
    instance = await make_filter(db_session, owner.user, name="телефони")
    listing = await make_listing(db_session, 703)
    watch = await make_watch(db_session, owner.user, listing)
    await make_watch_notification(db_session, owner.user, watch, listing)
    await make_notification(db_session, owner.user, instance, listing)

    page = await history(client, owner, filter_id=instance.id)

    assert page["total"] == 1
    assert [item["source"]["kind"] for item in page["items"]] == ["filter"]


async def test_watch_of_another_user_is_invisible(
    client: AsyncClient, db_session: AsyncSession, owner: Actor, stranger: Actor
) -> None:
    """Ізоляція за `user_id` не залежить від джерела події."""
    listing = await make_listing(db_session, 704)
    theirs = await make_watch(db_session, stranger.user, listing)
    await make_watch_notification(db_session, stranger.user, theirs, listing)

    page = await history(client, owner)

    assert page["total"] == 0
    assert page["items"] == []


async def test_long_watched_title_is_not_cut_in_the_history(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Обрізає назву канал, а не історія: у картці є місце й `title-attribute`.

    Ліміт `SOURCE_NAME_LIMIT` існує заради підпису до фото в Telegram (там
    кожен символ рахується), і застосовувати його ще й до JSON означало б
    віддавати клієнту вже зіпсовані дані, які він не зможе розгорнути назад.
    """
    title = "Продам " + "дуже довгий заголовок " * 20
    listing = await make_listing(db_session, 705, title=title)
    watch = await make_watch(db_session, owner.user, listing)
    await make_watch_notification(db_session, owner.user, watch, listing)

    [item] = (await history(client, owner))["items"]

    assert item["source"]["name"] == title
    assert "…" not in item["source"]["name"]


# ───────────────────────────── пагінація ─────────────────────────────


async def test_pagination_walks_the_whole_history(
    client: AsyncClient, owner: Actor, mixed: dict[str, Any]
) -> None:
    first = await history(client, owner, limit=2, offset=0)
    second = await history(client, owner, limit=2, offset=2)

    assert first["total"] == second["total"] == 4
    assert first["has_more"] is True
    assert second["has_more"] is False
    assert olx_ids(first) == [603, 602]
    assert olx_ids(second) == [601, 600]


async def test_pagination_beyond_the_end_is_empty(
    client: AsyncClient, owner: Actor, mixed: dict[str, Any]
) -> None:
    page = await history(client, owner, limit=2, offset=10)

    assert page["items"] == []
    assert page["total"] == 4
    assert page["has_more"] is False


async def test_total_counts_the_filtered_set(
    client: AsyncClient, owner: Actor, mixed: dict[str, Any]
) -> None:
    """Лічильник рахує те саме, що й сторінка, — інакше «1 з 4» брехало б."""
    page = await history(client, owner, changed="any", limit=1)

    assert page["total"] == 2
    assert page["has_more"] is True


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}])
async def test_pagination_limits_are_validated(
    client: AsyncClient, owner: Actor, params: dict[str, int]
) -> None:
    response = await client.get("/notifications", params=params, headers=owner.headers)
    assert response.status_code == 422


async def test_empty_history_is_a_valid_page(client: AsyncClient, owner: Actor) -> None:
    page = await history(client, owner)

    assert page == {"items": [], "total": 0, "limit": 20, "offset": 0, "has_more": False}


async def test_pagination_counts_listings_not_events(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """🔴 `limit` і `total` рахують оголошення, скільки б подій за кожним не було.

    Два оголошення з **різною** кількістю подій — рівно та вибірка, на якій
    лічильник по сповіщеннях (`total == 4`) відрізняється від лічильника по
    оголошеннях (`total == 2`). З однаковою кількістю подій помилка ще ділилася
    б націло й могла проскочити.
    """
    instance = await make_filter(db_session, owner.user)
    noisy = await make_listing(db_session, 700)
    quiet = await make_listing(db_session, 701)

    # Три події про одне оголошення…
    for index in range(3):
        await make_notification(
            db_session,
            owner.user,
            instance,
            noisy,
            created_at=NOW + timedelta(minutes=index),
            type=NotificationType.PRICE_DROP,
            event_key=f"25000.00→{24000 - index}.00 UAH",
        )
    # …і одна про друге, найсвіжіша з усіх.
    await make_notification(
        db_session, owner.user, instance, quiet, created_at=NOW + timedelta(hours=1)
    )

    first = await history(client, owner, limit=1, offset=0)
    second = await history(client, owner, limit=1, offset=1)

    assert first["total"] == second["total"] == 2, "лічильник — по оголошеннях, не по подіях"
    assert olx_ids(first) == [701]
    assert first["items"][0]["events_total"] == 1
    assert first["has_more"] is True
    assert olx_ids(second) == [700]
    assert second["items"][0]["events_total"] == 3
    assert second["has_more"] is False


# ─────────────────── повна історія одного оголошення ───────────────────


async def test_listing_history_returns_every_event(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Усі події за оголошенням, найновіші згори — і жодної чужої."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 710)
    other = await make_listing(db_session, 711)

    await make_notification(db_session, owner.user, instance, listing, created_at=NOW)
    for index in range(2):
        await make_notification(
            db_session,
            owner.user,
            instance,
            listing,
            created_at=NOW + timedelta(minutes=index + 1),
            type=NotificationType.PRICE_DROP,
            event_key=f"25000.00→{24000 - index}.00 UAH",
        )
    # Подія про сусіднє оголошення в цю історію потрапити не має.
    await make_notification(
        db_session, owner.user, instance, other, created_at=NOW + timedelta(hours=1)
    )

    page = await listing_history(client, owner, listing)

    assert page["total"] == 3
    assert [item["type"] for item in page["items"]] == [
        "price_drop",
        "price_drop",
        "new_listing",
    ]
    assert {item["listing"]["olx_id"] for item in page["items"]} == {710}


async def test_listing_history_matches_the_count_in_the_list(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """`events_total` зі списку — це рівно `total` повної історії цього оголошення.

    Два числа про одне й те саме мають збігатися, інакше картка обіцяла б «ще
    два», а за кліком їх би не було.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 712)
    for index in range(4):
        await make_notification(
            db_session,
            owner.user,
            instance,
            listing,
            created_at=NOW + timedelta(minutes=index),
            type=NotificationType.PRICE_DROP,
            event_key=f"25000.00→{24000 - index}.00 UAH",
        )

    (row,) = (await history(client, owner))["items"]
    full = await listing_history(client, owner, listing)

    assert row["events_total"] == full["total"] == 4
    assert row["id"] == full["items"][0]["id"], "у списку — саме перший рядок історії"


async def test_listing_history_is_paginated(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    instance = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 713)
    for index in range(3):
        await make_notification(
            db_session,
            owner.user,
            instance,
            listing,
            created_at=NOW + timedelta(minutes=index),
            type=NotificationType.PRICE_DROP,
            event_key=f"25000.00→{24000 - index}.00 UAH",
        )

    first = await listing_history(client, owner, listing, limit=2, offset=0)
    second = await listing_history(client, owner, listing, limit=2, offset=2)

    assert first["total"] == second["total"] == 3
    assert first["has_more"] is True
    assert second["has_more"] is False
    assert len(first["items"]) == 2
    assert len(second["items"]) == 1


async def test_listing_history_of_another_user_is_not_found(
    client: AsyncClient, db_session: AsyncSession, owner: Actor, stranger: Actor
) -> None:
    """🔴 Чуже оголошення — 404, а не порожня сторінка.

    Порожня сторінка читалася б як «подій ще немає», а різниця між «немає» і
    «не твоє» — це рівно те, чого стороннім знати не варто.
    """
    theirs = await make_filter(db_session, stranger.user)
    listing = await make_listing(db_session, 714)
    await make_notification(db_session, stranger.user, theirs, listing)

    response = await client.get(f"/notifications/listings/{listing.id}", headers=owner.headers)

    assert response.status_code == 404
    assert error_code(response) == "notification_listing_not_found"


async def test_listing_history_of_unknown_listing_is_not_found(
    client: AsyncClient, owner: Actor
) -> None:
    """Неіснуюче оголошення — той самий 404, що й чуже: розрізнити їх не можна."""
    response = await client.get("/notifications/listings/999999", headers=owner.headers)

    assert response.status_code == 404
    assert error_code(response) == "notification_listing_not_found"


async def test_listing_history_without_events_is_not_found(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Оголошення є в базі, але людина його не бачила — 404.

    ⚠️ «Не бачила» тут означає саме невидимість: ні збігу фільтра, ні
    стеження. Оголошення, яке людина бачить, але подій про нього ще не було, —
    це вже 200 (тест нижче).
    """
    listing = await make_listing(db_session, 715)

    response = await client.get(f"/notifications/listings/{listing.id}", headers=owner.headers)

    assert response.status_code == 404


async def test_listing_history_of_matched_listing_without_events_is_ok(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """🔴 Оголошення, яке знайшов фільтр, відкривається **до** першої події.

    Це той самий стан, у якому живе кожне щойно знайдене авто: перший прохід
    воркера пише збіги мовчки (`app/services/polling.py`), тож подій нуль. Доки
    гейт стояв на `COUNT(*)` по `notifications`, сторінка на такі оголошення
    віддавала 404 — а сусідній `/listings/{id}/vehicle-report` на те саме
    оголошення віддавав повний звіт МВС із вердиктом розшуку. Тобто звіт про
    авто був недосяжний рівно для тих оголошень, заради яких його заводили.
    """
    own = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 716)
    db_session.add(FilterMatch(filter_id=own.id, listing_id=listing.id, matched_at=NOW))
    await db_session.commit()

    page = await listing_history(client, owner, listing)

    assert page["total"] == 0
    assert page["items"] == []
    # Заголовок сторінки береться саме звідси, коли подій ще немає.
    assert page["listing"]["id"] == listing.id
    assert page["listing"]["title"] == listing.title


async def test_listing_history_of_watched_listing_without_events_is_ok(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Другий шлях видимості — стеження — пускає на сторінку так само.

    Обидва шляхи дає спільна `listing_is_visible()`, і саме тому їх тут два
    тести, а не один: розійтися вони можуть лише разом із нею.
    """
    listing = await make_listing(db_session, 717)
    await make_watch(db_session, owner.user, listing)

    page = await listing_history(client, owner, listing)

    assert page["total"] == 0
    assert page["listing"]["id"] == listing.id


async def test_listing_history_carries_the_listing_alongside_events(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Коли події є, `listing` — те саме оголошення, що й у найновішій події.

    Другого запиту заради цього не робимо, і поле не має розходитися з рядком.
    """
    own = await make_filter(db_session, owner.user)
    listing = await make_listing(db_session, 718)
    await make_notification(db_session, owner.user, own, listing)

    page = await listing_history(client, owner, listing)

    assert page["total"] == 1
    assert page["listing"] == page["items"][0]["listing"]


async def test_listing_history_requires_authentication(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    listing = await make_listing(db_session, 716)

    response = await client.get(f"/notifications/listings/{listing.id}")

    assert response.status_code == 401


# ─────────────────────── події стеження в історії ───────────────────────
#
# Чотири нові типи мають бути видимі й придатні для фільтрації. Без цього
# історія або мовчить про них, або показує їх як щось інше.


async def test_price_change_row_carries_both_prices_from_the_event(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Ціни — з події, а не з оголошення: воно могло змінитися ще раз у черзі."""
    listing = await make_listing(db_session, 240, price=Decimal("26000.00"))
    watch = await make_watch(db_session, owner.user, listing)
    await make_watch_notification(
        db_session,
        owner.user,
        watch,
        listing,
        type=NotificationType.PRICE_CHANGE,
        event_key="29500.00→27800.00 UAH",
    )

    [item] = (await history(client, owner))["items"]

    assert item["type"] == "price_change"
    assert item["price_drop"]["was"] == "29500.00"
    assert item["price_drop"]["now"] == "27800.00"
    assert item["price_drop"]["amount"] == "1700.00"


async def test_price_rise_is_visible_as_a_rise_not_a_drop(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Подорожчання теж подія: «було» менше за «стало», і це видно клієнту."""
    listing = await make_listing(db_session, 241, price=Decimal("29500.00"))
    watch = await make_watch(db_session, owner.user, listing)
    await make_watch_notification(
        db_session,
        owner.user,
        watch,
        listing,
        type=NotificationType.PRICE_CHANGE,
        event_key="27800.00→29500.00 UAH",
    )

    [item] = (await history(client, owner))["items"]

    drop = item["price_drop"]
    assert Decimal(drop["now"]) > Decimal(drop["was"])
    assert drop["amount"] == "1700.00"


async def test_currency_change_row_keeps_both_currencies_without_a_difference(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """500 USD → 500 UAH: різниці немає, бо порівнювати нема чого."""
    listing = await make_listing(db_session, 242, price=Decimal("500.00"))
    watch = await make_watch(db_session, owner.user, listing)
    await make_watch_notification(
        db_session,
        owner.user,
        watch,
        listing,
        type=NotificationType.PRICE_CHANGE,
        event_key="500.00 USD→500.00 UAH",
    )

    [item] = (await history(client, owner))["items"]

    drop = item["price_drop"]
    assert (drop["was_currency"], drop["currency"]) == ("USD", "UAH")
    assert drop["amount"] is None
    assert drop["percent"] is None


async def test_events_without_prices_carry_no_price_block(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """«Знято», «повернулося» й «опис змінено» цінового блоку не мають."""
    listing = await make_listing(db_session, 243)
    watch = await make_watch(db_session, owner.user, listing)
    for index, event_type in enumerate(
        (
            NotificationType.CONTENT_CHANGE,
            NotificationType.LISTING_REMOVED,
            NotificationType.LISTING_RESTORED,
        )
    ):
        await make_watch_notification(
            db_session,
            owner.user,
            watch,
            listing,
            type=event_type,
            event_key=f"key-{index}",
        )

    # Усі три події про одне оголошення, тож дивимося на них у повній історії:
    # у списку це один рядок.
    items = (await listing_history(client, owner, listing))["items"]

    assert {item["type"] for item in items} == {
        "content_change",
        "listing_removed",
        "listing_restored",
    }
    assert all(item["price_drop"] is None for item in items)


async def test_only_the_removal_event_carries_the_grace_period(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Відстрочку обіцяє рівно одна подія — і тільки в неї їде її тривалість.

    Рядок історії про зняття каже «перевірятимемо ще стільки-то», і число туди
    має приходити з відповіді, а не з копії константи на клієнті: копія
    розсинхронізується мовчки. Решті подій відстрочці нема чого означати —
    там `null`, а не «те саме число про всяк випадок».

    Звіряємося з `REMOVED_GRACE_PERIOD`, а не з числом у тексті: зміна
    відстрочки не має вимагати правки тесту — саме тому тут її і немає.
    """
    listing = await make_listing(db_session, 245)
    watch = await make_watch(db_session, owner.user, listing)
    for index, event_type in enumerate(
        (
            NotificationType.PRICE_CHANGE,
            NotificationType.CONTENT_CHANGE,
            NotificationType.LISTING_REMOVED,
            NotificationType.LISTING_RESTORED,
        )
    ):
        await make_watch_notification(
            db_session, owner.user, watch, listing, type=event_type, event_key=f"grace-{index}"
        )

    items = (await listing_history(client, owner, listing))["items"]
    grace = {item["type"]: item["removed_grace_period_seconds"] for item in items}

    assert grace["listing_removed"] == REMOVED_GRACE_PERIOD.total_seconds()
    assert grace["price_change"] is None
    assert grace["content_change"] is None
    # ⚠️ Найлегша помилка тут — віддати тривалість і «поверненню»: подія сусідня
    # і теж про зняття. Але відстрочка на момент повернення вже скінчилася.
    assert grace["listing_restored"] is None


async def test_unreadable_price_key_does_not_break_the_page(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Зіпсований ключ — подія без подробиць, а не 500 на всю сторінку."""
    listing = await make_listing(db_session, 244)
    watch = await make_watch(db_session, owner.user, listing)
    await make_watch_notification(
        db_session,
        owner.user,
        watch,
        listing,
        type=NotificationType.PRICE_CHANGE,
        event_key="зовсім не ключ",
    )

    [item] = (await history(client, owner))["items"]

    assert item["type"] == "price_change"
    assert item["price_drop"] is None


@pytest.mark.parametrize(
    "event_type",
    [
        NotificationType.PRICE_CHANGE,
        NotificationType.CONTENT_CHANGE,
        NotificationType.LISTING_REMOVED,
        NotificationType.LISTING_RESTORED,
    ],
)
async def test_each_watch_event_can_be_filtered_by_type(
    client: AsyncClient, db_session: AsyncSession, owner: Actor, event_type: NotificationType
) -> None:
    """Без цього за новими типами не можна відфільтрувати — тобто їх ніби й немає."""
    listing = await make_listing(db_session, 250 + list(NotificationType).index(event_type))
    watch = await make_watch(db_session, owner.user, listing)
    for index, candidate in enumerate(
        (
            NotificationType.PRICE_CHANGE,
            NotificationType.CONTENT_CHANGE,
            NotificationType.LISTING_REMOVED,
            NotificationType.LISTING_RESTORED,
        )
    ):
        await make_watch_notification(
            db_session, owner.user, watch, listing, type=candidate, event_key=f"k-{index}"
        )

    page = await history(client, owner, type=event_type.value)

    assert page["total"] == 1
    assert page["items"][0]["type"] == event_type.value
