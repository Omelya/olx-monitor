"""Початкова схема: користувачі, фільтри, оголошення, сповіщення

Створює всю схему сервісу з нуля — включно з таблицями й колонками, якими MVP
ще не користується (дедуплікація, історія змін). Так ми уникаємо переробки
схеми на другій хвилі: логіка до цих полів допишеться пізніше, DDL уже є.

Окремі рішення, які варто знати при читанні:

* `pg_trgm` вмикається саме тут, бо від нього залежить GIN-індекс за
  `listings.description_normalized`;
* три нативні enum створюються явно на початку, а не «побічним ефектом»
  `create_table` — інакше `downgrade` лишив би типи в базі й повторний
  `upgrade` впав би на `type ... already exists`.

Revision ID: 822e28cc120a
Revises:
Create Date: 2026-08-13 17:28:53.308072

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "822e28cc120a"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Типи створюємо/видаляємо вручну, тому `create_type=False`: інакше
# SQLAlchemy спробує створити їх ще раз усередині кожного CREATE TABLE.
listing_status = postgresql.ENUM(
    "active", "removed", "unknown", name="listing_status", create_type=False
)
notification_channel_type = postgresql.ENUM(
    "telegram", "email", "webpush", name="notification_channel_type", create_type=False
)
notification_delivery_status = postgresql.ENUM(
    "pending", "sent", "failed", name="notification_delivery_status", create_type=False
)

ENUM_TYPES = (listing_status, notification_channel_type, notification_delivery_status)


def upgrade() -> None:
    bind = op.get_bind()

    # Потрібне для нечіткого порівняння описів (оператор `%`, `similarity()`)
    # і для індексу `ix_listings_description_normalized_trgm`.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    for enum_type in ENUM_TYPES:
        enum_type.create(bind, checkfirst=True)

    # ─────────────────────────────── listings ────────────────────────────────
    op.create_table(
        "listings",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("olx_id", sa.BigInteger(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("price", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refreshed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column("category_type", sa.String(length=64), nullable=True),
        sa.Column("region_id", sa.Integer(), nullable=True),
        sa.Column("region_name", sa.String(length=120), nullable=True),
        sa.Column("city_id", sa.Integer(), nullable=True),
        sa.Column("city_name", sa.String(length=120), nullable=True),
        sa.Column("district_id", sa.Integer(), nullable=True),
        sa.Column("district_name", sa.String(length=120), nullable=True),
        sa.Column("latitude", sa.Double(), nullable=True),
        sa.Column("longitude", sa.Double(), nullable=True),
        sa.Column("seller_id", sa.BigInteger(), nullable=True),
        sa.Column("seller_name", sa.String(length=200), nullable=True),
        sa.Column("seller_is_business", sa.Boolean(), nullable=True),
        sa.Column(
            "raw",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "first_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("status", listing_status, server_default="active", nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("description_normalized", sa.Text(), nullable=True),
        sa.Column("address_normalized", sa.Text(), nullable=True),
        sa.Column("duplicate_of_id", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(
            ["duplicate_of_id"],
            ["listings.id"],
            name=op.f("fk_listings_duplicate_of_id_listings"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_listings")),
        sa.UniqueConstraint("olx_id", name=op.f("uq_listings_olx_id")),
    )
    op.create_index(
        "ix_listings_description_normalized_trgm",
        "listings",
        ["description_normalized"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"description_normalized": "gin_trgm_ops"},
    )
    op.create_index(
        "ix_listings_duplicate_of_id",
        "listings",
        ["duplicate_of_id"],
        unique=False,
        postgresql_where="duplicate_of_id IS NOT NULL",
    )
    op.create_index(
        "ix_listings_status_last_seen_at", "listings", ["status", "last_seen_at"], unique=False
    )

    # ──────────────────────────────── users ──────────────────────────────────
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
    )

    # ─────────────────────────────── filters ─────────────────────────────────
    op.create_table(
        "filters",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "check_interval_seconds", sa.Integer(), server_default=sa.text("300"), nullable=False
        ),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_listing_at", sa.DateTime(timezone=True), nullable=True),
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
            "jsonb_typeof(params) = 'object'", name=op.f("ck_filters_params_is_object")
        ),
        sa.CheckConstraint(
            "check_interval_seconds > 0", name=op.f("ck_filters_check_interval_positive")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_filters_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_filters")),
    )
    op.create_index(
        "ix_filters_active_last_checked_at",
        "filters",
        ["last_checked_at"],
        unique=False,
        postgresql_where="is_active",
    )
    op.create_index("ix_filters_user_id", "filters", ["user_id"], unique=False)

    # ──────────────────────────── listing_photos ─────────────────────────────
    op.create_table(
        "listing_photos",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("listing_id", sa.BigInteger(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("phash", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["listing_id"],
            ["listings.id"],
            name=op.f("fk_listing_photos_listing_id_listings"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_listing_photos")),
        sa.UniqueConstraint("listing_id", "position", name="uq_listing_photos_listing_position"),
    )
    op.create_index(
        "ix_listing_photos_phash",
        "listing_photos",
        ["phash"],
        unique=False,
        postgresql_where="phash IS NOT NULL",
    )

    # ─────────────────────────── listing_snapshots ───────────────────────────
    op.create_table(
        "listing_snapshots",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("listing_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("price", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", listing_status, nullable=False),
        sa.ForeignKeyConstraint(
            ["listing_id"],
            ["listings.id"],
            name=op.f("fk_listing_snapshots_listing_id_listings"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_listing_snapshots")),
    )
    op.create_index(
        "ix_listing_snapshots_listing_id_captured_at",
        "listing_snapshots",
        ["listing_id", sa.literal_column("captured_at DESC")],
        unique=False,
    )

    # ───────────────────────── notification_channels ─────────────────────────
    op.create_table(
        "notification_channels",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("type", notification_channel_type, nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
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
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_notification_channels_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notification_channels")),
    )
    op.create_index(
        "ix_notification_channels_user_id", "notification_channels", ["user_id"], unique=False
    )

    # ────────────────────────── telegram_accounts ────────────────────────────
    op.create_table(
        "telegram_accounts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("telegram_chat_id", sa.BigInteger(), nullable=True),
        sa.Column("telegram_username", sa.String(length=32), nullable=True),
        sa.Column("link_token", sa.String(length=64), nullable=True),
        sa.Column("link_token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("linked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_telegram_accounts_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_telegram_accounts")),
        sa.UniqueConstraint("link_token", name=op.f("uq_telegram_accounts_link_token")),
        sa.UniqueConstraint(
            "telegram_chat_id", name=op.f("uq_telegram_accounts_telegram_chat_id")
        ),
    )
    op.create_index(
        "ix_telegram_accounts_link_token_expires_at",
        "telegram_accounts",
        ["link_token_expires_at"],
        unique=False,
        postgresql_where="linked_at IS NULL",
    )
    op.create_index("ix_telegram_accounts_user_id", "telegram_accounts", ["user_id"], unique=False)

    # ──────────────────────────── filter_matches ─────────────────────────────
    op.create_table(
        "filter_matches",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("filter_id", sa.BigInteger(), nullable=False),
        sa.Column("listing_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "matched_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["filter_id"],
            ["filters.id"],
            name=op.f("fk_filter_matches_filter_id_filters"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["listing_id"],
            ["listings.id"],
            name=op.f("fk_filter_matches_listing_id_listings"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_filter_matches")),
        sa.UniqueConstraint("filter_id", "listing_id", name="uq_filter_matches_filter_listing"),
    )
    op.create_index(
        "ix_filter_matches_filter_id_matched_at",
        "filter_matches",
        ["filter_id", sa.literal_column("matched_at DESC")],
        unique=False,
    )
    op.create_index("ix_filter_matches_listing_id", "filter_matches", ["listing_id"], unique=False)

    # ───────────────────────────── notifications ─────────────────────────────
    op.create_table(
        "notifications",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("filter_id", sa.BigInteger(), nullable=False),
        sa.Column("listing_id", sa.BigInteger(), nullable=False),
        sa.Column("channel_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "delivery_status",
            notification_delivery_status,
            server_default="pending",
            nullable=False,
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["channel_id"],
            ["notification_channels.id"],
            name=op.f("fk_notifications_channel_id_notification_channels"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["filter_id"],
            ["filters.id"],
            name=op.f("fk_notifications_filter_id_filters"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["listing_id"],
            ["listings.id"],
            name=op.f("fk_notifications_listing_id_listings"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_notifications_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notifications")),
        sa.UniqueConstraint("filter_id", "listing_id", name="uq_notifications_filter_listing"),
    )
    op.create_index("ix_notifications_channel_id", "notifications", ["channel_id"], unique=False)
    op.create_index("ix_notifications_listing_id", "notifications", ["listing_id"], unique=False)
    op.create_index(
        "ix_notifications_undelivered",
        "notifications",
        ["created_at"],
        unique=False,
        postgresql_where="delivery_status <> 'sent'",
    )
    op.create_index(
        "ix_notifications_user_id_created_at",
        "notifications",
        ["user_id", sa.literal_column("created_at DESC")],
        unique=False,
    )


def downgrade() -> None:
    bind = op.get_bind()

    # Індекси зникають разом із таблицями — окремо їх не чіпаємо.
    op.drop_table("notifications")
    op.drop_table("filter_matches")
    op.drop_table("telegram_accounts")
    op.drop_table("notification_channels")
    op.drop_table("listing_snapshots")
    op.drop_table("listing_photos")
    op.drop_table("filters")
    op.drop_table("users")
    op.drop_table("listings")

    for enum_type in ENUM_TYPES:
        enum_type.drop(bind, checkfirst=True)

    # Розширення ставила ця ж міграція, тому знімаємо його симетрично.
    # IF EXISTS — на випадок, якщо його вже прибрали руками.
    op.execute("DROP EXTENSION IF EXISTS pg_trgm")
