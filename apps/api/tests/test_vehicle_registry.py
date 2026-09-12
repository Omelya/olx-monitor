"""Схема реєстрів авто робить те, заради чого її так спроєктували.

Три властивості, кожна з яких коштувала окремого рішення в докстрінгах
моделей, і кожна з яких мовчки зламається, якщо її не тримати тестом:

1. **щомісячне перезаливання поточного року не подвоює історію** — це
   натуральний ключ `(vin, registered_on, oper_code)` з `ON CONFLICT DO NOTHING`;
2. **незнайомий код операції не валить імпорт** — бо `oper_code` не FK, а
   довідник має дефолтну групу `unknown`;
3. **ланцюжок читається хронологічно**, хоч у файлі дії лежать не за датою
   (§2.5.6 п. 5: порядок порушений у 25,9 % історій).

Дані тут — з реального ланцюжка §2.5.6 п. 5 (DODGE CALIBER, VIN
`1B3HBG8B38D598442`, чотири перереєстрації 2021–2025), а не вигадані: якщо
схема не тримає той ланцюжок, який уже бачили наживо, вона не тримає нічого.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    SEED_OPER_CODES,
    StolenVehicle,
    VehicleOperCode,
    VehicleOperGroup,
    VehicleRegistration,
)

#: Той самий ланцюжок, що в §2.5.6 п. 5, — DODGE CALIBER.
CALIBER_VIN = "1B3HBG8B38D598442"
CALIBER_CHAIN: tuple[tuple[date, int], ...] = (
    (date(2021, 3, 6), 315),  # перереєстрація на нового власника по ДКП у ТСЦ
    (date(2021, 12, 8), 308),  # ДКП через СГ
    (date(2023, 5, 27), 315),  # знову ДКП у ТСЦ
    (date(2025, 10, 30), 308),  # ДКП та договір комісії
)


def _action(registered_on: date, oper_code: int, source_year: int) -> dict[str, object]:
    """Рядок реєстраційної дії таким, яким його склав би імпортер."""
    return {
        "vin": CALIBER_VIN,
        "registered_on": registered_on,
        "oper_code": oper_code,
        "brand": "DODGE",
        "model": "CALIBER",
        "make_year": 2008,
        "source_year": source_year,
    }


async def _import(session: AsyncSession, rows: list[dict[str, object]]) -> None:
    """Заливання так, як його робитиме імпортер: `ON CONFLICT DO NOTHING`."""
    statement = insert(VehicleRegistration).values(rows)
    await session.execute(
        statement.on_conflict_do_nothing(constraint="uq_vehicle_registrations_key")
    )
    await session.flush()


# ───────────────────── ідемпотентність перезаливання ──────────────────


async def test_reimporting_the_same_year_does_not_duplicate(db_session: AsyncSession) -> None:
    """🔴 Головна властивість схеми: другий прохід того самого року — no-op.

    МВС перезаливає поточний рік **цілком раз на місяць**
    (`update_frequency: once a month`, §2.5.6 п. 1), тобто ті самі дії
    приїжджають знову й знову. Без натурального ключа історія одного авто
    щомісяця відростала б копією — і «чотири перереєстрації» перетворилися б
    на дванадцять за квартал.
    """
    rows = [_action(day, code, source_year=day.year) for day, code in CALIBER_CHAIN]

    await _import(db_session, rows)
    await _import(db_session, rows)
    await _import(db_session, rows)

    stored = await db_session.scalar(
        select(func.count())
        .select_from(VehicleRegistration)
        .where(VehicleRegistration.vin == CALIBER_VIN)
    )

    assert stored == len(CALIBER_CHAIN)


async def test_two_actions_the_same_day_with_different_codes_both_survive(
    db_session: AsyncSession,
) -> None:
    """⚠️ Дві різні дії того самого дня — це норма, і ключ їх розрізняє.

    §2.5.6 п. 5 показує реальний ланцюжок, де 21.01 і 29.01 — різні дії з
    різними кодами (`254` і `440`). Дати там різні, але нічого не заважає їм
    збігтися: подати документи й отримати нове свідоцтво можна за один день.
    Якби ключем була пара `(vin, registered_on)`, друга дія зникла б мовчки.
    """
    same_day = date(2021, 1, 21)
    await _import(
        db_session,
        [
            _action(same_day, 254, source_year=2021),  # належний користувач
            _action(same_day, 440, source_year=2021),  # втрата свідоцтва
        ],
    )

    codes = set(
        await db_session.scalars(
            select(VehicleRegistration.oper_code).where(
                VehicleRegistration.registered_on == same_day
            )
        )
    )

    assert codes == {254, 440}


async def test_the_same_code_twice_a_day_collapses_and_that_is_known(
    db_session: AsyncSession,
) -> None:
    """Чесна фіксація того, що натуральний ключ **губить**.

    Дві дії з однаковим кодом того самого дня на те саме авто злипаються в
    одну. Це свідомий розмін, а не недогляд: розрізнити такі рядки нічим —
    набір не має ні часу дії, ні її номера, — а єдина альтернатива
    (`DELETE WHERE source_year = N` + `INSERT`) відкриває вікно, у якому року
    в базі просто немає. Для питання «скільки було власників» злипання дубля
    того самого типу того самого дня і є бажаною поведінкою.

    Тест стоїть тут, щоб наступний розробник побачив цю властивість у зеленому
    вигляді, а не відкрив її на проді.
    """
    day = date(2023, 5, 27)
    await _import(
        db_session,
        [_action(day, 315, source_year=2023), _action(day, 315, source_year=2023)],
    )

    stored = await db_session.scalar(
        select(func.count())
        .select_from(VehicleRegistration)
        .where(VehicleRegistration.registered_on == day)
    )

    assert stored == 1


async def test_source_year_survives_reimport_and_is_not_derived_from_the_date(
    db_session: AsyncSession,
) -> None:
    """Дія 2021 року цілком може лежати у файлі 2022-го — і мітка це зберігає.

    Саме тому `source_year` — окрема колонка, а не `registered_on.year`: за нею
    імпортер відрізняє «цей рік ще оновлюється» від «цей уже закритий», і саме
    вона дає аварійний вихід `DELETE WHERE source_year = N`, якщо МВС викладе
    зіпсоване вивантаження.
    """
    await _import(db_session, [_action(date(2021, 12, 30), 315, source_year=2022)])

    row = (await db_session.scalars(select(VehicleRegistration))).one()

    assert row.registered_on.year == 2021
    assert row.source_year == 2022


# ────────────────────────── ланцюжок і порядок ────────────────────────


async def test_chain_reads_in_chronological_order(db_session: AsyncSession) -> None:
    """Ланцюжок читається за датою, хоч у файлі дії лежать не за нею.

    🔴 §2.5.6 п. 5 виміряла: у **25,9 %** історій дії всередині року йдуть у
    файлі не за датою. Покладатися на порядок читання не можна — сортувати
    треба самим, і саме під це складений індекс `(vin, registered_on)`.
    """
    shuffled = [CALIBER_CHAIN[2], CALIBER_CHAIN[0], CALIBER_CHAIN[3], CALIBER_CHAIN[1]]
    await _import(db_session, [_action(day, code, day.year) for day, code in shuffled])

    ordered = list(
        await db_session.scalars(
            select(VehicleRegistration.registered_on)
            .where(VehicleRegistration.vin == CALIBER_VIN)
            .order_by(VehicleRegistration.registered_on)
        )
    )

    assert ordered == [day for day, _ in CALIBER_CHAIN]


# ──────────────────────────── довідник кодів ──────────────────────────


async def test_seed_codes_are_in_the_dictionary(db_session: AsyncSession) -> None:
    """Міграція засіяла довідник — і саме тим, що в `SEED_OPER_CODES`.

    Засів робиться з константи, а не з літерала в міграції, щоб класифікацію
    можна було уточнювати, не переписуючи накочену міграцію. Цей тест тримає
    обидва боки разом: розійдуться — почервоніє.
    """
    stored = {
        code: (name, group)
        for code, name, group in await db_session.execute(
            select(VehicleOperCode.code, VehicleOperCode.name, VehicleOperCode.group)
        )
    }

    for code, name, group in SEED_OPER_CODES:
        assert stored[code] == (name, group), f"код {code} у базі не такий, як у засіві"


def test_seed_has_no_unknown_group() -> None:
    """Засів класифікований повністю: `unknown` — стан кодів, яких ми не бачили.

    Якщо в `SEED_OPER_CODES` з'явиться рядок з групою `unknown`, це означає,
    що хтось вписав туди код, не вирішивши, що він значить, — а сенс засіву
    рівно в тому, щоб 88 % дій мали справжню групу з першої ж хвилини.
    """
    unclassified = [code for code, _, group in SEED_OPER_CODES if group is VehicleOperGroup.UNKNOWN]

    assert not unclassified, f"у засіві є некласифіковані коди: {unclassified}"


def test_seed_covers_every_group_from_the_measurement() -> None:
    """Усі чотири змістові групи §2.5.6 п. 4 представлені в засіві.

    Група без жодного коду означала б, що сценарій («скільки власників»,
    «скільки років в Україні», «чи знімали з обліку») не працює з першого дня.
    """
    seeded = {group for _, _, group in SEED_OPER_CODES}

    assert seeded == set(VehicleOperGroup) - {VehicleOperGroup.UNKNOWN}


async def test_unknown_oper_code_does_not_break_the_import(db_session: AsyncSession) -> None:
    """🔴 Код, якого нема в довіднику, заливається як звичайна дія.

    Це не гіпотеза: §2.5.6 п. 4 виміряла, що у 2026 з'явилося **п'ять** кодів
    (`90`, `231`, `327`, `328`, `562`), яких не було в 2024–2025. FK на
    довідник означав би, що наступний реліз МВС валить увесь місячний імпорт
    через один новий рядок, — тому його тут немає.
    """
    brand_new_code = 562

    await _import(db_session, [_action(date(2026, 2, 14), brand_new_code, source_year=2026)])

    row = (await db_session.scalars(select(VehicleRegistration))).one()
    assert row.oper_code == brand_new_code
    # Довідник про цей код ще не знає — і це штатний стан, а не поломка.
    assert await db_session.get(VehicleOperCode, brand_new_code) is None


async def test_new_code_lands_in_the_dictionary_as_unknown(db_session: AsyncSession) -> None:
    """…а імпортер заводить його в довідник із назвою з реєстру й групою `unknown`.

    Дефолт колонки робить це можливим без жодного рішення людини в мить
    імпорту: користувач одразу бачить справжню назву з реєстру, а
    класифікувати групу людина приходить потім, звичайним `UPDATE`.
    """
    statement = insert(VehicleOperCode).values(
        code=562, name="ЗНЯТТЯ З ОБЛІКУ ЗА ЗАЯВОЮ ВЛАСНИКА (НОВИЙ КОД 2026)"
    )
    await db_session.execute(statement.on_conflict_do_nothing(index_elements=["code"]))
    await db_session.flush()

    stored = await db_session.get(VehicleOperCode, 562)

    assert stored is not None
    assert stored.group is VehicleOperGroup.UNKNOWN


# ────────────────────────── реєстр розшуку ────────────────────────────


async def test_stolen_vehicle_keeps_one_row_per_record(db_session: AsyncSession) -> None:
    """Одне авто може бути в розшуку кількома записами — і вони не злипаються.

    Індекс по `vin` навмисно **не** `UNIQUE`: різні органи можуть оголосити те
    саме авто в розшук окремими записами, і злипання приховало б це від
    користувача. Ідемпотентність тут тримає імпортер (79 тис. записів
    перебудовуються зі знімка цілком — дешево, на відміну від 11,87 млн дій).
    """
    db_session.add_all(
        [
            StolenVehicle(
                vin=CALIBER_VIN,
                seized_on=date(2024, 3, 12),
                brand="DODGE",
                model="CALIBER",
                color="СИНІЙ",
                organ_unit="ГУНП у Київській області",
            ),
            StolenVehicle(
                vin=CALIBER_VIN,
                seized_on=date(2025, 7, 1),
                brand="DODGE",
                model="CALIBER",
                color="СИНІЙ",
                organ_unit="ГУНП у Львівській області",
            ),
        ]
    )
    await db_session.flush()

    stored = await db_session.scalar(
        select(func.count()).select_from(StolenVehicle).where(StolenVehicle.vin == CALIBER_VIN)
    )

    assert stored == 2
