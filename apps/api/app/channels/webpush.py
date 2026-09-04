"""Канал доставки «web-push».

Уся push-специфіка сервісу закінчується тут: складання навантаження, темп на
підписку, ретраї й переклад помилок push-сервісу в чотири наслідки з
`app/channels/errors.py`. Далі — у чергу доставки — їде вже нейтральний
`ChannelSender`, і цикл доставки не змінюється жодним рядком.

Переклад дослівно повторює рішення з `app/webpush/errors.py`:

* 5xx і мережа → ретраї в `WebPushSender`, а після них `failed` (канал живий);
* **404/410 → канал деактивується.** Це головне правило каналу і головна його
  відмінність від пошти: там деактивація — прикра подія (адреса не існує), тут —
  **нормальний життєвий цикл**. Підписки протухають самі: людина почистила дані
  сайту, переставила систему, браузер вирішив, що сайт неактивний. Ретраїти таке
  безглуздо ніколи — адреси більше немає;
* 429 → чекати, якщо просять менше за нашу стелю;
* 400/413 → `failed` без деактивації: не прийняли саме це повідомлення;
* 401/403 і відсутні ключі → зупинка проходу, а не вимкнення чужих каналів: це
  наш VAPID, а не проблема користувача.

**У `ChannelError` навмисно їде сирий текст транспорту.** Він осідає в
`notification_deliveries.error` і в логах — і саме там він потрібен: без
«535 5.7.8 Resend: invalid API key» чи коду відповіді push-сервісу розбирати
інцидент нічим. Клієнту цей рядок більше не показується взагалі: поля `error`
немає у відповіді `/notifications` (див. `app/schemas/notification.py`), бо
інакше назва провайдера й подробиці нашої конфігурації їхали б користувачу
через історію сповіщень. Тобто витік закритий на межі відповіді, а не
збідненням діагностики. Так само в `email.py`, `telegram.py` і `webpush.py` —
це один клас проблеми, а не три.

**Стеля навантаження — 4 КБ**, тож у push їде коротке: заголовок, ціна, місто й
посилання (`app/webpush/messages.py`). Опису тут немає навмисно — у системному
сповіщенні він однаково обрізається, а бюджет з'їдає.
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
from app.notifications import build_listing_view
from app.services.channels import channel_subscription
from app.webpush import (
    DESCRIPTION_LIMIT,
    PHOTO_SIZE,
    WebPushAuthError,
    WebPushError,
    WebPushGoneError,
    WebPushNotConfiguredError,
    WebPushRateLimitError,
    WebPushSender,
    build_listing_push,
)


class WebPushChannelSender:
    """`ChannelSender` поверх `WebPushSender`."""

    type: Final = ChannelType.WEBPUSH

    def __init__(self, sender: WebPushSender) -> None:
        self._sender = sender

    @property
    def max_messages_per_run(self) -> int:
        """Стеля на підписку за прохід — як у Telegram; див. докстрінг модуля."""
        return settings.webpush_max_messages_per_subscription_per_run

    @property
    def max_events_per_message(self) -> int:
        """Одне сповіщення на подію — як і було.

        Системне сповіщення веде на одне оголошення й склеюється браузером за
        `tag`; пачка забрала б у кожної події і власний перехід за кліком, і
        стелю навантаження в 4 КБ вона з'їла б утричі швидше.
        """
        return 1

    def destination(self, channel: NotificationChannel) -> str | None:
        """Endpoint підписки. Він же ключ темпу: ліміти рахуються на підписку."""
        subscription = channel_subscription(channel)
        return None if subscription is None else subscription.endpoint

    async def send(
        self, channel: NotificationChannel, batch: Sequence[NotificationPayload]
    ) -> None:
        payload = single_event(batch)
        subscription = channel_subscription(channel)
        if subscription is None:
            # pragma: no cover — доставка звіряє destination() до send()
            raise ChannelSendError("Канал не має підписки на push")

        view = build_listing_view(
            payload.listing,
            source_name=payload.source_name,
            source_kind=payload.source_kind,
            photo_url=payload.photo_url,
            # Опис у push не показуємо взагалі — див. `app/webpush/messages.py`.
            description_limit=DESCRIPTION_LIMIT,
            photo_size=PHOTO_SIZE,
        )
        message = build_listing_push(
            view,
            event_type=payload.type,
            price_drop=payload.price_drop,
            price_shift=payload.price_shift,
            cheap_price=payload.cheap_price,
        )
        try:
            await self._sender.send(subscription, message.payload)
        except WebPushGoneError as exc:
            raise ChannelRejectedError(f"Підписка більше не існує: {exc}") from exc
        except WebPushRateLimitError as exc:
            raise ChannelThrottledError(exc.retry_after, str(exc)) from exc
        except (WebPushAuthError, WebPushNotConfiguredError) as exc:
            raise ChannelUnavailableError(str(exc)) from exc
        except WebPushError as exc:
            raise ChannelSendError(str(exc)) from exc
