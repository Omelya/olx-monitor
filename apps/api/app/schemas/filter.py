"""Схеми фільтрів — включно з `FilterParams`, схемою пошукових параметрів OLX.

Про `FilterParams`. Поля названі **не з голови**: усі вони звірені з розвідкою
внутрішнього API OLX (`docs/olx-api/README.md`, §3.1 — там перелічені лише
параметри, перевірені особисто, зі зміною `visible_total_count`). Відповідність
наша ↔ OLX:

| Тут | Параметр OLX |
|---|---|
| `query` | `query` |
| `category_id` | `category_id` |
| `region_id` / `city_id` / `district_id` | так само |
| `distance` | `distance` |
| `price_from` / `price_to` | `filter_float_price:from` / `:to` |
| `currency` | `currency` |
| `state` | `filter_enum_state[N]` |
| `owner_type` | `owner_type` |
| `sort_by` | `sort_by` |

Ми зберігаємо **свої** імена, а не сирі OLX-параметри: сирі містять `:` і `[]`,
незручні і як ключі JSON, і як поля згенерованого TypeScript-клієнта.
Перекладає їх fetcher — саме він знає поточний діалект OLX.

⚠️ Головний ризик, задокументований у §3.2 розвідки: **OLX мовчки ігнорує
невідомі top-level параметри** (типу `sort_by` чи `owner_type`) — саме тому
вони тут повноцінні поля з `Literal`/`StrEnum`, а не довільні рядки.

Але **категорійні фільтри — виняток із цього правила** (§4.3.1 розвідки,
задача #462): разом із `category_id` OLX валідує їхні **імена** сам і строго —
одруківка в `filter_enum_*` / `filter_float_*` / `filter_bool_*` дає 400
`Dynamic filters not applicable for category N`, а не тиху деградацію. Тому
`_EXTRA_KEY_RE` тут перевіряє лише **форму** ключа (три префікси, суфікси
`:from`/`:to`, індекс `[N]`), а не звіряє його зі списком фільтрів категорії —
цю роботу вже робить сам OLX, і краще за нас: він знає, які фільтри належать
саме цій категорії, ми — ні. Дублювати цю перевірку означає підтримувати
другий, завжди відстаючий довідник (докладніше — `docs/olx-api/category-filters-design.md`, §3).

Тиха пастка §3.2 нікуди не зникла — вона переїхала на рівень **значень**:
невідоме значення enum дає 200 і порожню видачу. Валідація значень — за межами
цієї схеми: її робить `app/services/filter_values.py` при збереженні, звіряючи
`filter_enum_*` з довідником категорії.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Final

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.config import settings

logger = logging.getLogger(__name__)


class OwnerType(StrEnum):
    """`owner_type` — хто подав оголошення."""

    PRIVATE = "private"
    BUSINESS = "business"


class ItemState(StrEnum):
    """`filter_enum_state` — стан товару."""

    NEW = "new"
    USED = "used"


class SortBy(StrEnum):
    """`sort_by`. Перелічені лише три перевірені значення (розвідка, §3.1).

    ⚠️ `CREATED_AT_DESC` сортує **не** за датою створення, а за часом останнього
    підняття (§6.1), тому новизну однаково доводиться визначати на нашому боці.
    """

    CREATED_AT_DESC = "created_at:desc"
    PRICE_ASC = "filter_float_price:asc"
    PRICE_DESC = "filter_float_price:desc"


class Currency(StrEnum):
    """Валюта ціни. OLX параметр приймає, але впливу на вибірку не помічено (§3.1)."""

    UAH = "UAH"
    USD = "USD"
    EUR = "EUR"


#: Межа ціни у фільтрі. `float`, а не `Decimal`, — і це не порушує домовленість
#: «гроші рахуємо в Numeric» з `docs/schema.md`: та домовленість про **суми**
#: (колонка `listings.price`), а тут — межа пошуку. Її ніколи не додають і не
#: множать, вона лежить у JSONB, а в самому OLX цей параметр так і зветься —
#: `filter_float_price:from` (§3.1 розвідки).
#:
#: Практичний наслідок: Pydantic валідує `Decimal` як «число **або** рядок», і
#: схема запиту розійшлася б зі схемою відповіді — у OpenAPI з'явилися б
#: `FilterParams-Input` і `FilterParams-Output`, а в згенерованому клієнті —
#: два різні типи замість одного.
Price = Annotated[float, Field(ge=0, le=1e12)]

#: Дозволена форма додаткових ключів: категорійні фільтри OLX
#: (`return_filters=true` віддає їх перелік для конкретної категорії, §4.2).
#: Три префікси (`enum`/`float`/`bool` — усі три реально зустрічаються, §4.3.2),
#: суфікси діапазону `:from`/`:to` і індексована форма `[N]` (те, що генерує
#: наш власний `app/olx/params.py::_indexed`, §4.3.3 розвідки).
#:
#: Регулярка перевіряє лише **форму** ключа, не його існування для конкретної
#: категорії: `filter_float_total_are:from` (одруківка в самій назві OLX-фільтра)
#: вона пропустить — і це навмисно. «Чи належить цей фільтр категорії N» знає
#: тільки сам OLX, і саме він відповідає на це 400 (докладніше — нижче,
#: `_check_extra_keys`).
_EXTRA_KEY_RE: Final = re.compile(r"^filter_(enum|float|bool)_[a-z0-9_]+(:(from|to)|\[\d+\])?$")
_SCALAR_TYPES: Final = (str, int, float, bool)

#: OLX оголошує `filter_enum_price` поруч із `filter_float_price` під тим
#: самим лейблом «Цена», але фільтрує лише другий: `filter_float_price` дає
#: ~62 000 результатів на перевіреній категорії, `filter_enum_price` — 0
#: (§4.3.2 розвідки). Прокинутий наївно, він дає користувачу фільтр ціни, який
#: назавжди повертає порожню видачу — тому відхиляємо на нашому боці. Ловимо
#: всю родину ключів (`filter_enum_price`, `:from`, `:to`, `[N]`) — пустишка
#: лишається пустишкою в будь-якій формі.
_DEAD_ENUM_PRICE_RE: Final = re.compile(r"^filter_enum_price(:(from|to)|\[\d+\])?$")


class FilterParams(BaseModel):
    """Параметри пошуку OLX.

    Мінімум один зі звужувальних параметрів (`query`, `category_id`,
    `region_id`, `city_id`) обов'язковий: фільтр без жодного з них означає
    «уся видача OLX» — і користувачу це не потрібно, і для OLX це найдорожчий
    можливий запит.
    """

    model_config = ConfigDict(
        # Категорійні фільтри OLX залежать від категорії, і перелічити їх у
        # схемі неможливо — див. докстрінг модуля.
        extra="allow",
        json_schema_extra={
            "examples": [
                {
                    "query": "iphone 15",
                    "category_id": 85,
                    "region_id": 25,
                    "city_id": 268,
                    "distance": 30,
                    "price_from": 5000,
                    "price_to": 20000,
                    "currency": "UAH",
                    "state": ["used"],
                    "owner_type": "private",
                }
            ]
        },
    )

    query: str | None = Field(
        default=None,
        max_length=200,
        description="Повнотекстовий пошук",
        examples=["iphone 15"],
    )
    category_id: int | None = Field(
        default=None,
        gt=0,
        description="Категорія OLX. Єдиний параметр, який OLX валідує строго: неіснуючий id → 400.",
        examples=[85],
    )
    region_id: int | None = Field(
        default=None, gt=0, description="Область (`/geo-encoder/regions/`)", examples=[25]
    )
    city_id: int | None = Field(default=None, gt=0, description="Місто", examples=[268])
    district_id: int | None = Field(
        default=None,
        gt=0,
        description="Район міста; має сенс лише разом із `city_id`",
        examples=[17],
    )
    distance: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Радіус пошуку навколо міста, **кілометри**. Вимагає `city_id`: без нього "
            "OLX відповідає 400 `Distance without location not allowed` — `region_id` "
            "як якір не годиться. `0` та `null` рівнозначні («тільки моє місто»). "
            "Тільки ціле: дробове OLX відхиляє 400-кою."
        ),
        examples=[30],
    )
    price_from: Price | None = Field(
        default=None, description="Ціна від, у валюті оголошення", examples=[5000]
    )
    price_to: Price | None = Field(default=None, description="Ціна до", examples=[20000])
    currency: Currency | None = Field(
        default=None, description="Валюта ціни", examples=[Currency.UAH]
    )
    state: list[ItemState] | None = Field(
        default=None,
        description="Стан товару; порожній список = без обмеження",
        examples=[["used"]],
    )
    owner_type: OwnerType | None = Field(
        default=None, description="Тип продавця", examples=[OwnerType.PRIVATE]
    )
    sort_by: SortBy | None = Field(
        default=None,
        description="Сортування видачі OLX. Не впливає на визначення новизни.",
        examples=[SortBy.CREATED_AT_DESC],
    )

    @field_validator("query", mode="after")
    @classmethod
    def _strip_query(cls, value: str | None) -> str | None:
        stripped = value.strip() if value else None
        return stripped or None

    @model_validator(mode="after")
    def _check_extra_keys(self) -> FilterParams:
        """Форма додаткових ключів — не друкарська помилка і не пустишка.

        Ім'я категорійного фільтра (чи належить воно саме цій категорії) тут
        **не** перевіряється — це робить сам OLX, і строго (§4.3.1 розвідки).
        Тут відсіюється лише те, що OLX перевірити не може: структурно неверна
        форма ключа і завідомо мертвий `filter_enum_price` (нижче).
        """
        for key, value in (self.model_extra or {}).items():
            if _DEAD_ENUM_PRICE_RE.match(key):
                logger.warning(
                    "Відхилено %s: цей фільтр OLX оголошує, але не фільтрує ним "
                    "(завжди 0 результатів, §4.3.2 розвідки)",
                    key,
                )
                raise ValueError(
                    f"{key!r}: OLX оголошує цей фільтр, але не фільтрує ним "
                    "(завжди 0 результатів) — використовуйте filter_float_price:from/:to"
                )
            if not _EXTRA_KEY_RE.match(key):
                raise ValueError(
                    f"невідомий параметр {key!r}: додаткові ключі мають бути "
                    "категорійними фільтрами OLX (filter_enum_* / filter_float_* / filter_bool_*)"
                )
            items = value if isinstance(value, list) else [value]
            if not all(isinstance(item, _SCALAR_TYPES) for item in items):
                raise ValueError(
                    f"значення параметра {key!r} має бути скаляром або списком скалярів"
                )
        return self

    @model_validator(mode="after")
    def _check_price_range(self) -> FilterParams:
        if (
            self.price_from is not None
            and self.price_to is not None
            and self.price_from > self.price_to
        ):
            raise ValueError("price_from не може бути більшим за price_to")
        return self

    @model_validator(mode="after")
    def _check_district_needs_city(self) -> FilterParams:
        if self.district_id is not None and self.city_id is None:
            raise ValueError("district_id має сенс лише разом із city_id")
        return self

    @model_validator(mode="after")
    def _check_distance_needs_city(self) -> FilterParams:
        """Радіус без міста — гарантовані 400 від OLX, тож ловимо їх у себе.

        Це один із дуже небагатьох top-level параметрів, які OLX валідує строго
        (§3.6.3 розвідки): `distance` без локації — 400 `Distance without
        location not allowed`, і **`region_id` як якір не годиться** — потрібен
        саме `city_id`. Витрачати на це запит у чужий продакшн немає сенсу:
        відповідь відома наперед.

        `distance=0` пропускаємо без міста навмисно: нуль — це «без радіуса»
        (§3.6.2: `vtc` при `0` дорівнює `vtc` без параметра), і `app/olx/params.py`
        його в запит не кладе взагалі. Відхиляти те, що ніколи не поїде в OLX,
        означало б вигадувати помилку на порожньому місці.

        ⚠️ `distance` **разом із `district_id` не відхиляється**, хоча радіус тоді
        відлічується від району, а не від міста (§3.6.4: 14927 проти 15373 на тих
        самих 30 км). Такий фільтр працює — він просто міряє від іншої точки, —
        а 422 на нього порушив би наскрізне правило «збережені `params` не
        чіпаємо»: чужий фільтр, створений через API, перестав би читатись.
        Розводить їх **форма** (`apps/web/src/components/filters/location-fields.tsx`),
        де людині є кому пояснити різницю.
        """
        if self.distance and self.city_id is None:
            raise ValueError(
                "distance (радіус) має сенс лише разом із city_id: "
                "OLX відхиляє радіус без міста, і область як якір не годиться"
            )
        return self

    @model_validator(mode="after")
    def _check_not_empty(self) -> FilterParams:
        narrowing = (self.query, self.category_id, self.region_id, self.city_id)
        if all(value is None for value in narrowing):
            raise ValueError(
                "потрібен хоча б один зі звужувальних параметрів: "
                "query, category_id, region_id або city_id"
            )
        return self


def _validate_name(value: str) -> str:
    """Ім'я без пробілів по краях і не порожнє після обрізання."""
    name = value.strip()
    if not name:
        raise ValueError("ім'я фільтра не може бути порожнім")
    return name


