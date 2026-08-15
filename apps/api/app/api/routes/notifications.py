"""`/notifications` — історія сповіщень поточного користувача.

Єдиний маршрут, і він читальний: сповіщення створює опитування фільтрів, а
доставляє воркер. Ззовні історію не можна ні створити, ні змінити, ні
видалити — рядок у `notifications` це ще й захист від повторної відправки
(`docs/schema.md`), і кнопка «прибрати з історії» тихо перетворювала б його на
«надішли це оголошення ще раз».
"""

from __future__ import annotations

from fastapi import APIRouter, Query, status

from app.api.deps import CurrentUser, NotificationServiceDep
from app.core.errors import error_responses
from app.models import DeliveryStatus, ListingStatus
from app.schemas.notification import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    ListingChange,
    NotificationPage,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])

FilterIdQuery = Query(
    default=None,
    description=("Показати лише сповіщення цього фільтра. Чужий або неіснуючий id — **404**."),
    ge=1,
    examples=[7],
)
ListingStatusQuery = Query(
    default=None,
    description=(
        "Стан оголошення **зараз**: `active` — ще продається, `removed` — знято з OLX, "
        "`unknown` — перевірити не вдалося."
    ),
    examples=[ListingStatus.REMOVED],
)
ChangedQuery = Query(
    default=None,
    description=(
        "Лише ті оголошення, що змінилися після сповіщення: `price` — ціна або валюта, "
        "`description` — опис, `any` — будь-що з цього."
    ),
    examples=[ListingChange.PRICE],
)
DeliveryStatusQuery = Query(
    default=None,
    description="Чим закінчилася доставка: `pending`, `sent` або `failed`.",
    examples=[DeliveryStatus.SENT],
)
LimitQuery = Query(
    default=DEFAULT_PAGE_SIZE, description="Скільки рядків повернути", ge=1, le=MAX_PAGE_SIZE
)
OffsetQuery = Query(default=0, description="Скільки рядків пропустити", ge=0)


@router.get(
    "",
    response_model=NotificationPage,
    summary="Історія своїх сповіщень",
    description=(
        "Що ми надсилали цьому користувачеві — найновіші згори, зі сторінками.\n\n"
        "У кожному рядку два зрізи одного оголошення: `listing` — яким воно є **зараз** "
        "(активне чи знято, за скільки продається), а `price_at_notification` — яким було "
        "**на момент сповіщення**. Прапорці `price_changed` і `description_changed` кажуть, "
        "чи розійшлися ці зрізи.\n\n"
        "Ціна «на момент сповіщення» береться з найсвіжішого зліпка "
        "(`listing_snapshots`) не пізніше за `created_at`. Якщо зліпків до того моменту "
        "немає, вона `null`, а обидва прапорці — `false`: ознаки зміни не вигадуються.\n\n"
        '⚠️ `failure: "no_channel"` — це **не** збій сервісу, а «Telegram ще не '
        "підключений». Так виглядає історія кожного, хто не дійшов до `/channels`, і "
        "показувати її червоним не варто.\n\n"
        "Чужі сповіщення не видно ніяк: власник входить у `WHERE` запиту."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def list_notifications(
    user: CurrentUser,
    notifications: NotificationServiceDep,
    filter_id: int | None = FilterIdQuery,
    listing_status: ListingStatus | None = ListingStatusQuery,
    changed: ListingChange | None = ChangedQuery,
    delivery_status: DeliveryStatus | None = DeliveryStatusQuery,
    limit: int = LimitQuery,
    offset: int = OffsetQuery,
) -> NotificationPage:
    return await notifications.history(
        user.id,
        filter_id=filter_id,
        listing_status=listing_status,
        changed=changed,
        delivery_status=delivery_status,
        limit=limit,
        offset=offset,
    )
