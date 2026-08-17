"""Схеми довідників OLX — те, що бачить фронтенд у `/dictionaries/*`.

Кожна відповідь — не голий масив, а конверт із полем `source`. Це не
церемонія: довідник може приїхати з чотирьох різних місць, і різниця між
«свіжі дані з OLX» та «снімок, закомічений місяць тому» користувачу видима.
Масив сам по собі цього не розповість, а заголовок відповіді загубився б у
згенерованому TypeScript-клієнті.

Чотири конкретні конверти замість одного generic-а — навмисно: Pydantic-generic
дав би в OpenAPI імена на кшталт `DictionaryResponse_RegionRead_`, і рівно
такі ж типи з'явилися б у `schema.d.ts`.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class DictionarySource(StrEnum):
    """Звідки взялися дані у цій конкретній відповіді."""

    #: Щойно з OLX.
    OLX = "olx"
    #: З кешу Redis, у межах строку свіжості.
    CACHE = "cache"
    #: З кешу, але строк свіжості минув: OLX недоступний, а порожній селект
    #: гірший за трохи застарілий.
    STALE_CACHE = "stale_cache"
    #: Зі снімка в репозиторії. Останній рубіж — див. `app/olx/data/`.
    SNAPSHOT = "snapshot"


class RegionRead(BaseModel):
    """Область України."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ідентифікатор області в OLX", examples=[25])
    name: str = Field(description="Назва українською", examples=["Київська область"])
    normalized_name: str | None = Field(default=None, description="Слаг OLX", examples=["ko"])


class CityRead(BaseModel):
    """Місто або село."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ідентифікатор міста в OLX", examples=[268])
    name: str = Field(description="Назва українською", examples=["Київ"])
    normalized_name: str | None = Field(default=None, description="Слаг OLX", examples=["kiev"])
    has_districts: bool = Field(
        default=False,
        description="Чи є сенс питати райони. `true` лише у 13 міст із ~30 тисяч.",
        examples=[True],
    )


class DistrictRead(BaseModel):
    """Район міста."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ідентифікатор району в OLX", examples=[1])
    city_id: int = Field(description="Місто, якому належить район", examples=[268])
    name: str = Field(description="Назва українською", examples=["Голосіївський"])


class CategoryFilterKind(StrEnum):
    """Спосіб, у який фільтр категорії передається в запиті — і, отже, контрол у формі.

    Це **наш** тип, а не сирий `type` від OLX: сирий не описує спосіб передачі
    однозначно (`filter_enum_vin_number` має `type: "input"` і є текстовим
    полем, попри префікс `enum`). Таблиця зіставлення — у докстрінгу
    `app/olx/category_filters.py`.
    """

    #: Числовий діапазон: `name:from=` / `name:to=`. Два поля у формі.
    RANGE = "range"
    #: Один варіант із переліку: `name[0]=<значення>`.
    SELECT = "select"
    #: Кілька варіантів; кілька значень об'єднуються через **АБО**.
    MULTISELECT = "multiselect"
    #: Прапорець: `name=1`. ⚠️ Знятий чекбокс має **прибирати ключ**, бо `=0` —
    #: це явне «ні», а не «без фільтра».
    BOOL = "bool"
    #: Вільний текст; OLX шукає за підрядком.
    TEXT = "text"


class CategoryFilterValueType(StrEnum):
    """`constraints.type` від OLX — чим перевіряти введене число чи рядок.

    ⚠️ Тип OLX перевіряє (`...:from=abc` → 400), а от **значення** — ні:
    невідоме значення enum дає 200 і порожню видачу (§4.3.1).
    """

    FLOAT = "float"
    INTEGER = "integer"
    STRING = "string"


class CategoryFilterValueRead(BaseModel):
    """Одне допустиме значення `select`/`multiselect`."""

    model_config = ConfigDict(from_attributes=True)

    value: str = Field(description="Що піде в query-параметр OLX", examples=["543"])
    label: str = Field(
        description="Як його називає OLX. Мова змішана й керуванню не піддається.",
        examples=["Дизель"],
    )
    label_uk: str | None = Field(
        default=None,
        description=(
            "Наш переклад. `null` — у словнику такого значення немає; показувати "
            "тоді `label`. Словник наповнює окрема задача, тож поки що тут завжди `null`."
        ),
        examples=["Дизель"],
    )


