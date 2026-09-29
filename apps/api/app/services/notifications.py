"""Історія сповіщень: що надсилали і що з тим оголошенням стало потім.

**Читань тут два, і групування — єдине, чим вони відрізняються.** `history()`
віддає **рядок на оголошення**: останню його зміну плюс лічильник подій.
`listing_history()` віддає **рядок на подію** одного оголошення. Обидва
збираються тим самим `_page()`, тими самими `_conditions()` і тим самим
`_to_read()` — інакше два списки почали б розходитися в дрібницях, і зійшлися б
лише в тому, що клієнту довелося б мати два розбори.

Групування зроблено **вікном, а не `GROUP BY`**. Причина проста: у рядку
потрібна не агрегація, а сама остання подія цілком — з її типом, ключем,
доставками й зліпком. `GROUP BY listing_id` дав би `max(created_at)` і жодного
способу дістати решту колонок того самого рядка, окрім повторного з'єднання по
`(listing_id, created_at)` — а мітки в межах одного проходу збігаються, і таке
з'єднання розмножувало б рядки. Тому `ROW_NUMBER() OVER (PARTITION BY
listing_id ORDER BY created_at DESC, id DESC)` по вже відфільтрованих подіях,
і `= 1` лишає рівно одну — ту саму, що й `ORDER BY` у негрупованому списку.
Лічильник `COUNT(*) OVER (PARTITION BY listing_id)` рахується тим самим
проходом вікна, без другого запиту.

🔴 **Вікно проходить по «голих» `notifications`, а не по зібраному рядку — і це
не мікрооптимізація.** Спокуса зробити вікно поверх готової вибірки з усіма
чотирма `LATERAL` велика (виходить на п'ять рядків коротше), але тоді зліпок,
фото й доставки дістаються для **кожної** події, а `row_number = 1` потім
викидає з них майже все. Тому `_winners()` спершу відбирає по одному id на
оголошення й нарізає сторінку, і лише до цих двадцяти рядків `_rows()` чіпляє
все дороге.

Заміряно `EXPLAIN (ANALYZE, BUFFERS)` на 8000 сповіщеннях (4000 у користувача),
60 оголошеннях і 2460 зліпках, перша сторінка без фільтрів:

* вікно по зібраному рядку — **33.9 мс**, `shared hit=24323`;
* два кроки, як тут — **3.4 мс**, `shared hit=340`.

🔴 **Індекс цього не замінює.** Пробний
`(user_id, listing_id, created_at DESC, id DESC)` планувальник бере (`Index Only
Scan` замість `Seq Scan` + сортування 4000 рядків), але дає 3.4 → 2.5 мс — при
тому, що форма запиту дала 33.9 → 3.4. Платити за це записом у найгарячішу
таблицю не варто, тож міграції немає: індекс не рятує від роботи, яку можна не
робити.

⚠️ **Пагінація в групованому списку рахує оголошення.** `LIMIT`/`OFFSET` і
`total` застосовуються **після** відсіву `row_number = 1`, тобто до рядків, у
яких оголошення вже по одному. Порахувати `total` як `COUNT(*)` по подіях —
найлегша помилка в цьому файлі: сторінка віддавала б 20 оголошень, а лічильник
писав би 137 сповіщень, і «1–20 з 137» брехало б мовчки.

Правило ізоляції те саме, що у фільтрах і каналах: `user_id` входить у `WHERE`
кожного запиту, а не перевіряється окремим `if` після вибірки. Фільтрація за
чужим `filter_id` дає **404**, а не порожню сторінку: 404 однаковий і для
чужого фільтра, і для неіснуючого, тож перебором id нічого не дізнатися. Так
само й `listing_history()` — але право на сторінку там дає **видимість
оголошення** (спільна `listing_is_visible`), а не наявність події: інакше
маршрут про те саме оголошення відповідав би 404 там, де сусідній
(`/listings/{id}/vehicle-report`) віддає 200.

**Історія показує версії оголошення, а не двадцять копій сьогоднішнього.** До
цього рядок брав заголовок і опис із `listings`, тобто з поточного стану, — і
вся стрічка виглядала однаково, скільки б разів оголошення не правили: видно
було, що зміна є, але не те, що змінилося. Тепер до кожної події чіпляються
два зліпки: `snapshot_at_notification` — чим оголошення стало в цю подію, і
`snapshot_before` — чим воно було безпосередньо перед нею. Це другий `LATERAL`
на рядок сторінки, тобто ще один пошук по тому самому індексу
`(listing_id, captured_at DESC)`, — і він свідомо стоїть тільки в `_rows()`,
яке працює по двадцяти вже відібраних рядках, а не у `_winners()`, яке
проходить по всіх кандидатах.

**Головне тут — один запит на сторінку, а не один на рядок.** «Ціна на момент
сповіщення» лежить не в `notifications`, а в найсвіжішому зліпку оголошення не
пізніше `notifications.created_at`. Наївна реалізація питає цей зліпок для
кожного рядка окремо — двадцять рядків на сторінці перетворюються на двадцять
один запит. Замість цього — `LEFT JOIN LATERAL (… ORDER BY captured_at DESC
LIMIT 1)`: Postgres виконує його як пошук по індексу
`ix_listing_snapshots_listing_id_captured_at` і бере рівно один рядок на
оголошення. Так само дістається й перше фото
(`uq_listing_photos_listing_position`).

`LEFT JOIN`, а не `JOIN`: оголошення без жодного зліпка (або без фото) — це
нормальний рядок історії, а не привід зникнути з видачі.

**Джерело події — теж `LEFT JOIN`, і це не косметика.** Подію породжує або
фільтр, або стеження за окремим оголошенням, і рівно одне з двох посилань
непорожнє (`CHECK (num_nonnulls(filter_id, watch_id) = 1)`). Внутрішнє
з'єднання з `filters` викидало б усі події стеження — і не помилкою, а
**мовчки**: ні рядка на сторінці, ні одиниці в `total`. Тому обидва з'єднання
зовнішні, а що саме віддати у `source`, вирішує `_source()` за тим, яке з
посилань заповнене.

Прапорці «ціна змінилася» / «опис змінено» рахує теж SQL — бо за ними ще й
фільтрують, а фільтрувати вже завантажену сторінку означало б зламати
пагінацію: користувач попросив би 20 рядків, а отримав три.

⚠️ **«Ціна змінилася» і «ми сповістили про падіння» — різні речі.** Перше —
розбіжність двох зрізів, яку помітили ми; друге — подія типу `price_drop`, яку
користувач справді отримав. Її подробиці («було → стало») лежать у самому
рядку події, в `event_key`, тож і беруться звідти — без ще одного запиту й без
здогадок за поточними цінами.

**Доставки — тим самим прийомом.** Після розділення подій і доставок в однієї
події їх кілька (Telegram, пошта), і в кожної свій статус. Тягнути їх окремим
запитом на рядок — це знову «двадцять один запит на сторінку», тому вони
збираються ще одним `LEFT JOIN LATERAL` у `jsonb_agg`: один індексний пошук за
`ix_notification_deliveries_notification_id` на рядок сторінки. Сам же
**підсумок** (доїхало хоч кудись?) не рахується агрегатом узагалі — він лежить
у `notifications.delivery_status`, бо за ним ще й фільтрують і сортують.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ColumnClause,
    ColumnElement,
    Row,
    Select,
    and_,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
)
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.selectable import FromClause, LateralFromClause
from sqlalchemy.sql.visitors import iterate as iterate_expression

from app.core.errors import NotFoundError
from app.models import (
    REMOVED_GRACE_PERIOD_SECONDS,
    DeliveryFailure,
    DeliveryStatus,
    Filter,
    Listing,
    ListingPhoto,
    ListingSnapshot,
    ListingStatus,
    ListingWatch,
    Notification,
    NotificationDelivery,
    NotificationSourceKind,
    NotificationType,
)
from app.notifications import PriceShift, event_detail
from app.olx import render_photo_url
from app.olx.taxonomy import (
    APARTMENTS_CATEGORY_ID,
    PASSENGER_CARS_CATEGORY_ID,
    category_branch,
)
from app.schemas.notification import (
    CARD_PHOTO_SIZE,
    DEFAULT_PAGE_SIZE,
    ListingChange,
    ListingType,
    NotificationCheapPrice,
    NotificationDeliveryRead,
    NotificationListing,
    NotificationListingPage,
    NotificationListingRead,
    NotificationPage,
    NotificationPriceDrop,
    NotificationRead,
    NotificationSourceRef,
    NotificationVersion,
)
from app.services.cheap_price import CheapPrice
from app.services.filters import FilterService
from app.services.listings import listing_is_visible, watch_id_of
from app.services.price_drop import PriceDrop


class NotificationListingNotFoundError(NotFoundError):
    """Оголошення немає — або цьому користувачеві про нього не писали.

    Ззовні ці випадки нерозрізненні навмисно, як і чужий фільтр: 404 на
    існуюче-але-чуже оголошення підтверджував би факт його існування, і
    перебором `listing_id` можна було б скласти каталог чужої історії.
    """

    code = "notification_listing_not_found"
    message = "Історії за цим оголошенням немає"


class NotificationService:
    """Історія сповіщень у межах одного користувача."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._filters = FilterService(session)

    async def history(
        self,
        user_id: int,
        *,
        filter_id: int | None = None,
        event_type: NotificationType | None = None,
        listing_status: ListingStatus | None = None,
        listing_type: ListingType | None = None,
        changed: ListingChange | None = None,
        delivery_status: DeliveryStatus | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> NotificationListingPage:
        """Сторінка згрупованого списку — рядок на оголошення, найновіші згори.

        Порядок — за **останньою зміною оголошення**, спаданням: оголошення, у
        якому вчора впала ціна, стоїть вище за те, яке ми знайшли позавчора й
        відтоді не чіпали. Це не те саме, що порядок за появою оголошення в
        історії, і саме тому сортування бере `created_at` останньої події, а не
        першої.

        `limit`/`offset`/`total` рахують **оголошення**. Оголошення з трьома
        змінами ціни — це один рядок і одна одиниця в `total`; три його події
        видно в `listing_history()`.

        🔴 **Що фільтри означають у згрупованому списку.** Три з п'яти
        (`event_type`, `changed`, `delivery_status`) — про **подію**, а рядок
        тепер про оголошення, тож потрібне рішення, і воно таке:

            фільтр відбирає оголошення, у якого є **хоч одна** підхожа подія,
            а в рядку показує останню **з підхожих** — не останню взагалі.

        Тобто `type=price_drop` віддає всі оголошення, у яких колись падала
        ціна, кожне — своїм останнім падінням; `events_total` при цьому рахує
        теж лише падіння, і збігається з тим, скільки рядків віддасть повна
        історія цього оголошення з тим самим фільтром.

        Альтернатива («оголошення, чия **остання** подія така») теж захищна,
        але гірша тут: у ній `type=price_drop` мовчки ховав би оголошення, яке
        подешевшало вчора, а сьогодні його зняли з OLX, — тобто саме те, що
        користувач і шукав. Обраний варіант нічого не ховає, а ціна за це —
        рядок, у якому «остання зміна» може бути не найсвіжішою подією
        оголошення; без фільтрів за подією ця різниця не існує взагалі.

        Три фільтри, що лишилися, до цього вибору байдужі: `filter_id` —
        теж про подію, але оголошення в межах одного фільтра має рівно ту саму
        історію; `listing_status` і `listing_type` — про саме оголошення, і
        відсікають його цілком.

        `listing_type` при цьому — **вісь, перпендикулярна до решти**: ті
        питають, що сталося, а він — про що оголошення (авто, квартира,
        решта). Тому він з ними поєднується: «авто, у яких упала ціна» — це
        `listing_type=car&type=price_drop`. Відбір іде **в SQL**, а не
        відсівом сторінки після вибірки: інакше сторінки виходили б різної
        довжини, а `total` брехав би.

        Чужий (як і неіснуючий) `filter_id` — `FilterNotFoundError`: мовчазна
        порожня сторінка на друкарську помилку в id виглядала б як «історія
        порожня», і користувач шукав би проблему не там.
        """
        if filter_id is not None:
            await self._filters.get_owned(user_id, filter_id)

        snapshot = _snapshot_at_notification()
        conditions = _conditions(
            snapshot,
            user_id=user_id,
            filter_id=filter_id,
            event_type=event_type,
            listing_status=listing_status,
            listing_type=listing_type,
            changed=changed,
            delivery_status=delivery_status,
        )

        total = await self._count_listings(snapshot, conditions)
        rows = (
            await self._session.execute(
                _grouped_page(user_id, snapshot, conditions, limit=limit, offset=offset)
            )
        ).all()

        return NotificationListingPage(
            items=[_to_listing_read(row) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
            has_more=offset + len(rows) < total,
        )

    async def listing_history(
        self,
        user_id: int,
        listing_id: int,
        *,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> NotificationPage:
        """Усі події за одним оголошенням, найновіші згори.

        Фільтрів тут немає навмисно: це не пошук, а розгортання одного рядка
        списку, і людина прийшла сюди подивитися **все**, що з оголошенням
        відбувалося.

        🔴 **Право на сторінку дає видимість оголошення, а не наявність
        події.** Умова тут — спільна `listing_is_visible` (фільтр знайшов або
        людина стежить), та сама, що в бенчмарку ціни й у звіті про авто.
        Доки гейт стояв на `COUNT(*)` по `notifications`, два маршрути про те
        саме оголошення відповідали по-різному: `/listings/{id}/vehicle-report`
        віддавав 200 з повним звітом, а сторінка, яка цей звіт показує, — 404.
        Саме від цього й застерігає докстрінг `listing_is_visible()`, і ціна
        розбіжності виявилася не теоретичною: авто, знайдене фільтром, події не
        має (перший прохід воркера пише збіги мовчки, `app/services/polling.py`),
        тож звіт МВС і вердикт розшуку були недосяжні рівно для тих оголошень,
        заради яких їх і заводили.

        Чуже або неіснуюче оголошення — 404, як і було
        (`NotificationListingNotFoundError`), і однаково для обох випадків:
        інакше перебором `listing_id` можна було б дізнатися, що чуже
        оголошення існує.

        ⚠️ **Порожній список подій тепер можливий — і це не помилка.** Він
        означає «оголошення ваше, подій про нього ще не було», а не «сторінки
        немає»; сторінка малює під це власний текст.
        """
        snapshot = _snapshot_at_notification()
        conditions = [Notification.user_id == user_id, Notification.listing_id == listing_id]

        total = await self._count_events(conditions)
        if total == 0 and not await self._listing_is_visible(user_id, listing_id):
            raise NotificationListingNotFoundError

        rows = (
            await self._session.execute(
                _page(user_id, snapshot, conditions, limit=limit, offset=offset)
            )
        ).all()
        items = [_to_read(row) for row in rows]

        return NotificationPage(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
            has_more=offset + len(rows) < total,
            # Саме оголошення. На першій сторінці його вже несе найновіша подія,
            # тож другого запиту не робимо; окремо воно потрібне рівно тоді,
            # коли подій немає зовсім — інакше клієнту нема з чого намалювати
            # заголовок сторінки.
            listing=(
                items[0].listing
                if items
                else (await self._listing_card(user_id, listing_id) if total == 0 else None)
            ),
        )

    async def _count_listings(
        self, snapshot: LateralFromClause, conditions: Sequence[ColumnElement[bool]]
    ) -> int:
        """Скільки **оголошень** підходить під ті самі умови.

        `COUNT(DISTINCT listing_id)`, а не `COUNT(*)`: рахувати треба те саме,
        що й нарізає сторінка, — інакше «1–20 з 137» показувало б кількість
        сповіщень при двадцяти оголошеннях на сторінці, і кінець списку
        наставав би раніше, ніж обіцяв лічильник.

        Зліпок підмішується завжди, а не лише під `changed`: без нього
        `_price_changed()` не має на що послатися, а вигравати на цьому
        з'єднанні нема чого — `COUNT(DISTINCT)` однаково не обходиться самим
        індексом.
        """
        statement = (
            select(func.count(func.distinct(Notification.listing_id)))
            .select_from(Notification)
            .join(Listing, Listing.id == Notification.listing_id)
            .outerjoin(snapshot, true())
            .where(*conditions)
        )
        return int(await self._session.scalar(statement) or 0)

    async def _count_events(self, conditions: Sequence[ColumnElement[bool]]) -> int:
        """Скільки **подій** підходить — лічильник історії одного оголошення."""
        statement = select(func.count()).select_from(Notification).where(*conditions)
        return int(await self._session.scalar(statement) or 0)

    async def _listing_card(self, user_id: int, listing_id: int) -> NotificationListing | None:
        """Саме оголошення — для сторінки історії, у якій ще немає жодної події.

        Той самий зріз полів і та сама назва кожного, що в рядку події
        (`NotificationListing`): списки показують одну сутність, і фронтенд
        малює їх одним компонентом, а не вчить другий діалект заради порожньої
        сторінки.

        Видимість у `WHERE` тут повторно, хоч викликач її вже перевірив: це не
        подвійна перевірка «про всяк випадок», а те саме правило в тому самому
        запиті — інакше метод був би придатний лише в одному місці й лише в
        одному порядку викликів.
        """
        photo = (
            select(ListingPhoto.url.label("url"))
            .where(ListingPhoto.listing_id == Listing.id)
            .order_by(ListingPhoto.position)
            .limit(1)
            .lateral("first_photo")
        )
        row = (
            await self._session.execute(
                select(
                    Listing.id,
                    Listing.olx_id,
                    Listing.title,
                    Listing.url,
                    Listing.price,
                    Listing.currency,
                    Listing.status,
                    Listing.removed_at,
                    photo.c.url.label("photo_template"),
                    watch_id_of(user_id, Listing.id).label("watch_id"),
                )
                .outerjoin(photo, true())
                .where(Listing.id == listing_id, listing_is_visible(user_id, listing_id))
            )
        ).first()
        if row is None:
            return None
        return NotificationListing(
            id=row.id,
            olx_id=row.olx_id,
            title=row.title,
            url=row.url,
            photo_url=(
                render_photo_url(row.photo_template, CARD_PHOTO_SIZE, CARD_PHOTO_SIZE)
                if row.photo_template
                else None
            ),
            status=row.status,
            removed_at=row.removed_at,
            price=row.price,
            currency=row.currency,
            watch_id=row.watch_id,
        )

    async def _listing_is_visible(self, user_id: int, listing_id: int) -> bool:
        """Чи дійшло це оголошення до цієї людини — фільтром або стеженням.

        Другий крок гейта `listing_history()`, і платимо за нього лише тоді,
        коли подій нуль: у переважної більшості оголошень історії вони є, і
        зайвий `EXISTS` там був би запитом заради вже відомої відповіді.

        Умова не пишеться тут заново — береться `listing_is_visible()` із
        `app/services/listings.py`. Друга копія розійшлася б із першою на
        першій же правці, а саме це й породило ту розбіжність, яку цей метод
        закриває.
        """
        visible = await self._session.scalar(
            select(literal(True)).where(listing_is_visible(user_id, listing_id))
        )
        return visible is not None


# ─────────────────────────────── запит ───────────────────────────────


def _snapshot_at_notification() -> LateralFromClause:
    """Зліпок оголошення на момент сповіщення — один рядок на сповіщення.

    `captured_at <= created_at` з `ORDER BY captured_at DESC LIMIT 1`, тобто
    «останнє, що ми знали про оголошення, коли писали користувачу». Рівність
    тут не випадковість: зліпок і сповіщення створюються в одній транзакції, а
    `now()` у Postgres — час її початку, тож мітки збігаються до мікросекунди.

    `id` у вибірці потрібен не для показу, а щоб відрізнити «зліпка немає» від
    «зліпок є, але ціна в ньому NULL»: після `LEFT JOIN` обидва випадки
    виглядають однаково.
    """
    return (
        select(
            ListingSnapshot.id.label("id"),
            ListingSnapshot.captured_at.label("captured_at"),
            ListingSnapshot.price.label("price"),
            ListingSnapshot.currency.label("currency"),
            ListingSnapshot.title.label("title"),
            ListingSnapshot.description.label("description"),
            ListingSnapshot.mileage_thou.label("mileage_thou"),
        )
        .where(
            ListingSnapshot.listing_id == Notification.listing_id,
            ListingSnapshot.captured_at <= Notification.created_at,
        )
        .order_by(ListingSnapshot.captured_at.desc(), ListingSnapshot.id.desc())
        .limit(1)
        .lateral("snapshot_at_notification")
    )


def _snapshot_before(snapshot: LateralFromClause) -> LateralFromClause:
    """Версія оголошення **до** тієї, що показує подія, — теж один рядок.

    Це друга половина «до → після»: `snapshot` каже, чим оголошення стало в цю
    подію, а цей `LATERAL` — чим воно було безпосередньо перед нею. Без нього
    історія показувала б у кожному рядку сьогоднішні заголовок і опис, тобто
    ту саму версію двадцять разів поспіль: зміну видно, а що саме змінилося —
    ні.

    Корелюємо з **самим зліпком події**, а не з `created_at`: зліпок і
    сповіщення пишуться в одній транзакції, тож `captured_at < created_at`
    відсікло б не попередню версію, а саму подію. `(captured_at, id)`
    лексикографічно, бо в одному проході мітки збігаються до мікросекунди —
    той самий ключ, що й у `ORDER BY` вище, лише в інший бік.

    ⚠️ `snapshot` тут — **той самий** об'єкт, що стоїть у `FROM`: цей `LATERAL`
    читає його колонки, і другий екземпляр дав би в запиті два однакові
    підзапити, з яких кореляція взяла б не той.
    """
    return (
        select(
            ListingSnapshot.id.label("id"),
            ListingSnapshot.captured_at.label("captured_at"),
            ListingSnapshot.price.label("price"),
            ListingSnapshot.currency.label("currency"),
            ListingSnapshot.title.label("title"),
            ListingSnapshot.description.label("description"),
            ListingSnapshot.mileage_thou.label("mileage_thou"),
        )
        .where(
            ListingSnapshot.listing_id == Notification.listing_id,
            tuple_(ListingSnapshot.captured_at, ListingSnapshot.id)
            < tuple_(snapshot.c.captured_at, snapshot.c.id),
        )
        .order_by(ListingSnapshot.captured_at.desc(), ListingSnapshot.id.desc())
        .limit(1)
        .lateral("snapshot_before")
    )


def _first_photo() -> LateralFromClause:
    """Перше фото оголошення — теж один рядок, теж по індексу позицій."""
    return (
        select(ListingPhoto.url.label("url"))
        .where(ListingPhoto.listing_id == Notification.listing_id)
        .order_by(ListingPhoto.position)
        .limit(1)
        .lateral("first_photo")
    )


def _deliveries() -> LateralFromClause:
    """Подробиці доставки — усі канали однієї події одним значенням.

    `jsonb_agg` замість другого запиту або `JOIN` у лоб: з'єднання розмножило б
    рядок події на кількість каналів, і `LIMIT 20` перестав би означати
    «двадцять сповіщень». Агрегат від порожнього набору — `NULL`, тож на події,
    які ще не встигли розвести по каналах, лишається `LEFT JOIN` і порожній
    список у відповіді.
    """
    return (
        select(
            func.jsonb_agg(
                aggregate_order_by(
                    func.jsonb_build_object(
                        "channel_id",
                        NotificationDelivery.channel_id,
                        "channel_type",
                        NotificationDelivery.channel_type,
                        "status",
                        NotificationDelivery.status,
                        "sent_at",
                        NotificationDelivery.sent_at,
                        "failure",
                        NotificationDelivery.failure,
                    ),
                    NotificationDelivery.id,
                )
            ).label("details")
        )
        .where(NotificationDelivery.notification_id == Notification.id)
        .lateral("deliveries")
    )


def _price_changed(snapshot: LateralFromClause) -> ColumnElement[bool]:
    """Ціна зараз розійшлася з ціною на момент сповіщення.

    Валюта — частина ознаки: 500 USD замість 500 UAH це зміна ціни, а не
    збіг чисел. `IS DISTINCT FROM`, а не `<>`, бо будь-яка зі сторін може бути
    NULL (оголошення «ціну договірну» не має), і `NULL <> 5` дало б NULL, тобто
    «зміни немає».
    """
    return and_(
        snapshot.c.id.isnot(None),
        or_(
            Listing.price.is_distinct_from(snapshot.c.price),
            Listing.currency.is_distinct_from(snapshot.c.currency),
        ),
    )


def _description_changed(snapshot: LateralFromClause) -> ColumnElement[bool]:
    """Опис правили після того, як ми надіслали сповіщення."""
    return and_(
        snapshot.c.id.isnot(None),
        Listing.description.is_distinct_from(snapshot.c.description),
    )


def _changed_here(
    snapshot: LateralFromClause, before: LateralFromClause, column: str
) -> ColumnElement[bool]:
    """Це поле правили саме в цій події — зріз події розійшовся з попереднім.

    Не те саме, що `_price_changed()`/`_description_changed()`: ті порівнюють
    подію з **сьогоднішнім** оголошенням («що з ним стало потім»), а це —
    з тим, що було **до** неї («що саме тоді змінилося»). Обидва потрібні:
    перше пояснює, чому рядок застарів, друге — за що подія взагалі була.

    Попередньої версії немає — вважаємо, що не змінювалося: перша подія
    оголошення нічого не замінює, і малювати на ній «заголовок змінився» з
    порожнім «було» означало б показати зміну, якої не було.
    """
    return and_(
        before.c.id.isnot(None),
        snapshot.c[column].is_distinct_from(before.c[column]),
    )


def _price_changed_here(
    snapshot: LateralFromClause, before: LateralFromClause
) -> ColumnElement[bool]:
    """Ціну правили саме в цій події — валюта так само частина ознаки."""
    return and_(
        before.c.id.isnot(None),
        or_(
            snapshot.c.price.is_distinct_from(before.c.price),
            snapshot.c.currency.is_distinct_from(before.c.currency),
        ),
    )


def _listing_type_condition(listing_type: ListingType) -> ColumnElement[bool]:
    """Предикат вкладки по типу оголошення — набором id, а не одним `category_id`.

    🔴 **`category_id` для авто — це марка.** 973 — BMW, 1037 — Kia; сам 108
    у колонці не трапляється практично ніколи (на живій базі — жодного разу
    з 37 037 оголошень). Тому порівнювати з коренем не можна: гілка спершу
    розгортається `category_branch()` у повний набір нащадків, і вже він іде
    в `IN (...)`.

    Розгортання робиться в Python, бо дерево живе в снімку-файлі
    (`app/olx/taxonomy.py`), а не таблицею в БД, — рекурсивного CTE по
    `parent_id` тут написати нема по чому.

    ⚠️ **`OTHER` — це заперечення двох гілок, і `NULL` до нього належить.**
    `category_id NOT IN (...)` у SQL на `NULL` дає `NULL`, тобто оголошення
    без категорії випало б з усіх трьох вкладок одразу й не зійшлося б з
    «Усі». Звідси явний `IS NULL` в `OR`.

    🔴 **Порожній снімок таксономії.** `category_branch()` при недоступному
    дереві віддає порожній набір (його безпечний дефолт), і тоді «Авто» й
    «Квартири» чесно порожні, а «Інше» дорівнює «Усім». Протилежний дефолт
    тут заборонений: вкладка «Авто», наповнена квартирами, гірша за порожню.

    Ховати вкладки на цей випадок ми **свідомо не стали**.
    `app/olx/data/categories.json` лежить у git і їде в кожному образі, тож
    порожній снімок означає не «таксономія тимчасово недоступна», а зламаний
    деплой — стан, у якому історія й так не найбільша проблема. Окремий
    маршрут «чи живе дерево» й умовний рендер вкладок були б механікою під
    неможливу за коректного деплою ситуацію.
    """
    cars = category_branch(PASSENGER_CARS_CATEGORY_ID)
    apartments = category_branch(APARTMENTS_CATEGORY_ID)
    match listing_type:
        case ListingType.CAR:
            return Listing.category_id.in_(cars)
        case ListingType.APARTMENT:
            return Listing.category_id.in_(apartments)
        case ListingType.OTHER:
            return or_(
                Listing.category_id.is_(None),
                Listing.category_id.notin_(cars | apartments),
            )


def _conditions(
    snapshot: LateralFromClause,
    *,
    user_id: int,
    filter_id: int | None,
    event_type: NotificationType | None,
    listing_status: ListingStatus | None,
    listing_type: ListingType | None,
    changed: ListingChange | None,
    delivery_status: DeliveryStatus | None,
) -> list[ColumnElement[bool]]:
    """Умови вибірки — одні й ті самі для сторінки й для лічильника."""
    conditions: list[ColumnElement[bool]] = [Notification.user_id == user_id]
    if listing_type is not None:
        conditions.append(_listing_type_condition(listing_type))
    if filter_id is not None:
        conditions.append(Notification.filter_id == filter_id)
    if event_type is not None:
        conditions.append(Notification.type == event_type)
    if listing_status is not None:
        conditions.append(Listing.status == listing_status)
    if delivery_status is not None:
        conditions.append(Notification.delivery_status == delivery_status)
    match changed:
        case ListingChange.ANY:
            conditions.append(or_(_price_changed(snapshot), _description_changed(snapshot)))
        case ListingChange.PRICE:
            conditions.append(_price_changed(snapshot))
        case ListingChange.DESCRIPTION:
            conditions.append(_description_changed(snapshot))
        case None:
            pass
    return conditions


def _rows(
    user_id: int,
    snapshot: LateralFromClause,
    conditions: Sequence[ColumnElement[bool]],
    *,
    extra: Sequence[ColumnElement[Any]] = (),
    lead: FromClause | None = None,
) -> Select[Any]:
    """Рядок історії з усім, що показує картка, — без порядку й без сторінки.

    Спільна основа обох списків: сповіщення + оголошення + джерело + зліпок +
    фото + доставки. `extra` — місце, куди згрупований список докладає свої
    віконні колонки; без нього це рівно та сама вибірка, що й була.

    🔴 `lead` задає, з чого починається `FROM`. Без нього SQLAlchemy бере
    коренем `notifications` — і тоді відібрані двадцять рядків, хай як їх
    добувати, приєднуються **до** повної таблиці, а не навпаки: планувальник
    чесно будує всі 8000 рядків з усіма `LATERAL` і аж потім залишає двадцять.
    Передавши сюди CTE переможців, ми робимо ведучим його, і `notifications`
    приєднується вже до двадцяти рядків.
    """
    photo = _first_photo()
    deliveries = _deliveries()
    before = _snapshot_before(snapshot)
    # Оголошення, за яким стежать, — окремий псевдонім `listings`: назви в
    # стеження своєї немає, і показуємо ми заголовок саме його оголошення, а не
    # того, якого стосується подія. Зараз це той самий рядок, але зв'язувати
    # відповідь із цим збігом означало б покластися на те, чого схема не
    # обіцяє.
    watched = aliased(Listing, name="watched_listing")
    query = select(
        Notification.id,
        Notification.created_at,
        Notification.type,
        Notification.event_key,
        Notification.delivery_status,
        Notification.sent_at,
        deliveries.c.details.label("deliveries"),
        Filter.id.label("filter_id"),
        Filter.name.label("filter_name"),
        ListingWatch.id.label("watch_id"),
        watched.title.label("watch_name"),
        Listing.id.label("listing_id"),
        Listing.olx_id,
        Listing.title,
        Listing.url,
        Listing.status.label("listing_status"),
        Listing.removed_at,
        Listing.price,
        Listing.currency,
        snapshot.c.id.label("version_id"),
        snapshot.c.captured_at.label("version_captured_at"),
        snapshot.c.title.label("title_then"),
        snapshot.c.description.label("description_then"),
        snapshot.c.price.label("price_then"),
        snapshot.c.currency.label("currency_then"),
        snapshot.c.mileage_thou.label("mileage_then"),
        before.c.id.label("previous_id"),
        before.c.captured_at.label("previous_captured_at"),
        before.c.title.label("previous_title"),
        before.c.description.label("previous_description"),
        before.c.price.label("previous_price"),
        before.c.currency.label("previous_currency"),
        before.c.mileage_thou.label("previous_mileage"),
        photo.c.url.label("photo_template"),
        # ⚠️ Не плутати з `watch_id` вище: там — **джерело** події (стеження, яке
        # її породило, і для подій фільтра воно NULL), тут — позначка «це
        # оголошення в моєму обраному», яка від джерела не залежить взагалі.
        # Тому й назви різні: злити їх в одну колонку означало б показати
        # порожню позначку на кожному рядку, який приніс фільтр.
        watch_id_of(user_id, Notification.listing_id).label("listing_watch_id"),
        _price_changed(snapshot).label("price_changed"),
        _description_changed(snapshot).label("description_changed"),
        _changed_here(snapshot, before, "title").label("title_changed"),
        _changed_here(snapshot, before, "description").label("description_changed_here"),
        _price_changed_here(snapshot, before).label("price_changed_here"),
        *extra,
    )
    # Порядок з'єднань — не косметика: усе далі посилається на `notifications`,
    # тож воно має опинитися у `FROM` **раніше** за них. Коли ведучим іде CTE,
    # сповіщення приєднуються до нього першим же кроком, і решта ланцюжка
    # лишається дослівно тією самою.
    if lead is not None:
        query = query.select_from(lead).join(Notification, Notification.id == lead.c.id)
    return (
        query.join(Listing, Listing.id == Notification.listing_id)
        # `outerjoin`, а не `join`: подія стеження не має фільтра взагалі, і
        # внутрішнє з'єднання викидало б її зі сторінки **мовчки** — ні рядка,
        # ні лічильника, ні помилки.
        .outerjoin(Filter, Filter.id == Notification.filter_id)
        .outerjoin(ListingWatch, ListingWatch.id == Notification.watch_id)
        .outerjoin(watched, watched.id == ListingWatch.listing_id)
        .outerjoin(snapshot, true())
        # Попередня версія читає колонки `snapshot`, тож приєднується строго
        # після нього: `LATERAL` бачить лише те, що вже стоїть у `FROM` ліворуч.
        .outerjoin(before, true())
        .outerjoin(photo, true())
        .outerjoin(deliveries, true())
        .where(*conditions)
    )


def _page(
    user_id: int,
    snapshot: LateralFromClause,
    conditions: Sequence[ColumnElement[bool]],
    *,
    limit: int,
    offset: int,
) -> Select[Any]:
    """Сторінка подій — рядок на сповіщення, найновіші згори.

    Порядок — за спаданням `created_at`, тобто рівно той, під який заведений
    `ix_notifications_user_id_created_at`. `id` другим ключем, бо сповіщення
    одного проходу мають однаковий `created_at` (`now()` — час транзакції), і
    без нього сторінки могли б перетасуватися між запитами.
    """
    return (
        _rows(user_id, snapshot, conditions)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit)
        .offset(offset)
    )


#: Порядок подій усередині одного оголошення — той самий, що й у списку подій.
#: Він вирішує, яка подія «остання», тож розійтися з `_page()` не має права:
#: інакше рядок списку показував би не те, що стоїть першим у розгорнутій
#: історії того самого оголошення.
_LATEST_FIRST = (Notification.created_at.desc(), Notification.id.desc())


def _mentions(conditions: Sequence[ColumnElement[bool]], table: FromClause) -> bool:
    """Чи посилається бодай одна умова на цю таблицю.

    Питаємо самі вирази, а не перелічуємо фільтри окремим списком: список
    розійшовся б з `_conditions()` при першому ж новому фільтрі, і розійшовся б
    **мовчки** — зайве з'єднання ніхто б не помітив, а брак потрібного впав би
    аж на `missing FROM-clause entry`.

    Обхід рекурсивний: `changed=any` ховає колонки під `OR` і під
    порівняннями, тож дивитися лише на верхній рівень виразу не досить.
    """
    return any(
        isinstance(element, ColumnClause) and element.table is table
        for condition in conditions
        for element in iterate_expression(condition)
    )


def _winners(
    snapshot: LateralFromClause,
    conditions: Sequence[ColumnElement[bool]],
    *,
    limit: int,
    offset: int,
) -> Select[Any]:
    """Які саме сповіщення потраплять у список — і скільки подій за кожним.

    🔴 **Це окремий крок, а не оптимізація заднім числом.** Вікно по вже
    зібраному рядку (з усіма чотирма `LATERAL`) означало б, що зліпок, фото й
    доставки дістаються для **кожної** події, а потім `row_number = 1` викидає
    з них майже все: на заміряному обсязі це 24 тисячі звернень до сторінок і
    33.9 мс на двадцять рядків відповіді. Тут же вікно проходить по
    самих `notifications` (плюс `listings` і зліпок — на них посилаються умови),
    лишає по одному id на оголошення, і вже до цих двадцяти рядків `_rows()`
    чіпляє все дороге.

    Порядок і `LIMIT`/`OFFSET` теж тут: сторінку нарізають **оголошення**, і
    нарізати її треба до того, як щось приєднається.

    ⚠️ `snapshot` — **той самий** об'єкт, з яким збиралися `conditions`, а не
    свіжий: `_price_changed()` посилається на його колонки, і другий екземпляр
    дав би в одному запиті два однакові `LATERAL`, з яких умова читала б не той
    (`InvalidColumnReference` від Postgres — саме так це й помітно).
    """
    partition = Notification.listing_id
    ranked = select(
        Notification.id.label("id"),
        func.row_number().over(partition_by=partition, order_by=_LATEST_FIRST).label("rank"),
        func.count(literal(1)).over(partition_by=partition).label("events_total"),
        Notification.created_at.label("created_at"),
    )
    # Приєднуємо лише те, на що справді посилаються умови. Зліпок тут — це
    # `LATERAL` на кожну подію-кандидата (4000 звернень до індексу на нашому
    # заміреному обсязі, 8162 сторінки з 8504), а потрібен він одному фільтру
    # `changed`. Без фільтрів — а це звичайний випадок — відбір читає самі
    # `notifications`.
    if _mentions(conditions, Listing.__table__):
        ranked = ranked.join(Listing, Listing.id == Notification.listing_id)
    if _mentions(conditions, snapshot):
        ranked = ranked.outerjoin(snapshot, true())
    numbered = ranked.where(*conditions).subquery("ranked")
    return (
        select(numbered.c.id, numbered.c.events_total)
        .where(numbered.c.rank == 1)
        .order_by(numbered.c.created_at.desc(), numbered.c.id.desc())
        .limit(limit)
        .offset(offset)
    )


def _grouped_page(
    user_id: int,
    snapshot: LateralFromClause,
    conditions: Sequence[ColumnElement[bool]],
    *,
    limit: int,
    offset: int,
) -> Select[Any]:
    """Сторінка оголошень — рядок на оголошення, остання зміна згори.

    Два кроки. `_winners()` вибирає по одному сповіщенню на оголошення й уже
    нарізає сторінку; `_rows()` довантажує до цих двадцяти рядків усе, що
    показує картка. Порядок доводиться задати вдруге — `JOIN` його не зберігає,
    — але сортувати тут уже нема чого: двадцять рядків.

    Ключ сортування той самий, що й у `_page()` (`_LATEST_FIRST`), тож «за
    останньою зміною, спаданням» виходить дослівно, а рядок у списку — рівно
    той, що стоїть першим у повній історії того самого оголошення.

    Зліпків тут два екземпляри, і це не дублювання: `snapshot` належить
    `conditions` і живе у відборі, а зовнішньому рядку потрібне своє з'єднання —
    один `LATERAL` не може стояти і в підзапиті, і поза ним. Умови до
    зовнішнього запиту не передаються взагалі: відбір уже зробив `_winners()`,
    і повторювати його означало б обчислити ті самі предикати вдруге.

    🔴 **Двох умов треба одночасно, і кожна окремо не працює.**

    `MATERIALIZED` — щоб планувальник не вбудував відбір: звичайний підзапит (чи
    CTE, яке Postgres має право розкрити) він підіймає нагору й повертається
    рівно до того, від чого ми тікали.

    `lead=winners` — щоб CTE стало **ведучою** таблицею `FROM`. Це та частина,
    якої бракувало найдовше: з `MATERIALIZED`, але з коренем на
    `notifications` (CTE приєднане збоку, хоч би й з `id IN (...)`) сам CTE
    чесно давав двадцять рядків, а зовнішній бік усе одно будував усі 8000 з
    усіма `LATERAL` і аж потім зливав їх гешем — 60.5 мс, тобто гірше за наївне
    вікно. `JOIN` не звужує те, до чого приєднуються; звужує те, з чого
    починають.
    """
    winners = (
        _winners(snapshot, conditions, limit=limit, offset=offset)
        .cte("winners")
        .prefix_with("MATERIALIZED")
    )
    return _rows(
        user_id,
        _snapshot_at_notification(),
        (),
        extra=(winners.c.events_total,),
        lead=winners,
    ).order_by(*_LATEST_FIRST)


# ─────────────────────────────── відповідь ───────────────────────────────


def _to_listing_read(row: Row[Any]) -> NotificationListingRead:
    """Рядок згрупованого списку — та сама подія плюс лічильник.

    Зібрано з `_to_read()`, а не поруч із ним: рядок списку і рядок історії
    оголошення — це той самий рядок, і другий збирач розійшовся б із першим
    рівно в тому полі, яке забудуть додати в обидва.
    """
    return NotificationListingRead(**_to_read(row).model_dump(), events_total=int(row.events_total))


def _to_read(row: Row[Any]) -> NotificationRead:
    deliveries = [NotificationDeliveryRead.model_validate(item) for item in (row.deliveries or [])]
    return NotificationRead(
        id=row.id,
        created_at=row.created_at,
        type=row.type,
        delivery_status=row.delivery_status,
        sent_at=row.sent_at,
        failure=_failure(row.delivery_status, deliveries),
        deliveries=deliveries,
        source=_source(row),
        listing=NotificationListing(
            id=row.listing_id,
            olx_id=row.olx_id,
            title=row.title,
            url=row.url,
            photo_url=(
                render_photo_url(row.photo_template, CARD_PHOTO_SIZE, CARD_PHOTO_SIZE)
                if row.photo_template
                else None
            ),
            status=row.listing_status,
            removed_at=row.removed_at,
            price=row.price,
            currency=row.currency,
            watch_id=row.listing_watch_id,
        ),
        version=_version(
            row.version_id,
            row.version_captured_at,
            row.title_then,
            row.description_then,
            row.price_then,
            row.currency_then,
            row.mileage_then,
        ),
        previous=_version(
            row.previous_id,
            row.previous_captured_at,
            row.previous_title,
            row.previous_description,
            row.previous_price,
            row.previous_currency,
            row.previous_mileage,
        ),
        price_at_notification=row.price_then,
        currency_at_notification=row.currency_then,
        title_changed=row.title_changed,
        description_changed_here=row.description_changed_here,
        price_changed_here=row.price_changed_here,
        price_changed=row.price_changed,
        description_changed=row.description_changed,
        price_drop=_price_drop(row.type, row.event_key),
        cheap_price=_cheap_price(row.type, row.event_key),
        # Відстрочку обіцяє рівно одна подія — див. поле в `NotificationRead`.
        removed_grace_period_seconds=(
            REMOVED_GRACE_PERIOD_SECONDS if row.type is NotificationType.LISTING_REMOVED else None
        ),
    )


def _version(
    snapshot_id: int | None,
    captured_at: datetime | None,
    title: str | None,
    description: str | None,
    price: Decimal | None,
    currency: str | None,
    mileage_thou: int | None,
) -> NotificationVersion | None:
    """Зліпок у схему — або `None`, коли зліпка немає зовсім.

    Питаємо `id`, а не котресь із показових полів: після `LEFT JOIN` «зліпка
    немає» і «зліпок є, але порожній» виглядають однаково, а різниця між ними
    для клієнта суттєва — у першому випадку показувати нема чого, у другому
    оголошення справді було без ціни й опису.
    """
    if snapshot_id is None or captured_at is None:
        return None
    return NotificationVersion(
        captured_at=captured_at,
        title=title,
        description=description,
        price=price,
        currency=currency,
        mileage_thou=mileage_thou,
    )


def _source(row: Row[Any]) -> NotificationSourceRef:
    """Джерело події — те з двох, що в рядку заповнене.

    Порядок перевірки ролі не грає: `CHECK (num_nonnulls(filter_id, watch_id)
    = 1)` гарантує, що непорожнє рівно одне. `watch_name` — заголовок
    оголошення, за яким стежать: власного імені в стеження немає
    (`app/models/listing_watch.py`).
    """
    if row.watch_id is not None:
        return NotificationSourceRef(
            kind=NotificationSourceKind.WATCH, id=row.watch_id, name=row.watch_name or ""
        )
    return NotificationSourceRef(
        kind=NotificationSourceKind.FILTER, id=row.filter_id, name=row.filter_name
    )


def _price_drop(
    notification_type: NotificationType, event_key: str
) -> NotificationPriceDrop | None:
    """Зміна ціни з ключа події — без жодного додаткового запиту.

    Подія несе обидві ціни в собі (`app/services/price_drop.py` для фільтра,
    `app/services/watches.py` для стеження), тож рядок історії показує рівно
    те, що поїхало в канал. Ключ, який не читається (створений старішим кодом
    або руками), — не привід зламати сторінку: подія лишається в історії без
    подробиць.

    Подій тут дві, і читаються вони різними розборами. `price_drop` — падіння
    у фільтра, де обидві ціни є завжди. `price_change` — зміна у стеження, де
    напрямок будь-який, а ціни з одного боку може не бути зовсім; саме тому
    `PriceShift`, а не `PriceDrop` (чому типів два — у докстрінгу
    `app/notifications/events.py`).
    """
    detail = event_detail(notification_type)
    if detail == "price_drop":
        drop = PriceDrop.parse(event_key)
        if drop is None:
            return None
        return NotificationPriceDrop(
            was=drop.was,
            now=drop.now,
            currency=drop.currency,
            amount=drop.amount,
            percent=drop.percent,
        )

    if detail == "price_shift":
        shift = PriceShift.parse(event_key)
        if shift is None:
            return None
        return NotificationPriceDrop(
            was=shift.was.amount,
            now=shift.now.amount,
            currency=shift.now.currency,
            # Валюта «було» їде окремо лише тоді, коли вона інша: інакше клієнт
            # мусив би щоразу порівнювати два поля, які майже завжди рівні.
            was_currency=shift.was.currency if shift.currency_changed else None,
            amount=shift.amount,
            percent=shift.percent,
        )

    return None


def _cheap_price(
    notification_type: NotificationType, event_key: str
) -> NotificationCheapPrice | None:
    """Твердження «дешевше за типову» з ключа події — без жодного запиту.

    Дослівно те саме рішення, що в `_price_drop()` вище, і **навмисно** те саме:
    подія несе в собі все, на чому стоїть твердження, тож рядок історії показує
    рівно те, що поїхало в канал. Пара цих двох місць — історія і доставка
    (`app/services/delivery.py`) — мусить лишатися однаковою: одне без другого
    дає подію, яку або не видно в історії, або не доставлено.

    🔴 Межі кошика переносяться **обидві й нерозмито**, а `median_high is None`
    лишається `None` — це «і вище», а не «даних немає». Зводити їх в одне число
    тут не можна (`app/services/cheap_price.py`).

    Ключ, який не читається (створений старішим кодом або руками), — не привід
    зламати сторінку: подія лишається в історії без подробиць.

    ⚠️ Свій тип ця функція більше не називає сама: яка подія який блок несе —
    вирішує `event_detail()` (`app/notifications/events.py`), і саме там стоїть
    гейт повноти. Він же й тримає цю пару однаковою з доставкою: обидві сторони
    питають один перелік, а не два власні.
    """
    if event_detail(notification_type) != "cheap_price":
        return None
    cheap = CheapPrice.parse(event_key)
    if cheap is None:
        return None
    return NotificationCheapPrice(
        price=cheap.price,
        median_low=cheap.median_low,
        median_high=cheap.median_high,
        currency=cheap.currency,
        scope=cheap.scope,
        percent=cheap.percent,
    )


def _failure(
    status: DeliveryStatus, deliveries: Sequence[NotificationDeliveryRead]
) -> DeliveryFailure | None:
    """Причина невдачі для події — згорнута з причин її доставок.

    Причина береться з бази, а не вгадується за текстом помилки: у кожної
    доставки вона записана явно (`notification_deliveries.failure`).

    «Немає каналу» відрізняється від решти навмисно: це найчастіший `failed` у
    сервісі — так виглядає історія кожного, хто ще не підключив жодного
    каналу, — і показувати його як збій доставки означало б лякати користувача
    власною ж ненастроєною прив'язкою. Тому подія вважається `no_channel` лише
    тоді, коли **жодна** доставка не впала з іншої причини: якщо пошта пішла, а
    Telegram відмовив, це вже справжній збій.
    """
    if status is not DeliveryStatus.FAILED:
        return None
    reasons = {item.failure for item in deliveries if item.status is DeliveryStatus.FAILED}
    if reasons == {DeliveryFailure.NO_CHANNEL}:
        return DeliveryFailure.NO_CHANNEL
    return DeliveryFailure.SEND_FAILED