#: Скільки виключних слів дозволено на один фільтр. Число з голови лише
#: наполовину: п'ятдесят мінус-слів — це вже не «прибрати сміття», а другий
#: пошук навиворіт, і такий фільтр дешевше переписати, ніж доповнювати. Межа
#: потрібна не заради OLX (туди ці слова не їдуть узагалі), а заради самого
#: відсіву: він лінійний за кількістю слів і крутиться на кожному оголошенні.
MAX_EXCLUDE_WORDS: Final = 50
#: Довжина одного виключного слова чи фрази. Півсотні символів вистачає навіть
#: на «в зв'язку з переїздом продам» — усе довше майже напевно одруківка.
MAX_EXCLUDE_WORD_LENGTH: Final = 50

#: Хоч одна буква або цифра. Слово з самих розділових знаків нормалізація
#: (`app/services/exclusions.py`) з'їдає до порожнечі, тобто воно не збігається
#: ні з чим і ніколи не збіжиться — мовчки зберігати таке означає показувати
#: людині фільтр, який не працює.
_EXCLUDE_WORD_RE: Final = re.compile(r"\w", re.UNICODE)


def _validate_exclude_words(value: list[str]) -> list[str]:
    """Обрізати, звести регістр, прибрати порожні й повтори, перевірити межі.

    Нижній регістр — не косметика: збіг однаково регістронезалежний
    (`app/services/exclusions.py`), тож «Ігри» і «ігри» — це одне слово, і
    зберігати їх обома рядками означало б показати людині у формі два записи,
    які роблять одне й те саме.

    Порожні рядки просто зникають, а не дають 422: форма надсилає список
    рядками, і зайвий перенос у кінці — не помилка користувача.
    """
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in value:
        # Пробіли не лише по краях: «на  запчастини» і «на запчастини» —
        # одна й та сама фраза, і після нормалізації вони збігаються.
        word = " ".join(raw.split()).lower()
        if not word:
            continue
        if len(word) > MAX_EXCLUDE_WORD_LENGTH:
            raise ValueError(
                f"виключне слово {word[:20]!r}… задовге — "
                f"максимум {MAX_EXCLUDE_WORD_LENGTH} символів"
            )
        if not _EXCLUDE_WORD_RE.search(word):
            raise ValueError(
                f"виключне слово {raw!r} не містить жодної літери чи цифри — "
                "воно ніколи ні з чим не збіжиться"
            )
        if word in seen:
            continue
        seen.add(word)
        cleaned.append(word)
    return cleaned


