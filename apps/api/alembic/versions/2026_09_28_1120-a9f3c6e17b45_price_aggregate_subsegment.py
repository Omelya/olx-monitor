"""Підсегмент у ключі цінового агрегату: price_aggregates.subsegment

Місія М8, хвиля 4. До цієї міграції ключ агрегату був «категорія + гео + дата»,
де категорія — це `listings.category_id`. Для авто там лежить **марка** (973
BMW, 1037 Kia — 96 прямих дітей 108), тож усі моделі марки рахувалися одним
сегментом: ціна Ceed порівнювалася з ціною Sportage, Golf — з Touareg
(×2,15 на тому самому році). Колонка `subsegment` робить ключ тоншим; значення
складає `app/services/price_subsegments.py` з `listings.raw->'params'`.

**Одна nullable-колонка, а не колонка на атрибут.** Атрибути в категорій різні,
і окрема колонка під кожен означала б міграцію на кожну нову категорію. Тут
лежить уже складений ключ (`model=3-series;year=2012-2013`), а що в нього
входить — вирішує конфіг у коді.

🔴 **Старі рядки видаляються, а не мігруються — і це головне рішення тут.**
Спокусливо лишити їх із `subsegment IS NULL`, але сьогоднішній рядок означає
«**всі моделі марки разом**», а `NULL` після зміни ключа означає «**модель
невідома**». Це різні речі, і відрізнити їх постфактум **неможливо**: у рядку
лежить лічильник, а не перелік оголошень, з яких він зібрався. Змішавши їх, ми
б назавжди отруїли сегмент «модель невідома» числами з усієї марки — тихо, бо
числа лишаються правдоподібними.

Видалення безпечне рівно тому, що `build_price_aggregates()` **ідемпотентна** і
перечитує дані з `listings`, а не доливає до наявного: найближчий прохід
(щогодинний beat, `app/tasks/price_aggregates.py`) перебудує вікно
`PRICE_AGGREGATE_BACKFILL_DAYS` з нуля. Дані для цього вже в базі —
`RAW_KEPT_KEYS` тримає `params` у `raw` цілком, тож **повторний набір з OLX не
потрібен**.

⚠️ **Що саме втрачається.** Рядки, старші за вікно перебудови, не повернуться:
оголошень, з яких вони зібрані, у базі вже немає. Це усвідомлена ціна — див.
вище, чому альтернатива (лишити їх) гірша за втрату. На момент міграції
історії накопичено менше за строк зберігання, тож ідеться про дні, а не про рік.

**`ON CONFLICT` таргетить ім'я констрейнта** (`uq_price_aggregates_key`,
`app/services/price_aggregates.py`), а не перелік колонок, тож зміна його
складу код не ламає — ім'я лишається тим самим.

Revision ID: a9f3c6e17b45
Revises: e7c4d1a95b28
Create Date: 2026-09-28 11:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9f3c6e17b45"
down_revision: str | None = "e7c4d1a95b28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Ім'я лишається тим самим — на нього таргетить `ON CONFLICT` у коді.
_CONSTRAINT = "uq_price_aggregates_key"
#: Склад ключа до і після. Порядок колонок той самий, що в моделі.
_OLD_KEY = ("category_id", "region_id", "city_id", "currency", "day", "bucket")
_NEW_KEY = ("category_id", "region_id", "city_id", "subsegment", "currency", "day", "bucket")


def upgrade() -> None:
    # 🔴 Спершу видалити, потім міняти ключ. Саме в такому порядку: рядки
    # старого ключа означають інше, ніж означатимуть рядки нового (див.
    # докстрінг), а на порожній таблиці зміна констрейнта не може впертися в
    # дублікати.
    op.execute(sa.text("DELETE FROM price_aggregates"))

    op.add_column("price_aggregates", sa.Column("subsegment", sa.String(length=128), nullable=True))
    op.drop_constraint(_CONSTRAINT, "price_aggregates", type_="unique")
    # 🔴 `NULLS NOT DISTINCT` — не прикраса, а умова працездатності
    # `ON CONFLICT`. За замовчуванням Postgres вважає два `NULL` у UNIQUE
    # **різними**, тобто рядок із `subsegment IS NULL` ніколи не конфліктує сам
    # із собою: повторний прохід не переписував би його, а додавав другий такий
    # самий — і лічильники подвоювалися б з кожним проходом. Саме це й ловить
    # `test_rerun_does_not_add_rows`.
    #
    # ⚠️ Раніше проблеми не було лише випадково: `category_id`/`region_id`/
    # `city_id` теж nullable, але на практиці заповнені. Для `subsegment`
    # `NULL` — **штатне й найчастіше** значення (будь-яка категорія без
    # конфіга), тож покладатися на це більше не можна.
    #
    # Заразом це лагодить ту саму діру й для гео: оголошення без міста тепер
    # теж має рівно один рядок агрегату, а не новий на кожен прохід.
    #
    # Синтаксис вимагає Postgres ≥ 15 (`docker-compose.yml` — 16).
    op.execute(
        sa.text(
            f"ALTER TABLE price_aggregates ADD CONSTRAINT {_CONSTRAINT} "
            f"UNIQUE NULLS NOT DISTINCT ({', '.join(_NEW_KEY)})"
        )
    )


def downgrade() -> None:
    # Симетрично: без колонки `subsegment` рядки нового ключа знову стають
    # невідрізненними один від одного (дві моделі однієї марки — це два рядки
    # з однаковим старим ключем), тож лишати їх не можна — старий унікальний
    # індекс на них просто не зібрався б.
    op.execute(sa.text("DELETE FROM price_aggregates"))

    op.drop_constraint(_CONSTRAINT, "price_aggregates", type_="unique")
    # Назад — теж `NULLS NOT DISTINCT`: до цієї міграції констрейнт був
    # звичайним UNIQUE, але його поведінка на NULL-гео була помилкою, а не
    # рішенням (див. `upgrade`). Відкочувати баг разом зі схемою немає навіщо.
    op.execute(
        sa.text(
            f"ALTER TABLE price_aggregates ADD CONSTRAINT {_CONSTRAINT} "
            f"UNIQUE NULLS NOT DISTINCT ({', '.join(_OLD_KEY)})"
        )
    )
    op.drop_column("price_aggregates", "subsegment")
