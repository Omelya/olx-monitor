"""`/filters/*` — CRUD фільтрів користувача та стрічка знайдених оголошень.

Кожен маршрут отримує власника з токена (`CurrentUser`) і передає його id у
сервіс. Ідентифікатор із URL сам по собі нічого не відкриває: якщо фільтр
належить іншому користувачу, відповідь — 404, така сама, як для неіснуючого.

**Звірка значень із довідником OLX** живе тут, а не в `FilterService`, і це
навмисно: сервіс працює з БД і нічого не знає ні про Redis, ні про OLX, а
воркер, який теж ним користується, у чужий довідник ходити не повинен. Правила
звірки — в `app/services/filter_values.py`; коротко:

* при **збереженні** невідоме значення enum → 422 з переліком допустимих;
* при **читанні** воно ж → `warnings`, а не помилка: фільтр уже чийсь, і
  користувач його не міняв — змінився OLX;
* довідник **недоступний** → перевірка мовчки пропускається, бо падіння чужого
  API не має ламати наш CRUD.

**`GET /{id}/listings` — стрічка знайденого — теж тут**, хоч віддає вона
оголошення, а не фільтр: це під-ресурс конкретного фільтра, і власника йому
перевіряють тим самим `get_owned`, що й решті маршрутів. Пагінація в ній
курсорна, а не `limit`/`offset`, як в історії сповіщень — чому саме так,
розписано в `app/services/filter_listings.py`.
"""

from __future__ import annotations

from fastapi import APIRouter, Path, Query, Response, status

from app.api.deps import (
    CurrentUser,
    FilterListingServiceDep,
    FilterServiceDep,
    FilterValueValidatorDep,
    VerifiedUser,
)
from app.core.config import settings
from app.core.errors import error_responses
from app.models import Filter
from app.schemas.filter import (
    FilterActiveUpdate,
    FilterCreate,
    FilterParams,
    FilterRead,
    FilterUpdate,
)
from app.schemas.filter_listing import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, FilterListingPage
from app.services.filter_values import FilterValueValidator
from app.services.plans import FREE_MAX_ACTIVE_FILTERS, FREE_MIN_CHECK_INTERVAL_SECONDS

router = APIRouter(prefix="/filters", tags=["filters"])

FilterId = Path(description="Ідентифікатор фільтра", ge=1, examples=[7])

#: Повторюється в описі кожного маршруту, що звертається до конкретного фільтра.
_OWNERSHIP_NOTE = (
    "\n\nФільтр іншого користувача дає **404**, а не 403 — щоб не можна було "
    "перебором id дізнатися, що такий об'єкт існує."
)

#: Гейт підтвердженої пошти — тільки на створенні. Решта маршрутів фільтра
#: (читання, редагування, вимикання, видалення) працює й без підтвердження:
#: людина має могти прибрати за собою.
_VERIFIED_NOTE = (
    "\n\n⚠️ Потрібна **підтверджена пошта акаунта**: інакше `403` з кодом "
    "`email_not_verified`. Лист замовляється в `POST /me/email/verification`. "
    "Це єдиний маршрут фільтрів із такою вимогою — редагувати, вимикати й "
    "видаляти наявні фільтри можна й без підтвердження."
)

#: Обмеження фільтрів **потарифні**, а цей опис — статичний: OpenAPI-схема
#: одна на всіх і не знає, хто її читає. Тому тут перелічені обидві полиці, а
#: не одне число: опис, у якому стояло б «10», просто брехав би кожному, хто
#: сидить на `free`.
#:
#: Правду про **свою** полицю людина дізнається там, де відповідь персональна:
#: у `GET /me` (поля `plan`, `max_active_filters`, `min_check_interval_seconds`)
#: і в тексті помилки — `active_filter_limit_reached` та `validation_error` по
#: полю `check_interval_seconds` називають число саме цієї людини.
_PLAN_LIMITS_NOTE = (
    "Обмеження залежать від тарифу (`plan` у `GET /me`):\n\n"
    f"* `free` — до **{FREE_MAX_ACTIVE_FILTERS}** одночасно активних фільтрів, перевірка не "
    f"частіше ніж раз на **{FREE_MIN_CHECK_INTERVAL_SECONDS}** с;\n"
    f"* `paid` — до **{settings.max_active_filters_per_user}** активних, не частіше ніж раз на "
    f"**{settings.min_check_interval_seconds}** с.\n\n"
    "Числа свого тарифу віддає `GET /me`; перевищення дає `409 "
    "active_filter_limit_reached` (кількість) або `422 validation_error` по полю "
    "`check_interval_seconds` (періодичність) — з числом саме цього тарифу."
)

