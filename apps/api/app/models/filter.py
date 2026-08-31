"""Фільтр — пошуковий запит, який користувач поставив на моніторинг."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import BigInteger, Boolean, CheckConstraint, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.mixins import IdMixin, TimestampMixin

if TYPE_CHECKING:
    from app.models.filter_match import FilterMatch
    from app.models.notification import Notification
    from app.models.user import User

#: Дефолтна періодичність перевірки — 5 хвилин.
DEFAULT_CHECK_INTERVAL_SECONDS = 300


class Filter(IdMixin, TimestampMixin, Base):
    """Що і як часто перевіряти для конкретного користувача.

    `params` — JSONB, і це свідомий вибір: набір параметрів пошуку OLX ми ще
    досліджуємо, він точно буде змінюватись, а виносити його в колонки означає
    міграцію на кожну знахідку. Очікувана форма:

    ```json
    {
      "query": "iphone 15",
      "category_id": 85,
      "region_id": 25,
      "city_id": 268,
      "price_from": 5000,
      "price_to": 20000,
      "currency": "UAH"
    }
    ```

    Схему цього JSON тримає Pydantic на рівні API; БД перевіряє лише те, що це
    валідний об'єкт.

    ⚠️ `exclude_words` — навмисно **окрема колонка**, а не ключ у `params`.
    Усе, що лежить у `params`, їде в запит до OLX, а виключних слів у їхньому
    API немає взагалі: спроба віддати їх назовні поверне 400. Це наш фільтр,
    і працює він уже по отриманій видачі (`app/services/exclusions.py`).
    """

    __tablename__ = "filters"
    __table_args__ = (
        CheckConstraint("check_interval_seconds > 0", name="check_interval_positive"),
        CheckConstraint("jsonb_typeof(params) = 'object'", name="params_is_object"),
        Index("ix_filters_user_id", "user_id"),
        # Головний запит воркера: «які активні фільтри пора перевіряти».
        # Частковий індекс — бо неактивні фільтри воркера не цікавлять ніколи,
        # і в індекс їх класти немає сенсу.
        Index(
            "ix_filters_active_last_checked_at",
            "last_checked_at",
            postgresql_where="is_active",
        ),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    check_interval_seconds: Mapped[int] = mapped_column(
        server_default=text(str(DEFAULT_CHECK_INTERVAL_SECONDS)), nullable=False
    )

    #: Коли воркер востаннє ходив в OLX за цим фільтром (успішно чи ні).
    #: NULL — жодного разу; такі фільтри мають перевірятися першими.
    last_checked_at: Mapped[datetime | None]
    #: `published_at` найсвіжішого оголошення, яке цей фільтр уже бачив.
    #: Потрібне, щоб при першому запуску не розіслати всю історію видачі.
    last_seen_listing_at: Mapped[datetime | None]

    #: Мінус-слова: оголошення, у назві чи описі якого зустрілося будь-яке з
    #: них, цей фільтр не бачить. `text[]`, а не JSONB, бо форма тут відома й
    #: незмінна — список коротких рядків, — і жодної потреби в довільній схемі
    #: немає. Порожній масив (а не NULL) — «нічого не виключаємо»: так відсів
    #: не мусить розрізняти два види «пусто».
    exclude_words: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]"), nullable=False
    )

    user: Mapped[User] = relationship(back_populates="filters")
    matches: Mapped[list[FilterMatch]] = relationship(
        back_populates="filter", cascade="all, delete-orphan", passive_deletes=True
    )
    notifications: Mapped[list[Notification]] = relationship(
        back_populates="filter", cascade="all, delete-orphan", passive_deletes=True
    )

    def __repr__(self) -> str:
        return f"<Filter id={self.id} user_id={self.user_id} name={self.name!r}>"
