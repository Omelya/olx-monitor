"""Підтвердження пошти акаунта

Чотири колонки в `users` — і кожна робить свою частину одного механізму:

* `email_verified_at` — момент, коли людина довела, що скринька її. Саме на
  цьому полі стоїть гейт створення (`VerifiedUser` в `app/api/deps.py`);
* `email_verify_token` + `email_verify_token_expires_at` — одноразовий код із
  листа, дослівно як `email_addresses.confirm_token`: гаситься після
  використання, живе обмежений час, `secrets.token_urlsafe(24)`;
* `email_verify_sent_at` — коли пішов останній лист. На ній стоїть пауза між
  листами (60 с), і тому вона окрема від строку коду: строк міряється
  годинами, пауза — секундами.

🔴 **Backfill-у немає навмисно.** Спокуса проставити `email_verified_at =
created_at` наявним користувачам велика — і саме вона звела б увесь пункт
нанівець: жодного доказу, що ті скриньки справді їхні, у нас немає, а
підтвердження, яке нікого не підтверджує, гірше за його відсутність. Наявні
користувачі проходять той самий шлях, що й нові: кнопка «Надіслати ще раз» у
налаштуваннях → лист → сторінка `/email/verify`. Гейт при цьому чіпає лише
**створення** нового: усе, що вже створене, працює далі, а прибрати за собою
(вимкнути, видалити) можна й без підтвердження.

Унікальність `email_verify_token` — не косметика: за цим кодом маршрут
підтвердження знаходить користувача **без сесії**, тобто код і є ідентифікація.
Два однакових коди означали б «підтвердити чужий акаунт».

⚠️ Наступна колонка в `users` — soft delete (п.10). Тут знову `add_column` по
одній колонці, а не перестворення таблиці: такі міграції складаються одна на
одну без конфліктів.

Revision ID: a4f7b62c9d18
Revises: c7e4d2b915af
Create Date: 2026-08-20 09:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a4f7b62c9d18"
down_revision: str | None = "c7e4d2b915af"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("email_verify_token", sa.String(length=64), nullable=True))
    op.add_column(
        "users",
        sa.Column("email_verify_token_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users", sa.Column("email_verify_sent_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_unique_constraint(
        op.f("uq_users_email_verify_token"), "users", ["email_verify_token"]
    )


def downgrade() -> None:
    # Відкат знімає гейт разом із колонкою: усі знову можуть створювати. Це
    # свідомо м'якший бік — зворотний (лишити колонку без коду, який її
    # заповнює) замкнув би створення всім назавжди.
    op.drop_constraint(op.f("uq_users_email_verify_token"), "users", type_="unique")
    op.drop_column("users", "email_verify_sent_at")
    op.drop_column("users", "email_verify_token_expires_at")
    op.drop_column("users", "email_verify_token")
    op.drop_column("users", "email_verified_at")
