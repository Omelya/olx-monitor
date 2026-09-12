"""Звіт про авто: кожен стан під окремим тестом, і порожній — нарівні з повним.

🔴 **Головне, що перевіряє цей модуль, — це не «знайшли історію», а чотири
різні способи її не знайти.** `no_vin` (73 % оголошень), `invalid_vin`,
`not_a_vehicle` і `not_found` — окремі твердження про світ, і жодне з них не
можна звести до іншого. Найнебезпечніша помилка, яку тут ловлять, —
`not_found`, прочитаний як «авто чисте»: реєстр веде дії з 2021 року, тож
відсутність записів не виправдовує авто.

Друге, заради чого модуль існує: **технічні дії не є зміною власника**. Приклад
узятий із §2.5.6 п. 5 — те саме авто з кодами `254` («належний користувач») і
`440` («втрата свідоцтва»): без поділу на групи одна господиня перетворилася б
на трьох власників.

За зразком `tests/test_price_benchmark.py` — ті самі фікстури, ті самі помічники
з `tests.conftest`, той самий поділ на сервісні тести й `# ── HTTP ──` унизу.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Filter,
    FilterMatch,
    Listing,
    ListingWatch,
    RegistryImport,
    StolenVehicle,
    User,
    VehicleOperCode,
    VehicleOperGroup,
    VehicleRegistration,
    VehicleRegistryImport,
)
from app.models.registry_import import REGISTRY_STOLEN_VEHICLES
from app.schemas.vehicle_report import VehicleReportStatus, WantedVerdict
from app.services.vehicle_report import VehicleReportService
from tests.conftest import auth_headers, create_user_with_tokens, error_code

#: Категорія «Легкові автомобілі» — єдина, де VIN узагалі буває.
CARS_CATEGORY = 108

#: Валідний VIN: 17 знаків, без `I`, `O`, `Q`.
VIN = "WVWZZZ1JZ3W386752"

#: Рік набору МВС, за яким тести перевіряють свіжість.
SOURCE_YEAR = 2024


def params(**values: Any) -> list[dict[str, Any]]:
    """`params[]` оголошення в тому вигляді, у якому його віддає OLX.

    Значення — голим рядком: поля типу `input` (а VIN саме таке) приходять
    без обгортки `{"key": …}`, на відміну від `select`.
    """
    return [
        {"key": key, "name": key, "type": "input", "value": value} for key, value in values.items()
    ]


async def seed_listing(
    session: AsyncSession,
    olx_id: int,
    *,
    category_id: int | None = CARS_CATEGORY,
    raw_params: list[dict[str, Any]] | None = None,
) -> Listing:
    listing = Listing(
        olx_id=olx_id,
        url=f"https://www.olx.ua/d/uk/obyavlenie/test-ID{olx_id}.html",
        title="Оголошення",
        category_id=category_id,
        raw={"id": olx_id, "params": raw_params or []},
    )
    session.add(listing)
    await session.flush()
    return listing


async def add_action(
    session: AsyncSession,
    *,
    vin: str = VIN,
    registered_on: date,
    oper_code: int,
    **attributes: Any,
) -> None:
    session.add(
        VehicleRegistration(
            vin=vin,
            registered_on=registered_on,
            oper_code=oper_code,
            source_year=SOURCE_YEAR,
            **attributes,
        )
    )
    await session.flush()


async def mark_stolen_snapshot(session: AsyncSession, *, rows: int = 1) -> None:
    """Мітка «знімок розшуку заливався» — без неї вердикт завжди `unknown`."""
    session.add(
        RegistryImport(
            dataset=REGISTRY_STOLEN_VEHICLES,
            imported_at=datetime.now(UTC),
            rows=rows,
        )
    )
    await session.flush()


def service(session: AsyncSession) -> VehicleReportService:
    return VehicleReportService(session)


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _watched(session: AsyncSession, user: User, listing: Listing) -> None:
    session.add(ListingWatch(user_id=user.id, listing_id=listing.id))
    await session.flush()


# ───────────────────────────────── стани звіту ─────────────────────────────────


async def test_no_vin_is_a_named_state(db_session: AsyncSession) -> None:
    """Продавець не вказав VIN — `no_vin`, а не помилка й не порожнеча.

    Це найчастіший стан звіту (73 % оголошень), тому він і стоїть першим.
    """
    user = await _user(db_session, "no-vin@example.com")
    listing = await seed_listing(db_session, 5001, raw_params=params(car_brand="Volkswagen"))
    await _watched(db_session, user, listing)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.NO_VIN
    assert report.vin is None
    assert report.owner_changes is None
    assert report.actions == ()
    # Розшук теж мовчить: шукати за маркою заборонено свідомо.
    assert report.wanted is WantedVerdict.UNKNOWN
    # Те, що каже саме оголошення, лишається — воно є навіть без VIN.
    assert report.listing is not None
    assert report.listing.brand == "Volkswagen"


async def test_invalid_vin_is_not_no_vin(db_session: AsyncSession) -> None:
    """У полі VIN написане не-VIN — окремий стан, а не «VIN не вказано».

    Різниця для користувача істотна: у першому випадку питати нема кого, у
    другому продавця варто перепитати. `1111111` — реальний приклад із §2.5.5.
    """
    user = await _user(db_session, "invalid-vin@example.com")
    listing = await seed_listing(db_session, 5002, raw_params=params(vin_number="1111111"))
    await _watched(db_session, user, listing)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.INVALID_VIN
    # 🔴 За невалідним VIN не шукали ніде — саме м'яке зіставлення давало
    # 1,7 % хибних звинувачень.
    assert report.vin is None
    assert report.wanted is WantedVerdict.UNKNOWN


async def test_not_a_vehicle_state(db_session: AsyncSession) -> None:
    """Оголошення не з категорії авто — `not_a_vehicle`, а не `no_vin`.

    Писати «продавець не вказав VIN» на оголошенні про диван безглуздо.
    """
    user = await _user(db_session, "not-a-vehicle@example.com")
    listing = await seed_listing(db_session, 5003, category_id=1, raw_params=[])
    await _watched(db_session, user, listing)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.NOT_A_VEHICLE


async def test_valid_vin_on_non_vehicle_is_still_not_a_vehicle(
    db_session: AsyncSession,
) -> None:
    """🔴 Категорію перевіряємо ДО VIN, а не лише коли VIN не знайшовся.

    У запчастини чи причепа в `vin_number` цілком може лежати справжній VIN
    донорського авто. Якби категорію перевіряли лише на порожньому VIN, звіт
    про двері від Passat показав би ланцюжок чужих власників — а в найгіршому
    разі й «авто в розшуку» на оголошенні про запчастину.
    """
    user = await _user(db_session, "parts@example.com")
    listing = await seed_listing(
        db_session, 5019, category_id=1147, raw_params=params(vin_number=VIN)
    )
    await _watched(db_session, user, listing)
    await mark_stolen_snapshot(db_session)
    db_session.add(StolenVehicle(vin=VIN))
    await add_action(db_session, registered_on=date(2023, 1, 1), oper_code=315)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.NOT_A_VEHICLE
    assert report.vin is None
    assert report.actions == ()
    # Головне: жодного обвинувачення на чужому предметі.
    assert report.wanted is WantedVerdict.UNKNOWN


async def test_not_found_is_not_a_clean_car(db_session: AsyncSession) -> None:
    """🔴 VIN валідний, записів немає — `not_found`, і це НЕ «авто чисте».

    Найнебезпечніше місце всього звіту. Реєстр веде дії з 2021 року, тож
    відсутність записів означає лише «після 2021 не перереєстровували» — 21,1 %
    валідних VIN-ів. Тест пильнує, щоб стан не з'їхав у `found` з порожнім
    ланцюжком, який UI показав би як пройдену перевірку.
    """
    user = await _user(db_session, "not-found@example.com")
    listing = await seed_listing(db_session, 5004, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.NOT_FOUND
    assert report.vin == VIN
    assert report.actions == ()
    # Лічильника немає — рахувати нема чого. Нуль тут був би твердженням
    # «власників не міняли», якого дані не витримують.
    assert report.owner_changes is None
    assert report.scrapped is None


async def test_found_reports_registry_attributes(db_session: AsyncSession) -> None:
    """Є записи — `found`, зі звіркою «реєстр каже vs оголошення каже»."""
    user = await _user(db_session, "found@example.com")
    listing = await seed_listing(
        db_session,
        5005,
        raw_params=params(vin_number=VIN, car_brand="Volkswagen", color="білий"),
    )
    await _watched(db_session, user, listing)
    await add_action(
        db_session,
        registered_on=date(2023, 4, 17),
        oper_code=315,
        brand="VOLKSWAGEN",
        model="PASSAT",
        make_year=2008,
        color="СІРИЙ",
    )

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.FOUND
    assert report.registry is not None
    assert report.registry.brand == "VOLKSWAGEN"
    assert report.registry.make_year == 2008
    # Цінність саме в розбіжності: реєстр каже «СІРИЙ», оголошення — «білий».
    assert report.registry.color == "СІРИЙ"
    assert report.listing is not None
    assert report.listing.color == "білий"
    assert report.owner_changes == 1


async def test_lowercase_vin_in_listing_still_matches(db_session: AsyncSession) -> None:
    """VIN у нижньому регістрі з пробілами доїжджає до збігу.

    Обидва боки йдуть через `normalize_vin`, тож продавець може писати як
    завгодно — інакше «нічого не знайшли» було б наслідком регістру.
    """
    user = await _user(db_session, "lowercase-vin@example.com")
    listing = await seed_listing(
        db_session, 5006, raw_params=params(vin_number=f"  {VIN.lower()} ")
    )
    await _watched(db_session, user, listing)
    await add_action(db_session, registered_on=date(2022, 1, 5), oper_code=315)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.FOUND
    assert report.vin == VIN


async def test_listing_attributes_read_both_param_shapes(db_session: AsyncSession) -> None:
    """Атрибути оголошення читаються і з `select`, і з `input`.

    ⚠️ У зразках розвідки є лише `select` і `price`, тож форма `value` для
    текстових полів не зафіксована: беремо обидві. Тут же перевіряється
    приведення об'єму двигуна — OLX пише **літри** (`1.968`), реєстр зберігає
    **см³** (`1968`), і без перерахунку звірка показувала б розбіжність там,
    де її немає.
    """
    user = await _user(db_session, "shapes@example.com")
    listing = await seed_listing(
        db_session,
        5018,
        raw_params=[
            {"key": "vin_number", "type": "input", "value": VIN},
            {"key": "car_brand", "type": "select", "value": {"key": "vw", "label": "Volkswagen"}},
            {"key": "motor_year", "type": "input", "value": "2008"},
            {"key": "motor_engine_size_litre", "type": "input", "value": "1.968"},
        ],
    )
    await _watched(db_session, user, listing)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.listing is not None
    assert report.listing.brand == "Volkswagen"
    assert report.listing.make_year == 2008
    # 1,968 л → 1968 см³, в одиницях реєстру.
    assert report.listing.capacity == 1968


# ─────────────────────────── ланцюжок і лічильник ───────────────────────────


async def test_actions_sorted_by_date_not_by_row_order(db_session: AsyncSession) -> None:
    """🔴 Ланцюжок сортуємо ми, за `registered_on`.

    У файлі МВС 25,9 % історій лежать не за датою, і індекс
    `(vin, registered_on)` існує саме для цього. Рядки тут додані навмисно
    впереміш: якщо сортування зникне, тест побачить порядок вставки.
    """
    user = await _user(db_session, "sorted@example.com")
    listing = await seed_listing(db_session, 5007, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_action(db_session, registered_on=date(2024, 6, 1), oper_code=315)
    await add_action(db_session, registered_on=date(2021, 3, 2), oper_code=100)
    await add_action(db_session, registered_on=date(2023, 4, 17), oper_code=308)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert [action.registered_on for action in report.actions] == [
        date(2021, 3, 2),
        date(2023, 4, 17),
        date(2024, 6, 1),
    ]


async def test_technical_actions_are_not_owner_changes(db_session: AsyncSession) -> None:
    """🔴 `254` і `440` — технічні дії, а не зміна власника (§2.5.6 п. 5).

    Реальний приклад із розвідки: те саме авто, «належний користувач.
    реєстрація» і «перереєстрація при втраті свідоцтва». Без поділу на групи
    одна господиня авто перетворилася б на трьох власників — саме цю помилку
    тест і ловить.
    """
    user = await _user(db_session, "technical@example.com")
    listing = await seed_listing(db_session, 5008, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_action(db_session, registered_on=date(2021, 5, 4), oper_code=315)
    await add_action(db_session, registered_on=date(2022, 2, 8), oper_code=254)
    await add_action(db_session, registered_on=date(2023, 9, 1), oper_code=440)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert len(report.actions) == 3
    # Дії видно всі три, але власник змінювався один раз.
    assert report.owner_changes == 1
    groups = {action.oper_code: action.group for action in report.actions}
    assert groups[254] is VehicleOperGroup.TECHNICAL
    assert groups[440] is VehicleOperGroup.TECHNICAL
    assert groups[315] is VehicleOperGroup.OWNER_CHANGE


async def test_unknown_code_is_kept_but_not_counted(db_session: AsyncSession) -> None:
    """Код, якого немає в довіднику, лишається в ланцюжку, але не в лічильнику.

    Зникнути з ланцюжка він не має права (дія все ж була), а рахувати його як
    зміну власника ми не можемо — ми не знаємо, що це.
    """
    user = await _user(db_session, "unknown-code@example.com")
    listing = await seed_listing(db_session, 5009, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_action(db_session, registered_on=date(2022, 7, 7), oper_code=999)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert len(report.actions) == 1
    assert report.actions[0].group is VehicleOperGroup.UNKNOWN
    assert report.actions[0].name is None
    assert report.owner_changes == 0


async def test_scrapped_is_its_own_field(db_session: AsyncSession) -> None:
    """Код `540` («вибракування») віддається окремим полем, а не рядком у списку.

    Для покупця це найсильніший негативний сигнал, і губитися серед інших дій
    він не має.
    """
    user = await _user(db_session, "scrapped@example.com")
    listing = await seed_listing(db_session, 5010, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_action(db_session, registered_on=date(2024, 1, 9), oper_code=540)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.scrapped is True
    assert report.actions[0].group is VehicleOperGroup.DEREGISTRATION


async def test_registry_attributes_survive_empty_latest_action(
    db_session: AsyncSession,
) -> None:
    """Звірка збирається по полю, а не «останній рядок цілком».

    У технічних діях атрибути часто порожні; брати останній рядок цілком
    означало б втратити марку через те, що остання дія була технічною.
    """
    user = await _user(db_session, "attributes@example.com")
    listing = await seed_listing(db_session, 5011, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_action(
        db_session,
        registered_on=date(2021, 1, 1),
        oper_code=100,
        brand="VOLKSWAGEN",
        model="PASSAT",
    )
    await add_action(db_session, registered_on=date(2024, 1, 1), oper_code=440)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.registry is not None
    assert report.registry.brand == "VOLKSWAGEN"
    assert report.registry.model == "PASSAT"


async def test_registry_attributes_prefer_the_newest_value(
    db_session: AsyncSession,
) -> None:
    """Коли значення є у двох діях, перемагає **новіше**.

    Тут обидві дії заповнені й сперечаються за той самий колір: авто
    перефарбували й перереєстрували (код `390`). Без пріоритету новішого запису
    звіт показував би колір 2021 року на авто, яке вже два роки як інше, —
    тобто саме ту розбіжність, заради якої звірку й роблять.
    """
    user = await _user(db_session, "newest-wins@example.com")
    listing = await seed_listing(db_session, 5020, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_action(db_session, registered_on=date(2021, 1, 1), oper_code=100, color="СИНІЙ")
    await add_action(db_session, registered_on=date(2024, 1, 1), oper_code=390, color="ЧЕРВОНИЙ")

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.registry is not None
    assert report.registry.color == "ЧЕРВОНИЙ"


# ──────────────────────────────── розшук ────────────────────────────────


async def test_wanted_on_exact_vin_match(db_session: AsyncSession) -> None:
    """Точний збіг повного VIN — `wanted`."""
    user = await _user(db_session, "wanted@example.com")
    listing = await seed_listing(db_session, 5012, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await mark_stolen_snapshot(db_session)
    db_session.add(StolenVehicle(vin=VIN, seized_on=date(2024, 3, 3), brand="VOLKSWAGEN"))
    await db_session.flush()

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.wanted is WantedVerdict.WANTED


async def test_not_wanted_requires_a_snapshot(db_session: AsyncSession) -> None:
    """Збігу немає, але знімок заливався — `not_wanted`."""
    user = await _user(db_session, "not-wanted@example.com")
    listing = await seed_listing(db_session, 5013, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await mark_stolen_snapshot(db_session)
    db_session.add(StolenVehicle(vin="JH4KA7561PC008269"))
    await db_session.flush()

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.wanted is WantedVerdict.NOT_WANTED


async def test_wanted_unknown_when_snapshot_never_imported(db_session: AsyncSession) -> None:
    """🔴 Знімок не заливався — `unknown`, а не `not_wanted`.

    Порожня таблиця означає «ми не перевіряли». Сказати тут «не в розшуку»
    означало б дати обіцянку, якої ми не давали, — і саме цю підміну тест
    стереже.
    """
    user = await _user(db_session, "wanted-unknown@example.com")
    listing = await seed_listing(db_session, 5014, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    # Жодного `RegistryImport` — знімок не заливався.

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.wanted is WantedVerdict.UNKNOWN


async def test_partial_vin_does_not_match_wanted(db_session: AsyncSession) -> None:
    """Підрядок VIN у розшуку збігом НЕ вважається.

    М'яке зіставлення дало 1,7 % хибних звинувачень (§2.5.5 п. 4), і тест
    пильнує, щоб у запиті ніколи не з'явився `LIKE`.
    """
    user = await _user(db_session, "partial@example.com")
    listing = await seed_listing(db_session, 5015, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await mark_stolen_snapshot(db_session)
    # 🔴 Небезпечний напрямок саме цей: у розшуку лежить КОРОТКИЙ «номер
    # кузова», що є підрядком нашого 17-знакового VIN. Наївний
    # `vin LIKE '%' || stolen || '%'` тут дав би «авто в розшуку» — і це і є
    # ті 1,7 % хибних звинувачень. Точна рівність його не дає.
    db_session.add(StolenVehicle(vin=VIN[:8]))
    await db_session.flush()

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.wanted is WantedVerdict.NOT_WANTED


# ──────────────────────────────── свіжість ────────────────────────────────


async def test_freshness_comes_from_the_newest_year(db_session: AsyncSession) -> None:
    """Свіжість беремо з найновішого року набору."""
    user = await _user(db_session, "freshness@example.com")
    listing = await seed_listing(db_session, 5016, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_action(db_session, registered_on=date(2023, 1, 1), oper_code=315)
    db_session.add_all(
        [
            VehicleRegistryImport(
                source_year=2023,
                resource_id="resource-2023",
                resource_modified_at=datetime(2024, 1, 1, tzinfo=UTC),
            ),
            VehicleRegistryImport(
                source_year=SOURCE_YEAR,
                resource_id="resource-2024",
                resource_modified_at=datetime(2026, 8, 30, tzinfo=UTC),
            ),
        ]
    )
    await db_session.flush()

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.registry_updated_at == datetime(2026, 8, 30, tzinfo=UTC)
    assert report.imported_at is not None


# ──────────────────────────────── видимість ────────────────────────────────


async def test_listing_seen_by_filter_is_visible(db_session: AsyncSession) -> None:
    """Видимість дає не лише стеження, а й знахідка власного фільтра."""
    user = await _user(db_session, "by-filter@example.com")
    listing = await seed_listing(db_session, 5017, raw_params=params(vin_number=VIN))
    own = Filter(user_id=user.id, name="Свій", params={})
    db_session.add(own)
    await db_session.flush()
    db_session.add(FilterMatch(filter_id=own.id, listing_id=listing.id))
    await db_session.flush()

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.NOT_FOUND


# ─────────────────────────────────── HTTP ───────────────────────────────────


async def _watched_listing(
    session: AsyncSession,
    email: str,
    olx_id: int,
    *,
    raw_params: list[dict[str, Any]] | None = None,
    category_id: int | None = CARS_CATEGORY,
) -> Listing:
    listing = await seed_listing(session, olx_id, category_id=category_id, raw_params=raw_params)
    user_id = await session.scalar(select(User.id).where(User.email == email))
    assert user_id is not None
    session.add(ListingWatch(user_id=user_id, listing_id=listing.id))
    await session.flush()
    return listing


async def test_endpoint_returns_full_report(client: AsyncClient, db_session: AsyncSession) -> None:
    """Ендпоінт віддає рівно те, що обіцяє схема, — перевірка контракту."""
    email = "http-report@example.com"
    tokens = await create_user_with_tokens(client, email)
    listing = await _watched_listing(
        db_session, email, 6001, raw_params=params(vin_number=VIN, car_brand="Volkswagen")
    )
    await mark_stolen_snapshot(db_session)
    await add_action(
        db_session,
        registered_on=date(2023, 4, 17),
        oper_code=315,
        brand="VOLKSWAGEN",
        make_year=2008,
    )
    await add_action(db_session, registered_on=date(2021, 3, 2), oper_code=254)
    await db_session.commit()

    response = await client.get(
        f"/listings/{listing.id}/vehicle-report",
        headers=auth_headers(tokens["access_token"]),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "found"
    assert body["vin"] == VIN
    assert body["owner_changes_since_2021"] == 1
    assert body["scrapped"] is False
    assert body["wanted"] == "not_wanted"
    assert [action["registered_on"] for action in body["registry_actions"]] == [
        "2021-03-02",
        "2023-04-17",
    ]
    assert body["registry"]["brand"] == "VOLKSWAGEN"
    assert body["listing"]["brand"] == "Volkswagen"
    # Атрибуція CC BY їде в тілі — щоб UI не вигадував її сам.
    assert "data.gov.ua" in body["attribution"]
    # ⚠️ Пробігу й ДТП у контракті немає й бути не може (критерій 6).
    assert "mileage" not in body
    assert "accidents" not in body


async def test_endpoint_no_vin_is_200_not_404(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Оголошення без VIN — 200 і названий стан, а не 404 і не порожнеча."""
    email = "http-no-vin@example.com"
    tokens = await create_user_with_tokens(client, email)
    listing = await _watched_listing(db_session, email, 6002, raw_params=[])
    await db_session.commit()

    response = await client.get(
        f"/listings/{listing.id}/vehicle-report",
        headers=auth_headers(tokens["access_token"]),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "no_vin"
    assert body["vin"] is None
    assert body["registry_actions"] == []
    assert body["owner_changes_since_2021"] is None
    assert body["wanted"] == "unknown"


async def test_endpoint_requires_auth(client: AsyncClient) -> None:
    """Без токена — 401, як і всюди."""
    response = await client.get("/listings/1/vehicle-report")

    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


async def test_endpoint_hides_foreign_and_missing_alike(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Чуже й неіснуюче оголошення дають **однакову** відповідь.

    Інакше перебором `listing_id` можна було б дізнатися, що чуже оголошення
    існує. Тому тест звіряє не лише коди, а й тіла обох відповідей.
    """
    tokens = await create_user_with_tokens(client, "http-stranger@example.com")
    foreign = await seed_listing(db_session, 6003, raw_params=params(vin_number=VIN))
    await db_session.commit()

    foreign_response = await client.get(
        f"/listings/{foreign.id}/vehicle-report",
        headers=auth_headers(tokens["access_token"]),
    )
    missing_response = await client.get(
        f"/listings/{foreign.id + 10_000}/vehicle-report",
        headers=auth_headers(tokens["access_token"]),
    )

    assert foreign_response.status_code == missing_response.status_code == 404
    assert error_code(foreign_response) == error_code(missing_response) == "listing_not_found"
    assert foreign_response.json() == missing_response.json()


async def test_oper_code_dictionary_is_seeded(db_session: AsyncSession) -> None:
    """Довідник кодів приїжджає міграцією — на нього спираються тести вище."""
    code = await db_session.get(VehicleOperCode, 315)

    assert code is not None
    assert code.group is VehicleOperGroup.OWNER_CHANGE


async def test_garbage_engine_size_does_not_break_the_report(
    db_session: AsyncSession,
) -> None:
    """⚠️ Сміття в об'ємі двигуна не має валити весь звіт.

    `Decimal` мовчки приймає `Infinity` і `1e10000`, а `int()` на них падає.
    Значення приходить із `listings.raw`, тобто з чужих рук, тож без захисту
    маршрут віддавав би 500 через поле, без якого звіт цілком осмислений.
    """
    user = await _user(db_session, "garbage-engine@example.com")
    listing = await seed_listing(
        db_session,
        5021,
        raw_params=params(vin_number=VIN, motor_engine_size_litre="Infinity"),
    )
    await _watched(db_session, user, listing)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.NOT_FOUND
    assert report.listing is None or report.listing.capacity is None
