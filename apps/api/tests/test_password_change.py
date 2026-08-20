"""Зміна пароля: `POST /me/password`.

Головне тут — не сама зміна хеша, а її побічний ефект: **усі раніше видані
токени перестають працювати**. Це і є причина, з якої ендпоінт існує в такому
вигляді: пароль міняють тоді, коли підозрюють, що сесія в чужих руках, і
refresh зловмисника живе 30 днів.

Механізм — колонка `users.password_changed_at` і відсів токенів зі старішим
`iat` (`app/services/auth.py`), а не denylist у Redis: той fail-open і при
недоступному Redis мовчки пропускає перевірку. Останній тест у файлі перевіряє
саме це — що відсів переживає падіння Redis.
"""

from __future__ import annotations

import pytest
from fakeredis.aioredis import FakeRedis
from httpx import AsyncClient, Response
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import User
from tests.conftest import (
    DEFAULT_PASSWORD,
    auth_headers,
    create_user_with_tokens,
    error_code,
    login_user,
)

NEW_PASSWORD = "staple-thunder-marble-42"


async def _change_password(
    client: AsyncClient,
    access_token: str,
    *,
    current: str = DEFAULT_PASSWORD,
    new: str = NEW_PASSWORD,
) -> Response:
    return await client.post(
        "/me/password",
        json={"current_password": current, "new_password": new},
        headers=auth_headers(access_token),
    )


# ────────────────────────────── успішний шлях ──────────────────────────────


async def test_change_password_switches_credentials(client: AsyncClient) -> None:
    """Новий пароль пускає, старий — ні."""
    tokens = await create_user_with_tokens(client, "change@example.com")

    response = await _change_password(client, tokens["access_token"])
    assert response.status_code == 200, response.text

    old = await client.post(
        "/auth/login", json={"email": "change@example.com", "password": DEFAULT_PASSWORD}
    )
    assert old.status_code == 401
    assert error_code(old) == "invalid_credentials"

    fresh = await login_user(client, "change@example.com", NEW_PASSWORD)
    assert fresh["access_token"]