#: Стеля власного порога в гривнях — рівно те, що вміщає `numeric(14,2)`.
#: Межа структурна, а не продуктова: усе, що більше, база все одно не візьме.
MAX_PRICE_DROP_MIN_AMOUNT: Final = Decimal("999999999999.99")

#: Спільний хвіст опису обох порогів. Правило «спрацьовує будь-який» — не
#: деталь реалізації, а те, без чого налаштування читається навпаки: людина,
#: яка поставила «від 10 %», інакше очікувала б, що 500 ₴ з 33 500 їй більше не
#: прийдуть, — а вони прийдуть, бо другий поріг ніхто не піднімав.
_THRESHOLD_NOTE: Final = (
    "\n\nПорогів два, і спрацьовує **будь-який**: щоб отримувати тільки великі "
    "знижки, підняти треба **обидва**.\n\n"
    "`null` — «як у всіх»: діє дефолт сервісу, і фільтр поводиться рівно так, як "
    "поводився до появи цього поля. Це не те саме, що нуль: нуль тут заборонений "
    "(**422**), бо поріг 0 пропускав би будь-яку зміну разом із похибкою округлення."
)

PriceDropMinPercent = Annotated[
    Decimal,
    Field(
        gt=0,
        le=100,
        max_digits=5,
        decimal_places=2,
        description=(
            "Власний поріг зниження ціни у **відсотках**: «мене цікавлять падіння від "
            "10 %». Рахується від ціни, про яку цей фільтр уже сповіщав, а не від "
            "попереднього зліпка (`app/services/price_drop.py`)." + _THRESHOLD_NOTE
        ),
        examples=["10.00"],
    ),
]

