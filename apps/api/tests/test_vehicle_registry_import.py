"""Імпортер реєстру МВС робить те, заради чого його так спроєктували.

Чотири властивості, кожна з яких коштувала окремого рішення, і кожна з яких
мовчки зламається, якщо її не тримати тестом:

1. **повторний імпорт того самого року не подвоює історію** — натуральний ключ
   `(vin, registered_on, oper_code)` з `ON CONFLICT DO NOTHING`;
2. **закритий рік не качається вдруге** — і перевірка стоїть **до**
   завантаження, а не після: інакше вона економила б лише запис у базу, а
   580 МБ трафіку витрачались би дарма;
3. **невідомий код операції заїжджає в довідник як `unknown` і не валить
   імпорт** — перелік кодів не стабільний між роками (§2.5.6 п. 4);
4. **дата, на яку дані, зберігається** — лаг набору щонайменше 11 днів, і
   панель не має права обіцяти «актуально на сьогодні».

Мережі тут немає: `CkanClient` із `httpx.MockTransport` віддає ті самі
фікстури-CSV, що й `tests/mvs/`. База справжня — бо перевіряється саме
взаємодія з нею.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import (
    VehicleOperCode,
    VehicleOperGroup,
    VehicleRegistration,
    VehicleRegistryImport,
)
from app.mvs import CkanClient, MvsUnknownHeaderError, RegistrationRow
from app.services.vehicle_registry_import import (
    _COLUMNS_PER_ROW,
    _MAX_QUERY_PARAMS,
    RegistryImportReport,
    _as_values,
    _effective_batch_rows,
    import_registry_year,
    is_year_closed,
)
from tests.mvs.conftest import RESOURCE_2026, package_show_payload, zip_csv

TransportFactory = Callable[..., httpx.MockTransport]


@pytest.fixture
def ckan_transport() -> TransportFactory:
    """Той самий підставний транспорт, що в `tests/mvs/conftest.py`.

    Фікстура повторюється, а не переїжджає в корінь: `tests/conftest.py` —
    спільний для всіх 80+ файлів, і тягнути туди обв'язку одного джерела
    означало б піднімати її на кожному прогоні. Спільне тіло живе у
    `tests/mvs/conftest.py` як звичайні функції (`package_show_payload`,
    `zip_csv`) — саме тому воно й імпортується, а не копіюється.
    """

    def build(
        *,
        payload: dict[str, object] | None = None,
        archive: bytes | None = None,
        download_status: int = 200,
    ) -> httpx.MockTransport:
        body = payload if payload is not None else package_show_payload()

        def handler(request: httpx.Request) -> httpx.Response:
            if "package_show" in request.url.path:
                return httpx.Response(200, json=body)
            if "/download/" in request.url.path:
                if download_status != 200:
                    return httpx.Response(download_status)
                return httpx.Response(200, content=archive or zip_csv("reestr-2026"))
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    return build


CALIBER_VIN = "1B3HBG8B38D598442"
OCTAVIA_VIN = "TMBJX41U098840190"

#: Код зі фікстури 2026, якого немає в засіві `SEED_OPER_CODES`.
UNSEEDED_CODE = 231


async def _import(
    session: AsyncSession,
    year: int,
    transport: httpx.MockTransport,
    *,
    force: bool = False,
) -> RegistryImportReport:
    """Прохід імпорту з підставним транспортом — так, як його кличе задача."""
    async with CkanClient(transport=transport) as ckan:
        return await import_registry_year(session, year, ckan=ckan, force=force)


async def _stored(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).select_from(VehicleRegistration)) or 0


# ─────────────────── заливання й ідемпотентність ───────────────────


async def test_a_year_is_imported_with_all_valid_rows(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """Чотири валідні рядки фікстури 2026 доїжджають у таблицю, п'ятий — ні."""
    report = await _import(db_session, 2026, ckan_transport(archive=zip_csv("reestr-2026")))

    assert report.rows_read == 5
    assert report.rows_written == 4
    assert report.rows_skipped_vin == 1
    assert report.rows_skipped_broken == 0
    assert await _stored(db_session) == 4


