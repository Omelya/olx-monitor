"""Сховище цінових агрегатів: таблиця price_aggregates

Місія М8. Оголошення живуть у базі скінченно — до бази потрапляє лише свіжіше
за `LISTING_MAX_AGE_DAYS`, а звідти рядок їде в архів через
`LISTING_ARCHIVE_AFTER_DAYS` і видаляється через `LISTING_DELETE_AFTER_DAYS`.
Разом із рядком зникає ціна, що в ньому стояла, тож «медіана по цій категорії»
у вузькій категорії рахувалася по одиницях живих оголошень. Ця таблиця —
пам'ять про ціни, яка переживає самі оголошення (строк —
`PRICE_AGGREGATE_RETENTION_DAYS`, рік за замовчуванням).

Одна нова таблиця й нічого більше: жодної колонки, жодного індексу, жодного
рядка в наявних таблицях міграція не чіпає. Наповнює її щогодинна задача beat
(`app/tasks/price_aggregates.py`), а не міграція: на порожній базі наповнювати
нічого, а на живій це робота на хвилини, якої в міграції бути не повинно.

🔴 **У таблиці немає і не може бути персональних даних — це і є причина, з
якої їй дозволено жити рік.** Ключ — категорія, місцевість із довідника OLX і
дата; єдина не-ключова колонка — лічильник. Жодного FK на `listings`,
`users` чи `filters` тут немає **навмисно**: FK на оголошення зробив би рядок
вказівником на конкретну людину рівно тією мірою, якою ним є саме оголошення,
і вся конструкція строку зберігання розсипалася б (§12.1 `docs/competitors.md`).
Відсутність такої колонки стереже `tests/test_price_aggregates_privacy.py`.

⚠️ **Гео — це `city_id`/`region_id`, а не `latitude`/`longitude`.** OLX
округлює координати до району, але округлена точка на карті лишається точкою
на карті; потрібна ж категорія місцевості, і ідентифікатор міста з довідника
таким і є.

**Ціна лежить у вигляді номера кошика гістограми, а не як перцентилі.**
Перцентилі не складаються — медіану за місяць не дістати з тридцяти денних
медіан, — а кошики складаються звичайним `SUM` за номером. Межі кошиків
логарифмічні й зафіксовані в коді (`app/services/price_aggregates.py`), тому в
рядку лежить лише номер: тримати копію тієї самої константи в мільйонах рядків
немає сенсу.

**`Revises` вказує на `a2f6b91d7c48`** — голову після першої хвилі (`users.plan`).
Паралельна задача М9 цієї ж хвилі може додати свою міграцію; хто інтегрується
другим, перебазовує свою на актуальну голову. Спільних об'єктів у них немає:
та працює з `filters`/`users`, ця створює нову таблицю з нуля.

Revision ID: c7e2b419a83d
Revises: a2f6b91d7c48
Create Date: 2026-09-04 16:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7e2b419a83d"
down_revision: str | None = "a2f6b91d7c48"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "price_aggregates",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        # ── ключ: категорія + гео. Nullable, бо в самих оголошеннях ці поля
        # nullable: втрачати ціни без категорії не хочеться, а NULL тут — це
        # власний ключ («без категорії»), а не «будь-яка категорія».
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column("region_id", sa.Integer(), nullable=True),
        sa.Column("city_id", sa.Integer(), nullable=True),
        # ── ключ: розріз усередині ключа.
        sa.Column("currency", sa.String(length=3), nullable=False),
        # DATE, а не timestamptz: це ключ агрегації, і час доби в ньому був би
        # брехнею про точність.
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("bucket", sa.SmallInteger(), nullable=False),
        # ── єдине число.
        sa.Column("listings", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_aggregates")),
        # 🔴 Носій ідемпотентності з §2 задачі: повторний прохід за ту саму дату
        # не додає рядків, а переписує наявні (`ON CONFLICT DO UPDATE`), тож
        # числа не подвоюються.
        sa.UniqueConstraint(
            "category_id",
            "region_id",
            "city_id",
            "currency",
            "day",
            "bucket",
            name="uq_price_aggregates_key",
        ),
    )
    # Вибірка читача «цей ключ за останні N днів» і, тією самою колонкою,
    # прибирання простроченого за строком зберігання.
    op.create_index("ix_price_aggregates_day", "price_aggregates", ["day"], unique=False)
    # Вибірка бенчмарку: розподіл категорії в місті за вікно дат.
    op.create_index(
        "ix_price_aggregates_category_id_city_id_day",
        "price_aggregates",
        ["category_id", "city_id", "day"],
        unique=False,
    )


def downgrade() -> None:
    # Відкат втрачає всю накопичену історію цін безповоротно: перезібрати її з
    # `listings` не вийде — оголошень тих днів у базі вже немає, у тому й був
    # сенс таблиці. Індекси зникають разом із таблицею.
    op.drop_table("price_aggregates")
