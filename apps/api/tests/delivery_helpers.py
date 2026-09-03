"""Дані в базі для тестів доставки.

Винесені окремо, бо їх потрібно кільком наборам тестів: `test_delivery.py`
(розведення подій по каналах), `test_email_channel.py` і
`test_webpush_channel.py` (канали в тій самій черзі). Дублювати конструктори
означало б, що одного дня вони розійдуться й «однаковий» сценарій у різних
файлах перевірятиме різні дані.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ChannelType,
    DeliveryStatus,
    EmailAddress,
    Filter,
    Listing,
    ListingPhoto,
    ListingWatch,
    Notification,
    NotificationChannel,
    NotificationDelivery,
    NotificationType,
    TelegramAccount,
    User,
)
from tests.webhook_fakes import SECRET as WEBHOOK_SECRET
from tests.webhook_fakes import URL as WEBHOOK_URL
from tests.webpush_fakes import ENDPOINT as PUSH_ENDPOINT
from tests.webpush_fakes import subscription

CHAT_ID = 424242
ADDRESS = "inbox@example.com"
PHOTO_TEMPLATE = "https://ireland.apollo.olxcdn.com:443/v1/files/x-UA/image;s={width}x{height}"


async def make_user(session: AsyncSession, email: str, *, is_active: bool = True) -> User:
    user = User(email=email, password_hash="argon2id$fake", is_active=is_active)
    session.add(user)
    await session.commit()
    return user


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
        "published_at": datetime.now(UTC) - timedelta(minutes=5),
        "city_name": "Київ",
        "seller_is_business": False,
        "raw": {},
    }
    values.update(overrides)
    listing = Listing(**values)
    session.add(listing)
    await session.commit()
    return listing


async def add_photo(session: AsyncSession, listing: Listing) -> None:
    session.add(ListingPhoto(listing_id=listing.id, url=PHOTO_TEMPLATE, position=0))
    await session.commit()


async def make_channel(
    session: AsyncSession, user: User, *, chat_id: int = CHAT_ID, is_active: bool = True
) -> NotificationChannel:
    account = TelegramAccount(
        user_id=user.id, telegram_chat_id=chat_id, linked_at=datetime.now(UTC)
    )
    session.add(account)
    await session.flush()
    channel = NotificationChannel(
        user_id=user.id,
        type=ChannelType.TELEGRAM,
        config={"telegram_account_id": account.id, "chat_id": chat_id},
        is_active=is_active,
    )
    session.add(channel)
    await session.commit()
    return channel


async def make_email_channel(
    session: AsyncSession, user: User, *, address: str = ADDRESS, is_active: bool = True
) -> NotificationChannel:
    """Підтверджена адреса й канал до неї — так, як їх лишає підтвердження."""
    row = EmailAddress(
        user_id=user.id,
        email=address,
        confirmed_at=datetime.now(UTC),
        unsubscribe_token=f"unsub-{address}",
    )
    session.add(row)
    await session.flush()
    channel = NotificationChannel(
        user_id=user.id,
        type=ChannelType.EMAIL,
        config={
            "email_address_id": row.id,
            "email": address,
            "unsubscribe_token": row.unsubscribe_token,
        },
        is_active=is_active,
    )
    session.add(channel)
    await session.commit()
    return channel


async def make_webpush_channel(
    session: AsyncSession,
    user: User,
    *,
    endpoint: str = PUSH_ENDPOINT,
    is_active: bool = True,
) -> NotificationChannel:
    """Канал web-push так, як його лишає `POST /channels/webpush`.

    Прив'язаного рядка в іншій таблиці тут немає й не буде: підписка цілком
    живе в `config`, бо жодного поля поза нею в неї немає.
    """
    channel = NotificationChannel(
        user_id=user.id,
        type=ChannelType.WEBPUSH,
        config=subscription(endpoint).as_config(),
        is_active=is_active,
    )
    session.add(channel)
    await session.commit()
    return channel


async def make_webhook_channel(
    session: AsyncSession,
    user: User,
    *,
    url: str = WEBHOOK_URL,
    secret: str = WEBHOOK_SECRET,
    is_active: bool = True,
) -> NotificationChannel:
    """Канал-вебхук так, як його лишає `POST /channels/webhook`.

    Секрет тут фіксований, а не згенерований: тест, який перевіряє підпис, має
    рахувати очікуване значення з того самого рядка, а не діставати його з
    того ж коду, що й підписує.
    """
    channel = NotificationChannel(
        user_id=user.id,
        type=ChannelType.WEBHOOK,
        config={"url": url, "secret": secret},
        is_active=is_active,
    )
    session.add(channel)
    await session.commit()
    return channel


async def make_watch(session: AsyncSession, user: User, listing: Listing) -> ListingWatch:
    """Стеження за оголошенням — рядком у базі, без сервісу.

    Сервісу стеження ще немає (він — наступна хвиля), а джерело події вже є, і
    доставка з історією мають уміти його показати. Рядок тут рівно такий, яким
    його лишить майбутній ендпоінт: `listing_id` відомий, решта — типові
    значення схеми.
    """
    watch = ListingWatch(user_id=user.id, listing_id=listing.id)
    session.add(watch)
    await session.commit()
    return watch


async def make_notification(
    session: AsyncSession, user: User, instance: Filter, listing: Listing, **overrides: Any
) -> Notification:
    values: dict[str, Any] = {
        "user_id": user.id,
        "filter_id": instance.id,
        "listing_id": listing.id,
    }
    values.update(overrides)
    notification = Notification(**values)
    session.add(notification)
    await session.commit()
    return notification


async def make_watch_notification(
    session: AsyncSession, user: User, watch: ListingWatch, listing: Listing, **overrides: Any
) -> Notification:
    """Подія зі стеження: `watch_id` замість `filter_id`.

    Окремий конструктор, а не прапорець у `make_notification`: рівно одне з
    двох джерел має бути заповнене (`CHECK (num_nonnulls(...) = 1)`), і
    підпис, у якому обидва необов'язкові, дозволяв би зібрати рядок, якого
    база не прийме.
    """
    values: dict[str, Any] = {
        "user_id": user.id,
        "watch_id": watch.id,
        "listing_id": listing.id,
        "type": NotificationType.PRICE_CHANGE,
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
    channel_type: ChannelType = ChannelType.TELEGRAM,
    status: DeliveryStatus = DeliveryStatus.SENT,
    **overrides: Any,
) -> NotificationDelivery:
    """Рядок доставки з явними мітками часу — заради різниць, які їх віднімають."""
    values: dict[str, Any] = {
        "notification_id": notification.id,
        "channel_id": None if channel is None else channel.id,
        "channel_type": channel_type,
        "status": status,
    }
    values.update(overrides)
    delivery = NotificationDelivery(**values)
    session.add(delivery)
    await session.commit()
    return delivery


async def deliveries_of(
    session: AsyncSession, notification: Notification
) -> list[NotificationDelivery]:
    """Доставки події, найстаріші згори.

    `refresh` навмисно: доставка відкочує транзакцію на кожній відкладеній
    відправці, і об'єкти тесту після цього треба перечитати — інакше перше ж
    звернення до `notification.id` полізе в базу поза async-контекстом.
    """
    await session.refresh(notification)
    return list(
        await session.scalars(
            select(NotificationDelivery)
            .where(NotificationDelivery.notification_id == notification.id)
            .order_by(NotificationDelivery.id)
        )
    )
