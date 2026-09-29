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

from app.api.deps import (
    CurrentUser,
    PriceBenchmarkServiceDep,
    VehicleReportServiceDep,
    WatchServiceDep,
)
from app.core.errors import error_responses
from app.schemas.price_benchmark import PriceBenchmarkRead
from app.schemas.vehicle_report import (
    AuctionLotRead,
    AuctionReportRead,
    RegistryAction,
    VehicleAttributes,
    VehicleReportRead,
)
from app.schemas.watch import WatchRead
from app.services.vehicle_report import AuctionReport as ServiceAuction
from app.services.vehicle_report import VehicleAttributes as ServiceAttributes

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
        "вагою твердження, і клієнт має бачити, яке з них отримав.\n\n"
        "Поле `precision` — **другий, незалежний вимір**: наскільки точним був сам "
        "ключ сегмента. `exact` — саме ця модель і рік випуску, `model` — модель "
        "без року, `category` — уся категорія (так само для категорій, у яких "
        "підсегментів немає). Сегмент звужується спершу ключем і лише потім гео, "
        "бо точний ключ по країні точніший за розмитий у місті, тож `scope: "
        '"country"` з `precision: "exact"` — штатна й **хороша** відповідь, а не '
        "ознака нестачі даних." + _VISIBILITY_NOTE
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
        precision=result.precision,
        window_days=result.window_days,
    )


