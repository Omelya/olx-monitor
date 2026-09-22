"""Опитування фільтрів: що потрапляє в базу і за що приходить сповіщення.

БД справжня (та сама, що в решті тестів), OLX — підставний: у мережу не
ходимо, але відповіді збираємо у форматі справжніх (`docs/olx-api/samples/`) і
проганяємо через той самий `SearchPage.from_api`, що й у продакшні. Тобто
перевіряється весь ланцюг «сира відповідь → розбір → БД», а не його середина.

Головне, що тут доводиться, — чотири рубежі визначення новизни з докстрінга
`app/services/polling.py`: пофільтрова новизна, відсічка за віком, тихий
перший прохід і структурний захист від повторної відправки.

Остання секція — про сліди проходів (`poll_runs`): рядок лишає і похід, який
відбувся, і той, якого не було (лок, брак слота, бекоф). Без других частка
невдач брехала б у кращий бік, а саме заради неї виміри й заводилися.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fakeredis.aioredis import FakeRedis
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.locks import FilterBackoff, OlxRequestSlot, filter_lock
from app.models import (
    DeliveryStatus,
    Filter,
    FilterMatch,
    Listing,
    ListingPhoto,
    ListingSnapshot,
    Notification,
    NotificationType,
    PollRun,
    PollRunStatus,
    User,
)
from app.olx import (
    DEFAULT_MAX_PAGES,
    MAX_LIMIT,
    OlxBlockedError,
    OlxError,
    OlxRequestStats,
    SearchPage,
)
from app.olx.client import ShouldContinue
from app.schemas.filter import FilterParams, SortBy
from app.services.poll_runs import purge_poll_runs
from app.services.polling import FilterPoller, PollStatus, select_due_filter_ids
from app.tasks.polling import _due_filter_ids, _poll

PHOTO_TEMPLATE = "https://ireland.apollo.olxcdn.com:443/v1/files/{}-UA/image;s={{width}}x{{height}}"


# ────────────────────────────── підставний OLX ──────────────────────────────


class FakeOlx:
    """Клієнт OLX, який віддає наперед задані сторінки й нікуди не ходить.

    Повторює контракт `OlxClient.iter_search`: поважає `max_pages`, `has_next`
    і предикат догортання — інакше тести перевіряли б не ту механіку, що працює
    в продакшні.
    """

    def __init__(self, *pages: dict[str, Any]) -> None:
        self.pages: list[dict[str, Any]] = list(pages)
        self.searches: list[FilterParams] = []
        # Не лише `OlxError`: телеметрія має пережити й геть несподіваний
        # виняток, а він за визначенням не з ієрархії клієнта.
        self.error: Exception | None = None
        # Лічильники походів — те саме, що накопичує справжній клієнт
        # (`OlxClient.stats`). Без них прохід не мав би що записати в
        # `poll_runs`, і телеметрія перевірялася б на нулях.
        self.requests = 0
        self.blocked = 0
        self.retries = 0

    def set_pages(self, *pages: dict[str, Any]) -> None:
        self.pages = list(pages)

    @property
    def calls(self) -> int:
        return len(self.searches)

    @property
    def stats(self) -> OlxRequestStats:
        return OlxRequestStats(requests=self.requests, blocked=self.blocked, retries=self.retries)

    async def iter_search(
        self,
        params: FilterParams,
        *,
        should_continue: ShouldContinue,
        limit: int = MAX_LIMIT,
        offset: int = 0,
        max_pages: int = DEFAULT_MAX_PAGES,
    ) -> Any:
        self.searches.append(params)
        if self.error is not None:
            # Запит усе одно був: справжній клієнт рахує спробу, а вже потім
            # вирішує, що з відповіддю робити.
            self.requests += 1
            if isinstance(self.error, OlxBlockedError):
                self.blocked += 1
            raise self.error
        for number, payload in enumerate(self.pages[:max_pages]):
            # Сторінка = один запит до OLX.
            self.requests += 1
            page = SearchPage.from_api(payload, limit=limit, offset=offset + number * limit)
            yield page
            if not page.has_next:
                return
            decision = should_continue(page)
            if isinstance(decision, Awaitable):
                decision = await decision
            if not decision:
                return


def offer_payload(
    olx_id: int,
    *,
    title: str = "iPhone 15 Pro 256GB",
    description: str = "Продам <b>терміново</b><br />стан 5 з 5",
    price: float | None = 25000,
    currency: str = "UAH",
    created: datetime | None = None,
    refreshed: datetime | None = None,
    photos: Sequence[str] = ("wuq4lcir0kqp2",),
) -> dict[str, Any]:
    """Оголошення у форматі `data[]` — структура зі зразків розвідки (§8)."""
    created = created or datetime.now(UTC) - timedelta(minutes=5)
    refreshed = refreshed or created
    params: list[dict[str, Any]] = [
        {"key": "state", "name": "Стан", "type": "select", "value": {"key": "used"}}
    ]
    if price is not None:
        params.append(
            {
                "key": "price",
                "name": "Ціна",
                "type": "price",
                # Ціна лежить усередині `params[]`, а не окремим полем (§8.2).
                "value": {"value": price, "currency": currency, "negotiable": True},
            }
        )
    return {
        "id": olx_id,
        "url": f"https://www.olx.ua/d/uk/obyavlenie/test-ID{olx_id}.html",
        "title": title,
        "description": description,
        "created_time": created.isoformat(),
        "last_refresh_time": refreshed.isoformat(),
        "valid_to_time": (created + timedelta(days=30)).isoformat(),
        "status": "active",
        "business": False,
        "category": {"id": 85, "type": "electronics"},
        "location": {
            "city": {"id": 268, "name": "Київ"},
            "district": {"id": 17, "name": "Солом'янський"},
            "region": {"id": 25, "name": "Київська область"},
        },
        "map": {"zoom": 11, "lat": 50.41313, "lon": 30.44339, "radius": 4},
        "photos": [
            {"id": index, "link": PHOTO_TEMPLATE.format(name)} for index, name in enumerate(photos)
        ],
        "params": params,
        "user": {"id": 1529422445, "name": "Олександр"},
        "partner": None,
    }


def search_payload(
    offers: Sequence[dict[str, Any]],
    *,
    promoted: Sequence[int] = (),
    has_next: bool = False,
) -> dict[str, Any]:
    """Відповідь `GET /api/v1/offers/` навколо переданих оголошень."""
    return {
        "data": list(offers),
        "metadata": {
            "total_elements": 1000,
            "visible_total_count": 75791,
            # ⚠️ Це індекси в `data[]`, а не id (§3.4).
            "promoted": list(promoted),
        },
        "links": {"self": {"href": "..."}} | ({"next": {"href": "..."}} if has_next else {}),
    }


# ─────────────────────────────── дані в БД ───────────────────────────────


async def make_user(session: AsyncSession, email: str, *, is_active: bool = True) -> User:
    user = User(email=email, password_hash="argon2id$fake", is_active=is_active)
    session.add(user)
    await session.commit()
    return user


async def make_filter(
    session: AsyncSession,
    user: User,
    *,
    name: str = "iPhone 15",
    is_active: bool = True,
    check_interval_seconds: int = 300,
    last_checked_at: datetime | None = None,
    exclude_words: Sequence[str] = (),
    listing_max_age_days: int | None = None,
    params: dict[str, Any] | None = None,
) -> Filter:
    instance = Filter(
        user_id=user.id,
        name=name,
        params=params if params is not None else {"query": "iphone 15", "category_id": 85},
        check_interval_seconds=check_interval_seconds,
        is_active=is_active,
        last_checked_at=last_checked_at,
        exclude_words=list(exclude_words),
        listing_max_age_days=listing_max_age_days,
    )
    session.add(instance)
    await session.commit()
    return instance


async def count(session: AsyncSession, model: Any) -> int:
    total = await session.scalar(select(func.count()).select_from(model))
    return int(total or 0)


# ────────────────────────── обов'язкові сценарії ──────────────────────────


async def test_first_poll_seeds_matches_and_sends_nothing(db_session: AsyncSession) -> None:
    """Перший прохід нового фільтра: збіги є, сповіщень немає."""
    user = await make_user(db_session, "seed@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001), offer_payload(1002)]))

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.status is PollStatus.OK
    assert result.seeding is True
    assert result.matches == 2
    assert result.notifications == 0
    assert await count(db_session, Listing) == 2
    assert await count(db_session, FilterMatch) == 2
    assert await count(db_session, Notification) == 0
    # Разом з оголошенням створюється точка відліку історії та його фото.
    assert await count(db_session, ListingSnapshot) == 2
    assert await count(db_session, ListingPhoto) == 2
    assert instance.last_checked_at is not None
    assert instance.last_seen_listing_at is not None


async def test_second_poll_with_same_data_changes_nothing(db_session: AsyncSession) -> None:
    """Повтор тих самих даних не створює ні дублів, ні сповіщень."""
    user = await make_user(db_session, "repeat@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001), offer_payload(1002)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    result = await poller.poll(instance.id)

    assert result.seeding is False
    assert result.matches == 0
    assert result.notifications == 0
    assert await count(db_session, Listing) == 2
    assert await count(db_session, FilterMatch) == 2
    assert await count(db_session, ListingSnapshot) == 2
    assert await count(db_session, Notification) == 0


async def test_third_poll_notifies_about_the_single_new_listing(db_session: AsyncSession) -> None:
    """Одне справді нове оголошення — рівно одне сповіщення."""
    user = await make_user(db_session, "fresh@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001), offer_payload(1002)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)  # засіяння
    await poller.poll(instance.id)  # нічого нового

    olx.set_pages(search_payload([offer_payload(1003), offer_payload(1001), offer_payload(1002)]))
    result = await poller.poll(instance.id)

    assert result.matches == 1
    assert result.notifications == 1
    notification = (await db_session.scalars(select(Notification))).one()
    assert notification.user_id == user.id
    assert notification.filter_id == instance.id
    assert notification.delivery_status is DeliveryStatus.PENDING
    assert notification.sent_at is None
    listing = (await db_session.scalars(select(Listing).where(Listing.olx_id == 1003))).one()
    assert notification.listing_id == listing.id


async def test_bumped_old_listing_does_not_notify(db_session: AsyncSession) -> None:
    """Підняте старе оголошення: збіг записуємо, сповіщення — ні (§6.1)."""
    user = await make_user(db_session, "bumped@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    now = datetime.now(UTC)
    olx.set_pages(
        search_payload(
            [
                offer_payload(1001),
                # Свіже підняття, але створене торік — саме той випадок, заради
                # якого існує вторинна відсічка за `created_time`.
                offer_payload(2002, created=now - timedelta(days=400), refreshed=now),
            ]
        )
    )
    result = await poller.poll(instance.id)

    assert result.matches == 1
    assert result.notifications == 0
    assert await count(db_session, FilterMatch) == 2
    assert await count(db_session, Notification) == 0


async def test_price_change_writes_snapshot_but_not_notification(db_session: AsyncSession) -> None:
    """Зміна ціни — це історія, а не новина (сповіщення про зміни — хвиля 3)."""
    user = await make_user(db_session, "price@example.com")
    instance = await make_filter(db_session, user)
    created = datetime.now(UTC) - timedelta(hours=2)
    olx = FakeOlx(search_payload([offer_payload(1001, price=25000, created=created)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)
    await poller.poll(instance.id)

    olx.set_pages(search_payload([offer_payload(1001, price=19999, created=created)]))
    result = await poller.poll(instance.id)

    assert result.listings_changed == 1
    assert result.notifications == 0
    assert await count(db_session, ListingSnapshot) == 2
    assert await count(db_session, Notification) == 0
    prices = list(
        await db_session.scalars(select(ListingSnapshot.price).order_by(ListingSnapshot.id))
    )
    assert [int(price or 0) for price in prices] == [25000, 19999]
    listing = (await db_session.scalars(select(Listing))).one()
    assert int(listing.price or 0) == 19999


async def test_one_listing_two_filters_two_users(db_session: AsyncSession) -> None:
    """Спільне оголошення — один рядок у `listings` і два сповіщення."""
    first = await make_user(db_session, "one@example.com")
    second = await make_user(db_session, "two@example.com")
    first_filter = await make_filter(db_session, first, name="фільтр 1")
    second_filter = await make_filter(db_session, second, name="фільтр 2")
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(first_filter.id)
    await poller.poll(second_filter.id)

    olx.set_pages(search_payload([offer_payload(2002), offer_payload(1001)]))
    await poller.poll(first_filter.id)
    await poller.poll(second_filter.id)

    assert await count(db_session, Listing) == 2
    listing = (await db_session.scalars(select(Listing).where(Listing.olx_id == 2002))).one()
    notifications = list(await db_session.scalars(select(Notification)))
    assert len(notifications) == 2
    assert {item.user_id for item in notifications} == {first.id, second.id}
    assert {item.listing_id for item in notifications} == {listing.id}
    assert await count(db_session, FilterMatch) == 4


async def test_event_key_keeps_the_fourth_barrier_but_allows_other_event_types(
    db_session: AsyncSession,
) -> None:
    """Четвертий рубіж на місці, а другий тип події про те саме — можливий.

    Стара схема мала `UNIQUE (filter_id, listing_id)` і тому фізично не давала
    записати, що в уже знайденому оголошенні впала ціна. Тепер ключ
    ідемпотентності — на подію: для «знайдено нове» він той самий (порожній
    `event_key`), а «ціна знизилася» лягає окремим рядком.
    """
    user = await make_user(db_session, "two-types@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)  # засіяння
    olx.set_pages(search_payload([offer_payload(2002), offer_payload(1001)]))
    await poller.poll(instance.id)

    found = (await db_session.scalars(select(Notification))).one()
    assert found.type is NotificationType.NEW_LISTING
    assert found.event_key == ""

    # Повторний прохід другої події «знайдено нове» не створює.
    repeat = await poller.poll(instance.id)
    assert repeat.notifications == 0
    assert await count(db_session, Notification) == 1

    # А подія іншого типу про те саме оголошення — створюється.
    db_session.add(
        Notification(
            user_id=user.id,
            filter_id=instance.id,
            listing_id=found.listing_id,
            type=NotificationType.PRICE_DROP,
            event_key="19999.00 UAH",
        )
    )
    await db_session.commit()

    types = list(
        await db_session.scalars(
            select(Notification.type)
            .where(Notification.listing_id == found.listing_id)
            .order_by(Notification.id)
        )
    )
    assert types == [NotificationType.NEW_LISTING, NotificationType.PRICE_DROP]


async def test_inactive_filter_is_not_polled_at_all(db_session: AsyncSession) -> None:
    """Вимкнений фільтр не потрапляє ні у вибірку планувальника, ні в OLX."""
    user = await make_user(db_session, "off@example.com")
    instance = await make_filter(db_session, user, is_active=False)
    olx = FakeOlx(search_payload([offer_payload(1001)]))

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.status is PollStatus.SKIPPED
    assert olx.calls == 0
    assert await select_due_filter_ids(db_session, limit=10) == []
    assert await count(db_session, Listing) == 0


# ─────────────────────────── вибірка планувальника ───────────────────────────


async def test_never_checked_filters_go_first(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "due@example.com")
    stale = await make_filter(
        db_session, user, name="давній", last_checked_at=datetime.now(UTC) - timedelta(hours=1)
    )
    fresh = await make_filter(db_session, user, name="новий")

    assert await select_due_filter_ids(db_session, limit=10) == [fresh.id, stale.id]


async def test_recently_checked_filter_is_not_due(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "wait@example.com")
    await make_filter(
        db_session,
        user,
        check_interval_seconds=300,
        last_checked_at=datetime.now(UTC) - timedelta(seconds=60),
    )

    assert await select_due_filter_ids(db_session, limit=10) == []


async def test_interval_is_per_filter(db_session: AsyncSession) -> None:
    """Фільтр із коротким інтервалом стає «пора» раніше за фільтр із довгим."""
    user = await make_user(db_session, "interval@example.com")
    checked_at = datetime.now(UTC) - timedelta(seconds=400)
    quick = await make_filter(
        db_session, user, name="кожні 3 хв", check_interval_seconds=180, last_checked_at=checked_at
    )
    await make_filter(
        db_session,
        user,
        name="раз на годину",
        check_interval_seconds=3600,
        last_checked_at=checked_at,
    )

    assert await select_due_filter_ids(db_session, limit=10) == [quick.id]


async def test_filters_of_inactive_user_are_not_due(db_session: AsyncSession) -> None:
    """Деактивований користувач не отримує сповіщень — і в OLX за нього не ходимо."""
    user = await make_user(db_session, "banned@example.com", is_active=False)
    instance = await make_filter(db_session, user)

    assert await select_due_filter_ids(db_session, limit=10) == []
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    assert (await FilterPoller(db_session, olx).poll(instance.id)).status is PollStatus.SKIPPED


# ──────────────────────────── запит і догортання ────────────────────────────


async def test_search_is_sorted_by_creation_desc(db_session: AsyncSession) -> None:
    """Опитування завжди йде з `sort_by=created_at:desc`, хай там що у фільтрі."""
    user = await make_user(db_session, "sort@example.com")
    instance = await make_filter(db_session, user)
    instance.params = {**instance.params, "sort_by": SortBy.PRICE_ASC.value}
    await db_session.commit()
    olx = FakeOlx(search_payload([offer_payload(1001)]))

    await FilterPoller(db_session, olx).poll(instance.id)

    assert olx.searches[0].sort_by is SortBy.CREATED_AT_DESC
    assert olx.searches[0].query == "iphone 15"


async def test_promoted_slots_are_ignored(db_session: AsyncSession) -> None:
    """Промо не потрапляють ні в `listings`, ні в збіги (§3.4)."""
    user = await make_user(db_session, "promo@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(
        search_payload(
            [offer_payload(9001), offer_payload(1001), offer_payload(9002)], promoted=[0, 2]
        )
    )

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.offers == 1
    olx_ids = list(await db_session.scalars(select(Listing.olx_id)))
    assert olx_ids == [1001]


async def test_first_poll_reads_only_one_page(db_session: AsyncSession) -> None:
    """Засіяння не догортає: сповіщень воно однаково не дасть."""
    user = await make_user(db_session, "onepage@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(
        search_payload([offer_payload(1001)], has_next=True),
        search_payload([offer_payload(1002)], has_next=True),
    )

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.pages == 1
    assert await count(db_session, Listing) == 1


async def test_unknown_oldest_offer_makes_the_poller_read_next_page(
    db_session: AsyncSession,
) -> None:
    """Стрічка встигла оновитися глибше, ніж на сторінку, — дочитуємо (§6.4)."""
    user = await make_user(db_session, "deep@example.com")
    instance = await make_filter(db_session, user)
    known = offer_payload(1001)
    olx = FakeOlx(search_payload([known]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    olx.set_pages(
        # Обидва оголошення першої сторінки невідомі → читаємо другу.
        search_payload([offer_payload(2001), offer_payload(2002)], has_next=True),
        # Тут найстаріше вже відоме — далі не йдемо, хоча `has_next` є.
        search_payload([offer_payload(2003), known], has_next=True),
        search_payload([offer_payload(2004)], has_next=True),
    )
    result = await poller.poll(instance.id)

    assert result.pages == 2
    assert result.matches == 3
    assert await count(db_session, Listing) == 4


async def test_pagination_stops_when_oldest_offer_is_known(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "shallow@example.com")
    instance = await make_filter(db_session, user)
    known = offer_payload(1001)
    olx = FakeOlx(search_payload([known]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    olx.set_pages(
        search_payload([offer_payload(2001), known], has_next=True),
        search_payload([offer_payload(2002)], has_next=True),
    )
    result = await poller.poll(instance.id)

    assert result.pages == 1


# ────────────────────────────── збереження ──────────────────────────────


async def test_listing_fields_are_taken_apart(db_session: AsyncSession) -> None:
    """Ціна з `params[]`, опис без HTML, локація, продавець і сире тіло."""
    user = await make_user(db_session, "fields@example.com")
    instance = await make_filter(db_session, user)
    created = datetime.now(UTC) - timedelta(minutes=30)
    olx = FakeOlx(
        search_payload(
            [offer_payload(1001, price=4500, created=created, refreshed=datetime.now(UTC))]
        )
    )

    await FilterPoller(db_session, olx).poll(instance.id)

    listing = (await db_session.scalars(select(Listing))).one()
    assert listing.olx_id == 1001
    assert listing.title == "iPhone 15 Pro 256GB"
    assert listing.description == "Продам терміново\nстан 5 з 5"
    assert int(listing.price or 0) == 4500
    assert listing.currency == "UAH"
    assert listing.city_id == 268 and listing.city_name == "Київ"
    assert listing.region_id == 25
    assert listing.seller_id == 1529422445
    assert listing.seller_is_business is False
    assert listing.published_at is not None and listing.refreshed_at is not None
    assert listing.published_at != listing.refreshed_at
    # Сире тіло — страховка на випадок, що ми чогось не розклали.
    assert listing.raw["id"] == 1001
    assert listing.description_normalized is not None
    photo = (await db_session.scalars(select(ListingPhoto))).one()
    # Зберігається шаблон із плейсхолдерами, а не готовий URL.
    assert "{width}" in photo.url
    assert photo.phash is None


async def test_photos_are_rewritten_when_the_set_changes(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "photos@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001, photos=("one",))]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    olx.set_pages(search_payload([offer_payload(1001, photos=("one", "two"))]))
    await poller.poll(instance.id)

    urls = list(await db_session.scalars(select(ListingPhoto.url).order_by(ListingPhoto.position)))
    assert len(urls) == 2
    assert "two" in urls[1]


async def test_title_change_is_recorded_in_history(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "title@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001, title="iPhone 15")]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    olx.set_pages(search_payload([offer_payload(1001, title="iPhone 15 ТЕРМІНОВО")]))
    await poller.poll(instance.id)

    titles = list(
        await db_session.scalars(select(ListingSnapshot.title).order_by(ListingSnapshot.id))
    )
    assert titles == ["iPhone 15", "iPhone 15 ТЕРМІНОВО"]


# ─────────────────────────────── збої ───────────────────────────────


@pytest.mark.parametrize("blocked", [True, False])
async def test_failed_poll_still_updates_last_checked_at(
    db_session: AsyncSession, blocked: bool
) -> None:
    """Інакше зламаний фільтр опитувався б у нескінченному циклі."""
    user = await make_user(db_session, f"broken-{blocked}@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    response = httpx.Response(403 if blocked else 500, text="denied")
    olx.error = OlxBlockedError(response) if blocked else OlxError("мережа впала")

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.status is PollStatus.FAILED
    assert result.error
    assert instance.last_checked_at is not None
    assert await count(db_session, Listing) == 0
    # Мітка оновлена → фільтр вийшов із вибірки «кому пора» до кінця інтервалу.
    assert await select_due_filter_ids(db_session, limit=10) == []


async def test_failed_first_poll_does_not_turn_the_next_one_into_a_broadcast(
    db_session: AsyncSession,
) -> None:
    """Перший похід упав → наступний усе одно засіває тихо, а не шле 50 листів."""
    user = await make_user(db_session, "recover@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001), offer_payload(1002)]))
    olx.error = OlxError("таймаут")
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    olx.error = None
    result = await poller.poll(instance.id)

    assert result.seeding is True
    assert result.matches == 2
    assert result.notifications == 0
    assert await count(db_session, Notification) == 0


async def test_broken_params_do_not_reach_olx(db_session: AsyncSession) -> None:
    """Параметри з JSONB могли застаріти — це не привід валити задачу."""
    user = await make_user(db_session, "params@example.com")
    instance = await make_filter(db_session, user)
    instance.params = {"нісенітниця": True}
    await db_session.commit()
    olx = FakeOlx(search_payload([offer_payload(1001)]))

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.status is PollStatus.FAILED
    assert olx.calls == 0
    assert instance.last_checked_at is not None


async def test_unwritable_offer_does_not_break_the_filter_forever(
    db_session: AsyncSession,
) -> None:
    """Ціна, що не влазить у `numeric(14,2)`, — це невдалий прохід, а не цикл."""
    user = await make_user(db_session, "overflow@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001, price=10**15)]))

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.status is PollStatus.FAILED
    assert instance.last_checked_at is not None
    assert await count(db_session, Listing) == 0
    assert await select_due_filter_ids(db_session, limit=10) == []


async def test_missing_creation_date_never_notifies(db_session: AsyncSession) -> None:
    """Вік невідомий — помиляємося в бік мовчання."""
    user = await make_user(db_session, "nodate@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    undated = offer_payload(2002)
    undated.pop("created_time")
    olx.set_pages(search_payload([undated]))
    result = await poller.poll(instance.id)

    assert result.matches == 1
    assert result.notifications == 0


# ───────────────── пофільтровий поріг віку оголошення ─────────────────
# Друга відсічка (§6.4) перестала бути глобальною константою:
# `filters.listing_max_age_days` порожня означає «як у всіх», число — власний
# поріг. Тут доводиться і те, що дефолт не змінився, і те, що послаблення
# послаблює **лише** цей рубіж, не зачіпаючи решти чотирьох.


async def test_default_age_threshold_is_unchanged_when_the_column_is_empty(
    db_session: AsyncSession,
) -> None:
    """`listing_max_age_days IS NULL` — поведінка рівно та, що була до колонки.

    Критерій сумісності: порожня колонка не «нуль» і не «вимкнено», а дефолт
    сервісу. Межа перевіряється з обох боків одним проходом — оголошення
    трохи молодше за поріг сповіщає, трохи старше мовчить.
    """
    user = await make_user(db_session, "default-age@example.com")
    instance = await make_filter(db_session, user)
    assert instance.listing_max_age_days is None
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)  # засіяння

    now = datetime.now(UTC)
    cutoff = timedelta(days=settings.listing_max_age_days)
    olx.set_pages(
        search_payload(
            [
                offer_payload(2002, created=now - cutoff + timedelta(hours=1), refreshed=now),
                offer_payload(2003, created=now - cutoff - timedelta(hours=1), refreshed=now),
            ]
        )
    )
    result = await poller.poll(instance.id)

    assert result.matches == 2
    assert result.notifications == 1
    notified = (await db_session.scalars(select(Notification))).one()
    listing = (await db_session.scalars(select(Listing).where(Listing.olx_id == 2002))).one()
    assert notified.listing_id == listing.id


async def test_own_threshold_notifies_about_a_year_old_listing(db_session: AsyncSession) -> None:
    """Головний сценарій задачі: власний поріг знімає відсічку для цього фільтра.

    Оголошення створене рік тому, але цей фільтр бачить його **вперше** — для
    нерухомості й авто це нормальна новина, а не підняття, і з порогом у 400
    діб воно має дійти до користувача.
    """
    user = await make_user(db_session, "old-ok@example.com")
    instance = await make_filter(db_session, user, listing_max_age_days=400)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)  # засіяння

    now = datetime.now(UTC)
    olx.set_pages(
        search_payload(
            [offer_payload(1001), offer_payload(2002, created=now - timedelta(days=365))]
        )
    )
    result = await poller.poll(instance.id)

    assert result.matches == 1
    assert result.notifications == 1
    notified = (await db_session.scalars(select(Notification))).one()
    listing = (await db_session.scalars(select(Listing).where(Listing.olx_id == 2002))).one()
    assert notified.listing_id == listing.id


async def test_own_threshold_does_not_leak_to_a_neighbouring_filter(
    db_session: AsyncSession,
) -> None:
    """Поріг саме пофільтровий: сусід із порожньою колонкою мовчить про те саме."""
    user = await make_user(db_session, "neighbour@example.com")
    relaxed = await make_filter(db_session, user, name="нерухомість", listing_max_age_days=400)
    strict = await make_filter(db_session, user, name="телефони")
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(relaxed.id)
    await poller.poll(strict.id)

    old = offer_payload(2002, created=datetime.now(UTC) - timedelta(days=365))
    olx.set_pages(search_payload([old]))

    assert (await poller.poll(relaxed.id)).notifications == 1
    assert (await poller.poll(strict.id)).notifications == 0
    notified = (await db_session.scalars(select(Notification))).one()
    assert notified.filter_id == relaxed.id


async def test_own_threshold_does_not_resend_what_the_filter_already_matched(
    db_session: AsyncSession,
) -> None:
    """Послаблено **другий** рубіж, а не перший: бачене лишається баченим.

    Найнебезпечніша помилка цієї зміни — розсилка всієї історії при кожному
    проході, тож старе оголошення тут проганяється двічі поспіль.
    """
    user = await make_user(db_session, "no-resend@example.com")
    instance = await make_filter(db_session, user, listing_max_age_days=400)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)  # засіяння

    old = offer_payload(2002, created=datetime.now(UTC) - timedelta(days=365))
    olx.set_pages(search_payload([offer_payload(1001), old]))
    assert (await poller.poll(instance.id)).notifications == 1

    result = await poller.poll(instance.id)

    assert result.matches == 0
    assert result.notifications == 0
    assert await count(db_session, Notification) == 1


async def test_own_threshold_keeps_the_first_pass_silent(db_session: AsyncSession) -> None:
    """Третій рубіж теж не зачеплено: засіяння мовчить і з великим порогом.

    Саме тут послаблення могло б обернутись розсилкою всієї видачі новому
    фільтру — тобто рівно тим, заради чого перший прохід і зроблено тихим.
    """
    user = await make_user(db_session, "seed-old@example.com")
    instance = await make_filter(db_session, user, listing_max_age_days=400)
    now = datetime.now(UTC)
    olx = FakeOlx(
        search_payload(
            [
                offer_payload(1001, created=now - timedelta(days=200)),
                offer_payload(1002, created=now - timedelta(days=300)),
            ]
        )
    )

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.seeding is True
    assert result.matches == 2
    assert result.notifications == 0
    assert await count(db_session, Notification) == 0


async def test_own_threshold_still_silent_without_a_publication_date(
    db_session: AsyncSession,
) -> None:
    """Без дати створення мовчимо за будь-якого порога.

    Поріг послаблює порівняння віку, а не саму вимогу знати вік: «без дати —
    значить свіже» перетворило б тиху втрату на шквал фальшивих сповіщень.
    """
    user = await make_user(db_session, "old-nodate@example.com")
    instance = await make_filter(db_session, user, listing_max_age_days=3650)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    undated = offer_payload(2002)
    undated.pop("created_time")
    olx.set_pages(search_payload([undated]))
    result = await poller.poll(instance.id)

    assert result.matches == 1
    assert result.notifications == 0


async def test_zero_age_threshold_is_rejected_by_the_database(db_session: AsyncSession) -> None:
    """Нуль тут не «вимкнути відсічку», а сміття — і база його не бере."""
    user = await make_user(db_session, "zero-age@example.com")

    with pytest.raises(IntegrityError):
        await make_filter(db_session, user, listing_max_age_days=0)
    await db_session.rollback()


# ───────────────── сторож на зникнення часу публікації ─────────────────
# §2.5.2, крок 7. Уся суть — у різниці між двома проходами, які ззовні дають
# однаковий нуль сповіщень: «свіжого нема» (норма, мовчимо) і «картки є, а дат
# у них немає» (злам розмітки джерела, падаємо гучно).


async def test_cards_without_publication_date_fail_the_poll(db_session: AsyncSession) -> None:
    """Картки є, часу публікації немає в жодній — прохід не успішний.

    Це рівно та пастка, заради якої сторож і заводився: `_is_fresh` відповів би
    «ні» на кожне оголошення, сповіщень не було б, і без цього рубежу прохід
    відзвітував би `ok` із нулем нових — тобто повна тиша.
    """
    user = await make_user(db_session, "undated@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)  # засіяння, щоб наступний прохід був робочим

    undated = [offer_payload(2002), offer_payload(2003)]
    for payload in undated:
        payload.pop("created_time")
    olx.set_pages(search_payload(undated))
    result = await poller.poll(instance.id)

    assert result.status is PollStatus.FAILED
    assert result.error is not None
    assert "часу публікації" in result.error
    # Робота проходу не викидається: оголошення записані, збіги теж — падає
    # лише вердикт про те, чи можна цьому проходу вірити.
    assert result.offers == 2
    assert result.matches == 2
    assert result.notifications == 0
    assert await count(db_session, Listing) == 3

    run = (await poll_runs(db_session))[-1]
    assert run.status is PollRunStatus.FAILED
    assert run.error is not None and "часу публікації" in run.error
    assert (run.offers, run.matches, run.notifications) == (2, 2, 0)


async def test_an_empty_feed_is_not_a_broken_source(db_session: AsyncSession) -> None:
    """Порожня стрічка — нормальна робоча ситуація, а не привід кричати.

    Другий бік того самого рубежу і головне, що він мусить розрізняти: якби
    «нуль карток» вважався зламом, сторож шумів би щогодини на кожному вузькому
    фільтрі — тобто його б вимкнули.
    """
    user = await make_user(db_session, "quiet@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    olx.set_pages(search_payload([]))
    result = await poller.poll(instance.id)

    assert result.status is PollStatus.OK
    assert result.error is None
    assert (result.offers, result.matches, result.notifications) == (0, 0, 0)
    assert (await poll_runs(db_session))[-1].status is PollRunStatus.OK


async def test_a_dated_card_among_undated_keeps_the_poll_healthy(
    db_session: AsyncSession,
) -> None:
    """Одна картка з датою — і скарги немає: поріг за дефолтом «в жодній».

    Дефолт `1.0` навмисно не спрацьовує на окремому оголошенні без дати: такі
    трапляються і в живій видачі OLX, і поріг нижче одиниці зробив би сторожа
    шумним рівно там, де він має мовчати.
    """
    user = await make_user(db_session, "mixed@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    undated = offer_payload(2002)
    undated.pop("created_time")
    olx.set_pages(search_payload([undated, offer_payload(2003)]))
    result = await poller.poll(instance.id)

    assert result.status is PollStatus.OK
    assert result.error is None
    # Датована картка сповіщення дає, недатована — ні: сам `_is_fresh` не
    # послаблено, сторож лише робить видимим випадок, коли він мовчить весь.
    assert result.matches == 2
    assert result.notifications == 1


async def test_the_undated_threshold_is_configurable(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Поріг — настройка: джерело з відомою часткою без дати можна затягнути."""
    monkeypatch.setattr(settings, "poll_undated_share_threshold", 0.5)
    user = await make_user(db_session, "threshold@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)
    await poller.poll(instance.id)

    undated = offer_payload(2002)
    undated.pop("created_time")
    olx.set_pages(search_payload([undated, offer_payload(2003)]))
    result = await poller.poll(instance.id)

    assert result.status is PollStatus.FAILED
    assert result.error is not None and "50%" in result.error


async def test_a_seeding_pass_without_dates_also_complains(db_session: AsyncSession) -> None:
    """Тихий перший прохід теж мусить скаржитися.

    Засіяння навмисно не створює сповіщень, тож нуль у ньому не доводить нічого
    — і саме тому зламане джерело сховалося б у ньому найкраще. Розбирається
    тут не «скільки надіслали», а «чи можна взагалі вирішити, що свіже».
    """
    user = await make_user(db_session, "seed-undated@example.com")
    instance = await make_filter(db_session, user)
    undated = offer_payload(1001)
    undated.pop("created_time")
    olx = FakeOlx(search_payload([undated]))

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.seeding is True
    assert result.status is PollStatus.FAILED
    assert result.error is not None and "часу публікації" in result.error


# ────────────────────────── координація в задачі ──────────────────────────
# Сама Celery-задача синхронна й крутить власний event loop, тож перевіряємо
# те, що вона робить до й після виклику сервісу, — `_poll`. Ні брокер, ні
# справжній Redis для цього не потрібні.


@asynccontextmanager
async def _shared_session(session: AsyncSession) -> AsyncIterator[AsyncSession]:
    """Сесія тесту у вигляді контекстного менеджера — і без закриття."""
    yield session


def use_test_session(monkeypatch: pytest.MonkeyPatch, session: AsyncSession) -> None:
    """Підставити задачі сесію тесту замість власної.

    Задача відкриває сесію через `session_factory` — тобто до справжньої бази,
    повз транзакцію тесту. Без підміни її записи телеметрії не було б ні видно,
    ні відкотити.
    """
    monkeypatch.setattr("app.tasks.polling.session_factory", lambda: _shared_session(session))


async def test_locked_filter_is_not_polled_twice(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Попереднє опитування ще йде — друге тихо виходить, а не дублює запити."""
    redis = FakeRedis(decode_responses=True)
    monkeypatch.setattr("app.tasks.polling.redis_client", redis)
    use_test_session(monkeypatch, db_session)
    user = await make_user(db_session, "locked@example.com")
    instance = await make_filter(db_session, user)
    held = filter_lock(redis, instance.id, ttl_seconds=60)
    await held.acquire()

    result = await _poll(instance.id)

    assert result is not None
    assert result.status is PollStatus.LOCKED
    await redis.aclose()


async def test_poll_waits_for_a_free_olx_slot(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Слотів немає — задача не йде в OLX, а повертається в чергу (`None`)."""
    redis = FakeRedis(decode_responses=True)
    monkeypatch.setattr("app.tasks.polling.redis_client", redis)
    use_test_session(monkeypatch, db_session)
    user = await make_user(db_session, "busy@example.com")
    instance = await make_filter(db_session, user)
    busy = [
        OlxRequestSlot(redis, slots=settings.olx_max_concurrent_requests, ttl_seconds=60)
        for _ in range(settings.olx_max_concurrent_requests)
    ]
    for slot in busy:
        assert await slot.acquire() is True

    assert await _poll(instance.id) is None
    # Лок фільтра при цьому не лишається захопленим — інакше наступна спроба
    # впиралася б уже в нього.
    assert await filter_lock(redis, instance.id, ttl_seconds=60).acquire() is True
    await redis.aclose()


# ─────────────────────────── сліди проходів ───────────────────────────
# Мета М0: після кожного походу в OLX у `poll_runs` лишається рядок — і після
# походу, якого не було, теж. Без других частка невдач брехала б у кращий бік.


async def poll_runs(session: AsyncSession) -> list[PollRun]:
    """Усі сліди проходів у порядку запису."""
    return list(await session.scalars(select(PollRun).order_by(PollRun.id)))


async def test_successful_poll_leaves_a_row(db_session: AsyncSession) -> None:
    """Прохід записує в `poll_runs` і свій підсумок, і ціну походу в OLX."""
    user = await make_user(db_session, "telemetry@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001), offer_payload(1002)]))

    result = await FilterPoller(db_session, olx).poll(instance.id)

    run = (await poll_runs(db_session))[-1]
    assert result.status is PollStatus.OK
    assert run.filter_id == instance.id
    assert run.status is PollRunStatus.OK
    assert run.seeding is True
    assert run.backoff is False
    assert (run.pages, run.offers, run.matches, run.notifications) == (1, 2, 2, 0)
    assert run.interval_seconds == instance.check_interval_seconds
    assert run.requests == 1
    assert (run.blocked, run.retries) == (0, 0)
    assert run.error is None
    assert run.finished_at >= run.started_at
    assert run.duration_ms >= 0


async def test_each_poll_counts_only_its_own_requests(db_session: AsyncSession) -> None:
    """Лічильники клієнта накопичуються — у рядок іде різниця, а не сума."""
    user = await make_user(db_session, "delta@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    poller = FilterPoller(db_session, olx)

    await poller.poll(instance.id)
    await poller.poll(instance.id)

    first, second = await poll_runs(db_session)
    assert olx.requests == 2  # той самий клієнт сходив двічі
    assert first.requests == 1
    assert second.requests == 1


async def test_blocked_poll_records_403_as_a_separate_number(db_session: AsyncSession) -> None:
    """403 видно окремим числом, а не пошуком підрядка в тексті помилки."""
    user = await make_user(db_session, "blocked@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    olx.error = OlxBlockedError(httpx.Response(403, text="denied"))

    result = await FilterPoller(db_session, olx).poll(instance.id)

    run = (await poll_runs(db_session))[-1]
    assert result.status is PollStatus.FAILED
    assert run.status is PollRunStatus.FAILED
    assert run.blocked == 1
    assert run.requests == 1
    assert run.error and "403" in run.error


async def test_unexpected_crash_still_leaves_a_row(db_session: AsyncSession) -> None:
    """Несподіваний збій — найдорожчий випадок: без рядка він виглядав би як успіх.

    Виняток при цьому йде далі, гучно: тиша замість трейсбека була б гіршою за
    дірку у вимірах.
    """
    user = await make_user(db_session, "crash@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    olx.error = RuntimeError("щось геть несподіване")

    with pytest.raises(RuntimeError):
        await FilterPoller(db_session, olx).poll(instance.id)

    run = (await poll_runs(db_session))[-1]
    assert run.status is PollRunStatus.FAILED
    assert run.error and "RuntimeError" in run.error


async def test_skipped_filter_leaves_a_row_too(db_session: AsyncSession) -> None:
    """Вимкнений фільтр — це теж факт: рядок є, походу в OLX немає."""
    user = await make_user(db_session, "off@example.com")
    instance = await make_filter(db_session, user, is_active=False)
    olx = FakeOlx(search_payload([offer_payload(1001)]))

    await FilterPoller(db_session, olx).poll(instance.id)

    run = (await poll_runs(db_session))[-1]
    assert run.status is PollRunStatus.SKIPPED
    assert run.backoff is False
    assert run.requests == 0


async def test_locked_poll_leaves_a_row(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Прохід, який не відбувся через лок, теж потрапляє у виміри."""
    redis = FakeRedis(decode_responses=True)
    monkeypatch.setattr("app.tasks.polling.redis_client", redis)
    use_test_session(monkeypatch, db_session)
    user = await make_user(db_session, "locked-run@example.com")
    instance = await make_filter(db_session, user)
    await filter_lock(redis, instance.id, ttl_seconds=60).acquire()

    await _poll(instance.id)

    run = (await poll_runs(db_session))[-1]
    assert run.filter_id == instance.id
    assert run.status is PollRunStatus.LOCKED
    assert run.requests == 0
    await redis.aclose()


async def test_busy_poll_leaves_a_row(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Брак вільного слота — власний статус, якого в `PollStatus` немає."""
    redis = FakeRedis(decode_responses=True)
    monkeypatch.setattr("app.tasks.polling.redis_client", redis)
    use_test_session(monkeypatch, db_session)
    user = await make_user(db_session, "busy-run@example.com")
    instance = await make_filter(db_session, user)
    for _ in range(settings.olx_max_concurrent_requests):
        slot = OlxRequestSlot(redis, slots=settings.olx_max_concurrent_requests, ttl_seconds=60)
        assert await slot.acquire() is True

    assert await _poll(instance.id) is None

    run = (await poll_runs(db_session))[-1]
    assert run.filter_id == instance.id
    assert run.status is PollRunStatus.BUSY
    await redis.aclose()


async def test_backoff_skip_leaves_a_row_once_per_window(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Фільтр на бекофі лишає рядок — але один на вікно, а не на кожен тік.

    Планувальник ходить кожні десять секунд і бачить пригальмований фільтр
    щоразу; рядок має означати «прохід, який не відбувся», а не «тік».
    """
    redis = FakeRedis(decode_responses=True)
    monkeypatch.setattr("app.tasks.polling.redis_client", redis)
    use_test_session(monkeypatch, db_session)
    user = await make_user(db_session, "paused@example.com")
    instance = await make_filter(db_session, user)
    backoff = FilterBackoff(redis, max_delay_seconds=settings.filter_backoff_max_seconds)
    await backoff.register_failure(instance.id, base_delay_seconds=300)

    assert await _due_filter_ids() == []
    assert await _due_filter_ids() == []  # другий тік того самого вікна

    runs = await poll_runs(db_session)
    assert len(runs) == 1
    assert runs[0].filter_id == instance.id
    assert runs[0].status is PollRunStatus.SKIPPED
    assert runs[0].backoff is True
    await redis.aclose()


async def test_broken_telemetry_does_not_break_the_poll(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """Збій запису вимірів — це попередження в лог, а не провалений прохід.

    Найправдоподібніший спосіб отримати такий збій — викотити код поперед
    міграції, тобто лишитися без таблиці; тут вона зникає рівно так само.
    """
    user = await make_user(db_session, "no-table@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    await db_session.execute(text("DROP TABLE poll_runs"))
    await db_session.commit()

    with caplog.at_level("WARNING"):
        result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.status is PollStatus.OK
    assert result.matches == 1
    assert await count(db_session, Listing) == 1
    assert await count(db_session, FilterMatch) == 1
    assert "телеметрі" in caplog.text.lower()


def test_poll_run_status_knows_every_poll_status() -> None:
    """Два переліки на одну ідею — і БД мусить знати всі значення сервісу.

    Розійтися вони можуть тільки мовчки: новий стан у `PollStatus` без
    відповідного значення в типі БД валив би вставку вже в проді.
    """
    service = {status.value for status in PollStatus}
    stored = {status.value for status in PollRunStatus}
    assert service <= stored
    # І рівно одне значення, якого сервіс не повертає ніколи.
    assert stored - service == {PollRunStatus.BUSY.value}


async def test_old_runs_are_purged_and_fresh_ones_survive(db_session: AsyncSession) -> None:
    """Строк зберігання: інакше таблиця росла б безмежно."""
    user = await make_user(db_session, "retention@example.com")
    instance = await make_filter(db_session, user)
    now = datetime.now(UTC)
    for age_days in (40, 31, 29, 0):
        moment = now - timedelta(days=age_days)
        db_session.add(
            PollRun(
                filter_id=instance.id,
                status=PollRunStatus.OK,
                started_at=moment,
                finished_at=moment,
            )
        )
    await db_session.commit()

    purged = await purge_poll_runs(db_session, retention_days=30, now=now)

    assert purged == 2
    assert len(await poll_runs(db_session)) == 2


async def test_purge_with_a_broken_retention_deletes_nothing(db_session: AsyncSession) -> None:
    """Нуль у конфізі — це помилка людини, а не команда «видалити все»."""
    user = await make_user(db_session, "zero@example.com")
    instance = await make_filter(db_session, user)
    moment = datetime.now(UTC) - timedelta(days=365)
    db_session.add(
        PollRun(
            filter_id=instance.id,
            status=PollRunStatus.OK,
            started_at=moment,
            finished_at=moment,
        )
    )
    await db_session.commit()

    assert await purge_poll_runs(db_session, retention_days=0) == 0
    assert len(await poll_runs(db_session)) == 1


async def test_deleting_a_filter_keeps_its_measurements(db_session: AsyncSession) -> None:
    """Видалення фільтра не має покращувати статистику заднім числом."""
    user = await make_user(db_session, "gone@example.com")
    instance = await make_filter(db_session, user)
    olx = FakeOlx(search_payload([offer_payload(1001)]))
    await FilterPoller(db_session, olx).poll(instance.id)

    await db_session.delete(instance)
    await db_session.commit()

    run = (await poll_runs(db_session))[-1]
    assert run.filter_id is None
    assert run.status is PollRunStatus.OK
