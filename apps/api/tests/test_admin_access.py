"""Адмінська особистість: повні права (`AdminUser`) і те, як їх набувають.

Файл написаний, коли права були булевою колонкою `users.is_admin`. Колонки
більше немає — є `users.role` (`app/models/user.py`), і `AdminUser` став
аліасом до `SuperadminUser`. **Тести лишилися ті самі навмисно**: вони пінять
не колонку, а обіцянку — «повні права має рівно той самий набір людей, що й
до ролей, і набуває їх так само тихо й вручну». Якщо роль щось із цього
змінила б, червоним стало б саме тут. Ієрархію ролей перевіряє сусідній
`test_roles.py`.

🔴 **Найважливіше тут — те, чого немає.** Ця хвиля не додала жодного
адмінського маршруту: `AdminUser` існує, споживача в нього поки що нуль.
Тому найдорожчий тест файлу не той, що пускає адміністратора всередину, а
розділ 1 — той, що перевіряє, що після міграції адміністраторів **нуль**, і
новий акаунт ним теж не стає. Дефолт `user` — це весь захист, який відрізняє
«права заведено» від «права роздано всім».

Друге за ціною — розділ 3 і в ньому
`test_unverified_admin_is_refused`. Він пінить, чому залежність побудована
поверх `VerifiedUser`, а не поверх `CurrentUser`: адміністратор із
непідтвердженою поштою всередину не проходить. Якщо колись хтось «спростить»
залежність до `CurrentUser`, червоним стане саме він.

Маршрут `/__test__/admin-only` живе **тільки тут**, у власному застосунку
тестового модуля: перевіряти залежність без жодного її споживача інакше
неможливо, а заводити заглушку в продакшн-роутері заради тесту — ні.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AdminUser
from app.core.db import get_session
from app.core.errors import register_exception_handlers
from app.core.rate_limit import RateLimiter, get_rate_limiter
from app.core.redis import get_redis
from app.core.token_store import TokenDenylist, get_token_denylist
from app.models import User
from app.models.user import MODERATOR_ROLES, Role
from tests.conftest import (
    DEFAULT_CLIENT_IP,
    auth_headers,
    create_user_with_tokens,
    error_code,
)


async def enable_mfa_directly(session: AsyncSession, email: str) -> None:
    """Увімкнути 2FA повз HTTP: підтверджений секрет у `user_totp`.

    Потрібно рівно для того, щоб адміністратор у тестах проходив свій гейт:
    від хвилі 2FA `ModeratorUser`/`SuperadminUser` вимагають не лише ролі, а й
    увімкненого другого фактора (`app/api/deps.py`). Проходити заради цього
    справжній шлях `setup → confirm` у кожному адмінському тесті означало б
    перевіряти підключення 2FA сто разів у файлах, які взагалі не про неї; сам
    шлях перевіряє `tests/test_mfa.py`.

    ⚠️ Секрет тут навмисно **фіктивний і незашифрований коректно** — рядок
    просто має бути. Жоден код цим секретом не перевіряється: гейт дивиться
    лише на `confirmed_at IS NOT NULL`. Тому тест, якому потрібен **робочий**
    код, мусить іти справжнім шляхом (`tests/test_mfa.py::enable_mfa`), а не
    цим хелпером.

    Ідемпотентний: повторний виклик нічого не ламає — рядок у людини рівно
    один (`UNIQUE` на `user_id`).
    """
    await session.execute(
        text(
            "INSERT INTO user_totp (user_id, secret_encrypted, confirmed_at) "
            "SELECT id, 'test-fixture-not-a-real-secret', now() FROM users WHERE email = :email "
            "ON CONFLICT (user_id) DO UPDATE SET confirmed_at = now()"
        ),
        {"email": email},
    )
    await session.commit()
    session.expire_all()


async def set_role(session: AsyncSession, email: str, role: Role, *, with_mfa: bool = True) -> None:
    """Виставити роль повз HTTP — рівно те, що робить `scripts/grant_role.py`.

    Маршруту, який видає ролі, поки немає (він у хвилі 3), тому це і в тесті, і
    в проді єдиний шлях: правка колонки на сервері. Хелпер не обхідний шлях
    заради тесту, а буквальне відтворення продакшн-процедури.

    🔴 **Разом із адмінською роллю хелпер вмикає й 2FA** — і це не приховане
    зручне доповнення, а те, що робить його чесним відтворенням проду. Від
    хвилі 2FA адмін без другого фактора **не є працездатним адміном**: гейти
    `ModeratorUser`/`SuperadminUser` його не пускають нікуди. Хелпер, який
    роздавав би саму роль, створював би стан, у якому реальна адмінка не
    працює, — і десятки тестів, що ним користуються, перевіряли б неіснуючу
    конфігурацію.

    Роль `user` 2FA не вмикає: там вмикати нічого й нема для чого.

    Тести, яким потрібен саме стан «роль є, 2FA немає» (їх два, і обидва в
    `tests/test_mfa.py`, розділ 7), кличуть `set_role` із `with_mfa=False` —
    і перевіряють рівно те, що людина в такому стані в адмінку не проходить.

    ⚠️ `expire_all()` наприкінці — з тієї ж причини, що і в `set_plan`
    (`tests/test_plans.py`): тест ділить сесію із застосунком, і без скидання
    identity map наступний запит прочитав би користувача з пам'яті сесії, зі
    старою роллю.
    """
    await session.execute(
        text("UPDATE users SET role = :role WHERE email = :email"),
        {"role": role.value, "email": email},
    )
    await session.commit()
    session.expire_all()
    if with_mfa and role in MODERATOR_ROLES:
        await enable_mfa_directly(session, email)


async def set_admin(session: AsyncSession, email: str, *, is_admin: bool = True) -> None:
    """Сумісний фасад над `set_role`: «зробити/розжалувати повного адміністратора».

    Лишений під старим іменем і зі старою сигнатурою навмисно — ним
    користується `test_admin_plan_endpoint.py`, і переписувати десяток його
    викликів заради ролей означало б роздути диф там, де по суті нічого не
    змінилося: `is_admin=True` як було, так і лишилося «повні права».
    Відповідність `is_admin ↔ superadmin` тут же й закріплена — якщо вона
    колись поїде, поїдуть обидва файли одразу.
    """
    await set_role(session, email, Role.SUPERADMIN if is_admin else Role.USER)


@pytest.fixture
async def admin_client(
    db_session: AsyncSession,
    denylist: TokenDenylist,
    rate_limiter: RateLimiter,
    redis: FakeRedis,
) -> AsyncIterator[AsyncClient]:
    """Клієнт до застосунку з одним-єдиним маршрутом за `AdminUser`.

    Окремий `FastAPI()`, а не `app.include_router(...)` на продакшн-застосунку:
    підмішаний туди маршрут лишився б у ньому на весь прогін (і в
    `/openapi.json`), бо `app` — модульний синглтон, спільний для всіх тестів.
    Обробники помилок ставимо ті самі (`register_exception_handlers`) — інакше
    `403` приїхав би голим `{"detail": ...}` замість нашого конверта, і тест
    перевіряв би не той формат, який бачить клієнт.

    Підміни залежностей ті самі, що у фікстурі `client`: та сама транзакція,
    той самий фальшивий Redis, тож токени, видані звичайним клієнтом,
    приймаються і тут.
    """
    test_app = FastAPI()
    register_exception_handlers(test_app)

    @test_app.get("/__test__/admin-only")
    async def admin_only(user: AdminUser) -> dict[str, object]:
        return {"id": user.id, "email": user.email}

    test_app.dependency_overrides[get_session] = lambda: db_session
    test_app.dependency_overrides[get_token_denylist] = lambda: denylist
    test_app.dependency_overrides[get_rate_limiter] = lambda: rate_limiter
    test_app.dependency_overrides[get_redis] = lambda: redis
    async with AsyncClient(
        transport=ASGITransport(app=test_app, client=(DEFAULT_CLIENT_IP, 12345)),
        base_url="http://testserver",
    ) as http_client:
        yield http_client


# ═══ 1. Дефолт: адміністраторів нуль ═════════════════════════════════


async def test_existing_user_is_not_an_admin_after_the_migration(
    db_session: AsyncSession,
) -> None:
    """🔴 Найдорожчий тест файлу: міграція нікому нічого не роздала.

    `db_session` приходить із бази, прогнаної міграціями до head, тож рядок,
    вставлений тут без згадки про ознаку, — це рівно те, що станеться з
    кожним наявним користувачем у мить `alembic upgrade`. Він має прокинутись
    **без** прав.

    Саме тут видно, чому дефолт протилежний до `users.plan` (`paid`): там
    дефолт означав «не змінити нічого» й тому був широким, тут «не змінити
    нічого» означає «не видати нікому», і тому вузький. Помилка тут була б
    найтихішою з можливих: усе зелене, міграція проїхала, а кожен акаунт у
    базі — адміністратор.
    """
    role = await db_session.scalar(
        text("INSERT INTO users (email, password_hash) VALUES (:email, 'x') RETURNING role"),
        {"email": "admin-legacy@example.com"},
    )

    assert role == Role.USER.value, "наявний користувач не має прокидатися адміністратором"


async def test_registered_user_is_not_an_admin(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Реєстрація не робить адміністратором — жодним шляхом і жодним полем."""
    await create_user_with_tokens(client, "admin-new@example.com")

    role = await db_session.scalar(
        text("SELECT role FROM users WHERE email = :email"),
        {"email": "admin-new@example.com"},
    )

    assert role == Role.USER.value


