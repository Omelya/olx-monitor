"""Налаштування застосунку.

Усе читається з environment. У коді й у комітах немає жодного секрету —
дефолти тут придатні лише для локального `docker compose up`.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Any, Literal
from urllib.parse import quote

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Environment = Literal["local", "dev", "staging", "prod"]


class Settings(BaseSettings):
    """Конфіг, зібраний з env-змінних (див. `.env.example` у корені репо)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Застосунок ───────────────────────────────────────────────────
    app_name: str = "OLX Monitor API"
    app_version: str = "0.1.0"
    environment: Environment = "local"
    log_level: str = "INFO"

    #: Origin-и фронтенду, яким дозволено ходити в API. Приймає як
    #: "http://a,http://b", так і JSON-масив.
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )

    # ── PostgreSQL ───────────────────────────────────────────────────
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_user: str = "olx"
    postgres_password: str = "olx"
    postgres_db: str = "olx_monitor"

    db_echo: bool = False
    db_pool_size: int = 5
    db_max_overflow: int = 10

    # ── Redis ────────────────────────────────────────────────────────
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: str | None = None

    # ── Celery ───────────────────────────────────────────────────────
    #: Періодичність демо-задачі `heartbeat`. 300 с = 5 хв.
    celery_heartbeat_interval_seconds: int = 300

    # ── Health ───────────────────────────────────────────────────────
    #: Скільки чекати на відповідь від БД/Redis у `GET /health`.
    health_check_timeout_seconds: float = 5.0

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: Any) -> Any:
        if isinstance(value, str):
            raw = value.strip()
            if raw.startswith("["):  # JSON-масив
                import json

                return json.loads(raw)
            return [origin.strip() for origin in raw.split(",") if origin.strip()]
        return value

    @property
    def database_url(self) -> str:
        """DSN для async SQLAlchemy (asyncpg)."""
        user = quote(self.postgres_user, safe="")
        password = quote(self.postgres_password, safe="")
        return (
            f"postgresql+asyncpg://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def redis_url(self) -> str:
        credentials = f":{quote(self.redis_password, safe='')}@" if self.redis_password else ""
        return f"redis://{credentials}{self.redis_host}:{self.redis_port}/{self.redis_db}"

    @property
    def celery_broker_url(self) -> str:
        return self.redis_url

    @property
    def celery_result_backend(self) -> str:
        return self.redis_url

    @property
    def is_production(self) -> bool:
        return self.environment == "prod"


@lru_cache
def get_settings() -> Settings:
    """Кешований синглтон налаштувань (зручно як FastAPI-залежність)."""
    return Settings()


settings = get_settings()
