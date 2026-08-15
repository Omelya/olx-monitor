"""Доставка сповіщень: `pending` → `sent` або `failed`.

Опитування фільтрів створює рядки в `notifications` зі статусом `pending`
(`app/services/polling.py`) і на цьому зупиняється. Тут вони перетворюються на
повідомлення в Telegram.

Чотири рішення, які варто пояснити.

**Одне сповіщення — одна транзакція.** Рядок береться `SELECT ... FOR UPDATE
SKIP LOCKED` з умовою `delivery_status = 'pending'`, і статус фіксується
одразу після відправки, а не в кінці пачки. Наслідки: паралельний воркер
пропускає зайняті рядки, а падіння процесу посеред проходу коштує щонайбільше
одного повторного повідомлення — того, яке вже пішло в Telegram, але статус
якого не встиг зафіксуватися. Зворотний варіант (позначати `sent` до
відправки) втрачав би сповіщення мовчки, а це гірше.

**Темп на чат.** Пауза між повідомленнями в один чат — у `TelegramSender`, а
тут стеля на прохід: `TELEGRAM_MAX_MESSAGES_PER_CHAT_PER_RUN`. Коли фільтр за
раз знаходить тридцять новинок, користувач отримує їх порціями, а не
обстрілом; решта лишається `pending` до наступного циклу.

**Блокування бота — не тимчасова помилка.** 403 означає, що доставляти нікуди
й далі: канал деактивується, решта черги цього користувача цього проходу не
чіпається. Ретраїти таке вічно — найпростіший спосіб отримати обмеження від
Telegram на весь бот.

**Немає активного каналу — це `failed`, а не вічний `pending`.** Інакше
черга росла б у користувача, який Telegram так і не підключив, а в день
підключення вибухнула б сотнею старих оголошень.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.models import DeliveryStatus, Listing, Notification, NotificationChannel, User
from app.services.channels import ChannelService, telegram_chat_id
from app.telegram.errors import (
    TelegramAuthError,
    TelegramBlockedError,
    TelegramError,
    TelegramRateLimitError,
)
from app.telegram.messages import build_listing_message
from app.telegram.sender import TelegramSender

logger = logging.getLogger(__name__)

#: Текст у `notifications.error`, коли надсилати нікуди.
NO_CHANNEL_ERROR = "Немає активного каналу доставки: Telegram не підключений"


@dataclass(slots=True)
class DeliveryReport:
    """Підсумок проходу — те, що видно в логах і в result backend Celery."""

    sent: int = 0
    failed: int = 0
    #: Каналів вимкнено через блокування бота.
    deactivated: int = 0
    #: Свідомо лишили в черзі: стеля на чат або 429 з довгою паузою.
    postponed: int = 0
    #: Рядок уже забрав хтось інший або він уже не `pending`.
    skipped: int = 0

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


class NotificationDelivery:
    """Один прохід по черзі `pending`-сповіщень."""

    def __init__(self, session: AsyncSession, sender: TelegramSender) -> None:
        self._session = session
        self._sender = sender
        self._channels = ChannelService(session)

    async def run(self, *, limit: int | None = None) -> DeliveryReport:
        batch = limit if limit is not None else settings.notification_delivery_batch_size
        notification_ids = await self._pending_ids(batch)
        if not notification_ids:
            return DeliveryReport()

        report = DeliveryReport()
        per_chat: Counter[int] = Counter()
        #: Кому цього проходу більше не шлемо: заблокував бота або впіймав 429.
        paused: set[int] = set()

        for notification_id in notification_ids:
            await self._deliver_one(notification_id, report, per_chat, paused)

        logger.info(
            "Доставка: надіслано=%s, невдало=%s, відкладено=%s, каналів вимкнено=%s",
            report.sent,
            report.failed,
            report.postponed,
            report.deactivated,
        )
        return report

    # ─────────────────────────────── черга ───────────────────────────────

    async def _pending_ids(self, limit: int) -> list[int]:
        """Черга: найдавніші згори, лише активних користувачів.

        Деактивований користувач сповіщень не отримує (`docs/schema.md`), але
        його рядки лишаються `pending` — акаунт можуть увімкнути назад.
        """
        statement = (
            select(Notification.id)
            .join(User, User.id == Notification.user_id)
            .where(
                Notification.delivery_status == DeliveryStatus.PENDING,
                User.is_active.is_(True),
            )
            .order_by(Notification.created_at, Notification.id)
            .limit(limit)
        )
        return list(await self._session.scalars(statement))

    async def _claim(self, notification_id: int) -> Notification | None:
        """Забрати рядок під лок. `None` — його вже хтось обробляє або обробив.

        `selectinload`, а не `joinedload`: `FOR UPDATE` не поєднується з
        зовнішнім з'єднанням, а окремі запити на зв'язки — поєднується.
        """
        statement = (
            select(Notification)
            .where(
                Notification.id == notification_id,
                Notification.delivery_status == DeliveryStatus.PENDING,
            )
            .with_for_update(skip_locked=True, of=Notification)
            .options(
                selectinload(Notification.listing).selectinload(Listing.photos),
                selectinload(Notification.filter),
            )
        )
        notification: Notification | None = await self._session.scalar(statement)
        return notification

    # ───────────────────────────── одна відправка ─────────────────────────────

    async def _deliver_one(
        self,
        notification_id: int,
        report: DeliveryReport,
        per_chat: Counter[int],
        paused: set[int],
    ) -> None:
        notification = await self._claim(notification_id)
        if notification is None:
            await self._session.rollback()
            report.skipped += 1
            return

        if notification.user_id in paused:
            await self._session.rollback()
            report.postponed += 1
            return

        channel = await self._channels.active_telegram_channel(notification.user_id)
        chat_id = telegram_chat_id(channel) if channel else None
        if channel is None or chat_id is None:
            await self._mark_failed(notification, NO_CHANNEL_ERROR, channel=channel)
            logger.info(
                "Сповіщення %s: у користувача %s немає активного Telegram-каналу",
                notification_id,
                notification.user_id,
            )
            report.failed += 1
            return

        if per_chat[chat_id] >= settings.telegram_max_messages_per_chat_per_run:
            # Стеля на прохід: решта поїде наступним циклом, а не пачкою підряд.
            paused.add(notification.user_id)
            await self._session.rollback()
            report.postponed += 1
            return

        message = build_listing_message(
            notification.listing,
            filter_name=notification.filter.name,
            photo_url=_first_photo(notification.listing),
        )

        try:
            await self._sender.send(chat_id, message)
        except TelegramBlockedError as exc:
            await self._mark_failed(notification, f"Бота заблоковано: {exc}", channel=channel)
            await self._channels.deactivate(channel, reason=f"користувач заблокував бота ({exc})")
            paused.add(notification.user_id)
            report.failed += 1
            report.deactivated += 1
            return
        except TelegramRateLimitError as exc:
            # Пауза Telegram довша за нашу стелю — лишаємо в черзі як є.
            paused.add(notification.user_id)
            await self._session.rollback()
            logger.warning("Сповіщення %s відкладено: %s", notification_id, exc)
            report.postponed += 1
            return
        except TelegramAuthError as exc:
            # Наша поломка конфігурації, а не проблема користувача: чужі канали
            # не чіпаємо й черги не палимо — просто зупиняємо прохід.
            await self._session.rollback()
            logger.error("Доставку зупинено: %s", exc)
            raise
        except TelegramError as exc:
            await self._mark_failed(notification, str(exc), channel=channel)
            logger.warning("Сповіщення %s не доставлено: %s", notification_id, exc)
            report.failed += 1
            return

        per_chat[chat_id] += 1
        await self._mark_sent(notification, channel)
        report.sent += 1

    async def _mark_sent(self, notification: Notification, channel: NotificationChannel) -> None:
        notification.delivery_status = DeliveryStatus.SENT
        notification.sent_at = datetime.now(UTC)
        notification.error = None
        notification.channel_id = channel.id
        await self._session.commit()

    async def _mark_failed(
        self, notification: Notification, error: str, *, channel: NotificationChannel | None
    ) -> None:
        """Зафіксувати невдачу. Рядок лишається — це захист від повторів.

        `notifications` не видаляються ніколи: унікальність
        `(filter_id, listing_id)` і є механізмом «більше про це оголошення не
        нагадуємо» (`docs/schema.md`).
        """
        notification.delivery_status = DeliveryStatus.FAILED
        notification.error = error[:2000]
        if channel is not None:
            notification.channel_id = channel.id
        await self._session.commit()


def _first_photo(listing: Listing) -> str | None:
    """Перше фото оголошення — зв'язок уже впорядкований за `position`."""
    return listing.photos[0].url if listing.photos else None
