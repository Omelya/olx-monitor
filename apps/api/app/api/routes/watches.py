"""`/watches/*` — CRUD стежень за окремими оголошеннями.

Стеження — сусід фільтра, а не його режим. Фільтр описує **пошуковий запит**
(«iPhone 15 у Києві до 20 000») і приносить те, що з'явилося; стеження описує
**одне конкретне оголошення**, яке людина вже знайшла, і повідомляє, що з ним
стало: подешевшало, переписали опис, зняли з публікації.

Кожен маршрут отримує власника з токена (`CurrentUser`) і передає його id у
сервіс. Ідентифікатор із URL сам по собі нічого не відкриває: чуже стеження
дає 404, таке саме, як для неіснуючого.

**Розбір посилання живе тут, а не в сервісі** — точніше, тут живе його
переклад у HTTP. `parse_offer_id` кидає п'ять різних підкласів `OlxLinkError`,
і кожен несе власний `code`; обробник нижче перекладає їх у 422 **без
злипання в спільне «невірне посилання»**. Це не педантизм: «ви скопіювали
сторінку пошуку» і «це польський OLX» — різні помилки з різними порадами, і
одне спільне повідомлення на всі випадки було б рівно тією тихою відмовою, з
якою в цьому репозиторії борються скрізь.
"""

from __future__ import annotations

from fastapi import APIRouter, Path, Response, status

from app.api.deps import CurrentUser, VerifiedUser, WatchServiceDep, limit_watch_create
from app.core.config import settings
from app.core.errors import error_responses
from app.schemas.watch import CHECK_INTERVAL_PRESETS, WatchCreate, WatchRead, WatchUpdate
from app.services.plans import FREE_MAX_ACTIVE_WATCHES

router = APIRouter(prefix="/watches", tags=["watches"])

WatchId = Path(description="Ідентифікатор стеження", ge=1, examples=[12])

#: Повторюється в описі кожного маршруту, що звертається до конкретного стеження.
_OWNERSHIP_NOTE = (
    "\n\nСтеження іншого користувача дає **404**, а не 403 — щоб не можна було "
    "перебором id дізнатися, що такий об'єкт існує."
)

#: Пресети словами — щоб опис маршруту і схема не розповідали різне.
_PRESETS_NOTE = (
    "\n\n**Період — лише пресети**: "
    + ", ".join(str(value) for value in CHECK_INTERVAL_PRESETS)
    + " с (15 хв, 1 год, 6 год, 24 год). Інше значення — **422**. Діапазону, як у "
    "фільтрів, тут немає навмисно: одна перевірка стеження коштує **окремий запит "
    "в OLX** на кожне оголошення (фільтр читає видачу пачкою по 50), тож частоту "
    "звернень до чужого API задаємо ми, а не клієнт."
)


#: Ліміт стежень **потарифний**, а цей опис — статичний: OpenAPI-схема одна на
#: всіх і не знає, хто її читає. Тому тут названі обидві полиці, а не одне
#: число: опис із «20» брехав би кожному, хто сидить на `free`. Те саме
#: рішення й з тієї ж причини, що `_PLAN_LIMITS_NOTE` у фільтрів
#: (`app/api/routes/filters.py`).
#:
#: Правду про **свою** полицю людина дізнається там, де відповідь персональна:
#: у `GET /me` (поле `max_active_watches`) і в тексті помилки —
#: `watch_limit_reached` називає число саме цієї людини.
_PLAN_LIMITS_NOTE = (
    "Кількість активних стежень залежить від тарифу (`plan` у `GET /me`):\n\n"
    f"* `free` — до **{FREE_MAX_ACTIVE_WATCHES}** одночасно активних;\n"
    f"* `paid` — до **{settings.max_active_watches_per_user}**.\n\n"
    "Призупинені (`is_active: false`) не рахуються: вони не коштують запитів в OLX. "
    "Число свого тарифу віддає `GET /me`; перевищення дає `409 watch_limit_reached` — "
    "з числом саме цього тарифу."
)

#: Те саме для маршрутів, де ліміт — не головна тема опису, а наслідок.
_PLAN_LIMITS_NOTE_SHORT = (
    f"\n\nСам ліміт залежить від тарифу: **{FREE_MAX_ACTIVE_WATCHES}** активних на "
    f"`free`, **{settings.max_active_watches_per_user}** на `paid`; своє число — "
    "у `GET /me`."
)


@router.get(
    "",
    response_model=list[WatchRead],
    summary="Список своїх стежень",
    description=(
        "Тільки стеження власника токена, найновіші згори — **разом зі зрізом "
        "оголошення**: заголовок, ціна, валюта, стан, посилання й перше фото. "
        "Сторінка малюється без другого запиту, і сам список — теж один запит, а не "
        "один на рядок.\n\n"
        "Пагінації немає навмисно, як і в `GET /filters`: кількість обмежена лімітом "
        f"активних стежень (на найширшому тарифі це {settings.max_active_watches_per_user}), "
        "тож повний список — це один невеликий запит."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED),
)
async def list_watches(user: CurrentUser, watches: WatchServiceDep) -> list[WatchRead]:
    return await watches.list_for_user(user.id)


