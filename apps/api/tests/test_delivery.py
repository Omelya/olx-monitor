"""Розведення подій по каналах: `pending` → `sent` / `failed`.

БД справжня, канали підставні. Перевіряється не «чи викликався метод», а те,
що після проходу лишається в базі: подія, її доставки, статуси, `sent_at`,
текст помилки і стан каналу. Саме ці рядки визначають, чи прийде оголошення
вдруге.

Головне після розділення подій і доставок: **одна подія — кілька доставок**.
Тому в кожному сценарії перевіряються обидва рівні — і підсумок події, і
рядок по кожному каналу окремо.

Найважливіші сценарії — не успішні: користувач заблокував бота, канал
попросив зачекати, один із двох каналів упав, мережа впала посеред пачки,
задача виконалася двічі.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import (
    ChannelRegistry,
    ChannelRejectedError,
    ChannelSender,
    ChannelSendError,
    TelegramChannelSender,
)
from app.core.config import settings
from app.models import (
    ChannelType,
    DeliveryFailure,
    DeliveryStatus,
    Filter,
    Listing,
    ListingPhoto,
    Notification,
    NotificationChannel,
    NotificationDelivery,
    NotificationType,
    TelegramAccount,
    User,
)
from app.services.delivery import NO_CHANNEL_ERROR, NotificationDispatcher
from app.telegram import (
    TelegramBlockedError,
    TelegramPermanentError,
    TelegramRateLimitError,
    TelegramSender,
    TelegramTemporaryError,
)
from tests.channel_fakes import FakeChannelSender
from tests.telegram_fakes import FakeTransport, RecordingSleeper

CHAT_ID = 424242
EMAIL = "user@example.com"
PHOTO_TEMPLATE = "https://ireland.apollo.olxcdn.com:443/v1/files/x-UA/image;s={width}x{height}"


# ───────────────────────────── дані в базі ─────────────────────────────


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
    session: AsyncSession, user: User, *, address: str = EMAIL, is_active: bool = True
) -> NotificationChannel:
    """Другий канал користувача — щоб перевіряти саме розведення."""
    channel = NotificationChannel(
        user_id=user.id,
        type=ChannelType.EMAIL,
        config={"address": address},
        is_active=is_active,
    )
    session.add(channel)
    await session.commit()
    return channel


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


async def setup_ready_user(
    session: AsyncSession, email: str, *, listings: int = 1
) -> tuple[User, list[Notification]]:
    """Користувач із підключеним Telegram і чергою подій."""
    user = await make_user(session, email)
    instance = await make_filter(session, user)
    await make_channel(session, user)
    notifications = []
    for index in range(listings):
        listing = await make_listing(session, 1000 + index)
        notifications.append(await make_notification(session, user, instance, listing))
    return user, notifications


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


def dispatcher(
    session: AsyncSession, transport: FakeTransport, *extra: ChannelSender, **kwargs: Any
) -> NotificationDispatcher:
    """Доставка з підставним транспортом і сном, який не спить."""
    sender = TelegramSender(
        transport, sleep=kwargs.pop("sleep", RecordingSleeper()), min_interval_per_chat=0, **kwargs
    )
    return NotificationDispatcher(session, ChannelRegistry([TelegramChannelSender(sender), *extra]))


# ────────────────────────────── успішний шлях ──────────────────────────────


async def test_pending_notification_becomes_sent(db_session: AsyncSession) -> None:
    _, (notification,) = await setup_ready_user(db_session, "sent@example.com")
    transport = FakeTransport()

    report = await dispatcher(db_session, transport).run()

    assert report.sent == 1
    assert report.failed == 0
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.SENT
    assert notification.sent_at is not None
    assert notification.error is None
    # Канал з'являється в доставці, а не в події: подія не знає, куди її повезли.
    (delivery,) = await deliveries_of(db_session, notification)
    assert delivery.status is DeliveryStatus.SENT
    assert delivery.channel_id is not None
    assert delivery.channel_type is ChannelType.TELEGRAM
    assert delivery.sent_at is not None
    assert delivery.error is None
    assert transport.chats == [CHAT_ID]
    assert "iPhone 15 Pro 256GB" in transport.sent[0].text
    assert "Фільтр: «iPhone 15»" in transport.sent[0].text


async def test_listing_with_photo_goes_as_a_picture(db_session: AsyncSession) -> None:
    _, (notification,) = await setup_ready_user(db_session, "photo@example.com")
    listing = await db_session.get(Listing, notification.listing_id)
    assert listing is not None
    await add_photo(db_session, listing)
    transport = FakeTransport()

    await dispatcher(db_session, transport).run()

    assert transport.sent[0].photo == (
        "https://ireland.apollo.olxcdn.com:443/v1/files/x-UA/image;s=1000x1000"
    )


async def test_empty_queue_sends_nothing(db_session: AsyncSession) -> None:
    transport = FakeTransport()

    report = await dispatcher(db_session, transport).run()

    assert report == type(report)()
    assert transport.sent == []


# ─────────────────────── подія × усі канали користувача ───────────────────────


async def test_two_active_channels_get_two_deliveries(db_session: AsyncSession) -> None:
    """Дві прив'язки — два повідомлення. Саме заради цього все й розділялося."""
    user = await make_user(db_session, "both@example.com")
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 3001)
    notification = await make_notification(db_session, user, instance, listing)
    transport = FakeTransport()
    email = FakeChannelSender()

    report = await dispatcher(db_session, transport, email).run()

    assert report.sent == 2
    assert transport.chats == [CHAT_ID]
    assert [item.destination for item in email.sent] == [EMAIL]
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.SENT
    rows = await deliveries_of(db_session, notification)
    assert [row.channel_type for row in rows] == [ChannelType.TELEGRAM, ChannelType.EMAIL]
    assert {row.status for row in rows} == {DeliveryStatus.SENT}


