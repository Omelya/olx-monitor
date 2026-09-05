"""`POST /admin/users/{user_id}/plan` — адмінська зміна полиці.

Окремий файл, а не розділ у `tests/test_plans.py`: той уже 754 рядки й
перевіряє **застосування** полиці (ліміти, поріг періодичності), а
`test_plans_catalog.py` — сітку назовні. Тут третя властивість: що полицю
**можна змінити запитом**, і що змінити її може рівно той, кому дозволено.

🔴 **Найдорожчий тест файлу — `test_refusal_is_identical_for_existing_and_missing_user`**
(розділ 3). Маршрут приймає **чужий** `user_id`, тобто найпростіше зловживання
ним — перебирати ідентифікатори й дивитися, які «зайняті». Тримає це порядок
обчислення, а не текст: `AdminUser` — залежність, тож для стороннього запит
закінчується `403` ще до першого походу в БД. Цей тест — єдине, що зробить
червоним «оптимізацію», яка занесе пошук користувача вперед авторизації.

Другий за ціною — `test_downgrade_does_not_disable_anything` (розділ 4):
переведення на вужчу полицю нічого не вимикає й не видаляє. Це чинна
властивість сервісу («межа діє на створення й увімкнення, а не заднім числом»,
`app/services/plans.py`), і саме цей маршрут — найімовірніше місце, де її
зламають тихо: «переводимо на free — треба ж прибрати зайве».

Ознака адміністратора видається так само, як у `tests/test_admin_access.py`, —
`UPDATE`-ом повз HTTP: маршруту, який її роздає, немає й не буде. Хелпер
`set_admin` береться звідти, щоб не завести другого його втілення.
"""

from __future__ import annotations

import logging

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import Plan
from app.services.plans import PlanLimits
from tests.conftest import auth_headers, create_user_with_tokens, error_code, filter_payload
from tests.test_admin_access import set_admin


async def user_id_of(session: AsyncSession, email: str) -> int:
    """Ідентифікатор користувача за поштою — маршрут адресується саме ним."""
    user_id = await session.scalar(
        text("SELECT id FROM users WHERE email = :email"), {"email": email}
    )
    assert user_id is not None, f"користувача {email!r} немає в базі"
    return int(user_id)


async def plan_in_db(session: AsyncSession, email: str) -> str:
    """Полиця, прочитана з БД повз застосунок.

    ⚠️ `expire_all()` перед читанням — з тієї ж причини, що і в `set_plan`
    (`tests/test_plans.py`): тест ділить сесію із застосунком, тож без скидання
    identity map ми прочитали б об'єкт із пам'яті сесії, а не рядок із бази — і
    тест «у БД справді записано» перевіряв би кеш SQLAlchemy.
    """
    session.expire_all()
    plan = await session.scalar(
        text("SELECT plan FROM users WHERE email = :email"), {"email": email}
    )
    return str(plan)


async def make_admin(
    client: AsyncClient, session: AsyncSession, email: str = "plan-admin@example.com"
) -> dict[str, str]:
    """Зареєструвати підтвердженого користувача й видати йому ознаку."""
    tokens = await create_user_with_tokens(client, email)
    await set_admin(session, email)
    return tokens


async def set_plan_via_api(
    client: AsyncClient, admin_tokens: dict[str, str], user_id: int, plan: Plan
) -> Response:
    """Сам запит — щоб у тестах лишалося видно те, що вони перевіряють."""
    return await client.post(
        f"/admin/users/{user_id}/plan",
        headers=auth_headers(admin_tokens["access_token"]),
        json={"plan": plan.value},
    )


# ═══ 1. Полиця справді міняється, і відповідь це показує ═════════════


