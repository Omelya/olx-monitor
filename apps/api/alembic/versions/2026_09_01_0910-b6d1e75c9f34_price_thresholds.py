"""Пороги ціни як налаштування: listing_watches.target_price, filters.price_drop_min_*

Чотири нові колонки в двох таблицях, усі **nullable**, жодного `NOT NULL` і
жодного `server_default`. Нічого наявного міграція не чіпає: ні даних, ні
індексів, ні констрейнтів.

**Чому nullable, а не `NOT NULL DEFAULT`.** Це головне рішення цієї міграції, і
воно ж — умова сумісності. `NULL` тут означає не «нуль» і не «вимкнено», а «як
було»:

* `filters.price_drop_min_percent`/`price_drop_min_amount` порожні — діють
  дефолти сервісу (`app/core/config.py`), тобто ті самі 5 % і 500 ₴ на всіх;
* `listing_watches.target_price` порожня — цільової ціни немає, і стеження
  сповіщає про будь-яку зміну ціни рівно як до цієї міграції.

Записати дефолт у колонку було б гірше **не** через місце в таблиці, а через
зміст: наявні фільтри отримали б число, скопійоване в день міграції, і зміна
порога сервісу перестала б на них діяти — мовчки, бо різниці «я не налаштовував»
і «я налаштував рівно як усі» в даних більше не було б. Порожня колонка цю
різницю зберігає.

**Чому `numeric`, а не `float`.** Обидва пороги порівнюються з цінами
(`numeric(14,2)`), і рахувати їх у подвійній точності означало б вирішувати долю
сповіщення бітом округлення. Точність відсотка — `numeric(5,2)`: до 100.00 з
двома знаками, тобто «10 %» і «7.5 %» пишуться точно, а «5000 %» не пишеться
взагалі.

**Чому в стеження валюта окремою колонкою.** «Нижче 20 000 ₴» не має сенсу для
оголошення в доларах, а валюту оголошення продавець цілком може перевиставити
(і в нас це окремий, свідомо оброблений випадок — див. `price_event_key()`).
Без власної валюти поріг мовчки змінив би зміст з 20 000 ₴ на 20 000 $. Тому
пара `(target_price, target_currency)` тримається `CHECK`-ом: обидві порожні або
обидві заповнені. Третього стану немає — інакше кожен читач порога мусив би сам
вирішувати, що робити з числом без валюти.

`CHECK`-и на діапазон (відсоток у (0, 100], сума й ціль > 0) стоять поруч із
даними навмисно: нуль тут не «вимкнути поріг», а сміття — поріг 0 % пропускав би
будь-яке падіння разом із похибкою округлення, тобто перетворював би фільтр на
джерело спаму. Валідація на рівні API повторює ті самі межі, щоб людина
отримувала 422, а не 500 від бази.

`Revises` — `c3b8f4e10a95` (голова після хвилі 3). У цій хвилі це **єдина** нова
міграція, і саме тому: хвиля 1 дала дві паралельні голови, на яких
`alembic upgrade head` падає, не обираючи між ними.

Revision ID: b6d1e75c9f34
Revises: c3b8f4e10a95
Create Date: 2026-09-01 09:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b6d1e75c9f34"
down_revision: str | None = "c3b8f4e10a95"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("filters", sa.Column("price_drop_min_percent", sa.Numeric(5, 2), nullable=True))
    op.add_column("filters", sa.Column("price_drop_min_amount", sa.Numeric(14, 2), nullable=True))
    op.create_check_constraint(
        "price_drop_min_percent_range",
        "filters",
        "price_drop_min_percent IS NULL "
        "OR (price_drop_min_percent > 0 AND price_drop_min_percent <= 100)",
    )
    op.create_check_constraint(
        "price_drop_min_amount_positive",
        "filters",
        "price_drop_min_amount IS NULL OR price_drop_min_amount > 0",
    )

    op.add_column(
        "listing_watches", sa.Column("target_price", sa.Numeric(14, 2), nullable=True)
    )
    op.add_column(
        "listing_watches", sa.Column("target_currency", sa.String(length=3), nullable=True)
    )
    op.create_check_constraint(
        "target_price_currency_together",
        "listing_watches",
        "(target_price IS NULL) = (target_currency IS NULL)",
    )
    op.create_check_constraint(
        "target_price_positive",
        "listing_watches",
        "target_price IS NULL OR target_price > 0",
    )


def downgrade() -> None:
    op.drop_constraint("target_price_positive", "listing_watches", type_="check")
    op.drop_constraint("target_price_currency_together", "listing_watches", type_="check")
    op.drop_column("listing_watches", "target_currency")
    op.drop_column("listing_watches", "target_price")

    op.drop_constraint("price_drop_min_amount_positive", "filters", type_="check")
    op.drop_constraint("price_drop_min_percent_range", "filters", type_="check")
    op.drop_column("filters", "price_drop_min_amount")
    op.drop_column("filters", "price_drop_min_percent")
