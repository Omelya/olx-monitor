"""Стеження за окремими оголошеннями: CRUD і прохід перевірки.

Людина знайшла на OLX конкретне оголошення й хоче знати, що з ним стало:
подешевшало, переписали опис, зняли з публікації. Обидві половини цієї
історії живуть тут: `WatchService` заводить і налаштовує стеження на запит
людини, `WatchChecker` ходить по заведеному з обраним нею періодом, веде
стеження машиною станів і складає події в `notifications`.

Половини в одному модулі не випадково. У них спільна доменна мова
(`ListingWatch`, `WatchStatus`, двотижнева відстрочка після зняття), спільний
вхід в OLX (`OfferChecker`, `OfferCheck`) і спільний запис оголошення
(`ListingStore`); розвести їх файлами означало б розвести й правила, на яких
вони обидві тримаються, — а правило, яке живе у двох місцях, розходиться.

Тексти повідомлень — не тут: прохід лишає рядок із типом і `event_key`, а що
саме з нього прочитають канали, вирішує рівень доставки.

## CRUD (`WatchService`)

**Ліміт активних стежень — потарифний** і читається з полиці власника
(`PlanLimits.resolve()`, `app/services/plans.py`), а не з глобального
`settings.max_active_watches_per_user`, який лишився **стелею платної полиці**.
Полицю сервіс дістає сам, за `user_id` (`_limits_for()`), тому сигнатури не
змінилися жодною — рівно як це зробили фільтри.

Головне правило те саме, що у `app/services/filters.py`: **жоден метод не
приймає просто `watch_id`** — лише пару `(user_id, watch_id)`, і власник
входить у `WHERE` кожного запиту, а не перевіряється `if`-ом після вибірки.
Забути умову в `WHERE` помітно одразу (тест червоний), забути перевірку
після — ні. Чуже стеження дає **404, а не 403**: 403 підтверджує, що об'єкт
існує, і дозволяє перебором дізнатися, за чим стежить сусід.

**Створення — єдиний метод тут, який ходить у чужий API.** Ланцюжок такий:
розібрати посилання (офлайн, `app/olx/links.py`) → спитати OLX, чи оголошення
живе (`check_offer`) → записати оголошення через `ListingStore` → створити
рядок. Обійти похід в OLX неможливо: без нього ми не знаємо ні `listing_id`
(колонка NOT NULL), ні того, чи є за чим стежити взагалі. Тому «файл-оупен»,
яким довідники й denylist рятуються від недоступного OLX, тут не працює —
натомість недоступність чужого API стає чесним **503** (`WatchOlxUnavailableError`).

🔴 **Дубль ловиться `IntegrityError` на `uq_listing_watches_user_listing`, а не
перевіркою «спочатку SELECT, потім INSERT».** Два паралельні запити з тим
самим посиланням пройшли б таку перевірку обидва — і другий упав би вже
неконтрольованим 500. Індекс — єдине місце, де ця умова справді тримається,
тож саме його конфлікт і перекладається в 409.

## Прохід перевірки (`WatchChecker`)

Прохід ходить в OLX по одному запиту на стеження й веде його машиною станів.

**Чому окремий прохід, а не гілка в `track_known_listings`.** Дві причини, і
обидві тверді. По-перше, трекер **ніколи не перевіряє зняте**:
`select_tracking_candidates` має `status != REMOVED`, а вся відстрочка — це саме
про перевірку знятого. По-друге, у трекера власний бюджет із пріоритетами й
сходинками за віком оголошення; період стеження обирає людина, і в чужій черзі
воно легко заморилося б.

### Машина станів

| Звідки | Подія | Куди | Сповіщення |
|---|---|---|---|
| `active` | 200 | `active`, поля оновлені | події з діфа |
| `active` | 410 | `gone`, `removed_at = now()` | `listing_removed` |
| `gone` | 200 | `active`, `removed_at = NULL` | `listing_restored` |
| `gone` | минув `REMOVED_GRACE_PERIOD` | `deleted` | — |
| будь-який | 404 | без змін | — |
| `deleted` | — | термінальний, не перевіряється ніколи | — |

**Перехід у `deleted` перевіряється ДО запиту в OLX**, а не після: інакше
кожне стеження, яке й так закривається, забрало б із собою один запит.

**На переході в `deleted` сповіщення немає** — людині вже написали «знято», а
«остаточно знято» це не новина, а друге повідомлення про те саме.

**404 стану не міняє** — це наскрізна доктрина репозиторію (`app/models/
listing_watch.py`, `app/services/tracking.py`): 410 означає «оголошення точно
було і зникло», 404 — «id не резолвиться», і з другого не випливає нічого.
Відстрочку запускає тільки 410. Той самий поділ тримає і створення стеження:
410 дає `watch_listing_gone`, 404 — `watch_listing_not_found`.

### Цільова ціна

«Скажи, коли впаде нижче 20 000 ₴» — це `listing_watches.target_price` разом із
власною валютою. Поріг **глушить події, а не породжує їх**: подія `price_change`
складається тими самими правилами, що й завжди, а поріг лише вирішує, чи варто
про неї писати (`within_target()`). Порожній поріг не глушить нічого, тобто
стеження без нього поводиться біт у біт як до появи поля.

Помилка тут іде в бік повідомлення: непорівнянне (ціну прибрали, валюту
перевиставили) поріг пропускає. Це протилежно до порогів фільтра
(`app/services/price_drop.py`), і причина та сама, з якої стеження взагалі
окрема сутність — про одне обране руками оголошення краще сказати зайве, ніж
промовчати.

### Графік у відстрочці

Відстрочка триває **два тижні** (`REMOVED_GRACE_PERIOD`, значення — в
`Settings.watch_removed_grace_period_seconds`), і крок перевірки в ній **росте**.

Поки стеження в `gone`, обраний людиною період більше не орієнтир: добовий дав
би одну перевірку за перші дві доби й майже напевно прогавив би відновлення.
Але й фіксована година, яка обґрунтовувала себе за добової відстрочки («це
щонайбільше 24 запити на одне зняття»), на двох тижнях коштувала б 335 — а
частка успішних походів в OLX і є та метрика, заради якої існував увесь М0
(`docs/roadmap.md`, розділ 0, факт 4).

Тому крок задають сходинки за віком зняття (`WATCH_GRACE_STEPS`): перша доба —
година, до кінця тижня — 6 годин, другий тиждень — доба. Разом **54 запити** за
повну відстрочку замість 335, і **перша доба лишається такою самою, як була**:
23 запити, рівно стільки, скільки коштувала вся стара добова відстрочка, тож
оголошення, зняте «на паузу» і повернене того ж дня, помічається так само
швидко. Точне число рахує `grace_request_count()`, і на нього є тест.

⚠️ Обраний людиною період лишається **нижньою межею**: крок — це
`max(період людини, сходинка)` (`grace_check_interval()`). Той, хто поставив
добу, не почне отримувати погодинні перевірки тільки тому, що оголошення зняли.
Зворотний бік: обраний період, частіший за сходинку, у відстрочці до неї
сповільнюється — там це докладно розписано.

### Ввічливість до OLX

Один запит на стеження — та сама ціна, що в трекінгу, і ті самі обмежувачі:
спільний `OlxRequestSlot` (береться **на кожен запит окремо**, а не на весь
прохід), бюджет проходу (`WATCH_CHECK_BATCH_SIZE`), лок на прохід (у задачі), а
403 (`OlxBlockedError`) зупиняє весь прохід — це стосується воркера, а не
одного оголошення.

⚠️ **`ListingCheckCooldown` — той самий, що читає трекер.** Стеження й трекінг
дивляться на ті самі `listings`, і без спільної паузи за одне оголошення ми
платили б двічі: раз стеженням, раз трекером.

`last_checked_at` зсувається **й після невдачі** — інакше зламане стеження
крутилося б у нескінченному циклі (те саме правило, що у фільтрів).
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import Row, Select, case, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import LateralFromClause

from app.core.config import settings
from app.core.errors import (
    ConflictError,
    ErrorDetail,
    NotFoundError,
    ServiceUnavailableError,
    ValidationError,
)
from app.models import (
    REMOVED_GRACE_PERIOD,
    Listing,
    ListingPhoto,
    ListingWatch,
    Notification,
    NotificationType,
    User,
    WatchStatus,
)
from app.models.user import DEFAULT_PLAN
from app.notifications import Price, prices_comparable
from app.olx import (
    Offer,
    OfferCheck,
    OfferLiveness,
    OlxBlockedError,
    OlxError,
    parse_offer_id,
    render_photo_url,
)
from app.schemas.watch import (
    CARD_PHOTO_SIZE,
    DEFAULT_CHECK_INTERVAL,
    WatchCreate,
    WatchListing,
    WatchRead,
    WatchUpdate,
)
from app.services.listings import ListingStore, StoredListing, listing_is_visible
from app.services.plans import PlanLimits
from app.services.price_drop import ARROW
from app.services.tracking import CheckCooldown, OfferChecker, RequestGate

logger = logging.getLogger(__name__)


# ───────────────────────────── CRUD стежень ─────────────────────────────


#: Ім'я унікального індексу `(user_id, listing_id)`. Звіряємося саме з ним, а
#: не з будь-яким `IntegrityError`: порушення FK чи `CHECK` — це інша помилка,
#: і видавати за неї 409 «ви вже стежите» означало б збрехати.
_UNIQUE_INDEX: str = "uq_listing_watches_user_listing"


class WatchNotFoundError(NotFoundError):
    """Стеження немає — або воно чуже. Ззовні ці випадки нерозрізненні."""

    code = "watch_not_found"
    message = "Стеження не знайдено"


class WatchListingNotVisibleError(NotFoundError):
    """Оголошення, за яким просять стежити, до цієї людини не доходило.

    Окремий код від `watch_not_found`, хоч обидва й 404: тут не знайдено
    **оголошення**, а не стеження, і повідомлення мусить казати саме це —
    інакше UI, який щойно надіслав `listing_id` з видимої картки, підказав би
    людині шукати неіснуюче стеження.

    404, а не 403, з наскрізної причини проєкту: 403 підтвердив би, що
    оголошення з таким id існує.
    """

    code = "watch_listing_not_visible"
    message = "Оголошення не знайдено — воно не приходило до вас ні фільтром, ні стеженням"


class WatchLimitError(ConflictError):
    """Вичерпано ліміт одночасно активних стежень.

    ⚠️ **Число ліміту й назва полиці їдуть у `details` машиночитно**, а не лише
    всередині речення. Причина та сама, що в `WatchAlreadyExistsError`: клієнту
    треба не переказати текст, а **прийняти рішення** — на `free` доречно
    показати, що є ширша полиця, на `paid` такої поради не існує взагалі, і
    єдина чесна порада там — звільнити слот. Витягати це регуляркою з
    українського речення означало б зав'язати поведінку UI на формулювання,
    яке будь-яка правка тексту тихо зламає.

    Ключі `limit` і `plan` — не поля тіла запиту (його в цій помилці немає), а
    той самий прийом «`field` називає, що саме лежить у `message`», яким уже
    користується `watch_already_exists`.
    """

    code = "watch_limit_reached"

    def __init__(self, limit: int, plan: str) -> None:
        self.limit = limit
        self.plan = plan
        super().__init__(
            f"Досягнуто ліміт активних стежень ({limit}). "
            "Призупиніть або видаліть якесь інше, щоб додати нове.",
            details=[
                ErrorDetail(field="limit", message=str(limit)),
                ErrorDetail(field="plan", message=plan),
            ],
        )


class WatchAlreadyExistsError(ConflictError):
    """За цим оголошенням користувач уже стежить.

    Id наявного стеження їде в `details` — щоб UI міг запропонувати «відкрити
    наявне» замість глухого кута «409, розбирайтеся самі». `field="watch_id"`
    тут не про поле тіла запиту (його там немає), а про те, **що саме** лежить
    у `message` деталі: конверт помилок іншого місця для машиночитної довідки
    не має, а заводити його заради одного випадку — дорожче.
    """

    code = "watch_already_exists"

    def __init__(self, watch_id: int) -> None:
        self.watch_id = watch_id
        super().__init__(
            "Ви вже стежите за цим оголошенням",
            details=[ErrorDetail(field="watch_id", message=str(watch_id))],
        )


class WatchListingGoneError(ConflictError):
    """OLX відповів 410: оголошення було і його зняли.

    Окремий код від `watch_listing_not_found` навмисно. 410 — це надійний
    сигнал «оголошення точно існувало і зникло», і людині треба сказати саме
    це: стежити вже ні за чим, а не «перевірте посилання».
    """

    code = "watch_listing_gone"
    message = "Оголошення вже зняте з публікації — стежити за ним немає сенсу"


class WatchListingNotFoundError(ConflictError):
    """OLX відповів 404: такого id він не знає.

    Це **не** те саме, що 410 (наскрізна доктрина репозиторію, див.
    `app/services/tracking.py` і §7 розвідки): з 404 не випливає, що
    оголошення колись існувало. Найімовірніша причина з боку людини — не
    «зняли», а помилка в посиланні, і повідомлення каже саме це.
    """

    code = "watch_listing_not_found"
    message = "OLX не знає такого оголошення — перевірте посилання"


class WatchDeletedError(ConflictError):
    """Спроба переналаштувати стеження, оголошення якого зникло назавжди."""

    code = "watch_deleted"
    message = (
        "Оголошення зникло назавжди — налаштування цього стеження вже ні на що не впливають. "
        "Його можна лише призупинити або видалити."
    )


class WatchSilentError(ConflictError):
    """Після оновлення не лишилося жодного увімкненого типу сповіщень."""

    code = "watch_no_notifications"
    message = "Лишіть увімкненим хоча б один тип сповіщень — інакше стеження нічого не повідомить"


class WatchTargetPriceError(ValidationError):
    """Цільова ціна для оголошення, у якого ціни немає взагалі.

    Вакансії й «віддам даром» приходять з OLX без ціни й без валюти, а поріг
    без валюти порівнювати нема з чим — його довелося б або зберігати
    непорівнянним (тобто мовчки недіючим), або вигадати йому валюту. Обидва
    варіанти гірші за чесну відмову: налаштування, яке нічого не робить, людина
    виявляє не одразу, а через тиждень мовчання.

    Саме 422, а не 409: людина може прибрати число з поля й зберегти стеження —
    це помилка вводу, а не глухий кут стану.
    """

    code = "watch_target_price_no_currency"
    message = (
        "У цього оголошення немає ціни — порівнювати цільову ціну нема з чим. "
        "Приберіть її або стежте за оголошенням без порога."
    )


class WatchOlxUnavailableError(ServiceUnavailableError):
    """OLX не відповів, а без нього створити стеження неможливо.

    Саме 503, а не 500: наш код справний, мовчить чужий API — і повторити за
    хвилину справді має сенс. І не «створимо наосліп»: `listing_id` — NOT NULL,
    тобто без відповіді OLX писати в базу просто нічого.
    """

    code = "watch_olx_unavailable"
    message = "OLX зараз не відповідає — не вдалося перевірити оголошення. Спробуйте за хвилину."


class WatchService:
    """Стеження в межах одного користувача.

    `olx` — це `OfferChecker` (протокол із `app/services/tracking.py`), а не
    конкретний `OlxClient`: у тестах на його місце стає підставний клієнт, і
    жоден тест CRUD не ходить у справжній OLX.
    """

    def __init__(self, session: AsyncSession, olx: OfferChecker) -> None:
        self._session = session
        self._olx = olx
        self._listings = ListingStore(session)

    # ──────────────────────────── читання ────────────────────────────

    async def list_for_user(self, user_id: int) -> list[WatchRead]:
        """Усі стеження користувача зі зрізом оголошення, найновіші згори.

        **Один запит на сторінку, а не один на рядок.** Оголошення приїжджає
        звичайним `JOIN` (`listing_id` — NOT NULL), а перше фото — `LEFT JOIN
        LATERAL … ORDER BY position LIMIT 1`, тим самим прийомом, що й в
        історії сповіщень (`app/services/notifications.py`): один індексний
        пошук на рядок замість другого запиту й без розмноження рядків, яке
        дав би звичайний join по фото.

        Пагінації немає навмисно — та сама логіка, що в `GET /filters`:
        кількість обмежена лімітом, тож повний список — один невеликий запит.
        """
        rows = await self._session.execute(
            _watch_query()
            .where(ListingWatch.user_id == user_id)
            # id як другий ключ: стеження, створені в одній транзакції, мають
            # однаковий `created_at` (`now()` — час початку транзакції).
            .order_by(ListingWatch.created_at.desc(), ListingWatch.id.desc())
        )
        return [_to_read(row) for row in rows]

    async def get_owned(self, user_id: int, watch_id: int) -> WatchRead:
        """Одне стеження користувача — зі зрізом оголошення, як і в списку."""
        row = (
            await self._session.execute(
                _watch_query().where(ListingWatch.id == watch_id, ListingWatch.user_id == user_id)
            )
        ).first()
        if row is None:
            raise WatchNotFoundError
        return _to_read(row)

    # ──────────────────────────── створення ────────────────────────────

    async def create(self, user_id: int, data: WatchCreate) -> WatchRead:
        """Розібрати посилання, перевірити оголошення в OLX і завести стеження.

        Порядок кроків не випадковий: спершу **безкоштовні** перевірки (розбір
        посилання, ліміт), і лише потім похід у чужий API. Інакше вичерпаний
        ліміт усе одно коштував би запиту в OLX — тобто ендпоінт залишався б
        способом ганяти чужий сервіс і після того, як ми відмовилися.

        `parse_offer_id` кидає підкласи `OlxLinkError` — кожен зі своїм `code`;
        у 422 їх перекладає HTTP-шар (`app/api/routes/watches.py`), бо це
        помилки **вводу людини**, а не стану ресурсу.

        Валюту цільової ціни ставить сервіс, а не клієнт: у форми її взяти
        нізвідки, крім самого оголошення, а зайве поле у вводі — це зайвий
        спосіб помилитися. Тому «нижче 20 000» означає «нижче 20 000 у валюті
        цього оголошення на момент, коли поріг задали».
        """
        olx_id = parse_offer_id(data.url)
        await self._ensure_slot(user_id)

        listing_id = await self._resolve_listing(olx_id)
        return await self._insert(
            user_id,
            listing_id,
            check_interval_seconds=data.check_interval_seconds,
            notify_price=data.notify_price,
            notify_content=data.notify_content,
            notify_removed=data.notify_removed,
            target_price=data.target_price,
        )

    async def create_for_listing(self, user_id: int, listing_id: int) -> WatchRead:
        """Завести стеження за оголошенням, яке в нашій базі **вже є**.

        Це «додати в обране» зі стрічки фільтра й з історії сповіщень: людина
        бачить картку, тисне позначку — і оголошення переїжджає в стеження.
        Форми тут немає взагалі, тому й налаштувань немає: період і всі три
        прапорці лишаються дефолтними (`WatchCreate`), а цільової ціни —
        жодної. Хто захоче інше, відкриє стеження й відредагує його; вимагати
        форму на кліку по позначці означало б перетворити один рух на діалог.

        🔴 **В OLX цей шлях не ходить — і це головна відмінність від
        `create()`.** Там посилання приносить людина, і `listing_id` узяти
        нізвідки, крім живої відповіді OLX. Тут оголошення вже лежить у
        `listings`: його приніс воркер фільтра або воно вже фігурує в історії.
        Другий похід у чужий API нічого б не додав (свіжість оголошення й так
        підтримує трекер), зате зробив би кожен клік по позначці платним
        запитом до OLX — і саме тому цей маршрут, на відміну від `POST
        /watches`, не потребує обмеження за частотою.

        Наслідок, який варто назвати вголос: **зняте оголошення тут стежити
        можна**, хоч `create()` таке й відхиляє (`watch_listing_gone`). Там
        відмова доречна — людина щойно вставила посилання й помилилася; тут
        вона тисне позначку на картці, яка вже підписана «знято з продажу», і
        стеження за нею — цілком осмислена дія: notify_removed сповістить,
        якщо оголошення повернеться.

        Оголошення, якого людина не бачить (не знайшов жоден її фільтр і вона
        за ним не стежить), дає **404** — те саме правило, що в
        `GET /listings/{id}/price-benchmark`: id сам по собі нічого не
        відкриває.
        """
        await self._ensure_visible(user_id, listing_id)
        await self._ensure_slot(user_id)
        return await self._insert(user_id, listing_id)

    async def delete_for_listing(self, user_id: int, listing_id: int) -> None:
        """Прибрати з обраного: зняти стеження за цим оголошенням.

        Парна дія до `create_for_listing()` — і навмисно **за `listing_id`**, а
        не за `watch_id`. Картка у стрічці фільтра знає, яке це оголошення;
        змушувати її спершу шукати id стеження означало б додати запит рівно
        заради того, щоб назвати те саме іншим числом.

        Стеження немає — **404** (`watch_not_found`), як і в `DELETE
        /watches/{watch_id}`. Мовчазне 204 на «нема чого знімати» виглядало б
        однаково з успіхом, і UI, який щойно програв гонку з іншою вкладкою, не
        відрізнив би одне від одного.
        """
        watch = await self._session.scalar(
            select(ListingWatch).where(
                ListingWatch.user_id == user_id, ListingWatch.listing_id == listing_id
            )
        )
        if watch is None:
            raise WatchNotFoundError
        watch_id = watch.id
        await self._session.delete(watch)
        await self._session.commit()
        logger.info(
            "Видалено стеження id=%s з картки оголошення (user_id=%s, listing_id=%s)",
            watch_id,
            user_id,
            listing_id,
        )

    async def _insert(
        self,
        user_id: int,
        listing_id: int,
        *,
        check_interval_seconds: int = DEFAULT_CHECK_INTERVAL,
        notify_price: bool = True,
        notify_content: bool = True,
        notify_removed: bool = True,
        target_price: Decimal | None = None,
    ) -> WatchRead:
        """Сам рядок стеження — спільний хвіст обох способів його завести.

        Дублікат ловиться `IntegrityError` на `uq_listing_watches_user_listing`,
        а не перевіркою «спочатку SELECT, потім INSERT»: два паралельні запити
        пройшли б таку перевірку обидва, і другий упав би вже неконтрольованим
        500.
        """
        watch = ListingWatch(
            user_id=user_id,
            listing_id=listing_id,
            check_interval_seconds=check_interval_seconds,
            notify_price=notify_price,
            notify_content=notify_content,
            notify_removed=notify_removed,
            target_price=target_price,
            target_currency=await self._target_currency(listing_id, target_price),
        )
        self._session.add(watch)
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            if _UNIQUE_INDEX not in str(exc.orig):
                raise
            raise WatchAlreadyExistsError(await self._existing_id(user_id, listing_id)) from exc

        await self._session.refresh(watch)
        logger.info(
            "Створено стеження id=%s (user_id=%s, listing_id=%s)", watch.id, user_id, listing_id
        )
        return await self.get_owned(user_id, watch.id)

    async def _ensure_visible(self, user_id: int, listing_id: int) -> None:
        """Чи дійшло це оголошення до людини хоч одним зі шляхів.

        Той самий доказ видимості, що й у бенчмарку ціни
        (`app/services/price_benchmark.py`), і навмисно спільна функція, а не
        друга копія умови: правило «своє — це знайдене моїм фільтром або те, за
        чим я стежу» мусить лишатися одним, інакше два маршрути про одне й те
        саме оголошення почнуть відповідати по-різному.
        """
        if not await self._session.scalar(select(listing_is_visible(user_id, listing_id))):
            raise WatchListingNotVisibleError

    async def _resolve_listing(self, olx_id: int) -> int:
        """Спитати OLX про оголошення й повернути `listings.id`.

        Три наслідки `check_offer`, і кожен свій: живе — записуємо й стежимо;
        410 — відмова з кодом «вже зняте»; 404 — відмова з кодом «такого
        немає». Помилка спілкування з OLX — 503, бо без відповіді нам просто
        нічого писати в NOT NULL `listing_id`.
        """
        try:
            check: OfferCheck = await self._olx.check_offer(olx_id)
        except OlxBlockedError as exc:
            # 403 від WAF — це не про конкретне оголошення, а про весь наш
            # доступ до OLX; людині все одно лишається «спробуйте пізніше».
            logger.error("Створення стеження: OLX заблокував запит (403). %s", exc)
            raise WatchOlxUnavailableError from exc
        except OlxError as exc:
            logger.warning(
                "Створення стеження: перевірка оголошення %s не вдалася. %s", olx_id, exc
            )
            raise WatchOlxUnavailableError from exc

        match check.liveness:
            case OfferLiveness.GONE:
                raise WatchListingGoneError
            case OfferLiveness.UNKNOWN:
                raise WatchListingNotFoundError

        offer = check.offer
        if offer is None:  # pragma: no cover — ACTIVE завжди з тілом
            raise WatchOlxUnavailableError
        stored = await self._listings.save_many([offer])
        await self._session.commit()
        return stored[0].listing_id

    async def _existing_id(self, user_id: int, listing_id: int) -> int:
        """Id стеження, з яким щойно стався конфлікт, — для `details` у 409."""
        watch_id = await self._session.scalar(
            select(ListingWatch.id).where(
                ListingWatch.user_id == user_id, ListingWatch.listing_id == listing_id
            )
        )
        if watch_id is None:  # pragma: no cover — конфлікт означає, що рядок є
            raise WatchNotFoundError
        return int(watch_id)

    # ──────────────────────────── зміна ────────────────────────────

    async def update(self, user_id: int, watch_id: int, data: WatchUpdate) -> WatchRead:
        """Часткове оновлення: період, три прапорці, `is_active`.

        **`PATCH` на стеження зі статусом `deleted` приймається — але тільки
        те, що має сенс.** Рішення тут таке: `is_active` міняти можна, решту —
        ні (**409**, код `watch_deleted`).

        Обґрунтування. `deleted` означає, що оголошення зникло **назавжди**:
        410 від OLX, відстрочка в добу минула, повертатися нема чому. Міняти
        такому стеженню період перевірки — безглуздя: перевірок більше не
        буде ніколи (індекс воркера `ix_listing_watches_due` цей рядок навіть
        не бачить), і мовчазне «ок» створювало б враження, що налаштування
        працює. Але глуха відмова на спробу **вимкнути** стеження була б
        гіршою: людина хоче прибрати мертвий рядок з-перед очей, і єдине, що
        їй лишалося б, — видалити його разом з історією. Тому `is_active`
        (і тільки він) лишається доступним завжди.

        Той самий інваріант «хоч один прапорець увімкнений» тримає `CHECK` у
        БД; перевіряємо його й тут, щоб віддати 422 замість 500 від бази.
        """
        watch = await self._owned_row(user_id, watch_id)
        changes = data.changes()
        if not changes:
            return await self.get_owned(user_id, watch_id)

        if watch.status is WatchStatus.DELETED and set(changes) - {"is_active"}:
            raise WatchDeletedError

        # Валюта порога — не поле клієнта, а наслідок його числа (див. `create`).
        # Тому вона додається сюди, а не приходить у `changes`, і йде разом із
        # ним однією транзакцією: інакше `CHECK` «обидві або жодної» ловив би
        # проміжний стан.
        if "target_price" in changes:
            target_price = changes["target_price"]
            assert target_price is None or isinstance(target_price, Decimal)
            changes["target_currency"] = await self._target_currency(watch.listing_id, target_price)

        # ⚠️ Перевіряємо **до** присвоєння, а не після. Виняток, кинутий уже
        # після `setattr`, лишив би на об'єкті брудні атрибути: рядок живе в
        # identity map сесії, і найближчий чужий `commit()` тихо записав би
        # зміну, яку ми щойно відхилили. Тому результат рахуємо на значеннях,
        # а до самого об'єкта не торкаємося, поки він не пройшов перевірку.
        notify = {
            field: changes.get(field, getattr(watch, field))
            for field in ("notify_price", "notify_content", "notify_removed")
        }
        if not any(notify.values()):
            raise WatchSilentError

        # Ввімкнення призупиненого стеження займає слот, тож і перевіряється як
        # створення — інакше «призупинити → створити нове → ввімкнути назад» був
        # би обхідним шляхом повз полицю. Умова саме `було вимкнене → стає
        # ввімкненим`, а не просто `is_active`: інакше редагування вже активного
        # стеження впиралося б у власний же слот (той самий доказ, що у фільтрів,
        # `FilterService.update()`).
        if changes.get("is_active") and not watch.is_active:
            await self._ensure_slot(user_id)

        for field, value in changes.items():
            setattr(watch, field, value)

        await self._session.commit()
        return await self.get_owned(user_id, watch_id)

    async def delete(self, user_id: int, watch_id: int) -> None:
        """Видалити стеження разом з його сповіщеннями (FK CASCADE).

        Саме оголошення (`listings`) не чіпається: воно спільне для сервісу, і
        за ним цілком можуть стежити інші люди.
        """
        watch = await self._owned_row(user_id, watch_id)
        await self._session.delete(watch)
        await self._session.commit()
        logger.info("Видалено стеження id=%s (user_id=%s)", watch_id, user_id)

    # ──────────────────────────── допоміжне ────────────────────────────

    async def _target_currency(self, listing_id: int, target_price: Decimal | None) -> str | None:
        """Валюта цільової ціни: та, що зараз в оголошення. `None` — порога немає.

        Валюта береться **в момент запису**, а не читається щоразу з
        оголошення. Різниця з'являється рівно тоді, коли продавець перевиставляє
        ціну в іншій валюті: із записаною валютою «нижче 20 000 ₴» лишається
        порівнянням у гривнях і просто перестає збігатися з новою ціною, а без
        неї те саме число мовчки перетворилося б на «нижче 20 000 $».
        """
        if target_price is None:
            return None
        currency = await self._session.scalar(
            select(Listing.currency).where(Listing.id == listing_id)
        )
        if currency is None:
            raise WatchTargetPriceError
        return str(currency)

    async def _owned_row(self, user_id: int, watch_id: int) -> ListingWatch:
        """Сам рядок (не схема) для зміни й видалення. Власник — у `WHERE`."""
        watch = await self._session.scalar(
            select(ListingWatch).where(ListingWatch.id == watch_id, ListingWatch.user_id == user_id)
        )
        if watch is None:
            raise WatchNotFoundError
        return watch

    async def count_active(self, user_id: int) -> int:
        """Скільки активних стежень зараз у користувача."""
        total = await self._session.scalar(
            select(func.count())
            .select_from(ListingWatch)
            .where(ListingWatch.user_id == user_id, ListingWatch.is_active.is_(True))
        )
        return int(total or 0)

    async def _plan_of(self, user_id: int) -> str:
        """Назва полиці власника — рядком, як вона лежить у колонці.

        Копія `FilterService._limits_for()` за формою й за причинами: окремий
        запит саме за колонкою `plan`, а не `select(User)`, бо сервісу потрібне
        одне поле, а тягнути весь рядок означало б покласти користувача в
        identity map сесії й потім гадати, свіжий він там чи ні.

        `None` (користувача не існує) розбирати окремо не треба: сюди ходять
        лише з-під автентифікації, а `resolve()` на невідомому значенні
        fail-open повертає `paid`, тобто «як досі».
        """
        plan = await self._session.scalar(select(User.plan).where(User.id == user_id))
        return str(plan or DEFAULT_PLAN)

    async def _limits_for(self, user_id: int) -> PlanLimits:
        """Числа полиці, на якій сидить власник."""
        return PlanLimits.resolve(await self._plan_of(user_id))

    async def _ensure_slot(self, user_id: int) -> None:
        # Полиця читається одним запитом і використовується двічі: для числа
        # ліміту й для `details` відмови. Другий `SELECT plan` заради тексту
        # помилки був би зайвим походом у базу на кожному вичерпаному ліміті.
        plan = await self._plan_of(user_id)
        limit = PlanLimits.resolve(plan).max_active_watches
        if await self.count_active(user_id) >= limit:
            raise WatchLimitError(limit, plan)


# ─────────────────────────────── запит ───────────────────────────────


def _first_photo() -> LateralFromClause:
    """Перше фото оголошення — один рядок по індексу позицій.

    Той самий прийом, що в `app/services/notifications.py`: `LEFT JOIN LATERAL`
    замість другого запиту або звичайного join-а по фото (той розмножив би
    рядок стеження на кількість фотографій).
    """
    return (
        select(ListingPhoto.url.label("url"))
        .where(ListingPhoto.listing_id == ListingWatch.listing_id)
        .order_by(ListingPhoto.position)
        .limit(1)
        .lateral("first_photo")
    )


def _watch_query() -> Select[Any]:
    """Стеження + зріз оголошення + перше фото — одним запитом.

    ⚠️ Умови на власника тут навмисно **немає**: її додає кожен виклик сам
    (`user_id` у `WHERE`, а не `if` після вибірки). Функція лишається спільною
    формою запиту, а не місцем, де можна забути фільтр.
    """
    photo = _first_photo()
    return (
        select(
            ListingWatch.id,
            ListingWatch.check_interval_seconds,
            ListingWatch.notify_price,
            ListingWatch.notify_content,
            ListingWatch.notify_removed,
            ListingWatch.target_price,
            ListingWatch.target_currency,
            ListingWatch.is_active,
            ListingWatch.status,
            ListingWatch.removed_at,
            ListingWatch.last_checked_at,
            ListingWatch.created_at,
            ListingWatch.updated_at,
            Listing.id.label("listing_id"),
            Listing.olx_id,
            Listing.title,
            Listing.url,
            Listing.price,
            Listing.currency,
            Listing.status.label("listing_status"),
            photo.c.url.label("photo_template"),
        )
        # `join`, а не `outerjoin`: `listing_id` — NOT NULL, оголошення є завжди.
        .join(Listing, Listing.id == ListingWatch.listing_id)
        .outerjoin(photo, true())
    )


def _to_read(row: Row[Any]) -> WatchRead:
    return WatchRead(
        id=row.id,
        listing=WatchListing(
            id=row.listing_id,
            olx_id=row.olx_id,
            title=row.title,
            url=row.url,
            photo_url=(
                render_photo_url(row.photo_template, CARD_PHOTO_SIZE, CARD_PHOTO_SIZE)
                if row.photo_template
                else None
            ),
            price=row.price,
            currency=row.currency,
            status=row.listing_status,
        ),
        check_interval_seconds=row.check_interval_seconds,
        notify_price=row.notify_price,
        notify_content=row.notify_content,
        notify_removed=row.notify_removed,
        target_price=row.target_price,
        target_currency=row.target_currency,
        is_active=row.is_active,
        status=row.status,
        removed_at=row.removed_at,
        last_checked_at=row.last_checked_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


# ───────────────────────── прохід перевірки ─────────────────────────


#: Сходинки кроку перевірки у відстрочці (`gone`): `(з якого віку зняття, крок)`,
#: від найстаршої сходинки до наймолодшої. Читає їх `grace_check_interval()`.
#:
#: ⚠️ **Крок росте саме тому, що відстрочка довга.** Поки вона тривала добу,
#: фіксована година коштувала 23 запити на одне зняття — і цим
#: обґрунтовувалася. Двотижнева відстрочка з тією ж годиною коштувала б 335, а
#: частка успішних походів в OLX — це та сама метрика, заради якої існував увесь
#: М0 (`docs/roadmap.md`, розділ 0, факт 4: WAF — «наш рів і наша ж міна»).
#:
#: Сходинки підібрані під те, як насправді повертаються зняті оголошення:
#:
#: * **перша доба — година**, рівно як було. «Зняв на паузу й повернув того ж
#:   дня» — найчастіший випадок, і він має помічатися так само швидко, як
#:   раніше; жодної регресії для нього ця задача не вносить;
#: * **до кінця тижня — 6 годин.** Повернення на третій день не терміновіше за
#:   те, щоб дізнатися про нього до вечора;
#: * **другий тиждень — доба.** Тут ми вже не стежимо, а перевіряємо гіпотезу,
#:   що оголошення взагалі повернеться.
#:
#: Разом — **54 запити** за повні два тижні замість 335 (точне число рахує
#: `grace_request_count()`, і на нього є тест). Перша доба при цьому коштує
#: рівно стільки ж, скільки коштувала до подовження, — 23 запити.
WATCH_GRACE_STEPS: Final[tuple[tuple[timedelta, timedelta], ...]] = (
    (timedelta(days=7), timedelta(days=1)),
    (timedelta(days=1), timedelta(hours=6)),
    (timedelta(0), timedelta(hours=1)),
)

#: Найдрібніший крок відстрочки — тобто крок першої доби. Окремим іменем, бо
#: він же є стелею для періоду, обраного людиною: див. `grace_check_interval()`.
WATCH_GRACE_CHECK_INTERVAL: Final = WATCH_GRACE_STEPS[-1][1]

#: Скільки знаків хеша йде в `event_key` події `content_change`. 12 шістнадцяткових
#: знаків — 48 біт: випадковий збіг на масштабі сервісу неможливий, а ключ
#: лишається читабельним у логах і в таблиці.
_CONTENT_HASH_LENGTH: Final = 12

#: Стільки ж знаків після коми, скільки в `numeric(14,2)` і в `PriceDrop.event_key`:
#: інакше «550» і «550.00» дали б два різні ключі на одну зміну.
_SCALE: Final = Decimal("0.01")

#: Ціна, якої немає (вакансії й «віддам даром»), у ключі події. Порожній рядок
#: тут не годиться: `→27800.00 UAH` читається як зіпсований ключ, а `—→27800.00 UAH`
#: однозначно означає «ціни не було».
NO_PRICE: Final = "—"


@dataclass(frozen=True, slots=True)
class WatchTarget:
    """Стеження, якому пора на перевірку, і все, що для цього потрібно."""

    watch_id: int
    user_id: int
    listing_id: int
    olx_id: int
    status: WatchStatus
    removed_at: datetime | None
    check_interval_seconds: int
    notify_price: bool
    notify_content: bool
    notify_removed: bool
    target_price: Decimal | None = None
    target_currency: str | None = None

    @property
    def price_target(self) -> Price:
        """Цільова ціна як звичайна сторона порівняння.

        `Price` — той самий тип, яким користуються всі три канали
        (`app/notifications/events.py`). Порога немає → `amount is None`, тобто
        порівнювати нема з чим, і `within_target()` нічого не глушить.
        """
        return Price(amount=self.target_price, currency=self.target_currency)

    def grace_elapsed(self, now: datetime) -> timedelta:
        """Скільки минуло від зняття. Не у відстрочці — нуль.

        Це і є єдиний вхід сходинок: `grace_check_interval()` не знає ні про
        стеження, ні про базу — лише про «скільки минуло».
        """
        if self.status is not WatchStatus.GONE or self.removed_at is None:
            return timedelta(0)
        return now - _aware(self.removed_at)

    def check_interval_at(self, now: datetime) -> timedelta:
        """Через скільки це стеження варто перевіряти наступного разу.

        У відстрочці — власний крок, і він росте з віком зняття
        (`grace_check_interval()`); в `active` — рівно той, що обрала людина.
        """
        chosen = timedelta(seconds=self.check_interval_seconds)
        if self.status is WatchStatus.GONE:
            return grace_check_interval(chosen, self.grace_elapsed(now))
        return chosen

    def grace_expired(self, now: datetime) -> bool:
        """Чи минула відстрочка після зняття (`REMOVED_GRACE_PERIOD`, два тижні).

        `removed_at IS NULL` у стані `gone` — стан, якого не буває (мітку
        ставить той самий UPDATE, що й статус), але вигадувати за нього дату
        зникнення не можна: таке стеження просто перевіряється далі.
        """
        if self.status is not WatchStatus.GONE or self.removed_at is None:
            return False
        return now - _aware(self.removed_at) >= REMOVED_GRACE_PERIOD


@dataclass(frozen=True, slots=True)
class _Before:
    """Стан оголошення до проходу — рівно те, з чим порівнюємо."""

    title: str
    description: str | None
    price: Decimal | None
    currency: str | None


@dataclass(slots=True)
class WatchReport:
    """Підсумок проходу — те, що видно в логах і в result backend Celery."""

    #: Скільки запитів до OLX витрачено (успішних і ні) — головна цифра.
    checked: int = 0
    #: 200: оголошення живе (включно з тим, що повернулося з відстрочки).
    active: int = 0
    #: 410: стеження переведено в `gone`.
    removed: int = 0
    #: Повернулося з відстрочки: `gone` → `active`.
    restored: int = 0
    #: Закрито по відстрочці: `gone` → `deleted`. Запиту в OLX не коштує.
    deleted: int = 0
    #: 404: стан не змінено, відстрочка не запущена.
    unknown: int = 0
    #: Скільки подій створено — усіх типів стеження разом.
    events: int = 0
    #: Стежень, на яких запит або запис упав. Прохід від цього не зупиняється.
    errors: int = 0
    #: Чому прохід закінчився достроково: `busy` (слоти зайняті опитуванням)
    #: або `blocked` (403 від WAF — це стосується всього воркера, а не нас).
    stopped: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def grace_step(elapsed: timedelta) -> timedelta:
    """Крок відстрочки на її `elapsed`-ому годиннику — без огляду на людину.

    Чиста функція від одного числа: скільки минуло від зняття → як часто
    ходити. Сходинки — `WATCH_GRACE_STEPS`, там же й обгрунтування кожної.

    Від'ємний `elapsed` (годинник людини й БД розійшлися) читається як нуль:
    зняття, якого «ще не було», перевіряється найчастішим кроком, а не
    найрідшим — помилка тут іде в бік зайвого запиту, а не пропущеного
    відновлення.
    """
    for threshold, step in WATCH_GRACE_STEPS:
        if elapsed >= threshold:
            return step
    return WATCH_GRACE_STEPS[-1][1]  # pragma: no cover — остання сходинка це 0


def grace_check_interval(chosen: timedelta, elapsed: timedelta = timedelta(0)) -> timedelta:
    """Крок перевірки у відстрочці: `max(період людини, сходинка для elapsed)`.

    Дві частини, і обидві потрібні.

    **Сходинка** (`grace_step()`) задає темп: у відстрочці обраний людиною
    період більше не орієнтир — добовий дав би одну перевірку за перші дві доби
    й майже напевно прогавив би відновлення «на паузі».

    ⚠️ **Період людини лишається нижньою межею — і це `max`, а не `min`.** Той,
    хто поставив добу, не має почати отримувати погодинні перевірки тільки тому,
    що оголошення зняли: рідший період він обрав свідомо, і зняття — не привід
    ходити в OLX за нього частіше, ніж він просив.

    🔴 **Це свідома зміна поведінки, а не збереження старої.** До подовження
    відстрочки тут стояв `min(chosen, година)`, тобто добовий період у
    відстрочці **прискорювався** до погодинного. За добової відстрочки це
    коштувало щонайбільше 23 зайві запити на одне зняття й того вартувало; за
    двотижневої той самий `min` означав би, що людина з добовим періодом платить
    за відстрочку більше, ніж людина з погодинним, — і без жодного її вибору.

    Зворотний бік чесний і його треба знати: той, хто обрав період **частіший за
    сходинку** (15 або 30 хвилин), у відстрочці сповільнюється до сходинки —
    у першу добу до години. Раніше він отримував свої 30 хвилин. Ціна цього —
    затримка щонайбільше на одну сходинку в помітці відновлення; виграш — те, що
    двотижнева відстрочка взагалі можлива.

    `elapsed` за замовчуванням нульовий — тобто «щойно зняли», найчастіший крок.
    """
    return max(chosen, grace_step(elapsed))


def grace_request_count(period: timedelta, chosen: timedelta = timedelta(0)) -> int:
    """Скільки перевірок коштує повна відстрочка `period` — числом, а не на око.

    Модель проста й збігається з тим, що робить прохід: годинник іде від
    `removed_at`, на кожній позначці ми ходимо в OLX і зсуваємося на крок,
    порахований для **поточного** віку зняття (`grace_check_interval()`).
    Позначка рівно на межі відстрочки вже не рахується — на ній стеження
    закривається без запиту (`WatchChecker._close()`).

    Момент самого зняття (`elapsed == 0`) сюди не входить: той запит витрачено
    на те, щоб дізнатися про 410, а не на очікування повернення.

    Дефолтні сходинки з погодинним періодом дають на двох тижнях **54**: 23 за
    першу добу (стільки ж, скільки коштувала вся стара добова відстрочка), 24 за
    решту тижня і 7 за другий тиждень. Погодинний крок на всю відстрочку дав би
    335.
    """
    count = 0
    elapsed = grace_check_interval(chosen)
    while elapsed < period:
        count += 1
        elapsed += grace_check_interval(chosen, elapsed)
    return count


def content_event_key(title: str, description: str | None) -> str:
    """Ключ події `content_change` — короткий хеш нової пари (заголовок, опис).

    Хеш, а не самі тексти: опис буває на кілька кілобайт, а ключ лежить в
    індексі. Довжини частин у вхід хеша входять явно — інакше пара
    («ab», «c») і («a», «bc») дала б один ключ.

    Ключ детермінований і різний для різних текстів: правка, скасування правки
    і та сама правка вдруге дадуть відповідно новий ключ, старий і знову
    старий, тобто друга поява того самого тексту сповіщення не породить. Це
    свідомо: «опис повернувся до попереднього» — не новина.
    """
    body = description or ""
    payload = f"{len(title)}:{title}\n{len(body)}:{body}".encode()
    return hashlib.sha256(payload).hexdigest()[:_CONTENT_HASH_LENGTH]


def price_event_key(
    was: Decimal | None,
    now: Decimal | None,
    *,
    was_currency: str | None,
    currency: str | None,
) -> str:
    """Ключ події `price_change` — `було→стало ВАЛЮТА`.

    Формат той самий, що в `PriceDrop.event_key` (`app/services/price_drop.py`),
    і стрілка та сама: наступна задача парситиме обидва типи, і другого формату
    для того самого «було → стало» бути не має.

    ⚠️ **Зміна валюти.** 500 USD проти 500 UAH порівнювати немає чого — це вже
    сформульовано в `PriceDrop.between()`, і саме тому падінням ціни така зміна
    не вважається ніколи. Але **мовчки пропустити її теж не можна**: для
    людини, яка стежить за оголошенням, «продавець перевиставив ціну в іншій
    валюті» — це рівно те, заради чого вона стежить, і найчастіше ще й реальна
    зміна вартості.

    Тому подія створюється, а валюта переїжджає до **кожної** ціни окремо:
    `500.00 USD→500.00 UAH`. Коли валюта не змінилася, вона лишається одна на
    обидві ціни (`29500.00→27800.00 UAH`) — тобто формат `PriceDrop` збігається
    знак у знак, і той, хто його вже парсить, нічого не помітить. Розрізнити
    два випадки тривіально: у першому валюта є з обох боків стрілки.

    Ціни немає (вакансії, «віддам даром») — у ключі `—`, а не порожньо: інакше
    `→27800.00 UAH` читався б як зіпсований ключ.
    """
    if was_currency == currency:
        prices = f"{_amount(was)}{ARROW}{_amount(now)}"
        return f"{prices} {currency}" if currency else prices
    return f"{_side(was, was_currency)}{ARROW}{_side(now, currency)}"


def within_target(price: Price, target: Price) -> bool:
    """Чи вкладається ціна в цільову — і чи поріг узагалі має що сказати.

    `True` у двох випадках, і другий важливіший за перший.

    **Ціна не вища за цільову** — те, заради чого поріг задають. Саме `<=`, а не
    `<`: людина, яка написала «нижче 20 000», рівно за 20 000 купує, і мовчання
    на цій ціні вона сприйняла б як поламану фічу, а не як точність.

    **Порівнювати нема чого** — і тоді поріг **не глушить нічого**. Правило
    порівнянності одне на весь сервіс (`prices_comparable()` у
    `app/notifications/events.py`): обидві ціни на місці й валюта та сама. Під
    «нема чого» потрапляють три різні стани, і в жодному з них мовчати не можна:

    * порога немає взагалі — тоді стеження поводиться рівно як до появи цього
      поля, і це вимога сумісності, а не поблажка;
    * ціну прибрали («договірна») — сама по собі подія, за якою людина й
      стежить;
    * продавець перевиставив ціну в іншій валюті — теж подія, і в нас вона
      свідомо оброблена окремо (`price_event_key()`).

    Помилка тут іде в бік повідомлення, а не мовчання, і це протилежно до
    порогів фільтра (`app/services/price_drop.py`). Причина та сама, з якої
    стеження взагалі окрема сутність: фільтр показує видачу, і зайве
    повідомлення там — спам; стеження людина завела руками на **одне**
    оголошення, і зайве повідомлення там — щонайбільше зайвий рядок, тоді як
    пропущене означає, що фіча не працює.
    """
    if not prices_comparable(price, target):
        return True
    assert price.amount is not None and target.amount is not None
    return price.amount <= target.amount


async def select_due_watches(
    session: AsyncSession, *, limit: int, now: datetime | None = None
) -> list[WatchTarget]:
    """Стеження, яким пора: активні, живого користувача, з простроченим періодом.

    Чотири умови, і кожна прибирає окремий спосіб змарнувати запит:

    * `is_active` — призупинене стеження воркера не цікавить;
    * `status <> 'deleted'` — термінальний стан, оголошення не повернеться;
    * обидві умови на користувача — ті самі, що у `select_due_filter_ids`:
      деактивований сповіщень не отримує, а видалений (`deleted_at`) — тим
      більше, інакше м'яке видалення було б обіцянкою, а не фактом;
    * період минув. У відстрочці період власний (`grace_check_interval()`), і
      SQL знає про це так само, як Python: `GREATEST(період, сходинка за віком
      зняття)` для `gone`.

    Порядок — від найдавніше перевірених (`NULL` першими): якщо стежень більше,
    ніж бюджет проходу, першими підуть ті, хто чекає найдовше. `ListingWatch.id`
    другим ключем — щоб сторінки не перетасовувалися між запитами.

    Умови збігаються з частковим індексом `ix_listing_watches_due`.
    """
    # Сходинки відстрочки — той самий `WATCH_GRACE_STEPS`, тільки мовою SQL:
    # чим старіше зняття, тим рідший крок. Перелік читається звідти, а не
    # переписується числами, — інакше Python і Postgres розійшлися б у графіку
    # мовчки, і побачити це можна було б лише за витратами запитів.
    elapsed = func.now() - ListingWatch.removed_at
    grace_step_seconds = case(
        *(
            (elapsed >= func.make_interval(0, 0, 0, 0, 0, 0, _seconds(threshold)), _seconds(step))
            for threshold, step in WATCH_GRACE_STEPS
        ),
        else_=_seconds(WATCH_GRACE_CHECK_INTERVAL),
    )
    # ⚠️ `GREATEST`, а не `LEAST`: обраний людиною період лишається нижньою
    # межею й у відстрочці — див. `grace_check_interval()`. `removed_at IS NULL`
    # у `gone` не буває, але якби трапилось, `elapsed` став би NULL і жодна
    # сходинка не спрацювала б — тому `else_` дає найчастіший крок.
    step = func.greatest(ListingWatch.check_interval_seconds, grace_step_seconds)
    # У відстрочці крок свій, в решті станів — рівно той, що обрала людина.
    interval_seconds = case(
        (ListingWatch.status == WatchStatus.GONE, step),
        else_=ListingWatch.check_interval_seconds,
    )
    due_at = ListingWatch.last_checked_at + func.make_interval(0, 0, 0, 0, 0, 0, interval_seconds)
    statement = (
        select(
            ListingWatch.id,
            ListingWatch.user_id,
            ListingWatch.listing_id,
            Listing.olx_id,
            ListingWatch.status,
            ListingWatch.removed_at,
            ListingWatch.check_interval_seconds,
            ListingWatch.notify_price,
            ListingWatch.notify_content,
            ListingWatch.notify_removed,
            ListingWatch.target_price,
            ListingWatch.target_currency,
        )
        .join(Listing, Listing.id == ListingWatch.listing_id)
        .join(User, User.id == ListingWatch.user_id)
        .where(
            ListingWatch.is_active.is_(True),
            ListingWatch.status != WatchStatus.DELETED,
            User.is_active.is_(True),
            User.deleted_at.is_(None),
            or_(ListingWatch.last_checked_at.is_(None), due_at <= (now or func.now())),
        )
        .order_by(ListingWatch.last_checked_at.asc().nulls_first(), ListingWatch.id)
        .limit(limit)
    )
    return [
        WatchTarget(
            watch_id=row.id,
            user_id=row.user_id,
            listing_id=row.listing_id,
            olx_id=row.olx_id,
            status=row.status,
            removed_at=row.removed_at,
            check_interval_seconds=row.check_interval_seconds,
            notify_price=row.notify_price,
            notify_content=row.notify_content,
            notify_removed=row.notify_removed,
            target_price=row.target_price,
            target_currency=row.target_currency,
        )
        for row in await session.execute(statement)
    ]


class WatchChecker:
    """Один прохід перевірки стежень: пачка стежень, по запиту на кожне.

    Лок на прохід і клієнт до OLX живуть у Celery-задачі
    (`app/tasks/watches.py`) — тут лише логіка, тож її можна ганяти в тестах
    проти справжньої БД. `gate` і `cooldown` навмисно необов'язкові: без них
    прохід перевіряє все, що вибрав, і саме так його зручно тестувати; у проді
    задача передає обидва.
    """

    def __init__(
        self,
        session: AsyncSession,
        olx: OfferChecker,
        *,
        gate: RequestGate | None = None,
        cooldown: CheckCooldown | None = None,
    ) -> None:
        self._session = session
        self._olx = olx
        self._gate = gate
        self._cooldown = cooldown
        self._listings = ListingStore(session)
        self._before: dict[int, _Before] = {}

    async def run(self, *, budget: int | None = None) -> WatchReport:
        """Перевірити до `budget` стежень. Бюджет — це і є ціна проходу."""
        limit = settings.watch_check_batch_size if budget is None else budget
        report = WatchReport()
        if limit < 1:
            return report

        targets = await select_due_watches(self._session, limit=limit)
        if not targets:
            logger.debug("Стеження: перевіряти нічого — усім ще не час")
            return report

        for target in targets:
            if not await self._check_one(target, report):
                break

        logger.info(
            "Стеження: запитів=%s, активних=%s, знято=%s, відновлено=%s, закрито=%s, "
            "невідомих=%s, подій=%s, помилок=%s%s",
            report.checked,
            report.active,
            report.removed,
            report.restored,
            report.deleted,
            report.unknown,
            report.events,
            report.errors,
            f", прохід зупинено ({report.stopped})" if report.stopped else "",
        )
        return report

    # ──────────────────────────── одна перевірка ────────────────────────────

    async def _check_one(self, target: WatchTarget, report: WatchReport) -> bool:
        """Перевірити одне стеження. `False` — прохід треба зупинити."""
        now = datetime.now(UTC)
        # ⚠️ Закриття по відстрочці — ДО запиту в OLX: стеження, яке й так
        # закривається, не має забирати з собою запит.
        if target.grace_expired(now):
            await self._close(target, report)
            return True

        if self._gate is not None and not await self._gate.acquire():
            # Слоти зайняті опитуванням фільтрів, і воно важливіше: знаходить
            # нове, а не уточнює вже обране. Решта дочекається наступного проходу.
            logger.info("Слотів запитів до OLX немає — решту стежень перевіримо наступного разу")
            report.stopped = "busy"
            return False

        check: OfferCheck | None = None
        try:
            check = await self._olx.check_offer(target.olx_id)
        except OlxBlockedError as exc:
            # 403 стосується не одного оголошення, а всього воркера — довбати
            # OLX рештою пачки після цього не можна.
            logger.error("Прохід стежень зупинено: OLX заблокував запит (403). %s", exc)
            report.checked += 1
            report.errors += 1
            report.stopped = "blocked"
            await self._touch(target)
            return False
        except OlxError as exc:
            # Збій на одному стеженні не зриває прохід: решта перевіряється
            # незалежно.
            logger.warning("Стеження %s: перевірка не вдалася. %s", target.watch_id, exc)
            report.errors += 1
        finally:
            # Слот тримається рівно на час запиту — не на весь прохід.
            if self._gate is not None:
                await self._gate.release()

        report.checked += 1
        if check is not None:
            try:
                await self._apply(target, check, report)
            except SQLAlchemyError:
                # Відповідь OLX неофіційна: одне стеження з несподіваним полем
                # не має валити весь прохід. Відкат обов'язковий — інакше
                # транзакція лишиться в стані abort і решта проходу теж не
                # запишеться.
                logger.exception("Стеження %s: не вдалося записати стан", target.watch_id)
                await self._session.rollback()
                report.errors += 1
        # `last_checked_at` зсувається і після невдачі — інакше зламане
        # стеження крутилося б у нескінченному циклі.
        await self._touch(target)
        await self._pause(target, now)
        return True

    async def _apply(self, target: WatchTarget, check: OfferCheck, report: WatchReport) -> None:
        """Записати те, що показала перевірка, і скласти події."""
        match check.liveness:
            case OfferLiveness.ACTIVE:
                offer = check.offer
                if offer is None:  # pragma: no cover — ACTIVE завжди з тілом
                    raise RuntimeError(f"OLX віддав 200 без тіла оголошення {target.olx_id}")
                await self._alive(target, offer, report)
            case OfferLiveness.GONE:
                await self._gone(target, report)
            case OfferLiveness.UNKNOWN:
                # 404 стану не міняє й відстрочки не запускає — з нього не
                # випливає нічого (див. докстрінг модуля).
                report.unknown += 1
        await self._session.commit()

    async def _alive(self, target: WatchTarget, offer: Offer, report: WatchReport) -> None:
        """200: оновити поля оголошення, скласти події з діфа, зняти відстрочку."""
        report.active += 1
        # Що саме змінилося, видно лише до запису — після нього в базі вже нове.
        #
        # 🔴 Стан запам'ятовується НА ПРОХІД, а не читається щоразу з бази.
        # `listings` спільні для всього сервісу, тож за одним оголошенням легко
        # стежать двоє: перше стеження запише нову ціну, і друге, прочитавши
        # рядок після нього, не побачило б жодної зміни — його власник мовчки
        # не отримав би нічого. Базою для діфа має бути стан ДО проходу, один
        # на всіх, хто стежить за цим оголошенням.
        before = await self._snapshot(target.listing_id)
        stored = (await self._listings.save_many([offer]))[0]

        if target.status is WatchStatus.GONE:
            # Повернулося з відстрочки. Подія — про те саме зняття, з якого
            # повернулися, тож ключ береться з `removed_at` ДО його скидання.
            await self._restore(target, report)
        else:
            # Дифові події — лише поки стеження живе своїм звичайним життям.
            # У момент повернення «ціна змінилася» була б другим повідомленням
            # про ту саму подію: людина щойно отримала «оголошення повернулося».
            await self._diff_events(target, stored, before, report)

    async def _diff_events(
        self,
        target: WatchTarget,
        stored: StoredListing,
        before: _Before | None,
        report: WatchReport,
    ) -> None:
        """Події `price_change` і `content_change` — кожна за своїм прапорцем.

        `StoredListing.changed` тут не годиться: це «щось із п'яти полів», а
        нам треба розрізнити ціну й вміст. Не годиться й `previous_price` —
        воно означає «що лежало в рядку мить тому», а рядок міг щойно оновити
        сусіднє стеження за тим самим оголошенням. Тому обидва порівняння
        йдуть проти `_Before` — стану ДО проходу, спільного для всіх стежень за
        цим оголошенням (див. `_alive()`). Розширювати `StoredListing` заради
        цього не варто: ним користуються ще й поллер, і трекер.

        Оголошення, якого до цього проходу в базі не було, подій не дає взагалі:
        порівнювати нема з чим (`before is None`).

        **Цільова ціна тут глушить, а не породжує.** Подія `price_change`
        складається тими самими правилами, що й до неї; поріг лише вирішує, чи
        варто про неї писати (`within_target()`). Тому порожній поріг дає рівно
        колишню поведінку, а «поріг + вимкнений `notify_price`» — мовчання: два
        поля про ціну не мають сперечатися, і головніше з них те, яким людина
        сказала «про ціну не пиши».
        """
        if before is None:
            return

        price_changed = (before.price, before.currency) != (stored.price, stored.currency)
        if (
            target.notify_price
            and price_changed
            and within_target(Price(stored.price, stored.currency), target.price_target)
        ):
            await self._event(
                target,
                NotificationType.PRICE_CHANGE,
                price_event_key(
                    before.price,
                    stored.price,
                    was_currency=before.currency,
                    currency=stored.currency,
                ),
                report,
            )

        after = await self._content(target.listing_id)
        if (
            target.notify_content
            and after is not None
            and after
            != (
                before.title,
                before.description,
            )
        ):
            # Одна подія на заголовок І опис — це ухвалене рішення: правлять їх
            # зазвичай разом, і два сповіщення про одну правку були б спамом.
            await self._event(
                target, NotificationType.CONTENT_CHANGE, content_event_key(*after), report
            )

    async def _gone(self, target: WatchTarget, report: WatchReport) -> None:
        """410: стеження в `gone`, `removed_at = now()`, подія про зняття.

        Повторне 410 у вже знятому стеженні не робить нічого: `removed_at` не
        зсувається (інакше відстрочка ніколи б не спливала), а подія про це
        зняття вже створена.
        """
        report.removed += 1
        if target.status is WatchStatus.GONE:
            return

        # ⚠️ `now()` Postgres тут НЕ годиться, хоч так і зроблено в
        # `ListingStore.mark_status()`. `now()` — це час початку транзакції, а
        # не момент запису: за один прохід усі зняття отримали б однакову
        # мітку, а разом із нею й однаковий `event_key`. Для циклу «зняли →
        # відновили → зняли» це означало б, що друга пара подій мовчки зникне
        # на `ON CONFLICT`, — тобто рівно та втрата, проти якої цей ключ і
        # заведено. Тому мітка береться з годинника Python, одна на це зняття.
        removed_at = datetime.now(UTC)
        await self._session.execute(
            update(ListingWatch)
            .where(ListingWatch.id == target.watch_id)
            .values(status=WatchStatus.GONE, removed_at=removed_at)
        )
        if target.notify_removed:
            await self._event(
                target,
                NotificationType.LISTING_REMOVED,
                _moment_key(removed_at),
                report,
            )

    async def _restore(self, target: WatchTarget, report: WatchReport) -> None:
        """200 у відстрочці: стеження назад в `active`, `removed_at = NULL`.

        Ключ події — мітка **того зняття, з якого повернулися**, а не моменту
        повернення. Саме це робить цикл «зняли → відновили → зняли» чотирма
        різними подіями, а не двома й двома проковтнутими: друге зняття дає
        нову `removed_at`, тобто новий ключ і для `listing_removed`, і для
        наступного `listing_restored`.
        """
        report.restored += 1
        await self._session.execute(
            update(ListingWatch)
            .where(ListingWatch.id == target.watch_id)
            .values(status=WatchStatus.ACTIVE, removed_at=None)
        )
        if target.notify_removed and target.removed_at is not None:
            await self._event(
                target,
                NotificationType.LISTING_RESTORED,
                _moment_key(target.removed_at),
                report,
            )

    async def _close(self, target: WatchTarget, report: WatchReport) -> None:
        """Відстрочка минула — стеження в `deleted`, і це назавжди.

        Сповіщення тут немає навмисно: людині вже написали «знято», а
        «остаточно знято» — це не новина, а друге повідомлення про те саме.
        `removed_at` лишається як мітка «зникло ось тоді».
        """
        await self._session.execute(
            update(ListingWatch)
            .where(ListingWatch.id == target.watch_id)
            .values(status=WatchStatus.DELETED, last_checked_at=func.now())
        )
        await self._session.commit()
        report.deleted += 1
        logger.info(
            "Стеження %s: оголошення не повернулося за %s — закриваю",
            target.watch_id,
            REMOVED_GRACE_PERIOD,
        )

    # ──────────────────────────────── запис ────────────────────────────────

    async def _event(
        self,
        target: WatchTarget,
        type_: NotificationType,
        event_key: str,
        report: WatchReport,
    ) -> None:
        """Поставити одну подію в чергу (`pending`).

        🔴 **Поодинці, а не батчем — і це не стиль, а виправлення бага.** У
        задачі 556 батчева вставка під `except IntegrityError` ковтала весь
        батч: один невалідний рядок відхилявся `CHECK`-ом, `except` читав це як
        «уже створено», і сусідня справжня подія зникала безшумно. Тут кожна
        подія має власний savepoint, тож зіпсована забирає з собою рівно себе.

        🔴 **`index_where` обов'язковий**: `uq_notifications_watch_event` —
        частковий (`WHERE watch_id IS NOT NULL`), і без повторення його умови
        PostgreSQL не впізнає індекс і падає з «there is no unique or exclusion
        constraint matching the ON CONFLICT specification». Правило записане в
        `docs/schema.md`; так само зроблено в `app/services/polling.py` і
        `price_drop.py`.
        """
        statement = (
            pg_insert(Notification)
            .values(
                user_id=target.user_id,
                watch_id=target.watch_id,
                listing_id=target.listing_id,
                type=type_,
                event_key=event_key,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    Notification.watch_id,
                    Notification.listing_id,
                    Notification.type,
                    Notification.event_key,
                ],
                index_where=Notification.watch_id.isnot(None),
            )
            .returning(Notification.id)
        )
        try:
            async with self._session.begin_nested():
                created = await self._session.scalar(statement)
        except IntegrityError:
            # Другий рубіж — на випадок, коли унікальність спрацює інакше.
            # Savepoint уже відкотився, решта проходу цілком жива.
            logger.info(
                "Стеження %s: подія %s (%s) уже існує — другий раз не шлю",
                target.watch_id,
                type_.value,
                event_key,
            )
            return
        if created is None:
            # `DO NOTHING` — про це вже сповіщали. Штатний шлях, не помилка.
            return
        report.events += 1
        logger.info("Стеження %s: подія %s (%s)", target.watch_id, type_.value, event_key)

    async def _snapshot(self, listing_id: int) -> _Before | None:
        """Стан оголошення до того, як цей прохід його торкнувся.

        Запам'ятовується один раз на прохід: усі стеження за цим оголошенням
        мають рівнятися на ту саму базу (див. `_alive()`).
        """
        remembered = self._before.get(listing_id)
        if remembered is not None:
            return remembered
        row = (
            await self._session.execute(
                select(Listing.title, Listing.description, Listing.price, Listing.currency).where(
                    Listing.id == listing_id
                )
            )
        ).first()
        if row is None:
            return None
        state = _Before(
            title=row.title,
            description=row.description,
            price=row.price,
            currency=row.currency,
        )
        self._before[listing_id] = state
        return state

    async def _content(self, listing_id: int) -> tuple[str, str | None] | None:
        """Заголовок і опис оголошення просто зараз — рівно те, що порівнюємо."""
        row = (
            await self._session.execute(
                select(Listing.title, Listing.description).where(Listing.id == listing_id)
            )
        ).first()
        return (row.title, row.description) if row is not None else None

    async def _touch(self, target: WatchTarget) -> None:
        """Зсунути `last_checked_at` — і після успіху, і після невдачі."""
        try:
            await self._session.execute(
                update(ListingWatch)
                .where(ListingWatch.id == target.watch_id)
                .values(last_checked_at=func.now())
            )
            await self._session.commit()
        except SQLAlchemyError:
            # Мітка важлива, але не важливіша за прохід: без неї це стеження
            # просто повернеться у вибірку наступного разу.
            logger.exception("Стеження %s: не вдалося зсунути last_checked_at", target.watch_id)
            await self._session.rollback()

    async def _pause(self, target: WatchTarget, now: datetime) -> None:
        """Відкласти наступну перевірку **оголошення** на крок цього стеження.

        ⚠️ Пауза спільна з трекінгом (`ListingCheckCooldown`): обидва проходи
        дивляться на ті самі `listings`, і без неї за одне оголошення ми
        платили б двічі — раз стеженням, раз трекером.

        `now` іде сюди тому, що у відстрочці крок залежить від віку зняття
        (`check_interval_at()`): пауза має збігатися з тим, коли стеження
        справді повернеться у вибірку, а не з кроком першої доби назавжди.
        """
        if self._cooldown is not None:
            await self._cooldown.mark(
                target.listing_id, seconds=target.check_interval_at(now).total_seconds()
            )


# ──────────────────────────────── допоміжне ────────────────────────────────


def _moment_key(moment: datetime) -> str:
    """ISO-мітка моменту як ключ події про зняття/відновлення.

    Мікросекунди лишаються: два зняття того самого оголошення в межах секунди
    неможливі на практиці, але ключ має бути точно тим самим рядком для однієї
    події й точно іншим для іншої, а не «майже тим самим».
    """
    return _aware(moment).isoformat()


def _aware(moment: datetime) -> datetime:
    """Мітка з БД у UTC-aware вигляді.

    Колонки часу тут `TIMESTAMP WITHOUT TIME ZONE` в UTC (`app/models/mixins.py`),
    і asyncpg віддає їх наївними. Порівнювати таку з `datetime.now(UTC)` —
    `TypeError`, тож зона проставляється тут, в одному місці.
    """
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _amount(value: Decimal | None) -> str:
    """Ціна в ключі події — з тим же масштабом, що в `numeric(14,2)`."""
    return NO_PRICE if value is None else str(value.quantize(_SCALE))


def _side(value: Decimal | None, currency: str | None) -> str:
    """Один бік стрілки з власною валютою — для випадку, коли валюта змінилася."""
    amount = _amount(value)
    return f"{amount} {currency}" if currency else amount


def _seconds(value: timedelta) -> int:
    return int(value.total_seconds())
