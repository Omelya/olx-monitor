"""Celery-задача доставки сповіщень.

Логіка живе в `app/services/delivery.py`; тут — композиційний корінь (які саме
канали цей процес уміє доставляти) і координація, якої в сервісі бути не
повинно:

* **лок на всю доставку** (Redis, TTL). Черга спільна, і два одночасні проходи
  боролися б за ті самі рядки. Рядки й так беруться `FOR UPDATE SKIP LOCKED`,
  але лок дешевший за гонку двох воркерів у чужому API;
* **відсутність токена** — не помилка й не привід падати в циклі: задача пише
  попередження й тихо виходить, а решта стека працює як завжди.

Задача свідомо **одна на всю чергу**, а не по задачі на сповіщення (як у
опитуванні фільтрів): темп відправки тримається на рівні чату, і рознести його
між незалежними задачами неможливо — вони не знають одна про одну.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from celery import shared_task

from app.channels import ChannelRegistry, TelegramChannelSender
from app.core.config import settings
from app.core.db import session_factory
from app.core.locks import RedisLock
from app.core.loop import run_async
from app.core.redis import redis_client
from app.services.delivery import DeliveryReport, NotificationDispatcher
from app.telegram import TelegramSender, open_transport

logger = logging.getLogger(__name__)

#: Один ключ на всю чергу — доставка не ділиться на незалежні шматки.
DELIVERY_LOCK_KEY: Final = "olx:lock:delivery"

#: Щоб попередження про відсутній токен не летіло в лог кожні 15 секунд.
_token_warning_shown = False


@shared_task(name="app.tasks.delivery.deliver_pending_notifications", ignore_result=True)
def deliver_pending_notifications() -> dict[str, Any]:
    """Розіслати сповіщення зі статусом `pending`."""
    return run_async(_deliver()).as_dict()


async def _deliver() -> DeliveryReport:
    if settings.telegram_token is None:
        _warn_about_missing_token()
        return DeliveryReport()

    lock = RedisLock(
        redis_client,
        DELIVERY_LOCK_KEY,
        ttl_seconds=settings.notification_delivery_lock_ttl_seconds,
    )
    if not await lock.acquire():
        logger.debug("Доставка вже виконується — виходжу")
        return DeliveryReport()

    try:
        async with open_transport() as transport, session_factory() as session:
            # Реєстр каналів збирається саме тут: сервіс доставки не має знати,
            # які транспорти існують, а увімкнути новий — це додати рядок у цей
            # список (`app/channels/`).
            registry = ChannelRegistry([TelegramChannelSender(TelegramSender(transport))])
            dispatcher = NotificationDispatcher(session, registry)
            return await dispatcher.run(limit=settings.notification_delivery_batch_size)
    finally:
        await lock.release()


def _warn_about_missing_token() -> None:
    """Перший раз — гучно, далі — у debug: інакше лог перетворився б на стрічку."""
    global _token_warning_shown
    if _token_warning_shown:
        logger.debug("TELEGRAM_BOT_TOKEN не заданий — доставка пропущена")
        return
    _token_warning_shown = True
    logger.warning(
        "TELEGRAM_BOT_TOKEN не заданий: сповіщення накопичуються зі статусом "
        "pending і не надсилаються. Отримай токен у @BotFather і додай його в .env."
    )