class CategoryFilterRead(BaseModel):
    """Один фільтр категорії — усе, що потрібно формі, щоб намалювати поле."""

    model_config = ConfigDict(from_attributes=True)

    name: str = Field(
        description="Сире ім'я фільтра в OLX. Воно ж — ключ у `params` фільтра.",
        examples=["filter_float_total_area"],
    )
    label: str = Field(description="Назва від OLX", examples=["Общая площадь"])
    label_uk: str | None = Field(
        default=None,
        description="Наш переклад назви; `null` — показувати `label`.",
        examples=["Загальна площа"],
    )
    kind: CategoryFilterKind = Field(
        description="Який контрол малювати й як передавати значення",
        examples=[CategoryFilterKind.RANGE],
    )
    value_type: CategoryFilterValueType = Field(
        description="Тип значення за `constraints` OLX",
        examples=[CategoryFilterValueType.FLOAT],
    )
    multiple: bool = Field(
        default=False,
        description=(
            "Чи приймає OLX **кілька значень** цього фільтра. `true` — форма може "
            "малювати чекбокси: значення передаються індексовано (`name[0]=`, `name[1]=`) "
            "і об'єднуються через **АБО**. `false` — лише одне значення.\n\n"
            "Встановлено розвідкою §3.5: масив приймає **виключно** родина "
            "`filter_enum_*`, тобто `select`, `multiselect` і `text`. `range` "
            "(`filter_float_*`) і `bool` (`filter_bool_*`) — ні, причому "
            "`filter_bool_x[0]=1` OLX відповідає 400.\n\n"
            "⚠️ Повторений ключ (`name=a&name=b`) масивом **не є ніде**: OLX мовчки "
            "лишає останнє значення. Тільки індексована форма."
        ),
        examples=[True],
    )
    form_provided: bool = Field(
        default=False,
        description=(
            "`true` — це поле форма вже має окремо, і малювати його ще раз із цього "
            "списку не треба. Стосується лише ціни: `filter_float_price` — це ті самі "
            "`price_from`/`price_to`, які у формі є власними полями."
        ),
        examples=[False],
    )
    unit: str | None = Field(
        default=None,
        description="Одиниця виміру, якщо OLX її вказав",
        examples=["м²"],
    )
    values: list[CategoryFilterValueRead] = Field(
        default_factory=list,
        description=(
            "Допустимі значення — лише для `select` і `multiselect`. У `bool` і "
            "`range` OLX теж віддає `values`, але там це лейбл і період, а не "
            "значення параметра, тому список порожній."
        ),
    )
    # `int | float`, а не просто `float`: OLX віддає роки й пробіг цілими, і
    # перетворення на `float` показало б у формі «1930.0» замість «1930».
    suggested_ranges: list[int | float] = Field(
        default_factory=list,
        description=(
            "Підказки для числових полів (`option.ranges` від OLX) — саме підказки, "
            "а не межі: значення поза переліком OLX приймає."
        ),
        examples=[[10, 50, 100, 200, 500]],
    )


class CategoryRead(BaseModel):
    """Вузол дерева категорій.

    Дерево передається **плоским списком**: 2202 вузли з `parent_id` важать
    менше за вкладену структуру, а зібрати з них ієрархію на клієнті — це один
    прохід по масиву.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ідентифікатор категорії в OLX", examples=[85])
    name: str = Field(description="Назва українською", examples=["Смартфони / мобільні телефони"])
    parent_id: int | None = Field(
        default=None,
        description="Батьківська категорія; `null` — категорія верхнього рівня",
        examples=[44],
    )
    level: int = Field(default=1, description="Глибина у дереві, 1..4", examples=[3])


class DictionaryMeta(BaseModel):
    """Спільна частина всіх конвертів: звідки й коли."""

    source: DictionarySource = Field(
        description="Джерело саме цієї відповіді", examples=[DictionarySource.CACHE]
    )
    fetched_at: datetime | None = Field(
        default=None,
        description="Коли дані востаннє приїхали з OLX. `null` — походження невідоме.",
        examples=["2026-08-13T18:30:00Z"],
    )


class RegionList(DictionaryMeta):
    """Відповідь `GET /dictionaries/regions`."""

    items: list[RegionRead] = Field(description="Області, за абеткою")


class CityList(DictionaryMeta):
    """Відповідь `GET /dictionaries/regions/{region_id}/cities`."""

    items: list[CityRead] = Field(description="Міста області, за абеткою")


class DistrictList(DictionaryMeta):
    """Відповідь `GET /dictionaries/cities/{city_id}/districts`."""

    items: list[DistrictRead] = Field(
        description="Райони міста, за абеткою. Порожній список — районів немає."
    )


class CategoryList(DictionaryMeta):
    """Відповідь `GET /dictionaries/categories`."""

    items: list[CategoryRead] = Field(description="Плоский список вузлів дерева категорій")


class CategoryFilterList(DictionaryMeta):
    """Відповідь `GET /dictionaries/categories/{category_id}/filters`."""

    category_id: int = Field(description="Категорія, про фільтри якої йдеться", examples=[1602])
    items: list[CategoryFilterRead] = Field(
        description=(
            "Фільтри категорії в порядку OLX. **Порожній список — нормальна "
            "відповідь**, а не 404: у частини категорій фільтрів немає взагалі."
        )
    )
