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
from app.schemas.dictionary import CategoryList, CityList, DistrictList, RegionList

router = APIRouter(prefix="/dictionaries", tags=["dictionaries"])

RegionId = Path(description="Ідентифікатор області в OLX", ge=1, examples=[25])
CityId = Path(description="Ідентифікатор міста в OLX", ge=1, examples=[268])

#: Однаковий для всіх чотирьох маршрутів, тому й винесений.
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
