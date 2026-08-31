"""Додати `webhook` у enum `notification_channel_type`

Місія М5 роадмапу: вебхук як четвертий канал доставки. Уся схема цієї зміни —
рівно одне нове значення в наявному типі: адреса й секрет лягають у
`notification_channels.config` (JSONB), як і конфіг решти каналів, тож жодної
нової колонки й таблиці тут немає й бути не повинно.

`telegram`, `email` і `webpush` свого часу завели наперед саме для того, щоб
уникнути цього DDL (`app/models/enums.py`). Прийом працює для значень, які
видно на момент проєктування схеми; на четвертому каналі запас скінчився.

⚠️ **`ALTER TYPE ... ADD VALUE` і транзакція.** З PostgreSQL 12 додати
значення всередині транзакції можна, а от **використати** його в тій самій
транзакції — ні (`unsafe use of new value ... of enum type`). Alembic катає
міграцію саме в транзакції, тож будь-який `INSERT`/`UPDATE`/літерал у CHECK з
`'webhook'` тут упав би. Нижче нового значення немає ніде: міграція нічого не
пише й не читає, а `upgrade()` складається з одного рядка — тому проходить і
на чистій базі, і на базі з даними. Точнісінько та сама конструкція, що в
`d4a91f7c3e26`, і `IF NOT EXISTS` тут із тієї ж причини: після чесного
`downgrade` тип перестворюється без цього значення, а після незавершеного
прогону воно вже може бути на місці.

⚠️ **`downgrade` односторонній щодо даних — і це навмисно.** `ALTER TYPE ...
DROP VALUE` у PostgreSQL не існує: прибрати значення можна лише перестворенням
типу, а це означає переписати обидві колонки, що на ньому сидять
(`notification_channels.type` і `notification_deliveries.channel_type`), під
`ACCESS EXCLUSIVE`. Ми йдемо саме цим шляхом, а не лишаємо мовчазний `pass`:
інакше цикл «відкотили → накотили» падав би на `ADD VALUE` для вже наявного
значення, і наступна людина напоролася б на це в найгірший момент — рівно те
міркування, що описане в `d4a91f7c3e26`.

Ціна чесного відкату — **видалення каналів-вебхуків разом з їхніми
секретами**: у старій схемі їм немає де жити. Секрет після цього не
відновлюється нізвідки (другої копії ми не тримаємо — та сама доктрина, що в
`f5a3c8e0d217`), тож повторне `upgrade` поверне тип, але не канали: людям
доведеться підключити вебхук заново й прописати новий секрет у приймачі.
`DELETE` тут явний і стоїть першим кроком.

`notification_deliveries.channel_type` при цьому не видаляється, а
**занулюється**: колонка nullable саме для випадку «доставка, за якою вже
немає живого каналу» (`6c3f1a84be07`), і викидати рядок історії доставки через
відкат типу було б гірше, ніж втратити позначку каналу в ньому.

Revision ID: c3b8f4e10a95
Revises: a7c9e3f1b482
Create Date: 2026-08-31 18:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "c3b8f4e10a95"
down_revision: str | None = "a7c9e3f1b482"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Ім'я типу продубльовано навмисно — знімок `CHANNEL_TYPE_ENUM` на момент
#: міграції, а не імпорт із `app.`: застиглий крок історії не повинен
#: змінюватися разом із застосунком (та сама доктрина, що в `f5a3c8e0d217`).
ENUM_NAME = "notification_channel_type"

#: Нове значення.
NEW_VALUE = "webhook"

#: Значення, з якими тип жив до цієї міграції, — потрібні саме `downgrade`.
OLD_VALUES = ("telegram", "email", "webpush")

#: Колонки, що сидять на цьому типі. Обидві доводиться переписувати при
#: відкаті; порядок неважливий, але список має бути повним — пропущена колонка
#: означає `DROP TYPE`, який упаде на залежності.
ENUM_COLUMNS = (
    ("notification_channels", "type"),
    ("notification_deliveries", "channel_type"),
)


def upgrade() -> None:
    op.execute(f"ALTER TYPE {ENUM_NAME} ADD VALUE IF NOT EXISTS '{NEW_VALUE}'")


def downgrade() -> None:
    """Перестворити тип без `webhook`, видаливши те, чому в ньому немає місця.

    Канали-вебхуки зникають разом із секретами — відновити їх нізвідки.
    Подробиці й мотивація — у докстрінгу модуля.
    """
    # Канали спершу: доки вони посилаються на значення, тип не перестворити.
    # `notification_deliveries.channel_id` при цьому стане NULL сам
    # (`ondelete="SET NULL"`), а от `channel_type` — ні: він історичний дубль,
    # і FK за ним немає, тож занулюємо його явно.
    op.execute(f"DELETE FROM notification_channels WHERE type = '{NEW_VALUE}'")
    op.execute(
        f"UPDATE notification_deliveries SET channel_type = NULL "
        f"WHERE channel_type = '{NEW_VALUE}'"
    )

    old_values = ", ".join(f"'{value}'" for value in OLD_VALUES)
    op.execute(f"CREATE TYPE {ENUM_NAME}__old AS ENUM ({old_values})")
    for table, column in ENUM_COLUMNS:
        op.execute(
            f"ALTER TABLE {table} ALTER COLUMN {column} "
            f"TYPE {ENUM_NAME}__old USING {column}::text::{ENUM_NAME}__old"
        )
    op.execute(f"DROP TYPE {ENUM_NAME}")
    op.execute(f"ALTER TYPE {ENUM_NAME}__old RENAME TO {ENUM_NAME}")
