"""Подія, про яку варто сповістити.

Таблиця відповідає рівно на питання «що сталося»: фільтр X знайшов оголошення
Y (а згодом — у Y впала ціна). Куди й чим це поїхало — окрема таблиця
`notification_deliveries`, рядок на пару «подія × канал».

Розділення потрібне тому, що доставок у однієї події кілька. Поки `channel_id`
і `sent_at` лежали тут, користувач із двома активними каналами фізично не міг
отримати обидва: рядок один, канал один.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, ForeignKey, Index, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.enums import (
    DELIVERY_STATUS_ENUM,
    NOTIFICATION_TYPE_ENUM,
    DeliveryStatus,
    NotificationType,
    pg_enum,
)
from app.models.mixins import CreatedAtMixin, IdMixin

if TYPE_CHECKING:
    from app.models.filter import Filter
    from app.models.listing import Listing
    from app.models.notification_delivery import NotificationDelivery
    from app.models.user import User


class Notification(IdMixin, CreatedAtMixin, Base):
    """Одна подія: «фільтр X знайшов оголошення Y».

    **Ключ ідемпотентності — на подію, а не на пару «фільтр+оголошення».**
    Унікальність `(filter_id, listing_id, type, event_key)` — це не гігієна, а
    сам механізм захисту від дублів: рядок створюється зі статусом `pending`
    **до** відправки, і конфлікт на цьому індексі означає «про це вже
    сповіщали». Тому рядок не видаляється навіть після провалу доставки —
    інакше ретрай перетворився б на спам.

    Для `new_listing` `event_key` порожній, тож ключ згортається рівно до
    `(filter_id, listing_id)` — це четвертий рубіж новизни з
    `app/services/polling.py`, і він лишається недоторканим. Наступним типам
    (`price_drop`) порожній ключ не годиться: про одне оголошення таких подій
    може бути кілька, і розрізняє їх саме `event_key` (наприклад, нова ціна).

    `delivery_status`, `sent_at` і `error` — **підсумок** по всіх доставках
    події, а не факт однієї з них. Він денормалізований навмисно: історія
    сповіщень фільтрує за статусом і сортує за датою, і рахувати агрегат по
    доставках на кожен рядок сторінки означало б втратити
    `ix_notifications_user_id_created_at`. Підтримує його
    `app/services/delivery.py`, правило згортання описане там же.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint(
            "filter_id", "listing_id", "type", "event_key", name="uq_notifications_event"
        ),
        # Історія сповіщень користувача за датою — головний запит UI.
        Index("ix_notifications_user_id_created_at", "user_id", text("created_at DESC")),
        # Черга розведення по каналах. Частковий індекс: `sent` — це 99%
        # таблиці, і тримати їх в індексі немає сенсу.
        Index(
            "ix_notifications_undelivered",
            "created_at",
            postgresql_where="delivery_status <> 'sent'",
        ),
        Index("ix_notifications_listing_id", "listing_id"),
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

    type: Mapped[NotificationType] = mapped_column(
        pg_enum(NotificationType, NOTIFICATION_TYPE_ENUM),
        server_default=NotificationType.NEW_LISTING.value,
        nullable=False,
    )
    #: Ключ ідемпотентності в межах типу події. Порожній рядок, а не NULL:
    #: NULL у складеному UNIQUE не конфліктує сам із собою, і захист від
    #: повторів мовчки перестав би працювати.
    event_key: Mapped[str] = mapped_column(Text, server_default="", nullable=False)

    delivery_status: Mapped[DeliveryStatus] = mapped_column(
        pg_enum(DeliveryStatus, DELIVERY_STATUS_ENUM),
        server_default=DeliveryStatus.PENDING.value,
        nullable=False,
    )
    #: Коли подія вперше кудись доїхала; поки жодна доставка не вдалася — NULL.
    sent_at: Mapped[datetime | None]
    #: Текст останньої помилки доставки (для розбору й ретраїв). Машиночитна
    #: причина лежить у самих доставках (`notification_deliveries.failure`).
    error: Mapped[str | None]

    user: Mapped[User] = relationship(back_populates="notifications")
    filter: Mapped[Filter] = relationship(back_populates="notifications")
    listing: Mapped[Listing] = relationship(back_populates="notifications")
    deliveries: Mapped[list[NotificationDelivery]] = relationship(
        back_populates="notification", cascade="all, delete-orphan", passive_deletes=True
    )

    def __repr__(self) -> str:
        return (
            f"<Notification id={self.id} type={self.type} filter_id={self.filter_id} "
            f"status={self.delivery_status}>"
        )
