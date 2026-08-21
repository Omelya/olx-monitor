"""Історія сповіщень: що надсилали і що з тим оголошенням стало потім.

Правило ізоляції те саме, що у фільтрах і каналах: `user_id` входить у `WHERE`
кожного запиту, а не перевіряється окремим `if` після вибірки. Фільтрація за
чужим `filter_id` дає **404**, а не порожню сторінку: 404 однаковий і для
чужого фільтра, і для неіснуючого, тож перебором id нічого не дізнатися.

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
from typing import Any

from sqlalchemy import ColumnElement, Row, Select, and_, func, or_, select, true
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.selectable import LateralFromClause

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
from app.notifications import PriceShift
from app.olx import render_photo_url
from app.schemas.notification import (
    CARD_PHOTO_SIZE,
    DEFAULT_PAGE_SIZE,
    ListingChange,
    NotificationDeliveryRead,
    NotificationListing,
    NotificationPage,
    NotificationPriceDrop,
    NotificationRead,
    NotificationSourceRef,
)
from app.services.filters import FilterService
from app.services.price_drop import PriceDrop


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
        changed: ListingChange | None = None,
        delivery_status: DeliveryStatus | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> NotificationPage:
        """Сторінка історії, найновіші згори.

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
            changed=changed,
            delivery_status=delivery_status,
        )

        total = await self._count(snapshot, conditions, with_snapshot=changed is not None)
        rows = (
            await self._session.execute(_page(snapshot, conditions, limit=limit, offset=offset))
        ).all()

        return NotificationPage(
            items=[_to_read(row) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
            has_more=offset + len(rows) < total,
        )

    async def _count(
        self,
        snapshot: LateralFromClause,
        conditions: Sequence[ColumnElement[bool]],
        *,
        with_snapshot: bool,
    ) -> int:
        """Скільки всього рядків підходить під ті самі умови.

        Зліпок підмішується лише коли умови на нього справді посилаються:
        без фільтра за змінами лічильник обходиться самим індексом
        `ix_notifications_user_id_created_at`.
        """
        statement = (
            select(func.count())
            .select_from(Notification)
            .join(Listing, Listing.id == Notification.listing_id)
        )
        if with_snapshot:
            statement = statement.outerjoin(snapshot, true())
        return int(await self._session.scalar(statement.where(*conditions)) or 0)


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
            ListingSnapshot.price.label("price"),
            ListingSnapshot.currency.label("currency"),
            ListingSnapshot.description.label("description"),
        )
        .where(
            ListingSnapshot.listing_id == Notification.listing_id,
            ListingSnapshot.captured_at <= Notification.created_at,
        )
        .order_by(ListingSnapshot.captured_at.desc())
        .limit(1)
        .lateral("snapshot_at_notification")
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


def _conditions(
    snapshot: LateralFromClause,
    *,
    user_id: int,
    filter_id: int | None,
    event_type: NotificationType | None,
    listing_status: ListingStatus | None,
    changed: ListingChange | None,
    delivery_status: DeliveryStatus | None,
) -> list[ColumnElement[bool]]:
    """Умови вибірки — одні й ті самі для сторінки й для лічильника."""
    conditions: list[ColumnElement[bool]] = [Notification.user_id == user_id]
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


def _page(
    snapshot: LateralFromClause,
    conditions: Sequence[ColumnElement[bool]],
    *,
    limit: int,
    offset: int,
) -> Select[Any]:
    """Сама сторінка: сповіщення + оголошення + фільтр + зліпок + фото.

    Порядок — за спаданням `created_at`, тобто рівно той, під який заведений
    `ix_notifications_user_id_created_at`. `id` другим ключем, бо сповіщення
    одного проходу мають однаковий `created_at` (`now()` — час транзакції), і
    без нього сторінки могли б перетасуватися між запитами.
    """
    photo = _first_photo()
    deliveries = _deliveries()
    # Оголошення, за яким стежать, — окремий псевдонім `listings`: назви в
    # стеження своєї немає, і показуємо ми заголовок саме його оголошення, а не
    # того, якого стосується подія. Зараз це той самий рядок, але зв'язувати
    # відповідь із цим збігом означало б покластися на те, чого схема не
    # обіцяє.
    watched = aliased(Listing, name="watched_listing")
    return (
        select(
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
            snapshot.c.price.label("price_then"),
            snapshot.c.currency.label("currency_then"),
            photo.c.url.label("photo_template"),
            _price_changed(snapshot).label("price_changed"),
            _description_changed(snapshot).label("description_changed"),
        )
        .join(Listing, Listing.id == Notification.listing_id)
        # `outerjoin`, а не `join`: подія стеження не має фільтра взагалі, і
        # внутрішнє з'єднання викидало б її зі сторінки **мовчки** — ні рядка,
        # ні лічильника, ні помилки.
        .outerjoin(Filter, Filter.id == Notification.filter_id)
        .outerjoin(ListingWatch, ListingWatch.id == Notification.watch_id)
        .outerjoin(watched, watched.id == ListingWatch.listing_id)
        .outerjoin(snapshot, true())
        .outerjoin(photo, true())
        .outerjoin(deliveries, true())
        .where(*conditions)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit)
        .offset(offset)
    )


# ─────────────────────────────── відповідь ───────────────────────────────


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
        ),
        price_at_notification=row.price_then,
        currency_at_notification=row.currency_then,
        price_changed=row.price_changed,
        description_changed=row.description_changed,
        price_drop=_price_drop(row.type, row.event_key),
        # Відстрочку обіцяє рівно одна подія — див. поле в `NotificationRead`.
        removed_grace_period_seconds=(
            REMOVED_GRACE_PERIOD_SECONDS if row.type is NotificationType.LISTING_REMOVED else None
        ),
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
    if notification_type is NotificationType.PRICE_DROP:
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

    if notification_type is NotificationType.PRICE_CHANGE:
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
