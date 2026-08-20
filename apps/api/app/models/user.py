"""Користувач сервісу."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.mixins import IdMixin, TimestampMixin

if TYPE_CHECKING:
    from app.models.email_address import EmailAddress
    from app.models.filter import Filter
    from app.models.notification import Notification
    from app.models.notification_channel import NotificationChannel
    from app.models.telegram_account import TelegramAccount


class User(IdMixin, TimestampMixin, Base):
    """Обліковий запис: реєстрація через email + пароль."""

    __tablename__ = "users"

    #: Нормалізований (lowercase, обрізаний) email — за це відповідає рівень
    #: застосунку, БД лише тримає унікальність.
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    #: Хеш пароля разом з алгоритмом і сіллю (PHC-рядок, напр. argon2id).
    password_hash: Mapped[str] = mapped_column(nullable=False)
    #: Деактивований користувач лишається в БД, але не логіниться і не
    #: отримує сповіщень — воркер має перевіряти цей прапорець.
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", nullable=False)
    #: Момент останньої зміни пароля. Токени, видані РАНІШЕ за цю мітку,
    #: вважаються недійсними (`AuthService`) — саме так зміна пароля розлогінює
    #: інші пристрої. `NULL` = пароль не міняли з моменту реєстрації, тож
    #: відсіювати нема чого.
    #:
    #: Чому колонка, а не denylist у Redis: той fail-open (див.
    #: `app/core/token_store.py`), тобто при недоступному Redis перевірка
    #: мовчки пропускається. Для logout це прийнятний компроміс, а тут — ні:
    #: пароль міняють саме тоді, коли підозрюють злам, і механізм не має
    #: відмовляти рівно в цей момент. БД у цій перевірці й так на шляху —
    #: `get_active_user` читає користувача на кожен запит.
    password_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    telegram_accounts: Mapped[list[TelegramAccount]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    email_addresses: Mapped[list[EmailAddress]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    channels: Mapped[list[NotificationChannel]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    filters: Mapped[list[Filter]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    notifications: Mapped[list[Notification]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )

    def __repr__(self) -> str:
        return f"<User id={self.id} email={self.email!r}>"