@pytest.mark.parametrize(
    ("start", "target"),
    [(Plan.FREE, Plan.PAID), (Plan.PAID, Plan.FREE)],
    ids=["free→paid", "paid→free"],
)
async def test_admin_moves_a_user_between_shelves(
    client: AsyncClient, db_session: AsyncSession, start: Plan, target: Plan
) -> None:
    """Обидва напрямки: у відповіді **нова** полиця й **нові** числа, у БД — запис.

    Числа звіряються з `PlanLimits.resolve(target)`, а не з виписаними руками
    константами, і це принципово: тест із власною копією сітки перестав би
    ловити розходження джерел, заради якого вся ця місія й робиться. Комірки
    сітки як продуктове рішення пінить `tests/test_plans.py`.
    """
    admin = await make_admin(client, db_session)
    email = f"plan-move-{start.value}-{target.value}@example.com"
    await create_user_with_tokens(client, email)
    user_id = await user_id_of(db_session, email)
    # Стартова полиця — теж через маршрут: дефолт колонки `paid`, і без цього
    # кроку випадок `free → paid` починався б не з тієї полиці, з якої заявлено.
    await set_plan_via_api(client, admin, user_id, start)

    response = await set_plan_via_api(client, admin, user_id, target)

    assert response.status_code == 200, response.text
    body = response.json()
    limits = PlanLimits.resolve(target)
    assert body["plan"] == target.value
    assert body["id"] == user_id
    assert body["max_active_filters"] == limits.max_active_filters
    assert body["max_active_watches"] == limits.max_active_watches
    assert body["min_check_interval_seconds"] == limits.min_check_interval_seconds
    assert body["webhook_allowed"] == limits.webhook_allowed
    assert await plan_in_db(db_session, email) == target.value