@router.post(
    "",
    response_model=WatchRead,
    status_code=status.HTTP_201_CREATED,
    summary="Створити стеження за оголошенням",
    description=(
        "Приймає **посилання на оголошення olx.ua** — те саме, яке людина скопіювала з "
        "адресного рядка чи з кнопки «Поділитися». Приймається все, чим реально "
        "користуються: `www.`/`m.`/голий домен, зі схемою й без, з хвостом "
        "`?reason=…&utm_source=…`, а також голий код `ID10X2ds` або числовий id.\n\n"
        "**Що відбувається далі.** Id закодований у самому посиланні, тож розбір "
        "офлайновий і безкоштовний. Потім ми **йдемо в OLX** переконатися, що "
        "оголошення існує, — без цього не знати ні його вмісту, ні того, чи є за чим "
        "стежити. Три наслідки:\n\n"
        "* оголошення живе → зберігаємо його й заводимо стеження (**201**);\n"
        "* OLX відповів `410` → **409** з кодом `watch_listing_gone`: оголошення вже "
        "зняте, стежити ні за чим;\n"
        "* OLX відповів `404` → **409** з кодом `watch_listing_not_found`: такого "
        "оголошення він не знає — найімовірніше, помилка в посиланні. Це навмисно "
        "**різні** коди: `410` означає «точно було і зникло», а з `404` не випливає "
        "нічого.\n\n"
        "Якщо OLX не відповів зовсім — **503** (`watch_olx_unavailable`), і це чесно: "
        "наш код справний, мовчить чужий API, і повторити за хвилину має сенс.\n\n"
        "**Помилка в посиланні — 422, і код у кожної свій**: `olx_link_empty`, "
        "`olx_link_not_olx`, `olx_link_foreign_country` (польський чи румунський OLX — "
        "id-простори країн не пов'язані, тому мовчки декодувати таке посилання не "
        "можна), `olx_link_not_an_offer` (сторінка пошуку чи категорії замість "
        "оголошення), `olx_link_bad_code`.\n\n"
        "**Обмеження:** не двічі за одне оголошення (**409**, `watch_already_exists`; "
        "id наявного стеження — у `details`, щоб можна було запропонувати відкрити "
        "його).\n\n" + _PLAN_LIMITS_NOTE + "\n\n"
        "⚠️ Ендпоінт **обмежений за частотою** — парні виміри IP + користувач "
        f"({settings.watch_create_rate_limit_per_user} на користувача і "
        f"{settings.watch_create_rate_limit_per_ip} на адресу за годину), бо кожен "
        "виклик коштує запиту в чужий API." + _PRESETS_NOTE + "\n\n"
        "⚠️ Потрібна **підтверджена пошта акаунта** — той самий гейт на створення, що "
        "й у фільтрів і каналів."
    ),
    dependencies=[limit_watch_create],
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
        status.HTTP_503_SERVICE_UNAVAILABLE,
    ),
)
async def create_watch(
    payload: WatchCreate, user: VerifiedUser, watches: WatchServiceDep
) -> WatchRead:
    return await watches.create(user.id, payload)


@router.get(
    "/{watch_id}",
    response_model=WatchRead,
    summary="Одне стеження",
    description=(
        "Повертає стеження за id — з тим самим зрізом оголошення, що й у списку." + _OWNERSHIP_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def read_watch(
    user: CurrentUser, watches: WatchServiceDep, watch_id: int = WatchId
) -> WatchRead:
    return await watches.get_owned(user.id, watch_id)


@router.patch(
    "/{watch_id}",
    response_model=WatchRead,
    summary="Змінити стеження",
    description=(
        "Часткове оновлення: період, три прапорці сповіщень і `is_active`. Не "
        "передане поле лишається як було — саме тому `PATCH`, а не `PUT`: полів мало, "
        "усі незалежні, а найчастіша дія — перемкнути один прапорець, і змушувати "
        "клієнта щоразу надсилати решту означало б повторити ту незручність, від якої "
        "фільтрам довелося рятуватися окремим маршрутом `/active`.\n\n"
        "Зняти всі три прапорці не можна (**409**, `watch_no_notifications`): стеження, "
        "яке мовчить про все, — це витрачені запити в OLX і мовчання замість фічі.\n\n"
        "⚠️ **Стеження зі статусом `deleted`** (оголошення зникло й не повернулося за "
        "добу) приймає **тільки `is_active`**; спроба змінити період чи прапорці дає "
        "**409** з кодом `watch_deleted`. Перевірок у такого стеження більше не буде "
        "ніколи, тож мовчазне «ок» на новий період створювало б враження, що "
        "налаштування працює; але й глуха відмова на спробу **вимкнути** його була б "
        "гіршою — людині лишалося б тільки видалити рядок разом з історією.\n\n"
        "⚠️ **Ввімкнення призупиненого стеження займає слот** і тому може дати "
        "**409** `watch_limit_reached` — рівно як створення нового. Інакше "
        "«призупинити → створити нове → ввімкнути назад» був би обхідним шляхом повз "
        "ліміт. Редагування вже активного стеження у власний слот не впирається."
        + _PLAN_LIMITS_NOTE_SHORT
        + _PRESETS_NOTE
        + _OWNERSHIP_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def update_watch(
    payload: WatchUpdate,
    user: CurrentUser,
    watches: WatchServiceDep,
    watch_id: int = WatchId,
) -> WatchRead:
    return await watches.update(user.id, watch_id, payload)


@router.delete(
    "/{watch_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Видалити стеження",
    description=(
        "Видаляє стеження назавжди. Разом з ним зникають його сповіщення "
        "(`notifications`) — це FK `ON DELETE CASCADE`. Саме **оголошення не "
        "видаляється**: `listings` спільні для всього сервісу, і за тим самим "
        "оголошенням цілком можуть стежити інші люди." + _OWNERSHIP_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def delete_watch(
    user: CurrentUser, watches: WatchServiceDep, watch_id: int = WatchId
) -> Response:
    await watches.delete(user.id, watch_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
