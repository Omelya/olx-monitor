"""Стан імпорту реєстру МВС по роках: на яку дату дані й чи рік закритий.

Одна таблиця, жодна наявна не зачеплена. Потрібна вона двом питанням, на які
самі дані не відповідають (докстрінг `app/models/vehicle_registry_import.py`):
«на яку дату ці дані» (лаг набору — щонайменше 11 днів, §2.5.6 межа 6) і «цей
рік уже залитий і закритий» (щоб щомісяця качати 50 МБ поточного року, а не
580 МБ усіх).

Ключ — сам рік, без сурогатного `id`: один рядок на рік, і місячний прохід його
**оновлює**, а не додає другий. Індексів немає — первинний ключ на рік уже є
індексом, а рядків тут стільки, скільки років у наборі.

Revision ID: c4f19a6d82e7
Revises: b7d3f18c94a2
Create Date: 2026-09-12 17:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4f19a6d82e7"
down_revision: str | None = "b7d3f18c94a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vehicle_registry_imports",
        # Рік набору і є ключем: ресурс на рік один, стан на рік один.
        sa.Column("source_year", sa.SmallInteger(), autoincrement=False, nullable=False),
        # 🔴 `resource_id`, а не URL чи ім'я файла: три ресурси 2022 року мають
        # однакове ім'я файла `reestrtz2022.zip` і різняться **лише** цим
        # полем (§2.5.6 п. 1).
        sa.Column("resource_id", sa.String(), nullable=False),
        # `last_modified` ресурсу — дата, на яку дані. NULL = свіжість невідома,
        # і обіцяти її тоді не можна.
        sa.Column("resource_modified_at", sa.DateTime(timezone=True), nullable=True),
        # Коли ми закінчили заливати. Різниця з попереднім — наш власний лаг.
        sa.Column(
            "imported_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        # Рік закритий і більше не перекачується. Ставить імпортер явним
        # рішенням, не календар.
        sa.Column(
            "is_closed",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        # Лічильники проходу. `rows_skipped_vin` зберігається, а не лише
        # логується: очікувані 1,6–2,1 % (§2.5.6 п. 3), і стрибок цього числа —
        # найраніша ознака, що з форматом набору щось сталося.
        sa.Column("rows_read", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("rows_written", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "rows_skipped_vin",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("source_year", name=op.f("pk_vehicle_registry_imports")),
    )


def downgrade() -> None:
    op.drop_table("vehicle_registry_imports")
