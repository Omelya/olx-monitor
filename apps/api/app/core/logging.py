"""Єдина точка налаштування логування для API, worker і beat."""

from __future__ import annotations

import logging
from logging.config import dictConfig

from app.core.config import settings

LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s | %(message)s"


def configure_logging(level: str | None = None) -> None:
    """Налаштувати stdout-логування у єдиному форматі."""
    resolved = (level or settings.log_level).upper()
    dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "default": {"format": LOG_FORMAT, "datefmt": "%Y-%m-%dT%H:%M:%S%z"},
            },
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "stream": "ext://sys.stdout",
                    "formatter": "default",
                },
            },
            "root": {"handlers": ["console"], "level": resolved},
            "loggers": {
                "uvicorn": {"handlers": ["console"], "level": resolved, "propagate": False},
                "uvicorn.access": {"handlers": ["console"], "level": resolved, "propagate": False},
                "uvicorn.error": {"handlers": ["console"], "level": resolved, "propagate": False},
                "sqlalchemy.engine": {"level": "INFO" if settings.db_echo else "WARNING"},
            },
        }
    )
    logging.captureWarnings(True)
