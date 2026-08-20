"""Стрічка фільтра: `GET /filters/{id}/listings`.

Головний тест тут — `test_cursor_survives_insertion_between_pages`: саме заради
нього пагінація курсорна, а не `limit`/`offset`. Стрічка поповнюється **згори**,
і при offset нова знахідка між двома запитами зсунула б вікно — другий рядок
першої сторінки приїхав би ще раз як перший рядок другої. Курсор описує місце в
порядку, а не номер рядка, тож вставка згори на нього не впливає.

Решта доводить те, без чого стрічка не працює: чужий фільтр — 404, а не порожній
список; порожній фільтр — навпаки, порожній список, а не 404; фото підтягується
вже з підставленим розміром; курсор віддає рівно наступну порцію, без дублів і
пропусків.

⚠️ `matched_at` скрізь виставляється явно. Тест живе в одній транзакції, а
`now()` у Postgres — час її початку: покластися на `server_default` означало б
отримати всі збіги з однаковою міткою й не перевірити ні порядок, ні курсор.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Filter, FilterMatch, Listing, ListingPhoto, ListingStatus, User
from tests.conftest import auth_headers, create_user_with_tokens, error_code

#: Точка відліку всіх міток — щоб «раніше» і «пізніше» читалися очима.
NOW = datetime(2026, 8, 13, 18, 0, tzinfo=UTC)

PHOTO_TEMPLATE = "https://ireland.apollo.olxcdn.com:443/v1/files/x-UA/image;s={width}x{height}"


# ───────────────────────────── дані в базі ─────────────────────────────


async def make_filter(session: AsyncSession, user: User, *, name: str = "iPhone 15") -> Filter:
    instance = Filter(user_id=user.id, name=name, params={"query": "iphone 15"})
    session.add(instance)
    await session.commit()
    return instance


async def make_listing(session: AsyncSession, olx_id: int, **overrides: Any) -> Listing:
    values: dict[str, Any] = {
        "olx_id": olx_id,
        "url": f"https://www.olx.ua/d/uk/obyavlenie/test-ID{olx_id}.html",
        "title": "iPhone 15 Pro 256GB",
        "description": "Продам терміново",
        "price": Decimal("25000.00"),
        "currency": "UAH",
        "published_at": NOW - timedelta(hours=2),
        "raw": {},
    }
    values.update(overrides)
    listing = Listing(**values)
    session.add(listing)
    await session.commit()
    return listing


async def make_match(
    session: AsyncSession,
    instance: Filter,
    listing: Listing,
    *,
    matched_at: datetime = NOW,
) -> FilterMatch:
    match = FilterMatch(filter_id=instance.id, listing_id=listing.id, matched_at=matched_at)
    session.add(match)
    await session.commit()
    return match


async def make_found_listing(
    session: AsyncSession,
    instance: Filter,
    olx_id: int,
    *,
    matched_at: datetime = NOW,
    **overrides: Any,
) -> Listing:
    """Оголошення разом зі збігом — типовий рядок стрічки одним викликом."""
    listing = await make_listing(session, olx_id, **overrides)
    await make_match(session, instance, listing, matched_at=matched_at)
    return listing


async def get_user(session: AsyncSession, email: str) -> User:
    user = await session.scalar(select(User).where(User.email == email))
    assert user is not None
    return user


# ────────────────────────────── фікстури ──────────────────────────────


class Actor:
    """Користувач разом із заголовком авторизації — щоб не тягати обидва."""

    def __init__(self, user: User, headers: dict[str, str]) -> None:
        self.user = user
        self.headers = headers


async def make_actor(client: AsyncClient, session: AsyncSession, email: str) -> Actor:
    tokens = await create_user_with_tokens(client, email)
    return Actor(await get_user(session, email), auth_headers(tokens["access_token"]))


@pytest.fixture
async def owner(client: AsyncClient, db_session: AsyncSession) -> Actor:
    return await make_actor(client, db_session, "owner@example.com")


@pytest.fixture
async def stranger(client: AsyncClient, db_session: AsyncSession) -> Actor:
    return await make_actor(client, db_session, "stranger@example.com")


async def feed(client: AsyncClient, actor: Actor, filter_id: int, **params: Any) -> dict[str, Any]:
    response = await client.get(
        f"/filters/{filter_id}/listings", params=params, headers=actor.headers
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def olx_ids(page: dict[str, Any]) -> list[int]:
    return [item["olx_id"] for item in page["items"]]


# ───────────────────────────── доступ ─────────────────────────────


async def test_requires_authentication(client: AsyncClient, db_session: AsyncSession) -> None:
    response = await client.get("/filters/1/listings")
    assert response.status_code == 401


async def test_foreign_filter_is_not_found(
    client: AsyncClient, db_session: AsyncSession, owner: Actor, stranger: Actor
) -> None:
    """Чужий фільтр — 404, як і неіснуючий: інакше перебором id було б видно, що він є.

    Саме 404, а не порожня стрічка: порожній список означає «фільтр нічого не
    знайшов», і сплутати ці два стани не можна.
    """
    theirs = await make_filter(db_session, stranger.user)
    await make_found_listing(db_session, theirs, 111)

    response = await client.get(f"/filters/{theirs.id}/listings", headers=owner.headers)

    assert response.status_code == 404
    assert error_code(response) == "filter_not_found"


async def test_unknown_filter_is_not_found(client: AsyncClient, owner: Actor) -> None:
    response = await client.get("/filters/999999/listings", headers=owner.headers)
    assert response.status_code == 404
    assert error_code(response) == "filter_not_found"


async def test_only_own_matches_are_visible(
    client: AsyncClient, db_session: AsyncSession, owner: Actor, stranger: Actor
) -> None:
    """Те саме оголошення в чужому фільтрі не потрапляє в нашу стрічку.

    `listings` глобальні, тож перевіряється саме зв'язок `filter_matches`, а не
    оголошення: воно тут буквально одне на двох.
    """
    mine = await make_filter(db_session, owner.user, name="мій")
    theirs = await make_filter(db_session, stranger.user, name="чужий")
    shared = await make_listing(db_session, 222)
    only_theirs = await make_listing(db_session, 223)
    await make_match(db_session, mine, shared)
    await make_match(db_session, theirs, shared)
    await make_match(db_session, theirs, only_theirs)

    page = await feed(client, owner, mine.id)

    assert olx_ids(page) == [222]


# ───────────────────────────── вміст рядка ─────────────────────────────


async def test_empty_filter_returns_empty_list(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Новий фільтр ще нічого не знайшов — це нормальна відповідь, а не 404."""
    instance = await make_filter(db_session, owner.user)

    page = await feed(client, owner, instance.id)

    assert page["items"] == []
    assert page["next_cursor"] is None


