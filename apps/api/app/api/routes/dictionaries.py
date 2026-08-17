"""`/dictionaries/*` — довідники OLX для форми фільтра.

Навіщо це взагалі на нашому боці, якщо дані публічні. Браузер до OLX не
достукається: заважає і CORS, і WAF CloudFront — він ріже TLS-фінгерпринт, а
надіслати запит інакше браузер не вміє (`docs/olx-api/README.md`, §2.1). Тобто
проксі через бекенд — не оптимізація, а єдиний спосіб.

**Чому за автентифікацією, якщо дані публічні.** Тому що інакше це відкритий
проксі до чужого сервісу: будь-хто зміг би ганяти трафік в OLX від імені наших
IP. Дані тут не секретні — обмежений саме канал.

Кешування, деградація й порядок сортування — у `app/services/dictionaries.py`;
маршрути займаються тільки HTTP.
"""

from __future__ import annotations

from fastapi import APIRouter, Path, status

from app.api.deps import CurrentUser, DictionaryServiceDep
from app.core.errors import error_responses
from app.schemas.dictionary import (
    CategoryFilterList,
    CategoryList,
    CityList,
    DistrictList,
    RegionList,
)

router = APIRouter(prefix="/dictionaries", tags=["dictionaries"])

RegionId = Path(description="Ідентифікатор області в OLX", ge=1, examples=[25])
CityId = Path(description="Ідентифікатор міста в OLX", ge=1, examples=[268])
CategoryId = Path(description="Ідентифікатор категорії в OLX", ge=1, examples=[1602])

#: Однаковий для всіх п'яти маршрутів, тому й винесений.
_SOURCE_NOTE = (
    "\n\nПоле `source` каже, звідки саме приїхала ця відповідь: `olx` (щойно з OLX), "
    "`cache` (свіжий кеш), `stale_cache` (кеш протух, але OLX не відповідає) або "
    "`snapshot` (закомічений у репозиторії файл). Три останні — це навмисна "
    "деградація: довідники змінюються раз на місяці, і зупиняти через них форму немає сенсу."
)

_UNAVAILABLE = error_responses(
    status.HTTP_401_UNAUTHORIZED,
    status.HTTP_422_UNPROCESSABLE_CONTENT,
    status.HTTP_503_SERVICE_UNAVAILABLE,
)


@router.get(
    "/regions",
    response_model=RegionList,
    summary="Області України",
    description="25 областей, за українською абеткою." + _SOURCE_NOTE,
    responses=error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_503_SERVICE_UNAVAILABLE),
)
async def list_regions(_user: CurrentUser, dictionaries: DictionaryServiceDep) -> RegionList:
    return await dictionaries.regions()


@router.get(
    "/regions/{region_id}/cities",
    response_model=CityList,
    summary="Міста області",
    description=(
        "Усі міста й села області — від 417 (Чернівецька) до 1917 (Львівська).\n\n"
        "⚠️ Це єдиний довідник **без** снімка-резерву: 29 798 записів — не той обсяг, "
        "який тримають у git. Якщо OLX недоступний і кеш порожній — 503, а форма "
        "пропонує ввести id вручну." + _SOURCE_NOTE
    ),
    responses=_UNAVAILABLE,
)
async def list_cities(
    _user: CurrentUser,
    dictionaries: DictionaryServiceDep,
    region_id: int = RegionId,
) -> CityList:
    return await dictionaries.cities(region_id)


@router.get(
    "/cities/{city_id}/districts",
    response_model=DistrictList,
    summary="Райони міста",
    description=(
        "Порожній список — нормальна відповідь: райони має лише 13 міст. "
        "Чи є сенс питати, підказує `has_districts` у довіднику міст." + _SOURCE_NOTE
    ),
    responses=_UNAVAILABLE,
)
async def list_districts(
    _user: CurrentUser,
    dictionaries: DictionaryServiceDep,
    city_id: int = CityId,
) -> DistrictList:
    return await dictionaries.districts(city_id)


