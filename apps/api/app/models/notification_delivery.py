"""Доставка події в один канал."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.enums import (
    CHANNEL_TYPE_ENUM,
    DELIVERY_FAILURE_ENUM,
    DELIVERY_STATUS_ENUM,
    ChannelType,
    DeliveryFailure,
    DeliveryStatus,
    pg_enum,
)
from app.models.mixins import CreatedAtMixin, IdMixin

if TYPE_CHECKING:
    from app.models.notification import Notification
    from app.models.notification_channel import NotificationChannel


class NotificationDelivery(IdMixin, CreatedAtMixin, Base):
    """Одна подія в один канал: статус, час і причина невдачі.

    Рядок на пару «подія × канал»: користувач із Telegram і поштою отримує дві
    доставки однієї події, і падіння однієї не заважає другій.

    Рядок із `channel_id IS NULL` — це «надсилати не було куди»
    (`failure = no_channel`). Він потрібен, щоб історія відповідала на питання
    «чому не прийшло» рядком у базі, а не відсутністю рядків.
    """

    __tablename__ = "notification_deliveries"
    __table_args__ = (
        # Одна доставка на пару «подія × канал»: повторний прохід натикається
        # на цей індекс і другого рядка не створює.
        #
        # Індекс частковий, бо `channel_id` може стати NULL: канал від'єднали,
        # а історія доставок лишилася. Накрити ним і NULL-рядки (`NULLS NOT
        # DISTINCT`) не можна — від'єднання **другого** каналу звело б дві
        # доставки однієї події до двох однакових NULL і впало б на UNIQUE.
        # Від дубля «немає каналу» захищає не індекс, а сам стан події: після
        # такої доставки вона стає `failed` і в чергу більше не потрапляє.
        Index(
            "uq_notification_deliveries_channel",
            "notification_id",
            "channel_id",
            unique=True,
            postgresql_where="channel_id IS NOT NULL",
        ),
        # Подробиці доставки для сторінки історії — один індексний пошук на
        # рядок сторінки.
        Index("ix_notification_deliveries_notification_id", "notification_id"),
        # Черга відправки. Частковий з тієї ж причини, що й у подій.
        Index(
            "ix_notification_deliveries_undelivered",
            "created_at",
            postgresql_where="status = 'pending'",
        ),
        Index("ix_notification_deliveries_channel_id", "channel_id"),
    )

    notification_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("notifications.id", ondelete="CASCADE"), nullable=False
    )
    #: `SET NULL`, а не `CASCADE`: користувач може від'єднати канал, і історія
    #: доставок від цього зникати не повинна.
    channel_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("notification_channels.id", ondelete="SET NULL")
    )
    #: Чим доставляли. Дублює `notification_channels.type` навмисно: це
    #: історичний факт («поїхало в Telegram»), і він має пережити від'єднання
    #: каналу, після якого `channel_id` стає NULL. `NULL` — доставки не було
    #: взагалі (`failure = no_channel`).
    channel_type: Mapped[ChannelType | None] = mapped_column(
        pg_enum(ChannelType, CHANNEL_TYPE_ENUM)
    )

    status: Mapped[DeliveryStatus] = mapped_column(
        pg_enum(DeliveryStatus, DELIVERY_STATUS_ENUM),
        server_default=DeliveryStatus.PENDING.value,
        nullable=False,
    )
    #: Проставляється в момент успішної доставки; поки `pending`/`failed` — NULL.
    sent_at: Mapped[datetime | None]
    #: Текст останньої помилки — для людини й для розбору польотів.
    error: Mapped[str | None]
    #: Та сама причина машиночитно, щоб UI не парсив текст помилки.
    failure: Mapped[DeliveryFailure | None] = mapped_column(
        pg_enum(DeliveryFailure, DELIVERY_FAILURE_ENUM)
    )

    notification: Mapped[Notification] = relationship(back_populates="deliveries")
    channel: Mapped[NotificationChannel | None] = relationship(back_populates="deliveries")

    def __repr__(self) -> str:
        return (
            f"<NotificationDelivery id={self.id} notification_id={self.notification_id} "
            f"channel_id={self.channel_id} status={self.status}>"
        )
