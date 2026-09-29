"""Історія змін оголошення."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, ForeignKey, Index, SmallInteger, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.enums import LISTING_STATUS_ENUM, ListingStatus, pg_enum
from app.models.mixins import IdMixin

if TYPE_CHECKING:
    from app.models.listing import Listing


class ListingSnapshot(IdMixin, Base):
    """Зліпок оголошення на момент, коли ми помітили зміну.

    Пишеться не на кожну перевірку, а лише коли щось із відстежуваних полів
    відрізняється від попереднього зліпка, — інакше таблиця росла б на
    десятки рядків за годину на кожне оголошення. Перший зліпок створюється
    разом із самим оголошенням, тож історія завжди має точку відліку.

    Це основа для сповіщень «змінилася ціна» / «змінився опис», а з
    `mileage_thou` — ще й для ряду пробігу на сторінці історії.

    ⚠️ **Ряд пробігу починається з дня, коли з'явилася колонка.** До неї зліпок
    пробігу не тримав, і відновити його заднім числом нема з чого: у старих
    рядках цього значення просто немає. Для всіх оголошень, відомих до
    міграції, ряд матиме рівно одну точку — і показувати це треба саме так, а
    не порожнім графіком, який читається як «пробіг не змінювався».
    """

    __tablename__ = "listing_snapshots"
    __table_args__ = (
        # Історія одного оголошення від найсвіжішого зліпка.
        Index(
            "ix_listing_snapshots_listing_id_captured_at", "listing_id", text("captured_at DESC")
        ),
    )

    listing_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("listings.id", ondelete="CASCADE"), nullable=False
    )
    captured_at: Mapped[datetime] = mapped_column(server_default=text("now()"), nullable=False)

    price: Mapped[Decimal | None]
    currency: Mapped[str | None] = mapped_column(String(3))
    title: Mapped[str | None]
    description: Mapped[str | None]
    #: Пробіг у **тисячах кілометрів** — рівно в тих одиницях, у яких його
    #: тримають обидва джерела (OLX `motor_mileage_thou` «116 тис.км.»,
    #: картка AUTO.RIA «258 тис. км»). Суфікс `_thou` у назві не окраса:
    #: сплутати тисячі з кілометрами означає помилитися в тисячу разів.
    #:
    #: 🔴 `NULL` і `0` — **різні відповіді**, і розрізняти їх обов'язково.
    #: `NULL` — «пробігу в оголошенні не було» (не-авто, або форма «без
    #: пробігу» в нових авто, де AUTO.RIA числа не друкує навмисно); `0` —
    #: «продавець вказав нульовий пробіг». Підставити нуль замість `NULL`
    #: означало б стверджувати виміряний нульовий пробіг там, де ми не знаємо
    #: нічого, — і намалювати в історії падіння, якого не було.
    #:
    #: `SmallInteger` вистачає з запасом: 32 767 тис. км — це 32,7 млн км.
    mileage_thou: Mapped[int | None] = mapped_column(SmallInteger)
    status: Mapped[ListingStatus] = mapped_column(
        pg_enum(ListingStatus, LISTING_STATUS_ENUM), nullable=False
    )

    listing: Mapped[Listing] = relationship(back_populates="snapshots")

    def __repr__(self) -> str:
        return f"<ListingSnapshot id={self.id} listing_id={self.listing_id} at={self.captured_at}>"