@router.get(
    "/{listing_id}/vehicle-report",
    response_model=VehicleReportRead,
    summary="Що реєстр знає про авто з цього оголошення",
    description=(
        "Звіт про авто за **VIN** з тіла оголошення: звірка з реєстром МВС, "
        "ланцюжок реєстраційних дій і вердикт реєстру розшуку Нацполіції.\n\n"
        "🔴 **Поле `status` — головне, і станів у нього більше двох.** "
        "`no_vin` — продавець не вказав VIN, і це **найчастіший** стан: VIN є "
        "лише у чверті оголошень. `invalid_vin` — у полі VIN написано щось, що "
        "VIN-ом не є (13 % заповнених). `not_a_vehicle` — оголошення не з "
        "категорії легкових авто. `not_found` — VIN валідний, але в реєстрі "
        "його немає. `found` — є хоча б одна дія. Жоден із перших чотирьох "
        "станів не є помилкою: це **відповіді**, а не порожнеча, і клієнт має "
        "показати кожен своїм текстом.\n\n"
        "🔴 **`not_found` НЕ означає «авто чисте».** Реєстр МВС веде дії з "
        "**2021 року**: авто, яке відтоді не міняло власника й не знімалося з "
        "обліку, у вивантаженні просто відсутнє — це 21,1 % валідних VIN-ів. "
        "Надрукувати тут «перевірку пройдено» означало б збрехати покупцю.\n\n"
        "🔴 **`registry_actions` — це дії в реєстрі з 2021 року, а не повна "
        "історія авто,** і `owner_changes_since_2021` — не «скільки власників "
        "було в авто». Повнота набору не перевірена, тож сильнішого твердження "
        "ці дані не витримують. У лічильник іде лише група `owner_change`: "
        "технічні дії (`254` «належний користувач», `410` заміна номера, `440` "
        "втрата свідоцтва) власника не міняють, і без цього поділу одна "
        "господиня авто перетворилася б на шістьох власників.\n\n"
        "**`wanted`** зіставляє **лише точну рівність повного 17-знакового "
        "VIN**. Пошук підрядком чи за маркою давав 1,7 % хибних звинувачень, "
        "тому його тут немає. ⚠️ `not_wanted` віддається лише тоді, коли знімок "
        "розшуку в нас справді є; якщо він жодного разу не заливався — "
        "`unknown`, бо порожня таблиця означає «не перевіряли», а не «не в "
        "розшуку».\n\n"
        "**`scrapped`** винесено окремим полем: код `540` («зняття з обліку "
        "через вибракування») — найсильніший негативний сигнал для покупця, і "
        "ховати його серед інших дій не можна.\n\n"
        "⚠️ **Відповідь не актуальна на сьогодні.** `registry_updated_at` і "
        "`imported_at` кажуть, наскільки вона свіжа: лаг публікації набору — "
        "**від 11 днів**, тож дія цього тижня тут ще не з'явиться. Поле "
        "`attribution` містить обов'язкову за CC BY 4.0 назву джерела — "
        "показуйте її дослівно.\n\n"
        "**Пробігу й даних про ДТП з реєстру МВС тут немає й не буде** — "
        "безкоштовного джерела для них не існує, а в наборі МВС немає навіть "
        "колонки пробігу. Полів під них не заведено навмисно: `null` клієнт "
        "прочитав би як «ще не завантажилось».\n\n"
        "**`auction`** — окремий блок про американські аукціони (Copart/IAAI у "
        "тому вигляді, як їх публікує bidfax). 🔴 **`auction.status = no_data` "
        "не є доброю новиною й не означає нічого:** сховище аукціонних лотів "
        "наповнюється **поштучно й вручну**, а не знімком джерела, тож "
        "більшість VIN-ів у ньому відсутні просто тому, що до них не дійшли "
        "руки. Це «ми не дивилися» — не «авто не з аукціону», не «аварій не "
        "було» і не «історія чиста». Саме тому стан названий `no_data`, а не "
        "`not_found`: `not_found` у полі `status` вище означає протилежне — "
        "джерело прочитане цілком, збігу немає.\n\n"
        "🔴 **`auction.lots[].source_url` показуйте як посилання і беріть "
        "дослівно.** Фото аукціонних лотів ми не зберігаємо (рішення власника "
        "продукту), тому ця адреса — **єдиний** шлях користувача до деталей і "
        "фото. Збирати її з частин не можна: в адресі попереду VIN стоять "
        "номер лоту й слаг аукціону, які з VIN не виводяться, а сконструйоване "
        "посилання вже приводило на загальний каталог замість авто "
        "(§2.5.8 п. 3).\n\n"
        "🔴 **`auction.lots[].odometer_value` не показуйте без "
        "`odometer_unit`.** На аукціонах США пробіг у **милях**; число, мовчки "
        "підписане як «км», — помилка в 1,6 раза на головному числі картки "
        "(45 000 mi = 72 400 км). Обидва поля приходять разом або не приходять "
        "зовсім.\n\n"
        "⚠️ **Лоти повертаються всі**, від найсвіжішого продажу до "
        "найдавнішого: одне авто могли продавати двічі, і ця послідовність і є "
        "аукціонною історією. Усе в лоті — стан **на дату `sold_at`**, а не "
        "сьогоднішній: авто після аукціону могли відновити." + _VISIBILITY_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def read_listing_vehicle_report(
    user: CurrentUser,
    reports: VehicleReportServiceDep,
    listing_id: int = ListingId,
) -> VehicleReportRead:
    report = await reports.for_listing(user.id, listing_id)
    return VehicleReportRead(
        status=report.status,
        vin=report.vin,
        registry=_attributes(report.registry),
        listing=_attributes(report.listing),
        registry_actions=[
            RegistryAction(
                registered_on=action.registered_on,
                oper_code=action.oper_code,
                name=action.name,
                group=action.group,
            )
            for action in report.actions
        ],
        owner_changes_since_2021=report.owner_changes,
        scrapped=report.scrapped,
        wanted=report.wanted,
        registry_updated_at=report.registry_updated_at,
        imported_at=report.imported_at,
        auction=_auction(report.auction),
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
        "**409 `watch_limit_reached`** — вичерпано ліміт активних стежень тарифу. "
        "Разом із повідомленням у `details` їдуть машиночитні `limit` (число цієї "
        "тарифу) і `plan` (його назва) — щоб клієнт міг відрізнити «звільніть слот» "
        "на `paid` від «є ширший тариф» на `free`, не розбираючи текст." + _VISIBILITY_NOTE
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


def _attributes(source: ServiceAttributes | None) -> VehicleAttributes | None:
    """Атрибути авто з сервісу → схема. `None` лишається `None`: порожній
    об'єкт замість нього клієнт прочитав би як «звірка є, просто все порожнє»."""
    if source is None:
        return None
    return VehicleAttributes(
        brand=source.brand,
        model=source.model,
        make_year=source.make_year,
        color=source.color,
        body=source.body,
        fuel=source.fuel,
        capacity=source.capacity,
    )


def _auction(source: ServiceAuction) -> AuctionReportRead:
    """Аукціонний блок із сервісу → схема.

    🔴 Повертається **завжди**, навіть коли лотів немає: стан `no_data` — це
    названа відповідь «ми не дивилися», а `null` на його місці UI показав би
    спіннером — тобто збоєм там, де насправді відповідь.

    ⚠️ Клієнт відтоді (задача #974) блок при `no_data` **не малює**: рішення
    власника продукту. Це не привід міняти щось тут — `null` і надалі
    неприпустимий, бо «нема лота» й «запит не вдався» мусять лишатися
    розрізнюваними на транспорті незалежно від того, що з ними робить
    розкладка. Чому зниклий блок не стає мовчазним «усе гаразд», записано в
    `shouldShowAuctionBlock` (`apps/web/src/lib/listings/auction-report.ts`):
    сусідній рядок панелі «Дані про авто» називає аукціони за нього.

    `source_url` їде **як є з бази**: ні добудови, ні нормалізації, ні
    параметрів — адреса лоту не обчислюється з VIN (§2.5.8 п. 3).
    """
    return AuctionReportRead(
        status=source.status,
        lots=[
            AuctionLotRead(
                source_url=lot.source_url,
                lot_number=lot.lot_number,
                auction=lot.auction,
                sold_at=lot.sold_at,
                sale_price=lot.sale_price,
                currency=lot.currency,
                # 🔴 Одометр їде лише повним: число без одиниці в схемі
                # означало б для клієнта «підпиши як завгодно», а милі,
                # підписані як кілометри, — помилка в 1,6 раза.
                odometer_value=lot.odometer_value if lot.has_odometer() else None,
                odometer_unit=lot.odometer_unit if lot.has_odometer() else None,
                primary_damage=lot.primary_damage,
                secondary_damage=lot.secondary_damage,
                title_status=lot.title_status,
                make=lot.make,
                model=lot.model,
                year=lot.year,
                color=lot.color,
                fetched_at=lot.fetched_at,
            )
            for lot in source.lots
        ],
    )
