"""Індекс під щогодинну агрегацію цін: ix_listings_price_aggregation

Борг №34 §7.9, ґрунт під споживача М8. Щогодинна задача
(`app/services/price_aggregates.py`) вибирає «придатні до агрегації оголошення
за останні N днів» і без індексу читала всю таблицю: на 500k рядків
планувальник відкидав 491k, щоб залишити 9k, і робив це щогодини.

**Ключ — сира колонка `published_at`, хоч запит фільтрує за
`cast(published_at, Date)`.** Індексу по цьому виразу не існує в принципі:
приведення `timestamptz → date` залежить від часового поясу сесії, тобто воно
STABLE, а не IMMUTABLE, і Postgres відмовляє прямо — «functions in index
expression must be marked IMMUTABLE». Тому індекс лягає на колонку, а в запит
поруч із `cast(...)` додано надлишкові межі по самій колонці із запасом ±1
доба: планувальник бачить діапазон і бере індекс, а набір рядків лишається
той самий у будь-якому поясі (див. докстрінг `build_price_aggregates` і
`test_utc_range_hint_does_not_change_rows`).

**Частковий за трьома умовами тієї самої вибірки.** Рядок без ціни, без валюти
чи позначений дублікатом у неї не потрапляє ніколи. На вимірі (500k рядків,
12% без ціни, 3% без валюти, 8% дублікатів) частковий вийшов 8.5 МБ проти 11
МБ у повного — і, що важливіше, не оновлюється на рядках, яких агрегація все
одно не бачить.

⚠️ **Без `CONCURRENTLY` — свідомо.** `CREATE INDEX` бере `SHARE`-блокування:
читання йдуть, запис у `listings` на час побудови стає. `CONCURRENTLY` цього б
уникнув, але не працює всередині транзакції, а Alembic тут виконує міграції
саме в транзакції; вимкнути її означало б лишити міграцію, яка при збої падає
в стан `INVALID`-індексу, що доводиться прибирати руками. Обсяг цієї таблиці —
сотні тисяч рядків, а не десятки мільйонів (рядок живе 14 днів до архіву й 90
до видалення, `app/services/lifecycle.py`), тож побудова — це секунди, і
короткої паузи в запису фетчера тут дешевше, ніж ручний розбір після збою.
Якщо таблиця колись виросте на порядки — цю міграцію треба буде переписати на
`CONCURRENTLY` з `autocommit_block()`.

**Head на момент написання — `c7e2b419a83d`** (сховище агрегатів). Паралельні
задачі №32/№33 цієї ж хвилі теж можуть додати міграцію; хто інтегрується
другим, перебазовує свою. Спільних об'єктів немає: тут лише новий індекс на
`listings`.

Revision ID: d8c1f5a63b29
Revises: c7e2b419a83d
Create Date: 2026-09-04 18:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "d8c1f5a63b29"
down_revision: str | None = "c7e2b419a83d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_listings_price_aggregation",
        "listings",
        ["published_at"],
        unique=False,
        postgresql_where="price IS NOT NULL AND currency IS NOT NULL AND duplicate_of_id IS NULL",
    )


def downgrade() -> None:
    op.drop_index("ix_listings_price_aggregation", table_name="listings")
