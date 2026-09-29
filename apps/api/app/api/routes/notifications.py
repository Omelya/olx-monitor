"""`/notifications` — історія сповіщень поточного користувача.

**Маршрутів два, і різняться вони рівнем, а не фільтрами.** `GET
/notifications` — список **оголошень**: рядок на оголошення з його останньою
зміною. `GET /notifications/listings/{listing_id}` — повна історія одного
оголошення: рядок на подію.

Розділення не косметичне. Поки список віддавав рядок на сповіщення, оголошення,
у якому тричі змінилася ціна, займало три однакові на вигляд картки поспіль, і
чим довше за ним стежили, тим гірше було видно решту. Тепер воно займає одну, а
три події лежать за кліком.

Обидва маршрути читальні: сповіщення створює опитування фільтрів, а доставляє
воркер. Ззовні історію не можна ні створити, ні змінити, ні видалити — рядок у
`notifications` це ще й захист від повторної відправки (`docs/schema.md`), і
кнопка «прибрати з історії» тихо перетворювала б його на «надішли це оголошення
ще раз».
"""

from __future__ import annotations

from fastapi import APIRouter, Path, Query, status

from app.api.deps import CurrentUser, NotificationServiceDep
from app.core.errors import error_responses
from app.models import DeliveryStatus, ListingStatus, NotificationType
from app.schemas.notification import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    ListingChange,
    ListingType,
    NotificationListingPage,
    NotificationPage,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])

FilterIdQuery = Query(
    default=None,
    description=(
        "Показати лише оголошення, знайдені цим фільтром. Чужий або неіснуючий id — **404**."
    ),
    ge=1,
    examples=[7],
)
TypeQuery = Query(
    default=None,
    alias="type",
    description=(
        "Тип події. Два належать **фільтрам**: `new_listing` — фільтр знайшов оголошення, "
        "`price_drop` — у вже надісланому впала ціна. Чотири — **стеженням** за окремим "
        "оголошенням: `price_change` — ціна змінилася в будь-який бік (зокрема зросла), "
        "`content_change` — змінився заголовок або опис, `listing_removed` — оголошення "
        "зняли з OLX, `listing_restored` — воно повернулося протягом двотижневої "
        "відстрочки.\n\n"
        "⚠️ У згрупованому списку це фільтр **по оголошеннях**: віддаються ті, у яких є "
        "хоч одна така подія, і показана в них — остання **саме така**. `type=price_drop` "
        "не сховає оголошення тільки тому, що після падіння ціни його встигли зняти.\n\n"
        "⚠️ Не плутати з `changed=price`: той відбирає оголошення, де ціна змінилася "
        "**після** сповіщення й нікуди не надсилалася, а цей — ті, де сповіщення й було "
        "про зміну."
    ),
    examples=[NotificationType.PRICE_DROP],
)
ListingStatusQuery = Query(
    default=None,
    description=(
        "Стан оголошення **зараз**: `active` — ще продається, `removed` — знято з OLX, "
        "`archived` — знято давно, і персональні дані продавця з рядка вже вичищені "
        "(саме оголошення, його ціна й історія змін лишаються), `unknown` — перевірити "
        "не вдалося."
    ),
    examples=[ListingStatus.REMOVED],
)
ListingTypeQuery = Query(
    default=None,
    description=(
        "Про що саме оголошення: `car` — легкові автомобілі, `apartment` — квартири "
        "(і продаж, і довгострокова оренда), `other` — усе решта, разом з оголошеннями "
        "без категорії.\n\n"
        "⚠️ Це **гілка** дерева категорій, а не `category_id`. В авто-оголошеннях у цій "
        "колонці лежить **марка** (973 — BMW, 1037 — Kia), а не «Легкові автомобілі», тож "
        "`car` віддає всю гілку 108 цілком, з усіма ~95 марками.\n\n"
        "⚠️ Вісь, незалежна від `type` і `changed`: ті про **подію**, цей про **товар**. "
        "Вони поєднуються — `listing_type=car&changed=price` це «авто, що подешевшали "
        "після сповіщення».\n\n"
        "Три значення не перетинаються й разом покривають усе: сума їхніх `total` "
        "дорівнює `total` без цього параметра."
    ),
    examples=[ListingType.CAR],
)
ChangedQuery = Query(
    default=None,
    description=(
        "Лише ті оголошення, що змінилися після сповіщення: `price` — ціна або валюта, "
        "`description` — опис, `any` — будь-що з цього. Як і `type`, у згрупованому "
        "списку відбирає оголошення, у якого є хоч одна така подія."
    ),
    examples=[ListingChange.PRICE],
)
DeliveryStatusQuery = Query(
    default=None,
    description=(
        "Чим закінчилася доставка: `pending`, `sent` або `failed`. Відбирає оголошення, "
        "у якого є хоч одна подія з таким статусом."
    ),
    examples=[DeliveryStatus.SENT],
)
LimitQuery = Query(
    default=DEFAULT_PAGE_SIZE, description="Скільки оголошень повернути", ge=1, le=MAX_PAGE_SIZE
)
OffsetQuery = Query(default=0, description="Скільки оголошень пропустити", ge=0)

EventLimitQuery = Query(
    default=DEFAULT_PAGE_SIZE, description="Скільки подій повернути", ge=1, le=MAX_PAGE_SIZE
)
EventOffsetQuery = Query(default=0, description="Скільки подій пропустити", ge=0)
ListingIdPath = Path(
    description="Оголошення в **нашій** базі (`listing.id` з рядка списку), не `olx_id`",
    ge=1,
    examples=[142],
)


