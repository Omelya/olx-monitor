"""`GET /admin/overview` — адмінський знімок навантаження на сервіс.

🔴 **Найдорожчий тест файлу — `test_due_filters_match_the_worker_selection`**
(розділ 5). Дашборд рахує чергу **власним** запитом, а не викликом
`select_due_filter_ids`: тій потрібен `LIMIT`, тобто на великій черзі вона
завжди впиралася б у стелю й показувала б не розмір черги, а розмір пачки.
Ціна повтору умов — ризик, що вони мовчки розійдуться: хтось додасть воркерові
четверту умову, дашборд її не дізнається й показуватиме чергу, якої немає.
Цей тест ганяє обидві реалізації на одних і тих самих даних, включно з усіма
краями (`last_checked_at IS NULL`, деактивований і видалений користувач,
вимкнений фільтр), і червоніє рівно тоді, коли вони розійшлися.

Другий за ціною — `test_overview_survives_a_dead_redis` (розділ 6). Знімок
збирається з Postgres і Redis, які падають незалежно, і читають цей екран
**саме тоді, коли щось уже зламалося**. Тобто найгірша можлива поведінка
маршруту — 500 у момент інциденту; тест закріплює, що недоступний Redis дає
200 з `null` у своїх полях, а не порожню сторінку в адмінці.

Третій — `test_empty_database_gives_honest_nulls` (розділ 4): на порожній базі
частка успішних і перцентилі мусять бути `null`, а не нулем і не `ZeroDivisionError`.
Ділення на порожній знаменник — найчастіша помилка саме в дашбордах, а «0%
успішних» на свіжому стенді читається як аварія там, де просто немає даних.

Ознака ролі видається `UPDATE`-ом повз HTTP — тим самим хелпером `set_role` з
`tests/test_admin_access.py`, що й у решті адмінських тестів: маршруту, який
роздає ролі, у цій хвилі ще немає, а `set_role` заразом вмикає 2FA, без якої
адмінські гейти нікого не пускають.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fakeredis.aioredis import FakeRedis
from httpx import AsyncClient, Response
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.locks import FILTER_BACKOFF_PREFIX, FILTER_LOCK_PREFIX, OLX_SLOT_PREFIX
from app.core.redis import get_redis
from app.main import app
from app.models import Filter, ListingWatch, PollRun, PollRunStatus, User, WatchStatus
from app.models.user import Role
from app.services.admin_overview import MAX_WINDOW_HOURS, collect_overview
from app.services.polling import select_due_filter_ids
from tests.conftest import auth_headers, create_user_with_tokens, error_code
from tests.delivery_helpers import make_filter, make_listing, make_user
from tests.test_admin_access import set_role


async def make_run(
    session: AsyncSession,
    instance: Filter,
    *,
    started_at: datetime,
    status: PollRunStatus = PollRunStatus.OK,
    duration_ms: int = 0,
    **overrides: Any,
) -> PollRun:
    """Один слід походу. Дзеркалить хелпер із `tests/test_telemetry.py`.

    Власна копія, а не імпорт: там вона заточена під розклад затримки
    (`interval_seconds`, `finished_at` рівно через `duration_ms`), а тут
    потрібні статуси, лічильники запитів і тривалості. Спільним був би хелпер,
    у якого половина аргументів не має сенсу для кожного з двох викликачів.
    """
    values: dict[str, Any] = {
        "filter_id": instance.id,
        "status": status,
        "started_at": started_at,
        "finished_at": started_at + timedelta(milliseconds=duration_ms),
        "duration_ms": duration_ms,
        "interval_seconds": 300,
    }
    values.update(overrides)
    run = PollRun(**values)
    session.add(run)
    await session.commit()
    return run


async def fetch_overview(client: AsyncClient, tokens: dict[str, str], **params: int) -> Response:
    return await client.get(
        "/admin/overview",
        headers=auth_headers(tokens["access_token"]),
        params=params,
    )


async def make_moderator(
    client: AsyncClient, session: AsyncSession, email: str = "overview-mod@example.com"
) -> dict[str, str]:
    tokens = await create_user_with_tokens(client, email)
    await set_role(session, email, Role.MODERATOR)
    return tokens


# ═══ 1. Хто бачить знімок ════════════════════════════════════════════


@pytest.mark.parametrize("role", [Role.MODERATOR, Role.SUPERADMIN])
async def test_moderator_and_superadmin_can_read_the_overview(
    client: AsyncClient, db_session: AsyncSession, role: Role
) -> None:
    """Обидва адмінські рівні бачать метрики.

    Модератор тут не послаблення, а свідоме рішення: знімок не містить ні
    персональних даних, ні чужих оголошень — лише лічильники про наш власний
    сервіс, і людина, яка розбирає скарги, має бачити, що опитування просіло.
    """
    tokens = await create_user_with_tokens(client, f"overview-{role.value}@example.com")
    await set_role(db_session, f"overview-{role.value}@example.com", role)

    response = await fetch_overview(client, tokens)

    assert response.status_code == 200, response.text
    assert set(response.json()) >= {"polling", "health", "olx", "queue"}


async def test_plain_user_is_refused(client: AsyncClient) -> None:
    """Звичайний користувач із валідним токеном — `403 admin_required`."""
    tokens = await create_user_with_tokens(client, "overview-plain@example.com")

    response = await fetch_overview(client, tokens)

    assert response.status_code == 403
    assert error_code(response) == "admin_required"


async def test_admin_without_mfa_is_refused_with_its_own_code(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Адмін без другого фактора — `admin_mfa_required`, а не `admin_required`.

    Окремий код навмисно: його бачить лише той, хто **вже** є адміністратором
    (гейт 2FA стоїть останнім), тож він нікому не підказує чужий рівень
    доступу, зате пояснює своєму, що саме треба ввімкнути.
    """
    email = "overview-nomfa@example.com"
    tokens = await create_user_with_tokens(client, email)
    await set_role(db_session, email, Role.SUPERADMIN, with_mfa=False)

    response = await fetch_overview(client, tokens)

    assert response.status_code == 403
    assert error_code(response) == "admin_mfa_required"


