"""Трекінг стану відомих оголошень: активне, зникле, зміна ціни.

БД справжня (та сама, що в решті тестів), а OLX підставний **на рівні
транспорту**: у справжній `OlxClient` віддається `httpx.MockTransport`, який
відповідає 200/410/404 за id оголошення. Тобто перевіряється весь ланцюг
«статус відповіді → виняток клієнта → `OfferCheck` → рядок у базі», а не його
середина: розбір 410 і 404 — це рівно те, на чому логіка тримається, і
підмінити його заглушкою означало б не перевірити нічого.

Головне, що тут доводиться:

* 410 і 404 — **різні** події (`removed` з датою проти `unknown` без неї);
* історія росте лише на реальні зміни, інакше `listing_snapshots` розпухне;
* прохід коштує рівно стільки запитів, скільки дозволив бюджет, і витрачає їх
  на сповіщені оголошення раніше, ніж на ті, яких ніхто не бачив;
* один збій не зриває прохід.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fakeredis.aioredis import FakeRedis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.locks import ListingCheckCooldown, OlxRequestSlot
from app.models import (
    Filter,
    Listing,
    ListingSnapshot,
    ListingStatus,
    Notification,
    NotificationType,
    User,
)
from app.olx import Offer, OlxClient
from app.services.listings import ListingStore
from app.services.tracking import (
    CHECK_CADENCE,
    OLDEST_CHECK_INTERVAL,
    ListingTracker,
    check_interval,
    select_tracking_candidates,
)
from tests.test_polling import make_filter, make_user, offer_payload

#: Цей id справді віддавав 410 під час розвідки (`docs/olx-api/README.md`, §7).
GONE_OLX_ID = 893603830


# ────────────────────────────── підставний OLX ──────────────────────────────


class FakeOfferApi:
    """`GET /api/v1/offers/{id}/` з наперед заданою відповіддю на кожен id.

    Відповіді — саме такі, як їх бачили наживо: 410 з тілом `[]` (а не з
    об'єктом помилки), 404 з `{"error": ...}`, 200 з `{"data": {...}}`.
    """

    def __init__(self) -> None:
        self.offers: dict[int, dict[str, Any]] = {}
        self.gone: set[int] = set()
        self.broken: set[int] = set()
        self.blocked: set[int] = set()
        self.asked: list[int] = []

    @property
    def calls(self) -> int:
        return len(self.asked)

    def set_active(self, olx_id: int, payload: dict[str, Any]) -> None:
        self.offers[olx_id] = payload

    def set_gone(self, *olx_ids: int) -> None:
        self.gone.update(olx_ids)

    def set_broken(self, *olx_ids: int) -> None:
        """Мережа падає саме на цих оголошеннях."""
        self.broken.update(olx_ids)

    def set_blocked(self, *olx_ids: int) -> None:
        """WAF ріже запити саме до цих оголошень (HTML 403 від CloudFront)."""
        self.blocked.update(olx_ids)

    def client(self) -> OlxClient:
        return OlxClient(
            base_url="https://olx.test",
            transport=httpx.MockTransport(self._handle),
            # Пауза ввічливості й бекоф ретраїв тут лише додали б секунди:
            # обидва перевіряються тестами самого клієнта.
            min_request_interval=0,
            max_retries=0,
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        olx_id = int(request.url.path.rstrip("/").rsplit("/", 1)[-1])
        self.asked.append(olx_id)
        if olx_id in self.broken:
            raise httpx.ConnectError("з'єднання розірвано", request=request)
        if olx_id in self.blocked:
            return httpx.Response(403, text="<html>Request blocked.</html>")
        if olx_id in self.gone:
            # ⚠️ Тіло 410 — порожній масив, а не об'єкт помилки (§7).
            return httpx.Response(410, json=[])
        payload = self.offers.get(olx_id)
        if payload is None:
            return httpx.Response(
                404,
                json={"error": {"status": 404, "title": "Not Found", "detail": "Ad not found."}},
            )
        return httpx.Response(200, json={"data": payload})


@pytest.fixture
def olx() -> FakeOfferApi:
    return FakeOfferApi()


@pytest.fixture
async def redis() -> AsyncIterator[FakeRedis]:
    """Свій Redis на кожен тест — паузи перевірок не «протікають» між ними."""
    connection = FakeRedis(decode_responses=True)
    yield connection
    await connection.aclose()


# ─────────────────────────────── дані в БД ───────────────────────────────


async def seed_listing(
    session: AsyncSession,
    olx_id: int,
    *,
    seen_ago: timedelta = timedelta(days=2),
    published_ago: timedelta = timedelta(days=2),
    status: ListingStatus = ListingStatus.ACTIVE,
    **offer_fields: Any,
) -> Listing:
    """Покласти оголошення в базу тим самим кодом, що й опитування фільтра.

    `seen_ago` зсувається окремим UPDATE: `last_seen_at` пише сама БД
    (`now()`), а вибірка трекінгу дивиться саме на нього.
    """
    published_at = datetime.now(UTC) - published_ago
    offer = Offer.from_api(offer_payload(olx_id, created=published_at, **offer_fields))
    await ListingStore(session).save_many([offer])
    await session.commit()

    listing = (await session.scalars(select(Listing).where(Listing.olx_id == olx_id))).one()
    listing.last_seen_at = datetime.now(UTC) - seen_ago
    listing.status = status
    await session.commit()
    return listing


async def notify(session: AsyncSession, listing: Listing, *, email: str) -> Notification:
    """Сповіщення про оголошення — саме воно робить його пріоритетним."""
    user = await make_user(session, email)
    instance = await make_filter(session, user)
    notification = Notification(user_id=user.id, filter_id=instance.id, listing_id=listing.id)
    session.add(notification)
    await session.commit()
    return notification


async def snapshots(session: AsyncSession, listing: Listing) -> list[ListingSnapshot]:
    return list(
        await session.scalars(
            select(ListingSnapshot)
            .where(ListingSnapshot.listing_id == listing.id)
            .order_by(ListingSnapshot.id)
        )
    )


async def count(session: AsyncSession, model: Any) -> int:
    total = await session.scalar(select(func.count()).select_from(model))
    return int(total or 0)


# ────────────────────────── обов'язкові сценарії ──────────────────────────


async def test_gone_offer_becomes_removed(db_session: AsyncSession, olx: FakeOfferApi) -> None:
    """410 — надійний сигнал: оголошення зникло, і дата зникнення записана."""
    listing = await seed_listing(db_session, GONE_OLX_ID)
    olx.set_gone(GONE_OLX_ID)

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.removed == 1
    await db_session.refresh(listing)
    assert listing.status is ListingStatus.REMOVED
    assert listing.removed_at is not None
    # Зникнення — теж подія історії, інакше з бази не видно, коли саме воно сталося.
    assert [item.status for item in await snapshots(db_session, listing)] == [
        ListingStatus.ACTIVE,
        ListingStatus.REMOVED,
    ]


async def test_not_found_offer_becomes_unknown_without_removed_at(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """404 неоднозначний: `unknown`, і жодної дати зникнення."""
    listing = await seed_listing(db_session, 1001)

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.unknown == 1
    assert report.removed == 0
    await db_session.refresh(listing)
    assert listing.status is ListingStatus.UNKNOWN
    assert listing.removed_at is None


async def test_price_change_adds_snapshot_and_keeps_the_old_ones(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Зниження ціни — новий зліпок; попередні лишаються на місці."""
    published_ago = timedelta(days=2)
    listing = await seed_listing(db_session, 1001, published_ago=published_ago, price=25000)
    olx.set_active(
        1001,
        offer_payload(1001, price=19999, created=datetime.now(UTC) - published_ago),
    )

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.active == 1
    assert report.changed == 1
    prices = [int(item.price or 0) for item in await snapshots(db_session, listing)]
    assert prices == [25000, 19999]
    await db_session.refresh(listing)
    assert int(listing.price or 0) == 19999
    assert listing.status is ListingStatus.ACTIVE


async def test_currency_change_is_a_change_not_a_same_price(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """4000 UAH → 4000 USD: число те саме, подія — є.

    Найлегший спосіб втратити цю зміну — порівнювати самі числа. Тоді
    перевиставлення в іншій валюті читається як «ціна та сама», зліпок не
    пишеться, і людина, яка стежить саме за ціною, не дізнається про подію,
    заради якої стежила. `_content_changed()` тому дивиться і на `currency`.

    Ознакою «нове оголошення» це теж бути не може: `olx_id` той самий, тож
    upsert знаходить наявний рядок і `created` лишається `False`.
    """
    published_ago = timedelta(days=2)
    listing = await seed_listing(
        db_session, 1001, published_ago=published_ago, price=4000, currency="UAH"
    )
    olx.set_active(
        1001,
        offer_payload(1001, price=4000, currency="USD", created=datetime.now(UTC) - published_ago),
    )

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.active == 1
    assert report.changed == 1
    # Не «нове оголошення»: `olx_id` той самий, тож upsert оновив наявний
    # рядок, а не додав другий.
    assert await count(db_session, Listing) == 1

    # Зліпків два, і другий — саме про валюту: число в обох однакове.
    history = [
        (int(item.price or 0), item.currency) for item in await snapshots(db_session, listing)
    ]
    assert history == [(4000, "UAH"), (4000, "USD")]


async def test_price_and_currency_move_together(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Ціну й валюту оновлює один запис — розійтися вони не можуть.

    Найгірший можливий результат цієї задачі — рядок, де від старої валюти
    лишилось число, а код уже новий: 4000, що були гривнями, стають доларами.
    Це не помилка показу, це зіпсовані дані, і помітити їх постфактум нічим.

    Тест тримає інваріант з обох боків: і коли змінилось усе разом, і коли
    змінилась сама валюта. Розділить хтось цей запис на два — тут стане
    червоно.
    """
    published_ago = timedelta(days=2)
    listing = await seed_listing(
        db_session, 1001, published_ago=published_ago, price=4000, currency="UAH"
    )

    # 1. Змінюються обидва поля разом.
    olx.set_active(
        1001,
        offer_payload(1001, price=150, currency="USD", created=datetime.now(UTC) - published_ago),
    )
    async with olx.client() as client:
        await ListingTracker(db_session, client).run(budget=10)

    await db_session.refresh(listing)
    assert (int(listing.price or 0), listing.currency) == (150, "USD")

    # 2. Змінюється сама валюта — число має лишитись тим, що прийшло з OLX,
    #    а не «доїхати» від попереднього стану. Успішна перевірка щойно
    #    посунула `last_seen_at` на «зараз», тож для другого проходу
    #    оголошення треба знову зробити простроченим — тим самим UPDATE, що
    #    й у `seed_listing`.
    listing.last_seen_at = datetime.now(UTC) - timedelta(days=2)
    await db_session.commit()
    olx.set_active(
        1001,
        offer_payload(1001, price=150, currency="EUR", created=datetime.now(UTC) - published_ago),
    )
    async with olx.client() as client:
        await ListingTracker(db_session, client).run(budget=10)

    await db_session.refresh(listing)
    assert (int(listing.price or 0), listing.currency) == (150, "EUR")

    # Останній зліпок повторює рядок оголошення — обидва поля, а не одне.
    last = (await snapshots(db_session, listing))[-1]
    assert (int(last.price or 0), last.currency) == (150, "EUR")


async def test_unchanged_offer_writes_no_snapshot(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """200 без змін не додає нічого — інакше історія розпухне на порожньому місці."""
    published_ago = timedelta(days=2)
    listing = await seed_listing(db_session, 1001, published_ago=published_ago)
    olx.set_active(1001, offer_payload(1001, created=datetime.now(UTC) - published_ago))
    before = await count(db_session, ListingSnapshot)

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.active == 1
    assert report.changed == 0
    assert await count(db_session, ListingSnapshot) == before
    # Але сам факт «бачили живим» зафіксований.
    await db_session.refresh(listing)
    assert listing.last_seen_at > datetime.now(UTC) - timedelta(minutes=1)


async def test_removed_listing_is_never_checked_again(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Зникле не оживе: другий запит про нього був би витрачений даремно."""
    await seed_listing(db_session, GONE_OLX_ID, status=ListingStatus.REMOVED)
    await seed_listing(db_session, 1001)
    olx.set_gone(GONE_OLX_ID)

    async with olx.client() as client:
        await ListingTracker(db_session, client).run(budget=10)

    assert olx.asked == [1001]


async def test_budget_limits_the_pass(db_session: AsyncSession, olx: FakeOfferApi) -> None:
    """Бюджет — це ціна проходу в запитах, а не побажання."""
    for olx_id in range(1001, 1011):
        await seed_listing(db_session, olx_id)

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=3)

    assert olx.calls == 3
    assert report.checked == 3
    assert await count(db_session, Listing) == 10


async def test_notified_listings_are_checked_first(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Оголошення, якого ніхто не бачив, нікому не цікаве — воно в кінці черги."""
    # Непомічене бачили давніше, тобто за самою лише давністю воно було б першим.
    unseen = await seed_listing(db_session, 1001, seen_ago=timedelta(days=5))
    notified = await seed_listing(db_session, 1002, seen_ago=timedelta(days=1))
    await notify(db_session, notified, email="tracked@example.com")

    candidates = await select_tracking_candidates(db_session, limit=10)

    assert [target.listing_id for target in candidates] == [notified.id, unseen.id]

    async with olx.client() as client:
        await ListingTracker(db_session, client).run(budget=1)

    assert olx.asked == [notified.olx_id]
    assert unseen.olx_id not in olx.asked


async def test_network_error_does_not_break_the_pass(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Один обрив з'єднання коштує одного оголошення, а не всього проходу."""
    broken = await seed_listing(db_session, 1001, seen_ago=timedelta(days=5))
    alive = await seed_listing(db_session, 1002, seen_ago=timedelta(days=4))
    gone = await seed_listing(db_session, GONE_OLX_ID, seen_ago=timedelta(days=3))
    olx.set_broken(1001)
    olx.set_active(1002, offer_payload(1002, price=1, title="змінений"))
    olx.set_gone(GONE_OLX_ID)

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.errors == 1
    assert report.checked == 3
    assert report.active == 1 and report.removed == 1
    await db_session.refresh(broken)
    await db_session.refresh(alive)
    await db_session.refresh(gone)
    # На впалому оголошенні стан не змінився: збій — це не «зникло».
    assert broken.status is ListingStatus.ACTIVE
    assert alive.status is ListingStatus.ACTIVE
    assert gone.status is ListingStatus.REMOVED


# ─────────────────────── частота перевірок і бюджет ───────────────────────


def test_check_interval_grows_with_age() -> None:
    """Сходинка робить саме те, заради чого існує: свіже — частіше."""
    assert check_interval(timedelta(hours=2)) == timedelta(minutes=30)
    assert check_interval(timedelta(days=3)) == timedelta(hours=6)
    assert check_interval(timedelta(days=14)) == timedelta(days=1)
    assert check_interval(timedelta(days=200)) == OLDEST_CHECK_INTERVAL
    # Крок росте монотонно — інакше «рідше з віком» було б неправдою.
    steps = [interval for _, interval in CHECK_CADENCE] + [OLDEST_CHECK_INTERVAL]
    assert steps == sorted(steps)


async def test_recently_seen_listing_is_not_due(db_session: AsyncSession) -> None:
    """Щойно бачене у видачі й так свіже в базі — запит на нього зайвий."""
    await seed_listing(
        db_session, 1001, seen_ago=timedelta(minutes=5), published_ago=timedelta(hours=1)
    )

    assert await select_tracking_candidates(db_session, limit=10) == []


async def test_old_listing_is_checked_rarer_than_a_fresh_one(db_session: AsyncSession) -> None:
    """Обидва бачені 12 годин тому, але «пора» лише свіжому."""
    fresh = await seed_listing(
        db_session, 1001, seen_ago=timedelta(hours=12), published_ago=timedelta(hours=20)
    )
    await seed_listing(
        db_session, 1002, seen_ago=timedelta(hours=12), published_ago=timedelta(days=60)
    )

    candidates = await select_tracking_candidates(db_session, limit=10)

    assert [target.listing_id for target in candidates] == [fresh.id]


async def test_checked_listing_waits_for_its_next_step(
    db_session: AsyncSession, olx: FakeOfferApi, redis: FakeRedis
) -> None:
    """404 не лишає в базі мітки часу — інакше він з'їдав би бюджет щопроходу."""
    await seed_listing(db_session, 1001)
    cooldown = ListingCheckCooldown(redis)

    async with olx.client() as client:
        first = await ListingTracker(db_session, client, cooldown=cooldown).run(budget=10)
        second = await ListingTracker(db_session, client, cooldown=cooldown).run(budget=10)

    assert first.unknown == 1
    assert second.checked == 0
    assert olx.calls == 1


async def test_cooled_head_of_the_queue_does_not_starve_the_rest(
    db_session: AsyncSession, olx: FakeOfferApi, redis: FakeRedis
) -> None:
    """Черга, що починається з уже перевіреного, не має зупиняти прохід.

    Найгірший випадок реальний: 404 не зсуває `last_seen_at` (тіла оголошення
    немає), тож `unknown`-оголошення назавжди лишаються на початку черги
    «бачені найдавніше». Пауза перевірки живе в Redis, і SQL про неї не знає —
    тому вибірка з однієї сторінки цілком складалася б з них, і прохід не
    перевіряв би **нікого** до кінця їхньої паузи, тобто до тижня.
    """
    # Рівно сторінка (budget × _PAGE_FACTOR) оголошень, які завжди дають 404 і
    # бачені найдавніше, тобто стоять першими.
    for offset, olx_id in enumerate(range(2001, 2013)):
        await seed_listing(db_session, olx_id, seen_ago=timedelta(days=30 + offset))
    alive = await seed_listing(db_session, 3001, seen_ago=timedelta(days=5))
    olx.set_active(3001, offer_payload(3001))
    cooldown = ListingCheckCooldown(redis)

    async with olx.client() as client:
        for _ in range(5):
            await ListingTracker(db_session, client, cooldown=cooldown).run(budget=3)

    assert alive.olx_id in olx.asked
    await db_session.refresh(alive)
    assert alive.status is ListingStatus.ACTIVE
    # І кожен 404 витрачено рівно раз: пауза працює, догортування її не обходить.
    assert sorted(olx.asked) == sorted({*olx.asked})


async def test_blocked_head_of_the_queue_does_not_hold_it_forever(
    db_session: AsyncSession, olx: FakeOfferApi, redis: FakeRedis
) -> None:
    """403 зупиняє прохід, але не лишає оголошення першим у черзі назавжди.

    Так і було в проді: пауза після 403 не ставилась, тож кожен прохід раз на
    5 хвилин починався з того самого оголошення й на ньому ж зупинявся — решту
    не перевіряли тижнями, а збій виглядав як «WAF ріже одне оголошення».
    """
    blocked = await seed_listing(db_session, 1001, seen_ago=timedelta(days=5))
    await seed_listing(db_session, 1002, seen_ago=timedelta(days=4))
    olx.set_blocked(1001)
    olx.set_active(1002, offer_payload(1002))
    cooldown = ListingCheckCooldown(redis)

    async with olx.client() as client:
        first = await ListingTracker(db_session, client, cooldown=cooldown).run(budget=10)
        second = await ListingTracker(db_session, client, cooldown=cooldown).run(budget=10)

    assert first.stopped == "blocked"
    assert first.checked == 1
    # Другий прохід пішов далі по черзі, а не в ту саму стіну.
    assert second.stopped is None
    assert second.active == 1
    assert olx.asked == [1001, 1002]
    await db_session.refresh(blocked)
    # 403 — це не «зникло»: стан не чіпаємо.
    assert blocked.status is ListingStatus.ACTIVE


async def test_pass_stops_when_polling_took_all_slots(
    db_session: AsyncSession, olx: FakeOfferApi, redis: FakeRedis
) -> None:
    """Опитування фільтрів важливіше: слотів немає — трекінг просто йде геть."""
    await seed_listing(db_session, 1001)
    busy = OlxRequestSlot(redis, slots=1, ttl_seconds=60)
    assert await busy.acquire() is True
    gate = OlxRequestSlot(redis, slots=1, ttl_seconds=60)

    async with olx.client() as client:
        report = await ListingTracker(db_session, client, gate=gate).run(budget=10)

    assert report.stopped == "busy"
    assert report.checked == 0
    assert olx.calls == 0


async def test_slot_is_released_after_every_request(
    db_session: AsyncSession, olx: FakeOfferApi, redis: FakeRedis
) -> None:
    """Слот тримається на один запит, а не на весь прохід."""
    await seed_listing(db_session, 1001, seen_ago=timedelta(days=5))
    await seed_listing(db_session, 1002, seen_ago=timedelta(days=4))
    gate = OlxRequestSlot(redis, slots=1, ttl_seconds=60)

    async with olx.client() as client:
        report = await ListingTracker(db_session, client, gate=gate).run(budget=10)

    assert report.checked == 2
    assert gate.held is False
    # Слот вільний — опитування фільтрів забирає його одразу після проходу.
    assert await OlxRequestSlot(redis, slots=1, ttl_seconds=60).acquire() is True


# ─────────────────────────────── стани ───────────────────────────────


async def test_unknown_listing_comes_back_to_life(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """404 не вирок: наступна перевірка з 200 повертає оголошення в `active`."""
    published_ago = timedelta(days=2)
    listing = await seed_listing(
        db_session, 1001, published_ago=published_ago, status=ListingStatus.UNKNOWN
    )
    olx.set_active(1001, offer_payload(1001, created=datetime.now(UTC) - published_ago))

    async with olx.client() as client:
        await ListingTracker(db_session, client).run(budget=10)

    await db_session.refresh(listing)
    assert listing.status is ListingStatus.ACTIVE
    assert [item.status for item in await snapshots(db_session, listing)] == [
        ListingStatus.ACTIVE,
        ListingStatus.ACTIVE,
    ]


async def test_repeated_unknown_does_not_grow_the_history(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Другий 404 поспіль — не подія: стан той самий, зліпок не потрібен."""
    listing = await seed_listing(db_session, 1001)

    async with olx.client() as client:
        await ListingTracker(db_session, client).run(budget=10)
        after_first = len(await snapshots(db_session, listing))
        await ListingTracker(db_session, client).run(budget=10)

    assert len(await snapshots(db_session, listing)) == after_first


async def test_tracking_creates_only_price_drops(
    db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Єдине сповіщення, яке породжує трекінг, — «ціна впала».

    «Знайдено нове» лишається за опитуванням фільтра: трекінг ходить по вже
    відомих оголошеннях, і нового для когось відкрити не може. Ані користувача,
    ані фільтра він теж не заводить — сповіщає лише тих, хто вже є.
    Подробиці самої події — у `test_price_drop.py`.
    """
    published_ago = timedelta(days=2)
    listing = await seed_listing(db_session, 1001, published_ago=published_ago, price=25000)
    await notify(db_session, listing, email="silent@example.com")
    olx.set_active(1001, offer_payload(1001, price=100, created=datetime.now(UTC) - published_ago))

    async with olx.client() as client:
        report = await ListingTracker(db_session, client).run(budget=10)

    assert report.changed == 1
    assert report.price_drops == 1
    types = list(await db_session.scalars(select(Notification.type).order_by(Notification.id)))
    assert types == [NotificationType.NEW_LISTING, NotificationType.PRICE_DROP], (
        "до сповіщення, з якого починався тест, додалася рівно одна подія — і саме про ціну"
    )
    assert await count(db_session, User) == 1
    assert await count(db_session, Filter) == 1
