"""Доступ до стрічки AUTO.RIA — друге джерело оголошень (М10, §2.5.2, крок 6).

Чистий рівень доступу до даних, як і `app/olx/`: HTTP-клієнт (`client.py`),
розбір розмітки стрічки (`parsing.py`), помилки (`errors.py`). Ані Celery, ані
запису в БД тут немає.

`AutoRiaClient` структурно відповідає Protocol `OlxSearcher`
(`app/services/polling.py`), тобто його можна віддати в `FilterPoller` замість
`OlxClient` — разом із `source=ListingSource.AUTO_RIA`:

```python
async with AutoRiaClient() as autoria:
    poller = FilterPoller(session, autoria, source=ListingSource.AUTO_RIA)
    result = await poller.poll(filter_id)
```

⚠️ **У бойовому коді джерело ще не ввімкнене.** `app/tasks/polling.py` як
створював `OlxClient()`, так і створює: вибір джерела за фільтром і прапорець
вимкнення — це кроки 6 (хвіст) і 8 роадмапу, окрема задача. Тут — сам клієнт.

**Головне, що варто прочитати перед правками:** докстрінг `parsing.py`. Там
живе єдине рішення, помилка в якому не ламає збірку, а ламає продукт —
`data-add-date` → `published_at`, `data-update-date` → `refreshed_at`.
"""

from app.autoria.client import (
    DEFAULT_MAX_PAGES,
    FEED_PAGE_SIZE,
    FEED_PATH,
    AutoRiaClient,
)
from app.autoria.errors import (
    AutoRiaBlockedError,
    AutoRiaError,
    AutoRiaHTTPError,
    AutoRiaParseError,
    AutoRiaRateLimitError,
    AutoRiaServerError,
    AutoRiaTransportError,
)
from app.autoria.matching import (
    MILEAGE_FILTER_KEY,
    YEAR_FILTER_KEY,
    apply_filter,
    matches,
)
from app.autoria.parsing import (
    BASE_URL,
    KYIV,
    MILEAGE_PARAM_KEY,
    YEAR_PARAM_KEY,
    parse_feed,
    parse_kyiv_datetime,
)

__all__ = [
    "BASE_URL",
    "DEFAULT_MAX_PAGES",
    "FEED_PAGE_SIZE",
    "FEED_PATH",
    "KYIV",
    "MILEAGE_FILTER_KEY",
    "MILEAGE_PARAM_KEY",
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
    "apply_filter",
    "matches",
    "parse_feed",
    "parse_kyiv_datetime",
]