async def test_reimporting_the_same_year_writes_nothing_new(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """🔴 Щомісячне перезаливання поточного року не подвоює історію.

    `rows_written == 0` на другому проході — це не поломка, а ознака, що
    ідемпотентність працює. Саме тому звіт розрізняє «прочитано» і «додано».
    """
    archive = zip_csv("reestr-2026")
    first = await _import(db_session, 2026, ckan_transport(archive=archive), force=True)
    second = await _import(db_session, 2026, ckan_transport(archive=archive), force=True)

    assert first.rows_written == 4
    assert second.rows_read == 5
    assert second.rows_written == 0
    assert await _stored(db_session) == 4


async def test_source_year_is_the_resource_year_not_the_action_year(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """`source_year` — мітка **файла**, з якого рядок приїхав.

    Не дата дії: в одному річному файлі трапляються дії, датовані іншим роком, і
    саме `source_year` дозволяє потім знайти «усе, що приїхало з цього ресурсу».
    """
    await _import(db_session, 2026, ckan_transport(archive=zip_csv("reestr-2026")))

    years = set(await db_session.scalars(select(VehicleRegistration.source_year)))
    assert years == {2026}


async def test_batching_does_not_change_the_result(
    db_session: AsyncSession,
    ckan_transport: TransportFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Пачка на один рядок дає той самий результат, що й пачка на 5 000.

    Перевіряє, що межа пачки — суто питання пам'яті, а не семантики: хвіст
    після циклу теж записується, і жоден рядок не губиться на межі.
    """
    monkeypatch.setattr(settings, "mvs_import_batch_rows", 1)

    report = await _import(db_session, 2026, ckan_transport(archive=zip_csv("reestr-2026")))

    assert report.rows_written == 4
    assert await _stored(db_session) == 4


async def test_two_formats_land_in_the_same_table(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """🔴 Обидва заголовки заливаються в одну таблицю, і ланцюжок складається.

    Це і є сенс усієї задачі: 20 колонок 2021 і 17 колонок 2026 — різні файли,
    але одна історія одного авто.
    """
    await _import(db_session, 2021, ckan_transport(archive=zip_csv("reestr-2021")))
    await _import(db_session, 2026, ckan_transport(archive=zip_csv("reestr-2026")))

    chain = list(
        await db_session.execute(
            select(VehicleRegistration.registered_on, VehicleRegistration.oper_code)
            .where(VehicleRegistration.vin == CALIBER_VIN)
            .order_by(VehicleRegistration.registered_on)
        )
    )

    assert chain == [
        (date(2021, 3, 6), 315),
        (date(2021, 12, 8), 308),
        (date(2026, 10, 30), 308),
    ]


async def test_two_digit_year_rows_are_stored_with_the_right_date(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """Дата `%d.%m.%y` доїжджає в базу 2023 роком, а не 23-м.

    Наївний `strptime('%d.%m.%Y')` тут упав би на 100 % рядків, а `%y` без
    перевірки міг би дати `0023-04-28`.
    """
    payload = package_show_payload(
        resources=[
            {
                "id": "c3a12388-55c2-4546-8b71-b4b7ff0d8b16",
                "name": "reestrTZ2023",
                "format": "ZIP",
                "size": 110_950_138,
                "last_modified": "2024-01-01T10:08:08.440674",
                "url": "https://data.gov.ua/x/resource/c3a12388/download/reestrtz2023.zip",
            }
        ]
    )
    await _import(
        db_session,
        2023,
        ckan_transport(payload=payload, archive=zip_csv("reestr-2023")),
        force=True,
    )

    dates = set(await db_session.scalars(select(VehicleRegistration.registered_on)))
    assert dates == {date(2023, 5, 27), date(2023, 4, 28)}


# ─────────────────── довідник кодів операцій ───────────────────


async def test_unseen_oper_code_lands_in_the_dictionary_as_unknown(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """🔴 Новий код МВС — це рядок у довіднику з групою `unknown`, не помилка.

    §2.5.6 п. 4: у 2026 з'явилося п'ять кодів, яких не було в 2024–2025. Якби
    новий код валив імпорт, місячний прохід ламався б від чужого релізу.
    """
    report = await _import(db_session, 2026, ckan_transport(archive=zip_csv("reestr-2026")))

    stored = await db_session.get(VehicleOperCode, UNSEEDED_CODE)
    assert stored is not None
    assert stored.group is VehicleOperGroup.UNKNOWN
    assert stored.name == "ПЕРЕРЕЄСТРАЦІЯ ТЗ, ЩО НАЛЕЖИТЬ НЕПОВНОЛІТНЬОМУ"
    # Два коди фікстури 2026 поза засівом: `231` і `50` (ВТОРИННА РЕЄСТРАЦІЯ).
    # Засів — це 19 найчастіших кодів, ≈88 % дій; решта 110 саме так і
    # заводиться імпортером.
    assert report.oper_codes_added == 2
    assert await db_session.get(VehicleOperCode, 50) is not None

    # І сама реєстраційна дія з цим кодом теж доїхала — `oper_code` не FK.
    actions = await db_session.scalar(
        select(func.count())
        .select_from(VehicleRegistration)
        .where(VehicleRegistration.oper_code == UNSEEDED_CODE)
    )
    assert actions == 1


async def test_seeded_codes_keep_their_group_and_name(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """🔴 Імпорт **не затирає** класифікацію, яку вже зробила людина.

    Код `308` у засіві лежить із групою `owner_change`. У фікстурі 2026 його
    назва приїхала іншою (у 2026 МВС її переписало). `DO UPDATE` повернув би
    групу в `unknown` щомісяця й тим ламав би рахунок власників — головне число
    продукту. Тому тут `DO NOTHING`.
    """
    before = await db_session.get(VehicleOperCode, 308)
    assert before is not None
    assert before.group is VehicleOperGroup.OWNER_CHANGE
    original = before.name

    await _import(db_session, 2026, ckan_transport(archive=zip_csv("reestr-2026")))
    db_session.expire_all()

    after = await db_session.get(VehicleOperCode, 308)
    assert after is not None
    assert after.group is VehicleOperGroup.OWNER_CHANGE
    assert after.name == original


# ─────────────────── стан імпорту й закриті роки ───────────────────


async def test_import_state_records_the_data_date(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """🔴 `resource_modified_at` зберігається — панель мусить датувати дані.

    §2.5.6, межа 6: лаг щонайменше 11 днів. Без цього числа інтерфейс сказав би
    «актуально на сьогодні» там, де дані на початок місяця.
    """
    await _import(db_session, 2026, ckan_transport(archive=zip_csv("reestr-2026")))

    state = await db_session.get(VehicleRegistryImport, 2026)
    assert state is not None
    assert state.resource_id == RESOURCE_2026
    assert state.resource_modified_at == datetime(2026, 9, 1, 11, 2, 10, 508375, tzinfo=UTC)
    assert state.rows_read == 5
    assert state.rows_written == 4
    assert state.rows_skipped_vin == 1


async def test_current_year_is_not_marked_closed(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """Поточний рік лишається відкритим — його перезаливають щомісяця."""
    await _import(db_session, 2026, ckan_transport(archive=zip_csv("reestr-2026")))

    state = await db_session.get(VehicleRegistryImport, 2026)
    assert state is not None
    assert state.is_closed is False


async def test_a_past_year_is_marked_closed_after_the_first_import(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """2021 ≤ `mvs_last_closed_year`, тож після першого заливання він закритий."""
    await _import(db_session, 2021, ckan_transport(archive=zip_csv("reestr-2021")))

    state = await db_session.get(VehicleRegistryImport, 2021)
    assert state is not None
    assert state.is_closed is True


async def test_closed_year_is_skipped_without_any_http_request(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """🔴 Закритий і залитий рік не качається — і не робить ЖОДНОГО запиту.

    Перевірка стоїть до завантаження навмисно: інакше вона економила б запис у
    базу, а 104 МБ трафіку й 770 МБ розбору витрачалися б дарма. Тому тут
    рахуються саме HTTP-запити, а не рядки в базі.
    """
    requests: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url)
        if "package_show" in request.url.path:
            return httpx.Response(200, json=package_show_payload())
        return httpx.Response(200, content=zip_csv("reestr-2021"))

    transport = httpx.MockTransport(handler)
    first = await _import(db_session, 2021, transport)
    assert first.skipped_closed is False
    made_during_import = len(requests)

    second = await _import(db_session, 2021, transport)

    assert second.skipped_closed is True
    assert second.rows_read == 0
    assert len(requests) == made_during_import, "закритий рік усе одно пішов у мережу"


async def test_force_reimports_a_closed_year(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """`force=True` — ручний перезалив, коли МВС таки перезалило старий рік."""
    archive = zip_csv("reestr-2021")
    await _import(db_session, 2021, ckan_transport(archive=archive))

    forced = await _import(db_session, 2021, ckan_transport(archive=archive), force=True)

    assert forced.skipped_closed is False
    assert forced.rows_read == 10


async def test_is_year_closed_needs_both_conditions(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """«Закритий» = МВС його не міняє **і** ми його вже взяли.

    Закритий рік, якого ми ще не бачили, мусить качатися — це початкове
    наповнення, і без цього перший запуск не залив би нічого.
    """
    assert await is_year_closed(db_session, 2021) is False
    assert await is_year_closed(db_session, 2026) is False

    await _import(db_session, 2021, ckan_transport(archive=zip_csv("reestr-2021")))

    assert await is_year_closed(db_session, 2021) is True
    # Поточний рік не стає закритим від самого факту заливання.
    await _import(db_session, 2026, ckan_transport(archive=zip_csv("reestr-2026")))
    assert await is_year_closed(db_session, 2026) is False


async def test_import_state_is_updated_not_duplicated(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """Один рядок стану на рік: місячний прохід оновлює його, а не плодить журнал."""
    archive = zip_csv("reestr-2026")
    await _import(db_session, 2026, ckan_transport(archive=archive))
    await _import(db_session, 2026, ckan_transport(archive=archive))

    rows = await db_session.scalar(select(func.count()).select_from(VehicleRegistryImport))
    assert rows == 1

    state = await db_session.get(VehicleRegistryImport, 2026)
    assert state is not None
    # Друге заливання нічого не додало — і стан це чесно показує.
    assert state.rows_written == 0


# ─────────────────── поломки джерела ───────────────────


async def test_unknown_header_aborts_the_import(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """🔴 Незнайомий заголовок валить прохід і **не лишає стану про успіх**.

    Якби стан записався, наступний прохід закритого року вважав би його
    залитим — і порожня історія закам'яніла б назавжди.
    """
    transport = ckan_transport(archive=zip_csv("reestr-unknown-header"))

    with pytest.raises(MvsUnknownHeaderError):
        await _import(db_session, 2026, transport)

    assert await db_session.get(VehicleRegistryImport, 2026) is None
    assert await _stored(db_session) == 0


async def test_nothing_is_stored_that_the_privacy_guard_forbids(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """Після справжнього імпорту в базі немає ні держномера, ні КОАТУУ.

    Сітку колонок тримає `tests/test_vehicle_registry_privacy.py`; тут — та сама
    засада, але перевірена **на залитих даних**: у фікстурі 2021 і держномер, і
    код КОАТУУ присутні, тобто їх справді викинули, а не «їх там не було».
    """
    await _import(db_session, 2021, ckan_transport(archive=zip_csv("reestr-2021")))

    rows = list(
        await db_session.execute(
            select(
                VehicleRegistration.vin,
                VehicleRegistration.brand,
                VehicleRegistration.model,
                VehicleRegistration.color,
            ).where(VehicleRegistration.vin == OCTAVIA_VIN)
        )
    )
    assert rows
    flattened = " ".join(str(value) for row in rows for value in row)
    assert "КА3682НК" not in flattened  # N_REG_NEW
    assert "8036100000" not in flattened  # REG_ADDR_KOATUU
    assert "ТСЦ" not in flattened  # DEP


async def test_report_serialises_for_the_celery_result_backend(
    db_session: AsyncSession, ckan_transport: TransportFactory
) -> None:
    """`as_dict()` тієї ж форми, що в `PollResult` — задача 3 віддасть його як є."""
    report = await _import(db_session, 2026, ckan_transport(archive=zip_csv("reestr-2026")))

    payload = report.as_dict()
    assert payload["year"] == 2026
    assert payload["rows_written"] == 4
    # Дата — рядком, щоб JSON-серіалізатор Celery не спіткнувся на datetime.
    assert payload["resource_modified_at"] == "2026-09-01T11:02:10.508375+00:00"


# ─────────────────── межа bind-параметрів PostgreSQL ───────────────────


def test_batch_never_exceeds_the_postgres_parameter_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """🔴 Пачка × 11 колонок не має перевищувати 32 767 параметрів на запит.

    Це не мікрооптимізація, а єдине, що відрізняє робочий імпорт від імпорту,
    який падає завжди. Дефолт 5 000 давав 55 000 параметрів, і живий прохід по
    2021 року вмирав на **першій же** пачці з `InterfaceError`. На фікстурах у
    п'ять рядків цього не видно ніколи — тому межа перевіряється числом, а не
    прогоном.
    """
    for wanted in (1, 100, 2_000, 5_000, 1_000_000):
        monkeypatch.setattr(settings, "mvs_import_batch_rows", wanted)
        rows = _effective_batch_rows()
        assert rows >= 1
        assert rows * _COLUMNS_PER_ROW <= _MAX_QUERY_PARAMS, (
            f"пачка на {rows} рядків дає {rows * _COLUMNS_PER_ROW} параметрів — "
            "PostgreSQL стільки не прийме"
        )


def test_a_modest_batch_setting_is_honoured_as_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """Нижче межі число беруть як задано — обрізання не має бути самодіяльністю."""
    monkeypatch.setattr(settings, "mvs_import_batch_rows", 500)

    assert _effective_batch_rows() == 500


def test_the_row_column_count_matches_what_is_actually_written() -> None:
    """`_COLUMNS_PER_ROW` мусить дорівнювати реальній ширині рядка.

    Константа, з якої рахується межа, — це друге місце, де записано число
    колонок. Розійдеться з першим (додали колонку в `_as_values`, забули тут) —
    і межа знову стане неправильною, тихо.
    """
    row = RegistrationRow(
        vin="JTDBR32E060123456",
        registered_on=date(2021, 5, 5),
        oper_code=100,
        oper_name="ПЕРВИННА РЕЄСТРАЦІЯ",
        brand="TOYOTA",
        model="COROLLA",
        make_year=2010,
        color="СІРИЙ",
        body="СЕДАН",
        fuel="БЕНЗИН",
        capacity=1598,
    )

    assert len(_as_values(row, 2021)) == _COLUMNS_PER_ROW
