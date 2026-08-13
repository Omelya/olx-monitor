"""`FilterParams` → query-параметри OLX.

Наші імена полів і імена OLX збігаються не всюди: сирі параметри містять `:`
і `[]`, які погано живуть і в JSON, і в згенерованому TypeScript-клієнті
(див. докстрінг `app/schemas/filter.py`). Переклад між двома словниками — тут,
і більше ніде.

| `FilterParams` | OLX | Джерело |
|---|---|---|
| `query`, `category_id`, `region_id`, `city_id` | так само | §3.1 |
| `district_id`, `owner_type`, `sort_by` | так само | §3.1 |
| `price_from` / `price_to` | `filter_float_price:from` / `:to` | §3.1 |
| `state` (список) | `filter_enum_state[0]`, `[1]`, … | §3.1 |
| `currency` | `currency` | §3.1, ⚠️ див. нижче |
| додаткові `filter_enum_*` / `filter_float_*` | як є | §4.2 |

⚠️ **`currency` передаємо, але не довіряємо їй.** Розвідка позначила параметр як
«приймається, впливу на вибірку не помітно» (§3.1). Тобто фільтрувати результати
за валютою на нашому боці однаково доведеться — цей параметр лише підказка OLX.

⚠️ **Невідомий параметр OLX ігнорує мовчки** — ні 400, ні попередження (§3.2).
Тому єдиний спосіб переконатися, що мапінг правильний, — перевіряти **зібраний
набір параметрів**, а не те, що запит повернув 200. Саме це роблять тести
`tests/olx/test_params.py`.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from app.schemas.filter import FilterParams

logger = logging.getLogger(__name__)

#: Поля, чиї імена в нас і в OLX збігаються (§3.1).
_PASSTHROUGH_FIELDS: Final = (
    "query",
    "category_id",
    "region_id",
    "city_id",
    "district_id",
    "owner_type",
    "sort_by",
    "currency",
)

#: Межі ціни. Двокрапка в імені — це не помилка, так у OLX.
PRICE_FROM_PARAM: Final = "filter_float_price:from"
PRICE_TO_PARAM: Final = "filter_float_price:to"
#: Стан товару. ⚠️ Індекс обов'язковий: `filter_enum_state=used` без `[0]` OLX
#: мовчки проігнорує, і фільтр працюватиме ширше, ніж очікує користувач.
STATE_PARAM: Final = "filter_enum_state"


def build_search_params(
    params: FilterParams,
    *,
    limit: int | None = None,
    offset: int | None = None,
    return_filters: bool = False,
) -> dict[str, str]:
    """Зібрати query-параметри для `GET /api/v1/offers/`.

    Значення — рядки: у query вони однаково поїдуть рядками, а однорідний
    словник і порівнювати в тестах простіше, і читати в логах.

    `limit`/`offset` необов'язкові, щоб мапінг фільтра можна було перевірити
    окремо від пагінації.
    """
    query: dict[str, str] = {}

    for field in _PASSTHROUGH_FIELDS:
        value = getattr(params, field, None)
        if value is not None:
            query[field] = _format(value)

    if params.price_from is not None:
        query[PRICE_FROM_PARAM] = _format(params.price_from)
    if params.price_to is not None:
        query[PRICE_TO_PARAM] = _format(params.price_to)

    for name, value in _indexed(STATE_PARAM, params.state or []):
        query[name] = value

    _apply_extra(query, params.model_extra or {})

    if limit is not None:
        query["limit"] = str(limit)
    if offset is not None:
        query["offset"] = str(offset)
    if return_filters:
        # `metadata.filters` — опис фільтрів категорії для динамічної форми (§4.2).
        query["return_filters"] = "true"

    return query


def _apply_extra(query: dict[str, str], extra: dict[str, Any]) -> None:
    """Додати категорійні фільтри (`filter_enum_*` / `filter_float_*`) як є.

    Валідність ключів уже перевірив `FilterParams`, тому тут лишається одна
    незручність: користувач може задати те саме двічі — і полем `state`, і
    ключем `filter_enum_state`. Виграє явне поле, а колізія їде в лог: тихо
    перетерти чужий фільтр гірше, ніж пожалітися.
    """
    for key, value in extra.items():
        # Список — це масив OLX, і індекс у ньому обов'язковий (§3.1).
        pairs = _indexed(key, value) if isinstance(value, list) else ((key, _format(value)),)
        for name, formatted in pairs:
            if name in query:
                logger.warning(
                    "Параметр %s заданий і явним полем, і додатковим ключем — лишаю явне поле (%s)",
                    name,
                    query[name],
                )
                continue
            query[name] = formatted


def _indexed(name: str, values: list[Any]) -> tuple[tuple[str, str], ...]:
    """`("filter_enum_state", ["new", "used"])` → `filter_enum_state[0]`, `[1]`."""
    return tuple((f"{name}[{index}]", _format(value)) for index, value in enumerate(values))


def _format(value: Any) -> str:
    """Значення → рядок так, як його чекає OLX.

    Єдина неочевидність — числа: `price_from` у нас `float`, і наївний
    `str(5000.0)` дав би `filter_float_price:from=5000.0`. OLX таке приймає,
    але в логах і тестах `5000` читається краще, а зайвий `.0` ще й ламає
    порівняння з URL-ами зі зразків розвідки.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)
