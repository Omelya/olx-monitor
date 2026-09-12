"""Сховище під реєстри авто: vehicle_registrations, vehicle_oper_codes, stolen_vehicles

Місія М99, перша кодова задача. Дві розвідки вже виміряли джерела наживо
(§2.5.5 задача #910, §2.5.6 задача #912), ця міграція кладе під них схему.
Ніякого завантажувача, парсера чи маршруту тут немає — вони в наступних
задачах хвилі, які гілкуються від цієї.

Три таблиці, жодна наявна не зачеплена:

* **`vehicle_registrations`** — 11,87 млн реєстраційних дій МВС за 2021–2026.
  Один рядок = одна дія; ланцюжок за одним VIN і є «історія перереєстрацій».
* **`vehicle_oper_codes`** — довідник 129 типів дій, засіяний 19 найчастішими.
* **`stolen_vehicles`** — реєстр розшуку Нацполіції, 79 365 записів, з яких
  до нас потрапляють лише ті, чий номер кузова має форму VIN.

🔴 **`PERSON` і `REG_ADDR_KOATUU` до нашої БД не потрапляють — це критерій 4
місії.** У вихідному CSV МВС 20 колонок, сюди відібрано 11. Не зберігаються
ні окремою колонкою, ні в JSON, ні «поки закоментовано»: `PERSON` (рішення
власника продукту; §2.5.6 п. 7 показала, що воно й дає лише `P`/`J`),
`REG_ADDR_KOATUU` (населений пункт реєстрації власника з точністю до села —
разом із VIN і маркою звужує коло осіб), `N_REG_NEW` (держномер — персональні
дані за §2.5.5 п. 6 і як ключ не працює: змінюється у 74 % історій),
`DEP`/`DEP_CODE`, ваги, `POWER_KWT`, `KIND`, `PURPOSE`. З реєстру розшуку так
само не береться `vehiclenumber`. Стереже це не домовленість, а
`tests/test_vehicle_registry_privacy.py` — за зразком уже наявного
`tests/test_price_aggregates_privacy.py`.

**Індексів рівно три — по одному на таблицю, і кожен покриває єдиний запит.**
На 11,87 млн рядків кожен зайвий індекс коштує сотні мегабайтів і сповільнює
щомісячне перезаливання поточного року, тому «на всяк випадок» тут немає
нічого. Загальний прогноз обсягу — 0,6–0,9 ГБ (§2.5.6, «Рекомендація» п. 7).

**Ідемпотентність поточного року** тримає натуральний ключ
`uq_vehicle_registrations_key` разом з `ON CONFLICT DO NOTHING` на боці
імпортера — а не `DELETE WHERE source_year = N`. Обґрунтування й чесний перелік
того, що цей ключ губить, — у докстрінгу `app/models/vehicle_registration.py`.

**`oper_code` навмисно НЕ зовнішній ключ** на довідник: перелік кодів не
стабільний між роками (п'ять нових у 2026, 22 зниклих), і FK означав би, що
один незнайомий код валить увесь місячний імпорт.

**Засів довідника** береться з `SEED_OPER_CODES`
(`app/models/vehicle_oper_code.py`), а не з літерала тут: класифікація
уточнюватиметься, а міграції не переписують.

**`Revises` вказує на `a8e4c2f97b31`** — голову ланцюжка на момент написання
(`auth_events`). Спільних об'єктів із нею немає: та працює з `auth_events`,
ця створює три таблиці з нуля.

Revision ID: b7d3f18c94a2
Revises: a8e4c2f97b31
Create Date: 2026-09-12 14:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.models.vehicle_oper_code import SEED_OPER_CODES

revision: str = "b7d3f18c94a2"
down_revision: str | None = "a8e4c2f97b31"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Тип створюємо/видаляємо вручну (`create_type=False`), як і всі інші в цій
# схемі: інакше SQLAlchemy спробує створити його ще раз усередині
# `create_table`, а `downgrade` лишив би його в базі.
#
# Значення перелічені літералами, а не взяті з `VehicleOperGroup`, — теж за
# конвенцією сусідніх міграцій: міграція має лишитися правдою про **цей**
# момент схеми навіть тоді, коли в enum додадуть шосту групу.
vehicle_oper_group = postgresql.ENUM(
    "owner_change",
    "first_registration",
    "technical",
    "deregistration",
    "unknown",
    name="vehicle_oper_group",
    create_type=False,
)


def upgrade() -> None:
    bind = op.get_bind()

    vehicle_oper_group.create(bind, checkfirst=True)

    # ── довідник типів дій ────────────────────────────────────────────
    oper_codes = op.create_table(
        "vehicle_oper_codes",
        # PK — сам код з реєстру, без сурогата: він природний ключ, приходить
        # із джерела й ніколи не змінюється.
        sa.Column("code", sa.Integer(), autoincrement=False, nullable=False),
        # `OPER_NAME` дослівно, разом з їхніми скороченнями й одруківками.
        sa.Column("name", sa.Text(), nullable=False),
        # 🔴 Наша класифікація. Дефолт `unknown` — саме він дозволяє імпортеру
        # завести код, якого МВС додало цього року, не питаючи людину.
        sa.Column(
            "group",
            vehicle_oper_group,
            server_default="unknown",
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_vehicle_oper_codes")),
    )
    # Засів 19 найчастіших кодів (≈88 % усіх дій 2024–2026, §2.5.6 п. 4).
    # Решта 110 кодів довгого хвоста заведе імпортер із групою `unknown`:
    # класифікувати їх наосліп, не бачачи назв, було б гаданням.
    op.bulk_insert(
        oper_codes,
        [
            {"code": code, "name": name, "group": group.value}
            for code, name, group in SEED_OPER_CODES
        ],
    )

    # ── реєстраційні дії ──────────────────────────────────────────────
    op.create_table(
        "vehicle_registrations",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        # Єдиний ключ зчеплення. Фіксовані 17 знаків: усе, що не має форми
        # VIN, до таблиці не потрапляє — імпортер відкидає такі рядки.
        sa.Column("vin", sa.String(length=17), nullable=False),
        # `D_REG` — вісь історії. DATE, бо джерело дає лише добу.
        sa.Column("registered_on", sa.Date(), nullable=False),
        # `OPER_CODE`. Без FK на `vehicle_oper_codes` — навмисно, див. вгорі.
        sa.Column("oper_code", sa.Integer(), nullable=False),
        # ── атрибути авто для звірки «продавець каже vs реєстр каже».
        sa.Column("brand", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("make_year", sa.SmallInteger(), nullable=True),
        sa.Column("color", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("fuel", sa.Text(), nullable=True),
        # Об'єм двигуна в см³ — ціле число, як у джерелі (`1998`).
        sa.Column("capacity", sa.Integer(), nullable=True),
        # З якого річного ресурсу рядок: 2021–2025 закриті, поточний
        # перезаливається щомісяця.
        sa.Column("source_year", sa.SmallInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vehicle_registrations")),
        # 🔴 Носій ідемпотентності щомісячного перезаливання поточного року.
        sa.UniqueConstraint(
            "vin",
            "registered_on",
            "oper_code",
            name="uq_vehicle_registrations_key",
        ),
    )
    # Єдиний запит до таблиці: «усі дії за одним VIN, у хронологічному
    # порядку». Друга колонка в індексі — бо у 25,9 % історій дії лежать у
    # файлі не за датою (§2.5.6 п. 5), тобто сортувати доводиться завжди.
    op.create_index(
        "ix_vehicle_registrations_vin_registered_on",
        "vehicle_registrations",
        ["vin", "registered_on"],
        unique=False,
    )

    # ── реєстр розшуку ────────────────────────────────────────────────
    op.create_table(
        "stolen_vehicles",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        # 🔴 NOT NULL за побудовою: 26 628 записів джерела з невалідним номером
        # кузова сюди не потрапляють. Без цієї відсіканки живий прогон дав
        # 1,7 % хибних «авто в розшуку» (§2.5.5 п. 4).
        sa.Column("vin", sa.String(length=17), nullable=False),
        sa.Column("seized_on", sa.Date(), nullable=True),
        # Для звірки «це те саме авто?» — марка, модель, колір.
        sa.Column("brand", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("color", sa.Text(), nullable=True),
        # Установа, що веде справу, — не людина (як `DEP` у наборі МВС).
        sa.Column("organ_unit", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stolen_vehicles")),
    )
    # Не UNIQUE: одне авто може фігурувати кількома записами (різні органи,
    # повторне оголошення в розшук), і злипання приховало б це від користувача.
    op.create_index("ix_stolen_vehicles_vin", "stolen_vehicles", ["vin"], unique=False)


def downgrade() -> None:
    # Відкат втрачає весь завантажений реєстр — але, на відміну від
    # `price_aggregates`, це поправно: обидва набори відкриті й качаються
    # заново (580 МБ разово + 50 МБ на поточний рік). Індекси зникають разом
    # із таблицями.
    op.drop_table("stolen_vehicles")
    op.drop_table("vehicle_registrations")
    op.drop_table("vehicle_oper_codes")
    # Тип прибираємо останнім: поки на нього посилається колонка, `DROP TYPE`
    # не пройде.
    vehicle_oper_group.drop(op.get_bind(), checkfirst=True)
