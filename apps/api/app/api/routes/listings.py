"""Оголошення: те, що можна зробити з конкретним знайденим оголошенням.

Роутер власний, а не всередині `filters.py`, бо все тут **не про фільтр**: те
саме оголошення могло дійти до людини і стеженням (`listing_watches`), і
будь-яким із її фільтрів, а відповідь від цього не змінюється. Вішати ці
маршрути на `/filters/{id}/listings/{id}` означало б вимагати від клієнта
фільтр, який відповіді не потрібен, — і віддавати різні URL для однієї й тієї
самої дії.

Два розділи. Бенчмарк ціни (місія М8) — читання. `POST`/`DELETE
/listings/{id}/watch` — **обране**: один рух, яким оголошення зі стрічки
фільтра чи з історії сповіщень переїжджає в стеження й назад.

🔴 **Чому обране — це саме стеження, а не третя сутність.** Спокуса завести
окрему табличку «закладок» тут велика й хибна: людина, яка позначила
оголошення, хоче не список посилань, а щоб їй сказали, коли з ним щось
станеться, — тобто рівно те, що вже вміє `listing_watches`. Друга сутність
означала б другий ліміт, другий воркер і питання «а що робити, коли те саме
оголошення і в закладках, і в стеженнях», на яке немає доброї відповіді.
Позначка «обране» в картці — це **інший вигляд** тієї самої сутності, і
`watch_id` у відповідях обох списків показує саме її стан.
"""

from __future__ import annotations

from fastapi import APIRouter, Path, Response, status

from app.api.deps import CurrentUser, PriceBenchmarkServiceDep, WatchServiceDep
from app.core.errors import error_responses
from app.schemas.price_benchmark import PriceBenchmarkRead
from app.schemas.watch import WatchRead

router = APIRouter(prefix="/listings", tags=["listings"])

ListingId = Path(description="Ідентифікатор оголошення в нашій базі", ge=1, examples=[142])

_VISIBILITY_NOTE = (
    "\n\nВидно лише **свої** оголошення — ті, що знайшов один із фільтрів людини "
    "або за якими вона стежить. Чуже чи неіснуюче оголошення однаково дає `404`."
)


