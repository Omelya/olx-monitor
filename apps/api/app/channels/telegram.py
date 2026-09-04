"""Канал доставки «Telegram» — зразок модуля каналу.

Уся Telegram-специфіка сервісу закінчується тут: складання повідомлення,
темп на чат, ретраї й переклад помилок aiogram у чотири наслідки з
`app/channels/errors.py`. Далі — у чергу доставки — їде вже нейтральний
`ChannelSender`.

Переклад дослівно повторює рішення, ухвалені в `app/telegram/errors.py`, і
навмисно нічого до них не додає: 429 — чекати, 403 — вимкнути канал, недійсний
токен — зупинити прохід, решта — `failed`.

**У `ChannelError` навмисно їде сирий текст транспорту.** Він осідає в
`notification_deliveries.error` і в логах — і саме там він потрібен: без
«535 5.7.8 Resend: invalid API key» чи коду відповіді push-сервісу розбирати
інцидент нічим. Клієнту цей рядок більше не показується взагалі: поля `error`
немає у відповіді `/notifications` (див. `app/schemas/notification.py`), бо
інакше назва провайдера й подробиці нашої конфігурації їхали б користувачу
через історію сповіщень. Тобто витік закритий на межі відповіді, а не
збідненням діагностики. Так само в `email.py`, `telegram.py` і `webpush.py` —
це один клас проблеми, а не три.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from app.channels.base import NotificationPayload, single_event
from app.channels.errors import (
    ChannelRejectedError,
    ChannelSendError,
    ChannelThrottledError,
    ChannelUnavailableError,
)
from app.core.config import settings
from app.models import ChannelType, NotificationChannel
from app.services.channels import telegram_chat_id
from app.telegram import (
    TelegramAuthError,
    TelegramBlockedError,
    TelegramError,
    TelegramRateLimitError,
    TelegramSender,
    build_listing_message,
)


class TelegramChannelSender:
    """`ChannelSender` поверх `TelegramSender`."""

    type: Final = ChannelType.TELEGRAM

    def __init__(self, sender: TelegramSender) -> None:
        self._sender = sender

    @property
    def max_messages_per_run(self) -> int:
        """Стеля на чат за прохід: решта поїде наступним циклом, а не пачкою."""
        return settings.telegram_max_messages_per_chat_per_run

    @property
    def max_events_per_message(self) -> int:
        """Одне повідомлення на подію — як і було.

        Групувати тут нічого: подія приходить карткою з фото й посиланням, і
        зліплені в один текст п'ять карток втратили б і фото, і кнопку. Стрічку
        з п'яти повідомлень Telegram і так показує однією групою, а стеля на
        чат (`max_messages_per_run`) стримує її краще за склеювання.
        """
        return 1

    def destination(self, channel: NotificationChannel) -> str | None:
        chat_id = telegram_chat_id(channel)
        return None if chat_id is None else str(chat_id)

    async def send(
        self, channel: NotificationChannel, batch: Sequence[NotificationPayload]
    ) -> None:
        payload = single_event(batch)
        chat_id = telegram_chat_id(channel)
        if chat_id is None:  # pragma: no cover — доставка звіряє destination() до send()
            raise ChannelSendError("Канал не прив'язаний до чату Telegram")

        message = build_listing_message(
            payload.listing,
            source_name=payload.source_name,
            source_kind=payload.source_kind,
            photo_url=payload.photo_url,
            price_drop=payload.price_drop,
            event_type=payload.type,
            price_shift=payload.price_shift,
            cheap_price=payload.cheap_price,
        )
        try:
            await self._sender.send(chat_id, message)
        except TelegramRateLimitError as exc:
            raise ChannelThrottledError(exc.retry_after, str(exc)) from exc
        except TelegramBlockedError as exc:
            raise ChannelRejectedError(f"Бота заблоковано: {exc}") from exc
        except TelegramAuthError as exc:
            raise ChannelUnavailableError(str(exc)) from exc
        except TelegramError as exc:
            raise ChannelSendError(str(exc)) from exc
