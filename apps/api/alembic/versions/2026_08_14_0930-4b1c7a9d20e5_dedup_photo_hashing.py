"""Дедуплікація: черга хешування фото та індекс за продавцем

Колонки під дедуплікацію (`listing_photos.phash`, `listings.duplicate_of_id`,
`description_normalized`, `address_normalized`) створила початкова міграція —
тут з'являється лише те, чого бракує самій **роботі** з ними:

* `listing_photos.phash_attempts` / `phash_error` — черга хешування має
  пам'ятати, які картинки вже не вдалося прочитати. Без лічильника битий файл
  потрапляв би в кожен наступний прохід довіку;
* частковий індекс `ix_listing_photos_unhashed` — вибірка «кому ще потрібен
  хеш». З часом він стає майже порожнім: у ньому лишаються тільки свіжі фото
  й ті, що не похешуються ніколи;
* `ix_listings_seller_id` — найчастіший вид перепосту це те саме оголошення від
  того самого продавця, і пошук кандидатів починається саме з нього.

GIN-індексу за `address_normalized` тут навмисно **немає**: колонка не бере
участі в пошуку кандидатів. `map.lat/lon` в OLX розмиті до району, а сам рядок —
це «область, місто, район», під який у Києві підпадають десятки тисяч
оголошень. Локацію ми порівнюємо за `city_id`/`district_id` для вже знайдених
кандидатів, а індекс під незатребуваний пошук — це плата за кожен INSERT без
жодної вигоди.

Revision ID: 4b1c7a9d20e5
Revises: 822e28cc120a
Create Date: 2026-08-14 09:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4b1c7a9d20e5"
down_revision: str | None = "822e28cc120a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "listing_photos",
        sa.Column(
            "phash_attempts", sa.SmallInteger(), server_default=sa.text("0"), nullable=False
        ),
    )
    op.add_column("listing_photos", sa.Column("phash_error", sa.Text(), nullable=True))
    op.create_index(
        "ix_listing_photos_unhashed",
        "listing_photos",
        ["id"],
        unique=False,
        postgresql_where="phash IS NULL",
    )
    op.create_index(
        "ix_listings_seller_id",
        "listings",
        ["seller_id"],
        unique=False,
        postgresql_where="seller_id IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_index("ix_listings_seller_id", table_name="listings")
    op.drop_index("ix_listing_photos_unhashed", table_name="listing_photos")
    op.drop_column("listing_photos", "phash_error")
    op.drop_column("listing_photos", "phash_attempts")