async def test_admin_flag_is_set_by_hand_and_only_for_that_user(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Права виставляються правкою колонки й не зачіпають сусідів.

    Заразом пінить, що роль саме **на користувача**, а не глобальний
    перемикач: другий акаунт лишається без прав.
    """
    await create_user_with_tokens(client, "admin-one@example.com")
    await create_user_with_tokens(client, "admin-other@example.com")

    await set_admin(db_session, "admin-one@example.com")

    result = await db_session.execute(
        text("SELECT email, role FROM users WHERE email LIKE 'admin-%@example.com'")
    )
    rows: dict[str, str] = {row.email: row.role for row in result}

    assert rows["admin-one@example.com"] == Role.SUPERADMIN.value
    assert rows["admin-other@example.com"] == Role.USER.value


# ═══ 2. Модель знає про ознаку ═══════════════════════════════════════


async def test_model_reads_the_flag_back(client: AsyncClient, db_session: AsyncSession) -> None:
    """Роль є не лише в БД, а й у моделі — інакше `AdminUser` не мав би що читати.

    Читається саме `is_admin`, хоч колонки з таким іменем уже немає: властивість
    моделі обчислюється з ролі, і цей тест пінить, що обчислення живе й віддає
    те саме, що віддавала колонка.
    """
    await create_user_with_tokens(client, "admin-model@example.com")

    user = await db_session.scalar(
        text("SELECT id FROM users WHERE email = :email"), {"email": "admin-model@example.com"}
    )
    loaded = await db_session.get(User, user)
    assert loaded is not None
    assert loaded.is_admin is False

    await set_admin(db_session, "admin-model@example.com")

    refreshed = await db_session.get(User, user)
    assert refreshed is not None
    assert refreshed.is_admin is True


# ═══ 3. `AdminUser` крізь HTTP ═══════════════════════════════════════


async def test_anonymous_gets_401(admin_client: AsyncClient) -> None:
    """Без токена — 401, ще до будь-якої розмови про права."""
    response = await admin_client.get("/__test__/admin-only")

    assert response.status_code == 401, response.text


async def test_ordinary_user_gets_403(client: AsyncClient, admin_client: AsyncClient) -> None:
    """Звичайний підтверджений користувач — 403 `admin_required`."""
    tokens = await create_user_with_tokens(client, "admin-plain@example.com")

    response = await admin_client.get(
        "/__test__/admin-only", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 403, response.text
    assert error_code(response) == "admin_required"


async def test_refusal_does_not_reveal_the_flag_exists(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    """🔴 Текст відмови не розповідає ні про ознаку, ні про причину.

    Пінить обіцянку, від якої залежатиме маршрут наступної хвилі
    (`POST /admin/users/{user_id}/plan` з **чужим** `user_id`): за відповіддю
    не можна відрізнити «ти не адміністратор» від «такого користувача немає»,
    бо в ній немає ні слова про адміністрування, ні деталей по полях.
    """
    tokens = await create_user_with_tokens(client, "admin-quiet@example.com")

    response = await admin_client.get(
        "/__test__/admin-only", headers=auth_headers(tokens["access_token"])
    )
    body = response.json()["error"]

    assert body["details"] is None
    lowered = body["message"].lower()
    for leak in ("is_admin", "role", "роль", "адмін", "admin"):
        assert leak not in lowered, f"повідомлення видає причину відмови: {body['message']}"


async def test_unverified_admin_is_refused(
    client: AsyncClient, admin_client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 Ознака є, пошта не підтверджена — усередину не пускають.

    Саме цей тест тримає рішення будувати залежність поверх `VerifiedUser`, а
    не поверх `CurrentUser`: акаунт із непідтвердженою поштою — це або
    незавершена реєстрація, або чужий вхід, і в обох випадках роздавати права
    рано. «Спрощення» залежності до `CurrentUser` червонить рівно його.

    Код відмови — `email_not_verified`, бо гейт пошти спрацьовує першим і
    ознака при цьому взагалі не читається.
    """
    tokens = await create_user_with_tokens(client, "admin-unverified@example.com", verified=False)
    await set_admin(db_session, "admin-unverified@example.com")

    response = await admin_client.get(
        "/__test__/admin-only", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 403, response.text
    assert error_code(response) == "email_not_verified"


async def test_verified_admin_gets_in(
    client: AsyncClient, admin_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Підтверджена пошта плюс ознака — і залежність віддає саме цього користувача."""
    tokens = await create_user_with_tokens(client, "admin-real@example.com")
    await set_admin(db_session, "admin-real@example.com")

    response = await admin_client.get(
        "/__test__/admin-only", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 200, response.text
    assert response.json()["email"] == "admin-real@example.com"


async def test_revoking_the_flag_closes_the_door_again(
    client: AsyncClient, admin_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Права знімаються тим самим `UPDATE`-ом — і токен на руках не рятує.

    Важливо, бо ознака читається з БД на кожен запит, а не з токена: інакше
    зняття прав діяло б лише після того, як у людини протухне access-токен.
    """
    tokens = await create_user_with_tokens(client, "admin-revoked@example.com")
    await set_admin(db_session, "admin-revoked@example.com")
    headers = auth_headers(tokens["access_token"])

    assert (await admin_client.get("/__test__/admin-only", headers=headers)).status_code == 200

    await set_admin(db_session, "admin-revoked@example.com", is_admin=False)

    after = await admin_client.get("/__test__/admin-only", headers=headers)
    assert after.status_code == 403, after.text
    assert error_code(after) == "admin_required"


# ═══ 4. Правда про свої права — у профілі ════════════════════════════


async def test_profile_says_not_an_admin_by_default(client: AsyncClient) -> None:
    """`GET /me` віддає ознаку, і для звичайного користувача вона `false`."""
    tokens = await create_user_with_tokens(client, "admin-me-plain@example.com")

    response = await client.get("/me", headers=auth_headers(tokens["access_token"]))

    assert response.status_code == 200, response.text
    assert response.json()["is_admin"] is False


async def test_profile_tells_an_admin_they_are_one(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Суперадмін бачить `true` — це те, з чого веб вирішує, чи малювати розділ.

    ⚠️ Саме **підказка для інтерфейсу**, і не більше: жодного дозволу з
    `is_admin: true` у відповіді не випливає, кожен адмінський маршрут
    перевіряє ознаку сам (розділ 3 вище).
    """
    tokens = await create_user_with_tokens(client, "admin-me-real@example.com")
    await set_admin(db_session, "admin-me-real@example.com")

    response = await client.get("/me", headers=auth_headers(tokens["access_token"]))

    assert response.status_code == 200, response.text
    assert response.json()["is_admin"] is True
