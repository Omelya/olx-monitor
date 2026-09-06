"""Журнал адміністративних дій: таблиця admin_audit_log

Одна нова таблиця `admin_audit_log` і один нативний enum `admin_action`
(`plan_changed` | `user_blocked` | `user_unblocked` | `role_changed` |
`user_content_viewed`). Нічого наявного міграція не чіпає: жодної колонки,
жодного індексу, жодного рядка в інших таблицях.

**Навіщо.** Принцип власника: будь-яка дія адміністратора над чужим акаунтом і
будь-який перегляд чужих даних лишають слід. Досі слід від єдиної такої дії
(зміна полиці) був рядком у файловому лозі — його не показати в UI й по ньому
не побудувати історію дій над конкретним акаунтом, а перегляду чужих даних у
ньому не було взагалі, бо перегляд нічого не змінює.

⚠️ **Обидва FK на `users` — nullable і `ON DELETE SET NULL`.** Це не м'якість
схеми, а сама вимога підзвітності: `CASCADE` на `actor_id` означав би, що
адміністратор прибирає власні сліди, видаливши свій акаунт, а `CASCADE` на
`target_user_id` — що сліди зловживання зникають разом із акаунтом, над яким
зловживали. Рядок при цьому лишається читабельним завдяки копіям
`actor_email` / `actor_role` / `target_user_email`, знятим **на момент дії**:
без них запис із двома `NULL` був би гіршим за відсутність запису.

⚠️ **Обов'язковість причини БД не стереже, і `CHECK` тут навмисно немає.**
Причина обов'язкова лише для частини дій (`user_blocked`, `role_changed`,
`user_content_viewed`), а це політика, а не структура: `CHECK` над enum-ом
заморозив би її в схемі, і перегляд правила коштував би міграції. Правило
живе в `app/services/admin_audit.py`, який є єдиним входом на запис.

**`created_at` тут є, а `updated_at` — ні.** Запис незмінний: він фіксує подію,
яка вже сталася, і колонка, що обіцяє можливість його змінити, запрошувала б
переписати історію. Той самий хід, що в `poll_runs` (`f2a6d0c48b31`).

Строк зберігання рядків — `ADMIN_AUDIT_RETENTION_DAYS` (365 днів за
замовчуванням, на порядок довший за сліди опитування); прибирає їх щоденна
задача beat, а не міграція.

Revision ID: e5b3a91d7c62
Revises: d2b7f4e93a15
Create Date: 2026-09-06 15:40:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e5b3a91d7c62"
down_revision: str | None = "d2b7f4e93a15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Тип створюємо/видаляємо вручну (`create_type=False`), як і всі інші в цій
# схемі: інакше SQLAlchemy спробує створити його ще раз усередині
# `create_table`, а `downgrade` лишив би його в базі.
#
# Значення заведені одразу всі п'ять, хоч журнал поки пише лише `plan_changed`:
# решта приїде з маршрутами блокування, ролей і перегляду чужого вмісту, і
# платити за кожне з них окремим `ALTER TYPE ... ADD VALUE` немає причин —
# вони видні вже зараз (див. `app/models/enums.py`, шапка модуля).
admin_action = postgresql.ENUM(
    "plan_changed",
    "user_blocked",
    "user_unblocked",
    "role_changed",
    "user_content_viewed",
    name="admin_action",
    create_type=False,
)


def upgrade() -> None:
    bind = op.get_bind()

    admin_action.create(bind, checkfirst=True)

    op.create_table(
        "admin_audit_log",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("actor_id", sa.BigInteger(), nullable=True),
        sa.Column("actor_email", sa.String(length=320), nullable=False),
        sa.Column("actor_role", sa.String(length=16), nullable=False),
        sa.Column("action", admin_action, nullable=False),
        sa.Column("target_user_id", sa.BigInteger(), nullable=True),
        sa.Column("target_user_email", sa.String(length=320), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("ip", sa.String(length=45), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_admin_audit_log_actor_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["target_user_id"],
            ["users.id"],
            name=op.f("fk_admin_audit_log_target_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_audit_log")),
    )

    # Головний сценарій читання — історія дій над одним акаунтом. `DESC` у
    # другій колонці не косметика: сторінка віддається вже відсортованою, без
    # окремого сортування й без читання всієї історії акаунта.
    op.create_index(
        "ix_admin_audit_log_target_user_id_created_at",
        "admin_audit_log",
        ["target_user_id", sa.text("created_at DESC")],
    )
    # Другий сценарій — стрічка всіх дій; ним же ходить щоденне прибирання за
    # строком зберігання. Окремий індекс, а не префікс попереднього: там
    # першою колонкою `target_user_id`, тож запиту без нього він не годиться.
    op.create_index(
        "ix_admin_audit_log_created_at",
        "admin_audit_log",
        [sa.text("created_at DESC")],
    )


def downgrade() -> None:
    bind = op.get_bind()

    # Індекси зникають разом із таблицею — окремий `drop_index` тут був би
    # зайвим. А от тип переживає `drop_table`, і без явного `drop` відкат
    # лишив би в базі осиротілий `admin_action`.
    op.drop_table("admin_audit_log")
    admin_action.drop(bind, checkfirst=True)
