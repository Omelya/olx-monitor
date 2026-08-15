"""Прив'язка Telegram-чату до користувача."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.mixins import CreatedAtMixin, IdMixin

if TYPE_CHECKING:
    from app.models.user import User


class TelegramAccount(IdMixin, CreatedAtMixin, Base):
    """Один Telegram-чат, прив'язаний до облікового запису.

    Сценарій прив'язки: користувач у веб-інтерфейсі просить код → ми створюємо
    рядок з `link_token` і `link_token_expires_at`, але ще без
    `telegram_chat_id` → користувач надсилає `/start <token>` боту → ми
    знаходимо рядок за токеном, дописуємо `telegram_chat_id`, ставимо
    `linked_at` і гасимо токен.

    Тому `telegram_chat_id` nullable: до моменту `/start` ми його не знаємо.
    Рядок із `linked_at IS NULL` — це «запрошення», а не прив'язка.
    """

    __tablename__ = "telegram_accounts"
    __table_args__ = (
        Index("ix_telegram_accounts_user_id", "user_id"),
        # Чистка прострочених запрошень: WHERE linked_at IS NULL AND expires < now().
        Index(
            "ix_telegram_accounts_link_token_expires_at",
            "link_token_expires_at",
            postgresql_where="linked_at IS NULL",
        ),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    #: chat_id у Telegram знакове і виходить за int32 (супергрупи — -100…),
    #: тому саме BIGINT. Один чат не може належати двом користувачам.
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    #: @username без «@». Може змінитися будь-коли — ідентифікатором не є.
    telegram_username: Mapped[str | None] = mapped_column(String(32))

    #: Одноразовий код прив'язки. NULL після використання.
    link_token: Mapped[str | None] = mapped_column(String(64), unique=True)
    link_token_expires_at: Mapped[datetime | None]
    #: NULL — прив'язку ще не завершено.
    linked_at: Mapped[datetime | None]

    user: Mapped[User] = relationship(back_populates="telegram_accounts")

    def __repr__(self) -> str:
        return f"<TelegramAccount id={self.id} user_id={self.user_id} chat={self.telegram_chat_id}>"
