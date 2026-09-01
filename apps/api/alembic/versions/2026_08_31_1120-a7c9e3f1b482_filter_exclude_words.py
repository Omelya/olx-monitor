"""Виключні слова фільтра: колонка filters.exclude_words

Одна нова колонка — `text[]`, `NOT NULL`, `DEFAULT '{}'`. Нічого наявного
міграція не чіпає: ні даних, ні індексів, ні констрейнтів.

**Чому окрема колонка, а не ключ у `params`.** Усе, що лежить у `filters.params`,
їде в запит до OLX (`app/olx/params.py`). Виключних слів у їхньому API немає
взагалі, і спроба віддати їх назовні поверне 400 — тому цей параметр наш, а не
їхній, і жити в спільному мішку параметрів пошуку він не має права навіть
випадково. Відсів іде вже по отриманій видачі (`app/services/exclusions.py`).

**Чому `text[]`, а не JSONB.** `params` — JSONB, бо його форма ще змінюється
разом із розвідкою OLX. Тут форма відома й фіксована: список коротких рядків.
Масив дає це структурно, без `jsonb_typeof(...) = 'array'` поверх.

**Чому `NOT NULL DEFAULT '{}'`, а не nullable.** «Нічого не виключаємо» має
бути рівно одним станом, інакше кожне місце відсіву мусило б розрізняти `NULL`
і порожній масив. Дефолт на рівні БД робить `ADD COLUMN` безпечним і для
наявних рядків: Postgres 11+ не переписує таблицю під сталий дефолт.

`Revises` — `f2a6d0c48b31` (голова після хвилі 1). У цій хвилі це єдина нова
міграція саме тому, що попередня хвиля дала дві паралельні й отримала дві
голови, на яких `alembic upgrade head` падає, не обираючи між ними.

Revision ID: a7c9e3f1b482
Revises: f2a6d0c48b31
Create Date: 2026-08-31 11:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a7c9e3f1b482"
down_revision: str | None = "f2a6d0c48b31"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "filters",
        sa.Column(
            "exclude_words",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("filters", "exclude_words")