async def test_one_broken_channel_does_not_stop_the_other(db_session: AsyncSession) -> None:
    """Telegram упав — пошта однаково доїхала, і навпаки."""
    user = await make_user(db_session, "resilient@example.com")
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 3002)
    notification = await make_notification(db_session, user, instance, listing)
    transport = FakeTransport(always=TelegramPermanentError("chat is temporarily unavailable"))
    email = FakeChannelSender()

    report = await dispatcher(db_session, transport, email).run()

    assert report.sent == 1
    assert report.failed == 1
    assert [item.destination for item in email.sent] == [EMAIL]
    await db_session.refresh(notification)
    # Хоч кудись доїхало — подія `sent`, але подробиці зберігають обидві правди.
    assert notification.delivery_status is DeliveryStatus.SENT
    telegram_row, email_row = await deliveries_of(db_session, notification)
    assert telegram_row.status is DeliveryStatus.FAILED
    assert telegram_row.failure is DeliveryFailure.SEND_FAILED
    assert telegram_row.error is not None
    assert "chat is temporarily unavailable" in telegram_row.error
    assert email_row.status is DeliveryStatus.SENT


async def test_failure_in_every_channel_fails_the_event(db_session: AsyncSession) -> None:
    """Не доїхало нікуди — тоді й подія `failed`."""
    user = await make_user(db_session, "alldown@example.com")
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 3003)
    notification = await make_notification(db_session, user, instance, listing)
    transport = FakeTransport(always=TelegramPermanentError("400"))
    email = FakeChannelSender(ChannelType.EMAIL, always=ChannelSendError("SMTP 550"))

    report = await dispatcher(db_session, transport, email).run()

    assert report.failed == 2
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.FAILED
    assert notification.sent_at is None
    rows = await deliveries_of(db_session, notification)
    assert {row.status for row in rows} == {DeliveryStatus.FAILED}


async def test_channel_without_a_module_is_not_a_channel(db_session: AsyncSession) -> None:
    """Канал, транспорту до якого в цьому процесі немає, не рахується активним.

    Інакше подія висіла б у черзі вічно, чекаючи на модуль, якого не існує.
    """
    user = await make_user(db_session, "email-only@example.com")
    instance = await make_filter(db_session, user)
    await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 3004)
    notification = await make_notification(db_session, user, instance, listing)

    # Реєстр без email-модуля — рівно те, що зараз на проді.
    report = await dispatcher(db_session, FakeTransport()).run()

    assert report.failed == 1
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.FAILED
    (delivery,) = await deliveries_of(db_session, notification)
    assert delivery.failure is DeliveryFailure.NO_CHANNEL


