"""Зв'язок «фільтр знайшов оголошення»."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.mixins import IdMixin

if TYPE_CHECKING:
    from app.models.filter import Filter
    from app.models.listing import Listing


class FilterMatch(IdMixin, Base):
    """Яке оголошення яким фільтром знайдено і коли.

    Окрема таблиця потрібна тому, що `listings` дедупльовані глобально: одне
    оголошення легко підходить під фільтри кількох різних користувачів, і
    «чиє» воно — питання без відповіді без цього зв'язку.

    Унікальність `(filter_id, listing_id)` робить повторний прохід воркера
    ідемпотентним: `INSERT ... ON CONFLICT DO NOTHING` сам відсіює те, що
    фільтр уже бачив, і кількість вставлених рядків = кількість новинок.
    """

    __tablename__ = "filter_matches"
    __table_args__ = (
        UniqueConstraint("filter_id", "listing_id", name="uq_filter_matches_filter_listing"),
        # Стрічка одного фільтра: найсвіжіші знахідки згори.
        Index("ix_filter_matches_filter_id_matched_at", "filter_id", text("matched_at DESC")),
        # Зворотний бік: які фільтри зачепило це оголошення.
        Index("ix_filter_matches_listing_id", "listing_id"),
    )

    filter_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("filters.id", ondelete="CASCADE"), nullable=False
    )
    listing_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("listings.id", ondelete="CASCADE"), nullable=False
    )
    matched_at: Mapped[datetime] = mapped_column(server_default=text("now()"), nullable=False)

    filter: Mapped[Filter] = relationship(back_populates="matches")
    listing: Mapped[Listing] = relationship(back_populates="matches")

    def __repr__(self) -> str:
        return f"<FilterMatch filter_id={self.filter_id} listing_id={self.listing_id}>"
