"""Позначка «обране» на картці оголошення: `POST`/`DELETE /listings/{id}/watch`.

Обране в цьому сервісі — **не окрема сутність, а інший вигляд стеження**. Ці
два маршрути існують тільки тому, що `POST /watches` для позначки не годиться:
той приймає **посилання**, ходить по нього в OLX і має власний ліміт частоти.
Клік по серцю в стрічці — це оголошення, яке в базі вже лежить; іти за ним в
OLX означало б платити мережевим запитом за те, що вже відомо, і ловити 503
там, де нічого зовнішнього не потрібно.

Звідси й головні перевірки цього файлу:

1. **Дорога дешева.** Позначку можна поставити на **знятому** оголошенні —
   `POST /watches` тут відмовив би (`watch_listing_gone`), і це правильно для
   вставленого посилання, але не для рядка стрічки, який людина бачить очима.
2. **Видимість — це право доступу.** Чуже оголошення, яке до людини не
   приходило ні фільтром, ні стеженням, — 404. Не 403: 403 підтвердив би, що
   такий рядок існує.
3. **Ліміт полиці лишається лімітом** — і віддає в `details` число й тариф,
   бо саме з них фронтенд збирає діалог (`lib/watches/limit.ts`).
4. **Зняття шукає за `listing_id`.** Картка знає оголошення, а не id стеження.

⚠️ Ліміт `free` — три активні стеження (`FREE_MAX_ACTIVE_WATCHES`), і тест
спирається саме на константу, а не на власну трійку: інакше зміна тарифу
зробила б його зеленим і безглуздим одночасно.

⚠️ **Полиця за замовчуванням — `paid`, а не `free`** (`DEFAULT_PLAN` у
`app/models/user.py`). Тому тест про ліміт виставляє `free` явно: інакше він
упирався б у стелю на два десятки стежень і мовчки перевіряв би не те.
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ListingStatus, ListingWatch, User
from app.services.plans import FREE_MAX_ACTIVE_WATCHES
from tests.conftest import error_code
from tests.test_filter_listings import (
    Actor,
    make_actor,
    make_filter,
    make_found_listing,
    make_listing,
    make_match,
)


@pytest.fixture
async def owner(client: AsyncClient, db_session: AsyncSession) -> Actor:
    return await make_actor(client, db_session, "fav-owner@example.com")


@pytest.fixture
async def stranger(client: AsyncClient, db_session: AsyncSession) -> Actor:
    return await make_actor(client, db_session, "fav-stranger@example.com")


async def watch_ids(session: AsyncSession, user: User) -> list[int]:
    rows = await session.scalars(select(ListingWatch.id).where(ListingWatch.user_id == user.id))
    return list(rows)


async def set_plan(session: AsyncSession, email: str, plan: str) -> None:
    """Пересадити людину на іншу полицю — як це роблять інші тести про ліміти.

    ⚠️ `expire_all()` тут обов'язковий: тест ділить сесію з застосунком, і без
    нього сервіс прочитав би тариф зі старої копії в identity map — тобто
    перевірка ліміту мовчки міряла б не ту полицю.
    """
    await session.execute(
        text("UPDATE users SET plan = :plan WHERE email = :email"),
        {"plan": plan, "email": email},
    )
    await session.commit()
    session.expire_all()


# ─────────────────────────── позначку поставлено ───────────────────────────


async def test_favoriting_a_found_listing_creates_a_watch(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Клік по серцю в стрічці фільтра заводить справжнє стеження.

    Саме **справжнє**, а не запис у списку закладок: у відповіді — та сама
    схема `WatchRead`, що й у `/watches`, і оголошення після цього видно в
    розділі стежень з усіма сповіщеннями. Мертвий список закладок був би
    обіцянкою, якої сервіс не виконує.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_found_listing(db_session, instance, 111)

    response = await client.post(f"/listings/{listing.id}/watch", headers=owner.headers)

    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    assert body["listing"]["id"] == listing.id
    assert body["is_active"] is True
    assert await watch_ids(db_session, owner.user) == [body["id"]]


async def test_a_removed_listing_can_still_be_favorited(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Знято з продажу — не привід відмовити.

    ⚠️ Тут ці маршрути **навмисно розходяться** з `POST /watches`, який на
    знятому оголошенні віддає `watch_listing_gone`. Там людина вставляє
    посилання наосліп, і сказати «його вже немає» — єдина корисна відповідь.
    Тут вона тисне на рядок, який бачить перед собою: відмова читалася б як
    поламана кнопка. Стежити за знятим оголошенням має сенс — воно ще може
    повернутися, і саме про це прийде сповіщення.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_found_listing(db_session, instance, 112, status=ListingStatus.REMOVED)

    response = await client.post(f"/listings/{listing.id}/watch", headers=owner.headers)

    assert response.status_code == 201, response.text


async def test_favoriting_twice_is_a_conflict_with_the_existing_id(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Друга позначка — 409 з id наявного стеження, а не мовчазний дубль.

    Клієнт цього не мусить ловити: `watch_id` у картці вже казав, що позначка
    стоїть. Але дві вкладки — реальність, і тиха відповідь «створено» на
    неіснуючу дію збила б стрічку з пантелику.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_found_listing(db_session, instance, 113)
    first = await client.post(f"/listings/{listing.id}/watch", headers=owner.headers)
    assert first.status_code == 201

    second = await client.post(f"/listings/{listing.id}/watch", headers=owner.headers)

    assert second.status_code == 409
    assert error_code(second) == "watch_already_exists"
    details = second.json()["error"]["details"]
    assert str(first.json()["id"]) in {item["message"] for item in details}


# ─────────────────────────────── видимість ───────────────────────────────


async def test_a_listing_that_never_reached_you_is_not_found(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Оголошення, яке до людини не приходило, — 404.

    Воно існує в базі (його знайшов чийсь інший фільтр), але для цієї людини
    його немає. 404, а не 403: 403 підтвердив би, що рядок із таким id є, —
    тобто перетворив би перебір id на спосіб дізнатися, що ловлять інші.
    """
    listing = await make_listing(db_session, 114)

    response = await client.post(f"/listings/{listing.id}/watch", headers=owner.headers)

    assert response.status_code == 404
    assert error_code(response) == "watch_listing_not_visible"
    assert await watch_ids(db_session, owner.user) == []


