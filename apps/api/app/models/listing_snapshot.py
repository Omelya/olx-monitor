"""Історія змін оголошення."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, ForeignKey, Index, String, text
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

    Це основа для сповіщень «змінилася ціна» / «змінився опис».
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
    status: Mapped[ListingStatus] = mapped_column(
        pg_enum(ListingStatus, LISTING_STATUS_ENUM), nullable=False
    )

    listing: Mapped[Listing] = relationship(back_populates="snapshots")

    def __repr__(self) -> str:
        return f"<ListingSnapshot id={self.id} listing_id={self.listing_id} at={self.captured_at}>"