PriceDropMinAmount = Annotated[
    Decimal,
    Field(
        gt=0,
        le=MAX_PRICE_DROP_MIN_AMOUNT,
        max_digits=14,
        decimal_places=2,
        description=(
            "Власний поріг зниження ціни в **грошах** — у валюті оголошення. Курсів "
            "у сервісі немає, тож для $ і € той самий поріг виходить суворішим, тобто "
            "помилка в бік мовчання." + _THRESHOLD_NOTE
        ),
        examples=["1000.00"],
    ),
]


#: Стеля власного порога віку — десять років у добах. Межа продуктова, а не
#: структурна: усе, що старше десяти років, ніяка стрічка вже не віддає, а
#: число без стелі відкривало б шлях до `timedelta` з переповненням.
MAX_LISTING_MAX_AGE_DAYS: Final = 3650

ListingMaxAgeDays = Annotated[
    int,
    Field(
        gt=0,
        le=MAX_LISTING_MAX_AGE_DAYS,
        description=(
            "Скільки діб від **створення** оголошення воно ще варте сповіщення. "
            "Стандартні кілька діб правильні для товарів і затісні для нерухомості "
            "чи авто, де оголошення місячної давнини цілком може бути новиною для "
            "щойно заведеного фільтра.\n\n"
            "⚠️ Це поріг **віку**, а не новизни. Новизна пофільтрова: усе, про що цей "
            "фільтр уже писав, вдруге не прийде, хоч який тут поріг. Відсічка існує "
            "проти **піднять** — OLX сортує «найновіше» за часом підняття, тож у "
            "голові видачі трапляються старі оголошення, які продавець щойно підняв.\n\n"
            "`null` — «як у всіх»: діє дефолт сервісу, і фільтр поводиться рівно так, "
            "як поводився до появи цього поля. Нуль заборонений (**422**) і не означає "
            "«вимкнути»: він зробив би несвіжим геть усе, включно зі щойно створеним. "
            f"Щоб зняти відсічку по суті, поставте велике число — стеля "
            f"{MAX_LISTING_MAX_AGE_DAYS} діб (десять років).\n\n"
            "⚠️ Оголошення **без дати створення** мовчить за будь-якого порога: вік "
            "невідомий, і помиляємось ми в бік мовчання."
        ),
        examples=[400],
    ),
]

