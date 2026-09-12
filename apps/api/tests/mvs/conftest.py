"""Обв'язка тестів набору МВС: фікстури-CSV і підставний транспорт.

**Мережі тут немає й бути не може.** Заголовки у фікстурах — дослівно ті, що
приїхали з `data.gov.ua` (перевірено наживо, `fixtures/README.md`), а от ходити
за ними в державний портал на кожному прогоні CI не треба: живий набір — це
49–114 МБ на рік. Тому `httpx.MockTransport` підставляється в той самий
`CkanClient`, який пішов би в прод, — перевіряється справжній код клієнта, а не
його спрощена копія.

Ані бази, ані Celery у цій теці немає: усе, що тут перевіряється, — чисті
функції розбору й один HTTP-клієнт. Робота з `vehicle_registrations` живе в
`tests/test_vehicle_registry_import.py`, бо їй потрібна `db_session`.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"

#: Ідентифікатори з живого набору — щоб у тестах були ті самі рядки, які
#: побачить бойовий код, а не `"res-1"`.
PACKAGE_ID = "0ffd8b75-0628-48cc-952a-9302f9799ec0"
RESOURCE_2026 = "3f13166f-090b-499e-8e23-e9851c5a5f67"
RESOURCE_2021 = "c5cb530d-0533-40be-b9ad-f03e06c94b10"


def load_csv(name: str) -> bytes:
    """Збережена фікстура-CSV за іменем файла (без `.csv`), байтами як є.

    Саме байтами, не текстом: кодування й переноси — частина того, що
    перевіряється, і `read_text()` з'їв би `CRLF` на деяких платформах.
    """
    return (FIXTURES / f"{name}.csv").read_bytes()


def zip_csv(name: str, *, member: str | None = None) -> bytes:
    """Запакувати фікстуру в ZIP так, як це робить МВС: один CSV усередині.

    Ім'я члена архіву за замовчуванням **містить дату** — як у справжньому
    файлі 2026 року (`reestrtz31.08.2026.csv`). Це навмисно: парсер не має права
    спиратися на шаблон імені, і фікстура мусить це перевіряти.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(member or f"{name}-31.08.2026.csv", load_csv(name))
    return buffer.getvalue()


def package_show_payload(
    *,
    resources: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    """Відповідь `package_show` тієї самої форми, що віддає живий CKAN.

    За замовчуванням — два ресурси (2021 і 2026) з справжніми `id`, `url` і
    `last_modified`. ⚠️ `format` у різних ресурсах записаний **по-різному**
    (`csv zip` vs `.zip`) — це не недогляд фікстури, а виміряна властивість
    набору: у живій відповіді трапляються `csv, zip`, `csv zip`, `CSV ZIP`,
    `ZIP` і `.zip`. Тест на те, що ми за `format` не фільтруємо.
    """
    return {
        "success": True,
        "result": {
            "id": PACKAGE_ID,
            "license_id": "cc-by",
            "resources": resources
            if resources is not None
            else [
                {
                    "id": RESOURCE_2026,
                    "name": "reestrTZ2026",
                    "format": ".zip",
                    "size": 49_217_894,
                    "last_modified": "2026-09-01T11:02:10.508375",
                    "url": (
                        f"https://data.gov.ua/dataset/{PACKAGE_ID}/resource/"
                        f"{RESOURCE_2026}/download/reestrtz2026.zip"
                    ),
                },
                {
                    "id": RESOURCE_2021,
                    "name": "reestrTZ2021",
                    "format": "csv zip",
                    "size": 104_318_094,
                    "last_modified": "2022-01-05T15:40:07.140659",
                    "url": (
                        f"https://data.gov.ua/dataset/{PACKAGE_ID}/resource/"
                        f"{RESOURCE_2021}/download/tz_opendata_z01012021_po01012022.zip"
                    ),
                },
            ],
        },
    }


@pytest.fixture
def ckan_transport() -> Callable[..., httpx.MockTransport]:
    """Фабрика транспорту: `package_show` віддає payload, `/download/` — ZIP.

    Розрізняє запити шляхом, а не порядком, щоб тест міг качати ресурс двічі або
    зовсім не качати.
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
                return httpx.Response(
                    200,
                    content=json.dumps(body).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
            if "/download/" in request.url.path:
                if download_status != 200:
                    return httpx.Response(download_status)
                return httpx.Response(200, content=archive or zip_csv("reestr-2026"))
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    return build


@pytest.fixture
def csv_stream() -> Iterator[Callable[[str], io.BytesIO]]:
    """Фікстура-CSV як бінарний потік — рівно те, що віддає `zipfile.open()`."""

    def build(name: str) -> io.BytesIO:
        return io.BytesIO(load_csv(name))

    yield build
