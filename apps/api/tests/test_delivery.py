"""Доставка сповіщень: `pending` → `sent` / `failed`.

БД справжня, Telegram підставний. Перевіряється не «чи викликався метод», а те,
що після проходу лишається в базі: статус, `sent_at`, текст помилки і стан
каналу. Саме ці рядки визначають, чи прийде оголошення вдруге.

Найважливіші сценарії — не успішні: користувач заблокував бота, Telegram
попросив зачекати, мережа впала посеред пачки, задача виконалася двічі.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import (
    ChannelType,
    DeliveryStatus,
    Filter,
    Listing,
    ListingPhoto,
    Notification,
    NotificationChannel,
    TelegramAccount,
    User,
)
from app.services.delivery import NO_CHANNEL_ERROR, NotificationDelivery
from app.telegram import (
    TelegramBlockedError,
    TelegramPermanentError,
    TelegramRateLimitError,
    TelegramSender,
    TelegramTemporaryError,
)
from tests.telegram_fakes import FakeTransport, RecordingSleeper

CHAT_ID = 424242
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


async def make_notification(
    session: AsyncSession, user: User, instance: Filter, listing: Listing
) -> Notification:
    notification = Notification(user_id=user.id, filter_id=instance.id, listing_id=listing.id)
    session.add(notification)
    await session.commit()
    return notification


async def setup_ready_user(
    session: AsyncSession, email: str, *, listings: int = 1
) -> tuple[User, list[Notification]]:
    """Користувач із підключеним Telegram і чергою сповіщень."""
    user = await make_user(session, email)
    instance = await make_filter(session, user)
    await make_channel(session, user)
    notifications = []
    for index in range(listings):
        listing = await make_listing(session, 1000 + index)
        notifications.append(await make_notification(session, user, instance, listing))
    return user, notifications


def delivery(
    session: AsyncSession, transport: FakeTransport, **kwargs: Any
) -> NotificationDelivery:
    """Доставка з підставним транспортом і сном, який не спить."""
    sender = TelegramSender(
        transport, sleep=kwargs.pop("sleep", RecordingSleeper()), min_interval_per_chat=0, **kwargs
    )
    return NotificationDelivery(session, sender)


# ────────────────────────────── успішний шлях ──────────────────────────────


async def test_pending_notification_becomes_sent(db_session: AsyncSession) -> None:
    _, (notification,) = await setup_ready_user(db_session, "sent@example.com")
    transport = FakeTransport()

    report = await delivery(db_session, transport).run()

    assert report.sent == 1
    assert report.failed == 0
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.SENT
    assert notification.sent_at is not None
    assert notification.error is None
    # Канал проставляється в момент доставки: до цього він ще міг змінитися.
    assert notification.channel_id is not None
    assert transport.chats == [CHAT_ID]
    assert "iPhone 15 Pro 256GB" in transport.sent[0].text
    assert "Фільтр: «iPhone 15»" in transport.sent[0].text


async def test_listing_with_photo_goes_as_a_picture(db_session: AsyncSession) -> None:
    _, (notification,) = await setup_ready_user(db_session, "photo@example.com")
    listing = await db_session.get(Listing, notification.listing_id)
    assert listing is not None
    await add_photo(db_session, listing)
    transport = FakeTransport()

    await delivery(db_session, transport).run()

    assert transport.sent[0].photo == (
        "https://ireland.apollo.olxcdn.com:443/v1/files/x-UA/image;s=1000x1000"
    )


async def test_empty_queue_sends_nothing(db_session: AsyncSession) -> None:
    transport = FakeTransport()

    report = await delivery(db_session, transport).run()

    assert report == type(report)()
    assert transport.sent == []


# ─────────────────────────────── повтори ───────────────────────────────


async def test_second_run_does_not_resend(db_session: AsyncSession) -> None:
    """Задача виконалася двічі — користувач отримав одне повідомлення."""
    await setup_ready_user(db_session, "once@example.com")
    transport = FakeTransport()
    await delivery(db_session, transport).run()

    report = await delivery(db_session, transport).run()

    assert report.sent == 0
    assert len(transport.sent) == 1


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
        await delivery(db_session, transport).run()
    # Нова задача — нова сесія: незавершена транзакція відкочується.
    await db_session.rollback()

    survivor = FakeTransport()
    report = await delivery(db_session, survivor).run()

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

    report = await delivery(db_session, transport).run()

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
    """Спроби скінчилися — статус `failed` і текст помилки в рядку."""
    _, (notification,) = await setup_ready_user(db_session, "network@example.com")
    transport = FakeTransport(always=TelegramTemporaryError("connection reset by peer"))
    sleeper = RecordingSleeper()

    report = await delivery(db_session, transport, sleep=sleeper, max_retries=2).run()

    assert report.failed == 1
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.FAILED
    assert notification.error is not None
    assert "connection reset by peer" in notification.error
    # Три спроби (початкова + два повтори) і два очікування між ними.
    assert transport.attempts == 3
    assert sleeper.delays == [1.0, 2.0]


async def test_temporary_failure_is_retried_and_succeeds(db_session: AsyncSession) -> None:
    """Один збій — не привід втрачати сповіщення."""
    _, (notification,) = await setup_ready_user(db_session, "retry@example.com")
    transport = FakeTransport(TelegramTemporaryError("502 Bad Gateway"))

    report = await delivery(db_session, transport).run()

    assert report.sent == 1
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.SENT


async def test_user_without_channel_gets_a_clear_failure(db_session: AsyncSession) -> None:
    """Черга не має рости вічно в того, хто Telegram так і не підключив."""
    user = await make_user(db_session, "nochannel@example.com")
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 2001)
    notification = await make_notification(db_session, user, instance, listing)
    transport = FakeTransport()

    report = await delivery(db_session, transport).run()

    assert report.failed == 1
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.FAILED
    assert notification.error == NO_CHANNEL_ERROR
    assert transport.sent == []


async def test_inactive_user_is_skipped_entirely(db_session: AsyncSession) -> None:
    """Деактивований акаунт сповіщень не отримує — але й не «згорає» в failed."""
    user = await make_user(db_session, "banned@example.com", is_active=False)
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    listing = await make_listing(db_session, 2002)
    notification = await make_notification(db_session, user, instance, listing)
    transport = FakeTransport()

    report = await delivery(db_session, transport).run()

    assert report.sent == 0
    assert report.failed == 0
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.PENDING
    assert transport.sent == []


# ────────────────────────── користувач заблокував бота ──────────────────────────


async def test_blocked_bot_deactivates_the_channel(db_session: AsyncSession) -> None:
    """403 — це назавжди: канал вимикається, решта черги не довбиться."""
    _, notifications = await setup_ready_user(db_session, "blocked@example.com", listings=3)
    transport = FakeTransport(always=TelegramBlockedError("bot was blocked by the user"))

    report = await delivery(db_session, transport).run()

    assert report.deactivated == 1
    assert report.failed == 1
    # Решта черги цього користувача цього проходу навіть не пробувалася.
    assert report.postponed == 2
    assert transport.attempts == 1
    channel = (await db_session.scalars(select(NotificationChannel))).one()
    assert channel.is_active is False
    await db_session.refresh(notifications[0])
    assert notifications[0].delivery_status is DeliveryStatus.FAILED
    assert notifications[0].error is not None
    assert "заблоковано" in notifications[0].error
    await db_session.refresh(notifications[1])
    assert notifications[1].delivery_status is DeliveryStatus.PENDING


# ─────────────────────────────── 429 ───────────────────────────────


async def test_rate_limit_is_respected_and_the_message_still_goes(
    db_session: AsyncSession,
) -> None:
    """`retry_after` від Telegram виконується буквально, без власного бекофу."""
    _, (notification,) = await setup_ready_user(db_session, "429@example.com")
    transport = FakeTransport(TelegramRateLimitError(7))
    sleeper = RecordingSleeper()

    report = await delivery(db_session, transport, sleep=sleeper).run()

    assert report.sent == 1
    assert sleeper.delays == [7.0]
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.SENT


async def test_long_rate_limit_postpones_instead_of_sleeping(
    db_session: AsyncSession,
) -> None:
    """Чекати хвилини в процесі воркера не можна — сповіщення лишається в черзі."""
    _, (notification,) = await setup_ready_user(db_session, "429-long@example.com")
    too_long = settings.telegram_max_retry_after_seconds + 60
    transport = FakeTransport(always=TelegramRateLimitError(too_long))
    sleeper = RecordingSleeper()

    report = await delivery(db_session, transport, sleep=sleeper).run()

    assert report.postponed == 1
    assert report.failed == 0
    assert sleeper.delays == []
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.PENDING


# ────────────────────────────── темп на чат ──────────────────────────────


async def test_burst_is_capped_per_chat(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Двадцять новинок за раз не перетворюються на двадцять повідомлень підряд."""
    monkeypatch.setattr(settings, "telegram_max_messages_per_chat_per_run", 3)
    await setup_ready_user(db_session, "burst@example.com", listings=5)
    transport = FakeTransport()

    report = await delivery(db_session, transport).run()

    assert report.sent == 3
    assert report.postponed == 2
    assert len(transport.sent) == 3
    pending = list(
        await db_session.scalars(
            select(Notification).where(Notification.delivery_status == DeliveryStatus.PENDING)
        )
    )
    assert len(pending) == 2


async def test_messages_to_one_chat_are_paced(db_session: AsyncSession) -> None:
    """Між повідомленнями в один чат витримується пауза (ліміт Bot API)."""
    await setup_ready_user(db_session, "pace@example.com", listings=3)
    transport = FakeTransport()
    sleeper = RecordingSleeper()
    sender = TelegramSender(transport, sleep=sleeper, min_interval_per_chat=1.5)

    report = await NotificationDelivery(db_session, sender).run()

    assert report.sent == 3
    # Перше йде одразу, далі — по паузі перед кожним наступним.
    assert len(sleeper.delays) == 2
    assert all(delay > 0 for delay in sleeper.delays)


async def test_batch_size_limits_one_run(db_session: AsyncSession) -> None:
    await setup_ready_user(db_session, "batch@example.com", listings=4)
    transport = FakeTransport()

    report = await delivery(db_session, transport).run(limit=2)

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

    report = await delivery(db_session, transport).run()

    assert report.sent == 1
    assert len(transport.sent) == 1
    assert transport.sent[0].photo is None
    assert "iPhone 15 Pro 256GB" in transport.sent[0].text