@router.get(
    "",
    response_model=NotificationListingPage,
    summary="Оголошення, за якими нам було що сказати",
    description=(
        "Рядок на **оголошення**, а не на сповіщення: остання зміна згори, найсвіжіші "
        "оголошення першими. Оголошення, у якому тричі впала ціна, — це одна картка з "
        "останнім падінням і `events_total: 3`, а не три картки поспіль. Усі три події "
        "видно за посиланням `GET /notifications/listings/{listing_id}`.\n\n"
        "**Порядок — за останньою зміною**, спаданням. Оголошення, знайдене місяць тому, "
        "але подешевшале сьогодні, стоїть вище за вчорашню знахідку, у якій відтоді "
        "нічого не сталося.\n\n"
        "⚠️ **`limit`, `offset` і `total` рахують оголошення.** `limit=20` — це двадцять "
        "карток, скільки б подій за кожною не стояло.\n\n"
        "Сам рядок — це остання подія оголошення з усіма її подробицями. У ньому два "
        "зрізи одного оголошення: `listing` — яким воно є **зараз** (активне, знято чи "
        "заархівовано, за скільки продається), а `price_at_notification` — яким було **на "
        "момент сповіщення**. Прапорці `price_changed` і `description_changed` кажуть, чи "
        "розійшлися ці зрізи.\n\n"
        "Типи події розрізняє `type`; повний перелік — у схемі. Від **фільтра**: "
        "`new_listing` — знайшов оголошення, `price_drop` — у вже надісланому впала "
        "ціна, `cheap_price` — "
        "ціна знайденого нижча за типову для його сегмента (подробиці — у `cheap_price`). "
        "Від **стеження** "
        "за окремим оголошенням: `price_change` (ціна змінилася в будь-який бік), "
        "`content_change` (заголовок або опис), `listing_removed` (зняли з OLX — "
        "перевіряємо ще якийсь час, скільки саме каже `removed_grace_period_seconds` у "
        "самому рядку) і `listing_restored` (повернулося за цей час).\n\n"
        "У подій про ціну (`price_drop` і `price_change`) у рядку є блок `price_drop` з "
        "обома цінами — тими самими, що поїхали в канал. ⚠️ Тип події — це те, **про що ми "
        "сповістили**, а `price_changed` — те, що сталося з оголошенням **після** "
        "сповіщення й нікуди не надсилалося.\n\n"
        "🔴 **Фільтри за подією (`type`, `changed`, `delivery_status`, `filter_id`) "
        "відбирають оголошення, у якого є хоч одна підхожа подія** — і показують у ньому "
        "останню **з підхожих**, а не останню взагалі. `events_total` рахує теж лише "
        "підхожі, тобто збігається з `total` повної історії цього оголошення. Так "
        "`type=price_drop` віддає все, що колись дешевшало, навіть якщо потім оголошення "
        "зняли.\n\n"
        "⚠️ **`listing_type` — інша вісь, ніж усе перелічене вище.** Ті фільтри про "
        "подію, цей — про **товар** (авто, квартира, решта), і він з ними поєднується, а "
        "не змагається. Відбирає він оголошення цілком, як `listing_status`, тож на "
        "вибір показаної події не впливає.\n\n"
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
    event_type: NotificationType | None = TypeQuery,
    listing_status: ListingStatus | None = ListingStatusQuery,
    listing_type: ListingType | None = ListingTypeQuery,
    changed: ListingChange | None = ChangedQuery,
    delivery_status: DeliveryStatus | None = DeliveryStatusQuery,
    limit: int = LimitQuery,
    offset: int = OffsetQuery,
) -> NotificationListingPage:
    return await notifications.history(
        user.id,
        filter_id=filter_id,
        event_type=event_type,
        listing_status=listing_status,
        listing_type=listing_type,
        changed=changed,
        delivery_status=delivery_status,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/listings/{listing_id}",
    response_model=NotificationPage,
    summary="Повна історія одного оголошення",
    description=(
        "Усі події за одним оголошенням — рядок на подію, найновіші згори, зі "
        "сторінками. Це розгортання рядка зі списку: те, що там згорнуто в «остання "
        "зміна + `events_total`», тут лежить повністю.\n\n"
        "Фільтрів тут немає навмисно — людина прийшла подивитися **все**, що з "
        "оголошенням відбувалося. `limit` і `offset` рахують події.\n\n"
        "`listing_id` — ідентифікатор у **нашій** базі (`listing.id` з рядка списку), а "
        "не `olx_id`.\n\n"
        "Рядок влаштований так само, як у списку: два зрізи оголошення, блок `price_drop` "
        "у подій про ціну, `deliveries` по каналах.\n\n"
        "⚠️ **Оголошення, про яке цьому користувачеві не писали, — 404, а не порожня "
        "сторінка.** Порожня сторінка читалася б як «подій поки немає», хоч насправді "
        "цього оголошення в історії немає й не буде. Відповідь однакова і для чужого "
        "оголошення, і для неіснуючого: інакше перебором id можна було б скласти каталог "
        "чужої історії."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def listing_notifications(
    user: CurrentUser,
    notifications: NotificationServiceDep,
    listing_id: int = ListingIdPath,
    limit: int = EventLimitQuery,
    offset: int = EventOffsetQuery,
) -> NotificationPage:
    return await notifications.listing_history(user.id, listing_id, limit=limit, offset=offset)