ExcludeWords = Annotated[
    list[str],
    Field(
        default_factory=list,
        # Межа тут, а не у валідаторі: так вона їде в OpenAPI (`maxItems`), а
        # звідти — у згенерований клієнт і в підказку форми.
        max_length=MAX_EXCLUDE_WORDS,
        description=(
            "Мінус-слова: оголошення, у **назві або описі** якого зустрілося будь-яке з "
            "них, цей фільтр не побачить.\n\n"
            "⚠️ Це **наш** фільтр, а не параметр OLX — у їхньому API мінус-слів немає, "
            "тому відсів іде вже по отриманій видачі. Саме тому поле лежить поруч із "
            "`params`, а не всередині них.\n\n"
            "Збіг — **за цілим словом** і без урахування регістру: «ігри» не зачепить "
            "«тигри», але «Настільні ІГРИ» відсіє. Словоформи не розкриваються: щоб "
            "прибрати й «ігор», впишіть її окремо. Пробіл усередині — це фраза: "
            "«на запчастини» спрацює лише там, де ці два слова стоять поруч.\n\n"
            f"Зберігається в нижньому регістрі, без повторів; максимум "
            f"{MAX_EXCLUDE_WORDS} слів по {MAX_EXCLUDE_WORD_LENGTH} символів."
        ),
        examples=[["на запчастини", "не робочий", "розбитий"]],
    ),
]


