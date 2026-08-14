"""Спільна обв'язка тестів: справжня БД, справжній застосунок, фальшивий Redis.

Три рішення, які варто пояснити.

**БД справжня, окрема, піднята міграцією.** SQLite тут не годиться: схема
тримається на JSONB, нативних enum і `GENERATED AS IDENTITY`. Тестова база —
окрема (`..._test`), і схему в ній розгортає та сама Alembic-міграція, що й на
проді, — тож розходження моделей з міграцією ловиться тестами, а не на деплої.

**Ізоляція тестів — відкатом транзакції, а не `TRUNCATE`.** Кожен тест працює
всередині транзакції, яка в кінці відкочується. Сервіси всередині роблять
`commit()`, тому сесія прив'язана до з'єднання в режимі
`join_transaction_mode="create_savepoint"`: їхній `commit()` фіксує SAVEPOINT,
а зовнішня транзакція лишається відкритою й відкочується цілком.

**Redis фальшивий.** У Redis із HTTP-шару ходять denylist токенів і лічильники
обмеження частоти; `fakeredis` дає ту саму семантику (включно з TTL і sorted
sets) без зовнішнього сервісу. Інстанс свій на кожен тест — інакше вичерпаний
у одному тесті ліміт входу ламав би наступні.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from alembic import command
from alembic.config import Config
from fakeredis.aioredis import FakeRedis
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from app.core.config import settings
from app.core.db import get_session
from app.core.rate_limit import RateLimiter, get_rate_limiter
from app.core.token_store import TokenDenylist, get_token_denylist
from app.main import app

API_ROOT = Path(__file__).resolve().parent.parent

#: Адреса, з якої «приходять» запити тестового клієнта. Задана явно, бо від неї
#: залежить вимір обмеження частоти за IP: тест про різні адреси піднімає свій
#: клієнт з іншим значенням.
DEFAULT_CLIENT_IP = "203.0.113.10"

#: Окрема база під тести. Перевизначається через TEST_DATABASE_URL — саме так
#: її задає `make test` і CI. Дефолт — `<основна база>_test` на тому ж сервері.
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL") or f"{settings.database_url}_test"


def _maintenance_url(database_url: str) -> tuple[str, str]:
    """Розкласти DSN на «URL службової бази `postgres`» і «ім'я нашої бази».

    Створити базу, підключившись до неї ж, неможливо — потрібна будь-яка інша.
    """
    parts = urlsplit(database_url)
    database = parts.path.lstrip("/")
    return urlunsplit(parts._replace(path="/postgres")), database


async def _ensure_database_exists() -> None:
    maintenance_url, database = _maintenance_url(TEST_DATABASE_URL)
    engine = create_async_engine(maintenance_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            exists = await connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": database}
            )
            if not exists:
                # Ім'я бази підставляємо в DDL текстом — параметри тут
                # неможливі; значення береться з нашого ж конфіга, не з вводу.
                await connection.execute(text(f'CREATE DATABASE "{database}"'))
    finally:
        await engine.dispose()


def _upgrade_to_head(connection: Connection) -> None:
    config = Config(str(API_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(API_ROOT / "alembic"))
    # Готове з'єднання замість власного engine — див. `alembic/env.py`.
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
async def db_engine() -> AsyncIterator[AsyncEngine]:
    """Engine до тестової бази зі схемою, розгорнутою міграціями."""
    await _ensure_database_exists()
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=None)
    async with engine.begin() as connection:
        await connection.run_sync(_upgrade_to_head)
    yield engine
    await engine.dispose()


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Сесія в транзакції, яку в кінці тесту відкочують."""
    async with db_engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            bind=connection,
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
            autoflush=False,
        )
        try:
            yield session
        finally:
            await session.close()
            if transaction.is_active:
                await transaction.rollback()


@pytest.fixture
async def redis() -> AsyncIterator[FakeRedis]:
    """Свій Redis на кожен тест: ні denylist, ні лічильники спроб не «протікають»."""
    client = FakeRedis(decode_responses=True)
    yield client
    await client.aclose()


@pytest.fixture
def denylist(redis: FakeRedis) -> TokenDenylist:
    return TokenDenylist(redis)


@pytest.fixture
def rate_limiter(redis: FakeRedis) -> RateLimiter:
    return RateLimiter(redis)


@pytest.fixture
async def client(
    db_session: AsyncSession, denylist: TokenDenylist, rate_limiter: RateLimiter
) -> AsyncIterator[AsyncClient]:
    """HTTP-клієнт до справжнього застосунку, без мережі (ASGI напряму)."""
    app.dependency_overrides[get_session] = lambda: db_session
    app.dependency_overrides[get_token_denylist] = lambda: denylist
    app.dependency_overrides[get_rate_limiter] = lambda: rate_limiter
    async with AsyncClient(
        transport=ASGITransport(app=app, client=(DEFAULT_CLIENT_IP, 12345)),
        base_url="http://testserver",
    ) as http_client:
        yield http_client
    app.dependency_overrides.clear()


# ─────────────────────────────── хелпери ───────────────────────────────

DEFAULT_PASSWORD = "correct-horse-battery"


def auth_headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


async def register_user(
    client: AsyncClient, email: str, password: str = DEFAULT_PASSWORD
) -> dict[str, object]:
    response = await client.post("/auth/register", json={"email": email, "password": password})
    assert response.status_code == 201, response.text
    return dict(response.json())


async def login_user(
    client: AsyncClient, email: str, password: str = DEFAULT_PASSWORD
) -> dict[str, str]:
    response = await client.post("/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return dict(response.json())


async def create_user_with_tokens(
    client: AsyncClient, email: str, password: str = DEFAULT_PASSWORD
) -> dict[str, str]:
    """Зареєструвати й одразу залогінити — типовий пролог більшості тестів."""
    await register_user(client, email, password)
    return await login_user(client, email, password)


def error_code(response: object) -> str:
    """Дістати `error.code` з конверта помилки (єдиний формат для всього API)."""
    body = response.json()  # type: ignore[attr-defined]
    assert "error" in body, f"відповідь не в форматі помилки API: {body}"
    return str(body["error"]["code"])


VALID_PARAMS: dict[str, object] = {
    "query": "iphone 15",
    "category_id": 85,
    "city_id": 268,
    "price_from": 5000,
    "price_to": 20000,
    "currency": "UAH",
}


def filter_payload(name: str = "iPhone 15 у Києві", **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "name": name,
        "params": dict(VALID_PARAMS),
        "check_interval_seconds": 300,
    }
    payload.update(overrides)
    return payload
