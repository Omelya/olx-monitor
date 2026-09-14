"""Сховище аукціонних лотів: auction_lots

Місія М100, задача 1 хвилі. Таблиця, у якій лежать аукціонні лоти Copart/IAAI
(як їх показує `bidfax.info`), підв'язані до оголошень **за VIN**. Обґрунтування
кожної колонки — у докстрінгу `app/models/auction_lot.py`; тут лише те, що
стосується самої міграції.

Навіщо сховище: щоб **один раз дізнатись і більше не питати**. `bidfax.info`
віддає нашому серверу `403` на все, включно з `/robots.txt` (§2.5.8 п. 2,
§2.6), тож повторний показ того самого VIN не має породжувати жодного
звернення назовні — та й не зміг би.

🔴 Тут немає жодної колонки під фото — і це рішення власника продукту, а не
недогляд. Ні файлів, ні URL-ів зображень, ні місця «на майбутнє»: порожня
колонка під фото проситиметься, щоб її заповнили. Уся цінність «подивитись
детальніше» тримається на `source_url` — це **єдина точка виходу** на bidfax.

🔴 `source_url` — дане, а не обчислення. Адреса лоту має вигляд
`…/<марка>/<модель>/<НОМЕР_ЛОТУ>-<слаг>-vin-<vin>.html` (§2.5.8 п. 3): VIN у
ній є, але попереду стоять номер лоту і слаг аукціону, які з VIN не
виводяться. Тому колонка NOT NULL і UNIQUE — вона ж природний ключ рядка.

Унікальність саме за `source_url`, а **не за VIN**: одне авто може мати кілька
лотів (продавали двічі), і склеїти їх означало б приховати аукціонну історію.
Не за `(auction, lot_number)`: номери в Copart і IAAI незалежні, а `auction`
nullable, і два `NULL` у Postgres не конфліктують — такий ключ мовчки
перестав би працювати там, де дані найбрудніші.

⚠️ `down_revision` — `c5f2a71e8d34` (`registry_imports`), фактична голова
ланцюга на 13.09.2026. Попередній раз у цій місії два паралельні завдання дали
`MultipleHeads` і `alembic upgrade head` падав ще до першого тесту, тож голова
звірена, а не вгадана.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d6b8c3f04a91"
down_revision: str | None = "c5f2a71e8d34"
branch_labels: str | None = None
depends_on: str | None = None

# Тип створюємо/видаляємо вручну (`create_type=False`), як і всі інші enum у
# цьому проєкті: інакше Alembic спробував би створити його ще раз усередині
# `create_table` і впав би на `DuplicateObject`.
odometer_unit = postgresql.ENUM(
    "mi",
    "km",
    name="odometer_unit",
    create_type=False,
)


def upgrade() -> None:
    bind = op.get_bind()

    odometer_unit.create(bind, checkfirst=True)

    op.create_table(
        "auction_lots",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        # 🔴 Єдиний ключ зчеплення з оголошеннями. Фіксовані 17 знаків: усе, що
        # не має форми VIN, до таблиці не потрапляє — рядок з невалідним VIN
        # незчепний ні з чим, а спроба зчепити «як є» дала 1,7 % хибних
        # спрацювань (§2.5.5 п. 4).
        sa.Column("vin", sa.String(length=17), nullable=False),
        # 🔴 Єдиний вихід на bidfax. NOT NULL: рядок без адреси не має того
        # єдиного, заради чого його показують (фото ми не зберігаємо).
        sa.Column("source_url", sa.String(length=1024), nullable=False),
        # Номер лоту. Рядок, а не число: провідний нуль, з'ївшись при
        # перетворенні на int, зіпсував би і посилання, і пошук — мовчки.
        sa.Column("lot_number", sa.String(length=32), nullable=True),
        # Майданчик. Рядок, а не enum: джерел ми ще не бачили жодного, тож
        # справжнього переліку значень не знаємо (пор. `oper_code` без FK).
        sa.Column("auction", sa.String(length=64), nullable=True),
        # Дата продажу. DATE, бо аукціон дає добу; час був би брехнею.
        sa.Column("sold_at", sa.Date(), nullable=True),
        # Ціна. Numeric(14, 2) — як `listings.price`: гроші тут ніде не float.
        sa.Column("sale_price", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=True),
        # 🔴 Пробіг завжди парою: число + одиниця. На аукціонах США це милі, а
        # в нас кілометри — `45000` без одиниці показалося б як «45 000 км»
        # замість справжніх 72 400. Одиниця — нативний enum: перелік закритий
        # назавжди (одиниць виміру відстані рівно дві), тож база валідує сама.
        sa.Column("odometer_value", sa.Integer(), nullable=True),
        sa.Column("odometer_unit", odometer_unit, nullable=True),
        # Пошкодження й тайтл — дослівно як пише аукціон, без нашої
        # класифікації: класифікація це вже висновок, а зберігати треба цитату.
        sa.Column("primary_damage", sa.Text(), nullable=True),
        sa.Column("secondary_damage", sa.Text(), nullable=True),
        sa.Column("title_status", sa.Text(), nullable=True),
        # 🔴 Четвірка звірки «те саме авто?». Після відмови від фото це єдине,
        # чим користувач може переконатися, що лот про його машину.
        sa.Column("make", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("year", sa.SmallInteger(), nullable=True),
        sa.Column("color", sa.Text(), nullable=True),
        # Коли дані до нас потрапили. NOT NULL: ми свідомо не перепитуємо
        # джерело, тож UI мусить могти сказати, наскільки знімок свіжий.
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auction_lots")),
        # 🔴 Природний ключ рядка й носій ідемпотентності: повторний розбір
        # того самого файла (задача 2 хвилі) має бути no-op, а не другим рядком.
        sa.UniqueConstraint("source_url", name="uq_auction_lots_source_url"),
    )
    # Головний і поки що єдиний запит: «які лоти є за цим VIN», у порядку
    # продажу. Не UNIQUE навмисно — кілька лотів на один VIN це норма.
    op.create_index("ix_auction_lots_vin_sold_at", "auction_lots", ["vin", "sold_at"])


def downgrade() -> None:
    # Відкат втрачає всі зібрані лоти. Це прийнятно рівно тому, що таблиця
    # наповнюється розбором збережених HTML-файлів, а не мережею: перезібрати
    # її можна з тих самих файлів, не турбуючи bidfax жодним запитом.
    op.drop_index("ix_auction_lots_vin_sold_at", table_name="auction_lots")
    op.drop_table("auction_lots")
    odometer_unit.drop(op.get_bind(), checkfirst=True)
