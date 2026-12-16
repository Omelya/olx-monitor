"""Доступ до пошуку AUTO.RIA — друге джерело оголошень (М10, §2.5.2, крок 6).

Чистий рівень доступу до даних, як і `app/olx/`: HTTP-клієнт (`client.py`),
переклад марки/моделі OLX у каталог AUTO.RIA (`catalog.py`), розбір сторінки
пошуку (`parsing.py`), локальний відсів (`matching.py`), помилки
(`errors.py`). Ані Celery, ані запису в БД тут немає.

`AutoRiaClient` структурно відповідає Protocol `OlxSearcher`
(`app/services/polling.py`), тобто його можна віддати в `FilterPoller` замість
`OlxClient` — разом із `source=ListingSource.AUTO_RIA`:

```python
async with AutoRiaClient() as autoria:
    poller = FilterPoller(session, autoria, source=ListingSource.AUTO_RIA)
    result = await poller.poll(filter_id)
```

⚠️ **У бойовому коді джерело підключене, але за двома воротами.** Вибір
джерела живе в `app/tasks/polling.py`: `_run_poll` завжди ходить в OLX, а далі
викликає `_run_second_source` (він і створює `AutoRiaClient`) **лише** коли
справджується `_autoria_enabled() and _autoria_suits_filter()` — тобто коли
ввімкнений прапорець **і** фільтр належить до легкових авто («Легкові
автомобілі», 108, і марки під нею; задача #978). Для всіх інших категорій і
при вимкненому прапорці другого джерела немає взагалі — ні клієнта, ні запиту.

**Головне, що варто прочитати перед правками:** докстрінг `parsing.py` (з
14.12.2026 час публікації в джерелі лише відносний — як він читається і чому
старша межа) і `docs/autoria-redesign-2026-12.md`.
"""

from app.autoria.catalog import (
    CatalogEntry,
    CatalogIds,
    CatalogTarget,
    parse_catalog_ids,
    target_for,
)
from app.autoria.client import (
    DEFAULT_MAX_PAGES,
    ORDER_BY_UPDATED,
    PAGE_SIZE,
    SEARCH_PATH,
    AutoRiaClient,
    build_query,
)
from app.autoria.errors import (
    AutoRiaBlockedError,
    AutoRiaError,
    AutoRiaHTTPError,
    AutoRiaParseError,
    AutoRiaRateLimitError,
    AutoRiaServerError,
    AutoRiaTransportError,
    AutoRiaUnmappableError,
)
from app.autoria.matching import (
    MILEAGE_FILTER_KEY,
    YEAR_FILTER_KEY,
    apply_filter,
    catalog_matches,
    matches,
)
from app.autoria.parsing import (
    BASE_URL,
    KYIV,
    YEAR_PARAM_KEY,
    parse_kyiv_datetime,
    parse_relative_time,
    parse_search,
)
from app.olx.models import MILEAGE_PARAM_KEY

__all__ = [
    "BASE_URL",
    "DEFAULT_MAX_PAGES",
    "KYIV",
    "MILEAGE_FILTER_KEY",
    "MILEAGE_PARAM_KEY",
    "ORDER_BY_UPDATED",
    "PAGE_SIZE",
    "SEARCH_PATH",
    "YEAR_FILTER_KEY",
    "YEAR_PARAM_KEY",
    "AutoRiaBlockedError",
    "AutoRiaClient",
    "AutoRiaError",
    "AutoRiaHTTPError",
    "AutoRiaParseError",
    "AutoRiaRateLimitError",
    "AutoRiaServerError",
    "AutoRiaTransportError",
    "AutoRiaUnmappableError",
    "CatalogEntry",
    "CatalogIds",
    "CatalogTarget",
    "apply_filter",
    "build_query",
    "catalog_matches",
    "matches",
    "parse_catalog_ids",
    "parse_kyiv_datetime",
    "parse_relative_time",
    "parse_search",
    "target_for",
]
