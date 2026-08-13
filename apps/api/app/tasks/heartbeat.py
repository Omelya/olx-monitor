"""Демонстраційна періодична задача.

Її єдина мета — довести, що ланцюг beat → Redis → worker живий.
Наступна хвиля задач замінить її реальною бізнес-логікою.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name="app.tasks.heartbeat.heartbeat")
def heartbeat() -> dict[str, str]:
    """Пише рядок у лог воркера; повертає результат у Redis backend."""
    timestamp = datetime.now(UTC).isoformat()
    logger.info("heartbeat: ланцюг beat→worker живий (%s)", timestamp)
    return {"status": "ok", "timestamp": timestamp}
