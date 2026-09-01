"""Архів оголошень: значення `archived` у `listing_status` і колонка `archived_at`

Місія #69, роадмап 7.18 (рішення 5, пункт Б) і §12.1 `docs/competitors.md`.

До цієї міграції з `listings` **не видалялося нічого й ніколи**: оголошення,
знайдене торік, лежало б у базі й через десять років — разом із `seller_name`,
який дописується кожним проходом опитування. Тепер у рядка є життєвий цикл::

    active ──(410 від OLX)─→ removed ──(+2 тижні)─→ archived ──(+3 міс.)─→ DELETE
       ↑                                               │
       └───────────(оголошення повернулось в OLX)──────┘

⚠️ **`listing_max_age_days` — це не про це.** Та настройка обмежує свіжість
видачі (які оголошення фетчер бере з OLX), а не строк життя рядка. Строки
життєвого циклу — `LISTING_ARCHIVE_AFTER_DAYS` і `LISTING_DELETE_AFTER_DAYS`.

**Схема цієї зміни — рівно два кроки:** нове значення в наявному типі й одна
nullable-колонка. Сам перехід (і вичищення персональних даних разом із ним)
робить прибиральник у beat, а не міграція: рядків із `removed_at`, старшим за
два тижні, на живій базі може бути скільки завгодно, і переписувати їх усі
однією транзакцією тут означало б тримати `listings` під замком невідомо
скільки. Прибиральник візьме їх пачками за бюджетом
(`app/services/lifecycle.py`), і перший же прохід beat дожене накопичене.

⚠️ **`archived_at` — окрема колонка, а не перевикористаний `removed_at`.** Це
дві різні дати: коли оголошення зникло з OLX і коли ми його сховали. Роадмап
просив саме цього розрізнення, і без нього не порахувати ні строку до архіву
(від `removed_at`), ні строку до видалення (від `archived_at`).

⚠️ **`ALTER TYPE ... ADD VALUE` і транзакція.** З PostgreSQL 12 додати значення
всередині транзакції можна, а от **використати** його в тій самій транзакції —
ні (`unsafe use of new value ... of enum type`). Alembic катає міграцію саме в
транзакції, тож `UPDATE ... SET status = 'archived'` або літерал у частковому
індексі тут упали б. Нижче нового значення немає ніде: `upgrade()` — це `ADD
VALUE` плюс `ADD COLUMN` плюс індекс, який значення не згадує. Точнісінько та
сама конструкція, що в `c3b8f4e10a95` і `d4a91f7c3e26`; `IF NOT EXISTS` — з
тієї ж причини: після чесного `downgrade` тип перестворюється без цього
значення, а після незавершеного прогону воно вже може бути на місці.

**Індекс під вибірку прибиральника — окремий, попри наявний
`ix_listings_status_last_seen_at`.** Той побудований на `(status,
last_seen_at)`, а обидва кроки прибиральника шукають не за `last_seen_at`:
дозріле для архіву — це `(status='removed', removed_at < …)`, прострочене для
видалення — `(status='archived', archived_at < …)`. Одного складеного індексу
на обидва кроки не виходить: колонки різні. Тому один індекс на два кроки
через `COALESCE` теж не годиться — беремо `(status, removed_at)` і
`(status, archived_at)` частковими, щоб не платити за рядки, яких у вибірці
не буває (в `active` обидві дати порожні, а таких рядків переважна більшість).

⚠️ **`downgrade` односторонній щодо даних — і це навмисно.** `ALTER TYPE ...
DROP VALUE` у PostgreSQL не існує: прибрати значення можна лише перестворенням
типу, а це означає переписати обидві колонки, що на ньому сидять
(`listings.status` і `listing_snapshots.status`), під `ACCESS EXCLUSIVE`. Ми
йдемо саме цим шляхом, а не лишаємо мовчазний `pass`: інакше цикл «відкотили →
накотили» падав би на `ADD VALUE` для вже наявного значення.

Ціна чесного відкату — **архівні оголошення повертаються в `removed`**. Це
втрата позначки, а не даних: вичищені при архівуванні `seller_name` і `raw`
відкат не відновлює (їх немає де взяти — та сама доктрина, що в
`f5a3c8e0d217`), тож після відкату такий рядок виглядає як звичайне зняте
оголошення без імені продавця. Саме тому переносимо їх у `removed`, а не
видаляємо: рядок з історією цінний, а позначка архіву — ні.

Revision ID: d9f4a2b81c60
Revises: b6d1e75c9f34
Create Date: 2026-09-01 12:40:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d9f4a2b81c60"
down_revision: str | None = "b6d1e75c9f34"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Ім'я типу продубльовано навмисно — знімок `LISTING_STATUS_ENUM` на момент
#: міграції, а не імпорт із `app.`: застиглий крок історії не повинен
#: змінюватися разом із застосунком (та сама доктрина, що в `f5a3c8e0d217`).
ENUM_NAME = "listing_status"

#: Нове значення.
NEW_VALUE = "archived"

#: Значення, з якими тип жив до цієї міграції, — потрібні саме `downgrade`.
OLD_VALUES = ("active", "removed", "unknown")

#: Куди переїжджають архівні рядки при відкаті — у старому типі це найближче
#: за змістом значення: оголошення справді зняте з OLX.
DOWNGRADE_VALUE = "removed"

#: Колонки, що сидять на цьому типі. Обидві доводиться переписувати при
#: відкаті; список має бути повним — пропущена колонка означає `DROP TYPE`,
#: який упаде на залежності.
ENUM_COLUMNS = (
    ("listings", "status"),
    ("listing_snapshots", "status"),
)

#: Вибірка «дозріло для архіву»: зняті, у яких `removed_at` старший за строк.
ARCHIVE_INDEX = "ix_listings_status_removed_at"
#: Вибірка «прострочене для видалення»: архівні, у яких вийшов строк.
DELETE_INDEX = "ix_listings_status_archived_at"


def upgrade() -> None:
    op.execute(f"ALTER TYPE {ENUM_NAME} ADD VALUE IF NOT EXISTS '{NEW_VALUE}'")
    # `timezone=True` — як у `removed_at` і решти дат схеми (`app/models/base.py`
    # відображає `datetime` саме так). Наївний timestamp тут мовчки псував би
    # порівняння зі строком, який прибиральник рахує в UTC.
    op.add_column("listings", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    # Часткові: рядок без відповідної дати у вибірку прибиральника не потрапляє
    # ніколи, а таких (усі `active`) — переважна більшість таблиці.
    op.create_index(
        ARCHIVE_INDEX,
        "listings",
        ["status", "removed_at"],
        postgresql_where=sa.text("removed_at IS NOT NULL"),
    )
    op.create_index(
        DELETE_INDEX,
        "listings",
        ["status", "archived_at"],
        postgresql_where=sa.text("archived_at IS NOT NULL"),
    )


def downgrade() -> None:
    """Перестворити тип без `archived`, повернувши архівні рядки в `removed`.

    Вичищені при архівуванні персональні дані не відновлюються — їх немає де
    взяти. Подробиці й мотивація — у докстрінгу модуля.
    """
    op.drop_index(DELETE_INDEX, table_name="listings")
    op.drop_index(ARCHIVE_INDEX, table_name="listings")
    op.drop_column("listings", "archived_at")

    # Доки рядки посилаються на значення, тип не перестворити.
    for table, column in ENUM_COLUMNS:
        op.execute(
            f"UPDATE {table} SET {column} = '{DOWNGRADE_VALUE}' WHERE {column} = '{NEW_VALUE}'"
        )

    old_values = ", ".join(f"'{value}'" for value in OLD_VALUES)
    op.execute(f"CREATE TYPE {ENUM_NAME}__old AS ENUM ({old_values})")
    # ⚠️ Дефолт знімається перед зміною типу і повертається після: інакше
    # `ALTER COLUMN ... TYPE` спіткнеться об `DEFAULT 'active'::listing_status`,
    # який усе ще типізований старим типом. `listing_snapshots.status` дефолту
    # не має, тож знімати там нічого.
    op.execute("ALTER TABLE listings ALTER COLUMN status DROP DEFAULT")
    for table, column in ENUM_COLUMNS:
        op.execute(
            f"ALTER TABLE {table} ALTER COLUMN {column} "
            f"TYPE {ENUM_NAME}__old USING {column}::text::{ENUM_NAME}__old"
        )
    op.execute(f"DROP TYPE {ENUM_NAME}")
    op.execute(f"ALTER TYPE {ENUM_NAME}__old RENAME TO {ENUM_NAME}")
    op.execute("ALTER TABLE listings ALTER COLUMN status SET DEFAULT 'active'")
