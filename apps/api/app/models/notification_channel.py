"""Канал доставки сповіщень."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import BigInteger, Boolean, ForeignKey, Index, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.enums import CHANNEL_TYPE_ENUM, ChannelType, pg_enum
from app.models.mixins import IdMixin, TimestampMixin

if TYPE_CHECKING:
    from app.models.notification_delivery import NotificationDelivery
    from app.models.user import User


class NotificationChannel(IdMixin, TimestampMixin, Base):
    """Куди саме доставляти: Telegram-чат, пошта, web-push, вебхук.

    Специфіка транспорту лежить у `config` (JSONB), а не в колонках, — інакше
    кожен новий канал тягнув би за собою міграцію. Очікуваний вміст:

    * `telegram` — `{"telegram_account_id": 12}` або `{"chat_id": 123456789}`;
    * `email`    — `{"email": "user@example.com"}`;
    * `webpush`  — `{"endpoint": ..., "keys": {"p256dh": ..., "auth": ...}}`;
    * `webhook`  — `{"url": "https://…", "secret": "…"}`.

    ⚠️ **`webhook.secret` — справжній секрет, і це єдиний такий вміст `config`.**
    Ним підписується тіло кожного запиту (`app/webhook/signing.py`), тож назовні
    він виходить рівно один раз — у відповіді на створення каналу. У
    `NotificationChannelRead` його немає й бути не повинно: та схема збирається
    полем за полем у маршруті, тому нове поле в `config` само собою не протікає
    (`app/api/routes/channels.py`).

    Оцінка «у MVP працює лише telegram» застаріла: усі чотири канали доставляють.
    """

    __tablename__ = "notification_channels"
    __table_args__ = (Index("ix_notification_channels_user_id", "user_id"),)

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[ChannelType] = mapped_column(
        pg_enum(ChannelType, CHANNEL_TYPE_ENUM), nullable=False
    )
    config: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", nullable=False)

    user: Mapped[User] = relationship(back_populates="channels")
    deliveries: Mapped[list[NotificationDelivery]] = relationship(back_populates="channel")

    def __repr__(self) -> str:
        return f"<NotificationChannel id={self.id} user_id={self.user_id} type={self.type}>"