async def test_someone_elses_find_stays_theirs(
    client: AsyncClient, db_session: AsyncSession, owner: Actor, stranger: Actor
) -> None:
    """Збіг у чужому фільтрі не робить оголошення видимим для мене."""
    theirs = await make_filter(db_session, stranger.user, name="чужий")
    listing = await make_found_listing(db_session, theirs, 115)

    response = await client.post(f"/listings/{listing.id}/watch", headers=owner.headers)

    assert response.status_code == 404
    assert error_code(response) == "watch_listing_not_visible"


# ──────────────────────────────── ліміт ────────────────────────────────


async def test_the_plan_limit_reports_the_number_and_the_plan(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Вичерпана полиця — 409 з лімітом і тарифом у `details`.

    ⚠️ Числа в `details` — **машинна частина контракту**, а не прикраса
    повідомлення: з них фронтенд збирає діалог («ваша полиця дозволяє N») і
    вирішує, чи взагалі показувати посилання на тарифи (`plan == "free"`).
    Якби вони поїхали в текст повідомлення, єдиним способом їх дістати став би
    розбір рядка регуляркою.
    """
    # ⚠️ Id дістаються з ORM-об'єктів **числами й до** `set_plan()`. Той
    # викликає `expire_all()`, і після нього навіть `listing.id` — не поле в
    # пам'яті, а похід у базу: всередині `await client.post(...)` він трапляється
    # поза greenlet-контекстом і падає `MissingGreenlet` замість помилки по суті.
    # Тобто expire б'є не лише по `owner.user`, а по всьому, що лишилося в
    # identity map. Той самий порядок і з тієї ж причини — у
    # `test_channel_plan_limits.py`.
    instance = await make_filter(db_session, owner.user)
    listing_ids = [
        (await make_found_listing(db_session, instance, 200 + index)).id
        for index in range(FREE_MAX_ACTIVE_WATCHES)
    ]
    extra_id = (await make_found_listing(db_session, instance, 299)).id
    await set_plan(db_session, "fav-owner@example.com", "free")

    for listing_id in listing_ids:
        assert (
            await client.post(f"/listings/{listing_id}/watch", headers=owner.headers)
        ).status_code == 201

    response = await client.post(f"/listings/{extra_id}/watch", headers=owner.headers)

    assert response.status_code == 409
    assert error_code(response) == "watch_limit_reached"
    details = {item["field"]: item["message"] for item in response.json()["error"]["details"]}
    assert details["limit"] == str(FREE_MAX_ACTIVE_WATCHES)
    assert details["plan"] == "free"


# ─────────────────────────── позначку знято ───────────────────────────


async def test_unfavoriting_removes_the_watch_by_listing_id(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Зняття шукає стеження за оголошенням, а не за id стеження.

    Картка у стрічці знає, яке це оголошення; змушувати її спершу дізнатися
    id стеження означало б додати запит рівно заради того, щоб назвати те
    саме іншим числом.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_found_listing(db_session, instance, 116)
    assert (
        await client.post(f"/listings/{listing.id}/watch", headers=owner.headers)
    ).status_code == 201

    response = await client.delete(f"/listings/{listing.id}/watch", headers=owner.headers)

    assert response.status_code == 204
    assert await watch_ids(db_session, owner.user) == []


async def test_unfavoriting_what_was_never_favorited_is_not_found(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Зняти неіснуючу позначку — 404, а не тихий 204.

    Спокуса відповісти 204 («стану досягнуто») тут є, але вона шкідлива: 204 на
    оголошення, якого людина ніколи не позначала, приховав би від фронтенду
    розсинхрон між тим, що намальовано в картці, і тим, що є в базі.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_found_listing(db_session, instance, 117)

    response = await client.delete(f"/listings/{listing.id}/watch", headers=owner.headers)

    assert response.status_code == 404
    assert error_code(response) == "watch_not_found"


async def test_favoriting_survives_a_round_trip(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """Поставити → зняти → поставити знову. Ліміт при цьому не «протікає».

    Перевірка саме на те, що зняття справді звільняє слот: якби видалення
    лишало рядок, третій крок упав би в `watch_limit_reached` на порожній
    полиці — і зламалося б це лише в людини, яка активно користується
    позначкою.
    """
    instance = await make_filter(db_session, owner.user)
    listing = await make_found_listing(db_session, instance, 118)

    assert (
        await client.post(f"/listings/{listing.id}/watch", headers=owner.headers)
    ).status_code == 201
    assert (
        await client.delete(f"/listings/{listing.id}/watch", headers=owner.headers)
    ).status_code == 204
    again = await client.post(f"/listings/{listing.id}/watch", headers=owner.headers)

    assert again.status_code == 201


# ─────────────────── позначка видно у списках ───────────────────


async def test_the_feed_shows_which_listings_are_favorited(
    client: AsyncClient, db_session: AsyncSession, owner: Actor
) -> None:
    """`watch_id` у стрічці фільтра — те, чим картка малює зафарбоване серце.

    Без цього поля стрічка після перезавантаження показувала б порожні серця
    на вже позначених оголошеннях, і позначка виглядала б такою, що
    «не зберігається».
    """
    instance = await make_filter(db_session, owner.user)
    plain = await make_found_listing(db_session, instance, 119)
    favorite = await make_found_listing(db_session, instance, 120)
    created = await client.post(f"/listings/{favorite.id}/watch", headers=owner.headers)
    assert created.status_code == 201

    response = await client.get(f"/filters/{instance.id}/listings", headers=owner.headers)

    assert response.status_code == 200, response.text
    marks = {item["id"]: item["watch_id"] for item in response.json()["items"]}
    assert marks[favorite.id] == created.json()["id"]
    assert marks[plain.id] is None


async def test_a_strangers_watch_is_not_my_mark(
    client: AsyncClient, db_session: AsyncSession, owner: Actor, stranger: Actor
) -> None:
    """Позначка чужої людини на тому самому оголошенні мене не стосується.

    ⚠️ Найтихіша з можливих помилок у цій задачі: підзапит `watch_id_of()` без
    умови на власника віддавав би **чуже** стеження, і в стрічці зафарбувалося
    б серце, якого людина не ставила, — а клік по ньому пішов би видаляти
    чужий рядок.
    """
    # Одне оголошення, яке знайшли обидва фільтри — і мій, і чужий.
    mine = await make_filter(db_session, owner.user)
    theirs = await make_filter(db_session, stranger.user, name="чужий")
    shared = await make_found_listing(db_session, mine, 121)
    await make_match(db_session, theirs, shared)

    # Позначку ставить чужа людина — їй оголошення теж видно, через свій фільтр.
    created = await client.post(f"/listings/{shared.id}/watch", headers=stranger.headers)
    assert created.status_code == 201, created.text

    response = await client.get(f"/filters/{mine.id}/listings", headers=owner.headers)

    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["watch_id"] is None
