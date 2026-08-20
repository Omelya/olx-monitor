"""`FilterParams` → query-параметри OLX.

Наші імена полів і імена OLX збігаються не всюди: сирі параметри містять `:`
і `[]`, які погано живуть і в JSON, і в згенерованому TypeScript-клієнті
(див. докстрінг `app/schemas/filter.py`). Переклад між двома словниками — тут,
і більше ніде.

| `FilterParams` | OLX | Джерело |
|---|---|---|
| `query`, `category_id`, `region_id`, `city_id` | так само | §3.1 |
| `district_id`, `owner_type`, `sort_by` | так само | §3.1 |
| `distance` | так само (км, ціле; `0` не надсилаємо) | §3.6 |
| `price_from` / `price_to` | `filter_float_price:from` / `:to` | §3.1 |
| `state` (список) | `filter_enum_state[0]`, `[1]`, … | §3.1 |
| `currency` | `currency` | §3.1, ⚠️ див. нижче |
| додаткові `filter_enum_*` / `filter_float_*` / `filter_bool_*` | як є | §4.2, §4.3 |

⚠️ **`currency` передаємо, але не довіряємо їй.** Розвідка позначила параметр як
«приймається, впливу на вибірку не помітно» (§3.1). Тобто фільтрувати результати
за валютою на нашому боці однаково доведеться — цей параметр лише підказка OLX.

⚠️ **Невідомий top-level параметр (`sort_by`, `owner_type` тощо) OLX ігнорує
мовчки** — ні 400, ні попередження (§3.2). Тому єдиний спосіб переконатися, що
мапінг цих полів правильний, — перевіряти **зібраний набір параметрів**, а не
те, що запит повернув 200. Саме це роблять тести `tests/olx/test_params.py`.

**Категорійні фільтри (`filter_enum_*` / `filter_float_*` / `filter_bool_*`) —
виняток.** Разом із `category_id` OLX валідує їхні **імена** сам і строго: 400
`Dynamic filters not applicable for category N` на одруківку (§4.3.1). Тому
`FilterParams` (`app/schemas/filter.py`) не звіряє їх ні з яким довідником —
досить перевірити форму ключа й прокинути далі. Тиха пастка §3.2 для них
переїхала на рівень **значень** (невідоме значення enum → 200, порожня
видача) — це поза межами цього модуля.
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
    # Радіус навколо міста, км (§3.6). Ім'я збігається з OLX, тож окремий мапінг
    # не потрібен — але `0` сюди не доходить: його відсіює `_is_set` нижче.
    "distance",
)

#: Межі ціни. Двокрапка в імені — це не помилка, так у OLX.
PRICE_FROM_PARAM: Final = "filter_float_price:from"
PRICE_TO_PARAM: Final = "filter_float_price:to"
#: Стан товару. Індекс тут — просто мітка елемента масиву, а не вимога OLX:
#: `filter_enum_state=used` без `[0]` працює так само (§4.3.3 розвідки,
#: живою перевіркою — уточнення до колишнього припущення в §3.1). Лишаємо
#: індексовану форму — вона однозначна для списків і не потребує змін.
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
        if _is_set(field, value):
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


#: Поля, для яких `0` означає «без фільтра», а не «нуль», — і тому ключ у запит
#: не кладеться взагалі. Поки що таке одне: `distance=0` дає рівно ту саму
#: вибірку, що й відсутній параметр (§3.6.2 розвідки: `vtc=12974` в обох
#: випадках). Це та сама доктрина, що описана нижче для `filter_bool_*`:
#: «без фільтра» — це **відсутність ключа**. Різниця лише в тому, що для
#: чекбокса `0` — явне «ні» (окрема, менша вибірка), а для радіуса — просто
#: синонім тиші.
_ZERO_MEANS_UNSET: Final = frozenset({"distance"})


def _is_set(field: str, value: Any) -> bool:
    """Чи класти поле в запит: `None` — ніколи, `0` — залежно від поля."""
    if value is None:
        return False
    return not (field in _ZERO_MEANS_UNSET and value == 0)


def _apply_extra(query: dict[str, str], extra: dict[str, Any]) -> None:
    """Додати категорійні фільтри (`filter_enum_*` / `filter_float_*` / `filter_bool_*`) як є.

    Валідність форми ключів уже перевірив `FilterParams`, тому тут лишається
    одна незручність: користувач може задати те саме двічі — і полем `state`,
    і ключем `filter_enum_state`. Виграє явне поле, а колізія їде в лог: тихо
    перетерти чужий фільтр гірше, ніж пожалітися.

    ⚠️ **Контракт `filter_bool_*`.** Значення тут — завжди скаляр (`bool`),
    ніколи список: `filter_bool_x[0]=1` OLX відхиляє 400-кою, індекс для нього
    заборонений узагалі (§4.3.3 розвідки). І `False` — це не «без фільтра», а
    явне «ні» (кат. 6: `=1` → 6839, `=0` → 25300 з бази 61913). «Без фільтра»
    для чекбокса — це **відсутність ключа**, а не `filter_bool_x=0`; знятий
    чекбокс у формі мусить видаляти ключ із `params`, а не слати `false`/`0`
    (це робить сама форма — `apps/web/src/lib/filters/category-params.ts`,
    `applyExtraParam`; тут лише контракт).
    """
    for key, value in extra.items():
        # Список — це масив OLX (`filter_enum_*`/`filter_float_*`); для
        # `filter_bool_*` список сюди дійти не повинен (див. докстрінг вище).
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
    """`("filter_enum_state", ["new", "used"])` → `filter_enum_state[0]`, `[1]`.

    Індекс — мітка елемента масиву, не вимога OLX (§4.3.3): без нього фільтр
    працює так само. Лишаємо цю форму, бо вона однозначна для списків.
    """
    return tuple((f"{name}[{index}]", _format(value)) for index, value in enumerate(values))


def _format(value: Any) -> str:
    """Значення → рядок так, як його чекає OLX.

    Дві неочевидності:

    * **Числа.** `price_from` у нас `float`, і наївний `str(5000.0)` дав би
      `filter_float_price:from=5000.0`. OLX таке приймає, але в логах і тестах
      `5000` читається краще, а зайвий `.0` ще й ламає порівняння з URL-ами зі
      зразків розвідки.
    * **`filter_bool_*`.** OLX чекає `1`/`0`, а не `true`/`false` (§4.3.2,
      §4.3.3 розвідки: у прикладах і живих запитах — лише `filter_bool_x=1`).
      `0` для нього — явне «ні», а не «без фільтра» (кат. 6: `=1` → 6839,
      `=0` → 25300 з бази 61913); «без фільтра» — це відсутність ключа
      (§4.3.3), яку контролює викликач, а не `_format`.
    """
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)
