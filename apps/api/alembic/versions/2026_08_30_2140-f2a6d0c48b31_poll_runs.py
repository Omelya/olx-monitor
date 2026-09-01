"""Телеметрія опитування: таблиця poll_runs

Перший вимір у проєкті. До неї підсумок проходу по фільтру жив рівно один
рядок логу (`app/services/polling.py`) і зникав разом із ним, тож питання
«яка частка походів у OLX вдалася за минулий тиждень» відповіді не мало.

Одна нова таблиця `poll_runs` і один нативний enum `poll_run_status`
(`ok` | `skipped` | `locked` | `failed` | `busy`). Нічого наявного міграція не
чіпає: жодної колонки, жодного індексу, жодного рядка в інших таблицях.

⚠️ **`filter_id` — nullable і `ON DELETE SET NULL`.** Це не недогляд:
видалення фільтра не має стирати історію вимірів, інакше частка невдач заднім
числом покращувалася б щоразу, коли хтось видаляє зламаний фільтр — тобто
рівно той, який найбільше псував статистику.

⚠️ **`busy` — значення, якого немає в `PollStatus`.** Брак вільного слота
запиту до OLX (`OlxRequestSlot`) — це рішення координації в Celery-задачі, а
не результат опитування: сервіс у цей момент не запускався взагалі. У БД такі
проходи мусять бути видимі, тому тип ширший за перелік сервісу.

Строк зберігання рядків — `POLL_RUN_RETENTION_DAYS` (30 днів за
замовчуванням); прибирає їх щоденна задача beat, а не міграція.

**`Revises` вказує на `f5a3c8e0d217`, а не на `e1c2a97f4b30`.** Обидві
міграції цієї хвилі писалися паралельно в різних гілках від того самого
предка, і після зведення в базі виявилося б дві голови — `alembic upgrade
head` на такому дереві падає, не обираючи між ними. Ланцюг вирівняно вручну за
часом створення файлів: спершу `f5a3c8e0d217` (чистка `listings.raw`), далі
ця. Порядок довільний і від цього нічого не залежить: та міграція править
дані в `listings`, ця створює нову таблицю з нуля — спільного об'єкта в них
немає.

Revision ID: f2a6d0c48b31
Revises: f5a3c8e0d217
Create Date: 2026-08-30 21:40:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f2a6d0c48b31"
down_revision: str | None = "f5a3c8e0d217"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Тип створюємо/видаляємо вручну (`create_type=False`), як і всі інші в цій
# схемі: інакше SQLAlchemy спробує створити його ще раз усередині
# `create_table`, а `downgrade` лишив би його в базі.
poll_run_status = postgresql.ENUM(
    "ok", "skipped", "locked", "failed", "busy", name="poll_run_status", create_type=False
)


def upgrade() -> None:
    bind = op.get_bind()

    poll_run_status.create(bind, checkfirst=True)

    op.create_table(
        "poll_runs",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("filter_id", sa.BigInteger(), nullable=True),
        sa.Column("status", poll_run_status, nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("seeding", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("backoff", sa.Boolean(), server_default="false", nullable=False),
        # Підсумок проходу — те саме, що бачить `PollResult`.
        sa.Column("pages", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("offers", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("listings_created", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("listings_changed", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("matches", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("notifications", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("duplicates", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("suppressed", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("price_drops", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), server_default=sa.text("0"), nullable=False),
        # Сам похід у OLX — те, чого в `PollResult` немає.
        sa.Column("requests", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("blocked", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("retries", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["filter_id"],
            ["filters.id"],
            name=op.f("fk_poll_runs_filter_id_filters"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_poll_runs")),
    )
    # Головна вибірка звіту — «за останні N днів». Нею ж ходить щоденне
    # прибирання старого, тож індекс потрібен ще до першого звіту.
    op.create_index("ix_poll_runs_started_at", "poll_runs", ["started_at"], unique=False)
    # Другий вимір того самого звіту — «по фільтру за вікно часу».
    op.create_index(
        "ix_poll_runs_filter_id_started_at",
        "poll_runs",
        ["filter_id", "started_at"],
        unique=False,
    )


def downgrade() -> None:
    bind = op.get_bind()

    # Індекси зникають разом із таблицею — знімати їх окремо не треба.
    op.drop_table("poll_runs")
    poll_run_status.drop(bind, checkfirst=True)
