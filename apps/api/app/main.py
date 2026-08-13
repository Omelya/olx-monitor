"""Точка входу FastAPI-застосунку."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import settings
from app.core.db import dispose_engine
from app.core.logging import configure_logging
from app.core.redis import close_redis

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Налаштовує логування на старті й акуратно закриває пули на зупинці."""
    configure_logging()
    logger.info(
        "%s v%s стартує (environment=%s)",
        settings.app_name,
        settings.app_version,
        settings.environment,
    )
    yield
    logger.info("Зупинка: закриваємо з'єднання з БД і Redis")
    await dispose_engine()
    await close_redis()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
    openapi_url="/openapi.json",
)

# Origin-и фронтенду беруться з env (CORS_ORIGINS), а не хардкодяться.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.get("/", tags=["system"], summary="Службова інформація про сервіс")
async def root() -> dict[str, str]:
    """Мінімальний ендпоінт, щоб швидко впевнитись, що сервіс відповідає."""
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment,
        "docs": "/docs",
    }
