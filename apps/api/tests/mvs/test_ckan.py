"""Клієнт CKAN вибирає правильний ресурс і качає його на диск, не в пам'ять.

Головне, що тут перевіряється, — **вибір ресурсу**, бо саме на ньому ламається
наївна реалізація, і ламається дорого: три різні ресурси набору мають однакове
ім'я файла `reestrtz2022.zip` (12,9 / 21,1 / 90,4 МБ, робочий останній, §2.5.6
п. 1). Зашитий URL або «перший, що збігся іменем» дає обрізаний рік, який
розбирається без жодної помилки.

Мережі немає: `httpx.MockTransport` підставляється в той самий `CkanClient`,
який пішов би в прод.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from app.mvs.ckan import MIN_YEAR, CkanClient, select_resource
from app.mvs.errors import (
    MvsAmbiguousResourceError,
    MvsCatalogError,
    MvsHTTPError,
    MvsResourceNotFoundError,
    MvsTransportError,
)
from app.mvs.parsing import iter_registrations, open_registry_csv
from tests.mvs.conftest import (
    PACKAGE_ID,
    RESOURCE_2021,
    RESOURCE_2026,
    package_show_payload,
    zip_csv,
)

TransportFactory = Callable[..., httpx.MockTransport]


def _resource(
    resource_id: str,
    name: str,
    size: int | None,
    *,
    last_modified: str | None = "2023-01-02T10:36:47.254298",
) -> dict[str, object]:
    entry: dict[str, object] = {
        "id": resource_id,
        "name": name,
        "format": "csv zip",
        "size": size,
        "url": f"https://data.gov.ua/dataset/{PACKAGE_ID}/resource/{resource_id}/download/x.zip",
    }
    if last_modified is not None:
        entry["last_modified"] = last_modified
    return entry


# ──────────────────────── вибір ресурсу ────────────────────────


def test_resource_is_found_by_year() -> None:
    """Рік шукається в `name` (`reestrTZ2026`), і віддається його `resource_id`."""
    chosen = select_resource(package_show_payload(), 2026)

    assert chosen.resource_id == RESOURCE_2026
    assert chosen.year == 2026
    assert chosen.size == 49_217_894


def test_resource_order_in_the_payload_does_not_matter() -> None:
    """🔴 Порядок ресурсів у відповіді **не хронологічний**: 2026 лежить перед 2025.

    Виміряно на живій відповіді. Тому «останній ресурс = найновіший рік» — хибне
    правило, і тут це закріплено: 2021 знаходиться, хоч і лежить другим.
    """
    chosen = select_resource(package_show_payload(), 2021)

    assert chosen.resource_id == RESOURCE_2021


def test_three_resources_with_the_same_name_resolve_to_the_largest() -> None:
    """🔴 Головний тест цього модуля — трійка `reestrTZ2022`.

    Три ресурси з однаковим іменем і однаковим іменем файла; повний рік — 90,4 МБ,
    решта обрізані вивантаження. Обрізаний файл розбирається **без помилки**,
    тому помилитись тут означає тихо залити третину року.
    """
    payload = package_show_payload(
        resources=[
            _resource("small", "reestrTZ2022", 12_981_056),
            _resource("medium", "reestrTZ2022", 21_148_302),
            _resource("full", "reestrTZ2022", 90_364_240),
        ]
    )

    assert select_resource(payload, 2022).resource_id == "full"


def test_resource_format_field_is_never_used_for_filtering() -> None:
    """`format` у наборі записаний по-різному, тому фільтрувати за ним не можна.

    Виміряні варіанти в одному наборі: `csv, zip`, `csv zip`, `CSV ZIP`, `ZIP`,
    `.zip`. Тут — найдивніший із них і порожній; обидва мусять знайтися.
    """
    payload = package_show_payload(
        resources=[
            {**_resource("weird", "reestrTZ2024", 100), "format": "CSV ZIP"},
        ]
    )
    assert select_resource(payload, 2024).resource_id == "weird"

    payload = package_show_payload(
        resources=[{**_resource("nofmt", "reestrTZ2024", 100), "format": ""}]
    )
    assert select_resource(payload, 2024).resource_id == "nofmt"


def test_resource_name_case_does_not_matter() -> None:
    """Регістр у `name` сьогодні стабільний, але `format` уже приїхав у трьох."""
    payload = package_show_payload(resources=[_resource("x", "REESTRTZ2024", 100)])

    assert select_resource(payload, 2024).resource_id == "x"


def test_missing_year_is_a_named_error() -> None:
    """Ресурсу на рік немає — штатний випадок (у січні нового року ще нема)."""
    with pytest.raises(MvsResourceNotFoundError) as raised:
        select_resource(package_show_payload(), 2024)

    assert raised.value.year == 2024


def test_years_before_2021_are_refused_outright() -> None:
    """🔴 До 2021 у наборі немає колонки `VIN` — 19 колонок замість 20.

    Без VIN рядок нам ні для чого: зчеплення з оголошеннями йде тільки за ним.
    Це рішення власника продукту, тому відмова голосна, а не «нічого не знайшли».
    """
    payload = package_show_payload(resources=[_resource("y2020", "reestrTZ2020", 70_487_994)])

    with pytest.raises(MvsCatalogError):
        select_resource(payload, MIN_YEAR - 1)


def test_several_resources_without_size_are_ambiguous_not_a_coin_toss() -> None:
    """Без `size` вибрати повний рік неможливо — краще помилка, ніж монетка.

    Перший-ліпший із трьох дав би 66 % шансу тихо залити обрізаний рік.
    """
    payload = package_show_payload(
        resources=[
            _resource("a", "reestrTZ2022", None),
            _resource("b", "reestrTZ2022", None),
        ]
    )

    with pytest.raises(MvsAmbiguousResourceError):
        select_resource(payload, 2022)


def test_single_resource_without_size_is_fine() -> None:
    """Один кандидат без розміру — вибирати не з чого, беремо його."""
    payload = package_show_payload(resources=[_resource("only", "reestrTZ2022", None)])

    assert select_resource(payload, 2022).resource_id == "only"


# ───────────────── дата, на яку дані ─────────────────


def test_last_modified_is_parsed_as_utc() -> None:
    """🔴 `last_modified` — це **дата, на яку дані**, і вона мусить доїхати.

    §2.5.6, межа 6: ресурс 2026 мав `last_modified` 01.09.2026 на момент виміру
    12.09.2026, тобто лаг щонайменше 11 днів. Панель мусить уміти сказати «дані
    станом на 1 вересня», а не «актуально на сьогодні».
    """
    chosen = select_resource(package_show_payload(), 2026)

    assert chosen.modified_at == datetime(2026, 9, 1, 11, 2, 10, 508375, tzinfo=UTC)


def test_unparseable_last_modified_is_unknown_not_fatal() -> None:
    """Нерозбірна дата — `None` («свіжість невідома»), а не падіння імпорту."""
    payload = package_show_payload(
        resources=[_resource("x", "reestrTZ2024", 100, last_modified="хтозна")]
    )

    assert select_resource(payload, 2024).modified_at is None


def test_missing_last_modified_is_unknown() -> None:
    """Поля немає — теж `None`, і обіцяти свіжість тоді не можна."""
    payload = package_show_payload(
        resources=[_resource("x", "reestrTZ2024", 100, last_modified=None)]
    )

    assert select_resource(payload, 2024).modified_at is None


# ──────────────── HTTP: package_show і завантаження ────────────────


async def test_find_resource_goes_through_package_show(ckan_transport: TransportFactory) -> None:
    """Ресурс знаходиться справжнім клієнтом, а не лише чистою функцією."""
    async with CkanClient(transport=ckan_transport()) as ckan:
        chosen = await ckan.find_resource(2026)

    assert chosen.resource_id == RESOURCE_2026


async def test_download_streams_into_a_temporary_file(ckan_transport: TransportFactory) -> None:
    """🔴 ZIP їде **у файл**, і файл прибирається після виходу з контексту.

    У пам'ять його класти нельзя: 49–114 МБ на рік. А не прибрати — означає
    лишати сотню мегабайтів у `/tmp` після кожного місячного проходу.
    """
    archive_bytes = zip_csv("reestr-2026")
    async with CkanClient(transport=ckan_transport(archive=archive_bytes)) as ckan:
        resource = await ckan.find_resource(2026)
        async with ckan.download(resource) as archive:
            assert archive.exists()
            assert archive.read_bytes() == archive_bytes
            leftover = archive

    assert not leftover.exists()
    assert not leftover.parent.exists()


async def test_downloaded_archive_parses_end_to_end(ckan_transport: TransportFactory) -> None:
    """Склейка всього ланцюжка без бази: CKAN → ZIP → CSV → рядки."""
    async with CkanClient(transport=ckan_transport(archive=zip_csv("reestr-2026"))) as ckan:
        resource = await ckan.find_resource(2026)
        async with ckan.download(resource) as archive:
            with open_registry_csv(archive) as stream:
                rows = list(iter_registrations(stream))

    assert len(rows) == 4
    assert {row.oper_code for row in rows} == {308, 50, 540, 231}


async def test_temporary_file_is_removed_even_when_parsing_explodes(
    ckan_transport: TransportFactory,
) -> None:
    """Парсер упав на незнайомому заголовку — тимчасовий файл усе одно прибрано.

    Саме той випадок, через який `download` зроблено контекстним менеджером:
    невдалий прохід не має лишати сміття на диску.
    """
    async with CkanClient(transport=ckan_transport(archive=zip_csv("reestr-2026"))) as ckan:
        resource = await ckan.find_resource(2026)
        leftover = None
        with pytest.raises(RuntimeError):
            async with ckan.download(resource) as archive:
                leftover = archive
                raise RuntimeError("парсер упав")

    assert leftover is not None
    assert not leftover.exists()


async def test_download_http_error_is_classified(ckan_transport: TransportFactory) -> None:
    """Не-200 на завантаженні — `MvsHTTPError` із кодом, а не голий httpx."""
    async with CkanClient(transport=ckan_transport(download_status=503)) as ckan:
        resource = await ckan.find_resource(2026)
        with pytest.raises(MvsHTTPError) as raised:
            async with ckan.download(resource):
                pass

    assert raised.value.status_code == 503


async def test_package_show_transport_failure_is_classified() -> None:
    """Таймаут/DNS — `MvsTransportError`, щоб у логах було видно бік проблеми."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("немає зв'язку")

    async with CkanClient(transport=httpx.MockTransport(handler)) as ckan:
        with pytest.raises(MvsTransportError):
            await ckan.package_show()


async def test_package_show_non_json_is_a_catalog_error() -> None:
    """CKAN віддав 200 і HTML — це зміна структури, а не транспортний збій."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>сторінка помилки</html>")

    async with CkanClient(transport=httpx.MockTransport(handler)) as ckan:
        with pytest.raises(MvsCatalogError):
            await ckan.package_show()


async def test_package_show_success_false_is_a_catalog_error() -> None:
    """`success: false` — теж не наш випадок, навіть якщо код 200."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": False, "error": {"message": "не знайдено"}})

    async with CkanClient(transport=httpx.MockTransport(handler)) as ckan:
        with pytest.raises(MvsCatalogError):
            await ckan.package_show()


async def test_package_id_is_sent_as_a_query_parameter(ckan_transport: TransportFactory) -> None:
    """Ідентифікатор набору їде в `?id=`, і це саме канонічний `id` пакета."""
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, json=package_show_payload())

    async with CkanClient(transport=httpx.MockTransport(handler)) as ckan:
        await ckan.package_show()

    assert seen[0].params["id"] == PACKAGE_ID
    assert "package_show" in seen[0].path