FilterName = Annotated[
    str,
    Field(
        min_length=1,
        max_length=200,
        description="Людська назва фільтра",
        examples=["iPhone 15 у Києві до 20 000"],
    ),
]

#: Періодичність перевірки фільтра.
#:
#: ⚠️ **`ge=` тут — стеля платної полиці, а не поріг користувача.** Аргументи
#: `Field` обчислюються один раз, на імпорті модуля, і про те, чий запит
#: валідується, не знають нічого — потарифним `ge=` бути не може в принципі.
#: Тому тут лишився грубий захист «частіше за глобальний мінімум не приймаємо
#: ні в кого», а поріг **своєї** полиці підтягує вгору сервіс
#: (`FilterService._ensure_interval_allowed`, `app/services/filters.py`), де
#: власник запиту вже відомий. Відповідь при цьому та сама — `422` з
#: прив'язкою до цього ж поля, тож клієнту розрізняти два джерела не треба.
#:
#: Опис навмисно не називає одне число: OpenAPI-схема одна на всіх, і «мінімум
#: 180» був би неправдою для безкоштовної полиці.
CheckInterval = Annotated[
    int,
    Field(
        ge=settings.min_check_interval_seconds,
        le=settings.max_check_interval_seconds,
        description=(
            "Періодичність перевірки, секунди. Нижня межа залежить від тарифу "
            "(`plan` у `GET /me`) — в OLX ходимо консервативно."
        ),
        examples=[300],
    ),
]


