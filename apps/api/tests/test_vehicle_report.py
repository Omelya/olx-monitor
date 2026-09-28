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

Третє: **аукціонний блок грає за тими самими правилами, але його порожнеча
слабша за всі інші.** `auction_lots` наповнюється поштучно й вручну, тож
відсутність лоту не означає навіть того, що ми дивилися — звідси окремий стан
`no_data` («не дивилися») замість `not_found` («прочитали джерело, збігу
немає») і власний сторож проти слів класу «чисте».

За зразком `tests/test_price_benchmark.py` — ті самі фікстури, ті самі помічники
з `tests.conftest`, той самий поділ на сервісні тести й `# ── HTTP ──` унизу.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AuctionLot,
    Filter,
    FilterMatch,
    Listing,
    ListingWatch,
    OdometerUnit,
    RegistryImport,
    StolenVehicle,
    User,
    VehicleOperCode,
    VehicleOperGroup,
    VehicleRegistration,
    VehicleRegistryImport,
)
from app.models.registry_import import REGISTRY_STOLEN_VEHICLES
from app.schemas.vehicle_report import (
    AUCTION_ATTRIBUTION,
    AuctionStatus,
    VehicleReportStatus,
    WantedVerdict,
)
from app.services.vehicle_report import VehicleReportService
from tests.conftest import auth_headers, create_user_with_tokens, error_code

#: Корінь гілки «Легкові автомобілі». ⚠️ У живих даних оголошення в ньому
#: **не лежать** — див. `KIA_CATEGORY`.
CARS_CATEGORY = 108

#: Категорія-марка «Kia» — дитина 108 і рівно те, що стоїть у справжньому
#: оголошенні (`olx.ua/d/uk/obyavlenie/kia-ceed-2009-rk-ID11mboV.html`). Марок
#: під 108 аж 96, і кожне автооголошення живе в одній із них, а не в корені.
KIA_CATEGORY = 1037

#: «Мото» — сестра 108 по «Авто» (1532). Слово «авто» в гілці є, авто немає.
MOTO_CATEGORY = 109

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


async def test_listing_in_a_brand_subcategory_is_a_vehicle(db_session: AsyncSession) -> None:
    """🔴 Оголошення лежить у марці, а не в корені 108 — і звіт має малюватися.

    Це відтворення скарги користувача (задача #1041): жива Kia Ceed має
    `category_id=1037`, а ворота звіту порівнювали категорію **рівністю** з
    108. Під 108 — 96 марок, і в самому корені не лежить жодне оголошення,
    тобто пласка рівність відкидала як «не авто» практично весь легковий
    транспорт OLX. Звідси й `not_a_vehicle` замість звіту на кожній картці.

    Перевіряємо не `found`, а саме «не `not_a_vehicle`»: предмет тесту — ворота,
    а не вміст реєстру.
    """
    user = await _user(db_session, "brand-subcategory@example.com")
    listing = await seed_listing(
        db_session, 5020, category_id=KIA_CATEGORY, raw_params=params(vin_number=VIN)
    )
    await _watched(db_session, user, listing)
    await add_action(db_session, registered_on=date(2023, 6, 1), oper_code=315, brand="KIA")

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.FOUND
    assert report.vin == VIN


async def test_sibling_branch_is_still_not_a_vehicle(db_session: AsyncSession) -> None:
    """Підйом по дереву не має відчинити ворота сестрам 108.

    «Мото» (109) висить під тією ж «Авто» (1532), що й легковики, — саме такі
    категорії найлегше пропустити, якщо звіряти гілку неуважно (наприклад по
    1532). Реєстр МВС, за яким будується звіт, веде легкові авто.
    """
    user = await _user(db_session, "moto@example.com")
    listing = await seed_listing(
        db_session, 5021, category_id=MOTO_CATEGORY, raw_params=params(vin_number=VIN)
    )
    await _watched(db_session, user, listing)
    await add_action(db_session, registered_on=date(2023, 6, 1), oper_code=315)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.NOT_A_VEHICLE
    assert report.vin is None


