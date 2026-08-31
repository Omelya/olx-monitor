"""Celery-задача доставки сповіщень.

Логіка живе в `app/services/delivery.py`; тут — композиційний корінь (які саме
канали цей процес уміє доставляти) і координація, якої в сервісі бути не
повинно:

* **лок на всю доставку** (Redis, TTL). Черга спільна, і два одночасні проходи
  боролися б за ті самі рядки. Рядки й так беруться `FOR UPDATE SKIP LOCKED`,
  але лок дешевший за гонку двох воркерів у чужому API;
* **ненастроєний канал** — не помилка й не привід падати в циклі: без токена
  бота реєстр збирається без Telegram, без `SMTP_HOST` — без пошти, без
  VAPID-ключів — без push, а якщо немає жодного каналу, задача пише
  попередження й тихо виходить.

⚠️ **Вебхук у цьому списку — виняток: налаштовувати в ньому нічого.** Адресу
й секрет приносить сам користувач, тож серверних креденшелів, за відсутністю
яких канал можна було б не збирати, просто не існує. Тому умова для нього —
не «чи є ключі», а `WEBHOOK_ENABLED`, тобто рішення адміністратора: чи взагалі
дозволено цьому стенду ходити на адреси, які задають ззовні
(`app/core/config.py`).

Саме **реєстр**, а не `if` у циклі доставки: канал, модуля до якого в цьому
процесі немає, не вважається активним (`ChannelRegistry.types`), тож подія не
висітиме в черзі, чекаючи на транспорт, якого не існує.

Задача свідомо **одна на всю чергу**, а не по задачі на сповіщення (як у
опитуванні фільтрів): темп відправки тримається на рівні адресата, і рознести
його між незалежними задачами неможливо — вони не знають одна про одну.
"""

from __future__ import annotations

import logging
from contextlib import AsyncExitStack
from typing import Any, Final

from celery import shared_task

from app.channels import (
    ChannelRegistry,
    ChannelSender,
    EmailChannelSender,
    TelegramChannelSender,
    WebhookChannelSender,
    WebPushChannelSender,
)
from app.core.config import settings
from app.core.db import session_factory
from app.core.locks import RedisLock
from app.core.loop import run_async
from app.core.redis import redis_client
from app.mail import MailSender
from app.mail import build_transport as build_mail_transport
from app.services.delivery import DeliveryReport, NotificationDispatcher
from app.telegram import TelegramSender, open_transport
from app.webhook import WebhookSender
from app.webhook import build_transport as build_webhook_transport
from app.webpush import WebPushSender
from app.webpush import build_transport as build_webpush_transport

logger = logging.getLogger(__name__)

#: Один ключ на всю чергу — доставка не ділиться на незалежні шматки.
DELIVERY_LOCK_KEY: Final = "olx:lock:delivery"

#: Щоб попередження про ненастроєні канали не летіло в лог кожні 15 секунд.
_no_channels_warning_shown = False


@shared_task(name="app.tasks.delivery.deliver_pending_notifications", ignore_result=True)
def deliver_pending_notifications() -> dict[str, Any]:
    """Розіслати сповіщення зі статусом `pending`."""
    return run_async(_deliver()).as_dict()


async def _deliver() -> DeliveryReport:
    if (
        settings.telegram_token is None
        and not settings.smtp_configured
        and not settings.webpush_configured
        and not settings.webhook_configured
    ):
        _warn_about_missing_channels()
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
        async with AsyncExitStack() as stack:
            # Реєстр каналів збирається саме тут: сервіс доставки не має знати,
            # які транспорти існують, а увімкнути новий — це додати рядок у цей
            # список (`app/channels/`).
            senders: list[ChannelSender] = []
            if settings.telegram_token is not None:
                transport = await stack.enter_async_context(open_transport())
                senders.append(TelegramChannelSender(TelegramSender(transport)))
            if settings.smtp_configured:
                senders.append(EmailChannelSender(MailSender(build_mail_transport())))
            if settings.webpush_configured:
                push = await stack.enter_async_context(build_webpush_transport())
                senders.append(WebPushChannelSender(WebPushSender(push)))
            if settings.webhook_configured:
                hook = await stack.enter_async_context(build_webhook_transport())
                senders.append(WebhookChannelSender(WebhookSender(hook)))

            session = await stack.enter_async_context(session_factory())
            dispatcher = NotificationDispatcher(session, ChannelRegistry(senders))
            return await dispatcher.run(limit=settings.notification_delivery_batch_size)
    finally:
        await lock.release()


def _warn_about_missing_channels() -> None:
    """Перший раз — гучно, далі — у debug: інакше лог перетворився б на стрічку."""
    global _no_channels_warning_shown
    if _no_channels_warning_shown:
        logger.debug("Жодного каналу доставки не налаштовано — доставка пропущена")
        return
    _no_channels_warning_shown = True
    logger.warning(
        "Не налаштовано жодного каналу доставки: сповіщення накопичуються зі "
        "статусом pending і не надсилаються. Додай у .env TELEGRAM_BOT_TOKEN "
        "(токен від @BotFather), SMTP_HOST (локально — mailpit), "
        "VAPID_PUBLIC_KEY/VAPID_PRIVATE_KEY (make vapid-keys) — або поверни "
        "WEBHOOK_ENABLED=true, якщо вебхуки вимкнули навмисно."
    )
