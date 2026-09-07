"""Журнал подій автентифікації: таблиця auth_events

Одна нова таблиця `auth_events` і один нативний enum `auth_event_type`
(`register` | `login_success` | `login_failed` | `mfa_success` | `mfa_failed` |
`restore` | `rate_limited`). Нічого наявного міграція не чіпає: жодної колонки,
жодного індексу, жодного рядка в інших таблицях.

**Навіщо.** Власник просив ловити два зловживання — безліч акаунтів заради
обходу тарифних обмежень і спроби ддосити сервіс. Обидва розпізнаються не за
однією подією, а за щільністю подій у часі й у просторі адрес, і з наявних
даних не рахуються взагалі: `users.created_at` не знає, звідки прийшла
реєстрація, а невдалий вхід досі не лишав по собі рядка ніде.

🔴 **`ip` — це `VARCHAR(45)`, а не `INET`, і це свідомий вибір.** Джерело
адреси одне — `client_ip()` (`app/core/rate_limit.py`), і серед його значень є
плейсхолдер `"unknown"`: його віддають запити з порожнім `request.client`.
В `INET` такий рядок не влізе, тобто колонка типу `INET` перетворила б подію з
невідомим джерелом на **втрачену подію** — вставка падала б саме там, де
телеметрія падати не має права. Ціна — приведення типу в запитах про підмережі;
вона дешевша за втрачені рядки.

⚠️ **`user_id` nullable і `ON DELETE SET NULL`.** Nullable — бо невдалий вхід на
неіснуючий email це теж подія, і саме такі найцінніші для антифроду: перебір
пошт видно рівно по них. `SET NULL`, а не `CASCADE`, — та сама доктрина, що в
`admin_audit_log`: `CASCADE` означав би, що зловмисник стирає власні сліди,
видаливши акаунт. Рядок після цього лишається корисним — IP, user-agent, час і
введений email нікуди не діваються.

**`created_at` тут є, а `updated_at` — ні.** Запис незмінний, як у
`admin_audit_log` (`e5b3a91d7c62`) і `poll_runs` (`f2a6d0c48b31`). Тут це ще й
питання коректності: скоринг рахує щільність подій у часі, і зрушена мітка — це
зміщений результат детекту.

**Індекси заведені під конкретні запити наступного кроку хвилі** (скоринг і
`GET /admin/suspicious`), а не «на всяк випадок»; обґрунтування кожного — у
докстрінгу `app/models/auth_event.py`. Один із них частковий
(`WHERE event_type = 'register'`): реєстрації це частки відсотка від усіх
подій, і повний індекс за типом довелося б читати майже цілим.

Строк зберігання рядків — `AUTH_EVENT_RETENTION_DAYS` (**90 днів**, утричі
менше за журнал адміністративних дій: тут сирі IP користувачів, тобто
персональні дані, і коротший строк є платою за рішення власника зберігати їх
не хешем). Прибирає їх щоденна задача beat, а не міграція.

Revision ID: a8e4c2f97b31
Revises: c4a9e17b3f52
Create Date: 2026-09-07 11:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a8e4c2f97b31"
down_revision: str | None = "c4a9e17b3f52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Тип створюємо/видаляємо вручну (`create_type=False`), як і всі інші в цій
# схемі: інакше SQLAlchemy спробує створити його ще раз усередині
# `create_table`, а `downgrade` лишив би його в базі.
#
# Значення заведені одразу всі сім, хоч частина маршрутів пише поки не всі:
# `ALTER TYPE ... ADD VALUE` за значення, видне на момент проєктування, платити
# немає причин (див. `app/models/enums.py`, шапка модуля).
auth_event_type = postgresql.ENUM(
    "register",
    "login_success",
    "login_failed",
    "mfa_success",
    "mfa_failed",
    "restore",
    "rate_limited",
    name="auth_event_type",
    create_type=False,
)


def upgrade() -> None:
    bind = op.get_bind()

    auth_event_type.create(bind, checkfirst=True)

    op.create_table(
        "auth_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("event_type", auth_event_type, nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("ip", sa.String(length=45), nullable=False),
        sa.Column("user_agent", sa.String(length=512), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_auth_events_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_events")),
    )

    # Головний запит скорингу — «всі події з цієї адреси за вікно». Рівність за
    # `ip` попереду (найвища селективність), діапазон за часом усередині неї.
    op.create_index("ix_auth_events_ip_created_at", "auth_events", ["ip", "created_at"])
    # «Усі події цього акаунта» — з яких адрес сюди входили. Окремий індекс, а
    # не префікс попереднього: там першою колонкою `ip`.
    op.create_index("ix_auth_events_user_id_created_at", "auth_events", ["user_id", "created_at"])
    # «Реєстрації за вікно». Частковий навмисно: реєстрації це частки відсотка
    # від усіх подій, тож повний індекс за типом читався б майже цілим, щоб
    # знайти в ньому одиниці рядків, і платив би за вставку кожного входу.
    op.create_index(
        "ix_auth_events_register_created_at",
        "auth_events",
        ["created_at"],
        postgresql_where=sa.text("event_type = 'register'"),
    )
    # Щоденне прибирання за строком зберігання. Індекс за адресою для нього не
    # годиться — там `ip` попереду, а чистка адреси не знає.
    op.create_index("ix_auth_events_created_at", "auth_events", ["created_at"])


def downgrade() -> None:
    bind = op.get_bind()

    # Індекси зникають разом із таблицею — окремий `drop_index` тут був би
    # зайвим. А от тип переживає `drop_table`, і без явного `drop` відкат
    # лишив би в базі осиротілий `auth_event_type`.
    op.drop_table("auth_events")
    auth_event_type.drop(bind, checkfirst=True)
