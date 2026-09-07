"""Адмінка по користувачах: доступ, агрегати, приватність, блокування, журнал.

Чотири групи тверджень, і кожна закриває свій клас помилки.

**Доступ.** Хто куди проходить і чи однакові відмови. Найдорожча помилка тут
не «пустили не того», а «відмова різна» — за різницею відповідей сторонній
з'ясовує власний рівень доступу й зайняті ідентифікатори.

**Числа.** Агрегати рахуються правильно **і** сталою кількістю запитів.
Друге перевіряється лічильником: маршрут із п'ятьма підзапитами на рядок
віддав би ті самі числа, тож твердженням про результат N+1 не ловиться.

**Приватність.** У відповідях немає ні вмісту чужих даних, ні секретів. Тест
шукає рядки в серіалізованій відповіді, а не звіряє перелік полів схеми:
перше ловить і поле, додане в схему завтра, і випадковий `model_dump()` моделі.

**Підзвітність.** Кожна дія лишає рядок у журналі, а **впала дія не лишає**.
Обидва боки потрібні: журнал, у якому є сліди від того, чого не сталося, не
кращий за журнал без слідів.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AdminAuditLog,
    Filter,
    FilterMatch,
    Listing,
    ListingWatch,
    Notification,
    NotificationChannel,
    PollRun,
    User,
)
from app.models.enums import (
    ListingSource,
    ListingStatus,
    NotificationType,
    PollRunStatus,
    WatchStatus,
)
from app.models.user import Role
from tests.conftest import (
    DEFAULT_PASSWORD,
    QueryCounter,
    auth_headers,
    count_queries,
    create_user_with_tokens,
    error_code,
)
from tests.test_admin_access import set_role

pytestmark = pytest.mark.anyio


# ──────────────────────────────── хелпери ─────────────────────────────────


async def make_actor(
    client: AsyncClient,
    session: AsyncSession,
    email: str,
    role: Role,
    *,
    with_mfa: bool = True,
) -> dict[str, str]:
    """Зареєструвати людину, видати їй роль і повернути токени.

    Через `set_role()` з `tests/test_admin_access.py`, а не власною копією:
    той хелпер разом із роллю вмикає 2FA, без якої адмінські гейти не пускають
    (`_require_admin_mfa` в `app/api/deps.py`). Друга копія цього знання рано
    чи пізно розійшлася б із гейтом і давала б незрозумілі 403.
    """
    tokens = await create_user_with_tokens(client, email)
    await set_role(session, email, role, with_mfa=with_mfa)
    return tokens


async def add_users(session: AsyncSession, *emails: str) -> list[User]:
    """Завести акаунти **повз HTTP** — для тестів, яким потрібна купа рядків.

    🔴 Через `POST /auth/register` тут не можна: реєстрація обмежена п'ятьма
    спробами з адреси на годину (`REGISTER_PER_IP`), а тестовий клієнт ходить з
    однієї адреси. Шостий `create_user_with_tokens()` у тесті дає `429` — і це
    правильна поведінка сервісу, а не завада, яку треба вимкнути.

    Ці акаунти потрібні лише як **рядки в переліку**: у них ніхто не входить,
    тож ні пароля, ні підтвердження пошти вони не потребують. Хто перевіряє
    вхід чи гейти, реєструється звичайним шляхом.
    """
    users = [User(email=email, password_hash="x") for email in emails]
    session.add_all(users)
    await session.commit()
    return users


async def user_id_of(session: AsyncSession, email: str) -> int:
    session.expire_all()
    user_id = await session.scalar(select(User.id).where(User.email == email))
    assert user_id is not None, f"немає користувача {email}"
    return int(user_id)


async def audit_rows(session: AsyncSession) -> list[AdminAuditLog]:
    """Усі рядки журналу, найстаріші згори — за зразком `test_admin_audit.py`."""
    session.expire_all()
    return list((await session.scalars(select(AdminAuditLog).order_by(AdminAuditLog.id))).all())


async def seed_load(
    session: AsyncSession,
    user: User,
    *,
    active_filters: int = 0,
    inactive_filters: int = 0,
    active_watches: int = 0,
    deleted_watches: int = 0,
    live_listings: int = 0,
    removed_listings: int = 0,
    notifications: int = 0,
    stale_notifications: int = 0,
    poll_runs: int = 0,
    requests_each: int = 0,
    channels: int = 0,
) -> None:
    """Засіяти акаунт даними так, щоб кожен агрегат мав що рахувати **і** що не рахувати.

    Пари «активне / неактивне» скрізь навмисні: тест, у якому є лише те, що
    має рахуватися, проходить і на запиті без жодного `WHERE`. Тобто без
    від'ємних прикладів він перевіряє не агрегат, а наявність рядків у базі.
    """
    now = datetime.now(UTC)
    filters: list[Filter] = []
    for index in range(active_filters + inactive_filters):
        row = Filter(
            user_id=user.id,
            name=f"фільтр {index}",
            params={"query": "iphone"},
            check_interval_seconds=300,
            is_active=index < active_filters,
        )
        session.add(row)
        filters.append(row)
    await session.flush()

    listings: list[Listing] = []
    for index in range(live_listings + removed_listings):
        # `olx_id` — BIGINT, унікальний у парі з `source`, тож ідентифікатори
        # розводяться по користувачах арифметикой, а не рядком.
        olx_id = user.id * 1000 + index
        listing = Listing(
            olx_id=olx_id,
            source=ListingSource.OLX,
            url=f"https://olx.ua/{olx_id}",
            title=f"оголошення {index}",
            status=ListingStatus.ACTIVE if index < live_listings else ListingStatus.REMOVED,
            first_seen_at=now,
            last_seen_at=now,
        )
        session.add(listing)
        listings.append(listing)
    await session.flush()

    # Усі оголошення чіпляються до ПЕРШОГО активного фільтра — так число
    # `listings_in_progress` не залежить від того, скільки фільтрів у сівбі.
    if listings and active_filters:
        for listing in listings:
            session.add(FilterMatch(filter_id=filters[0].id, listing_id=listing.id))

    for index in range(active_watches + deleted_watches):
        watch_olx_id = user.id * 1000 + 500 + index
        watch_listing = Listing(
            olx_id=watch_olx_id,
            source=ListingSource.OLX,
            url=f"https://olx.ua/{watch_olx_id}",
            title=f"стеження {index}",
            status=ListingStatus.ACTIVE,
            first_seen_at=now,
            last_seen_at=now,
        )
        session.add(watch_listing)
        await session.flush()
        session.add(
            ListingWatch(
                user_id=user.id,
                listing_id=watch_listing.id,
                check_interval_seconds=600,
                is_active=True,
                # `deleted` не рахується: воркер за таким стеженням більше не
                # ходить ніколи, тож навантаження воно не створює.
                status=WatchStatus.ACTIVE if index < active_watches else WatchStatus.DELETED,
            )
        )

    if notifications or stale_notifications:
        assert filters, "сповіщенню потрібен фільтр-джерело"
        notification_listing = listings[0] if listings else None
        if notification_listing is None:
            notification_olx_id = user.id * 1000 + 900
            notification_listing = Listing(
                olx_id=notification_olx_id,
                source=ListingSource.OLX,
                url=f"https://olx.ua/{notification_olx_id}",
                title="для сповіщення",
                status=ListingStatus.ACTIVE,
                first_seen_at=now,
                last_seen_at=now,
            )
            session.add(notification_listing)
            await session.flush()
        for index in range(notifications + stale_notifications):
            fresh = index < notifications
            session.add(
                Notification(
                    user_id=user.id,
                    filter_id=filters[0].id,
                    listing_id=notification_listing.id,
                    type=NotificationType.NEW_LISTING,
                    event_key=f"{user.id}-{index}",
                    # Позавчорашні — щоб довести, що вікно доби справді ріже.
                    created_at=now if fresh else now - timedelta(days=2),
                )
            )

    for index in range(poll_runs):
        assert filters, "проходу потрібен фільтр"
        session.add(
            PollRun(
                filter_id=filters[0].id,
                status=PollRunStatus.OK,
                started_at=now - timedelta(minutes=index),
                finished_at=now - timedelta(minutes=index),
                duration_ms=10,
                requests=requests_each,
            )
        )

    for index in range(channels):
        session.add(
            NotificationChannel(
                user_id=user.id,
                type="telegram",
                config={"chat_id": 100 + index},
                is_active=True,
            )
        )
    await session.commit()


# ─────────────────────────────── доступ ───────────────────────────────────


ALL_ROUTES: list[tuple[str, str]] = [
    ("GET", "/admin/users"),
    ("GET", "/admin/users/{id}"),
    ("GET", "/admin/users/{id}/audit"),
    ("GET", "/admin/audit"),
    ("POST", "/admin/users/{id}/block"),
    ("POST", "/admin/users/{id}/unblock"),
    ("POST", "/admin/users/{id}/role"),
]


def _body_for(path: str) -> dict[str, object] | None:
    if path.endswith("/role"):
        return {"role": "moderator", "reason": "тест"}
    if path.endswith("/block"):
        return {"reason": "тест"}
    if path.endswith("/unblock"):
        return {}
    return None


async def call(
    client: AsyncClient, method: str, path: str, tokens: dict[str, str], target_id: int
) -> Response:
    url = path.format(id=target_id)
    body = _body_for(path)
    headers = auth_headers(tokens["access_token"])
    if method == "GET":
        return await client.get(url, headers=headers)
    return await client.post(url, headers=headers, json=body or {})


@pytest.mark.parametrize(("method", "path"), ALL_ROUTES)
async def test_plain_user_sees_nothing(
    client: AsyncClient, db_session: AsyncSession, method: str, path: str
) -> None:
    """Звичайний користувач не проходить у жоден адмінський маршрут."""
    tokens = await create_user_with_tokens(client, "plain-nothing@example.com")
    target = await create_user_with_tokens(client, "plain-target@example.com")
    assert target
    target_id = await user_id_of(db_session, "plain-target@example.com")

    response = await call(client, method, path, tokens, target_id)
    assert response.status_code == 403, response.text
    assert error_code(response) == "admin_required"


@pytest.mark.parametrize(("method", "path"), ALL_ROUTES)
async def test_admin_without_mfa_passes_nothing(
    client: AsyncClient, db_session: AsyncSession, method: str, path: str
) -> None:
    """🔴 Адмін без 2FA не проходить у жоден із нових маршрутів.

    Роль сама по собі перепусткою не є (`_require_admin_mfa` в
    `app/api/deps.py`), і перевіряти це треба на **кожному** маршруті: гейт
    стоїть у залежності, але залежність до маршруту треба ще підключити, і
    забутий `ModeratorUser` виглядав би в дифі як звичайний рядок.
    """
    tokens = await make_actor(
        client, db_session, "nomfa-admin@example.com", Role.SUPERADMIN, with_mfa=False
    )
    target_id = await user_id_of(db_session, "nomfa-admin@example.com")

    response = await call(client, method, path, tokens, target_id)
    assert response.status_code == 403, response.text
    assert error_code(response) == "admin_mfa_required"


async def test_moderator_reads_the_list_and_the_card(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Модератор бачить перелік і картку — це і є його робота."""
    tokens = await make_actor(client, db_session, "mod-read@example.com", Role.MODERATOR)
    await create_user_with_tokens(client, "mod-read-target@example.com")
    target_id = await user_id_of(db_session, "mod-read-target@example.com")

    listing = await client.get("/admin/users", headers=auth_headers(tokens["access_token"]))
    assert listing.status_code == 200, listing.text

    card = await client.get(
        f"/admin/users/{target_id}", headers=auth_headers(tokens["access_token"])
    )
    assert card.status_code == 200, card.text
    assert card.json()["email"] == "mod-read-target@example.com"


