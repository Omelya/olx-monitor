"""Двофакторна автентифікація: user_totp і user_recovery_codes

Дві нові таблиці й один індекс. **Нічого наявного міграція не чіпає**: жодної
колонки в `users`, жодного рядка, жодного типу. Це не випадковість, а вимога
задачі — 2FA опційна для звичайних людей, і в мить `alembic upgrade` для всіх
наявних користувачів не змінюється нічого: рядків у нових таблицях нуль, тобто
2FA не увімкнена ні в кого, і `POST /auth/login` поводиться дослівно так само,
як до міграції.

**Навіщо окремі таблиці, а не колонки в `users`.** Секрет TOTP і хеші кодів
відновлення — це матеріал другого фактора, а `users` читається практично кожним
запитом і цілим шматком їде в `UserRead` на `GET /me`. Тримати таємницю в
рядку, який щоразу літає через ORM у схему відповіді, означає, що одна
необережна серіалізація коштує всім користувачам їхньої двофакторності. Окрема
таблиця робить це неможливим структурно. Друга причина — форма даних:
`user_totp` це 0..1 рядок на людину, `user_recovery_codes` — десяток рядків із
власним станом, і ні те, ні інше в один рядок `users` не лягає без масиву чи
JSONB (тобто без `NOT NULL`, унікальності й індексів).

⚠️ **Обидва FK — `ON DELETE CASCADE`, на відміну від `admin_audit_log`
(`e5b3a91d7c62`), де вони свідомо `SET NULL`.** Різниця в природі рядка:
журнал — це підзвітність, яка мусить пережити акаунт, а секрет TOTP і коди
відновлення без акаунта не значать нічого й лишалися б у базі чистим ризиком.

**`user_totp.secret_encrypted` — саме шифротекст, а не секрет у відкриту**
(AES-256-GCM, ключ виводиться з `JWT_SECRET_KEY` через HKDF; див.
`app/core/mfa_crypto.py`). Це захищає від дампа бази — резервної копії,
репліки, `pg_dump` у чужих руках — і **не** захищає від зламаного застосунку,
який читає й ключ теж. Нового обов'язкового параметра розгортання при цьому не
з'являється: `JWT_SECRET_KEY` уже обов'язковий на staging і prod.

🔴 **`user_recovery_codes.code_hash` — argon2-хеш, відкритого коду в базі немає
ніде.** Код відновлення замінює другий фактор, тобто за цінністю це другий
пароль; дамп бази не має віддавати обидва фактори одразу. Наслідок, який і має
бути наслідком: показати список удруге фізично неможливо, він видається один
раз при генерації.

**`confirmed_at` замість прапорця «увімкнено».** Секрет, який згенерували, але
не підтвердили кодом, 2FA НЕ вмикає — інакше людина, яка відкрила сторінку
підключення й закрила її, не встигнувши відсканувати QR, замкнула б себе
назовні назавжди. Мітка, а не `bool`, з тієї ж причини, що `email_verified_at`
поруч: «коли» відповідає на питання, на які `true` не відповідає.

`updated_at` є в `user_totp` (рядок живе й міняється: `last_used_step`
переписується на кожен вхід) і немає в `user_recovery_codes` — той міняється
рівно один раз за життя, і цю зміну описує `used_at`. Той самий хід, що в
`admin_audit_log` і `poll_runs`.

Revision ID: c4a9e17b3f52
Revises: e5b3a91d7c62
Create Date: 2026-09-06 18:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4a9e17b3f52"
down_revision: str | None = "e5b3a91d7c62"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_totp",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("secret_encrypted", sa.String(length=255), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_step", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_totp_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_totp")),
        # Секрет у людини рівно один: два робочі секрети означали б, що старий
        # телефон, який людина вважає відв'язаним, і далі генерує придатні коди.
        sa.UniqueConstraint("user_id", name=op.f("uq_user_totp_user_id")),
    )

    op.create_table(
        "user_recovery_codes",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("code_hash", sa.String(length=255), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_recovery_codes_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_recovery_codes")),
    )

    # Єдиний сценарій читання таблиці — «усі живі коди цієї людини»: саме його
    # робить перевірка коду відновлення на другому кроці входу й підрахунок
    # «скільки лишилося» для `GET /me/mfa`. Індексу за `code_hash` тут бути не
    # може й не треба: сіль у кожного argon2-хеша своя, шукати за рівністю
    # нічого.
    op.create_index(
        "ix_user_recovery_codes_user_id_used_at",
        "user_recovery_codes",
        ["user_id", "used_at"],
    )


def downgrade() -> None:
    # Індекс зникає разом із таблицею — окремий `drop_index` був би зайвим.
    # Власних типів міграція не заводила, тож прибирати після себе більше
    # нічого: обидві таблиці нові, і відкат повертає схему рівно в той стан, у
    # якому вона була. Наслідок для даних чесний і незворотний — усі секрети
    # й коди відновлення зникають, тобто після відкату 2FA доведеться
    # підключати наново.
    op.drop_table("user_recovery_codes")
    op.drop_table("user_totp")
