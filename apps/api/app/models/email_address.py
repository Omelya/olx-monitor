"""Підтверджена поштова адреса користувача."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.mixins import CreatedAtMixin, IdMixin

if TYPE_CHECKING:
    from app.models.user import User

#: Межа довжини адреси з RFC 5321: 64 символи локальної частини + «@» + 255
#: домену. Брати менше не можна — така адреса формально валідна.
EMAIL_MAX_LENGTH = 320


class EmailAddress(IdMixin, CreatedAtMixin, Base):
    """Одна поштова адреса, підтверджена власником облікового запису.

    Сценарій дослівно повторює прив'язку Telegram (`telegram_accounts`):
    користувач вводить адресу → ми створюємо рядок з `confirm_token` і
    `confirm_token_expires_at`, але ще без `confirmed_at` → на адресу йде лист
    із посиланням → перехід за посиланням дописує `confirmed_at` і гасить код.

    Тому рядок із `confirmed_at IS NULL` — це **запрошення**, а не адреса, на
    яку можна слати. Без цієї різниці сервіс перетворився б на готовий
    інструмент розсилання спаму на чужі адреси від свого імені.

    `unsubscribe_token` живе окремо від коду підтвердження й **не гасне**: він
    їде в кожному листі (посилання «відписатися» і заголовок `List-Unsubscribe`),
    і людина має мати змогу відписатися будь-коли, а не лише поки живий код.
    Помирає він разом із рядком — від'єднання каналу видаляє й адресу.

    Одна адреса може належати різним користувачам: кожен із них окремо довів
    доступ до цієї скриньки, і відписка одного не має вимикати сповіщення
    іншому. Глобального UNIQUE тут немає навмисно — на відміну від
    `telegram_chat_id`, де він є (один чат = один акаунт).
    """

    __tablename__ = "email_addresses"
    __table_args__ = (
        Index("ix_email_addresses_user_id", "user_id"),
        # Той самий користувач не заводить ту саму адресу двічі — інакше
        # «підтвердіть пошту» перетворилося б на спосіб слати собі копії.
        UniqueConstraint("user_id", "email", name="uq_email_addresses_user_email"),
        # Чистка прострочених запрошень: WHERE confirmed_at IS NULL AND expires < now().
        Index(
            "ix_email_addresses_confirm_token_expires_at",
            "confirm_token_expires_at",
            postgresql_where="confirmed_at IS NULL",
        ),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    #: Адреса в нижньому регістрі — так її нормалізує `app/services/email_link.py`.
    email: Mapped[str] = mapped_column(String(EMAIL_MAX_LENGTH), nullable=False)

    #: Одноразовий код підтвердження. NULL після використання.
    confirm_token: Mapped[str | None] = mapped_column(String(64), unique=True)
    confirm_token_expires_at: Mapped[datetime | None]
    #: NULL — адресу ще не підтверджено, слати на неї не можна.
    confirmed_at: Mapped[datetime | None]

    #: Код відписки з листа. Не гасне і не має строку — див. докстрінг класу.
    unsubscribe_token: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)

    user: Mapped[User] = relationship(back_populates="email_addresses")

    @property
    def is_confirmed(self) -> bool:
        return self.confirmed_at is not None

    def __repr__(self) -> str:
        return f"<EmailAddress id={self.id} user_id={self.user_id} email={self.email}>"