async def test_moderator_cannot_change_plan_or_role(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Модератор не міняє ні полицю, ні роль — і відмова та сама, що стороннім.

    🔴 Друге твердження важливіше за перше: якби модераторові відмовляли
    інакше, ніж звичайному користувачеві, будь-хто з'ясував би власний рівень
    доступу перебором маршрутів. Тому тут звіряються **тіла** обох відповідей.
    """
    moderator = await make_actor(client, db_session, "mod-limits@example.com", Role.MODERATOR)
    plain = await create_user_with_tokens(client, "mod-limits-plain@example.com")
    await create_user_with_tokens(client, "mod-limits-target@example.com")
    target_id = await user_id_of(db_session, "mod-limits-target@example.com")

    plan_body = {"plan": "paid"}
    role_body = {"role": "moderator", "reason": "спроба"}

    for url, body in (
        (f"/admin/users/{target_id}/plan", plan_body),
        (f"/admin/users/{target_id}/role", role_body),
    ):
        as_moderator = await client.post(
            url, headers=auth_headers(moderator["access_token"]), json=body
        )
        as_plain = await client.post(url, headers=auth_headers(plain["access_token"]), json=body)
        assert as_moderator.status_code == 403, as_moderator.text
        assert as_moderator.json() == as_plain.json(), (
            "відмова модераторові відрізняється від відмови сторонньому — це оракул"
        )


async def test_moderator_reads_the_audit_log(client: AsyncClient, db_session: AsyncSession) -> None:
    """Журнал доступний і модераторові — це підзвітність, а не привілей."""
    tokens = await make_actor(client, db_session, "mod-audit@example.com", Role.MODERATOR)
    response = await client.get("/admin/audit", headers=auth_headers(tokens["access_token"]))
    assert response.status_code == 200, response.text
    assert response.json()["items"] == []


# ─────────────────────────── пошук і пагінація ────────────────────────────


async def test_search_by_email_is_a_case_insensitive_substring(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tokens = await make_actor(client, db_session, "search-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "Findme.Person@example.com")
    await create_user_with_tokens(client, "someone-else@other.example.com")

    response = await client.get(
        "/admin/users", headers=auth_headers(tokens["access_token"]), params={"email": "FINDME"}
    )
    assert response.status_code == 200, response.text
    emails = [row["email"] for row in response.json()["items"]]
    assert emails == ["findme.person@example.com"]


async def test_search_treats_wildcards_literally(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """`%` і `_` у запиті — це символи, а не шаблон.

    Без екранування `a_b` знайшло б і `axb`, тобто пошук тихо віддавав би
    зайві акаунти — а пошта з підкресленням є в кожного сотого.
    """
    tokens = await make_actor(client, db_session, "wild-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "a_b@example.com")
    await create_user_with_tokens(client, "axb@example.com")

    response = await client.get(
        "/admin/users", headers=auth_headers(tokens["access_token"]), params={"email": "a_b"}
    )
    assert response.status_code == 200, response.text
    emails = [row["email"] for row in response.json()["items"]]
    assert emails == ["a_b@example.com"]


async def test_filters_narrow_the_list(client: AsyncClient, db_session: AsyncSession) -> None:
    tokens = await make_actor(client, db_session, "filter-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "filter-plain@example.com")
    await make_actor(client, db_session, "filter-mod@example.com", Role.MODERATOR)

    by_role = await client.get(
        "/admin/users",
        headers=auth_headers(tokens["access_token"]),
        params={"role": "moderator"},
    )
    assert by_role.status_code == 200, by_role.text
    assert [row["email"] for row in by_role.json()["items"]] == ["filter-mod@example.com"]


async def test_paging_is_stable_and_capped(client: AsyncClient, db_session: AsyncSession) -> None:
    """Порядок сталий, сторінки не перетинаються, стеля розміру працює.

    Сталість порядку — не прикраса: без неї гортання пропускає рядки. Тому
    перевіряється не «сторінка не порожня», а те, що об'єднання двох сторінок
    дає стільки ж **різних** акаунтів, скільки рядків у них разом.
    """
    tokens = await make_actor(client, db_session, "page-admin@example.com", Role.SUPERADMIN)
    await add_users(db_session, *(f"page-{index}@paging.example.com" for index in range(6)))

    headers = auth_headers(tokens["access_token"])
    # Пошук звужує вибірку до засіяних шести: інакше в неї потрапив би й сам
    # адміністратор, і тест лічив би не те, що засіяв.
    page = {"email": "@paging.example.com"}
    first = await client.get(
        "/admin/users", headers=headers, params={**page, "limit": 3, "offset": 0}
    )
    second = await client.get(
        "/admin/users", headers=headers, params={**page, "limit": 3, "offset": 3}
    )
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text

    ids = [row["id"] for row in first.json()["items"]] + [
        row["id"] for row in second.json()["items"]
    ]
    assert len(ids) == 6
    assert len(set(ids)) == 6, "сторінки перетнулися — порядок несталий"
    assert ids == sorted(ids, reverse=True), "порядок не «найновіші згори»"

    # Стеля: більше за неї не віддасть навіть явний запит — і це 422 від схеми,
    # а не мовчазне обрізання, щоб клієнт не думав, що отримав усе.
    too_big = await client.get("/admin/users", headers=headers, params={"limit": 100000})
    assert too_big.status_code == 422, too_big.text


async def test_total_counts_all_matches_not_just_the_page(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tokens = await make_actor(client, db_session, "total-admin@example.com", Role.SUPERADMIN)
    await add_users(db_session, *(f"u{index}@totals.example.com" for index in range(4)))

    response = await client.get(
        "/admin/users",
        headers=auth_headers(tokens["access_token"]),
        params={"email": "@totals.example.com", "limit": 2},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["items"]) == 2
    assert body["total"] == 4
    assert body["has_more"] is True


# ──────────────────────────────── агрегати ────────────────────────────────


async def test_aggregates_count_the_right_rows(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Числа звіряються з засіяними даними — разом із тим, що НЕ має рахуватися."""
    tokens = await make_actor(client, db_session, "agg-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "agg-target@example.com")
    target_id = await user_id_of(db_session, "agg-target@example.com")
    target = await db_session.get(User, target_id)
    assert target is not None

    await seed_load(
        db_session,
        target,
        active_filters=2,
        inactive_filters=3,
        active_watches=4,
        deleted_watches=2,
        live_listings=5,
        removed_listings=7,
        notifications=6,
        stale_notifications=9,
        poll_runs=3,
        requests_each=10,
        channels=2,
    )

    response = await client.get(
        f"/admin/users/{target_id}", headers=auth_headers(tokens["access_token"])
    )
    assert response.status_code == 200, response.text
    body = response.json()
    aggregates = body["aggregates"]

    assert aggregates["active_filters"] == 2, "порахували й вимкнені фільтри"
    assert aggregates["active_watches"] == 4, "порахували стеження в стані deleted"
    assert aggregates["listings_in_progress"] == 5, "порахували зняті оголошення"
    assert aggregates["notifications_last_day"] == 6, "вікно доби не ріже старі сповіщення"
    assert aggregates["load"]["poll_runs"] == 3
    assert aggregates["load"]["olx_requests"] == 30
    assert body["active_channels"] == 2


async def test_the_list_and_the_card_agree_on_the_numbers(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Рядок переліку й картка показують ті самі числа — їх рахує один код."""
    tokens = await make_actor(client, db_session, "agree-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "agree-target@example.com")
    target_id = await user_id_of(db_session, "agree-target@example.com")
    target = await db_session.get(User, target_id)
    assert target is not None
    await seed_load(
        db_session, target, active_filters=2, live_listings=3, notifications=4, active_watches=1
    )

    headers = auth_headers(tokens["access_token"])
    listing = await client.get("/admin/users", headers=headers, params={"email": "agree-target"})
    card = await client.get(f"/admin/users/{target_id}", headers=headers)
    assert listing.status_code == 200, listing.text
    assert card.status_code == 200, card.text

    (row,) = listing.json()["items"]
    assert row["aggregates"] == card.json()["aggregates"]


async def test_a_user_without_data_gets_zeroes_not_an_error(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Акаунт без жодного фільтра — це нулі, а не відсутній ключ.

    Групові запити не повертають рядка для того, у кого нічого немає, і без
    дефолтів схема падала б рівно на найзвичайнішому акаунті.
    """
    tokens = await make_actor(client, db_session, "zero-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "zero-target@example.com")
    target_id = await user_id_of(db_session, "zero-target@example.com")

    response = await client.get(
        f"/admin/users/{target_id}", headers=auth_headers(tokens["access_token"])
    )
    assert response.status_code == 200, response.text
    aggregates = response.json()["aggregates"]
    assert aggregates["active_filters"] == 0
    assert aggregates["listings_in_progress"] == 0
    assert aggregates["load"] == {"poll_runs": 0, "olx_requests": 0}


async def test_query_count_does_not_depend_on_page_size(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Анти-N+1: сторінка на 6 акаунтів коштує стільки ж запитів, скільки на 1.

    Це і є доказ, якого не дає жодне твердження про числа: маршрут із п'ятьма
    підзапитами на рядок віддав би точнісінько ті самі агрегати, і зловити
    різницю можна лише лічильником звернень до бази.

    ⚠️ **Лічаться не всі запити запиту, а лише агрегатні, і це не послаблення.**
    Перед самим переліком кожен адмінський запит проходить гейт
    (`ModeratorUser`), який читає користувача й `user_totp`; на **першому**
    виклику в тесті ці читання йдуть у базу, а на другому вже ні — сесія тесту
    спільна із застосунком і встигає їх закешувати. Тобто голе порівняння двох
    цифр міряло б прогрів гейта, а не форму запитів переліку, і показувало б
    менше запитів на більшій сторінці — тобто «доводило» б відсутність N+1
    навіть там, де він є.

    Тому рахуються звернення до таблиць агрегатів (`filters`,
    `listing_watches`, `notifications`, `poll_runs`), і твердження пряме:
    **скільки їх на сторінці з одного рядка, стільки й на сторінці з шести**.
    Саме це ламається, щойно агрегат переїде в підзапит на рядок.
    """
    tokens = await make_actor(client, db_session, "n1-admin@example.com", Role.SUPERADMIN)
    users = await add_users(db_session, *(f"u{index}@n1.example.com" for index in range(6)))
    for user in users:
        # Дані потрібні саме в КОЖНОГО: на порожніх рядках наївна реалізація
        # теж могла б дати сталу цифру, якби ходила в базу лише за наявними.
        await seed_load(
            db_session,
            user,
            active_filters=1,
            active_watches=1,
            live_listings=2,
            notifications=1,
            poll_runs=1,
            requests_each=5,
        )

    headers = auth_headers(tokens["access_token"])
    params = {"email": "@n1.example.com"}

    def aggregate_queries(counter: QueryCounter) -> list[str]:
        """Лише звернення до таблиць, з яких рахуються агрегати."""
        tables = ("filters", "listing_watches", "notifications", "poll_runs")
        return [
            statement
            for statement in counter.statements
            if any(f"FROM {table}" in statement for table in tables)
        ]

    with count_queries(db_session) as small:
        one = await client.get("/admin/users", headers=headers, params={**params, "limit": 1})
    with count_queries(db_session) as big:
        six = await client.get("/admin/users", headers=headers, params={**params, "limit": 6})

    assert one.status_code == 200, one.text
    assert six.status_code == 200, six.text
    assert len(one.json()["items"]) == 1
    assert len(six.json()["items"]) == 6, "сівба не спрацювала — порівнювати нема чого"

    on_one = aggregate_queries(small)
    on_six = aggregate_queries(big)
    assert on_one, "лічильник не побачив жодного агрегатного запиту — тест зламався"
    assert len(on_six) == len(on_one), (
        f"кількість агрегатних запитів залежить від розміру сторінки: "
        f"{len(on_one)} на 1 рядок проти {len(on_six)} на 6 — це N+1\n"
        f"на 6: {on_six}"
    )
    # І контрольне: більша сторінка не породжує запиту на кожен рядок навіть
    # у сумі — шість акаунтів не можуть коштувати шести однакових SELECT'ів.
    assert len(on_six) < len(users), (
        f"на {len(users)} акаунтів припало {len(on_six)} агрегатних запитів"
    )


# ─────────────────────────────── приватність ──────────────────────────────


async def test_admin_payloads_never_leak_secrets_or_content(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Ні секретів, ні вмісту чужих даних — у переліку й у картці.

    Шукається **в тексті серіалізованої відповіді**, а не в переліку полів
    схеми. Різниця принципова: перелік полів звіряє те, що вже вирішено, а
    пошук по тексту ловить і поле, додане в схему завтра, і вкладений об'єкт,
    який хтось зібрав через `model_dump()` моделі.
    """
    tokens = await make_actor(client, db_session, "leak-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "leak-target@example.com")
    target_id = await user_id_of(db_session, "leak-target@example.com")
    target = await db_session.get(User, target_id)
    assert target is not None

    secret_name = "НАЙТАЄМНІШИЙ-ФІЛЬТР"
    session_filter = Filter(
        user_id=target.id,
        name=secret_name,
        params={"query": "СЕКРЕТНИЙ-ЗАПИТ"},
        check_interval_seconds=300,
    )
    db_session.add(session_filter)
    await db_session.commit()

    headers = auth_headers(tokens["access_token"])
    listing = await client.get("/admin/users", headers=headers, params={"email": "leak-target"})
    card = await client.get(f"/admin/users/{target_id}", headers=headers)

    forbidden = (
        # Секрети акаунта.
        "password_hash",
        "email_verify_token",
        "secret_encrypted",
        "code_hash",
        "recovery_code",
        "totp",
        # Вміст чужих даних.
        secret_name,
        "СЕКРЕТНИЙ-ЗАПИТ",
        "params",
    )
    for response in (listing, card):
        assert response.status_code == 200, response.text
        payload = response.text
        for needle in forbidden:
            assert needle not in payload, f"у відповіді знайдено {needle!r}: {payload[:400]}"

    # Прапорець 2FA при цьому є — саме він і мусить замінити собою секрет.
    assert card.json()["mfa_enabled"] is False


# ──────────────────────────── блокування ──────────────────────────────────


async def test_block_requires_a_reason(client: AsyncClient, db_session: AsyncSession) -> None:
    tokens = await make_actor(client, db_session, "block-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "block-target@example.com")
    target_id = await user_id_of(db_session, "block-target@example.com")
    headers = auth_headers(tokens["access_token"])

    for body in ({}, {"reason": ""}):
        response = await client.post(f"/admin/users/{target_id}/block", headers=headers, json=body)
        assert response.status_code == 422, response.text
    assert await audit_rows(db_session) == [], "невдала спроба лишила слід у журналі"


async def test_blocked_user_really_cannot_log_in(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Головне твердження про блокування: воно справді відбирає доступ.

    Перевіряється не колонкою в базі, а **справжнім входом** через
    `POST /auth/login`: колонка, яку ніхто не читає, блокуванням не є.
    """
    tokens = await make_actor(client, db_session, "login-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "login-target@example.com")
    target_id = await user_id_of(db_session, "login-target@example.com")

    before = await client.post(
        "/auth/login",
        json={"email": "login-target@example.com", "password": DEFAULT_PASSWORD},
    )
    assert before.status_code == 200, before.text

    blocked = await client.post(
        f"/admin/users/{target_id}/block",
        headers=auth_headers(tokens["access_token"]),
        json={"reason": "зловживання"},
    )
    assert blocked.status_code == 200, blocked.text
    assert blocked.json()["is_active"] is False

    after = await client.post(
        "/auth/login",
        json={"email": "login-target@example.com", "password": DEFAULT_PASSWORD},
    )
    assert after.status_code == 401, after.text
    assert error_code(after) == "inactive_user"

    unblocked = await client.post(
        f"/admin/users/{target_id}/unblock",
        headers=auth_headers(tokens["access_token"]),
        json={},
    )
    assert unblocked.status_code == 200, unblocked.text
    restored = await client.post(
        "/auth/login",
        json={"email": "login-target@example.com", "password": DEFAULT_PASSWORD},
    )
    assert restored.status_code == 200, restored.text


async def test_admin_cannot_block_themselves(client: AsyncClient, db_session: AsyncSession) -> None:
    tokens = await make_actor(client, db_session, "self-block@example.com", Role.SUPERADMIN)
    own_id = await user_id_of(db_session, "self-block@example.com")

    response = await client.post(
        f"/admin/users/{own_id}/block",
        headers=auth_headers(tokens["access_token"]),
        json={"reason": "спроба"},
    )
    assert response.status_code == 403, response.text
    assert error_code(response) == "self_block"
    assert await audit_rows(db_session) == []


@pytest.mark.parametrize("victim_role", [Role.MODERATOR, Role.SUPERADMIN])
async def test_moderator_cannot_block_the_administration(
    client: AsyncClient, db_session: AsyncSession, victim_role: Role
) -> None:
    """🔴 Модератор не знімає ні суперадміна, ні колегу-модератора.

    Інакше один модератор знімає всю адміністрацію за стільки запитів, скільки
    в ній людей, — і жодне правило з `roles.py` цього не ловить, бо ролі при
    цьому не змінюються.
    """
    moderator = await make_actor(client, db_session, "mod-attacker@example.com", Role.MODERATOR)
    await make_actor(client, db_session, "mod-victim@example.com", victim_role)
    victim_id = await user_id_of(db_session, "mod-victim@example.com")

    response = await client.post(
        f"/admin/users/{victim_id}/block",
        headers=auth_headers(moderator["access_token"]),
        json={"reason": "спроба"},
    )
    assert response.status_code == 403, response.text
    assert error_code(response) == "moderator_cannot_block_admin"

    # І розблокування теж: воно так само міняє склад адміністрації.
    unblock = await client.post(
        f"/admin/users/{victim_id}/unblock",
        headers=auth_headers(moderator["access_token"]),
        json={},
    )
    assert unblock.status_code == 403, unblock.text
    assert error_code(unblock) == "moderator_cannot_block_admin"


async def test_superadmin_may_block_a_moderator(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Суперадмін блокує колег — він і так може спершу змінити їм роль."""
    superadmin = await make_actor(client, db_session, "super-block@example.com", Role.SUPERADMIN)
    await make_actor(client, db_session, "super-victim@example.com", Role.MODERATOR)
    victim_id = await user_id_of(db_session, "super-victim@example.com")

    response = await client.post(
        f"/admin/users/{victim_id}/block",
        headers=auth_headers(superadmin["access_token"]),
        json={"reason": "звільнення"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["is_active"] is False


async def test_repeated_block_is_idempotent_and_leaves_one_row(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Друге блокування — успіх, але другого рядка в журналі не з'являється.

    Історія має відповідати на «коли це сталося», а не на «скільки разів
    натиснули кнопку».
    """
    tokens = await make_actor(client, db_session, "idem-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "idem-target@example.com")
    target_id = await user_id_of(db_session, "idem-target@example.com")
    headers = auth_headers(tokens["access_token"])

    for _ in range(2):
        response = await client.post(
            f"/admin/users/{target_id}/block", headers=headers, json={"reason": "двічі"}
        )
        assert response.status_code == 200, response.text

    rows = await audit_rows(db_session)
    assert len(rows) == 1, f"на два натискання лягло {len(rows)} рядків"
    assert rows[0].action.value == "user_blocked"


async def test_block_writes_an_audit_row(client: AsyncClient, db_session: AsyncSession) -> None:
    tokens = await make_actor(client, db_session, "audit-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "audit-target@example.com")
    target_id = await user_id_of(db_session, "audit-target@example.com")
    headers = auth_headers(tokens["access_token"])

    await client.post(
        f"/admin/users/{target_id}/block", headers=headers, json={"reason": "спам у зверненнях"}
    )
    await client.post(f"/admin/users/{target_id}/unblock", headers=headers, json={})

    blocked, unblocked = await audit_rows(db_session)
    assert blocked.action.value == "user_blocked"
    assert blocked.reason == "спам у зверненнях"
    assert blocked.target_user_email == "audit-target@example.com"
    assert blocked.actor_email == "audit-admin@example.com"
    assert blocked.ip is not None, "IP не записано — client_ip() не дійшов до журналу"
    assert unblocked.action.value == "user_unblocked"
    assert unblocked.reason is None


async def test_refused_block_leaves_no_audit_row(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Впала дія — не лишила сліду. Зразок: `test_failed_action_leaves_no_audit_row`.

    Журнал, у якому є рядки про те, чого не сталося, гірший за журнал без
    рядків: він змушує перевіряти кожен запис по інших джерелах.
    """
    tokens = await make_actor(client, db_session, "refused-admin@example.com", Role.SUPERADMIN)
    headers = auth_headers(tokens["access_token"])

    missing = await client.post(
        "/admin/users/999999/block", headers=headers, json={"reason": "нікого"}
    )
    assert missing.status_code == 404, missing.text
    assert await audit_rows(db_session) == []


async def test_blocking_a_missing_user_is_404_for_the_admin(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tokens = await make_actor(client, db_session, "missing-admin@example.com", Role.SUPERADMIN)
    response = await client.get("/admin/users/999999", headers=auth_headers(tokens["access_token"]))
    assert response.status_code == 404, response.text


# ────────────────────────────── видача ролі ───────────────────────────────


async def test_superadmin_grants_a_role_and_it_is_audited(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tokens = await make_actor(client, db_session, "role-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "role-target@example.com")
    target_id = await user_id_of(db_session, "role-target@example.com")

    response = await client.post(
        f"/admin/users/{target_id}/role",
        headers=auth_headers(tokens["access_token"]),
        json={"role": "moderator", "reason": "нова людина в підтримці"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["role"] == "moderator"

    (row,) = await audit_rows(db_session)
    assert row.action.value == "role_changed"
    assert row.details == {"from": "user", "to": "moderator"}
    assert row.reason == "нова людина в підтримці"


async def test_role_change_requires_a_reason(client: AsyncClient, db_session: AsyncSession) -> None:
    tokens = await make_actor(client, db_session, "role-reason@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "role-reason-target@example.com")
    target_id = await user_id_of(db_session, "role-reason-target@example.com")

    response = await client.post(
        f"/admin/users/{target_id}/role",
        headers=auth_headers(tokens["access_token"]),
        json={"role": "moderator"},
    )
    assert response.status_code == 422, response.text
    assert await audit_rows(db_session) == []


async def test_service_refusals_become_readable_http_codes(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Винятки `roles.py` перетворюються на машиночитні коди, а не на 500."""
    tokens = await make_actor(client, db_session, "role-rules@example.com", Role.SUPERADMIN)
    own_id = await user_id_of(db_session, "role-rules@example.com")
    headers = auth_headers(tokens["access_token"])

    # Собі роль не міняють — у жоден бік.
    self_change = await client.post(
        f"/admin/users/{own_id}/role",
        headers=headers,
        json={"role": "moderator", "reason": "спроба"},
    )
    assert self_change.status_code == 403, self_change.text
    assert error_code(self_change) == "self_role_change"

    # Невідома роль відсікається схемою ще до сервісу.
    unknown = await client.post(
        f"/admin/users/{own_id}/role",
        headers=headers,
        json={"role": "wizard", "reason": "спроба"},
    )
    assert unknown.status_code == 422, unknown.text
    assert await audit_rows(db_session) == []


async def test_two_live_superadmins_may_demote_each_other(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Двоє живих суперадмінів один одного до нуля не доведуть — зміна проходить.

    Від'ємний бік правила «останнього не розжалувати»: діяч сам лишається в
    ліку, тож у звичайному сценарії воно не спрацьовує ніколи. Тест тут саме
    для того, щоб правило не почало відмовляти там, де відмовляти не має.
    """
    actor = await make_actor(client, db_session, "last-actor@example.com", Role.SUPERADMIN)
    await make_actor(client, db_session, "last-victim@example.com", Role.SUPERADMIN)
    victim_id = await user_id_of(db_session, "last-victim@example.com")

    response = await client.post(
        f"/admin/users/{victim_id}/role",
        headers=auth_headers(actor["access_token"]),
        json={"role": "user", "reason": "звільнення"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["role"] == "user"


async def test_deactivated_superadmin_cannot_zero_out_the_service(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Останнього ЖИВОГО суперадміна не розжалувати — навіть заблокованому колезі.

    Щілину відкриває саме той, хто в лік не входить: суперадмін із
    `is_active = false` роль має, увійти не може, і, знявши права з єдиного
    живого колеги, лишив би сервіс без жодного (розбір — у докстрінгу
    `change_role()`). Тому діяч тут деактивується **через базу**: заблокованим
    токеном у маршрут уже не зайти, а перевірити треба сам сервісний рубіж.
    """
    from app.services.roles import LastSuperadminError, change_role, parse_role

    actor = User(
        email="zero-actor@example.com",
        password_hash="x",
        role=Role.SUPERADMIN.value,
        is_active=False,
    )
    victim = User(email="zero-victim@example.com", password_hash="x", role=Role.SUPERADMIN.value)
    db_session.add_all([actor, victim])
    await db_session.commit()

    with pytest.raises(LastSuperadminError):
        await change_role(db_session, actor=actor, target=victim, role=parse_role("user"))


async def test_repeated_role_assignment_leaves_no_second_row(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Та сама роль удруге — успіх, але подією не є."""
    tokens = await make_actor(client, db_session, "role-idem@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "role-idem-target@example.com")
    target_id = await user_id_of(db_session, "role-idem-target@example.com")
    headers = auth_headers(tokens["access_token"])

    for _ in range(2):
        response = await client.post(
            f"/admin/users/{target_id}/role",
            headers=headers,
            json={"role": "moderator", "reason": "двічі"},
        )
        assert response.status_code == 200, response.text

    rows = await audit_rows(db_session)
    assert len(rows) == 1, f"на два однакових призначення лягло {len(rows)} рядків"


# ─────────────────────────────── журнал ───────────────────────────────────


async def test_user_history_shows_actions_over_that_account(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tokens = await make_actor(client, db_session, "hist-admin@example.com", Role.SUPERADMIN)
    await create_user_with_tokens(client, "hist-target@example.com")
    await create_user_with_tokens(client, "hist-other@example.com")
    target_id = await user_id_of(db_session, "hist-target@example.com")
    other_id = await user_id_of(db_session, "hist-other@example.com")
    headers = auth_headers(tokens["access_token"])

    await client.post(f"/admin/users/{target_id}/block", headers=headers, json={"reason": "перший"})
    await client.post(f"/admin/users/{other_id}/block", headers=headers, json={"reason": "другий"})

    response = await client.get(f"/admin/users/{target_id}/audit", headers=headers)
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert len(items) == 1, "історія акаунта показала чужі дії"
    assert items[0]["target_user_id"] == target_id
    assert items[0]["reason"] == "перший"

    # Загальна стрічка бачить обидві.
    feed = await client.get("/admin/audit", headers=headers)
    assert feed.status_code == 200, feed.text
    assert len(feed.json()["items"]) == 2


async def test_history_of_a_missing_user_is_404(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """`404`, а не порожня сторінка: помилка в id має бути видимою."""
    tokens = await make_actor(client, db_session, "hist-404@example.com", Role.SUPERADMIN)
    response = await client.get(
        "/admin/users/999999/audit", headers=auth_headers(tokens["access_token"])
    )
    assert response.status_code == 404, response.text


async def test_audit_page_reports_more_when_full(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tokens = await make_actor(client, db_session, "more-admin@example.com", Role.SUPERADMIN)
    headers = auth_headers(tokens["access_token"])
    victims = await add_users(db_session, *(f"u{index}@more.example.com" for index in range(3)))
    for index, victim in enumerate(victims):
        await client.post(
            f"/admin/users/{victim.id}/block", headers=headers, json={"reason": f"{index}"}
        )

    page = await client.get("/admin/audit", headers=headers, params={"limit": 2})
    assert page.status_code == 200, page.text
    body = page.json()
    assert len(body["items"]) == 2
    assert body["has_more"] is True

    rest = await client.get("/admin/audit", headers=headers, params={"limit": 2, "offset": 2})
    assert len(rest.json()["items"]) == 1
    assert rest.json()["has_more"] is False