#: Теж повторюється — у всіх маршрутів, що віддають `FilterRead`.
_WARNINGS_NOTE = (
    "\n\nПоле `warnings` обчислюється при читанні й у БД не зберігається: воно каже, що "
    "в цьому фільтрі розійшлося з поточним станом OLX (наприклад, значення enum, яке OLX "
    "прибрав). Це **не помилка** — фільтр працює, `params` недоторкані, а воркер продовжує "
    "його перевіряти. Порожній список означає і «все гаразд», і «довідник був недоступний»."
)


async def _with_warnings(instance: Filter, validator: FilterValueValidator) -> FilterRead:
    """`Filter` → `FilterRead` зі звіркою значень проти довідника категорії."""
    read = FilterRead.model_validate(instance)
    read.warnings = await validator.warnings_for(read.params)
    return read


@router.get(
    "",
    response_model=list[FilterRead],
    summary="Список своїх фільтрів",
    description=(
        "Тільки фільтри власника токена, найновіші згори. "
        "Пагінації немає навмисно: кількість активних обмежена тарифом — на найширшому "
        f"це **{settings.max_active_filters_per_user}**, — і повний список це один невеликий "
        "запит. Вимкнених фільтрів у ліміт не входить, але їх у людини теж одиниці."
        + _WARNINGS_NOTE
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED),
)
async def list_filters(
    user: CurrentUser, filters: FilterServiceDep, validator: FilterValueValidatorDep
) -> list[FilterRead]:
    items = await filters.list_for_user(user.id)
    # Послідовно, а не `gather`: довідники різних категорій усе одно різні
    # ключі Redis, а майже всі фільтри користувача дивляться в ту саму
    # категорію — тобто після першого разу це влучання в кеш процесу Redis.
    return [await _with_warnings(item, validator) for item in items]