@router.get(
    "/{listing_id}/price-benchmark",
    response_model=PriceBenchmarkRead,
    summary="Ця ціна проти типової для сегмента",
    description=(
        "Порівнює ціну оголошення з **типовою** ціною його сегмента — категорії "
        "в тому самому місті (або ширше, якщо даних у місті замало).\n\n"
        "Типова ціна — це **медіана**, і вона відома з точністю до цінового "
        "кошика, тому у відповіді дві межі — `median_low` і `median_high`, — а не "
        "одне число. Ціна всередині цих меж дає вердикт `within` («у межах "
        "типової»), а не вимушений вибір між «вище» й «нижче».\n\n"
        "**Валюта не перераховується.** Розподіл береться лише за оголошеннями в "
        "тій самій валюті: складати кошики різних валют в один розподіл не можна. "
        "Якщо даних саме в цій валюті замало — відповідь `unknown`.\n\n"
        '`verdict: "unknown"` — це **відповідь, а не помилка**: сегмент без даних '
        "(або з даними, яких замало для висновку) чесно каже «не знаю», з "
        "`listings: 0` і `scope: null`. Порожній діапазон чи нуль замість числа тут "
        "не віддається ніколи.\n\n"
        "Поле `scope` показує, наскільки широко довелося брати зріз: `city` → "
        "`region` → `country`. Відповідь по країні й відповідь по місту — різні за "
        "вагою твердження, і клієнт має бачити, яке з них отримав." + _VISIBILITY_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def read_listing_price_benchmark(
    user: CurrentUser,
    benchmark: PriceBenchmarkServiceDep,
    listing_id: int = ListingId,
) -> PriceBenchmarkRead:
    result = await benchmark.for_listing(user.id, listing_id)
    return PriceBenchmarkRead(
        verdict=result.verdict,
        price=result.price,
        currency=result.currency,
        median_low=result.median_low,
        median_high=result.median_high,
        listings=result.listings,
        scope=result.scope,
        window_days=result.window_days,
    )


@router.post(
    "/{listing_id}/watch",
    response_model=WatchRead,
    status_code=status.HTTP_201_CREATED,
    summary="Додати оголошення в обране (завести стеження)",
    description=(
        "Позначка «обране» в картці оголошення — зі стрічки фільтра або з історії "
        "сповіщень. Заводить за цим оголошенням звичайне **стеження**: окремої "
        "сутності «закладка» в сервісі немає навмисно, бо людина, яка позначає "
        "оголошення, хоче не список посилань, а щоб їй сказали, коли з ним щось "
        "станеться. Знятися з обраного — `DELETE` на цю саму адресу.\n\n"
        "**Тіла запиту немає, і це не спрощення, а рішення.** Клік по позначці — "
        "один рух, і вимагати під нього форму означало б перетворити його на "
        "діалог. Тому стеження заводиться з дефолтами `POST /watches`: перевірка "
        "**раз на годину**, усі три типи сповіщень увімкнені, цільової ціни немає. "
        "Хто захоче інше, відкриє стеження в `/watches` і відредагує його — "
        "відповідь віддає його цілком, разом з `id`.\n\n"
        "🔴 **В OLX цей маршрут не ходить.** На відміну від `POST /watches`, куди "
        "людина приносить посилання, тут оголошення вже лежить у нашій базі: його "
        "приніс воркер фільтра. Тому немає ні `503 watch_olx_unavailable`, ні "
        "обмеження за частотою — клік по позначці нічого не коштує чужому API. З "
        "тієї ж причини немає й `watch_listing_gone`: **зняте оголошення в обране "
        "додати можна**, і це осмислено — `notify_removed` сповістить, якщо воно "
        "повернеться.\n\n"
        "**409 `watch_already_exists`** — оголошення вже в обраному; id наявного "
        "стеження в `details`. Клієнт цього не мусить ловити: `watch_id` у картці "
        "вже казав, що позначка стоїть, — але гонка двох вкладок можлива.\n\n"
        "**409 `watch_limit_reached`** — вичерпано ліміт активних стежень полиці. "
        "Разом із повідомленням у `details` їдуть машиночитні `limit` (число цієї "
        "полиці) і `plan` (її назва) — щоб клієнт міг відрізнити «звільніть слот» "
        "на `paid` від «є ширша полиця» на `free`, не розбираючи текст." + _VISIBILITY_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def add_listing_to_watchlist(
    user: CurrentUser, watches: WatchServiceDep, listing_id: int = ListingId
) -> WatchRead:
    return await watches.create_for_listing(user.id, listing_id)


@router.delete(
    "/{listing_id}/watch",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Прибрати оголошення з обраного (зняти стеження)",
    description=(
        "Знімає позначку «обране»: видаляє стеження за цим оголошенням разом з "
        "його сповіщеннями (FK `ON DELETE CASCADE`). Саме оголошення не "
        "видаляється — `listings` спільні для сервісу.\n\n"
        "**За `listing_id`, а не за `watch_id`** — навмисно: картка у стрічці знає, "
        "яке це оголошення, і змушувати її спершу шукати id стеження означало б "
        "додати запит рівно заради того, щоб назвати те саме іншим числом. Той "
        "самий рядок, як і раніше, знімається й через `DELETE /watches/{watch_id}`.\n\n"
        "⚠️ **Стеження немає — 404, а не мовчазне 204.** Успіх і «нема чого "
        "знімати» мусять розрізнятися: інакше клієнт, який щойно програв гонку "
        "іншій вкладці, не дізнався б про це.\n\n"
        "🔴 Дія **незворотна**: історія сповіщень цього стеження зникає разом з "
        "ним. Це та сама поведінка, що й у `DELETE /watches/{watch_id}`, і клієнту "
        "варто питати підтвердження, якщо за оголошенням щось уже приходило."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def remove_listing_from_watchlist(
    user: CurrentUser, watches: WatchServiceDep, listing_id: int = ListingId
) -> Response:
    await watches.delete_for_listing(user.id, listing_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
