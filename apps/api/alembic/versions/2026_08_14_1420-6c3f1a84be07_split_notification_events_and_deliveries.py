"""Розділення сповіщень на події й доставки

`notifications` змішувала три різні речі: подію («фільтр X знайшов оголошення
Y»), доставку (`channel_id`, `sent_at`, `error`) і ключ ідемпотентності. Через
це користувач із двома активними каналами фізично не міг отримати обидва
повідомлення: рядок один, канал один.

Що робить міграція:

* `notifications` лишається **таблицею подій** (перейменування навмисно немає —
  на неї посилаються дедуплікація, трекінг і історія, і зайвий rename коштував
  би дорожче за користь). У неї додаються `type` і `event_key` — власний ключ
  ідемпотентності на подію замість пари «фільтр+оголошення»;
* з'являється `notification_deliveries` — рядок на пару «подія × канал»;
* **наявні дані переносяться**: кожен `sent`/`failed` рядок стає доставкою з
  тим самим каналом, часом і текстом помилки. `pending` доставками не стає
  навмисно: їх ще нікуди не відправляли, і розводити їх по каналах — робота
  воркера, а не міграції;
* `channel_id`, який і був причиною всієї проблеми, з подій зникає.

Ключ ідемпотентності зберігає поведінку: у перенесених рядків `event_key`
порожній, тому `UNIQUE (filter_id, listing_id, type, event_key)` для
`new_listing` згортається рівно до старого `(filter_id, listing_id)` —
четвертий рубіж новизни не ламається.

⚠️ `downgrade` **втрачає** події типів, яких стара схема не вміла (усе, крім
`new_listing`), і зводить кілька доставок однієї події до однієї: у старій
таблиці колонка каналу одна. Це не недогляд, а наслідок того, що стара схема
менш виразна.

На `new_listing`-даних з однією доставкою на подію цикл «відкотили →
накотили» відновлює **самі події байт у байт**, а доставки — з точністю до
одного поля: `channel_type` доставки, яка не посилається на живий канал
(`channel_id IS NULL`), не відновлюється — у старій схемі його ніде тримати.
Практично це доставки в уже видалений канал; історія лишається, зникає лише
позначка, чим саме воно їхало.

Revision ID: 6c3f1a84be07
Revises: 4b1c7a9d20e5
Create Date: 2026-08-14 14:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "6c3f1a84be07"
down_revision: str | None = "4b1c7a9d20e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Типи створюємо/видаляємо вручну (`create_type=False`), як і в початковій
# міграції: інакше SQLAlchemy спробує створити їх ще раз усередині
# `create_table`, а `downgrade` лишив би їх у базі.
notification_type = postgresql.ENUM(
    "new_listing", "price_drop", name="notification_type", create_type=False
)
notification_delivery_failure = postgresql.ENUM(
    "no_channel", "send_failed", name="notification_delivery_failure", create_type=False
)
NEW_ENUM_TYPES = (notification_type, notification_delivery_failure)

# Ці два вже існують — у нових таблицях лише перевикористовуються.
notification_channel_type = postgresql.ENUM(
    "telegram", "email", "webpush", name="notification_channel_type", create_type=False
)
notification_delivery_status = postgresql.ENUM(
    "pending", "sent", "failed", name="notification_delivery_status", create_type=False
)

#: Тексти, якими доставка позначала «надсилати нікуди». Єдиний спосіб
#: відрізнити «каналу немає» від справжнього збою в старих даних — саме вони,
#: бо машиночитної причини тоді не існувало.
#:
#: Перший — текст до цієї міграції, коли каналом був лише Telegram. Другий —
#: текст, який пише вже НОВИЙ код (`app/services/delivery.py`, `NO_CHANNEL_ERROR`),
#: і потрібен він через відкат: `downgrade` зносить колонку `failure`, тож після
#: пари «відкотили → накотили назад» причина відновлюється рівно з цього тексту.
#: Без другого рядка такий цикл мовчки перетворював би `no_channel` на
#: `send_failed` — тобто «канал не підключений» в UI ставало б «збій відправки».
#: Рядки задубльовані навмисно: міграція не має імпортувати код застосунку, бо
#: той міняється, а вже застосована міграція — ні.
LEGACY_NO_CHANNEL_ERRORS = (
    "Немає активного каналу доставки: Telegram не підключений",
    "Немає активного каналу доставки: жоден канал не підключений",
)


def upgrade() -> None:
    bind = op.get_bind()

    for enum_type in NEW_ENUM_TYPES:
        enum_type.create(bind, checkfirst=True)

    # ─────────────────────── подія: тип і власний ключ ───────────────────────
    op.add_column(
        "notifications",
        sa.Column(
            "type",
            notification_type,
            server_default="new_listing",
            nullable=False,
        ),
    )
    op.add_column(
        "notifications",
        sa.Column("event_key", sa.Text(), server_default="", nullable=False),
    )
    op.drop_constraint("uq_notifications_filter_listing", "notifications", type_="unique")
    op.create_unique_constraint(
        "uq_notifications_event",
        "notifications",
        ["filter_id", "listing_id", "type", "event_key"],
    )

    # ────────────────────────────── доставки ──────────────────────────────
    op.create_table(
        "notification_deliveries",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("notification_id", sa.BigInteger(), nullable=False),
        sa.Column("channel_id", sa.BigInteger(), nullable=True),
        sa.Column("channel_type", notification_channel_type, nullable=True),
        sa.Column(
            "status", notification_delivery_status, server_default="pending", nullable=False
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("failure", notification_delivery_failure, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["channel_id"],
            ["notification_channels.id"],
            name=op.f("fk_notification_deliveries_channel_id_notification_channels"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["notification_id"],
            ["notifications.id"],
            name=op.f("fk_notification_deliveries_notification_id_notifications"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notification_deliveries")),
    )
    op.create_index(
        "uq_notification_deliveries_channel",
        "notification_deliveries",
        ["notification_id", "channel_id"],
        unique=True,
        postgresql_where="channel_id IS NOT NULL",
    )
    op.create_index(
        "ix_notification_deliveries_notification_id",
        "notification_deliveries",
        ["notification_id"],
        unique=False,
    )
    op.create_index(
        "ix_notification_deliveries_channel_id",
        "notification_deliveries",
        ["channel_id"],
        unique=False,
    )
    op.create_index(
        "ix_notification_deliveries_undelivered",
        "notification_deliveries",
        ["created_at"],
        unique=False,
        postgresql_where="status = 'pending'",
    )

    # ────────────────────────── перенесення даних ──────────────────────────
    # Кожен уже відправлений (чи невдалий) рядок стає доставкою. `pending`
    # пропускаємо: вони ще нікуди не їхали, і розведе їх воркер — так само, як
    # розводить будь-яку нову подію.
    op.execute(
        sa.text(
            """
            INSERT INTO notification_deliveries (
                notification_id, channel_id, channel_type,
                status, sent_at, error, failure, created_at
            )
            SELECT
                n.id,
                n.channel_id,
                c.type,
                n.delivery_status,
                n.sent_at,
                n.error,
                CASE
                    WHEN n.delivery_status <> 'failed' THEN NULL
                    WHEN n.error = ANY(:no_channel)
                        THEN 'no_channel'::notification_delivery_failure
                    ELSE 'send_failed'::notification_delivery_failure
                END,
                n.created_at
            FROM notifications AS n
            LEFT JOIN notification_channels AS c ON c.id = n.channel_id
            WHERE n.delivery_status <> 'pending'
            """
        ).bindparams(no_channel=list(LEGACY_NO_CHANNEL_ERRORS))
    )

    # ──────────────── подія більше не знає про канал доставки ────────────────
    op.drop_index("ix_notifications_channel_id", table_name="notifications")
    op.drop_constraint(
        "fk_notifications_channel_id_notification_channels", "notifications", type_="foreignkey"
    )
    op.drop_column("notifications", "channel_id")


def downgrade() -> None:
    bind = op.get_bind()

    op.add_column(
        "notifications", sa.Column("channel_id", sa.BigInteger(), nullable=True)
    )
    op.create_foreign_key(
        "fk_notifications_channel_id_notification_channels",
        "notifications",
        "notification_channels",
        ["channel_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_notifications_channel_id", "notifications", ["channel_id"], unique=False
    )

    # Назад у подію повертається рівно одна доставка — найкраща з наявних:
    # спершу успішна, далі найсвіжіша. У старій схемі другої колонки під
    # решту немає, і це головна причина, чому відкат не безболісний.
    op.execute(
        """
        UPDATE notifications AS n
        SET channel_id = d.channel_id
        FROM (
            SELECT DISTINCT ON (notification_id)
                notification_id, channel_id
            FROM notification_deliveries
            ORDER BY notification_id, (status = 'sent') DESC, id DESC
        ) AS d
        WHERE d.notification_id = n.id
        """
    )

    op.drop_table("notification_deliveries")

    # Стара унікальність не знала про типи подій, тож усе, крім `new_listing`,
    # у неї не влізе: про одне оголошення там може бути лише один рядок.
    op.execute("DELETE FROM notifications WHERE type <> 'new_listing'")
    op.drop_constraint("uq_notifications_event", "notifications", type_="unique")
    op.create_unique_constraint(
        "uq_notifications_filter_listing", "notifications", ["filter_id", "listing_id"]
    )
    op.drop_column("notifications", "event_key")
    op.drop_column("notifications", "type")

    for enum_type in NEW_ENUM_TYPES:
        enum_type.drop(bind, checkfirst=True)