@router.get(
    "/categories",
    response_model=CategoryList,
    summary="Дерево категорій OLX",
    description=(
        "Повне дерево (2202 вузли, 4 рівні) **плоским списком** з `parent_id` — "
        "зібрати ієрархію на клієнті це один прохід по масиву.\n\n"
        "Окремого JSON-ендпоінта категорій в OLX немає: дерево вишкрібається з HTML "
        "сторінки пошуку, і це єдине джерело **українських** назв — лейбли через API "
        "завжди приходять російською." + _SOURCE_NOTE
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_503_SERVICE_UNAVAILABLE),
)
async def list_categories(_user: CurrentUser, dictionaries: DictionaryServiceDep) -> CategoryList:
    return await dictionaries.categories()


@router.get(
    "/categories/{category_id}/filters",
    response_model=CategoryFilterList,
    summary="Фільтри категорії",
    description=(
        "Додаткові поля, які має саме ця категорія: загальна площа й опалення в "
        "нерухомості, рік випуску, пробіг і об'єм двигуна в авто.\n\n"
        "`kind` каже, який контрол малювати й **як передавати значення**: `range` — "
        "`name:from=`/`name:to=`, `select`/`multiselect` — `name[0]=`, `bool` — `name=1` "
        "(⚠️ знятий чекбокс має прибирати ключ, бо `=0` — це явне «ні»), `text` — пошук "
        "за підрядком. Це **наш** тип, а не сирий `type` від OLX: сирий не описує спосіб "
        "передачі однозначно.\n\n"
        "`multiple` каже, чи можна вибрати **кілька** значень. Це окрема ознака, і з "
        "`kind` вона не виводиться: OLX типізує `filter_enum_state` як `select`, але "
        "масив із нього приймає — тож чекбокси тут доречні, попри «select». Кілька "
        "значень передаються **індексовано** (`name[0]=`, `name[1]=`) і об'єднуються "
        "через **АБО**; різні фільтри — через **І**. ⚠️ Повторений ключ "
        "(`name=a&name=b`) масивом не є ніде: OLX мовчки лишає останнє значення.\n\n"
        "⚠️ **Ціна.** OLX оголошує її двічі (`filter_enum_price` і `filter_float_price`) "
        "з однаковим лейблом. Непрацездатний `filter_enum_price` відкинуто, а той, що "
        "лишився, позначено `form_provided: true` — це ті самі `price_from`/`price_to`, "
        "які у формі вже є окремими полями. **Поля з `form_provided: true` малювати з "
        "цього списку не треба**, інакше ціна з'явиться у формі двічі.\n\n"
        "⚠️ **`label` і лейбли значень приходять російською** («Состояние», «Б/у», "
        "«Новое») — і це не помилка, а властивість OLX: керувати мовою відповіді "
        "неможливо, перевірено 13 способами (§2.3, §4.3.5). Тому вони віддаються **як "
        "є**, без машинного перекладу. Поруч лежить `label_uk` — наш переклад зі "
        "словника; `null` означає, що для цього рядка перекладу ще немає. "
        "**Показувати треба `label_uk ?? label`**: так дірка в словнику коштує одного "
        "російського рядка, а не порожнього поля.\n\n"
        "**Порожній список — нормальна відповідь, а не 404**: у частини категорій "
        "(«Оренда та прокат», «Обмін») фільтрів немає взагалі. 404 приходить лише на "
        "категорію, якої в OLX не існує.\n\n"
        "⚠️ Питати треба **кожну категорію окремо**. Набір фільтрів накопичується вниз "
        "по дереву, але значення в сестринських категоріях різні (у BMW 32 моделі, у "
        "Ford — 68), тож опис батька для дитини не годиться.\n\n"
        "⚠️ Снімок-резерв тут є лише для 15 популярних категорій — повний коштував би "
        "2202 запити в OLX і ~12 МБ у репозиторії. Для решти при недоступному OLX і "
        "порожньому кеші відповідь буде 503." + _SOURCE_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_503_SERVICE_UNAVAILABLE,
    ),
)
async def list_category_filters(
    _user: CurrentUser,
    dictionaries: DictionaryServiceDep,
    category_id: int = CategoryId,
) -> CategoryFilterList:
    return await dictionaries.category_filters(category_id)