@router.post(
    "",
    response_model=FilterRead,
    status_code=status.HTTP_201_CREATED,
    summary="Створити фільтр",
    description=(
        "Створює фільтр для власника токена.\n\n"
        + _PLAN_LIMITS_NOTE
        + "\n\nСтворення вимкненого фільтра (`is_active: false`) у ліміт "
        "**кількості** не впирається; поріг періодичності перевіряється й для нього.\n\n"
        "⚠️ Значення категорійних фільтрів (`filter_enum_*`) звіряються з довідником "
        "категорії: невідоме значення дає **422** з переліком допустимих. Причина — OLX "
        "на невідоме значення відповідає `200` і **порожньою видачею**, тобто без цієї "
        "перевірки фільтр виглядав би робочим і мовчки не знаходив би нічого. Якщо "
        "довідник саме зараз недоступний, перевірка пропускається — падіння OLX не має "
        "блокувати створення фільтра." + _WARNINGS_NOTE + _VERIFIED_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def create_filter(
    payload: FilterCreate,
    user: VerifiedUser,
    filters: FilterServiceDep,
    validator: FilterValueValidatorDep,
) -> FilterRead:
    # Перед записом, а не після: фільтр із завідомо порожньою видачею не має
    # потрапити в БД навіть на мить.
    await validator.check_on_save(payload.params)
    instance = await filters.create(user.id, payload)
    return await _with_warnings(instance, validator)


@router.get(
    "/{filter_id}",
    response_model=FilterRead,
    summary="Один фільтр",
    description="Повертає фільтр за id." + _OWNERSHIP_NOTE + _WARNINGS_NOTE,
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def read_filter(
    user: CurrentUser,
    filters: FilterServiceDep,
    validator: FilterValueValidatorDep,
    filter_id: int = FilterId,
) -> FilterRead:
    instance = await filters.get_owned(user.id, filter_id)
    return await _with_warnings(instance, validator)


@router.put(
    "/{filter_id}",
    response_model=FilterRead,
    summary="Оновити фільтр",
    description=(
        "Замінює редаговані поля цілком. `name` і `params` обов'язкові; не передані "
        "`check_interval_seconds` та `is_active` **повертаються до значень за "
        "замовчуванням** (300 с і `true`).\n\n"
        "Щоб просто увімкнути або вимкнути фільтр, є `PATCH /filters/{filter_id}/active` — "
        "він не потребує знання решти полів.\n\n" + _PLAN_LIMITS_NOTE + "\n\n"
        "⚠️ Значення `filter_enum_*` звіряються з довідником категорії так само, як при "
        "створенні: невідоме → **422**. Але звіряється лише те, що людина справді "
        "**обрала**: значення, яке вже лежить у збереженому фільтрі й у цьому запиті не "
        "змінилося, перевірку проходить. Інакше перейменування фільтра розбивалося б об "
        "значення, яке прибрав OLX, — про поле, якого користувач не чіпав, і без жодного "
        "шляху вперед. Прибрати таку умову можна лише свідомо: надіслати `params` без неї."
        + _OWNERSHIP_NOTE
        + _WARNINGS_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def update_filter(
    payload: FilterUpdate,
    user: CurrentUser,
    filters: FilterServiceDep,
    validator: FilterValueValidatorDep,
    filter_id: int = FilterId,
) -> FilterRead:
    # Збережені параметри потрібні ДО звірки: значення, яких людина не міняла,
    # у неї не перепитують. `get_owned` тут не зайвий похід у БД — `update`
    # однаково почне з нього, а сесія в межах запиту одна.
    stored = await filters.get_owned(user.id, filter_id)
    await validator.check_on_save(payload.params, FilterParams.model_validate(stored.params))
    instance = await filters.update(user.id, filter_id, payload)
    return await _with_warnings(instance, validator)


@router.patch(
    "/{filter_id}/active",
    response_model=FilterRead,
    summary="Увімкнути або вимкнути фільтр",
    description=(
        "Перемикає `is_active`, не чіпаючи решту полів. Окремий маршрут саме тому, що "
        "це найчастіша дія: інакше клієнту довелося б надсилати повний `PUT` з усіма "
        "параметрами пошуку заради одного булевого прапорця.\n\n"
        "Повторне вмикання вже увімкненого фільтра нічого не змінює й у ліміт не "
        "впирається.\n\n"
        "Значення тут **не звіряються**: користувач не міняв `params`, і забороняти "
        "вмикати фільтр через те, що OLX прибрав значення, означало б відбирати "
        "працездатну підписку за чужу зміну. Розходження видно в `warnings`."
        + _OWNERSHIP_NOTE
        + _WARNINGS_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def set_filter_active(
    payload: FilterActiveUpdate,
    user: CurrentUser,
    filters: FilterServiceDep,
    validator: FilterValueValidatorDep,
    filter_id: int = FilterId,
) -> FilterRead:
    instance = await filters.set_active(user.id, filter_id, payload.is_active)
    return await _with_warnings(instance, validator)


@router.delete(
    "/{filter_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Видалити фільтр",
    description=(
        "Видаляє фільтр назавжди. Разом з ним зникають його збіги "
        "(`filter_matches`) і сповіщення (`notifications`) — це FK `ON DELETE CASCADE`. "
        "Самі оголошення (`listings`) спільні для всіх користувачів і не видаляються."
        + _OWNERSHIP_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def delete_filter(
    user: CurrentUser,
    filters: FilterServiceDep,
    filter_id: int = FilterId,
) -> Response:
    await filters.delete(user.id, filter_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


CursorQuery = Query(
    default=None,
    description=(
        "Курсор із `next_cursor` попередньої відповіді. Без нього віддається початок "
        "стрічки. Непрозорий рядок — розбирати його на клієнті не можна."
    ),
    examples=["MjAyNi0wOC0xM1QxODozMDowMCswMDowMHwxNDI"],
)
ListingsLimitQuery = Query(
    default=DEFAULT_PAGE_SIZE,
    description="Скільки оголошень повернути",
    ge=1,
    le=MAX_PAGE_SIZE,
)


@router.get(
    "/{filter_id}/listings",
    response_model=FilterListingPage,
    summary="Оголошення, знайдені фільтром",
    description=(
        "Усе, що цей фільтр колись знайшов, — найсвіжіші знахідки згори, порціями під "
        "нескінченне підвантаження.\n\n"
        "⚠️ **Пагінація тут курсорна, а не `limit`/`offset`, як у `/notifications`** — і це "
        "навмисна відмінність. Стрічка поповнюється **згори**: поки людина гортає, воркер "
        "дописує нові збіги. `offset` рахує номер рядка від початку вибірки, тож кожна "
        "вставка згори зсуває вікно — рядки дублюються або пропадають. Курсор описує "
        "**місце** в порядку `(matched_at, id)`, і вставки згори на нього не впливають.\n\n"
        "Як гортати: перший запит — без `cursor`; далі передавати `next_cursor` з попередньої "
        "відповіді, доки він не стане `null` — це кінець стрічки. Сам курсор **непрозорий**: "
        "його формат внутрішній, розбирати чи складати його на клієнті не можна. Нечитаний "
        "курсор — **422** з кодом `invalid_cursor`.\n\n"
        "`total` тут немає: нескінченне підвантаження його не показує, а рахувати його "
        "довелося б окремим запитом на кожну порцію — і все одно застарілим до наступної.\n\n"
        "Порожній список — **нормальна відповідь**: щойно створений фільтр ще нічого не "
        "знайшов. 404 стосується лише самого фільтра." + _OWNERSHIP_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def list_filter_listings(
    user: CurrentUser,
    listings: FilterListingServiceDep,
    filter_id: int = FilterId,
    cursor: str | None = CursorQuery,
    limit: int = ListingsLimitQuery,
) -> FilterListingPage:
    return await listings.page(user.id, filter_id, cursor=cursor, limit=limit)