class FilterCreate(BaseModel):
    """Тіло `POST /filters`."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "name": "iPhone 15 у Києві до 20 000",
                    "params": {
                        "query": "iphone 15",
                        "category_id": 85,
                        "city_id": 268,
                        "price_to": 20000,
                        "currency": "UAH",
                    },
                    "exclude_words": ["на запчастини", "не робочий"],
                    "price_drop_min_percent": "10.00",
                    "listing_max_age_days": 400,
                    "check_interval_seconds": 300,
                    "is_active": True,
                }
            ]
        },
    )

    name: FilterName
    params: FilterParams
    exclude_words: ExcludeWords
    price_drop_min_percent: PriceDropMinPercent | None = None
    price_drop_min_amount: PriceDropMinAmount | None = None
    listing_max_age_days: ListingMaxAgeDays | None = None
    check_interval_seconds: CheckInterval = 300
    is_active: bool = Field(default=True, description="Створити одразу увімкненим", examples=[True])

    _normalize_name = field_validator("name", mode="after")(_validate_name)
    _normalize_exclude_words = field_validator("exclude_words", mode="after")(
        _validate_exclude_words
    )


class FilterUpdate(BaseModel):
    """Тіло `PUT /filters/{filter_id}` — повна заміна редагованих полів.

    Це саме PUT, а не PATCH: `name` і `params` обов'язкові, а не передані
    `check_interval_seconds`/`is_active` **повертаються до значень за
    замовчуванням** (300 с і `true`). Щоб просто увімкнути або вимкнути фільтр,
    існує `PATCH /filters/{filter_id}/active` — він не потребує знання решти полів.

    ⚠️ `exclude_words` живе за тим самим правилом: не передане поле означає
    **порожній список**, тобто «виключних слів більше немає». Це не окремішня
    примха, а та сама семантика PUT, і форма на вебі завжди шле повний список.

    Так само й пороги зниження ціни та порог віку оголошення: не передане поле
    означає `null`, тобто «дефолт сервісу». Тут семантика PUT нічого не псує —
    навпаки, збігається з формою, де порожнє поле й означає «як у всіх».
    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "name": "iPhone 15 Pro у Києві",
                    "params": {"query": "iphone 15 pro", "category_id": 85, "city_id": 268},
                    "exclude_words": ["на запчастини"],
                    "price_drop_min_percent": "10.00",
                    "listing_max_age_days": 400,
                    "check_interval_seconds": 600,
                    "is_active": True,
                }
            ]
        },
    )

    name: FilterName
    params: FilterParams
    exclude_words: ExcludeWords
    price_drop_min_percent: PriceDropMinPercent | None = None
    price_drop_min_amount: PriceDropMinAmount | None = None
    listing_max_age_days: ListingMaxAgeDays | None = None
    check_interval_seconds: CheckInterval = 300
    is_active: bool = Field(default=True, description="Стан після оновлення", examples=[True])

    _normalize_name = field_validator("name", mode="after")(_validate_name)
    _normalize_exclude_words = field_validator("exclude_words", mode="after")(
        _validate_exclude_words
    )


class FilterActiveUpdate(BaseModel):
    """Тіло `PATCH /filters/{filter_id}/active`."""

    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"examples": [{"is_active": False}]}
    )

    is_active: bool = Field(
        description="Увімкнути (`true`) чи вимкнути (`false`)", examples=[False]
    )


class FilterWarningReason(StrEnum):
    """Чому фільтр «застарів» — машиночитно, щоб UI не парсив текст.

    Той самий підхід, що й у `DeliveryFailure`: це **не помилка сервісу**, а
    стан, який треба пояснити людині. Червоним його показувати не можна —
    фільтр робочий, просто OLX під ним змінився.
    """

    #: Значення `filter_enum_*` зникло з довідника категорії. Фільтр
    #: працюватиме, але, найімовірніше, нічого не знайде: OLX на невідоме
    #: значення відповідає 200 і порожньою видачею (§4.3.1).
    VALUE_GONE = "value_gone"


class FilterWarning(BaseModel):
    """Попередження про конкретний параметр — **обчислюване, не збережене**.

    У БД його немає навмисно: це не властивість фільтра, а результат звірки з
    поточним станом OLX, і завтра він може зникнути сам собою — рівно тоді,
    коли OLX поверне значення назад.
    """

    param: str = Field(
        description="Ключ у `params`, як його задав користувач",
        examples=["filter_enum_heating[0]"],
    )
    value: str = Field(description="Значення, яке більше не існує", examples=["solid_fuel"])
    value_label: str | None = Field(
        default=None,
        description=(
            "Українська назва зниклого значення — те, що людина колись обрала у формі. "
            "Береться зі словника перекладу (`app/olx/labels.py`), а **не** з довідника "
            "категорії: у довіднику цього значення вже немає, тому фронтенд знайти його "
            "там не може. `null` — перекладу немає, і тоді лишається сире `value`: гірше "
            "за назву, але краще за порожнечу."
        ),
        examples=["Твердопаливне"],
    )
    param_label: str | None = Field(
        default=None,
        description="Українська назва самого фільтра — та сама, що в довіднику.",
        examples=["Опалення"],
    )
    reason: FilterWarningReason = Field(
        description="Машиночитна причина — на неї можна робити switch",
        examples=[FilterWarningReason.VALUE_GONE],
    )
    message: str = Field(
        description="Пояснення для людини (українською)",
        examples=["Значення «solid_fuel» більше немає в довіднику OLX для фільтра «Опалення»."],
    )


