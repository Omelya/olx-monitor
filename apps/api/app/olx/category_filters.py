"""Опис фільтрів категорії: `metadata.filters` → наш нормалізований вигляд.

Це третій довідник OLX поруч із гео й деревом категорій, і саме з нього форма
дізнається, які додаткові поля має категорія: загальна площа в нерухомості,
пробіг і об'єм двигуна в авто. Джерело — `GET /api/v1/offers/` з
`return_filters=true` (`docs/olx-api/README.md`, §4.3).

**Чому джерело — API, а не HTML.** Опис фільтрів існує у двох виглядах, і
HTML-варіант (`__PRERENDERED_STATE__.listing.listing.metaData.filters`,
зразок `filters-html-metadata.json`) справді багатший: `search_label`,
`break_line`, `clear_on_change`. Узятий усе одно API, і на це три причини —
за спаданням ваги:

1. **HTML адресується слагом, а не id.** Сторінка називається
   `/uk/nedvizhimost/doma/prodazha-domov/`, і зіставлення «id категорії → шлях»
   у нас немає (у дереві категорій лежать id, назва, батько й рівень).
   Тобто для ендпоінта `/dictionaries/categories/{id}/filters` HTML просто
   не має адреси, за якою його спитати.
2. **`type` у двох схемах різний.** HTML каже `multiselect` там, де API каже
   `select` (`filter_enum_heating`, `filter_enum_repair` у категорії 1602), а
   вся таблиця нормалізації нижче перевірена живими запитами саме проти
   **API-шних** типів (§4.3.2). Змішати дві схеми означає зламати мапінг
   у query-параметри.
3. **Ціна запиту.** JSON — кілька кілобайт, сторінка пошуку — ~3.3 МБ.
   Для довідника, який питається на кожну категорію окремо, це вирішально.

Втрата від цього вибору майже нульова, і це видно зі зразків: `unit` API
віддає там само, де й HTML (`filter_float_total_area` → «м²» у категорії 1602,
`filter_float_motor_mileage_thou` → «тис.км.» у 108), `searchLabel` — теж, а
`order` лежить у `option.order`. HTML-ексклюзивними лишаються `break_line`,
`clear_on_change` та іконки значень — тобто оформлення, а не дані.

**Чому `kind`, а не сирий `type`.** Сирий `type` не описує спосіб передачі
параметра однозначно: `filter_enum_vin_number` має `type: "input"` і є
**текстовим полем**, а не переліком, попри префікс `enum`. Вирішує пара
«тип + префікс імені», і таблиця цього зіставлення — знання про OLX, тож їй
місце тут, поруч із `params.py`, а не в кожному споживачі API окремо.

| Сире від OLX | Наш `kind` | Як передається в запиті | `multiple` |
|---|---|---|---|
| `type=input` + `filter_float_*` | `range` | `name:from=` / `name:to=` | ні |
| `type=price` + `filter_float_*` | `range` | те саме | ні |
| `type=salary` + `filter_float_*` | `range` | те саме | ні |
| `type=input` + `filter_enum_*` | `text` | `name=<підрядок>` | так |
| `type=select` + `filter_enum_*` | `select` | `name[0]=<значення>` | так |
| `type=checkboxes` + `filter_enum_*` | `multiselect` | `name[0]=`, `name[1]=`, … (АБО) | так |
| `type=checkbox` + `filter_bool_*` | `bool` | `name=1`, індекс **заборонений** | ні |
| `type=price` + `filter_enum_*` | — | **відкидається**, див. нижче | — |

⚠️ **`multiple` йде за префіксом імені, а не за `kind`** — це окрема ознака, і
вона з `kind` не виводиться: OLX типізує `filter_enum_state` як `select`, але
масив із нього приймає (§3.5.3). Деталі — біля `_MULTIPLE_PREFIXES`.

⚠️ **Ціна приходить двічі, і це розв'язується у два кроки.** OLX оголошує
`filter_enum_price` і `filter_float_price` з однаковим лейблом («Цена за 1 шт.»
у категорії 85, зразок `offers-return-filters.json`) — тобто дублікат, і
намалювати з нього два однакові поля було б помилкою. Дублікат знімається
несиметрично, бо ці два записи різні за суттю:

1. `filter_enum_price` **відкидається зовсім**: OLX його оголошує, але не
   застосовує — `filter_enum_price:from=500000` дає рівно 0 результатів
   (§4.3.2). Поле, яке завжди повертає порожню видачу, показувати нема сенсу.
2. `filter_float_price` **лишається, але з `form_provided=True`**: він
   робочий, проте це ті самі `price_from`/`price_to`, які у формі вже є
   власними полями. Прапорець каже UI «не малюй мене вдруге», не приховуючи
   від нього самого опису (лейбл, `option.ranges` — придатні як підказки).

Тобто після нормалізації поле ціни лишається рівно одне, і воно позначене.

⚠️ **Стан товару — та сама історія, але без дубліката.** `filter_enum_state`
OLX не дублює, проте форма (задача #475) отримала власне поле — мультивибір
над `state` у `FilterParams`. Тому `filter_enum_state` теж позначається
`form_provided=True`: опис (лейбл, значення) лишається придатним для інших
споживачів довідника, а динамічна секція його не малює.

⚠️ **У `bool` немає значень, і це навмисно.** OLX описує `filter_bool_*`
одним значенням, але воно — лейбл, а не те, що треба передати: у
`filter_bool_accommodation` значення `yes`, а живою перевіркою фільтрує
`filter_bool_accommodation=1` (§4.3.3). Тому для `bool` `values` порожній, а
форма шле `=1`; знятий чекбокс має **прибирати ключ**, бо `=0` — це явне «ні».

⚠️ **`type=salary` теж не має значень:** там `values` описує період («за
місяць» / «за годину»), а не допустимі суми, і передати туди `monthly` — 400.
Значення лишаються тільки в `select` і `multiselect`, тобто саме там, де вони
справді допустимі значення параметра.

**Категорія без фільтрів — нормальний стан.** У частини категорій (3428
«Оренда та прокат», 1153 «Обмін») ключа `filters` у `metadata` просто немає —
не порожній список, а немає ключа (§4.3.6, зразок `filters-edge-cases.json`).
Тут це порожній кортеж, а не помилка.

Кешування, деградація й закомічений снапшот — у `app/services/dictionaries.py`
і `app/olx/snapshots.py`; тут, як і в решті `app/olx/`, лише розбір.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Final

from pydantic import model_validator

from app.olx.dictionaries import OlxDictionaryModel
from app.olx.errors import OlxParseError
from app.schemas.dictionary import CategoryFilterKind, CategoryFilterValueType

logger = logging.getLogger(__name__)

#: Три префікси імен фільтрів (§4.3.2). Самі по собі вони спосіб передачі
#: параметра НЕ визначають — тільки в парі з `type`.
ENUM_PREFIX: Final = "filter_enum_"
FLOAT_PREFIX: Final = "filter_float_"
BOOL_PREFIX: Final = "filter_bool_"

#: Таблиця нормалізації з докстрінга модуля: (сирий `type`, префікс) → наш `kind`.
_KINDS: Final[dict[tuple[str, str], CategoryFilterKind]] = {
    ("input", FLOAT_PREFIX): CategoryFilterKind.RANGE,
    ("price", FLOAT_PREFIX): CategoryFilterKind.RANGE,
    ("salary", FLOAT_PREFIX): CategoryFilterKind.RANGE,
    ("input", ENUM_PREFIX): CategoryFilterKind.TEXT,
    ("select", ENUM_PREFIX): CategoryFilterKind.SELECT,
    ("checkboxes", ENUM_PREFIX): CategoryFilterKind.MULTISELECT,
    ("checkbox", BOOL_PREFIX): CategoryFilterKind.BOOL,
}

#: Де перелік значень справді є переліком допустимих значень параметра.
#: У `bool` і `salary` (він стає `range`) `values` описує щось інше — див.
#: докстрінг модуля.
_KINDS_WITH_VALUES: Final = frozenset({CategoryFilterKind.SELECT, CategoryFilterKind.MULTISELECT})

#: Фільтр, який OLX оголошує, але не застосовує: `filter_enum_price:from`
#: завжди дає 0 результатів (§4.3.2). Ім'я перевіряється окремо від пари
#: «`type=price` + enum-префікс» навмисно: пара — це правило, перевірене на
#: 30 категоріях, а ім'я — той конкретний фільтр, який ловили живими запитами.
#: Якщо OLX колись перепозначить йому `type`, друга перевірка втримає.
DEAD_PRICE_FILTER: Final = "filter_enum_price"

#: Хто приймає **масив** значень (§3.5, задача #470, проби `probe.py multivalue`).
#:
#: Розвідка міряла не HTTP-код, а `visible_total_count` і вміст `data[]`, і
#: вердикт вийшов рівно за родиною імені, а не за `type`: масив приймає
#: **лише** `filter_enum_*`. `filter_float_*` (у т.ч. `filter_float_price`) на
#: індексовану форму відповідає 400 `array given`, `filter_bool_x[0]=1` — теж
#: 400 (§3.5.5), і для прапорця «масив» не має сенсу й логічно.
#:
#: ⚠️ Ознака навмисно не виводиться з `kind`. OLX типізує `filter_enum_state`
#: як `select` (тобто в нас `kind=select`), але живою пробою він приймає
#: `[0]=new&[1]=used` і дає рівно суму — 7038 + 66871 = 73909 (§3.5.3).
#: Тобто «select» у OLX означає вигляд контролу, а не арність параметра, і
#: прив'язати мультивибір до `kind` означало б відібрати в форми чекбокси там,
#: де OLX їх дозволяє.
_MULTIPLE_PREFIXES: Final = frozenset({ENUM_PREFIX})

#: Ціна вже є окремими полями форми (`price_from`/`price_to` у `FilterParams`),
#: тому `filter_float_price` позначається, а не відкидається: описом OLX
#: (лейбл, `option.ranges`) форма скористатися може, а от малювати з нього ще
#: одну пару полів — ні. Пор. `DEAD_PRICE_FILTER`, який саме відкидається.
PRICE_FILTER: Final = "filter_float_price"

#: Так само і стан товару: `state` у `FilterParams` (задача #475) — власне
#: поле форми (мультивибір), тож `filter_enum_state` тут позначається, а не
#: віддається як категорійний. Без цього прапорця динамічна секція
#: (`CategoryFilterFields`) намалювала б стан удруге.
STATE_FILTER: Final = "filter_enum_state"

#: Поля, які OLX оголошує як категорійні фільтри, але форма вже показує їх
#: власними полями. Порівняно з `PRICE_FILTER` окремо: `form_provided`
#: перевіряється проти всієї множини, а не лише проти ціни.
_FORM_PROVIDED_FILTERS: Final = frozenset({PRICE_FILTER, STATE_FILTER})

#: `constraints.type` → наш `value_type`.
_VALUE_TYPES: Final[dict[str, CategoryFilterValueType]] = {
    "float": CategoryFilterValueType.FLOAT,
    "integer": CategoryFilterValueType.INTEGER,
    "string": CategoryFilterValueType.STRING,
}


class OlxFilterValue(OlxDictionaryModel):
    """Одне допустиме значення `select`/`multiselect`.

    `value` — те, що поїде в query-параметр, `label` — те, що бачить людина.
    Мова лейбла змішана й керуванню не піддається (§4.3.5): у сусідніх
    фільтрах однієї категорії трапляються і українські, і російські назви.
    """

    value: str
    label: str


class OlxCategoryFilter(OlxDictionaryModel):
    """Один фільтр категорії — нормалізований, готовий для форми."""

    #: Сире ім'я OLX. Воно ж ключ у `FilterParams` — тому й не перекладається.
    name: str
    label: str
    kind: CategoryFilterKind
    value_type: CategoryFilterValueType
    #: «тис.км.», «л.», «м²» — є не в кожного фільтра.
    unit: str | None = None
    #: Лише для `select`/`multiselect`; для решти — порожньо (див. докстрінг модуля).
    values: tuple[OlxFilterValue, ...] = ()
    #: `option.ranges` — підказки для UI (datalist), а не межі: OLX не забороняє
    #: значення поза цим переліком. `int | float`, щоб роки лишалися роками:
    #: `float` перетворив би 1930 на «1930.0».
    suggested_ranges: tuple[int | float, ...] = ()
    #: Чи приймає OLX кілька значень (§3.5) — див. `_MULTIPLE_PREFIXES`.
    multiple: bool = False
    #: Ціна й стан: форма показує їх власними полями, тож удруге малювати не треба.
    form_provided: bool = False

    @model_validator(mode="after")
    def _derive_flags(self) -> OlxCategoryFilter:
        """Вивести `multiple` і `form_provided` з імені фільтра.

        Обидві ознаки — чиста функція від `name`, і рахувати їх треба **тут**, а
        не лише в `_normalize`: цю ж модель наповнює снімок
        (`app/olx/snapshots.py::load_category_filters`), а він знятий до появи
        цих полів і в JSON їх не має. Без цього резерв віддавав би все з
        `multiple=False`/`form_provided=False` — тобто рівно тоді, коли OLX
        лежить, форма втратила б мультивибір і намалювала б ціну та стан удруге.

        Перезаписуємо, а не доповнюємо відсутнє: джерелом істини лишається
        таблиця в цьому модулі, і розбіжність у вхідних даних — привід їх
        виправити, а не поважати.
        """
        object.__setattr__(self, "multiple", _prefix_of(self.name) in _MULTIPLE_PREFIXES)
        object.__setattr__(self, "form_provided", self.name in _FORM_PROVIDED_FILTERS)
        return self


def parse_category_filters(
    payload: Any, *, category_id: int | None = None
) -> tuple[OlxCategoryFilter, ...]:
    """Відповідь `/offers/?return_filters=true` → опис фільтрів категорії.

    Порожній кортеж — **валідний результат**: у частини категорій фільтрів
    немає взагалі. А от відсутність самої `metadata` — це вже зміна схеми, і
    вона гучна: мовчазний порожній список тут виглядав би як «у категорії
    немає фільтрів», хоча насправді ми перестали їх бачити в усіх категоріях.
    """
    where = f"фільтри категорії {category_id}" if category_id else "фільтри категорії"
    if not isinstance(payload, Mapping):
        raise OlxParseError(f"{where}: очікувався об'єкт, прийшов {type(payload).__name__}")
    metadata = payload.get("metadata")
    if not isinstance(metadata, Mapping):
        raise OlxParseError(
            f"{where}: у відповіді немає об'єкта `metadata` (ключі: {sorted(payload)})"
        )

    raw = metadata.get("filters")
    if raw is None:
        logger.debug("%s: ключа `filters` немає — у категорії немає фільтрів", where)
        return ()
    if not isinstance(raw, list):
        raise OlxParseError(f"{where}: `metadata.filters` — {type(raw).__name__}, а не список")

    parsed: list[OlxCategoryFilter] = []
    for item in raw:
        if not isinstance(item, Mapping):
            logger.warning("%s: запис опису — %s, а не об'єкт", where, type(item).__name__)
            continue
        normalized = _normalize(item, where=where)
        if normalized is not None:
            parsed.append(normalized)
    return tuple(parsed)


# ──────────────────────────── нормалізація ────────────────────────────


def _normalize(raw: Mapping[str, Any], *, where: str) -> OlxCategoryFilter | None:
    """Сирий запис `metadata.filters` → наш фільтр, або `None`, якщо він нам не годиться.

    `None` тут — не збій: так відкидаються і перевірена пустишка
    `filter_enum_price`, і будь-яка нова комбінація `type`/префікса, для якої
    ми не знаємо способу передачі параметра. Намалювати поле, не вміючи
    відправити його значення, гірше, ніж не показати його зовсім.
    """
    name = raw.get("name")
    raw_type = raw.get("type")
    if not isinstance(name, str) or not name or not isinstance(raw_type, str):
        logger.warning("%s: запис без `name`/`type` (%.120s)", where, raw)
        return None

    prefix = _prefix_of(name)
    if prefix is None:
        logger.warning("%s: у фільтра %s невідомий префікс імені — пропускаю", where, name)
        return None

    if name == DEAD_PRICE_FILTER or (raw_type == "price" and prefix == ENUM_PREFIX):
        # Оголошений, але не фільтрує (§4.3.2). Мовчки й без warning: він є в
        # кожній категорії з ціною, тобто це штатний стан, а не аномалія.
        logger.debug("%s: %s відкинуто — OLX його оголошує, але не застосовує", where, name)
        return None

    kind = _KINDS.get((raw_type, prefix))
    if kind is None:
        logger.warning(
            "%s: у фільтра %s невідома пара type=%r/префікс=%r — пропускаю. "
            "Схема OLX змінилася, таблицю нормалізації треба доповнити "
            "(app/olx/category_filters.py)",
            where,
            name,
            raw_type,
            prefix,
        )
        return None

    values = (
        _values(raw.get("values"), where=where, name=name) if kind in _KINDS_WITH_VALUES else ()
    )
    return OlxCategoryFilter(
        name=name,
        # Лейбл без назви — не привід ховати робочий фільтр: сире ім'я
        # читається гірше, але дозволяє формі показати хоч щось.
        label=_text(raw.get("label")) or name,
        kind=kind,
        value_type=_value_type(raw.get("constraints"), kind=kind, name=name, where=where),
        unit=_text(raw.get("unit")),
        values=values,
        suggested_ranges=_ranges(raw.get("option")),
        # `multiple` і `form_provided` тут не задаються: їх виводить із `name`
        # валідатор моделі — щоб снімок отримував їх так само, як живий OLX.
    )


def _text(raw: Any) -> str | None:
    """Непорожній рядок або `None` — у OLX трапляється і `null`, і `""`."""
    return raw.strip() or None if isinstance(raw, str) else None


def _prefix_of(name: str) -> str | None:
    for prefix in (ENUM_PREFIX, FLOAT_PREFIX, BOOL_PREFIX):
        if name.startswith(prefix):
            return prefix
    return None


def _value_type(
    constraints: Any, *, kind: CategoryFilterKind, name: str, where: str
) -> CategoryFilterValueType:
    """`constraints.type` → тип значення; за замовчуванням — за `kind`.

    ⚠️ Розбирається саме **об'єктна** форма (`{"type": "float"}`), бо джерело —
    API. У HTML-схемі те саме поле — просто рядок; змішувати їх не можна
    (див. докстрінг модуля).
    """
    raw = constraints.get("type") if isinstance(constraints, Mapping) else None
    if isinstance(raw, str):
        known = _VALUE_TYPES.get(raw)
        if known is not None:
            return known
        logger.warning("%s: у фільтра %s невідомий constraints.type=%r", where, name, raw)
    # `range` без констрейнта числовий за визначенням, решта — рядкові.
    return (
        CategoryFilterValueType.FLOAT
        if kind is CategoryFilterKind.RANGE
        else CategoryFilterValueType.STRING
    )


def _values(raw: Any, *, where: str, name: str) -> tuple[OlxFilterValue, ...]:
    """Перелік допустимих значень. Битий запис пропускаємо, а не падаємо на ньому.

    Компроміс той самий, що в `_parse_items` для гео: втратити один варіант
    «Дизель» неприємно, втратити через нього весь опис категорії — гірше.
    """
    if not isinstance(raw, list):
        if raw is not None:
            logger.warning("%s: у фільтра %s `values` — %s", where, name, type(raw).__name__)
        return ()

    values: list[OlxFilterValue] = []
    skipped = 0
    for item in raw:
        value = item.get("value") if isinstance(item, Mapping) else None
        if not isinstance(value, str | int | float) or isinstance(value, bool):
            skipped += 1
            continue
        label = _text(item.get("label")) if isinstance(item, Mapping) else None
        values.append(OlxFilterValue(value=str(value), label=label or str(value)))
    if skipped:
        logger.warning("%s: у фільтра %s пропущено %s значень без `value`", where, name, skipped)
    return tuple(values)


def _ranges(option: Any) -> tuple[int | float, ...]:
    """`option.ranges` — підказки для UI. Не список чисел — просто немає підказок."""
    raw = option.get("ranges") if isinstance(option, Mapping) else None
    if not isinstance(raw, list):
        return ()
    return tuple(
        item for item in raw if isinstance(item, int | float) and not isinstance(item, bool)
    )
