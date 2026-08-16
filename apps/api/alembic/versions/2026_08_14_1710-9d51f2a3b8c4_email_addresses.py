"""Підтверджені поштові адреси

Канал `email` уже існує в enum `notification_channel_type` (хвиля 1), тож DDL
під нього не потрібен. Потрібен інший — таблиця під **підтвердження адреси**.

Без неї канал пошти був би готовим інструментом розсилання спаму на чужі
адреси від нашого імені: користувач вписав би `hr@чужа-компанія.ua` і почав
слати туди оголошення. Тому адреса — це не рядок у `notification_channels.
config`, а окрема сутність зі станом «запрошення / підтверджено», дослівно як
`telegram_accounts`: рядок з `confirmed_at IS NULL` — це ще не адреса.

`unsubscribe_token` окремий від коду підтвердження й без строку життя: він
їде в кожному листі (посилання «відписатися» і заголовок `List-Unsubscribe`),
і відписка має працювати завжди, а не поки живий код підтвердження.

Глобального UNIQUE на `email` немає навмисно — на відміну від
`telegram_accounts.telegram_chat_id`. Дві людини можуть підтвердити ту саму
скриньку (спільна пошта відділу), і кожна зробила це окремо; відписка однієї
не має вимикати сповіщення іншій. Унікальність — у межах користувача.

Revision ID: 9d51f2a3b8c4
Revises: 6c3f1a84be07
Create Date: 2026-08-14 17:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9d51f2a3b8c4"
down_revision: str | None = "6c3f1a84be07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "email_addresses",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("confirm_token", sa.String(length=64), nullable=True),
        sa.Column("confirm_token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("unsubscribe_token", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_email_addresses_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_addresses")),
        sa.UniqueConstraint("confirm_token", name=op.f("uq_email_addresses_confirm_token")),
        sa.UniqueConstraint(
            "unsubscribe_token", name=op.f("uq_email_addresses_unsubscribe_token")
        ),
        sa.UniqueConstraint("user_id", "email", name="uq_email_addresses_user_email"),
    )
    op.create_index("ix_email_addresses_user_id", "email_addresses", ["user_id"], unique=False)
    op.create_index(
        "ix_email_addresses_confirm_token_expires_at",
        "email_addresses",
        ["confirm_token_expires_at"],
        unique=False,
        postgresql_where="confirmed_at IS NULL",
    )


def downgrade() -> None:
    # Разом із таблицею зникають підтвердження адрес, тому канали `email`
    # прибираємо теж: інакше в базі лишилися б активні канали, які нікуди не
    # шлють, і доставка щоразу фіксувала б «канал не налаштований до кінця».
    op.execute("DELETE FROM notification_channels WHERE type = 'email'")
    op.drop_index("ix_email_addresses_confirm_token_expires_at", table_name="email_addresses")
    op.drop_index("ix_email_addresses_user_id", table_name="email_addresses")
    op.drop_table("email_addresses")
