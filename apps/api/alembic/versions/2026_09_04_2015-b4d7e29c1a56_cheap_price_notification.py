"""Тип події «ціна нижча за типову»

Додає в `notification_type` єдине значення — `cheap_price`. Схема більше ніде
не змінюється, і це головне, що варто знати про цю міграцію: подія лягає в
**наявну** форму таблиці `notifications`, а не поруч із нею.

**Чому нових індексів немає.** Ключ ідемпотентності нової події —
`(filter_id, listing_id, type, event_key)`, тобто рівно наявний
`uq_notifications_event`. Джерело події — фільтр, тож частковий предикат цього
індексу (`WHERE filter_id IS NOT NULL`) її накриває. Заводити свій індекс під
новий тип означало б розмножити механізм, який уже працює: `type` і так
частина ключа, і саме тому типів у таблиці може бути скільки завгодно без
жодної зміни схеми.

**Чому немає колонок під поріг.** Поріг — константа сервісу
(`app/services/cheap_price.py`, `CHEAP_MIN_DISCOUNT`), виведена зі шкали
цінових кошиків, а не з чиїхось уподобань. Пофільтрове налаштування, як у
`price_drop`, з'явиться колонкою тоді, коли з'явиться потреба, — а не наперед.

⚠️ **`ALTER TYPE ... ADD VALUE` і транзакція.** З PostgreSQL 12 додати значення
всередині транзакції можна, а от **використати** його в тій самій транзакції —
ні (`unsafe use of new value ... of enum type`). Alembic виконує міграцію в
транзакції, тож `INSERT`/`UPDATE`/літерал у CHECK з `cheap_price` тут упав би.
Бекфілу не потрібно (нових рядків міграція не пише), і нижче значення ніде не
згадується, крім самого `ADD VALUE`, — тому проходить і на чистій базі, і на
базі з даними. `IF NOT EXISTS` робить крок повторюваним.

⚠️ **`downgrade` видаляє події цього типу — і це навмисно.** `ALTER TYPE ...
DROP VALUE` у PostgreSQL не існує: прибрати значення можна лише перестворенням
типу, а колонка `notifications.type` не приведеться до типу без `cheap_price`,
поки такі рядки в ній є. Мовчазний `pass` замість цього був би гіршим: цикл
«відкотили → накотили» проходить, а наступна людина побачила б у базі значення,
якого немає в типі. Рівно той самий шлях, що в `d4a91f7c3e26`.

Revision ID: b4d7e29c1a56
Revises: d8c1f5a63b29
Create Date: 2026-09-04 20:15:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "b4d7e29c1a56"
down_revision: str | None = "d8c1f5a63b29"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: Значення, яке додає ця міграція.
NEW_NOTIFICATION_TYPE = "cheap_price"

#: Значення, які були до неї, — у тому порядку, у якому лежать у типі.
#: Потрібні `downgrade`-у, щоб перестворити тип без нового члена.
OLD_NOTIFICATION_TYPES = (
    "new_listing",
    "price_drop",
    "price_change",
    "content_change",
    "listing_removed",
    "listing_restored",
)


def upgrade() -> None:
    op.execute(f"ALTER TYPE notification_type ADD VALUE IF NOT EXISTS '{NEW_NOTIFICATION_TYPE}'")


def downgrade() -> None:
    # Події нового типу треба прибрати явно: у старому типі їм немає де жити,
    # а приведення колонки на них спіткнулося б.
    op.execute(f"DELETE FROM notifications WHERE type = '{NEW_NOTIFICATION_TYPE}'")

    # `DROP VALUE` не існує, тож тип перестворюється: новий тип поруч → колонка
    # переїжджає на нього → старий зникає → новий перейменовується назад.
    old_values = ", ".join(f"'{value}'" for value in OLD_NOTIFICATION_TYPES)
    op.execute(f"CREATE TYPE notification_type__old AS ENUM ({old_values})")
    op.execute("ALTER TABLE notifications ALTER COLUMN type DROP DEFAULT")
    op.execute(
        "ALTER TABLE notifications ALTER COLUMN type TYPE notification_type__old "
        "USING type::text::notification_type__old"
    )
    op.execute("DROP TYPE notification_type")
    op.execute("ALTER TYPE notification_type__old RENAME TO notification_type")
    op.execute("ALTER TABLE notifications ALTER COLUMN type SET DEFAULT 'new_listing'")
