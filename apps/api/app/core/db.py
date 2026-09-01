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

engine: AsyncEngine = create_async_engine(
    settings.database_url,
    echo=settings.db_echo,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_pre_ping=True,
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
