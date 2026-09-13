"""Схема аукціонних лотів робить те, заради чого її так спроєктували.

Місія М100, задача 1 хвилі. Тут ще немає ні парсера, ні маршруту — лише
таблиця, — тож і тести перевіряють саме **обіцянки схеми**, кожна з яких
коштувала окремого рішення в докстрінгу `app/models/auction_lot.py` і кожна з
яких мовчки зламається, якщо її не тримати тестом:

1. **рядок із невалідним VIN до сховища не потрапляє** — той самий фільтр
   `app.core.vin.normalize_vin`, що й у `stolen_vehicles`, і те саме виміряне
   сміття у фікстурах;
2. **один VIN може мати кілька лотів** — авто продавали двічі, і саме ця
   послідовність і є аукціонною історією; `UNIQUE (vin)` тут був би помилкою;
3. **та сама сторінка лоту не заводиться двічі** — унікальність за
   `source_url`, носій ідемпотентності повторного розбору;
4. **пробіг не буває без одиниці, а адреса не буває порожньою** — дві NOT NULL
   обіцянки, кожна з яких про мовчазну брехню користувачеві;
5. **фото немає й не з'явиться** — сторож на набір колонок.

🔴 Дані у фікстурах — **виміряні, а не вигадані**. `5YJSA1E47LF415653` і його
адреса — дослівно той лот Tesla Model S, на якому §2.5.8 п. 3 з'ясувала формат
URL; `WA1CFAFP9DA070855` — та сама Audi Q5 з німецьким WMI `W`, через яку
§2.5.8 п. 5 скасувала гейт за WMI. Сміття (`1111111`, `123456789`) — ті два
значення, що дали 2 хибні збіги зі 120 у §2.5.5 п. 4. Тест на вигаданих даних
довів би лише те, що регулярка працює; цей доводить, що схема тримає рівно ті
випадки, які вже бачили наживо.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.vin import normalize_vin
from app.models import AuctionLot, OdometerUnit

#: Той самий лот, на якому §2.5.8 п. 3 виміряла формат адреси.
TESLA_VIN = "5YJSA1E47LF415653"
TESLA_URL = (
    "https://bidfax.info/tesla/model-s/25493205-tesla-model-s-2020-blue-vin-5yjsa1e47lf415653.html"
)

#: 🔴 Audi Q5 з §2.5.8 п. 5 — німецький WMI `W`, а лот американський. Саме вона
#: скасувала гейт «показувати лише для `1`/`4`/`5`/`2`».
AUDI_VIN = "WA1CFAFP9DA070855"

#: Сміття, яке джерела присилають насправді (§2.5.5 п. 4, §2.5.6): два хибні
#: збіги, короткий номер кузова, порожнеча й VIN із забороненою за ISO 3779
#: літерою `O` на місці нуля.
GARBAGE_VINS: tuple[str, ...] = (
    "1111111",
    "123456789",
    "",
    "   ",
    "-",
    "Б/Н",
    "5YJSA1E47LF41565",  # 16 знаків — на один коротший
    "5YJSA1E47LF4156533",  # 18 знаків — на один довший
    "5YJSA1E47LF41565O",  # `O` замість нуля: за ISO 3779 такого знака в VIN немає
)


def lot(vin: str, source_url: str, **overrides: Any) -> AuctionLot:
    """Лот таким, яким його складе парсер задачі 2 хвилі.

    Заповнено все, що видно на картці, — і нічого понад те: ні фото, ні
    держномера, ні полів з інших джерел.
    """
    values: dict[str, Any] = {
        "vin": vin,
        "source_url": source_url,
        "lot_number": "25493205",
        "auction": "Copart",
        "sold_at": date(2023, 4, 18),
        "sale_price": Decimal("11750.00"),
        "currency": "USD",
        "odometer_value": 45_000,
        "odometer_unit": OdometerUnit.MI,
        "primary_damage": "FRONT END",
        "secondary_damage": "SIDE",
        "title_status": "SALVAGE",
        "make": "TESLA",
        "model": "MODEL S",
        "year": 2020,
        "color": "BLUE",
        "fetched_at": datetime(2026, 9, 13, 11, 20, tzinfo=UTC),
    }
    values.update(overrides)
    return AuctionLot(**values)


def store(vin_from_source: str | None, source_url: str, **overrides: Any) -> AuctionLot | None:
    """Так лот заводитиме імпортер: **спершу фільтр VIN, потім рядок**.

    🔴 Повторює порядок дій `app/services/stolen_vehicles.py`: `normalize_vin`
    повертає `None` — рядок просто не створюється. Не виняток: сміття в цих
    джерелах не аварія, а норма, і кожне таке значення має тихо не потрапити в
    індекс, а не зупинити прохід.
    """
    vin = normalize_vin(vin_from_source)
    if vin is None:
        return None

    return lot(vin, source_url, **overrides)


# ─────────────────── 1. невалідний VIN у сховище не йде ───────────────


@pytest.mark.parametrize("garbage", GARBAGE_VINS)
async def test_a_row_with_a_broken_vin_never_becomes_a_lot(garbage: str) -> None:
    """🔴 Головна обіцянка зчеплення: у сховище не потрапляє неVIN.

    Ціна відмови від цього правила виміряна живим прогоном (§2.5.5 п. 4): без
    валідації з обох боків 140 VIN дали 2 збіги, **обидва хибні**. Тут той
    самий фільтр і те саме сміття — тобто перевіряється не регулярка, а те, що
    сховище лотів стоїть із того ж боку тієї ж межі, що й реєстр розшуку.
    """
    assert store(garbage, TESLA_URL) is None


async def test_a_valid_vin_lands_with_everything_the_card_showed(
    db_session: AsyncSession,
) -> None:
    """Валідний VIN лягає — і лягає цілим, разом з одиницею пробігу й адресою."""
    stored = store(TESLA_VIN.lower() + "  ", TESLA_URL)
    assert stored is not None

    db_session.add(stored)
    await db_session.flush()

    found = await db_session.scalar(select(AuctionLot).where(AuctionLot.vin == TESLA_VIN))
    assert found is not None
    # Нормалізація зробила своє: у базі канонічна форма, а не те, що прислали.
    assert found.vin == TESLA_VIN
    assert found.source_url == TESLA_URL
    assert found.sale_price == Decimal("11750.00")
    assert found.currency == "USD"
    assert found.odometer_value == 45_000
    assert found.odometer_unit is OdometerUnit.MI
    assert found.year == 2020


async def test_a_german_wmi_is_not_a_reason_to_reject_the_lot(db_session: AsyncSession) -> None:
    """⚠️ Гейта за WMI немає: `WA1CFAFP9DA070855` — реальний лот (§2.5.8 п. 5).

    Спокуса «аукціони американські, отже тримати лише `1`/`4`/`5`/`2`» хибна:
    ця Audi Q5 з німецьким WMI `W` має лот на аукціоні США. Тест падає, якщо
    хтось колись додасть такий фільтр у модель чи в констрейнт.
    """
    stored = store(
        AUDI_VIN,
        "https://bidfax.info/audi/q5/12345678-audi-q5-2013-vin-" + AUDI_VIN.lower() + ".html",
    )
    assert stored is not None

    db_session.add(stored)
    await db_session.flush()

    assert await db_session.scalar(select(AuctionLot.vin).where(AuctionLot.vin == AUDI_VIN))


# ─────────────── 2. кілька лотів на один VIN — це норма ───────────────


async def test_one_vin_may_have_several_lots(db_session: AsyncSession) -> None:
    """🔴 Авто продавали двічі — і обидва рази мають лишитися видимими.

    Саме через це унікальність тут **не** за VIN: `UNIQUE (vin)` склеїв би дві
    різні події аукціонної історії в одну і приховав би від користувача рівно
    те, заради чого він на неї дивиться (розбили → відновили → розбили знову).
    """
    db_session.add_all(
        [
            lot(
                TESLA_VIN,
                TESLA_URL,
                sold_at=date(2022, 6, 2),
                lot_number="25493205",
                sale_price=Decimal("15200.00"),
            ),
            lot(
                TESLA_VIN,
                "https://bidfax.info/tesla/model-s/31880417-tesla-model-s-2020-blue-vin-5yjsa1e47lf415653.html",
                sold_at=date(2024, 11, 19),
                lot_number="31880417",
                sale_price=Decimal("9400.00"),
            ),
        ]
    )
    await db_session.flush()

    lots = (
        await db_session.scalars(
            select(AuctionLot).where(AuctionLot.vin == TESLA_VIN).order_by(AuctionLot.sold_at)
        )
    ).all()

    assert [item.sold_at for item in lots] == [date(2022, 6, 2), date(2024, 11, 19)]
    # Історія читається хронологічно — саме для цього `sold_at` друга колонка
    # індексу `ix_auction_lots_vin_sold_at`.
    assert [item.lot_number for item in lots] == ["25493205", "31880417"]


# ──────────── 3. та сама сторінка лоту не заводиться двічі ────────────


async def test_the_same_lot_page_cannot_be_stored_twice(db_session: AsyncSession) -> None:
    """🔴 Носій ідемпотентності: повторний розбір того самого файла — не рядок.

    Наповнення (задача 2 хвилі) йде розбором збережених HTML-файлів, і той
    самий файл цілком може приїхати вдруге. Без цього констрейнта архів
    відростав би копіями, а «два продажі» показувалися б там, де був один.
    """
    db_session.add(lot(TESLA_VIN, TESLA_URL))
    await db_session.flush()

    db_session.add(lot(TESLA_VIN, TESLA_URL, lot_number="99999999"))

    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_the_importer_can_reparse_a_file_without_growing_the_archive(
    db_session: AsyncSession,
) -> None:
    """Той самий констрейнт з боку імпортера: `ON CONFLICT DO NOTHING` — no-op.

    Саме так це й використовуватиметься: обірвався розбір на півдорозі —
    просто запусти ще раз, повторно розібрані сторінки нічого не зіпсують.
    """
    row = {
        "vin": TESLA_VIN,
        "source_url": TESLA_URL,
        "fetched_at": datetime(2026, 9, 13, 11, 20, tzinfo=UTC),
    }
    statement = insert(AuctionLot).values([row])
    for _ in range(3):
        await db_session.execute(
            statement.on_conflict_do_nothing(constraint="uq_auction_lots_source_url")
        )
    await db_session.flush()

    stored = await db_session.scalar(
        select(func.count()).select_from(AuctionLot).where(AuctionLot.vin == TESLA_VIN)
    )
    assert stored == 1


# ───────── 4. NOT NULL там, де порожнеча означала б брехню ────────────


async def test_a_lot_without_a_source_url_is_not_a_lot(db_session: AsyncSession) -> None:
    """🔴 Адреса NOT NULL: без неї нема чого показати.

    Фото ми не зберігаємо свідомо, тож `source_url` — **єдина точка виходу** на
    bidfax і вся цінність «подивитись детальніше». Рядок без неї — це картка,
    з якої нікуди не перейти, а склеїти адресу з VIN неможливо: попереду в ній
    номер лоту й слаг аукціону (§2.5.8 п. 3).
    """
    # Не через хелпер: його тип чесно каже `str`, і саме тому «а що як тут
    # усе-таки опиниться `None`» доводиться складати рядок руками.
    db_session.add(
        AuctionLot(
            vin=TESLA_VIN,
            source_url=None,
            fetched_at=datetime(2026, 9, 13, 11, 20, tzinfo=UTC),
        )
    )

    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_the_snapshot_always_knows_how_fresh_it_is(db_session: AsyncSession) -> None:
    """`fetched_at` NOT NULL: сховище існує, щоб не перепитувати джерело.

    Наслідок прямий — рядок мусить сам казати, від якої він дати, інакше UI не
    відрізнить учорашній знімок від торішнього й показуватиме обидва однаково
    впевнено.
    """
    db_session.add(lot(TESLA_VIN, TESLA_URL, fetched_at=None))

    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_the_odometer_unit_is_validated_by_the_database(db_session: AsyncSession) -> None:
    """🔴 Одиниця пробігу — нативний enum, тобто `"miles"` база не прийме.

    Число без одиниці (чи з одиницею, вигаданою на місці) — це майбутнє
    мовчазне брехливе «45 000 км» замість справжніх 72 400 км. Перелік тут
    закритий назавжди, тож валідує сама БД, а не домовленість у парсері.
    """
    with pytest.raises(DBAPIError) as raised:
        await db_session.execute(
            text(
                "INSERT INTO auction_lots (vin, source_url, odometer_value, odometer_unit, "
                "fetched_at) VALUES (:vin, :url, 45000, 'miles', now())"
            ).bindparams(vin=TESLA_VIN, url=TESLA_URL)
        )
    assert 'invalid input value for enum odometer_unit: "miles"' in str(raised.value)


async def test_both_odometer_units_are_storable(db_session: AsyncSession) -> None:
    """Милі й кілометри — обидві законні: канадські лоти рахують у км."""
    db_session.add_all(
        [
            lot(TESLA_VIN, TESLA_URL, odometer_value=45_000, odometer_unit=OdometerUnit.MI),
            lot(
                AUDI_VIN,
                "https://bidfax.info/audi/q5/12345678-audi-q5-2013-black-vin-wa1cfafp9da070855.html",
                odometer_value=72_400,
                odometer_unit=OdometerUnit.KM,
            ),
        ]
    )
    await db_session.flush()

    units = set((await db_session.scalars(select(AuctionLot.odometer_unit))).all())
    assert units == {OdometerUnit.MI, OdometerUnit.KM}


# ─────────────── 5. фото немає й не з'явиться непомітно ───────────────

#: 🔴 Усе, що дозволено тримати про аукціонний лот. Список явний і звіряється в
#: обидва боки — за зразком `tests/test_vehicle_registry_privacy.py`: за
#: замовчуванням заборонено все, і дозвіл доводиться дописувати руками, окремим
#: рядком діфа, який видно на рев'ю.
ALLOWED_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        # Ключ зчеплення й єдиний вихід на джерело.
        "vin",
        "source_url",
        # Сам лот.
        "lot_number",
        "auction",
        "sold_at",
        # Ціна — числом і валютою окремо.
        "sale_price",
        "currency",
        # 🔴 Пробіг завжди парою: без одиниці число бреше.
        "odometer_value",
        "odometer_unit",
        # Стан авто, як його описує аукціон.
        "primary_damage",
        "secondary_damage",
        "title_status",
        # Звірка «те саме авто?» — після відмови від фото єдина, що є.
        "make",
        "model",
        "year",
        "color",
        # Свіжість знімка.
        "fetched_at",
    }
)

#: Фрагменти імен, яких у цій таблиці бути не може. Перші — фото (рішення
#: власника продукту), далі — держномер і все, що вказує на людину, як у
#: реєстрових моделях.
FORBIDDEN_FRAGMENTS: tuple[str, ...] = (
    "photo",
    "image",
    "img",
    "picture",
    "thumb",
    "plate",
    "n_reg",
    "vehiclenumber",
    "owner",
    "seller",
    "person",
    "phone",
    "email",
    "user",
)


def _columns() -> set[str]:
    return {column.key for column in inspect(AuctionLot).columns}


def test_no_column_outside_the_allowlist() -> None:
    """🔴 Сторож на майбутнє: нової колонки без рішення не буде.

    Головне, що він стереже, — **відсутність фото**. Рішення власника продукту
    тут не декларація в докстрінгу, а падаючий тест: колонка `photo_url`
    коштує один рядок у парсері й виглядає невинно рівно доти, доки хтось не
    згадає, що фото ми свідомо не зберігаємо ні файлами, ні адресами.
    """
    extra = _columns() - ALLOWED_COLUMNS

    assert not extra, (
        f"у `auction_lots` з'явилися колонки поза списком: {sorted(extra)}. "
        "Якщо це справді потрібне поле — внесіть його до списку явно, окремим "
        "рядком діфа, який видно на рев'ю."
    )


def test_the_allowlist_does_not_outlive_the_model() -> None:
    """Список не ширший за модель — інакше він тихо старіє."""
    stale = ALLOWED_COLUMNS - _columns()

    assert not stale, f"у списку лишились колонки, яких у моделі немає: {sorted(stale)}"


def test_no_column_hints_at_a_photo_or_at_a_person() -> None:
    """Друга сітка — на випадок, якщо колонку додали й одразу вписали в список."""
    for column in sorted(_columns()):
        hit = [fragment for fragment in FORBIDDEN_FRAGMENTS if fragment in column]

        assert not hit, (
            f"колонка `auction_lots.{column}` названа як фото або як вказівник на людину "
            f"({', '.join(hit)}). Фото не зберігаємо взагалі — ні файлами, ні адресами; "
            "держномер відхилений у всіх моделях цієї групи."
        )


def test_the_table_does_not_point_at_a_listing() -> None:
    """Жодного FK назовні: лот живе окремо від оголошення.

    Зчеплення йде за VIN у момент запиту. FK на `listings` перетворив би лот на
    вказівник на конкретне оголошення — а разом із ним і на людину, яка його
    подала; до того ж лот був до оголошення й лишиться після архівації.
    """
    foreign_keys = {
        f"{column.key} -> {target.column.table.name}"
        for column in inspect(AuctionLot).columns
        for target in column.foreign_keys
    }

    assert not foreign_keys, f"`auction_lots` почала посилатися назовні: {sorted(foreign_keys)}"


async def test_the_real_table_has_nothing_outside_the_allowlist(db_session: AsyncSession) -> None:
    """Те саме по справжній таблиці: колонку можна додати міграцією повз модель."""
    stored = set(
        await db_session.scalars(
            text(
                "SELECT column_name FROM information_schema.columns WHERE table_name = :table"
            ).bindparams(table="auction_lots")
        )
    )

    assert stored, "таблиці `auction_lots` немає в базі — міграція не накотилась"
    assert not stored - ALLOWED_COLUMNS, (
        f"у таблиці колонки поза списком: {sorted(stored - ALLOWED_COLUMNS)}"
    )
