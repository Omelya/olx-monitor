"""Факт доставки сповіщення."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.enums import DELIVERY_STATUS_ENUM, DeliveryStatus, pg_enum
from app.models.mixins import CreatedAtMixin, IdMixin

if TYPE_CHECKING:
    from app.models.filter import Filter
    from app.models.listing import Listing
    from app.models.notification_channel import NotificationChannel
    from app.models.user import User


class Notification(IdMixin, CreatedAtMixin, Base):
    """Одне сповіщення: «фільтр X знайшов оголошення Y, ми його надіслали».

    Унікальність `(filter_id, listing_id)` — це не просто гігієна, а сам
    механізм захисту від дублів: рядок створюється зі статусом `pending`
    **до** відправки, і конфлікт на цьому індексі означає «вже надсилали,
    другий раз не треба». Тому рядок не видаляється навіть після провалу
    доставки — інакше ретрай перетворився б на спам.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("filter_id", "listing_id", name="uq_notifications_filter_listing"),
        # Історія сповіщень користувача за датою — головний запит UI.
        Index("ix_notifications_user_id_created_at", "user_id", text("created_at DESC")),
        # Черга відправки/ретраю. Частковий індекс: `sent` — це 99% таблиці,
        # і тримати їх в індексі немає сенсу.
        Index(
            "ix_notifications_undelivered",
            "created_at",
            postgresql_where="delivery_status <> 'sent'",
        ),
        Index("ix_notifications_listing_id", "listing_id"),
        Index("ix_notifications_channel_id", "channel_id"),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    filter_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("filters.id", ondelete="CASCADE"), nullable=False
    )
    listing_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("listings.id", ondelete="CASCADE"), nullable=False
    )
    #: `SET NULL`, а не `CASCADE`: користувач може відключити канал, і історія
    #: доставок від цього зникати не повинна — разом з нею зник би й захист
    #: від повторної відправки тих самих оголошень.
    channel_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("notification_channels.id", ondelete="SET NULL")
    )

    delivery_status: Mapped[DeliveryStatus] = mapped_column(
        pg_enum(DeliveryStatus, DELIVERY_STATUS_ENUM),
        server_default=DeliveryStatus.PENDING.value,
        nullable=False,
    )
    #: Проставляється в момент успішної доставки; поки `pending`/`failed` — NULL.
    sent_at: Mapped[datetime | None]
    #: Текст останньої помилки доставки (для розбору й ретраїв).
    error: Mapped[str | None]

    user: Mapped[User] = relationship(back_populates="notifications")
    filter: Mapped[Filter] = relationship(back_populates="notifications")
    listing: Mapped[Listing] = relationship(back_populates="notifications")
    channel: Mapped[NotificationChannel | None] = relationship(back_populates="notifications")

    def __repr__(self) -> str:
        return (
            f"<Notification id={self.id} filter_id={self.filter_id} status={self.delivery_status}>"
        )
