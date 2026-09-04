"""Async SQLAlchemy engine і фабрика сесій."""

from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings

#: Параметри, які має бачити **кожне** з'єднання, ким би воно не було відкрите.
#: Виділені в константу навмисно: у базу ходить не лише цей движок — свої
#: з'єднання піднімають міграції (`alembic/env.py`) і тести (`tests/conftest.py`),
#: і всі три мусять домовитися про одне й те саме.
#:
#: 🔴 `timezone=UTC` — не косметика. Без нього пояс сесії приходить із сервера
#: (`postgresql.conf`, `ALTER DATABASE ... SET TimeZone`, змінна `PGTZ`), і будь-який
#: вираз, що зводить `timestamptz` до доби, мовчки міняє відповідь разом із ним.
#: Сьогодні це не видно тільки тому, що офіційний образ `postgres` дефолтиться в
#: UTC і два пояси випадково збігаються; на керованій БД чи іншому образі — ні.
#:
#: ⚠️ Це **другий рубіж, а не єдиний**. Місця, де доба справді рахується, пояс
#: закріплюють самі, у виразі (`app/services/price_aggregates.py:day_expression`,
#: `app/services/telemetry.py:poll_trend`), бо вираз істинний і в `psql`, і в
#: чужому скрипті, який про цю константу не знає. Тут — розумний дефолт для
#: всього іншого.
CONNECT_ARGS: dict[str, dict[str, str]] = {"server_settings": {"timezone": "UTC"}}

engine: AsyncEngine = create_async_engine(
    settings.database_url,
    echo=settings.db_echo,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_pre_ping=True,
    connect_args=CONNECT_ARGS,
)

session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI-залежність: сесія на один запит."""
    async with session_factory() as session:
        yield session


async def check_database(session: AsyncSession | None = None) -> None:
    """Пінг БД. Кидає виняток, якщо з'єднання недоступне."""
    if session is not None:
        await session.execute(text("SELECT 1"))
        return
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def dispose_engine() -> None:
    """Закрити пул з'єднань (викликається на shutdown)."""
    await engine.dispose()
