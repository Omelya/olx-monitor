"""Інстанс Celery — entrypoint для worker і beat.

Запускається як:
    celery -A app.worker.celery_app worker --loglevel=info
    celery -A app.worker.celery_app beat   --loglevel=info

Обидва процеси живуть у цьому ж пакеті `apps/api` — окремого застосунку
для черг немає навмисно.
"""

from __future__ import annotations

from typing import Any

from celery import Celery
from celery.signals import setup_logging

from app.core.config import settings
from app.core.logging import configure_logging

celery_app = Celery(
    "olx_monitor",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.tasks.heartbeat"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    result_expires=3600,
    # Redis може підніматися трохи повільніше за воркер — не падаємо на старті.
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "heartbeat-every-5-minutes": {
            "task": "app.tasks.heartbeat.heartbeat",
            "schedule": float(settings.celery_heartbeat_interval_seconds),
        },
    },
)


@setup_logging.connect
def _configure_celery_logging(**_kwargs: Any) -> None:
    """Єдиний формат логів для API, worker і beat."""
    configure_logging()
