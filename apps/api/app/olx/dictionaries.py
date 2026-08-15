"""Довідники OLX: гео (області → міста → райони) і дерево категорій.

Два джерела під одним дахом, і надійність у них різна — тому й поводимося з
ними по-різному.

**Гео — повноцінне JSON API** (`docs/olx-api/README.md`, §4.1). Три ендпоінти,
без авторизації, стабільна схема. Єдина пастка — пагінація, і вона неочевидна:

⚠️ **`cities/` за замовчуванням віддає лише 30 записів, а `offset` НЕ працює.**
Розвідка писала, що ендпоінт «приймає `limit` та `offset`» — щодо `offset` це
виявилося неправильним (жива перевірка 13.08.2026): `?limit=500&offset=1000`
повертає ті самі перші 500 міст, що й `offset=0`. Тобто класична пагінація
сторінками тут дала б дублікати й нескінченний цикл, а наївний запит без
`limit` — мовчки обрізаний довідник на 30 міст (у Львівській області їх 1917).

Тому єдиний робочий спосіб — **один запит із завідомо великим `limit`**, а
ознака «нас обрізали» — рівно повна сторінка. Якщо `len(data) == limit`,
`limit` подвоюється й запит повторюється (див. `OlxClient.fetch_cities`).
Живі заміри: `limit=100` → 100, `limit=500` → 500, `limit=2000` → 1189,
`limit=5000` → 1189. Тест `test_dictionaries.py::test_fetch_cities_*` ловить
саме обрізаний довідник.

**Категорії — окремого ендпоінта немає** (§4.2). Дерево з 2202 категорій із
**українськими** назвами вшите в HTML сторінки пошуку, у
`window.__PRERENDERED_STATE__`. Це єдине джерело українських назв: лейбли
фільтрів через API завжди приходять російською (§2.3).

Розбір HTML крихкий за визначенням, і сторінка важить ~3.3 МБ, тому:

* ходимо туди **рідко** (кеш із довгим TTL — `app/services/dictionaries.py`);
* у репозиторії лежить закомічений снімок дерева
  (`app/olx/data/categories.json`) як надійний fallback;
* оновлює його окремий скрипт (`scripts/refresh_olx_dictionaries.py`), а не
  фонова задача: якщо OLX змінить розмітку, це має помітити людина, а не
  тихо зламатися вночі.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.olx.errors import OlxParseError

logger = logging.getLogger(__name__)

# ────────────────────────────── ендпоінти ──────────────────────────────

REGIONS_PATH: Final = "/api/v1/geo-encoder/regions/"
CITIES_PATH: Final = "/api/v1/geo-encoder/regions/{region_id}/cities/"
DISTRICTS_PATH: Final = "/api/v1/geo-encoder/cities/{city_id}/districts/"

#: Сторінка, з HTML якої дістається дерево категорій. `/uk/list/` — найлегша з
#: тих, що містять повний `categories.list`: без пошукового запиту й без
#: прив'язки до категорії, але стан пререндериться той самий.
CATEGORIES_PAGE_PATH: Final = "/uk/list/"

#: Стартовий `limit` для міст. 2000 з запасом перекриває найбільшу область
#: (Львівська — 1917 міст станом на 13.08.2026), тож у типовому випадку це
#: один запит.
CITIES_PAGE_SIZE: Final = 2000
#: Стеля подвоєння. Захист від нескінченного циклу, якщо OLX почне обрізати
#: видачу власною межею, меншою за наш `limit`: тоді умова «повна сторінка»
#: виконуватиметься завжди.
CITIES_MAX_PAGE_SIZE: Final = 32_000

#: Маркер стану у HTML. Значення — **двічі закодований** JSON (§5).
PRERENDERED_STATE_MARKER: Final = "__PRERENDERED_STATE__"


# ─────────────────────────────── моделі ────────────────────────────────
# Імена полів навмисно збігаються з нашим HTTP-контрактом (`app/schemas/
# dictionary.py`): між шарами лишається `model_validate`, а не ручний мапінг.


class OlxDictionaryModel(BaseModel):
    """Спільні налаштування: зайві поля OLX ігноруємо, свої — незмінні."""

    #: `extra="ignore"`: у міст є ще `county`, координати, `zoom`, `radius` —
    #: для довідника вони не потрібні, а поява нових полів не має ламати розбір.
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)


class OlxRegion(OlxDictionaryModel):
    """Область (`/geo-encoder/regions/`). Їх 25 і вони не змінюються."""

    id: int
    name: str
    #: Слаг OLX (`ko`, `dnp`). У пошуку не використовується, але це стабільний
    #: людський ключ — зручно звіряти снімок після оновлення.
    normalized_name: str | None = None


class OlxCity(OlxDictionaryModel):
    """Місто або село (`/geo-encoder/regions/{id}/cities/`)."""

    id: int
    name: str
    normalized_name: str | None = None
    #: Підказка, чи є сенс питати `districts/`. Районів немає у переважної
    #: більшості: з 29 798 міст їх мають 13.
    has_districts: bool = False


class OlxDistrict(OlxDictionaryModel):
    """Район міста (`/geo-encoder/cities/{id}/districts/`)."""

    id: int
    city_id: int
    name: str


class OlxCategory(OlxDictionaryModel):
    """Вузол дерева категорій із `__PRERENDERED_STATE__.categories.list`.

    Беремо мінімум, потрібний для селекта: id, назву, батька й рівень.
    `children` не зберігаємо — дерево однозначно відновлюється з `parent_id`,
    а дублювати зв'язок в обидва боки означає мати два джерела правди.
    """

    id: int
    name: str
    #: `null` для 16 категорій верхнього рівня. В OLX там `0` — нормалізуємо,
    #: щоб «немає батька» виглядало як `None`, а не як id неіснуючої категорії.
    parent_id: int | None = Field(default=None, alias="parentId")
    #: 1..4. Дублює глибину `parent_id`, але приходить готовим і дозволяє
    #: відсортувати дерево, не будуючи його.
    level: int = 1

    @field_validator("parent_id", mode="after")
    @classmethod
    def _root_has_no_parent(cls, value: int | None) -> int | None:
        return value or None


# ─────────────────────────────── розбір ────────────────────────────────


def data_items(payload: Any, *, what: str) -> list[Any]:
    """`{"data": [...]}` → сам список.

    Гео-ендпоінти віддають рівно цей конверт і нічого більше: ні `metadata`,
    ні `links` (на відміну від пошуку). Тому й перевірка проста.
    """
    if not isinstance(payload, Mapping):
        raise OlxParseError(f"{what}: очікувався об'єкт, прийшов {type(payload).__name__}")
    items = payload.get("data")
    if not isinstance(items, list):
        raise OlxParseError(f"{what}: у відповіді немає списку `data` (ключі: {sorted(payload)})")
    return items


def parse_regions(items: Sequence[Any]) -> tuple[OlxRegion, ...]:
    return _parse_items(items, OlxRegion, what="області")


def parse_cities(items: Sequence[Any]) -> tuple[OlxCity, ...]:
    return _parse_items(items, OlxCity, what="міста")


def parse_districts(items: Sequence[Any]) -> tuple[OlxDistrict, ...]:
    return _parse_items(items, OlxDistrict, what="райони")


def parse_categories(html: str) -> tuple[OlxCategory, ...]:
    """Дерево категорій із HTML сторінки пошуку (§4.2, §5).

    Кидає `OlxParseError` на будь-якому кроці, де розмітка виявилася не тією,
    що ми очікуємо. Це навмисно гучно: мовчазний порожній результат виглядав
    би як «в OLX більше немає категорій», а насправді означає, що фронтенд
    OLX переїхав і снімок треба оновлювати іншим способом.
    """
    state = extract_prerendered_state(html)
    categories = state.get("categories")
    if not isinstance(categories, Mapping):
        raise OlxParseError(
            f"У {PRERENDERED_STATE_MARKER} немає об'єкта `categories` (ключі: {sorted(state)})"
        )
    raw = categories.get("list")
    if not isinstance(raw, Mapping) or not raw:
        raise OlxParseError(f"`categories.list` порожній або не об'єкт ({type(raw).__name__})")

    parsed = _parse_items(list(raw.values()), OlxCategory, what="категорії")
    known = {category.id for category in parsed}
    orphans = [
        category.id
        for category in parsed
        if category.parent_id is not None and category.parent_id not in known
    ]
    if orphans:
        # Не помилка: OLX інколи лишає в дереві вузли, батьків яких немає в
        # тому самому зрізі. Для UI вони просто не мають шляху — але про це
        # варто знати, коли дерево раптом «схудне».
        logger.warning(
            "У дереві категорій %s вузлів без батька, напр. %s", len(orphans), orphans[:5]
        )
    return parsed


def extract_prerendered_state(html: str) -> Mapping[str, Any]:
    """`window.__PRERENDERED_STATE__ = "<json-у-json>"` → словник (§5).

    Значення закодоване двічі: спочатку JSON-рядок, усередині якого ще один
    JSON. `raw_decode` розбирає перший і сам зупиняється там, де рядок
    закінчився, — тому не потрібно вгадувати, де в мегабайтному HTML кінець
    присвоєння.
    """
    marker = html.find(PRERENDERED_STATE_MARKER)
    if marker < 0:
        raise OlxParseError(
            f"У сторінці немає {PRERENDERED_STATE_MARKER} — розмітка OLX змінилася "
            f"(отримано {len(html)} символів)"
        )
    assignment = html.find("=", marker)
    if assignment < 0:
        raise OlxParseError(f"Після {PRERENDERED_STATE_MARKER} немає присвоєння")

    try:
        payload, _ = json.JSONDecoder().raw_decode(html[assignment + 1 :].lstrip())
    except ValueError as exc:
        raise OlxParseError(f"{PRERENDERED_STATE_MARKER} — не JSON: {exc}") from exc
    if not isinstance(payload, str):
        raise OlxParseError(
            f"{PRERENDERED_STATE_MARKER} мав бути рядком із JSON, а не {type(payload).__name__}"
        )
    try:
        state = json.loads(payload)
    except ValueError as exc:
        raise OlxParseError(
            f"Внутрішній JSON {PRERENDERED_STATE_MARKER} зіпсований: {exc}"
        ) from exc
    if not isinstance(state, Mapping):
        raise OlxParseError(f"Стан сторінки — {type(state).__name__}, очікувався об'єкт")
    return state


def _parse_items[T: OlxDictionaryModel](
    items: Sequence[Any], model: type[T], *, what: str
) -> tuple[T, ...]:
    """Список сирих записів → моделі. Битий запис пропускаємо, порожній результат — помилка.

    Компроміс між двома поганими крайнощами. Падати через одне місто з `name:
    null` — це втратити весь довідник області через один зіпсований запис.
    Мовчки повертати порожній список — це віддати користувачу порожній селект
    і виглядати робочим. Тому: пропускаємо поодинокі, кидаємо, якщо не
    розібралося **нічого**.
    """
    parsed: list[T] = []
    skipped: list[Any] = []
    for item in items:
        if not isinstance(item, Mapping):
            skipped.append(item)
            continue
        try:
            parsed.append(model.model_validate(item))
        except ValidationError as exc:
            skipped.append(exc.errors()[0] if exc.errors() else item)

    if skipped:
        logger.warning(
            "%s: пропущено %s записів з %s (перший: %.200s)",
            what,
            len(skipped),
            len(items),
            skipped[0],
        )
    if items and not parsed:
        raise OlxParseError(
            f"{what}: жоден з {len(items)} записів не розібрався — схема OLX змінилася"
        )
    return tuple(parsed)
