"""Celery-задача сторожа: хтось має дивитися на частку успішних, коли ніхто не дивиться.

Одна задача в розкладі beat, кожні `POLL_HEALTH_CHECK_INTERVAL_SECONDS`. Уся
логіка — у `app/services/poll_health.py`; тут лише те, чого в сервісі бути не
повинно: сесія до БД, клієнт Redis і межа, за яку помилка сторожа не виходить.

**Чому окрема задача, а не хвіст `purge_old_poll_runs`.** Прибирання ходить раз
на добу — сторож із такою частотою побачив би падіння в середньому через
дванадцять годин, тобто набагато пізніше за першу скаргу. І навпаки: сторож не
має права нічого видаляти.

**Чому збій сторожа не тихий.** На відміну від запису телеметрії
(`app/services/poll_runs.py`, який свідомо ковтає збої, щоб не завалити
опитування), тут ковтати нема чого: задача нічого не тримає й нікого не
блокує. Виняток летить у Celery, той пише його ERROR-ом, наступний тік пробує
знову. Мовчазний сторож — гірше за відсутнього.
"""

from __future__ import annotations

import logging
from typing import Any

from celery import shared_task

from app.core.db import session_factory
from app.core.loop import run_async
from app.core.redis import redis_client
from app.services.poll_health import PollHealth, PollHealthStore, evaluate_poll_health

logger = logging.getLogger(__name__)


@shared_task(name="app.tasks.telemetry.check_poll_success_rate", ignore_result=True)
def check_poll_success_rate() -> dict[str, Any]:
    """Порахувати частку успішних походів за свіже вікно й оновити стан сторожа."""
    health = run_async(_check())
    return {
        "state": str(health.state),
        "verdict": str(health.verdict),
        "success_rate": health.success_rate,
        "total": health.total,
    }


async def _check() -> PollHealth:
    async with session_factory() as session:
        return await evaluate_poll_health(session, PollHealthStore(redis_client))
