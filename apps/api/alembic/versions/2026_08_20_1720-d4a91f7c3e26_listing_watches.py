"""Стеження за окремим оголошенням

Закладає схему під `listing_watches` — стеження за конкретним оголошенням, а не
за пошуковим запитом. Логіки в цій міграції немає й бути не може: сервіс,
маршрути й прохід воркера пише наступна хвиля.

Три частини:

* **нова таблиця `listing_watches`** з нативним enum `watch_status`
  (`active` | `gone` | `deleted`);
* **`notifications.filter_id` стає nullable**, поруч з'являється `watch_id`, а
  `CHECK (num_nonnulls(filter_id, watch_id) = 1)` тримає інваріант «рівно одне
  джерело події»;
* **у `notification_type` додаються чотири значення** — `price_change`,
  `content_change`, `listing_removed`, `listing_restored`.

🔴 **Ідемпотентність.** Захист від дублів у `notifications` тримається не на
дисципліні коду, а на унікальному індексі: рядок створюється `pending` **до**
відправки, і конфлікт означає «про це вже сповіщали». У складеному UNIQUE NULL
не конфліктує сам із собою, тож щойно `filter_id` став nullable, події стеження
з одним лише `uq_notifications_event` втратили б цей захист повністю й
**мовчки**. Тому індексів тепер два, і обидва часткові: `uq_notifications_event`
з `WHERE filter_id IS NOT NULL` і `uq_notifications_watch_event` з
`WHERE watch_id IS NOT NULL` — не перекриваються, кожен відповідає за своє
джерело. Заодно `uq_notifications_event` перетворюється з `UNIQUE`-констрейнта
на унікальний **індекс**: часткову унікальність у PostgreSQL вміє тільки він.

⚠️ **`ALTER TYPE ... ADD VALUE` і транзакція.** З PostgreSQL 12 додати значення
всередині транзакції можна, а от **використати** його в тій самій транзакції —
ні (`unsafe use of new value ... of enum type`). Alembic виконує міграцію в
транзакції, тож будь-який `INSERT`/`UPDATE`/літерал у CHECK з новим значенням
тут упав би. Бекфілу нам не потрібно (нових рядків міграція не пише, а стара
подія лишається `new_listing`), і жодне з нових значень у DDL нижче не
згадується — тому проходить і на чистій базі, і на базі з даними.

⚠️ **`downgrade` частково односторонній — і це навмисно.** `ALTER TYPE ... DROP
VALUE` у PostgreSQL не існує: прибрати значення можна лише перестворенням
типу, а це означає переписати колонку `notifications.type` (`ALTER COLUMN ...
TYPE`) під `ACCESS EXCLUSIVE` на всій таблиці. Ми йдемо саме цим шляхом, а не
залишаємо мовчазний `pass`: інакше цикл «відкотили → накотили» падав би на
`ALTER TYPE ... ADD VALUE` для вже наявного значення, і наступна людина
напоролася б на це в найгірший момент. Ціна чесного відкату — **видалення
подій стеження**: у старій схемі їм немає де жити, бо немає ні джерела
(`watch_id`), ні їхніх типів. `DELETE` для них явний і стоїть першим кроком:
покластися на каскад із `listing_watches` не можна — щоб дійти до `DROP
TABLE`, спершу знімається колонка `watch_id` разом з її FK, а без FK каскаду
вже нема чому спрацювати.

Revision ID: d4a91f7c3e26
Revises: b8d3e5a71c92
Create Date: 2026-08-20 17:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d4a91f7c3e26"
down_revision: str | None = "b8d3e5a71c92"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Тип створюємо/видаляємо вручну (`create_type=False`), як і всі інші в цій
# схемі: інакше SQLAlchemy спробує створити його ще раз усередині
# `create_table`, а `downgrade` лишив би його в базі.
watch_status = postgresql.ENUM(
    "active", "gone", "deleted", name="watch_status", create_type=False
)

#: Значення `notification_type`, які додає ця міграція. Порядок — той, у якому
#: вони лягають у тип.
NEW_NOTIFICATION_TYPES = (
    "price_change",
    "content_change",
    "listing_removed",
    "listing_restored",
)
#: Значення, які були до неї. Потрібні `downgrade`-у, щоб перестворити тип.
OLD_NOTIFICATION_TYPES = ("new_listing", "price_drop")


def upgrade() -> None:
    bind = op.get_bind()

    watch_status.create(bind, checkfirst=True)

    # ─────────────────────────── listing_watches ───────────────────────────
    op.create_table(
        "listing_watches",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("listing_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "check_interval_seconds", sa.Integer(), server_default=sa.text("1800"), nullable=False
        ),
        sa.Column("notify_price", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("notify_content", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("notify_removed", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("status", watch_status, server_default="active", nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "check_interval_seconds > 0",
            name=op.f("ck_listing_watches_check_interval_positive"),
        ),
        # Стеження, яке не сповіщає ні про що, — це витрачені запити в OLX і
        # мовчання замість фічі.
        sa.CheckConstraint(
            "notify_price OR notify_content OR notify_removed",
            name=op.f("ck_listing_watches_at_least_one_notify"),
        ),
        sa.ForeignKeyConstraint(
            ["listing_id"],
            ["listings.id"],
            name=op.f("fk_listing_watches_listing_id_listings"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_listing_watches_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_listing_watches")),
    )
    # Головний запит воркера. Частковий з тієї ж причини, що й
    # `ix_filters_active_last_checked_at`: призупинені стеження його не
    # цікавлять ніколи, а `deleted` — фінальний стан.
    op.create_index(
        "ix_listing_watches_due",
        "listing_watches",
        ["last_checked_at"],
        unique=False,
        postgresql_where="is_active AND status <> 'deleted'",
    )
    op.create_index("ix_listing_watches_user_id", "listing_watches", ["user_id"], unique=False)
    op.create_index(
        "ix_listing_watches_listing_id", "listing_watches", ["listing_id"], unique=False
    )
    # Одна людина не стежить за одним оголошенням двічі: друга спроба має бути
    # 409, а не другий рядок.
    op.create_index(
        "uq_listing_watches_user_listing",
        "listing_watches",
        ["user_id", "listing_id"],
        unique=True,
    )

    # ──────────────── notifications: друге джерело події ────────────────
    op.alter_column("notifications", "filter_id", existing_type=sa.BigInteger(), nullable=True)
    op.add_column("notifications", sa.Column("watch_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f("fk_notifications_watch_id_listing_watches"),
        "notifications",
        "listing_watches",
        ["watch_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_check_constraint(
        "exactly_one_source",
        "notifications",
        "num_nonnulls(filter_id, watch_id) = 1",
    )
    op.create_index("ix_notifications_watch_id", "notifications", ["watch_id"], unique=False)

    # ────────────── ідемпотентність: по індексу на джерело ──────────────
    # Констрейнт → частковий унікальний індекс з тим самим іменем: часткову
    # унікальність вміє тільки індекс, а ім'я зберігаємо, щоб не міняти те, на
    # що дивиться `ON CONFLICT` і чого шукатиме читач у docs/schema.md.
    op.drop_constraint("uq_notifications_event", "notifications", type_="unique")
    op.create_index(
        "uq_notifications_event",
        "notifications",
        ["filter_id", "listing_id", "type", "event_key"],
        unique=True,
        postgresql_where="filter_id IS NOT NULL",
    )
    op.create_index(
        "uq_notifications_watch_event",
        "notifications",
        ["watch_id", "listing_id", "type", "event_key"],
        unique=True,
        postgresql_where="watch_id IS NOT NULL",
    )

    # ──────────────────── нові типи подій ────────────────────
    # `IF NOT EXISTS` робить крок повторюваним: після чесного `downgrade` тип
    # перестворюється без цих значень, а після незавершеного прогону вони вже
    # можуть бути на місці.
    #
    # ⚠️ Нижче в цій міграції жодне з них НЕ використовується — ні в INSERT, ні
    # в літералі CHECK. Інакше PostgreSQL відмовив би: значення, додане в
    # транзакції, у ній же й не читається.
    for value in NEW_NOTIFICATION_TYPES:
        op.execute(f"ALTER TYPE notification_type ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    bind = op.get_bind()

    # ⚠️ Події стеження треба прибрати **явно**, і саме тут. Спокуса
    # покластися на каскад із `listing_watches` не працює: щоб дійти до
    # `DROP TABLE`, доводиться спершу зняти колонку `watch_id` разом з її FK, а
    # без FK каскаду вже нема чому спрацювати — рядки лишаються з
    # `filter_id IS NULL` і валять `SET NOT NULL` наприкінці. У старій схемі
    # цим подіям однаково немає де жити: ні джерела, ні типу.
    op.execute("DELETE FROM notifications WHERE watch_id IS NOT NULL")

    op.drop_index("uq_notifications_watch_event", table_name="notifications")
    op.drop_index("uq_notifications_event", table_name="notifications")
    # Ім'я бере `naming_convention` (`ck_%(table_name)s_%(constraint_name)s`),
    # тому сюди йде та сама коротка назва, що й у `create_check_constraint`, —
    # інакше конвенція припасувала б префікс удруге.
    op.drop_constraint("exactly_one_source", "notifications", type_="check")
    op.drop_index("ix_notifications_watch_id", table_name="notifications")
    op.drop_constraint(
        op.f("fk_notifications_watch_id_listing_watches"), "notifications", type_="foreignkey"
    )
    op.drop_column("notifications", "watch_id")

    op.drop_table("listing_watches")
    watch_status.drop(bind, checkfirst=True)

    # Стара унікальність — знову звичайний констрейнт на всю таблицю.
    op.create_unique_constraint(
        "uq_notifications_event",
        "notifications",
        ["filter_id", "listing_id", "type", "event_key"],
    )
    op.alter_column("notifications", "filter_id", existing_type=sa.BigInteger(), nullable=False)

    # ────────────── notification_type без нових значень ──────────────
    # `DROP VALUE` не існує, тож тип перестворюється: новий тип поруч → колонка
    # переїжджає на нього → старий зникає → новий перейменовується назад.
    # Рядків нових типів тут уже немає (пішли каскадом вище), тому приведення
    # не має на чому спіткнутися.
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
