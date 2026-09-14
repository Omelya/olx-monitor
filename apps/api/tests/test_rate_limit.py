"""Обмеження частоти автентифікації: два виміри, ковзне вікно, fail-open.

Тести навмисно ходять через HTTP, а не смикають `RateLimiter` напряму: перевіряти
треба саме те, що бачить клієнт, — код 429, конверт помилки й `Retry-After`.
Виняток — зсув вікна: чекати п'ять хвилин у тесті не можна, тому там у лімітер
підставляється власний годинник.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from fakeredis.aioredis import FakeRedis
from httpx import ASGITransport, AsyncClient, Response
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import rate_limit as rate_limit_rules
from app.core.config import settings
from app.core.db import get_session
from app.core.rate_limit import (
    LOGIN_PER_ACCOUNT,
    LOGIN_PER_IP,
    RateLimiter,
    RateLimitExceededError,
    RateLimitRule,
    get_rate_limiter,
)
from app.core.token_store import TokenDenylist, get_token_denylist
from app.main import app
from tests.conftest import (
    DEFAULT_PASSWORD,
    RULE_SETTING,
    auth_headers,
    create_user_with_tokens,
    error_code,
    register_user,
)

#: Ліміти беремо з конфіга, щоб тести не доводилося правити разом із числами.
ACCOUNT_LIMIT = settings.login_rate_limit_per_account
IP_LIMIT = settings.login_rate_limit_per_ip


async def _login(client: AsyncClient, email: str, password: str = DEFAULT_PASSWORD) -> Response:
    return await client.post("/auth/login", json={"email": email, "password": password})


async def _exhaust_account(client: AsyncClient, email: str) -> None:
    """Вичерпати акаунтний ліміт невдалими спробами (за IP запас ще лишається)."""
    for _ in range(ACCOUNT_LIMIT):
        response = await _login(client, email, "wrong-password")
        assert response.status_code == 401, response.text


def _client_from(ip: str) -> AsyncClient:
    """Клієнт, який «приходить» із конкретної адреси.

    Адреса задається на рівні ASGI-транспорту — іншого способу підмінити
    `request.client` без справжньої мережі немає.
    """
    return AsyncClient(
        transport=ASGITransport(app=app, client=(ip, 12345)), base_url="http://testserver"
    )


# ──────────────────────────── ліміт спрацьовує ────────────────────────────


async def test_login_blocks_after_account_limit(client: AsyncClient) -> None:
    await register_user(client, "brute@example.com")
    await _exhaust_account(client, "brute@example.com")

    response = await _login(client, "brute@example.com", "wrong-password")

    assert response.status_code == 429
    assert error_code(response) == "too_many_requests"


async def test_rate_limited_response_is_a_normal_error_envelope(client: AsyncClient) -> None:
    await register_user(client, "envelope@example.com")
    await _exhaust_account(client, "envelope@example.com")

    response = await _login(client, "envelope@example.com", "wrong-password")

    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details"}
    # RFC 9110: скільки секунд чекати. Без нього клієнт просто спробує одразу ще раз.
    retry_after = int(response.headers["retry-after"])
    assert 1 <= retry_after <= settings.login_rate_limit_window_seconds


async def test_rate_limit_hides_whether_the_account_exists(client: AsyncClient) -> None:
    """429 на відомий і на невідомий email — однакові до останнього байта.

    Інакше ліміт звів би нанівець вирівнювання часу відповіді в
    `AuthService.authenticate` (там навмисно хешується фіктивний пароль):
    досить було б надіслати на адресу зайву пачку спроб і подивитися на текст.
    """
    await register_user(client, "known@example.com")

    await _exhaust_account(client, "known@example.com")
    known = await _login(client, "known@example.com", "wrong-password")

    await _exhaust_account(client, "ghost@example.com")
    unknown = await _login(client, "ghost@example.com", "wrong-password")

    assert known.status_code == unknown.status_code == 429
    assert known.json() == unknown.json()


async def test_correct_password_does_not_bypass_the_limit(client: AsyncClient) -> None:
    """Ліміт стоїть **перед** перевіркою пароля — інакше він не захищав би argon2."""
    await register_user(client, "locked@example.com")
    await _exhaust_account(client, "locked@example.com")

    response = await _login(client, "locked@example.com")

    assert response.status_code == 429


# ──────────────────── виміри не заважають одне одному ────────────────────


async def test_other_accounts_are_unaffected(client: AsyncClient) -> None:
    await register_user(client, "victim@example.com")
    await register_user(client, "bystander@example.com")

    await _exhaust_account(client, "victim@example.com")
    assert (await _login(client, "victim@example.com")).status_code == 429

    assert (await _login(client, "bystander@example.com")).status_code == 200


async def test_other_ip_is_unaffected(
    db_session: AsyncSession, denylist: TokenDenylist, rate_limiter: RateLimiter
) -> None:
    """Ліміт за IP не чіпає сусіда — інакше один бот вимикав би вхід усім."""
    app.dependency_overrides[get_session] = lambda: db_session
    app.dependency_overrides[get_token_denylist] = lambda: denylist
    app.dependency_overrides[get_rate_limiter] = lambda: rate_limiter
    try:
        async with _client_from("198.51.100.1") as attacker, _client_from("198.51.100.2") as guest:
            await register_user(guest, "shared@example.com")

            # Атакуючий упирається саме в ліміт за IP: адреси щоразу різні, тож
            # акаунтний вимір тут ні до чого.
            for index in range(IP_LIMIT):
                assert (
                    await _login(attacker, f"probe{index}@example.com", "no")
                ).status_code == 401
            assert (await _login(attacker, "probe-last@example.com", "no")).status_code == 429

            assert (await _login(guest, "shared@example.com")).status_code == 200
    finally:
        app.dependency_overrides.clear()


# ───────────────────────── скидання й ковзання вікна ─────────────────────────


async def test_successful_login_resets_the_account_counter(client: AsyncClient) -> None:
    await register_user(client, "forgetful@example.com")

    # На одну спробу менше за ліміт — і вхід із правильним паролем.
    for _ in range(ACCOUNT_LIMIT - 1):
        assert (await _login(client, "forgetful@example.com", "typo")).status_code == 401
    assert (await _login(client, "forgetful@example.com")).status_code == 200

    # Серія забута: знову доступна повна норма спроб.
    for _ in range(ACCOUNT_LIMIT - 1):
        assert (await _login(client, "forgetful@example.com", "typo")).status_code == 401
    assert (await _login(client, "forgetful@example.com")).status_code == 200


async def test_successful_login_does_not_reset_the_ip_counter(
    db_session: AsyncSession, denylist: TokenDenylist, rate_limiter: RateLimiter
) -> None:
    """Свій акаунт — не ключ від чужих.

    Якби успішний вхід обнуляв і лічильник IP, атакуючому вистачало б входити
    у власний обліковий запис між пачками спроб — і виміру за IP не існувало б.
    """
    app.dependency_overrides[get_session] = lambda: db_session
    app.dependency_overrides[get_token_denylist] = lambda: denylist
    app.dependency_overrides[get_rate_limiter] = lambda: rate_limiter
    try:
        async with _client_from("198.51.100.3") as attacker:
            await register_user(attacker, "own@example.com")

            for index in range(IP_LIMIT - 1):
                assert (
                    await _login(attacker, f"probe{index}@example.com", "no")
                ).status_code == 401
            # Успішний вхід у свій акаунт — і це остання спроба, яка вміщається.
            assert (await _login(attacker, "own@example.com")).status_code == 200

            assert (await _login(attacker, "probe-x@example.com", "no")).status_code == 429
    finally:
        app.dependency_overrides.clear()


async def test_window_slides(redis: FakeRedis) -> None:
    """Спроби, старші за вікно, перестають рахуватися — вікно їде, а не скидається.

    Годинник тут свій: інакше тест чекав би `LOGIN_RATE_LIMIT_WINDOW_SECONDS`.
    """
    now = 1_000_000.0
    limiter = RateLimiter(redis, clock=lambda: now)
    rule = RateLimitRule("test:slide", limit=3, window_seconds=60)

    await limiter.guard((rule, "someone"))  # t+0
    now += 10
    await limiter.guard((rule, "someone"))  # t+10
    now += 10
    await limiter.guard((rule, "someone"))  # t+20

    now += 1
    with pytest.raises(RateLimitExceededError) as exhausted:
        await limiter.guard((rule, "someone"))
    # Чекати треба рівно до моменту, коли з вікна випаде найстаріша спроба.
    assert exhausted.value.retry_after == 39

    # За 61 секунду від першої спроби вона поза вікном — рівно один слот вільний.
    now = 1_000_061.0
    await limiter.guard((rule, "someone"))
    with pytest.raises(RateLimitExceededError):
        await limiter.guard((rule, "someone"))


async def test_rejected_attempts_do_not_extend_the_window(redis: FakeRedis) -> None:
    """Той, хто довбиться без пауз, не подовжує собі блокування нескінченно.

    Інакше відмовлені спроби осідали б у вікні, і воно ніколи не спорожніло б.
    """
    start = 2_000_000.0
    now = start
    limiter = RateLimiter(redis, clock=lambda: now)
    rule = RateLimitRule("test:no-extend", limit=2, window_seconds=60)

    await limiter.guard((rule, "bot"))
    await limiter.guard((rule, "bot"))

    for _ in range(50):
        now += 1
        with pytest.raises(RateLimitExceededError):
            await limiter.guard((rule, "bot"))

    # Вікно відраховується від зарахованих спроб, а не від останнього стуку.
    now = start + rule.window_seconds + 1
    await limiter.guard((rule, "bot"))


# ───────────────────────────── інші ендпоінти ─────────────────────────────


async def test_register_is_limited_per_ip(client: AsyncClient) -> None:
    for index in range(settings.register_rate_limit_per_ip):
        response = await client.post(
            "/auth/register",
            json={"email": f"signup{index}@example.com", "password": DEFAULT_PASSWORD},
        )
        assert response.status_code == 201, response.text

    response = await client.post(
        "/auth/register", json={"email": "one-too-many@example.com", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 429
    assert error_code(response) == "too_many_requests"
    assert "retry-after" in response.headers


async def test_register_is_limited_per_email(
    db_session: AsyncSession, denylist: TokenDenylist, rate_limiter: RateLimiter
) -> None:
    """409 на зайнятий email — теж спосіб перебирати адреси, і argon2 його не стримує.

    Кожна спроба йде з нової адреси, тож зупиняє її саме вимір за email.
    """
    app.dependency_overrides[get_session] = lambda: db_session
    app.dependency_overrides[get_token_denylist] = lambda: denylist
    app.dependency_overrides[get_rate_limiter] = lambda: rate_limiter
    try:
        async with _client_from("198.51.100.10") as first:
            await register_user(first, "taken@example.com")

        for index in range(settings.register_rate_limit_per_account - 1):
            async with _client_from(f"198.51.100.{20 + index}") as probe:
                response = await probe.post(
                    "/auth/register",
                    json={"email": "taken@example.com", "password": DEFAULT_PASSWORD},
                )
                assert response.status_code == 409, response.text

        async with _client_from("198.51.100.99") as probe:
            response = await probe.post(
                "/auth/register", json={"email": "taken@example.com", "password": DEFAULT_PASSWORD}
            )
        assert response.status_code == 429
    finally:
        app.dependency_overrides.clear()


async def test_telegram_link_token_is_limited(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "linker@example.com")
    headers = auth_headers(tokens["access_token"])

    for _ in range(settings.telegram_link_rate_limit_per_user):
        response = await client.post("/channels/telegram/link-token", headers=headers)
        assert response.status_code == 201, response.text

    response = await client.post("/channels/telegram/link-token", headers=headers)

    assert response.status_code == 429
    assert error_code(response) == "too_many_requests"


# ─────────────────────────────── fail-open ───────────────────────────────


class _DeadRedis(FakeRedis):
    """Redis, який відповідає відмовою на все, чим користується лічильник."""

    def pipeline(self, *args: Any, **kwargs: Any) -> Any:
        raise RedisConnectionError("Redis недоступний")

    async def delete(self, *names: Any) -> int:
        raise RedisConnectionError("Redis недоступний")


@pytest.fixture
async def dead_redis_client(
    db_session: AsyncSession, denylist: TokenDenylist
) -> AsyncIterator[AsyncClient]:
    """Застосунок, у якого лічильники спроб живуть у мертвому Redis."""
    dead = _DeadRedis(decode_responses=True)
    app.dependency_overrides[get_session] = lambda: db_session
    app.dependency_overrides[get_token_denylist] = lambda: denylist
    app.dependency_overrides[get_rate_limiter] = lambda: RateLimiter(dead)
    async with _client_from("203.0.113.99") as http_client:
        yield http_client
    app.dependency_overrides.clear()
    await dead.aclose()


async def test_dead_redis_does_not_break_login(dead_redis_client: AsyncClient) -> None:
    """Fail-open: падіння Redis не має вимикати вхід усім.

    Те саме рішення, що й у denylist токенів (задача 427): обмеження частоти —
    це захист від зловживання, а не механізм автентифікації, і поки Redis
    лежить, перебір усе одно стримує argon2.
    """
    await register_user(dead_redis_client, "failopen@example.com")

    # Спроб більше за будь-який ліміт — і жодного 429.
    for _ in range(IP_LIMIT + ACCOUNT_LIMIT + 5):
        assert (await _login(dead_redis_client, "failopen@example.com", "no")).status_code == 401

    assert (await _login(dead_redis_client, "failopen@example.com")).status_code == 200


# ──────────────────────────────── ключі ────────────────────────────────


def test_email_is_not_stored_in_plaintext_keys() -> None:
    """У Redis не має накопичуватися готовий до вивантаження список адрес."""
    assert "someone@example.com" not in LOGIN_PER_ACCOUNT.key("someone@example.com")
    # А IP навпаки — у відкритому вигляді: з ним працює людина в `redis-cli`.
    assert LOGIN_PER_IP.key("198.51.100.7").endswith("198.51.100.7")


def test_account_key_ignores_case_and_spaces() -> None:
    """Email нормалізує схема запиту, але ключ не має залежати від цього."""
    assert LOGIN_PER_ACCOUNT.key("  Me@Example.COM ") == LOGIN_PER_ACCOUNT.key("me@example.com")


# ───────────────────── стеля лімітів на час тестів ─────────────────────


def test_every_rule_maps_to_a_setting() -> None:
    """Таблиця `RULE_SETTING` у conftest має покривати всі правила.

    Вона потрібна, щоб зняти задерті e2e-стелі (див. `RATE_LIMIT_TEST_CEILING`):
    без неї `test_restore_is_rate_limited` з `ACCOUNT_RESTORE_RATE_LIMIT_*=100000`
    робить сто тисяч запитів і виглядає як зависання. Нове правило, якого в
    таблиці немає, мовчки повернуло б ту саму пастку — тож сторож тут.
    """
    rules = {
        name for name, value in vars(rate_limit_rules).items() if isinstance(value, RateLimitRule)
    }

    assert rules - set(RULE_SETTING) == set(), "правила без поля в conftest.RULE_SETTING"
    assert set(RULE_SETTING) - rules == set(), "у таблиці є неіснуючі правила"


def test_rule_limits_agree_with_settings() -> None:
    """Кожне правило бере `limit` саме з того поля, яке вказано в таблиці."""
    for name, field in RULE_SETTING.items():
        rule = getattr(rate_limit_rules, name)
        assert rule.limit == getattr(settings, field), name