async def test_change_password_stores_new_argon2_hash(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tokens = await create_user_with_tokens(client, "hashed@example.com")

    await _change_password(client, tokens["access_token"])

    user = await db_session.scalar(select(User).where(User.email == "hashed@example.com"))
    assert user is not None
    assert user.password_hash.startswith("$argon2id$")
    # Ні старого, ні нового пароля у відкритому вигляді в хеші бути не може.
    assert NEW_PASSWORD not in user.password_hash
    assert user.password_changed_at is not None


async def test_change_password_returns_working_token_pair(client: AsyncClient) -> None:
    """Сесія, з якої міняли пароль, лишається робочою — новою парою.

    Без цього успішна зміна пароля вибивала б людину на форму входу, хоча вона
    щойно довела, що знає і старий пароль, і новий.
    """
    tokens = await create_user_with_tokens(client, "keepsession@example.com")

    response = await _change_password(client, tokens["access_token"])
    issued = response.json()

    assert issued["token_type"] == "bearer"
    assert issued["access_token"] != tokens["access_token"]
    assert issued["refresh_token"] != tokens["refresh_token"]

    me = await client.get("/me", headers=auth_headers(issued["access_token"]))
    assert me.status_code == 200
    assert me.json()["email"] == "keepsession@example.com"

    # І refresh із цієї пари теж придатний — інакше сесія померла б за 15 хвилин.
    refreshed = await client.post("/auth/refresh", json={"refresh_token": issued["refresh_token"]})
    assert refreshed.status_code == 200


# ───────────────────────── старі токени більше не діють ─────────────────────


async def test_old_access_token_stops_working(client: AsyncClient) -> None:
    """Головне: access-токен іншого пристрою мертвий одразу після зміни."""
    first = await create_user_with_tokens(client, "otherdevice@example.com")
    second = await login_user(client, "otherdevice@example.com")

    changed = await _change_password(client, first["access_token"])
    assert changed.status_code == 200

    stale = await client.get("/me", headers=auth_headers(second["access_token"]))
    assert stale.status_code == 401
    assert error_code(stale) == "unauthorized"


async def test_old_refresh_token_stops_working(client: AsyncClient) -> None:
    """І refresh теж — саме він живе 30 днів і тому небезпечніший."""
    first = await create_user_with_tokens(client, "staleref@example.com")
    second = await login_user(client, "staleref@example.com")

    await _change_password(client, first["access_token"])

    refreshed = await client.post("/auth/refresh", json={"refresh_token": second["refresh_token"]})
    assert refreshed.status_code == 401
    assert error_code(refreshed) == "unauthorized"


async def test_token_used_for_the_change_itself_stops_working(client: AsyncClient) -> None:
    """Токен, яким робили зміну, теж старий — і теж має померти.

    Саме тому маршрут повертає нову пару: інакше клієнт лишився б із мертвим
    токеном у руках і без жодного способу це помітити, окрім наступного 401.
    """
    tokens = await create_user_with_tokens(client, "selftoken@example.com")

    await _change_password(client, tokens["access_token"])

    reused = await client.get("/me", headers=auth_headers(tokens["access_token"]))
    assert reused.status_code == 401


async def test_stale_tokens_die_even_without_redis(
    client: AsyncClient, redis: FakeRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Відсів не залежить від Redis — на відміну від denylist за `jti`.

    Це і є причина, з якої механізм побудований на колонці в БД: denylist
    fail-open (`app/core/token_store.py`), тобто при недоступному Redis
    відкликання мовчки пропускається — рівно тоді, коли воно найпотрібніше.
    """
    first = await create_user_with_tokens(client, "noredis@example.com")
    second = await login_user(client, "noredis@example.com")

    changed = await _change_password(client, first["access_token"])
    assert changed.status_code == 200

    # Redis падає ПІСЛЯ зміни: перевірка старого токена має обійтися без нього.
    async def _boom(*_args: object, **_kwargs: object) -> object:
        raise RedisConnectionError("Redis лежить")

    monkeypatch.setattr(redis, "exists", _boom)

    stale = await client.get("/me", headers=auth_headers(second["access_token"]))
    assert stale.status_code == 401


async def test_tokens_issued_after_the_change_keep_working(client: AsyncClient) -> None:
    """Відсів дивиться на `iat`, а не гасить усе поспіль назавжди."""
    tokens = await create_user_with_tokens(client, "afterwards@example.com")
    await _change_password(client, tokens["access_token"])

    fresh = await login_user(client, "afterwards@example.com", NEW_PASSWORD)

    assert (await client.get("/me", headers=auth_headers(fresh["access_token"]))).status_code == 200


async def test_other_users_tokens_are_untouched(client: AsyncClient) -> None:
    """Зміна пароля одним користувачем не чіпає сесії інших."""
    mine = await create_user_with_tokens(client, "mine@example.com")
    theirs = await create_user_with_tokens(client, "theirs@example.com")

    await _change_password(client, mine["access_token"])

    assert (
        await client.get("/me", headers=auth_headers(theirs["access_token"]))
    ).status_code == 200


# ──────────────────────────────── відмови ────────────────────────────────


async def test_wrong_current_password_is_rejected(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "wrongcurrent@example.com")

    response = await _change_password(client, tokens["access_token"], current="not-my-password")

    assert response.status_code == 401
    assert error_code(response) == "invalid_current_password"


async def test_wrong_current_password_changes_nothing(client: AsyncClient) -> None:
    """Невдала спроба не має ні міняти пароль, ні розлогінювати сесії."""
    tokens = await create_user_with_tokens(client, "nochange@example.com")
    other = await login_user(client, "nochange@example.com")

    await _change_password(client, tokens["access_token"], current="not-my-password")

    # Старий пароль досі робочий…
    assert (await login_user(client, "nochange@example.com"))["access_token"]
    # …а чужа сесія жива.
    assert (await client.get("/me", headers=auth_headers(other["access_token"]))).status_code == 200


@pytest.mark.parametrize(
    ("password", "reason"),
    [
        ("short", "коротший за мінімум"),
        ("", "порожній"),
        ("x" * (settings.password_max_length + 1), "довший за максимум"),
    ],
)
async def test_weak_new_password_is_rejected(
    client: AsyncClient, password: str, reason: str
) -> None:
    """Вимоги до нового пароля — ті самі, що при реєстрації."""
    tokens = await create_user_with_tokens(client, f"weak-{len(password)}@example.com")

    response = await _change_password(client, tokens["access_token"], new=password)

    assert response.status_code == 422, reason
    assert error_code(response) == "validation_error"
    details = response.json()["error"]["details"]
    assert any(detail["field"] == "new_password" for detail in details)


async def test_change_password_requires_authentication(client: AsyncClient) -> None:
    response = await client.post(
        "/me/password",
        json={"current_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD},
    )

    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


async def test_revoked_token_cannot_change_password(client: AsyncClient) -> None:
    """Після logout токеном уже нічого не зробиш — тим паче не змінеш пароль."""
    tokens = await create_user_with_tokens(client, "loggedout@example.com")
    await client.post(
        "/auth/logout",
        json={"refresh_token": tokens["refresh_token"]},
        headers=auth_headers(tokens["access_token"]),
    )

    response = await _change_password(client, tokens["access_token"])

    assert response.status_code == 401


# ───────────────────────────── обмеження частоти ─────────────────────────────


async def test_rate_limit_blocks_password_brute_force(client: AsyncClient) -> None:
    """Перебір старого пароля через цей ендпоінт коштує стільки ж, скільки логін."""
    tokens = await create_user_with_tokens(client, "brute-change@example.com")
    limit = settings.password_change_rate_limit_per_user

    for attempt in range(limit):
        response = await _change_password(client, tokens["access_token"], current="nope")
        assert response.status_code == 401, f"спроба {attempt}: {response.text}"

    blocked = await _change_password(client, tokens["access_token"], current="nope")

    assert blocked.status_code == 429
    assert error_code(blocked) == "too_many_requests"
    assert int(blocked.headers["retry-after"]) >= 1


async def test_rate_limit_counts_successful_attempts_too(client: AsyncClient) -> None:
    """Ліміт рахує спроби, а не помилки: успішна зміна теж витрачає слот.

    Інакше вгадану з першого разу пару «токен + пароль» можна було б крутити
    нескінченно, перемикаючи пароль туди-сюди.
    """
    tokens = await create_user_with_tokens(client, "counted@example.com")
    limit = settings.password_change_rate_limit_per_user

    # Витрачаємо всі слоти, крім останнього, невдалими спробами.
    for _ in range(limit - 1):
        assert (
            await _change_password(client, tokens["access_token"], current="nope")
        ).status_code == 401

    issued = await _change_password(client, tokens["access_token"])
    assert issued.status_code == 200

    # Слот витрачено успішною зміною — наступна спроба (уже новим паролем і
    # свіжим токеном) впирається в ліміт.
    blocked = await _change_password(
        client,
        issued.json()["access_token"],
        current=NEW_PASSWORD,
        new=DEFAULT_PASSWORD,
    )
    assert blocked.status_code == 429
