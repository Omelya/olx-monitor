"""Доступ до набору МВС «Відомості про ТЗ та їх власників» (§2.5.6).

Чистий рівень доступу до даних, як `app/olx/` і `app/autoria/`: клієнт CKAN
(`ckan.py`), розбір CSV (`parsing.py`), помилки (`errors.py`). Ані Celery, ані
запису в БД тут немає — це робить `app/services/vehicle_registry_import.py`.

**Що читати перед правками:** докстрінг `parsing.py`. Там три виміряні пастки
формату, кожна з яких ламає наївну реалізацію тихо, а не помилкою: `UTF-8`
замість очікуваного `cp1251`, **два різні заголовки** (20 колонок 2021–2025 і
17 колонок 2026 зі SQL-виразом, що протік у назву колонки) і **два формати
дати** (`%d.%m.%Y` до 2022, `%d.%m.%y` з 2023).

Мінімальний прохід виглядає так:

```python
async with CkanClient() as ckan:
    resource = await ckan.find_resource(2026)
    async with ckan.download(resource) as archive:
        with open_registry_csv(archive) as stream:
            for row in iter_registrations(stream):
                ...
```
"""

from app.mvs.ckan import (
    DOWNLOAD_CHUNK_BYTES,
    MIN_YEAR,
    PACKAGE_SHOW_PATH,
    CkanClient,
    RegistryResource,
    select_resource,
)
from app.mvs.errors import (
    MvsAmbiguousResourceError,
    MvsCatalogError,
    MvsDateFormatError,
    MvsError,
    MvsHTTPError,
    MvsParseError,
    MvsResourceNotFoundError,
    MvsTransportError,
    MvsUnknownHeaderError,
)
from app.mvs.parsing import (
    DATE_FORMATS,
    GLUED_OPER_COLUMN,
    HEADER_2021,
    HEADER_2026,
    ParseCounters,
    RegistrationRow,
    detect_layout,
    iter_registrations,
    open_registry_csv,
    parse_registration_date,
    split_glued_operation,
)

__all__ = [
    "DATE_FORMATS",
    "DOWNLOAD_CHUNK_BYTES",
    "GLUED_OPER_COLUMN",
    "HEADER_2021",
    "HEADER_2026",
    "MIN_YEAR",
    "PACKAGE_SHOW_PATH",
    "CkanClient",
    "MvsAmbiguousResourceError",
    "MvsCatalogError",
    "MvsDateFormatError",
    "MvsError",
    "MvsHTTPError",
    "MvsParseError",
    "MvsResourceNotFoundError",
    "MvsTransportError",
    "MvsUnknownHeaderError",
    "ParseCounters",
    "RegistrationRow",
    "RegistryResource",
    "detect_layout",
    "iter_registrations",
    "open_registry_csv",
    "parse_registration_date",
    "select_resource",
    "split_glued_operation",
]
