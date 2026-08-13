"""`/filters/*` — CRUD фільтрів користувача.

Кожен маршрут отримує власника з токена (`CurrentUser`) і передає його id у
сервіс. Ідентифікатор із URL сам по собі нічого не відкриває: якщо фільтр
належить іншому користувачу, відповідь — 404, така сама, як для неіснуючого.
"""

from __future__ import annotations

from fastapi import APIRouter, Path, Response, status

from app.api.deps import CurrentUser, FilterServiceDep
from app.core.config import settings
from app.core.errors import error_responses
from app.schemas.filter import FilterActiveUpdate, FilterCreate, FilterRead, FilterUpdate

router = APIRouter(prefix="/filters", tags=["filters"])

FilterId = Path(description="Ідентифікатор фільтра", ge=1, examples=[7])

#: Повторюється в описі кожного маршруту, що звертається до конкретного фільтра.
_OWNERSHIP_NOTE = (
    "\n\nФільтр іншого користувача дає **404**, а не 403 — щоб не можна було "
    "перебором id дізнатися, що такий об'єкт існує."
)


@router.get(
    "",
    response_model=list[FilterRead],
    summary="Список своїх фільтрів",
    description=(
        "Тільки фільтри власника токена, найновіші згори. "
        "Пагінації немає навмисно: кількість активних обмежена "
        f"({settings.max_active_filters_per_user}), і повний список — це один невеликий запит."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED),
)
async def list_filters(user: CurrentUser, filters: FilterServiceDep) -> list[FilterRead]:
    items = await filters.list_for_user(user.id)
    return [FilterRead.model_validate(item) for item in items]


@router.post(
    "",
    response_model=FilterRead,
    status_code=status.HTTP_201_CREATED,
    summary="Створити фільтр",
    description=(
        "Створює фільтр для власника токена.\n\n"
        f"Обмеження: не більше **{settings.max_active_filters_per_user}** одночасно "
        f"активних фільтрів і не частіше ніж раз на **{settings.min_check_interval_seconds}** "
        "секунд — і щоб не зловживати, і щоб не навантажувати OLX.\n\n"
        "Створення вимкненого фільтра (`is_active: false`) у ліміт не впирається."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def create_filter(
    payload: FilterCreate, user: CurrentUser, filters: FilterServiceDep
) -> FilterRead:
    instance = await filters.create(user.id, payload)
    return FilterRead.model_validate(instance)


@router.get(
    "/{filter_id}",
    response_model=FilterRead,
    summary="Один фільтр",
    description="Повертає фільтр за id." + _OWNERSHIP_NOTE,
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def read_filter(
    user: CurrentUser,
    filters: FilterServiceDep,
    filter_id: int = FilterId,
) -> FilterRead:
    instance = await filters.get_owned(user.id, filter_id)
    return FilterRead.model_validate(instance)


@router.put(
    "/{filter_id}",
    response_model=FilterRead,
    summary="Оновити фільтр",
    description=(
        "Замінює редаговані поля цілком. `name` і `params` обов'язкові; не передані "
        "`check_interval_seconds` та `is_active` **повертаються до значень за "
        "замовчуванням** (300 с і `true`).\n\n"
        "Щоб просто увімкнути або вимкнути фільтр, є `PATCH /filters/{filter_id}/active` — "
        "він не потребує знання решти полів." + _OWNERSHIP_NOTE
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
    filter_id: int = FilterId,
) -> FilterRead:
    instance = await filters.update(user.id, filter_id, payload)
    return FilterRead.model_validate(instance)


@router.patch(
    "/{filter_id}/active",
    response_model=FilterRead,
    summary="Увімкнути або вимкнути фільтр",
    description=(
        "Перемикає `is_active`, не чіпаючи решту полів. Окремий маршрут саме тому, що "
        "це найчастіша дія: інакше клієнту довелося б надсилати повний `PUT` з усіма "
        "параметрами пошуку заради одного булевого прапорця.\n\n"
        "Повторне вмикання вже увімкненого фільтра нічого не змінює й у ліміт не "
        "впирається." + _OWNERSHIP_NOTE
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
    filter_id: int = FilterId,
) -> FilterRead:
    instance = await filters.set_active(user.id, filter_id, payload.is_active)
    return FilterRead.model_validate(instance)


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
