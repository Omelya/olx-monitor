"""Фільтр — пошуковий запит, який користувач поставив на моніторинг."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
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

    Те саме стосується `price_drop_min_percent` і `price_drop_min_amount`: це
    не параметри пошуку, а налаштування **нашого** сповіщення про зниження
    ціни, і в `params` їм місця немає. Обидва nullable, і `NULL` означає «як
    у всіх» — див. коментар над колонками. Так само й `listing_max_age_days`:
    це наш поріг «варте сповіщення», а не параметр пошуку OLX.
    """

    __tablename__ = "filters"
    __table_args__ = (
        CheckConstraint("check_interval_seconds > 0", name="check_interval_positive"),
        CheckConstraint("jsonb_typeof(params) = 'object'", name="params_is_object"),
        # Пороги «варте сповіщення» — або NULL (діє дефолт сервісу), або
        # осмислене число. Нуль і від'ємне тут не «вимкнути поріг», а сміття:
        # поріг 0% пропускав би будь-яке падіння разом із похибкою округлення,
        # тобто перетворював би фільтр на джерело спаму мовчки.
        CheckConstraint(
            "price_drop_min_percent IS NULL "
            "OR (price_drop_min_percent > 0 AND price_drop_min_percent <= 100)",
            name="price_drop_min_percent_range",
        ),
        CheckConstraint(
            "price_drop_min_amount IS NULL OR price_drop_min_amount > 0",
            name="price_drop_min_amount_positive",
        ),
        # Поріг віку — те саме правило: або NULL (дефолт сервісу), або додатне
        # число діб. Нуль тут не «вимкнути відсічку», а її протилежність —
        # несвіжим стає геть усе, і фільтр замовкає назавжди.
        CheckConstraint(
            "listing_max_age_days IS NULL OR listing_max_age_days > 0",
            name="listing_max_age_days_positive",
        ),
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

    #: Наскільки має подешевшати оголошення, щоб цей фільтр про це написав, —
    #: **власний** поріг замість спільного на весь сервіс. Пороги два, і
    #: спрацьовує будь-який; правила цілком описані в
    #: `app/services/price_drop.py`, тут — лише зберігання.
    #:
    #: 🔴 **`NULL` — це не «нуль» і не «вимкнено», а «як у всіх».** Порожнє
    #: значення означає дефолт сервісу (`price_drop_min_percent` і
    #: `price_drop_min_amount` у `app/core/config.py`), і саме тому колонки
    #: nullable, а не `NOT NULL DEFAULT 5`. Різниця не косметична: із
    #: записаним дефолтом зміна порога сервісу перестала б діяти на наявні
    #: фільтри — вони назавжди лишилися б зі значенням, скопійованим у день
    #: створення, і ніхто б цього не помітив.
    #:
    #: `numeric`, а не `float`: обидва числа порівнюються з цінами
    #: (`numeric(14,2)`), і рахувати поріг у подвійній точності означало б
    #: вирішувати долю сповіщення бітом округлення.
    price_drop_min_percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    price_drop_min_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))

    #: Скільки діб від створення оголошення воно ще вважається вартим
    #: сповіщення (`_is_fresh`, `app/services/polling.py`) — **власний** поріг
    #: замість спільного на весь сервіс.
    #:
    #: Ця відсічка існує не для того, щоб визначати новизну: новизна
    #: пофільтрова й живе в `filter_matches`. Вона захищає від **піднять** —
    #: OLX сортує «найновіше» за часом підняття, тож у голові видачі повно
    #: старих оголошень, які щойно підняли. Для телефонів спільні три доби
    #: правильні, для нерухомості й авто — ні: там оголошення місячної давнини
    #: цілком може бути новиною для фільтра, який щойно завели.
    #:
    #: 🔴 **`NULL` — це не «нуль» і не «вимкнено», а «як у всіх».** Порожнє
    #: значення означає дефолт сервісу (`listing_max_age_days` у
    #: `app/core/config.py`), і саме тому колонка nullable, а не
    #: `NOT NULL DEFAULT 3`: із записаним дефолтом зміна порога сервісу
    #: перестала б діяти на наявні фільтри — вони назавжди лишилися б із
    #: числом, скопійованим у день міграції, і ніхто б цього не помітив.
    #:
    #: Окремого стану «вимкнути відсічку» немає навмисно: `NULL` уже зайнятий
    #: під «як у всіх», а нуль заборонений `CHECK`-ом, бо він робить несвіжим
    #: геть усе. Щоб зняти відсічку по суті, ставлять велике число (3650 —
    #: десять років).
    listing_max_age_days: Mapped[int | None] = mapped_column(Integer)

    user: Mapped[User] = relationship(back_populates="filters")
    matches: Mapped[list[FilterMatch]] = relationship(
        back_populates="filter", cascade="all, delete-orphan", passive_deletes=True
    )
    notifications: Mapped[list[Notification]] = relationship(
        back_populates="filter", cascade="all, delete-orphan", passive_deletes=True
    )

    def __repr__(self) -> str:
        return f"<Filter id={self.id} user_id={self.user_id} name={self.name!r}>"
