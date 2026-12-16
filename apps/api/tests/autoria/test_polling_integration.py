"""AUTO.RIA наскрізь: збережений HTML → `AutoRiaClient` → `FilterPoller` → БД.

Це найважливіший файл набору, бо він єдиний доводить, що клієнт справді
підключається туди, куди задумано. Тести розбору перевіряють парсер, тести
клієнта — HTTP; тут перевіряється те, чого не видно ні з першого, ні з другого:
**що `FilterPoller` приймає `AutoRiaClient` без жодної правки** і що сторож
`_undated_breakdown` (задача #813) справді ловить редизайн другого джерела.

Ланцюг узятий справжній від початку до кінця: справжній HTML у фікстурі,
справжній клієнт (лише транспорт підставний), справжній поллер, справжня БД.
Єдине, чого немає, — мережі.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.autoria import AutoRiaClient
from app.dedup.photos import pending_photos
from app.models import (
    Filter,
    Listing,
    ListingPhoto,
    ListingSource,
    Notification,
    PollRun,
    PollRunStatus,
    User,
)
from app.olx.models import Offer, parse_vin, raw_vin
from app.services.listings import ListingStore
from app.services.polling import FilterPoller, PollStatus


@pytest.fixture
async def poller_for(
    db_session: AsyncSession,
) -> Any:
    """Фабрика «фільтр + поллер на AUTO.RIA, який віддає задану сторінку»."""
    clients: list[AutoRiaClient] = []

    async def factory(
        email: str, html: str, *, params: dict[str, Any] | None = None
    ) -> tuple[Filter, FilterPoller, AutoRiaClient]:
        user = User(email=email, password_hash="argon2id$fake")
        db_session.add(user)
        await db_session.commit()
        instance = Filter(
            user_id=user.id,
            name="Легкові авто",
            # ⚠️ Фільтр за самою категорією, **без марки й тексту** — і це
            # важливо: марка дала б запит до каталогу, а умови — відсів, і тести
            # цього файла — про ланцюг, а не про відбір — міряли б не те. Про
            # відсів є `tests/autoria/test_matching.py`.
            params=params or {"category_id": 108},
            check_interval_seconds=300,
        )
        db_session.add(instance)
        await db_session.commit()

        client = AutoRiaClient(
            base_url="https://autoria.test",
            transport=httpx.MockTransport(lambda _: httpx.Response(200, text=html)),
            min_request_interval=0,
        )
        clients.append(client)
        # 🔴 Ось воно, головне твердження задачі: другий аргумент `FilterPoller` —
        # це `AutoRiaClient`, і поллер про це нічого не знає. Йому досить
        # структурної відповідності Protocol `OlxSearcher`.
        poller = FilterPoller(db_session, client, source=ListingSource.AUTO_RIA)
        return instance, poller, client

    yield factory

    for client in clients:
        await client.aclose()


# ─────────────────────── нормальна стрічка ───────────────────────


async def test_offers_land_in_the_database_under_their_own_source(
    db_session: AsyncSession, poller_for: Any, feed_html: str
) -> None:
    """Прохід по AUTO.RIA пише оголошення з `source = auto_ria`.

    Це те, заради чого задача #811 переносила унікальність на складений ключ:
    рядок AUTO.RIA не конфліктує з рядком OLX, навіть якщо числа id збіглися.
    """
    instance, poller, _ = await poller_for("feed@example.com", feed_html)
    result = await poller.poll(instance.id)

    assert result.status is PollStatus.OK
    assert result.offers == 6
    listings = list(await db_session.scalars(select(Listing)))
    assert len(listings) == 6
    assert {listing.source for listing in listings} == {ListingSource.AUTO_RIA}
    assert {listing.olx_id for listing in listings} == {
        40507397,
        40445730,
        40685504,
        40789309,
        40666769,
        40753523,
    }


async def test_publication_time_survives_the_whole_chain(
    db_session: AsyncSession, poller_for: Any, feed_html: str
) -> None:
    """🔴 Відносний «День тому» доїжджає до `published_at` як старша межа — дві доби.

    Тест розбору доводить, що парсер рахує саме так; цей — що між парсером і
    БД мітку ніхто не підмінив. Окремого часу підняття в новому шаблоні немає,
    і `refreshed_at` лишається порожнім, а не вигаданим.
    """
    instance, poller, _ = await poller_for("dates@example.com", feed_html)
    before = datetime.now(UTC)
    await poller.poll(instance.id)
    after = datetime.now(UTC)

    listing = await db_session.scalar(select(Listing).where(Listing.olx_id == 40507397))
    assert listing is not None
    assert listing.published_at is not None
    assert before - timedelta(days=2) <= listing.published_at <= after - timedelta(days=2)
    assert listing.refreshed_at is None


async def test_published_at_keeps_the_oldest_estimate(db_session: AsyncSession) -> None:
    """🔴 Оцінка відносного часу не «повзе» вперед від проходу до проходу.

    Та сама картка в різні проходи дає різні мітки («5 днів тому» о 10:00 і о
    10:30). `LEAST` у upsert тримає найстаршу (`app/services/listings.py`), а
    точний час OLX цим не зачеплено.
    """
    store = ListingStore(db_session, source=ListingSource.AUTO_RIA)
    old = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    newer = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    card = Offer(id=777, url="https://auto.ria.com/uk/auto_audi_a3_777.html", title="Audi A3 2018")

    await store.save_many([card.model_copy(update={"created_time": old})])
    await store.save_many([card.model_copy(update={"created_time": newer})])
    await db_session.commit()

    listing = await db_session.scalar(select(Listing).where(Listing.olx_id == 777))
    assert listing is not None
    await db_session.refresh(listing)
    assert listing.published_at == old


async def test_stale_offers_do_not_notify(
    db_session: AsyncSession, poller_for: Any, feed_html: str
) -> None:
    """Друга відсічка новизни працює й тут: усе у фікстурі старіше за поріг.

    Дати у збереженому HTML фіксовані назавжди (це справжня сторінка), тож із
    часом вони лише старішають — і `_is_fresh` мовчить. Це не недолік тесту, а
    його зміст: підняте старе оголошення сповіщення не спричиняє, і саме тому
    важливо було не переплутати `add` з `update`.
    """
    instance, poller, _ = await poller_for("stale@example.com", feed_html)
    await poller.poll(instance.id)  # засіяння
    result = await poller.poll(instance.id)

    assert result.status is PollStatus.OK
    assert result.notifications == 0
    assert await _count(db_session, Notification) == 0


# ─────────────────────── редизайн: дат немає ───────────────────────


async def test_a_feed_without_dates_fails_the_poll(
    db_session: AsyncSession, poller_for: Any, feed_without_dates: str
) -> None:
    """🔴 Фікстура без атрибутів дати → `PollStatus.FAILED`. Наскрізь.

    Це головна перевірка всієї задачі, і вона тут не про парсер, а про зчеплення:
    сторож `_undated_breakdown` написаний задачею #813 **раніше** за це джерело
    саме для того, щоб зловити його редизайн. Тест доводить, що зловить.

    Без цього рубежу прохід відзвітував би `ok` із нулем нових — тобто продукт
    перестав би сповіщати не з помилкою, а мовчки, і помітили б це через тижні.
    """
    instance, poller, _ = await poller_for("redesign@example.com", feed_without_dates)
    result = await poller.poll(instance.id)

    assert result.status is PollStatus.FAILED
    assert result.error is not None
    assert "часу публікації" in result.error
    # Робота проходу не викидається: оголошення записані, числа справжні —
    # падає лише вердикт про те, чи можна цьому проходу вірити.
    assert result.offers == 6
    assert await _count(db_session, Listing) == 6

    run = (await _poll_runs(db_session))[-1]
    assert run.status is PollRunStatus.FAILED
    assert run.error is not None and "часу публікації" in run.error


async def test_listings_from_a_dateless_feed_have_no_published_at(
    db_session: AsyncSession, poller_for: Any, feed_without_dates: str
) -> None:
    """📌 Дату ми **не вигадуємо** — у БД лягає `NULL`, а не `now()`.

    Підстановка поточного часу тут виглядала б як «нічого не зламалось» і
    перетворила б кожне старе оголошення на щойно опубліковане. Саме тому в
    `parse_kyiv_datetime` немає жодного `datetime.now()`, і саме тому сторож
    вище має що ловити.
    """
    instance, poller, _ = await poller_for("nulls@example.com", feed_without_dates)
    await poller.poll(instance.id)

    listings = list(await db_session.scalars(select(Listing)))
    assert listings
    assert all(listing.published_at is None for listing in listings)


# ─────────────────────── порожня стрічка ───────────────────────


async def test_an_empty_feed_stays_quiet(
    db_session: AsyncSession, poller_for: Any, feed_empty: str
) -> None:
    """Порожня видача — `OK` і тиша, а не злам.

    Другий бік межі, яку не можна плутати (§2.5.2, крок 7): «нуль карток» —
    нормальна робоча ситуація, і алерт на неї означав би шум щогодини.
    """
    instance, poller, _ = await poller_for("empty@example.com", feed_empty)
    result = await poller.poll(instance.id)

    assert result.status is PollStatus.OK
    assert result.error is None
    assert (result.offers, result.matches, result.notifications) == (0, 0, 0)
    assert await _count(db_session, Listing) == 0
    assert (await _poll_runs(db_session))[-1].status is PollRunStatus.OK


# ─────────────────────── фото і VIN ───────────────────────


async def test_photos_reach_listing_photos(
    db_session: AsyncSession, poller_for: Any, feed_html: str
) -> None:
    """🔴 Фото AUTO.RIA доїжджають до `listing_photos` — наскрізь, без правок.

    Це друга половина задачі #979 і єдиний рівень, де видно, що між парсером і
    базою нікому не завадив чужий CDN: `_sync_photos` пише сам рядок URL, а
    ніякого обмеження за хостом на шляху немає. Тест розбору доводить, що
    посилання дістали з розмітки; цей — що вони лягли в чергу хешування.
    """
    instance, poller, _ = await poller_for("photos@example.com", feed_html)
    await poller.poll(instance.id)

    listing = await db_session.scalar(select(Listing).where(Listing.olx_id == 40507397))
    assert listing is not None
    urls = list(
        await db_session.scalars(
            select(ListingPhoto.url)
            .where(ListingPhoto.listing_id == listing.id)
            .order_by(ListingPhoto.position)
        )
    )
    assert urls == ["https://cdn0.riastatic.com/photosnew/auto/photo/audi_a3__659795819hd.webp"]


async def test_stored_photos_are_queued_for_hashing(
    db_session: AsyncSession, poller_for: Any, feed_html: str
) -> None:
    """Записані фото справді потрапляють у вибірку `pending_photos`.

    «Долетіли до бази» і «долетіли до хешування» — різні твердження: черга
    фільтрує за `phash IS NULL` і лічильником спроб. Перевіряємо друге, бо
    саме воно було названо ціною в старому докстрінгу `parsing.py`.
    """
    instance, poller, _ = await poller_for("hashing@example.com", feed_html)
    await poller.poll(instance.id)

    queued = list(await db_session.execute(pending_photos(limit=50)))
    assert len(queued) == 6  # шість карток × одне фото в картці списку
    assert all("riastatic.com" in url for _, _, url in queued)


async def test_list_card_carries_no_vin_and_none_is_invented(
    db_session: AsyncSession, poller_for: Any, feed_html: str
) -> None:
    """📌 У картці нового шаблону VIN немає — і в `raw` його немає теж.

    Звіт про авто читає VIN рівно як `parse_vin(listing.raw["params"])`
    (`app/services/vehicle_report.py`); відсутній ключ — це «продавець не
    вказав», і саме так його й має прочитати звіт, а не як «вказано сміття».
    Рік і пробіг при цьому доїжджають — їх читає відсів.
    """
    instance, poller, _ = await poller_for("vin@example.com", feed_html)
    await poller.poll(instance.id)

    listing = await db_session.scalar(select(Listing).where(Listing.olx_id == 40507397))
    assert listing is not None
    params = listing.raw.get("params")
    assert isinstance(params, list)
    assert parse_vin(params) is None
    assert raw_vin(params) is None
    assert {"key": "motor_year", "value": 2016} in params
    assert {"key": "motor_mileage_thou", "value": 88} in params


# ─────────────────────── телеметрія ───────────────────────


async def test_request_stats_reach_poll_runs(
    db_session: AsyncSession, poller_for: Any, feed_html: str
) -> None:
    """Друга половина контракту `OlxSearcher` — `stats` — теж доїжджає.

    Прохід знімає два зрізи навколо себе й кладе різницю в `poll_runs`. Якби
    властивості не було, поллер упав би; якби вона брехала — телеметрія другого
    джерела мовчки показувала б нулі.
    """
    instance, poller, client = await poller_for("stats@example.com", feed_html)
    await poller.poll(instance.id)

    run = (await _poll_runs(db_session))[-1]
    assert run.requests >= 1
    assert run.requests == client.stats.requests
    assert run.blocked == 0


async def _count(session: AsyncSession, model: Any) -> int:
    total = await session.scalar(select(func.count()).select_from(model))
    return int(total or 0)


async def _poll_runs(session: AsyncSession) -> list[PollRun]:
    return list(await session.scalars(select(PollRun).order_by(PollRun.id)))
