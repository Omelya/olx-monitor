"""Імпортер реєстру розшуку: фільтр за VIN, заміна знімка й цілість при збої.

Усе — **на фікстурах**, не на живому файлі: 35 МБ у кожному прогоні тестів
зробили б набір залежним від чужої доступності, а числа — плавучими. Живим
прогоном (12.09.2026) перевірено окремо й одноразово лише форму JSON і
порядок величин; те, що з них варто пам'ятати, зафіксовано тут константами й
у докстрінгах.

🔴 Сміття у фікстурах — **виміряне наживо, а не вигадане**. `1111111` і
`123456789` — це дослівно ті два значення, які дали 2 хибні збіги зі 120 у
§2.5.5 п. 4; `0`, `-`, `Б/Н` — найчастіші невалідні значення у знімку
(258 / 66 / 35 входжень). Тест, написаний на вигаданому сміттi, довів би лише
те, що регулярка працює; цей доводить, що вона працює на тому сміттi, яке
джерело справді присилає.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.datagovua import DataGovUaClient, ResourceNotFoundError
from app.models import RegistryImport, StolenVehicle
from app.models.registry_import import REGISTRY_STOLEN_VEHICLES
from app.services.stolen_vehicles import (
    StolenVehicleImportError,
    StolenVehicleRow,
    import_stolen_vehicles,
    last_import_at,
    load_records,
    parse_records,
    replace_snapshot,
)

#: Валідні VIN-и для фікстур: 17 знаків, без `I`, `O`, `Q`.
VIN_A = "WVWZZZ1JZ3W386752"
VIN_B = "JTDKB20U793512345"
VIN_C = "1HGBH41JXMN109186"


def record(**overrides: Any) -> dict[str, Any]:
    """Запис у формі, яку віддає живий `CarsWanted.json`.

    Поля саме ті й саме так названі, як у джерелі, разом із тими, що ми
    свідомо не зберігаємо (`vehiclenumber`, `enginenumber`, `cartype`,
    `insertdate`): фікстура має бути схожа на вхід, а не на нашу таблицю.
    """
    base: dict[str, Any] = {
        "id": "3024054615873087",
        "brand": "ГАЗ",
        "model": "31105",
        "cartype": "Легковий автотранспорт",
        "color": "ЧОРНИЙ",
        "vehiclenumber": "ВТ8360АА",
        "bodynumber": VIN_A,
        "chassisnumber": None,
        "enginenumber": None,
        "illegalseizuredate": "2022-08-05T15:00:00",
        "organunit": "ВІДДІЛЕННЯ ПОЛІЦІЇ №1 БЕРИСЛАВСЬКОГО РВП ГУНП В ХЕРСОНСЬКІЙ ОБЛАСТІ",
        "insertdate": "2022-12-12T00:00:00",
    }
    base.update(overrides)
    return base


# ───────────────────────── розбір і фільтр за VIN ─────────────────────


def test_record_with_a_valid_bodynumber_is_stored() -> None:
    """Звичайний запис: VIN із `bodynumber`, решта полів переїхала як є."""
    rows, total, skipped = parse_records([record()])

    assert (total, skipped) == (1, 0)
    assert len(rows) == 1
    assert rows[0].vin == VIN_A
    assert rows[0].brand == "ГАЗ"
    assert rows[0].model == "31105"
    assert rows[0].color == "ЧОРНИЙ"
    assert rows[0].organ_unit is not None
    assert rows[0].organ_unit.startswith("ВІДДІЛЕННЯ ПОЛІЦІЇ")
    assert rows[0].seized_on is not None
    assert rows[0].seized_on.isoformat() == "2022-08-05"


@pytest.mark.parametrize(
    "garbage",
    [
        # 🔴 Рівно ті два значення, що дали хибні збіги в живому прогоні.
        pytest.param("1111111", id="seven-ones"),
        pytest.param("123456789", id="digits-in-a-row"),
        # Найчастіше сміття знімка 12.09.2026, з кількістю входжень.
        pytest.param("0", id="zero-258-times"),
        pytest.param("-", id="dash-66-times"),
        pytest.param("Б/Н", id="bez-nomera-35-times"),
        # Короткий номер кузова радянського авто — не сміття й не VIN.
        pytest.param("31105050050432", id="soviet-body-number"),
        # 16 і 18 знаків: довжина поруч із правильною не проходить.
        pytest.param("WVWZZZ1JZ3W38675", id="sixteen-chars"),
        pytest.param("WVWZZZ1JZ3W3867521", id="eighteen-chars"),
        # `I`, `O`, `Q` заборонені за ISO 3779 — рівно 17 знаків не рятує.
        pytest.param("WVWZZZ1JZ3W38675O", id="contains-letter-o"),
    ],
)
def test_record_without_a_valid_vin_is_dropped_entirely(garbage: str) -> None:
    """🔴 Головне правило: невалідний VIN → запис не зберігається взагалі.

    Не «зберігається з `vin = NULL`» і не «зберігається як є»: рядок, якого
    неможливо зчепити з оголошенням, у таблиці вміє лише помилково спрацювати.
    """
    rows, total, skipped = parse_records([record(bodynumber=garbage, chassisnumber=garbage)])

    assert rows == []
    assert (total, skipped) == (1, 1)


def test_chassisnumber_rescues_a_record_whose_bodynumber_is_not_a_vin() -> None:
    """Порожній `bodynumber` при валідному `chassisnumber` — запис береться.

    На живому знімку так рятується 7 897 записів: у них номер кузова не VIN, а
    VIN лежить у полі номера шасі. Викидати їх означало б втратити 14 % бази.
    """
    rows, total, skipped = parse_records([record(bodynumber="", chassisnumber=VIN_B)])

    assert (total, skipped) == (1, 0)
    assert [row.vin for row in rows] == [VIN_B]


def test_bodynumber_wins_when_both_fields_hold_a_vin() -> None:
    """Порядок полів зафіксований: спершу `bodynumber`, і лише потім шасі.

    `bodynumber` заповнений частіше (76,1 % проти 36,1 %) і частіше містить
    справжній VIN, тож саме він головний. Якби порядок був зворотним, частина
    записів зчеплювалася б за номером шасі при наявному номері кузова.
    """
    rows, _, _ = parse_records([record(bodynumber=VIN_A, chassisnumber=VIN_B)])

    assert [row.vin for row in rows] == [VIN_A]


def test_record_with_both_number_fields_empty_is_dropped() -> None:
    """Обидва поля порожні — запис просто не доходить до таблиці."""
    rows, total, skipped = parse_records([record(bodynumber=None, chassisnumber=None)])

    assert rows == []
    assert (total, skipped) == (1, 1)


def test_lowercase_vin_with_spaces_is_normalised_not_rejected() -> None:
    """Регістр і пробіли по краях — не привід відкинути запис.

    Це та сама `normalize_vin`, що й на боці оголошення; якби вона тут була
    суворішою хоч на пробіл, збіг за VIN перестав би спрацьовувати саме тоді,
    коли він правдивий.
    """
    rows, _, skipped = parse_records([record(bodynumber=f"  {VIN_A.lower()}  ")])

    assert skipped == 0
    assert [row.vin for row in rows] == [VIN_A]


def test_a_mixed_batch_counts_the_garbage_it_dropped() -> None:
    """Лічильник відкинутих — частина звіту, а не лише лог.

    На живому знімку це 24 647 записів із 79 365 (31 %). Якщо частка поїде,
    змінилося джерело — і побачити це можна лише тому, що число рахується.
    """
    rows, total, skipped = parse_records(
        [
            record(bodynumber=VIN_A),
            record(bodynumber="1111111", chassisnumber=""),
            record(bodynumber="", chassisnumber=VIN_B),
            record(bodynumber="123456789", chassisnumber="0"),
            record(bodynumber=None, chassisnumber=None),
            record(bodynumber=VIN_C),
        ]
    )

    assert total == 6
    assert skipped == 3
    assert [row.vin for row in rows] == [VIN_A, VIN_B, VIN_C]


def test_missing_seizure_date_does_not_drop_the_record() -> None:
    """Порожня дата заволодіння — норма (2 787 записів зі знімка), не збій.

    Вердикт «у розшуку» від дати не залежить: дата потрібна показу, а
    зчеплення йде за VIN. Відкидати такі записи означало б мовчати про 3,5 %
    реально розшукуваних авто.
    """
    rows, _, skipped = parse_records(
        [
            record(illegalseizuredate=None),
            record(bodynumber=VIN_B, illegalseizuredate=""),
            record(bodynumber=VIN_C, illegalseizuredate="не дата"),
        ]
    )

    assert skipped == 0
    assert [row.seized_on for row in rows] == [None, None, None]


def test_plate_and_engine_number_never_leave_the_parser() -> None:
    """🔴 Держномер і номер двигуна не доходять навіть до проміжного кортежа.

    §2.5.5 п. 6: `vehiclenumber` — персональні дані, і заповнений він у 88,4 %
    записів, тобто спокуса цілком реальна. Сторож на колонки таблиці вже є
    (`tests/test_vehicle_registry_privacy.py`); цей тест закриває шлях раніше —
    на рівні того, що парсер узагалі читає з джерела.
    """
    rows, _, _ = parse_records([record(vehiclenumber="ВТ8360АА", enginenumber="X123")])

    stored = set(StolenVehicleRow.__dataclass_fields__)
    assert stored == {"vin", "seized_on", "brand", "model", "color", "organ_unit"}
    assert "ВТ8360АА" not in str(rows[0])


def test_non_object_entries_are_skipped_not_fatal() -> None:
    """Чужорідний елемент у масиві псує свій запис, а не весь прохід.

    35 МБ чужого JSON — не те місце, де варто падати від одного зіпсованого
    рядка: ціна такої суворості — старий знімок замість 79 тисяч свіжих.
    """
    rows, total, skipped = parse_records([record(), "сміття", None, 42])

    assert (total, skipped) == (4, 3)
    assert len(rows) == 1


def test_a_json_document_that_is_not_an_array_is_rejected(tmp_path: Path) -> None:
    """Не масив — це змінена форма джерела, і прохід має зупинитись.

    Саме зупинитись, а не залити порожнечу: `{}` замість масиву означає, що
    портал віддав сторінку помилки чи інший ресурс.
    """
    path = tmp_path / "carswanted.json"
    path.write_text(json.dumps({"error": "not found"}), encoding="utf-8")

    with pytest.raises(StolenVehicleImportError):
        load_records(path)


# ──────────────────────── CKAN: вибір ресурсу ─────────────────────────


def ckan_package(*resources: dict[str, Any]) -> dict[str, Any]:
    """Відповідь `package_show` у справжній формі CKAN (з `success` назовні)."""
    return {"success": True, "result": {"resources": list(resources)}}


def ckan_transport(payload: dict[str, Any]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    return httpx.MockTransport(handler)


async def test_resource_is_chosen_by_id_not_by_file_name() -> None:
    """🔴 Однакове ім'я файла в кількох ресурсів — вибір іде за `id`.

    §2.5.6 п. 1: у наборі МВС три різні ресурси мали однакове ім'я
    `reestrtz2022.zip` і різний розмір (12,9 / 21,1 / 90,4 МБ). Вибір за
    ім'ям файла давав би там робочий результат випадково.
    """
    payload = ckan_package(
        {"id": "wrong-1", "name": "CarsWanted.json", "url": "https://example/wrong-1.json"},
        {"id": "right", "name": "CarsWanted.json", "url": "https://example/right.json"},
        {"id": "wrong-2", "name": "CarsWanted.json", "url": "https://example/wrong-2.json"},
    )
    async with DataGovUaClient(transport=ckan_transport(payload)) as client:
        resource = await client.find_resource(
            "dataset", resource_id="right", file_name="CarsWanted.json"
        )

    assert resource.id == "right"
    assert resource.url == "https://example/right.json"


async def test_file_name_is_the_fallback_when_the_resource_was_recreated() -> None:
    """Ресурс перестворили з новим `id` — зчеплення за ім'ям файла рятує прохід.

    Запасний шлях навмисно другий: він має спрацьовувати, коли `id` зник, а не
    замість нього.
    """
    payload = ckan_package(
        {"id": "new-id", "name": "CarsWanted.json", "url": "https://example/new.json"},
    )
    async with DataGovUaClient(transport=ckan_transport(payload)) as client:
        resource = await client.find_resource(
            "dataset", resource_id="vanished", file_name="CarsWanted.json"
        )

    assert resource.id == "new-id"


async def test_a_dataset_without_the_resource_is_an_error_not_an_empty_import() -> None:
    """Немає потрібного ресурсу — виняток. Порожній знімок не є відповіддю."""
    payload = ckan_package(
        {"id": "other", "name": "SomethingElse.json", "url": "https://example/other.json"},
    )
    async with DataGovUaClient(transport=ckan_transport(payload)) as client:
        with pytest.raises(ResourceNotFoundError):
            await client.find_resource("dataset", resource_id="x", file_name="CarsWanted.json")


# ─────────────────── заміна знімка: те, заради чого все ────────────────


async def test_the_snapshot_is_replaced_not_appended(db_session: AsyncSession) -> None:
    """🔴 Прохід замінює таблицю цілком, а не доливає в неї.

    Розшук — це стан **на зараз**: авто знаходять і знімають з розшуку.
    Доливання лишило б зняте з розшуку авто в таблиці назавжди, а застарілий
    запис тут — це хибне звинувачення невинного продавця, яке не
    самовиправляється.
    """
    await replace_snapshot(db_session, [StolenVehicleRow(VIN_A, None, None, None, None, None)])
    await replace_snapshot(db_session, [StolenVehicleRow(VIN_B, None, None, None, None, None)])

    stored = set(await db_session.scalars(select(StolenVehicle.vin)))
    assert stored == {VIN_B}, "попередній знімок мав зникнути цілком"


async def test_a_failure_midway_leaves_the_previous_snapshot_intact(
    db_session: AsyncSession,
) -> None:
    """🔴 Головний тест задачі: збій посеред проходу не спорожнює таблицю.

    Порожня таблиця читається споживачем як «жодне авто не в розшуку» — це
    брехня, і вона дорожча за несвіжі дані (§2.5.5, вимога 5). Тут збій
    імітується так, як він і стався б насправді: `DELETE` уже виконано, рядки
    частково вставлені, і далі вилітає виняток. Після відкоту від нового
    знімка не має лишитись нічого, а старий має бути цілим.
    """
    await replace_snapshot(
        db_session,
        [
            StolenVehicleRow(VIN_A, None, "ГАЗ", None, None, None),
            StolenVehicleRow(VIN_B, None, "VW", None, None, None),
        ],
    )
    await db_session.commit()

    savepoint = await db_session.begin_nested()
    try:
        await replace_snapshot(
            db_session, [StolenVehicleRow(VIN_C, None, "Toyota", None, None, None)]
        )
        raise RuntimeError("мережа впала посеред проходу")
    except RuntimeError:
        await savepoint.rollback()

    stored = set(await db_session.scalars(select(StolenVehicle.vin)))
    assert stored == {VIN_A, VIN_B}, "попередній знімок мав пережити збій"
    assert VIN_C not in stored


async def test_a_truncated_source_file_never_reaches_the_table(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """🔴 Поріг `carswanted_min_rows` спрацьовує ДО `DELETE`, а не після.

    Джерело, що віддало обрізаний файл, не є підставою оголосити, що розшук
    скінчився. Перевірка стоїть перед першим запитом у базу навмисно: після
    `DELETE` єдине, що лишалося б, — відкат, тобто той самий результат
    дорожчою ціною.
    """
    await replace_snapshot(db_session, [StolenVehicleRow(VIN_A, None, None, None, None, None)])
    await db_session.commit()

    payload = ckan_package(
        {"id": "res", "name": "CarsWanted.json", "url": "https://example/carswanted.json"},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/3/action"):
            return httpx.Response(200, json=payload)
        # Обрізаний файл: розбирається без помилки, але рядків у ньому жменя.
        return httpx.Response(200, json=[record(), record(bodynumber=VIN_B)])

    async with DataGovUaClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(StolenVehicleImportError, match="поріг"):
            await import_stolen_vehicles(db_session, client=client, min_rows=1_000)

    stored = set(await db_session.scalars(select(StolenVehicle.vin)))
    assert stored == {VIN_A}, "поріг мав зупинити прохід, не зачепивши знімка"


async def test_a_full_import_stores_rows_and_stamps_the_freshness_mark(
    db_session: AsyncSession,
) -> None:
    """Прохід від CKAN до таблиці: рядки, лічильники й мітка свіжості разом."""
    payload = ckan_package(
        {
            "id": "res",
            "name": "CarsWanted.json",
            "url": "https://example/carswanted.json",
            "last_modified": "2026-09-12T07:15:04.806614",
        },
    )
    source = [
        record(bodynumber=VIN_A),
        record(bodynumber="1111111", chassisnumber=""),
        record(bodynumber="", chassisnumber=VIN_B),
        record(bodynumber=None, chassisnumber=None),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/3/action"):
            return httpx.Response(200, json=payload)
        return httpx.Response(200, json=source)

    async with DataGovUaClient(transport=httpx.MockTransport(handler)) as client:
        report = await import_stolen_vehicles(db_session, client=client, min_rows=0)

    assert report.records == 4
    assert report.stored == 2
    assert report.skipped == 2
    assert report.resource_modified == "2026-09-12T07:15:04.806614"
    assert report.as_dict()["stored"] == 2

    assert set(await db_session.scalars(select(StolenVehicle.vin))) == {VIN_A, VIN_B}

    mark = await db_session.get(RegistryImport, REGISTRY_STOLEN_VEHICLES)
    assert mark is not None
    assert (mark.rows, mark.skipped) == (2, 2)
    assert await last_import_at(db_session) == mark.imported_at


async def test_freshness_is_unknown_before_the_first_import(db_session: AsyncSession) -> None:
    """🔴 `None` означає «ми не знаємо», а не «розшуку немає».

    Це та сама різниця, заради якої заведена `registry_imports`: споживач
    вердикту зобов'язаний розрізняти порожню таблицю й свіжий порожній знімок,
    а розрізнити їх можна лише за міткою.
    """
    assert await last_import_at(db_session) is None


async def test_the_same_car_may_occupy_several_rows_of_one_snapshot(
    db_session: AsyncSession,
) -> None:
    """Однаковий VIN двічі в знімку — це два рядки, а не помилка.

    Індекс за `vin` навмисно не `UNIQUE` (`app/models/stolen_vehicle.py`): одне
    авто може фігурувати в реєстрі кількома записами — різні органи, повторне
    оголошення в розшук, — і злипання їх приховало б це від користувача.
    """
    await replace_snapshot(
        db_session,
        [
            StolenVehicleRow(VIN_A, None, "ГАЗ", None, None, "ГУНП В ХЕРСОНСЬКІЙ ОБЛАСТІ"),
            StolenVehicleRow(VIN_A, None, "ГАЗ", None, None, "ГУНП У КИЇВСЬКІЙ ОБЛАСТІ"),
        ],
    )

    count = await db_session.scalar(
        select(func.count()).select_from(StolenVehicle).where(StolenVehicle.vin == VIN_A)
    )
    assert count == 2


async def test_repeating_an_import_moves_the_mark_without_duplicating_the_row(
    db_session: AsyncSession,
) -> None:
    """Мітка свіжості — один рядок на набір, що оновлюється, а не журнал.

    Журнал проходів у нас уже є за формою (`poll_runs`); тут питання одне —
    «на яку дату дані», — і відповідь на нього має бути одним значенням, а не
    запитом «найсвіжіший успішний рядок», умову про успіх у якому легко забути.
    """
    await replace_snapshot(db_session, [StolenVehicleRow(VIN_A, None, None, None, None, None)])
    first = await last_import_at(db_session)

    await replace_snapshot(
        db_session,
        [StolenVehicleRow(VIN_B, None, None, None, None, None)],
        skipped=7,
    )
    second = await last_import_at(db_session)

    marks = list(await db_session.scalars(select(RegistryImport.dataset)))
    assert marks == [REGISTRY_STOLEN_VEHICLES]
    assert first is not None and second is not None and second >= first

    mark = await db_session.get(RegistryImport, REGISTRY_STOLEN_VEHICLES)
    assert mark is not None
    assert (mark.rows, mark.skipped) == (1, 7)