async def test_unknown_category_is_let_through(db_session: AsyncSession) -> None:
    """`category_id is None` — це «не знаємо», і ворота його пропускають.

    🔴 Рішення свідоме, а не побічний ефект заміни функції: сам помічник
    `is_passenger_car_category(None)` відповідає «ні», тож наївна заміна
    зробила б `not_a_vehicle` ще для одного класу оголошень — тих, у кого
    категорія не доїхала з OLX. Ціна помилки несиметрична: зайвий звіт на
    невідомому предметі нічого не стверджує без валідного VIN, а мовчки
    вимкнений звіт користувач бачить як зламану функцію.
    """
    user = await _user(db_session, "no-category@example.com")
    listing = await seed_listing(
        db_session, 5022, category_id=None, raw_params=params(vin_number=VIN)
    )
    await _watched(db_session, user, listing)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.NOT_FOUND
    assert report.vin == VIN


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


# ────────────────────────────── аукціонний блок ──────────────────────────────
#
# 🔴 Головний тест секції — `test_no_data_is_not_a_clean_car`. Порожнеча тут
# слабша, ніж будь-де у звіті: сховище `auction_lots` наповнюється поштучно й
# вручну, тож відсутність лоту не означає навіть того, що ми дивилися. Решта
# тестів пильнує два числа, які легко зіпсувати мовчки: одиницю пробігу
# (милі/км — різниця в 1,6 раза) і адресу лоту (яка не обчислюється з VIN).


async def add_lot(
    session: AsyncSession,
    *,
    vin: str = VIN,
    source_url: str,
    sold_at: date | None = None,
    **fields: Any,
) -> AuctionLot:
    lot = AuctionLot(
        vin=vin,
        source_url=source_url,
        sold_at=sold_at,
        fetched_at=datetime.now(UTC),
        **fields,
    )
    session.add(lot)
    await session.flush()
    return lot


async def test_auction_no_vin_when_there_is_nothing_to_search_by(
    db_session: AsyncSession,
) -> None:
    """Без VIN аукціонний блок — `no_vin`, і він є (а не `None`).

    Порожнеча має ім'я й тут: блок приходить завжди, щоб UI показав названий
    текст, а не сховав розділ і не намалював спіннер.
    """
    user = await _user(db_session, "auction-no-vin@example.com")
    listing = await seed_listing(db_session, 5101, raw_params=params(car_brand="Tesla"))
    await _watched(db_session, user, listing)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.auction.status is AuctionStatus.NO_VIN
    assert report.auction.lots == ()


async def test_auction_no_vin_for_invalid_vin_too(db_session: AsyncSession) -> None:
    """Невалідний VIN — теж `no_vin`: шукати за ним у лотах так само не можна.

    Та сама засада, що й у реєстрі: м'яке зіставлення дало 1,7 % хибних
    звинувачень, і аукціонний лот на чужому авто був би рівно таким самим
    хибним звинуваченням.
    """
    user = await _user(db_session, "auction-invalid-vin@example.com")
    listing = await seed_listing(db_session, 5102, raw_params=params(vin_number="1111111"))
    await _watched(db_session, user, listing)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.auction.status is AuctionStatus.NO_VIN
    assert report.auction.lots == ()


