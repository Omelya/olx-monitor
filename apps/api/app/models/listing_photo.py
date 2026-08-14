"""Фотографії оголошення."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, SmallInteger, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.mixins import CreatedAtMixin, IdMixin

if TYPE_CHECKING:
    from app.models.listing import Listing


class ListingPhoto(IdMixin, CreatedAtMixin, Base):
    """Одне фото оголошення.

    `phash` — перцептивний хеш зображення, за яким дедуплікація ловить
    перепости з тими самими фото (`app/dedup/`). Рахує його окрема задача, тому
    хеш з'являється не одразу разом із рядком, а за кілька хвилин після нього.

    `phash_attempts` і `phash_error` існують рівно тому, що фото буває битим або
    недоступним. Без лічильника така картинка потрапляла б у кожен наступний
    прохід хешування довіку, а причина невдачі жила б тільки в логах.
    """

    __tablename__ = "listing_photos"
    __table_args__ = (
        # Порядок фото в межах оголошення унікальний; цей же індекс закриває
        # і звичайну вибірку «усі фото оголошення».
        UniqueConstraint("listing_id", "position", name="uq_listing_photos_listing_position"),
        # Перший, найдешевший прохід дедуплікації — точний збіг хешів.
        # Частковий: поки хеші не пораховані, колонка суцільний NULL.
        Index("ix_listing_photos_phash", "phash", postgresql_where="phash IS NOT NULL"),
        # Черга хешування. Теж частковий, і з часом він стає майже порожнім:
        # у ньому лишаються тільки фото, які ще не встигли похешуватися, і ті,
        # що не похешуються ніколи.
        Index("ix_listing_photos_unhashed", "id", postgresql_where="phash IS NULL"),
    )

    listing_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("listings.id", ondelete="CASCADE"), nullable=False
    )
    #: Посилання на CDN. OLX віддає шаблон із `{width}x{height}` — зберігаємо
    #: як є, підстановка розміру відбувається при показі.
    url: Mapped[str] = mapped_column(nullable=False)
    #: Порядковий номер фото в оголошенні, з нуля.
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 64-бітний перцептивний хеш (pHash/dHash).
    #:
    #: BIGINT, а не BIT(64): це рівно 8 байтів без varlena-заголовка,
    #: індексується звичайним btree (точний збіг — найчастіший запит),
    #: і бібліотеки на кшталт `imagehash` віддають саме ціле число.
    #: BIT(64) дав би оператор `#` (XOR) без приведення типів, але відстань
    #: Гемінга на PostgreSQL 16 і так рахується одним виразом:
    #: `bit_count(a::bit(64) # b::bit(64))`.
    #:
    #: Увага: BIGINT знаковий, тож хеші з одиницею в старшому біті треба
    #: писати як `value - 2**64 if value >= 2**63 else value`
    #: (`app/dedup/hashing.py`: `to_signed` / `to_unsigned`).
    phash: Mapped[int | None] = mapped_column(BigInteger)
    #: Скільки разів порахувати хеш не вдалося. Вичерпаний лічильник = «більше
    #: не пробуємо»; остаточні відмови (404, битий файл) вичерпують його одразу.
    phash_attempts: Mapped[int] = mapped_column(
        SmallInteger, server_default=text("0"), nullable=False
    )
    #: Текст останньої невдачі — щоб «чому ці двадцять фото без хеша» можна було
    #: подивитися в базі, а не шукати в логах тижневої давнини.
    phash_error: Mapped[str | None]

    listing: Mapped[Listing] = relationship(back_populates="photos")

    def __repr__(self) -> str:
        return f"<ListingPhoto id={self.id} listing_id={self.listing_id} pos={self.position}>"