class FilterRead(BaseModel):
    """Фільтр так, як його бачить власник."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ідентифікатор фільтра", examples=[7])
    name: str = Field(description="Назва", examples=["iPhone 15 у Києві до 20 000"])
    is_active: bool = Field(description="Чи перевіряє його воркер", examples=[True])
    params: FilterParams = Field(description="Параметри пошуку OLX")
    #: Не `ExcludeWords`: у відповіді поле є **завжди**, і `default_factory` зробив
    #: би його необов'язковим в OpenAPI, а отже — `string[] | undefined` у клієнті.
    exclude_words: list[str] = Field(
        description=(
            "Мінус-слова фільтра — у нижньому регістрі й без повторів, як їх зберегла "
            "валідація. Відсів за ними робить воркер уже по отриманій видачі OLX, тому "
            "в `params` (тобто в запиті до OLX) їх немає й бути не може."
        ),
        examples=[["на запчастини", "не робочий"]],
    )
    #: Не `PriceDropMinPercent | None` (і не `ListingMaxAgeDays | None` нижче):
    #: у відповіді поля є **завжди**, а дефолт зробив би їх необов'язковими в
    #: OpenAPI — тобто зайвим `| undefined` у клієнті. Той самий випадок, що з
    #: `exclude_words` вище.
    price_drop_min_percent: Decimal | None = Field(
        description=(
            "Власний поріг зниження у відсотках. `null` — діє дефолт сервісу (той "
            "самий, що й до появи цього поля)."
        ),
        examples=["10.00"],
    )
    price_drop_min_amount: Decimal | None = Field(
        description=(
            "Власний поріг зниження в грошах, у валюті оголошення. `null` — діє "
            "дефолт сервісу. Спрацьовує **будь-який** із двох порогів."
        ),
        examples=["1000.00"],
    )
    listing_max_age_days: int | None = Field(
        description=(
            "Власний поріг віку оголошення в добах. `null` — діє дефолт сервісу (той "
            "самий, що й до появи цього поля). Це відсічка проти піднять, а не "
            "визначення новизни: бачене цим фільтром вдруге не прийде за будь-якого "
            "порога."
        ),
        examples=[400],
    )
    check_interval_seconds: int = Field(
        description="Періодичність перевірки, секунди", examples=[300]
    )
    last_checked_at: datetime | None = Field(
        default=None,
        description="Коли воркер востаннє ходив в OLX. `null` — жодного разу.",
        examples=["2026-08-13T18:30:00Z"],
    )
    last_seen_listing_at: datetime | None = Field(
        default=None,
        description="`published_at` найсвіжішого баченого оголошення",
        examples=["2026-08-13T18:29:12Z"],
    )
    created_at: datetime = Field(description="Створено (UTC)")
    updated_at: datetime = Field(description="Востаннє змінено (UTC)")
    warnings: list[FilterWarning] = Field(
        default_factory=list,
        description=(
            "Що в цьому фільтрі розійшлося з поточним станом OLX. **Обчислюється при "
            "читанні, у БД не зберігається.** Порожній список — і «все гаразд», і "
            "«довідник був недоступний, звірити не було з чим»: показувати «ми не "
            "перевірили» — це тривога без дії.\n\n"
            "Непорожній список **не означає зламаний фільтр**: воркер продовжує його "
            "перевіряти, а `params` лишаються недоторканими. Автоматично «полагодити» "
            "чужий фільтр, викинувши значення, означало б тихо його розширити — людина "
            "підписалася на дизельні BMW, а отримала б усі."
        ),
    )


def dump_params(params: FilterParams) -> dict[str, Any]:
    """`FilterParams` → чистий JSON-словник для колонки `filters.params`.

    `mode="json"` тут обов'язковий: інакше в JSONB поїдуть StrEnum-об'єкти,
    яких `json.dumps` не вміє. `exclude_none` — щоб не засмічувати рядок
    двома десятками `null` (у відповіді API вони, навпаки, є: так клієнт
    бачить повний перелік полів).
    """
    return params.model_dump(mode="json", exclude_none=True)