# ─────────────────────────────── повтори ───────────────────────────────


async def test_second_run_does_not_resend(db_session: AsyncSession) -> None:
    """Задача виконалася двічі — користувач отримав одне повідомлення."""
    _, (notification,) = await setup_ready_user(db_session, "once@example.com")
    transport = FakeTransport()
    await dispatcher(db_session, transport).run()

    report = await dispatcher(db_session, transport).run()

    assert report.sent == 0
    assert len(transport.sent) == 1
    # Ні другої події, ні другої доставки.
    assert len(list(await db_session.scalars(select(Notification)))) == 1
    assert len(await deliveries_of(db_session, notification)) == 1


async def test_repeated_dispatch_reuses_the_same_delivery_row(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Відкладена доставка доїжджає наступним проходом тим самим рядком.

    Стеля на прохід лишає подію `pending`, тож наступний цикл забирає її
    знову — і має **дописати** результат у наявний рядок, а не створити другий.
    """
    monkeypatch.setattr(settings, "telegram_max_messages_per_chat_per_run", 1)
    _, notifications = await setup_ready_user(db_session, "again@example.com", listings=2)
    first = await dispatcher(db_session, FakeTransport()).run()
    assert first.sent == 1 and first.postponed == 1

    second = await dispatcher(db_session, FakeTransport()).run()

    assert second.sent == 1
    for notification in notifications:
        rows = await deliveries_of(db_session, notification)
        assert len(rows) == 1
        assert rows[0].status is DeliveryStatus.SENT


async def test_crash_in_the_middle_does_not_duplicate_what_already_went(
    db_session: AsyncSession,
) -> None:
    """Задача померла посеред пачки — повторний запуск дошле решту, не все.

    Саме заради цього статус фіксується після кожної відправки окремо, а не
    однією транзакцією в кінці проходу.
    """
    await setup_ready_user(db_session, "crash@example.com", listings=3)
    # Перше повідомлення пройшло, на другому процес «упав».
    transport = FakeTransport(None, RuntimeError("воркер помер"))
    with pytest.raises(RuntimeError):
        await dispatcher(db_session, transport).run()
    # Нова задача — нова сесія: незавершена транзакція відкочується.
    await db_session.rollback()

    survivor = FakeTransport()
    report = await dispatcher(db_session, survivor).run()

    assert report.sent == 2
    titles = [message.text for message in transport.sent + survivor.sent]
    assert len(titles) == 3
    assert len(set(titles)) == 3
    statuses = set(await db_session.scalars(select(Notification.delivery_status)))
    assert statuses == {DeliveryStatus.SENT}


async def test_partial_failure_leaves_the_rest_for_the_next_run(
    db_session: AsyncSession,
) -> None:
    """Впало на другому з трьох — перше лишається `sent`, третє йде далі."""
    await setup_ready_user(db_session, "partial@example.com", listings=3)
    # Перше проходить, друге падає остаточно (ретраї теж), третє проходить.
    failure = TelegramPermanentError("chat is temporarily unavailable")
    transport = FakeTransport(None, failure, None)

    report = await dispatcher(db_session, transport).run()

    assert report.sent == 2
    assert report.failed == 1
    statuses = list(
        await db_session.scalars(select(Notification.delivery_status).order_by(Notification.id))
    )
    assert statuses == [DeliveryStatus.SENT, DeliveryStatus.FAILED, DeliveryStatus.SENT]


# ─────────────────────────────── невдачі ───────────────────────────────


async def test_network_failure_marks_the_notification_failed(
    db_session: AsyncSession,
) -> None:
    """Спроби скінчилися — статус `failed` і текст помилки в рядку доставки."""
    _, (notification,) = await setup_ready_user(db_session, "network@example.com")
    transport = FakeTransport(always=TelegramTemporaryError("connection reset by peer"))
    sleeper = RecordingSleeper()

    report = await dispatcher(db_session, transport, sleep=sleeper, max_retries=2).run()

    assert report.failed == 1
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.FAILED
    (delivery,) = await deliveries_of(db_session, notification)
    assert delivery.error is not None
    assert "connection reset by peer" in delivery.error
    assert delivery.failure is DeliveryFailure.SEND_FAILED
    # Текст останньої помилки видно і в підсумку події — заради історії.
    assert notification.error == delivery.error
    # Три спроби (початкова + два повтори) і два очікування між ними.
    assert transport.attempts == 3
    assert sleeper.delays == [1.0, 2.0]


async def test_temporary_failure_is_retried_and_succeeds(db_session: AsyncSession) -> None:
    """Один збій — не привід втрачати сповіщення."""
    _, (notification,) = await setup_ready_user(db_session, "retry@example.com")
    transport = FakeTransport(TelegramTemporaryError("502 Bad Gateway"))

    report = await dispatcher(db_session, transport).run()

    assert report.sent == 1
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.SENT


async def test_user_without_channel_gets_a_clear_failure(db_session: AsyncSession) -> None:
    """Черга не має рости вічно в того, хто нічого не підключив.

    Подія при цьому лишається — зникає лише невизначеність: у базі є рядок
    доставки з машиночитною причиною, а не порожнеча.
    """
    user = await make_user(db_session, "nochannel@example.com")
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 2001)
    notification = await make_notification(db_session, user, instance, listing)
    transport = FakeTransport()

    report = await dispatcher(db_session, transport).run()

    assert report.failed == 1
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.FAILED
    assert notification.error == NO_CHANNEL_ERROR
    (delivery,) = await deliveries_of(db_session, notification)
    assert delivery.status is DeliveryStatus.FAILED
    assert delivery.failure is DeliveryFailure.NO_CHANNEL
    assert delivery.channel_id is None
    assert delivery.channel_type is None
    assert transport.sent == []


async def test_user_without_channel_is_not_retried(db_session: AsyncSession) -> None:
    """Другий прохід не додає ні другої події, ні другої доставки."""
    user = await make_user(db_session, "nochannel-twice@example.com")
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 2003)
    notification = await make_notification(db_session, user, instance, listing)
    await dispatcher(db_session, FakeTransport()).run()

    report = await dispatcher(db_session, FakeTransport()).run()

    assert report == type(report)()
    assert len(await deliveries_of(db_session, notification)) == 1


async def test_inactive_channel_is_not_a_channel(db_session: AsyncSession) -> None:
    """Вимкнений канал не рахується: доставляти в нього нікуди."""
    user = await make_user(db_session, "off@example.com")
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user, is_active=False)
    listing = await make_listing(db_session, 2004)
    notification = await make_notification(db_session, user, instance, listing)

    report = await dispatcher(db_session, FakeTransport()).run()

    assert report.failed == 1
    (delivery,) = await deliveries_of(db_session, notification)
    assert delivery.failure is DeliveryFailure.NO_CHANNEL


async def test_inactive_user_is_skipped_entirely(db_session: AsyncSession) -> None:
    """Деактивований акаунт сповіщень не отримує — але й не «згорає» в failed."""
    user = await make_user(db_session, "banned@example.com", is_active=False)
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    listing = await make_listing(db_session, 2002)
    notification = await make_notification(db_session, user, instance, listing)
    transport = FakeTransport()

    report = await dispatcher(db_session, transport).run()

    assert report.sent == 0
    assert report.failed == 0
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.PENDING
    assert await deliveries_of(db_session, notification) == []
    assert transport.sent == []


# ────────────────────────── адресат відмовився назавжди ──────────────────────────


async def test_blocked_bot_deactivates_the_channel(db_session: AsyncSession) -> None:
    """403 — це назавжди: канал вимикається, решта черги не довбиться."""
    _, notifications = await setup_ready_user(db_session, "blocked@example.com", listings=3)
    transport = FakeTransport(always=TelegramBlockedError("bot was blocked by the user"))

    report = await dispatcher(db_session, transport).run()

    assert report.deactivated == 1
    assert report.failed == 1
    # Решта черги цього користувача цього проходу навіть не пробувалася.
    assert report.postponed == 2
    assert transport.attempts == 1
    channel = (await db_session.scalars(select(NotificationChannel))).one()
    assert channel.is_active is False
    await db_session.refresh(notifications[0])
    assert notifications[0].delivery_status is DeliveryStatus.FAILED
    (delivery,) = await deliveries_of(db_session, notifications[0])
    assert delivery.error is not None
    assert "заблоковано" in delivery.error
    # Другу подію не спалили як «немає каналу»: канал у користувача був, це ми
    # його щойно вимкнули.
    await db_session.refresh(notifications[1])
    assert notifications[1].delivery_status is DeliveryStatus.PENDING
    assert await deliveries_of(db_session, notifications[1]) == []


async def test_rejected_channel_does_not_take_the_other_down(db_session: AsyncSession) -> None:
    """Telegram заблокували — пошта того самого користувача працює далі."""
    user = await make_user(db_session, "blocked-but-email@example.com")
    instance = await make_filter(db_session, user)
    telegram = await make_channel(db_session, user)
    await make_email_channel(db_session, user)
    for index in range(2):
        listing = await make_listing(db_session, 3100 + index)
        await make_notification(db_session, user, instance, listing)
    transport = FakeTransport(always=TelegramBlockedError("bot was blocked by the user"))
    email = FakeChannelSender()

    report = await dispatcher(db_session, transport, email).run()

    assert report.deactivated == 1
    # Обидві події доїхали поштою, у Telegram — лише перша спроба.
    assert report.sent == 2
    assert transport.attempts == 1
    assert len(email.sent) == 2
    await db_session.refresh(telegram)
    assert telegram.is_active is False
    statuses = list(
        await db_session.scalars(select(Notification.delivery_status).order_by(Notification.id))
    )
    assert statuses == [DeliveryStatus.SENT, DeliveryStatus.SENT]


async def test_rejected_channel_is_reported_to_the_registry_error(
    db_session: AsyncSession,
) -> None:
    """Відмова будь-якого каналу — той самий наслідок, не лише в Telegram."""
    user = await make_user(db_session, "email-rejected@example.com")
    instance = await make_filter(db_session, user)
    channel = await make_email_channel(db_session, user)
    listing = await make_listing(db_session, 3200)
    notification = await make_notification(db_session, user, instance, listing)
    email = FakeChannelSender(ChannelType.EMAIL, always=ChannelRejectedError("адресу скасовано"))

    report = await dispatcher(db_session, FakeTransport(), email).run()

    assert report.deactivated == 1
    assert report.failed == 1
    await db_session.refresh(channel)
    assert channel.is_active is False
    (delivery,) = await deliveries_of(db_session, notification)
    assert delivery.status is DeliveryStatus.FAILED
    assert delivery.failure is DeliveryFailure.SEND_FAILED


# ─────────────────────────────── 429 ───────────────────────────────


async def test_rate_limit_is_respected_and_the_message_still_goes(
    db_session: AsyncSession,
) -> None:
    """`retry_after` від Telegram виконується буквально, без власного бекофу."""
    _, (notification,) = await setup_ready_user(db_session, "429@example.com")
    transport = FakeTransport(TelegramRateLimitError(7))
    sleeper = RecordingSleeper()

    report = await dispatcher(db_session, transport, sleep=sleeper).run()

    assert report.sent == 1
    assert sleeper.delays == [7.0]
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.SENT


async def test_long_rate_limit_postpones_instead_of_sleeping(
    db_session: AsyncSession,
) -> None:
    """Чекати хвилини в процесі воркера не можна — доставка лишається в черзі."""
    _, (notification,) = await setup_ready_user(db_session, "429-long@example.com")
    too_long = settings.telegram_max_retry_after_seconds + 60
    transport = FakeTransport(always=TelegramRateLimitError(too_long))
    sleeper = RecordingSleeper()

    report = await dispatcher(db_session, transport, sleep=sleeper).run()

    assert report.postponed == 1
    assert report.failed == 0
    assert sleeper.delays == []
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.PENDING
    (delivery,) = await deliveries_of(db_session, notification)
    assert delivery.status is DeliveryStatus.PENDING


# ────────────────────────────── темп на адресата ──────────────────────────────


async def test_burst_is_capped_per_chat(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Двадцять новинок за раз не перетворюються на двадцять повідомлень підряд."""
    monkeypatch.setattr(settings, "telegram_max_messages_per_chat_per_run", 3)
    await setup_ready_user(db_session, "burst@example.com", listings=5)
    transport = FakeTransport()

    report = await dispatcher(db_session, transport).run()

    assert report.sent == 3
    assert report.postponed == 2
    assert len(transport.sent) == 3
    pending = list(
        await db_session.scalars(
            select(Notification).where(Notification.delivery_status == DeliveryStatus.PENDING)
        )
    )
    assert len(pending) == 2


async def test_cap_is_per_channel_not_per_user(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Стеля Telegram не притримує пошту: у кожного каналу вона своя."""
    monkeypatch.setattr(settings, "telegram_max_messages_per_chat_per_run", 1)
    user = await make_user(db_session, "caps@example.com")
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    await make_email_channel(db_session, user)
    for index in range(3):
        listing = await make_listing(db_session, 3300 + index)
        await make_notification(db_session, user, instance, listing)
    email = FakeChannelSender(max_messages_per_run=10)

    report = await dispatcher(db_session, FakeTransport(), email).run()

    assert len(email.sent) == 3
    assert report.sent == 4  # три листи + одне повідомлення в Telegram
    assert report.postponed == 2


async def test_messages_to_one_chat_are_paced(db_session: AsyncSession) -> None:
    """Між повідомленнями в один чат витримується пауза (ліміт Bot API)."""
    await setup_ready_user(db_session, "pace@example.com", listings=3)
    transport = FakeTransport()
    sleeper = RecordingSleeper()
    sender = TelegramSender(transport, sleep=sleeper, min_interval_per_chat=1.5)
    registry = ChannelRegistry([TelegramChannelSender(sender)])

    report = await NotificationDispatcher(db_session, registry).run()

    assert report.sent == 3
    # Перше йде одразу, далі — по паузі перед кожним наступним.
    assert len(sleeper.delays) == 2
    assert all(delay > 0 for delay in sleeper.delays)


async def test_batch_size_limits_one_run(db_session: AsyncSession) -> None:
    await setup_ready_user(db_session, "batch@example.com", listings=4)
    transport = FakeTransport()

    report = await dispatcher(db_session, transport).run(limit=2)

    assert report.sent == 2
    assert len(transport.sent) == 2


# ──────────────────────── фото, яке Telegram не взяв ────────────────────────


async def test_broken_photo_falls_back_to_text(db_session: AsyncSession) -> None:
    """Картинка з CDN не завантажилася — сповіщення однаково має дійти."""
    _, (notification,) = await setup_ready_user(db_session, "badphoto@example.com")
    listing = await db_session.get(Listing, notification.listing_id)
    assert listing is not None
    await add_photo(db_session, listing)
    transport = FakeTransport(TelegramPermanentError("failed to get HTTP URL content"))

    report = await dispatcher(db_session, transport).run()

    assert report.sent == 1
    assert len(transport.sent) == 1
    assert transport.sent[0].photo is None
    assert "iPhone 15 Pro 256GB" in transport.sent[0].text


# ──────────────────────── готовність до другого типу події ────────────────────────


async def test_two_event_types_about_one_listing_are_delivered_separately(
    db_session: AsyncSession,
) -> None:
    """Про одне оголошення можуть існувати дві події різних типів.

    Стара схема цього не вміла: `UNIQUE (filter_id, listing_id)` не давала
    вставити другий рядок, тож «ціна знизилася» було неможливо в принципі.
    Тут перевіряється і те, що обидві події живуть у базі, і те, що доставка
    везе кожну окремо.
    """
    user = await make_user(db_session, "two-types@example.com")
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    listing = await make_listing(db_session, 4001)
    found = await make_notification(db_session, user, instance, listing)
    cheaper = await make_notification(
        db_session,
        user,
        instance,
        listing,
        type=NotificationType.PRICE_DROP,
        event_key="20000.00 UAH",
    )
    transport = FakeTransport()

    report = await dispatcher(db_session, transport).run()

    assert report.sent == 2
    assert len(transport.sent) == 2
    for notification in (found, cheaper):
        await db_session.refresh(notification)
        assert notification.delivery_status is DeliveryStatus.SENT
        assert len(await deliveries_of(db_session, notification)) == 1
    assert found.type is NotificationType.NEW_LISTING
    assert cheaper.type is NotificationType.PRICE_DROP