async def test_the_user_sees_the_new_plan_in_their_own_profile(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Зміна видно й самій людині — з її токеном, який ніхто не перевидавав.

    Пінить, що полиця живе в БД, а не в чомусь, що клієнт адміністратора
    отримав у відповідь: `GET /me` іншої сесії показує нову полицю одразу.
    """
    admin = await make_admin(client, db_session)
    tokens = await create_user_with_tokens(client, "plan-self-view@example.com")
    user_id = await user_id_of(db_session, "plan-self-view@example.com")

    await set_plan_via_api(client, admin, user_id, Plan.FREE)

    profile = await client.get("/me", headers=auth_headers(tokens["access_token"]))
    assert profile.status_code == 200, profile.text
    assert profile.json()["plan"] == Plan.FREE.value


async def test_setting_the_same_plan_twice_succeeds(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Ідемпотентність: маршрут описує бажаний стан, а не перехід.

    Повтор — штатна дія (двічі натиснута кнопка, повтор після таймауту), і
    `409` на неї змусив би клієнта спочатку читати поточну полицю, щоб
    вирішити, чи можна писати.
    """
    admin = await make_admin(client, db_session)
    await create_user_with_tokens(client, "plan-idempotent@example.com")
    user_id = await user_id_of(db_session, "plan-idempotent@example.com")

    first = await set_plan_via_api(client, admin, user_id, Plan.FREE)
    second = await set_plan_via_api(client, admin, user_id, Plan.FREE)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert second.json()["plan"] == Plan.FREE.value
    assert await plan_in_db(db_session, "plan-idempotent@example.com") == Plan.FREE.value


async def test_admin_can_change_their_own_plan(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Адміністратор міняє полицю **собі** — і це навмисно дозволено.

    Заборона нічого не захищала б: адміністратор обійшов би її другим акаунтом
    або тим самим `UPDATE users SET plan = …`, до якого в нього доступ уже є
    (саме ним він і став адміністратором). Тобто вона коштувала б гілки коду й
    давала б ілюзію межі. Загроза тут інша — «адміністратором став не той», — і
    її стереже дефолт `is_admin = false` разом із відсутністю маршруту, що
    видає ознаку (`tests/test_admin_access.py`, розділ 1).

    Тест лишається тут як **зафіксоване рішення**: якщо колись з'явиться
    `if user_id == admin.id: raise …`, червоним стане саме він, і автор тієї
    гілки муситиме назвати підставу.
    """
    admin = await make_admin(client, db_session, "plan-admin-self@example.com")
    admin_id = await user_id_of(db_session, "plan-admin-self@example.com")

    response = await set_plan_via_api(client, admin, admin_id, Plan.FREE)

    assert response.status_code == 200, response.text
    assert response.json()["plan"] == Plan.FREE.value
    assert response.json()["is_admin"] is True, "полиця не має чіпати прав"
    assert await plan_in_db(db_session, "plan-admin-self@example.com") == Plan.FREE.value


# ═══ 2. Зміна справді діє на ліміти ══════════════════════════════════


async def test_downgrade_actually_closes_the_limit(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Головний тест «ендпоінт справді щось робить», а не пише колонку в порожнечу.

    Уся решта файлу перевіряє відповідь і рядок у БД — а це видно й у маршруті,
    який записав би колонку, ніде не читану. Тут ланцюг замикається крізь HTTP:
    людина на `paid` заводить три фільтри, адміністратор переводить її на
    `free` (стеля — три), і четвертий уже не створюється.

    Стелю `free` беремо з `PlanLimits.resolve()`, а не числом: тест не має
    ламатися від перегляду сітки, він про механізм.

    ⚠️ Інтервал скрізь — `free`-івський, бо на цій полиці **дві** межі, і
    швидша з них спрацьовує першою: з дефолтними 300 с четвертий фільтр упав би
    `422` по періодичності, і тест був би зеленим, ніколи не дійшовши до
    ліміту кількості, який він перевіряє.
    """
    admin = await make_admin(client, db_session)
    tokens = await create_user_with_tokens(client, "plan-limit-bites@example.com")
    headers = auth_headers(tokens["access_token"])
    user_id = await user_id_of(db_session, "plan-limit-bites@example.com")
    free = PlanLimits.resolve(Plan.FREE)
    slow = free.min_check_interval_seconds
    for n in range(free.max_active_filters):
        created = await client.post(
            "/filters",
            headers=headers,
            json=filter_payload(f"Фільтр {n}", check_interval_seconds=slow),
        )
        assert created.status_code == 201, created.text

    await set_plan_via_api(client, admin, user_id, Plan.FREE)

    over = await client.post(
        "/filters", headers=headers, json=filter_payload("Зайвий", check_interval_seconds=slow)
    )
    assert over.status_code == 409, over.text
    assert error_code(over) == "active_filter_limit_reached"


async def test_upgrade_actually_opens_the_limit(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Зворотний бік: переведення вгору знімає межу тим самим запитом.

    Без нього «зміна діє» можна було б задовольнити маршрутом, який лише
    звужує. Тут людина впирається у стелю `free`, після підвищення створює
    наступний фільтр — і ніякого перевходу для цього не потрібно.
    """
    admin = await make_admin(client, db_session)
    tokens = await create_user_with_tokens(client, "plan-limit-opens@example.com")
    headers = auth_headers(tokens["access_token"])
    user_id = await user_id_of(db_session, "plan-limit-opens@example.com")
    await set_plan_via_api(client, admin, user_id, Plan.FREE)
    free = PlanLimits.resolve(Plan.FREE)
    slow = free.min_check_interval_seconds
    for n in range(free.max_active_filters):
        await client.post(
            "/filters",
            headers=headers,
            json=filter_payload(f"Фільтр {n}", check_interval_seconds=slow),
        )
    blocked = await client.post(
        "/filters", headers=headers, json=filter_payload("Ще один", check_interval_seconds=slow)
    )
    assert blocked.status_code == 409, blocked.text
    assert error_code(blocked) == "active_filter_limit_reached"

    await set_plan_via_api(client, admin, user_id, Plan.PAID)

    allowed = await client.post(
        "/filters", headers=headers, json=filter_payload("Тепер можна", check_interval_seconds=slow)
    )
    assert allowed.status_code == 201, allowed.text


# ═══ 3. 🔴 Маршрут не є оракулом по чужих акаунтах ═══════════════════


async def test_refusal_is_identical_for_existing_and_missing_user(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Для стороннього відповідь однакова, є така людина чи немає.

    Це головна вимога безпеки маршруту. Інакше звичайний користувач перебирав
    би `user_id` і дізнавався, які зайняті, — тобто хто зареєстрований у
    сервісі. Тримає це **порядок**, а не текст: `AdminUser` — залежність, тож
    FastAPI відмовляє ще до входу в тіло функції, де стався б `session.get()`.
    Тому й порівнюємо повністю — статус **і** тіло: розійтися вони можуть лише
    якщо хтось занесе пошук користувача вперед авторизації.

    Неіснуючий id береться завідомо вільним (`max(id) + 1000`), а не
    константою: у спільній базі константа рано чи пізно виявиться зайнятою, і
    тест став би зеленим із неправильної причини.
    """
    tokens = await create_user_with_tokens(client, "plan-outsider@example.com")
    headers = auth_headers(tokens["access_token"])
    await create_user_with_tokens(client, "plan-victim@example.com")
    existing_id = await user_id_of(db_session, "plan-victim@example.com")
    missing_id = int(await db_session.scalar(text("SELECT max(id) + 1000 FROM users")) or 10_000)

    on_existing = await client.post(
        f"/admin/users/{existing_id}/plan", headers=headers, json={"plan": Plan.FREE.value}
    )
    on_missing = await client.post(
        f"/admin/users/{missing_id}/plan", headers=headers, json={"plan": Plan.FREE.value}
    )

    assert on_existing.status_code == 403, on_existing.text
    assert error_code(on_existing) == "admin_required"
    assert on_missing.status_code == on_existing.status_code, "статус видає існування акаунта"
    assert on_missing.json() == on_existing.json(), "тіло відмови видає існування акаунта"
    # І, звісно, нічого не змінилося: відмова має бути відмовою, а не «403 і все одно записав».
    assert await plan_in_db(db_session, "plan-victim@example.com") == Plan.PAID.value


async def test_the_outsider_cannot_change_anything(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Звичайний користувач — `403 admin_required`, навіть щодо **власної** полиці.

    Саме тут видно, що self-serve upgrade маршрутом не з'явився: відсутність
    прав не має «пом'якшуватися» тим, що людина міняє полицю собі. Інакше
    платна полиця стала б безкоштовною роздачею в один запит.
    """
    tokens = await create_user_with_tokens(client, "plan-self-upgrade@example.com")
    own_id = await user_id_of(db_session, "plan-self-upgrade@example.com")

    response = await client.post(
        f"/admin/users/{own_id}/plan",
        headers=auth_headers(tokens["access_token"]),
        json={"plan": Plan.PAID.value},
    )

    assert response.status_code == 403, response.text
    assert error_code(response) == "admin_required"


async def test_preferences_endpoint_still_refuses_to_touch_the_plan(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 `PATCH /me/preferences` полицю не приймає — і не почне.

    Другий бік попереднього тесту: обійти адмінський маршрут можна не лише
    стуканням у нього, а й тим, що полиця тихо просочиться в чуже тіло запиту.
    `extra="forbid"` у `UserPreferencesUpdate` дає `422`, і саме це тут і
    пінимо — разом з тим, що колонка не зрушила.
    """
    tokens = await create_user_with_tokens(client, "plan-via-prefs@example.com")

    response = await client.patch(
        "/me/preferences",
        headers=auth_headers(tokens["access_token"]),
        json={"plan": Plan.FREE.value},
    )

    assert response.status_code == 422, response.text
    assert await plan_in_db(db_session, "plan-via-prefs@example.com") == Plan.PAID.value


async def test_a_soft_deleted_account_can_still_be_moved(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """М'яко видалений акаунт полицю отримати може — і це навмисно.

    `deleted_at` у маршруті не перевіряється: акаунт у вікні відновлення ще
    повертається входом (`POST /auth/restore`), і адміністраторові, який готує
    це повернення, природно виставити полицю наперед. Відмовляти в записі
    колонки людині, чий рядок ще існує, немає з чого — жодної дії в сервісі ця
    зміна не запускає.

    Тест лишається як **зафіксоване рішення**: `404` на видалений акаунт був би
    захисною поведінкою, але заразом зробив би маршрут оракулом ще й по стану
    акаунта — з боку адміністратора це не шкода, але й користі нуль.
    """
    admin = await make_admin(client, db_session)
    await create_user_with_tokens(client, "plan-deleted@example.com")
    user_id = await user_id_of(db_session, "plan-deleted@example.com")
    await db_session.execute(
        text("UPDATE users SET deleted_at = now() WHERE email = :email"),
        {"email": "plan-deleted@example.com"},
    )
    await db_session.commit()
    db_session.expire_all()

    response = await set_plan_via_api(client, admin, user_id, Plan.FREE)

    assert response.status_code == 200, response.text
    assert response.json()["plan"] == Plan.FREE.value
    assert await plan_in_db(db_session, "plan-deleted@example.com") == Plan.FREE.value


async def test_admin_gets_404_for_a_missing_user(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Адміністраторові `404` доречний: він має право знати, що помилився id.

    Різниця відповідей з'являється **лише після** пройденої авторизації —
    попередній тест пінить, що до неї її немає. Ховати від адміністратора те,
    до чого він і так має доступ, було б не безпекою, а перешкодою в
    налагодженні.
    """
    admin = await make_admin(client, db_session)
    missing_id = int(await db_session.scalar(text("SELECT max(id) + 1000 FROM users")) or 10_000)

    response = await set_plan_via_api(client, admin, missing_id, Plan.FREE)

    assert response.status_code == 404, response.text
    assert error_code(response) == "not_found"


async def test_anonymous_is_refused(client: AsyncClient, db_session: AsyncSession) -> None:
    """Без токена — `401`, ще до будь-якої розмови про права й про існування id."""
    await create_user_with_tokens(client, "plan-anon-target@example.com")
    user_id = await user_id_of(db_session, "plan-anon-target@example.com")

    response = await client.post(f"/admin/users/{user_id}/plan", json={"plan": Plan.FREE.value})

    assert response.status_code == 401, response.text


async def test_unverified_admin_is_refused(client: AsyncClient, db_session: AsyncSession) -> None:
    """Ознака є, пошта не підтверджена — усередину не пускають.

    Той самий гейт, що пінить `tests/test_admin_access.py::test_unverified_admin_is_refused`,
    але вже на справжньому маршруті: `AdminUser` побудований поверх
    `VerifiedUser`, тож `email_not_verified` спрацьовує першим, і ознака навіть
    не читається.
    """
    tokens = await create_user_with_tokens(
        client, "plan-admin-unverified@example.com", verified=False
    )
    await set_admin(db_session, "plan-admin-unverified@example.com")
    await create_user_with_tokens(client, "plan-unverified-target@example.com")
    user_id = await user_id_of(db_session, "plan-unverified-target@example.com")

    response = await client.post(
        f"/admin/users/{user_id}/plan",
        headers=auth_headers(tokens["access_token"]),
        json={"plan": Plan.FREE.value},
    )

    assert response.status_code == 403, response.text
    assert error_code(response) == "email_not_verified"


async def test_revoking_the_flag_closes_the_route_immediately(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Зняття ознаки закриває маршрут негайно — старий токен на руках не рятує.

    Важливо, бо `is_admin` читається з БД на кожен запит, а не з JWT: інакше
    відкликані права діяли б ще стільки, скільки живе access-токен, і саме в
    цей проміжок колишній адміністратор роздавав би `paid`.
    """
    admin = await make_admin(client, db_session, "plan-admin-revoked@example.com")
    await create_user_with_tokens(client, "plan-revoked-target@example.com")
    user_id = await user_id_of(db_session, "plan-revoked-target@example.com")
    assert (await set_plan_via_api(client, admin, user_id, Plan.FREE)).status_code == 200

    await set_admin(db_session, "plan-admin-revoked@example.com", is_admin=False)

    after = await set_plan_via_api(client, admin, user_id, Plan.PAID)
    assert after.status_code == 403, after.text
    assert error_code(after) == "admin_required"
    assert await plan_in_db(db_session, "plan-revoked-target@example.com") == Plan.FREE.value


# ═══ 4. 🔴 Пониження нічого не вимикає й не видаляє ══════════════════


async def test_downgrade_does_not_disable_anything(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """🔴 Людина над новою стелею нічого не втрачає: усе наявне лишається живим.

    Найімовірніша тиха регресія цієї задачі — «переводимо на free, треба ж
    прибрати зайве». Не треба: межа діє на **створення й увімкнення**, а не
    заднім числом (`app/services/plans.py`). Людина з фільтрами понад стелю
    просто не створить наступного — і рівно це пінить
    `test_downgrade_actually_closes_the_limit` вище.

    Стеля `paid` піднімається `monkeypatch`-ем, щоб набрати фільтрів **вище**
    межі `free` без правки сітки: `PlanLimits.resolve()` читає `settings` на
    кожен виклик, тому зсув діє одразу (словник `PLAN_LIMITS` він не зрушив би —
    той обчислений на імпорті).
    """
    admin = await make_admin(client, db_session)
    tokens = await create_user_with_tokens(client, "plan-downgrade-keeps@example.com")
    headers = auth_headers(tokens["access_token"])
    user_id = await user_id_of(db_session, "plan-downgrade-keeps@example.com")
    over_cap = PlanLimits.resolve(Plan.FREE).max_active_filters + 2
    monkeypatch.setattr("app.core.config.settings.max_active_filters_per_user", over_cap)
    for n in range(over_cap):
        created = await client.post(
            "/filters", headers=headers, json=filter_payload(f"Наявний {n}")
        )
        assert created.status_code == 201, created.text

    response = await set_plan_via_api(client, admin, user_id, Plan.FREE)

    assert response.status_code == 200, response.text
    listed = await client.get("/filters", headers=headers)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert len(body) == over_cap, "пониження полиці не має нічого видаляти"
    assert all(item["is_active"] for item in body), "і не має нічого вимикати"


# ═══ 5. Валідація тіла ═══════════════════════════════════════════════


@pytest.mark.parametrize(
    ("body", "case"),
    [
        ({"plan": "gold"}, "невідома назва"),
        ({"plan": "FREE"}, "інший регістр"),
        ({"plan": None}, "null"),
        ({}, "порожнє тіло"),
        ({"plan": "free", "is_admin": True}, "зайве поле"),
    ],
)
async def test_bad_body_is_rejected(
    client: AsyncClient, db_session: AsyncSession, body: dict[str, object], case: str
) -> None:
    """Тіло поза словником полиць — `422`, і колонка не зрушила.

    ⚠️ Випадок «зайве поле» тут не для симетрії: без `extra="forbid"` запит
    `{"plan": "free", "is_admin": true}` тихо проїхав би, змінивши лише полицю,
    і автор клієнта був би впевнений, що видав права. Мовчазне ігнорування
    поля, названого як колонка, — найгірша з можливих відповідей.
    """
    admin = await make_admin(client, db_session)
    await create_user_with_tokens(client, "plan-bad-body@example.com")
    user_id = await user_id_of(db_session, "plan-bad-body@example.com")

    response = await client.post(
        f"/admin/users/{user_id}/plan",
        headers=auth_headers(admin["access_token"]),
        json=body,
    )

    assert response.status_code == 422, f"{case}: {response.text}"
    assert error_code(response) == "validation_error"
    assert await plan_in_db(db_session, "plan-bad-body@example.com") == Plan.PAID.value


async def test_non_numeric_user_id_is_rejected(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Нечисловий `user_id` — `422` від валідації шляху, а не `500` і не `404`."""
    admin = await make_admin(client, db_session)

    response = await client.post(
        "/admin/users/not-a-number/plan",
        headers=auth_headers(admin["access_token"]),
        json={"plan": Plan.FREE.value},
    )

    assert response.status_code == 422, response.text


# ═══ 6. Слід у лозі ══════════════════════════════════════════════════


async def test_the_change_leaves_a_trace_in_the_log(
    client: AsyncClient, db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """Зміна полиці лишає рядок із ким, звідки, куди й ким саме змінено.

    Таблиці аудиту в проєкті немає, і ця задача її не заводить — але питання
    «хто й коли видав цій людині `paid`» виникне обов'язково, а колонка
    зберігає лише поточне значення. Без цього рядка відповіді на нього не існує
    взагалі.

    Тест перевіряє **наявність усіх чотирьох складників**, а не точний текст:
    формулювання має лишатися вільним, а от втрата `id` адміністратора чи
    старої полиці зробила б запис марним рівно тоді, коли він знадобиться.
    """
    admin = await make_admin(client, db_session, "plan-log-admin@example.com")
    admin_id = await user_id_of(db_session, "plan-log-admin@example.com")
    await create_user_with_tokens(client, "plan-log-target@example.com")
    user_id = await user_id_of(db_session, "plan-log-target@example.com")

    with caplog.at_level(logging.INFO, logger="app.api.routes.admin"):
        await set_plan_via_api(client, admin, user_id, Plan.FREE)

    messages = [record.getMessage() for record in caplog.records]
    assert messages, "зміна полиці не лишила жодного сліду в лозі"
    trace = "\n".join(messages)
    assert str(user_id) in trace, "у лозі немає, кому міняли полицю"
    assert str(admin_id) in trace, "у лозі немає, хто саме змінив полицю"
    assert Plan.PAID.value in trace, "у лозі немає старої полиці"
    assert Plan.FREE.value in trace, "у лозі немає нової полиці"
