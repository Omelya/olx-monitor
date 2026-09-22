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
from app.olx.models import parse_vin, raw_vin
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
            # ⚠️ Фільтр за самою категорією, **без тексту** — і це важливо.
            # Відсів на нашому боці (`app/autoria/matching.py`) справжній: із
            # `{"query": "iveco daily"}` сюди дійшла б одна картка з трьох, і
            # тести цього файла — про ланцюг, а не про відбір — міряли б не те,
            # що збиралися. Про сам відсів є `tests/autoria/test_matching.py`.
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
    assert result.offers == 3
    listings = list(await db_session.scalars(select(Listing)))
    assert len(listings) == 3
    assert {listing.source for listing in listings} == {ListingSource.AUTO_RIA}
    assert {listing.olx_id for listing in listings} == {39879481, 40213930, 2075973}


async def test_publication_time_survives_the_whole_chain(
    db_session: AsyncSession, poller_for: Any, feed_html: str
) -> None:
    """🔴 `data-add-date` доїжджає до `listings.published_at`, а не `refreshed_at`.

    Тест розбору доводить, що парсер кладе дату в те поле; цей — що між
    парсером і БД її ніхто не переставив. Оголошення у фікстурі додали 13.08
    і підняли 05.09, тож переплутані поля тут видно неозброєним оком.
    """
    instance, poller, _ = await poller_for("dates@example.com", feed_html)
    await poller.poll(instance.id)

    bumped = await db_session.scalar(select(Listing).where(Listing.olx_id == 39879481))
    assert bumped is not None
    assert bumped.published_at is not None and bumped.refreshed_at is not None
    assert bumped.published_at.year == 2026
    assert (bumped.published_at.month, bumped.published_at.day) == (8, 13)
    assert (bumped.refreshed_at.month, bumped.refreshed_at.day) == (9, 5)
    assert bumped.published_at < bumped.refreshed_at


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
    assert result.offers == 3
    assert await _count(db_session, Listing) == 3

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

    listing = await db_session.scalar(select(Listing).where(Listing.olx_id == 39879481))
    assert listing is not None
    urls = list(
        await db_session.scalars(
            select(ListingPhoto.url)
            .where(ListingPhoto.listing_id == listing.id)
            .order_by(ListingPhoto.position)
        )
    )
    assert urls == [
        "https://cdn1.riastatic.com/photosnew/auto/photo/iveco_daily__642660056bx.webp",
        "https://cdn1.riastatic.com/photosnew/auto/photo/iveco_daily__642660056bx.jpg",
    ]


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
    assert len(queued) == 6  # три картки × два формати
    assert all("riastatic.com" in url for _, _, url in queued)


async def test_vin_survives_the_whole_chain_into_raw(
    db_session: AsyncSession, poller_for: Any, feed_html: str
) -> None:
    """🔴 VIN доїжджає до `listings.raw` у формі, яку читає звіт про авто.

    Звіт бере VIN рівно як `parse_vin(listing.raw["params"])`
    (`app/services/vehicle_report.py`), тож перевіряється саме цей виклик на
    рядку з БД, а не проміжний `Offer`. `RAW_KEPT_KEYS` при цьому не заважає:
    `params` у ньому вже є.
    """
    instance, poller, _ = await poller_for("vin@example.com", feed_html)
    await poller.poll(instance.id)

    with_vin = await db_session.scalar(select(Listing).where(Listing.olx_id == 39879481))
    assert with_vin is not None
    assert parse_vin(with_vin.raw.get("params")) == "ZCFCL35A405461141"

    # Картка з **затертим** VIN лягає без `params` — «не вказано», а не «сміття».
    masked = await db_session.scalar(select(Listing).where(Listing.olx_id == 2075973))
    assert masked is not None
    assert parse_vin(masked.raw.get("params")) is None
    assert raw_vin(masked.raw.get("params")) is None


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
