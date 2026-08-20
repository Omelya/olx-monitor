"""Мітка часу зміни пароля

Колонка `users.password_changed_at` — те, що робить зміну пароля справжнім
розлогінюванням інших пристроїв. Токени, видані раніше за цю мітку, більше не
приймаються (`AuthService.resolve_access_token` і `AuthService.refresh`).

Чому не denylist за `jti` у Redis, який уже є (`app/core/token_store.py`): він
**fail-open** — при недоступному Redis перевірка мовчки пропускається. Для
logout це виправданий компроміс (вікно зловживання = строк життя access-токена),
але пароль міняють саме тоді, коли підозрюють злам, а refresh зловмисника живе
30 днів. Механізм, який відмовляє рівно в найпотрібніший момент, тут не годиться.
Колонка ж лежить у БД, яку `get_active_user` і так читає на кожен запит, — тобто
перевірка нічого не додає до вартості запиту.

`NULL` замість `now()` за замовчуванням — навмисно. `NULL` означає «пароль не
міняли з моменту реєстрації», і тоді відсіювати нема чого: жодного порівняння,
жодного ризику погасити валідні токени наявних користувачів у мить деплою.
Значення `now()` у `server_default` зробило б рівно навпаки — розлогінило б усіх
на міграції.

⚠️ Колонок у `users` найближчим часом додасться ще: підтвердження email (п.7) і
видалення акаунта (п.10). Тому тут саме `add_column`/`drop_column` по одній
колонці, а не перестворення таблиці — такі міграції складаються одна на одну
без конфліктів.

Revision ID: c7e4d2b915af
Revises: 9d51f2a3b8c4
Create Date: 2026-08-15 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7e4d2b915af"
down_revision: str | None = "9d51f2a3b8c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    # Разом із колонкою зникає єдина причина вважати старі токени недійсними —
    # тобто відкат воскрешає сесії, погашені зміною пароля. Іншого способу немає:
    # у самих токенах цієї інформації не записано.
    op.drop_column("users", "password_changed_at")