async def test_row_carries_the_card(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Рівно те, з чого фронт малює картку, — і фото вже з підставленим розміром."""
    instance = await make_filter(db_session, owner.user)
    listing = await make_found_listing(db_session, instance, 300, matched_at=NOW)
    db_session.add(ListingPhoto(listing_id=listing.id, url=PHOTO_TEMPLATE, position=0))
    db_session.add(ListingPhoto(listing_id=listing.id, url=PHOTO_TEMPLATE + "second", position=1))
    await db_session.commit()

    [item] = (await feed(client, owner, instance.id))["items"]

    assert item["id"] == listing.id
    assert item["olx_id"] == 300
    assert item["title"] == "iPhone 15 Pro 256GB"
    assert item["url"] == listing.url
    assert item["price"] == "25000.00"
    assert item["currency"] == "UAH"
    assert item["status"] == "active"
    assert item["published_at"] is not None
    assert item["matched_at"] == "2026-08-13T18:00:00Z"
    # Перше фото за позицією, і вже готове до показу, а не шаблон CDN.
    assert item["photo_url"] == PHOTO_TEMPLATE.replace("{width}x{height}", "400x400")


async def test_listing_without_photos_stays_in_the_feed(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """`LEFT JOIN LATERAL`, а не `JOIN`: оголошення без фото не має зникати."""
    instance = await make_filter(db_session, owner.user)
    await make_found_listing(db_session, instance, 301)

    [item] = (await feed(client, owner, instance.id))["items"]

    assert item["olx_id"] == 301
    assert item["photo_url"] is None


async def test_removed_listing_keeps_its_status(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Знятого з OLX зі стрічки не викидають — його показують як `removed`."""
    instance = await make_filter(db_session, owner.user)
    await make_found_listing(
        db_session, instance, 302, status=ListingStatus.REMOVED, removed_at=NOW
    )

    [item] = (await feed(client, owner, instance.id))["items"]

    assert item["status"] == "removed"


async def test_newest_matches_first(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    instance = await make_filter(db_session, owner.user)
    for index in range(3):
        await make_found_listing(
            db_session, instance, 400 + index, matched_at=NOW + timedelta(minutes=index)
        )

    page = await feed(client, owner, instance.id)

    assert olx_ids(page) == [402, 401, 400]


# ───────────────────────────── пагінація ─────────────────────────────


async def test_cursor_walks_the_whole_feed_without_gaps_or_repeats(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """П'ять збігів по два — рівно ті самі п'ять рядків, кожен один раз."""
    instance = await make_filter(db_session, owner.user)
    for index in range(5):
        await make_found_listing(
            db_session, instance, 500 + index, matched_at=NOW + timedelta(minutes=index)
        )

    seen: list[int] = []
    cursor: str | None = None
    for _ in range(3):
        params: dict[str, Any] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        page = await feed(client, owner, instance.id, **params)
        seen.extend(olx_ids(page))
        cursor = page["next_cursor"]

    assert seen == [504, 503, 502, 501, 500]
    # Хвіст стрічки — `next_cursor: null`, а не порожня сторінка «про всяк випадок».
    assert cursor is None


async def test_last_page_has_no_next_cursor(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Рівно `limit` рядків і більше нічого — курсора вже немає.

    Саме тому запит бере на рядок більше, ніж просили: інакше «сторінка повна»
    і «є що далі» неможливо було б розрізнити, і клієнт робив би зайвий запит.
    """
    instance = await make_filter(db_session, owner.user)
    for index in range(2):
        await make_found_listing(
            db_session, instance, 600 + index, matched_at=NOW + timedelta(minutes=index)
        )

    page = await feed(client, owner, instance.id, limit=2)

    assert olx_ids(page) == [601, 600]
    assert page["next_cursor"] is None


async def test_cursor_survives_insertion_between_pages(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """⭐ Головний тест: новий збіг між сторінками не зсуває вікно.

    Заради цього вся keyset-пагінація й потрібна. З `offset=2` після вставки
    двох свіжих збігів другий запит віддав би `[703, 702]` — тобто **обидва**
    рядки першої сторінки ще раз, а `701` і `700` не показав би взагалі.
    Курсор описує місце в порядку, а не номер рядка, тож продовження стрічки
    від нього не залежить від того, скільки додалося згори.
    """
    instance = await make_filter(db_session, owner.user)
    for index in range(4):
        await make_found_listing(
            db_session, instance, 700 + index, matched_at=NOW + timedelta(minutes=index)
        )

    first = await feed(client, owner, instance.id, limit=2)
    assert olx_ids(first) == [703, 702]

    # Воркер дописав дві свіжі знахідки — рівно те, що ламає offset.
    for index in range(2):
        await make_found_listing(
            db_session, instance, 800 + index, matched_at=NOW + timedelta(hours=1, minutes=index)
        )

    second = await feed(client, owner, instance.id, limit=2, cursor=first["next_cursor"])

    assert olx_ids(second) == [701, 700]
    assert second["next_cursor"] is None


async def test_cursor_does_not_split_matches_of_one_pass(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Збіги з однаковим `matched_at` теж гортаються без дублів і пропусків.

    Один прохід воркера пише всі свої збіги з тією самою міткою (`now()` — час
    транзакції), тож `matched_at` сам по собі місця в порядку не задає. Другий
    ключ курсора — `filter_matches.id`; без нього ця сторінка або повторила б
    рядок, або перестрибнула через нього.
    """
    instance = await make_filter(db_session, owner.user)
    for index in range(4):
        await make_found_listing(db_session, instance, 900 + index, matched_at=NOW)

    seen: list[int] = []
    cursor: str | None = None
    for _ in range(2):
        params: dict[str, Any] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        page = await feed(client, owner, instance.id, **params)
        seen.extend(olx_ids(page))
        cursor = page["next_cursor"]

    assert sorted(seen) == [900, 901, 902, 903]
    assert len(set(seen)) == 4


async def test_broken_cursor_is_rejected(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Нечитаний курсор — 422, а не мовчазний початок стрічки.

    Клієнт бере курсор лише з нашої ж попередньої відповіді, тож зіпсований
    курсор — це помилка клієнта, і віддавати замість неї не ту порцію означало
    б ховати баг.
    """
    instance = await make_filter(db_session, owner.user)
    await make_found_listing(db_session, instance, 950)

    response = await client.get(
        f"/filters/{instance.id}/listings",
        params={"cursor": "не-курсор"},
        headers=owner.headers,
    )

    assert response.status_code == 422
    assert error_code(response) == "invalid_cursor"


async def test_cursor_of_another_filter_stays_within_this_filter(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Курсор — це місце в порядку, а не перепустка: чужих рядків він не відкриває.

    Підставити курсор із стрічки іншого фільтра синтаксично можна, і відповідь
    від цього не ламається: `filter_id` однаково лишається в `WHERE`, тож
    видно рівно оголошення запитаного фільтра.
    """
    mine = await make_filter(db_session, owner.user, name="мій")
    other = await make_filter(db_session, owner.user, name="інший")
    await make_found_listing(db_session, mine, 960, matched_at=NOW)
    for index in range(2):
        await make_found_listing(
            db_session, other, 970 + index, matched_at=NOW + timedelta(minutes=index)
        )

    borrowed = (await feed(client, owner, other.id, limit=1))["next_cursor"]
    assert borrowed is not None

    page = await feed(client, owner, mine.id, cursor=borrowed)

    assert set(olx_ids(page)) <= {960}