async def test_anonymous_is_refused(client: AsyncClient) -> None:
    """Без токена метрики сервісу не віддаються взагалі."""
    assert (await client.get("/admin/overview")).status_code == 401


# ═══ 2. Числа походів рахуються правильно ════════════════════════════


async def test_status_breakdown_counts_every_one_of_the_five_statuses(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Усі п'ять станів `PollRunStatus` доїжджають до відповіді окремими числами.

    Розподіл із чотирьох станів мовчки ховав би п'ятий: наприклад, `busy` —
    єдиний слід того, що походи не почалися через брак слотів до OLX, і без
    нього затор виглядав би просто як менша кількість походів.
    """
    tokens = await make_moderator(client, db_session)
    owner = await make_user(db_session, "runs-owner@example.com")
    instance = await make_filter(db_session, owner)
    for status, count in (
        (PollRunStatus.OK, 5),
        (PollRunStatus.FAILED, 3),
        (PollRunStatus.SKIPPED, 2),
        (PollRunStatus.LOCKED, 1),
        (PollRunStatus.BUSY, 4),
    ):
        for _ in range(count):
            await make_run(db_session, instance, started_at=datetime.now(UTC), status=status)

    polling = (await fetch_overview(client, tokens)).json()["polling"]

    assert polling["total"] == 15
    assert (polling["ok"], polling["failed"]) == (5, 3)
    assert (polling["skipped"], polling["locked"], polling["busy"]) == (2, 1, 4)
    # Частка успішних — до **всіх** рядків, разом із проходами, яких не було.
    assert polling["success_rate"] == pytest.approx(5 / 15)


async def test_backoff_is_split_out_of_skipped(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """`skipped_backoff` — підмножина `skipped`, а не шостий статус.

    Саме та пастка, заради якої це поле й заводилося: `skipped` означає і
    «фільтр зник або вимкнений», і «фільтр на бекофі», а розрізняє їх колонка
    `backoff`. Для дашборда це різниця між «нікому не треба» і «сервіс сам себе
    стримує», тобто між «усе гаразд» і «щось із OLX не так».
    """
    tokens = await make_moderator(client, db_session)
    owner = await make_user(db_session, "backoff-owner@example.com")
    instance = await make_filter(db_session, owner)
    for backoff in (True, True, False):
        await make_run(
            db_session,
            instance,
            started_at=datetime.now(UTC),
            status=PollRunStatus.SKIPPED,
            backoff=backoff,
        )

    polling = (await fetch_overview(client, tokens)).json()["polling"]

    assert polling["skipped"] == 3
    assert polling["skipped_backoff"] == 2


async def test_request_counters_are_summed_over_the_window(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """`requests`/`blocked`/`retries` — суми по вікну, а не кількість походів."""
    tokens = await make_moderator(client, db_session)
    owner = await make_user(db_session, "counters-owner@example.com")
    instance = await make_filter(db_session, owner)
    await make_run(
        db_session, instance, started_at=datetime.now(UTC), requests=10, blocked=1, retries=2
    )
    await make_run(
        db_session, instance, started_at=datetime.now(UTC), requests=5, blocked=0, retries=3
    )

    polling = (await fetch_overview(client, tokens)).json()["polling"]

    assert (polling["requests"], polling["blocked"], polling["retries"]) == (15, 1, 5)


async def test_duration_percentiles_come_from_observed_values(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """p50/p95 — за найближчим рангом, тобто завжди справді спостережене число.

    Десять тривалостей, порахованих на папері: ранг `ceil(0.5·10)=5` дає п'яту
    за зростанням, `ceil(0.95·10)=10` — десяту. Інтерпольоване значення тут
    було б числом, якого не траплялося жодного разу.
    """
    tokens = await make_moderator(client, db_session)
    owner = await make_user(db_session, "durations-owner@example.com")
    instance = await make_filter(db_session, owner)
    for duration in (100, 200, 300, 400, 500, 600, 700, 800, 900, 1000):
        await make_run(db_session, instance, started_at=datetime.now(UTC), duration_ms=duration)

    polling = (await fetch_overview(client, tokens)).json()["polling"]

    assert polling["duration_p50_ms"] == 500
    assert polling["duration_p95_ms"] == 1000


async def test_failed_runs_count_towards_the_duration_percentiles(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Невдалий похід теж витратив час — ховати його з розподілу не можна.

    Інакше дашборд показував би затримку кращою, ніж вона є, рівно тоді, коли
    вона найгірша: похід, що впав на третій сторінці після трьох ретраїв, — це
    найдовші секунди, які взагалі бувають.
    """
    tokens = await make_moderator(client, db_session)
    owner = await make_user(db_session, "slow-owner@example.com")
    instance = await make_filter(db_session, owner)
    await make_run(db_session, instance, started_at=datetime.now(UTC), duration_ms=100)
    await make_run(
        db_session,
        instance,
        started_at=datetime.now(UTC),
        status=PollRunStatus.FAILED,
        duration_ms=9000,
    )

    polling = (await fetch_overview(client, tokens)).json()["polling"]

    assert polling["duration_p95_ms"] == 9000


# ═══ 3. Вікно ════════════════════════════════════════════════════════


async def test_rows_older_than_the_window_are_not_counted(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Похід за межею вікна не потрапляє в жодне число групи `polling`."""
    tokens = await make_moderator(client, db_session)
    owner = await make_user(db_session, "window-owner@example.com")
    instance = await make_filter(db_session, owner)
    now = datetime.now(UTC)
    await make_run(db_session, instance, started_at=now - timedelta(hours=1), requests=7)
    await make_run(db_session, instance, started_at=now - timedelta(hours=30), requests=99)

    polling = (await fetch_overview(client, tokens, window_hours=24)).json()["polling"]

    assert polling["total"] == 1
    assert polling["requests"] == 7


async def test_a_wider_window_picks_up_the_older_row(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Той самий рядок, ширше вікно — і він уже врахований.

    Пара до попереднього тесту: без неї «не врахований» міг би означати
    «загубився назавжди», а не «поза вікном».
    """
    tokens = await make_moderator(client, db_session)
    owner = await make_user(db_session, "window2-owner@example.com")
    instance = await make_filter(db_session, owner)
    await make_run(
        db_session, instance, started_at=datetime.now(UTC) - timedelta(hours=30), requests=99
    )

    polling = (await fetch_overview(client, tokens, window_hours=48)).json()["polling"]

    assert polling["total"] == 1
    assert polling["requests"] == 99


async def test_the_window_ceiling_holds(client: AsyncClient, db_session: AsyncSession) -> None:
    """Вікно ширше за стелю — `422`, а не мовчазний запит на місяць по `poll_runs`."""
    tokens = await make_moderator(client, db_session)

    response = await fetch_overview(client, tokens, window_hours=MAX_WINDOW_HOURS + 1)

    assert response.status_code == 422


async def test_the_window_is_echoed_back(client: AsyncClient, db_session: AsyncSession) -> None:
    """Межі вікна віддаються назовні — UI не має перераховувати їх із годин сам."""
    tokens = await make_moderator(client, db_session)

    body = (await fetch_overview(client, tokens, window_hours=6)).json()

    assert body["window_hours"] == 6
    start = datetime.fromisoformat(body["window_start"])
    end = datetime.fromisoformat(body["window_end"])
    assert end - start == timedelta(hours=6)


# ═══ 4. Порожня база ═════════════════════════════════════════════════


async def test_empty_database_gives_honest_nulls(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Жодного походу — нулі там, де це кількість, і `null` там, де частка.

    Ділення на порожній знаменник — найчастіша помилка саме в дашбордах, а «0%
    успішних» на свіжому стенді читається як аварія там, де просто немає
    даних. Перцентилі з тієї ж причини `null`, а не нуль: «типовий похід
    тривав 0 мс» — неправда, походів не було.
    """
    tokens = await make_moderator(client, db_session)

    body = (await fetch_overview(client, tokens)).json()

    assert body["polling"]["total"] == 0
    assert body["polling"]["success_rate"] is None
    assert body["polling"]["duration_p50_ms"] is None
    assert body["polling"]["duration_p95_ms"] is None
    assert body["queue"] == {"filters_due": 0, "filters_active": 0, "watches_due": 0}


async def test_a_missing_watchdog_verdict_is_not_an_error(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Немає запису сторожа — `health: null` і `200`, а не 500.

    Це нормальний стан свіжого стенда: перевірка ще не відпрацювала жодного
    разу. Валити на цьому дашборд означало б зробити його недоступним рівно
    там, де він потрібен найбільше, — на щойно піднятому оточенні.
    """
    tokens = await make_moderator(client, db_session)

    body = (await fetch_overview(client, tokens)).json()

    assert body["health"] is None
    assert body["health_stale"] is None


# ═══ 5. Черга збігається з вибіркою воркера ══════════════════════════


async def make_watch(
    session: AsyncSession,
    user: User,
    olx_id: int,
    *,
    last_checked_at: datetime | None = None,
    interval: int = 300,
    is_active: bool = True,
    status: WatchStatus = WatchStatus.ACTIVE,
) -> ListingWatch:
    listing = await make_listing(session, olx_id)
    watch = ListingWatch(
        user_id=user.id,
        listing_id=listing.id,
        check_interval_seconds=interval,
        last_checked_at=last_checked_at,
        is_active=is_active,
        status=status,
    )
    session.add(watch)
    await session.commit()
    return watch


async def test_due_filters_match_the_worker_selection(
    client: AsyncClient, db_session: AsyncSession, redis: FakeRedis
) -> None:
    """🔴 Головний тест: черга дашборда = вибірка воркера на тих самих даних.

    Дашборд рахує чергу власним запитом (вибірці воркера потрібен `LIMIT`, і на
    великій черзі вона показувала б розмір пачки, а не розмір черги), тож умови
    доводиться повторювати — а повторені умови рано чи пізно розходяться мовчки.
    Тут навмисно засіяні всі краї, якими вони можуть розійтися: щойно
    створений фільтр без жодної перевірки, простроченим і не простроченим
    інтервалом, вимкнений фільтр, деактивований і м'яко видалений користувач.
    Якщо хтось додасть воркерові ще одну умову й не додасть її сюди — червоніє
    саме цей рядок.
    """
    now = datetime.now(UTC)
    live = await make_user(db_session, "queue-live@example.com")
    disabled_user = await make_user(db_session, "queue-off@example.com", is_active=False)
    deleted_user = await make_user(db_session, "queue-gone@example.com")
    await db_session.execute(update(User).where(User.id == deleted_user.id).values(deleted_at=now))
    await db_session.commit()

    # Дозрів: жодного разу не перевірявся.
    await make_filter(db_session, live, name="never-checked")
    # Дозрів: інтервал минув.
    overdue = await make_filter(db_session, live, name="overdue")
    # Не дозрів: перевірявся щойно.
    fresh = await make_filter(db_session, live, name="fresh")
    # Вимкнений — воркер його не візьме, скільки б не чекав.
    switched_off = await make_filter(db_session, live, name="switched-off")
    # Фільтри мертвих акаунтів: обидва прострочені, обидва не мають бути в черзі.
    await make_filter(db_session, disabled_user, name="owner-disabled")
    await make_filter(db_session, deleted_user, name="owner-deleted")

    await db_session.execute(
        update(Filter)
        .where(Filter.id.in_([overdue.id]))
        .values(last_checked_at=now - timedelta(hours=1), check_interval_seconds=300)
    )
    await db_session.execute(
        update(Filter)
        .where(Filter.id == fresh.id)
        .values(last_checked_at=now, check_interval_seconds=3600)
    )
    await db_session.execute(
        update(Filter).where(Filter.id == switched_off.id).values(is_active=False)
    )
    await db_session.execute(
        update(Filter)
        .where(Filter.user_id.in_([disabled_user.id, deleted_user.id]))
        .values(last_checked_at=now - timedelta(hours=1), check_interval_seconds=300)
    )
    await db_session.commit()

    overview = await collect_overview(db_session, redis)
    from_worker = await select_due_filter_ids(db_session, limit=1000)

    assert overview.queue.filters_due == len(from_worker)
    # І це не випадковий збіг двох нулів: черга справді непорожня.
    assert overview.queue.filters_due == 2
    # Знаменник — усі увімкнені фільтри живих користувачів, разом із не дозрілими.
    assert overview.queue.filters_active == 3


async def test_due_watches_are_counted(
    client: AsyncClient, db_session: AsyncSession, redis: FakeRedis
) -> None:
    """Стеження в черзі: дозрілі рахуються, вимкнені й видалені — ні."""
    now = datetime.now(UTC)
    owner = await make_user(db_session, "watch-owner@example.com")
    await make_watch(db_session, owner, 700_001)  # ніколи не перевірялося → дозріло
    await make_watch(db_session, owner, 700_002, last_checked_at=now - timedelta(hours=1))
    await make_watch(db_session, owner, 700_003, last_checked_at=now)  # щойно перевірене
    await make_watch(db_session, owner, 700_004, is_active=False)
    await make_watch(db_session, owner, 700_005, status=WatchStatus.DELETED)

    overview = await collect_overview(db_session, redis)

    assert overview.queue.watches_due == 2


# ═══ 6. Redis: слоти, локи, бекоф — і його падіння ═══════════════════


async def test_slots_locks_and_backoff_are_read_from_redis(
    client: AsyncClient, db_session: AsyncSession, redis: FakeRedis
) -> None:
    """Засіяні ключі перетворюються рівно на ті числа, які обіцяє схема.

    Заразом це перевірка того, що ключі читаються за **тими самими**
    префіксами, що їх ставить `app/core/locks.py`: одрук у префіксі дав би
    вічні нулі, які виглядають як «нічого не відбувається».
    """
    tokens = await make_moderator(client, db_session)
    owner = await make_user(db_session, "redis-owner@example.com")
    first = await make_filter(db_session, owner, name="first")
    second = await make_filter(db_session, owner, name="second")
    await redis.set(f"{OLX_SLOT_PREFIX}0", "taken")
    await redis.set(f"{FILTER_LOCK_PREFIX}{first.id}", "polling")
    await redis.set(f"{FILTER_BACKOFF_PREFIX}{second.id}", "3")

    olx = (await fetch_overview(client, tokens)).json()["olx"]

    assert olx["slots_busy"] == 1
    assert olx["slots_free"] == olx["slots_total"] - 1
    assert olx["active_polls"] == 1
    assert olx["filters_backed_off"] == 1


async def test_free_slots_equal_the_ceiling_when_nothing_runs(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Нічого не йде — вільні всі слоти, і це нуль зайнятих, а не `null`.

    Пара до тесту про мертвий Redis: `null` там означає «не знаємо», тож тут
    має бути видно, що нуль — це справжній нуль.
    """
    tokens = await make_moderator(client, db_session)

    olx = (await fetch_overview(client, tokens)).json()["olx"]

    assert olx["slots_busy"] == 0
    assert olx["slots_free"] == olx["slots_total"]
    assert olx["active_polls"] == 0


class DeadRedis(FakeRedis):
    """Redis, який не відповідає ні на що. Рівно те, що бачить застосунок під час інциденту."""

    async def get(self, *args: object, **kwargs: object) -> Any:
        raise RedisConnectionError("Redis лежить")

    async def mget(self, *args: object, **kwargs: object) -> Any:
        raise RedisConnectionError("Redis лежить")


async def test_overview_survives_a_dead_redis(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Redis лежить — маршрут віддає `200` і те, що вдалося зібрати з бази.

    Найважливіша властивість усього ендпоінта. Цей екран дивляться **саме
    тоді, коли щось зламалося**, тож 500 у момент інциденту — найгірша з
    можливих поведінок: адмін лишається без єдиної картини стану рівно тоді,
    коли вона потрібна.

    Дві окремі вимоги, і друга не менш важлива за першу: недоступні числа —
    `null`, а **не нулі**. Нуль тут читався б як «слоти вільні, ніхто нічого не
    робить», тобто збрехав би рівно в той бік, який заспокоює. При цьому
    `slots_total` лишається числом: стеля відома з конфіга й без Redis.
    """
    tokens = await make_moderator(client, db_session)
    owner = await make_user(db_session, "dead-redis@example.com")
    instance = await make_filter(db_session, owner)
    await make_run(db_session, instance, started_at=datetime.now(UTC), requests=4)

    dead = DeadRedis(decode_responses=True)
    app.dependency_overrides[get_redis] = lambda: dead
    try:
        response = await fetch_overview(client, tokens)
    finally:
        await dead.aclose()

    assert response.status_code == 200, response.text
    body = response.json()
    # Частина з Postgres дожила цілою — заради неї все й затівалося.
    assert body["polling"]["total"] == 1
    assert body["polling"]["requests"] == 4
    assert body["queue"]["filters_active"] == 1
    # Частина з Redis чесно порожня, а не занулена.
    assert body["health"] is None
    assert body["health_stale"] is None
    assert body["olx"]["slots_busy"] is None
    assert body["olx"]["slots_free"] is None
    assert body["olx"]["active_polls"] is None
    assert body["olx"]["filters_backed_off"] is None
    # Стеля одночасності відома з конфіга — вона є навіть без Redis.
    assert body["olx"]["slots_total"] >= 1