async def test_no_data_is_not_a_clean_car(db_session: AsyncSession) -> None:
    """🔴 VIN є, лота в сховищі немає — `no_data`, і це не означає **нічого**.

    Найнебезпечніше місце аукціонного блоку й пряма аналогія до
    `test_not_found_is_not_a_clean_car` для реєстру МВС — але тут твердження
    ще слабше. Реєстр ми читаємо знімком цілком, тож `not_found` принаймні
    означає «шукали й не знайшли». Сховище аукціонних лотів наповнюється
    **поштучно**: відсутність рядка означає «до цього VIN не дійшли руки».

    Тому стан і названий `no_data`, а не `not_found` і тим паче не `clean`:
    сервіс не має права видати тут нічого, що клієнт прочитає як «авто не з
    аукціону» чи «аварій не було».
    """
    user = await _user(db_session, "auction-no-data@example.com")
    listing = await seed_listing(db_session, 5103, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.auction.status is AuctionStatus.NO_DATA
    assert report.auction.lots == ()
    # 🔴 Сторож імені: `not_found` у цьому блоці означав би «джерело прочитали
    # цілком, збігу немає» — твердження, якого наше сховище не витримує.
    assert report.auction.status.value == "no_data"
    assert report.auction.status.value != "not_found"


async def test_found_lot_carries_metadata_and_source_url(db_session: AsyncSession) -> None:
    """Лот є — віддаємо метадані й адресу сторінки **як є з бази**."""
    user = await _user(db_session, "auction-found@example.com")
    listing = await seed_listing(db_session, 5104, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    url = (
        "https://bidfax.info/volkswagen/passat/25493205-"
        "volkswagen-passat-2008-grey-vin-wvwzzz1jz3w386752.html"
    )
    await add_lot(
        db_session,
        source_url=url,
        sold_at=date(2021, 6, 14),
        lot_number="25493205",
        auction="Copart",
        sale_price=Decimal("4325.00"),
        currency="USD",
        odometer_value=145_320,
        odometer_unit=OdometerUnit.MI,
        primary_damage="REAR END",
        title_status="SALVAGE",
        make="VOLKSWAGEN",
        model="PASSAT",
        year=2008,
        color="GREY",
    )

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.auction.status is AuctionStatus.FOUND
    assert len(report.auction.lots) == 1
    lot = report.auction.lots[0]
    # 🔴 Адреса — дослівно з бази: жодної добудови, нормалізації чи параметрів.
    # Сконструйоване посилання вже приводило на загальний каталог (§2.5.8 п. 3).
    assert lot.source_url == url
    assert lot.sold_at == date(2021, 6, 14)
    assert lot.sale_price == Decimal("4325.00")
    assert lot.currency == "USD"
    assert lot.primary_damage == "REAR END"
    assert lot.title_status == "SALVAGE"
    assert (lot.make, lot.model, lot.year, lot.color) == ("VOLKSWAGEN", "PASSAT", 2008, "GREY")


async def test_odometer_needs_its_unit(db_session: AsyncSession) -> None:
    """🔴 Пробіг без одиниці показувати не можна — `has_odometer()` каже «ні».

    На аукціонах США одометр у милях, а в інтерфейсі всюди кілометри: 45 000,
    мовчки підписані як «км», — це помилка в 1,6 раза (справжні 72 400 км) на
    головному числі картки, і в самих даних її не видно. Тому число й одиниця
    або є разом, або числа для показу не існує.
    """
    user = await _user(db_session, "auction-odometer@example.com")
    listing = await seed_listing(db_session, 5105, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_lot(
        db_session,
        source_url="https://bidfax.info/a/b/1-a-vin-x.html",
        sold_at=date(2022, 1, 1),
        odometer_value=45_000,
        odometer_unit=None,
    )

    report = await service(db_session).for_listing(user.id, listing.id)

    lot = report.auction.lots[0]
    assert lot.odometer_value == 45_000
    assert lot.odometer_unit is None
    assert lot.has_odometer() is False


async def test_odometer_with_unit_is_showable(db_session: AsyncSession) -> None:
    """Число з одиницею — повне, показувати можна."""
    user = await _user(db_session, "auction-odometer-ok@example.com")
    listing = await seed_listing(db_session, 5106, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_lot(
        db_session,
        source_url="https://bidfax.info/a/b/2-a-vin-x.html",
        sold_at=date(2022, 1, 1),
        odometer_value=45_000,
        odometer_unit=OdometerUnit.MI,
    )

    report = await service(db_session).for_listing(user.id, listing.id)

    lot = report.auction.lots[0]
    assert lot.has_odometer() is True
    assert lot.odometer_unit is OdometerUnit.MI


async def test_several_lots_are_all_returned_newest_first(db_session: AsyncSession) -> None:
    """🔴 Авто продавали двічі — показуємо **обидва** лоти, свіжіший першим.

    Обґрунтування вибору (його ж просить контракт): послідовність продажів і є
    аукціонною історією, заради якої сховище заведене. «Два роки тому це авто
    вже було в тоталі» — рівно те, що покупець мусить побачити, тож згорнути
    історію до останнього лоту означало б приховати найцікавіше. Саме тому й
    унікальність у таблиці стоїть на `source_url`, а не на `vin`.
    """
    user = await _user(db_session, "auction-two-lots@example.com")
    listing = await seed_listing(db_session, 5107, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_lot(
        db_session,
        source_url="https://bidfax.info/a/b/old-vin-x.html",
        sold_at=date(2019, 3, 4),
        primary_damage="FRONT END",
    )
    await add_lot(
        db_session,
        source_url="https://bidfax.info/a/b/new-vin-x.html",
        sold_at=date(2023, 8, 21),
        primary_damage="ALL OVER",
    )

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.auction.status is AuctionStatus.FOUND
    assert [lot.sold_at for lot in report.auction.lots] == [date(2023, 8, 21), date(2019, 3, 4)]
    assert [lot.primary_damage for lot in report.auction.lots] == ["ALL OVER", "FRONT END"]


async def test_lot_without_sale_date_goes_last(db_session: AsyncSession) -> None:
    """Лот без розпізнаної дати не вдає найсвіжішу подію — він іде в кінець."""
    user = await _user(db_session, "auction-nulls-last@example.com")
    listing = await seed_listing(db_session, 5108, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_lot(db_session, source_url="https://bidfax.info/a/b/undated-vin-x.html", sold_at=None)
    await add_lot(
        db_session,
        source_url="https://bidfax.info/a/b/dated-vin-x.html",
        sold_at=date(2020, 5, 5),
    )

    report = await service(db_session).for_listing(user.id, listing.id)

    assert [lot.sold_at for lot in report.auction.lots] == [date(2020, 5, 5), None]


async def test_lot_of_another_vin_is_not_shown(db_session: AsyncSession) -> None:
    """Зчеплення — лише за точною рівністю VIN, як і всюди в цьому звіті."""
    user = await _user(db_session, "auction-other-vin@example.com")
    listing = await seed_listing(db_session, 5109, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_lot(
        db_session,
        vin="5YJSA1E47LF415653",
        source_url="https://bidfax.info/tesla/model-s/1-vin-y.html",
        sold_at=date(2021, 1, 1),
    )

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.auction.status is AuctionStatus.NO_DATA
    assert report.auction.lots == ()


async def test_auction_lot_is_independent_of_the_registry(db_session: AsyncSession) -> None:
    """Лот знайшовся, а в реєстрі МВС порожньо — обидва стани співіснують.

    Це не крайній випадок, а типова історія ввезеного авто: після аукціону
    його пригнали, і якщо відтоді воно не перереєстровувалося, реєстр мовчить.
    Блоки відповідають на різні питання й не мають підміняти один одного.
    """
    user = await _user(db_session, "auction-independent@example.com")
    listing = await seed_listing(db_session, 5110, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    await add_lot(
        db_session,
        source_url="https://bidfax.info/a/b/independent-vin-x.html",
        sold_at=date(2022, 2, 2),
    )

    report = await service(db_session).for_listing(user.id, listing.id)

    assert report.status is VehicleReportStatus.NOT_FOUND
    assert report.auction.status is AuctionStatus.FOUND


async def test_endpoint_returns_the_auction_block(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Маршрут віддає аукціонний блок — із посиланням і без жодного зображення."""
    tokens = await create_user_with_tokens(client, "http-auction@example.com")
    user = await db_session.scalar(select(User).where(User.email == "http-auction@example.com"))
    assert user is not None
    listing = await seed_listing(db_session, 6101, raw_params=params(vin_number=VIN))
    await _watched(db_session, user, listing)
    url = "https://bidfax.info/tesla/model-s/25493205-tesla-model-s-2020-blue-vin-x.html"
    await add_lot(
        db_session,
        source_url=url,
        sold_at=date(2021, 6, 14),
        odometer_value=145_320,
        odometer_unit=OdometerUnit.MI,
        title_status="SALVAGE",
    )
    await db_session.commit()

    response = await client.get(
        f"/listings/{listing.id}/vehicle-report",
        headers=auth_headers(tokens["access_token"]),
    )

    assert response.status_code == 200
    auction = response.json()["auction"]
    assert auction["status"] == "found"
    assert auction["lots"][0]["source_url"] == url
    assert auction["lots"][0]["odometer_unit"] == "mi"
    # 🔴 Фото в контракті немає взагалі — ні полів, ні місця «на майбутнє».
    assert not [key for key in auction["lots"][0] if "photo" in key or "image" in key]


async def test_endpoint_auction_block_is_present_without_vin(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Без VIN блок усе одно приходить — названим станом, а не `null`.

    `null` замість блоку UI показав би спіннером або сховав би розділ, тобто
    сказав би мовчанням «усе гаразд».
    """
    tokens = await create_user_with_tokens(client, "http-auction-no-vin@example.com")
    user = await db_session.scalar(
        select(User).where(User.email == "http-auction-no-vin@example.com")
    )
    assert user is not None
    listing = await seed_listing(db_session, 6102, raw_params=params(car_brand="Tesla"))
    await _watched(db_session, user, listing)
    await db_session.commit()

    response = await client.get(
        f"/listings/{listing.id}/vehicle-report",
        headers=auth_headers(tokens["access_token"]),
    )

    assert response.status_code == 200
    assert response.json()["auction"] == {
        "status": "no_vin",
        "lots": [],
        "attribution": AUCTION_ATTRIBUTION,
    }
