"""Канал доставки «вебхук».

Уся специфіка вихідних вебхуків закінчується тут: складання тіла, підпис,
перевірка адреси, темп і переклад відповідей чужого сервера в чотири наслідки
з `app/channels/errors.py`. Далі — у чергу доставки — їде вже нейтральний
`ChannelSender`, і цикл доставки не змінюється жодним рядком.

Переклад дослівно повторює рішення з `app/webhook/errors.py`:

* 5xx, 408, мережа → ретраї в `WebhookSender`, а після них `failed` (канал живий);
* **410 → канал деактивується**, і тільки 410. У push деактивує ще й 404, тут —
  ні: найчастіший 404 у вебхуків — це описка в шляху або приймач, якого ще не
  розгорнули, і вимикати за це канал означало б карати за друкарську помилку;
* 429 → чекати, якщо просять менше за нашу стелю;
* решта 4xx і редирект → `failed` без деактивації;
* **адреса, якою не можна користуватися** (`WebhookUrlError`) → `failed`. Не
  деактивація: адреса, що сьогодні резолвиться в приватний діапазон, завтра
  може резолвитись нормально (переїзд, помилка в DNS), а вимкнений канал
  людина полагодить лише тоді, коли помітить.

⚠️ **`ChannelUnavailableError` звідси не летить ніколи — і це головна
відмінність від решти трьох каналів.** Там він означає «зламана НАША
конфігурація» (недійсний токен бота, немає SMTP, не той VAPID) і зупиняє весь
прохід доставки, щоб не деактивувати чужі канали через власну помилку
розгортання. У вебхука своєї конфігурації немає: адресу й секрет приносить
користувач. Тому будь-яка невдача тут стосується рівно одного каналу — і
зупиняти через неї прохід означало б дати будь-кому вимкнути доставку **всім**
іншим, просто вписавши URL, що віддає 403.

**У `ChannelError` навмисно їде сирий текст транспорту** — та сама доктрина,
що в `telegram.py`, `email.py` і `webpush.py`: він осідає в
`notification_deliveries.error` і в логах, а користувачу не показується, бо
поля `error` немає у відповіді `/notifications`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Final

from app.channels.base import NotificationPayload, single_event
from app.channels.errors import (
    ChannelRejectedError,
    ChannelSendError,
    ChannelThrottledError,
)
from app.core.config import settings
from app.models import ChannelType, NotificationChannel
from app.services.channels import channel_webhook
from app.webhook import (
    WebhookError,
    WebhookGoneError,
    WebhookRateLimitError,
    WebhookSender,
    WebhookUrlError,
    build_listing_webhook,
)


class WebhookChannelSender:
    """`ChannelSender` поверх `WebhookSender`."""

    type: Final = ChannelType.WEBHOOK

    def __init__(self, sender: WebhookSender) -> None:
        self._sender = sender

    @property
    def max_messages_per_run(self) -> int:
        """Стеля на адресу за прохід — найвища з чотирьох каналів.

        На тому кінці не людина, а код: причини берегти його увагу немає, а
        від справжнього перевантаження він захищається сам (429). Див.
        `app/webhook/sender.py`.
        """
        return settings.webhook_max_messages_per_url_per_run

    def destination(self, channel: NotificationChannel) -> str | None:
        """Адреса вебхука. Вона ж ключ темпу: ліміти рахуються на адресу.

        Канал без адреси **або без секрету** — не налаштований: підписати
        тіло нічим, а слати непідписане означає мовчки зламати єдиний спосіб
        отримувача переконатися, що запит наш.
        """
        target = channel_webhook(channel)
        return None if target is None else target.url

    @property
    def max_events_per_message(self) -> int:
        """⚠️ Один POST на подію — і тут це не смак, а контракт із приймачем.

        Ідемпотентність вебхука тримається на `event_id` у тілі: за таймаутом
        ми повторюємо запит, який міг уже дійти, і відсіяти дубль здатен лише
        отримувач — за цим числом (`app/webhook/messages.py`). Пачка означала б
        або кілька `event_id` в одному тілі, або жодного, тобто зламаний
        єдиний спосіб чужого коду не обробити подію двічі. Групування пошти в
        цей канал не приходить саме тому.
        """
        return 1

    async def send(
        self, channel: NotificationChannel, batch: Sequence[NotificationPayload]
    ) -> None:
        payload = single_event(batch)
        target = channel_webhook(channel)
        if target is None:
            # pragma: no cover — доставка звіряє destination() до send()
            raise ChannelSendError("Канал не має адреси вебхука")

        body = build_listing_webhook(
            payload.listing,
            event_id=payload.event_id,
            event_type=payload.type,
            source_name=payload.source_name,
            source_kind=payload.source_kind,
            photo_url=payload.photo_url,
            price_drop=payload.price_drop,
            price_shift=payload.price_shift,
            cheap_price=payload.cheap_price,
        )
        # Мітка часу береться один раз на подію, а не на спробу: ретраї
        # надсилають рівно те саме, і підпис має лишатися тим самим.
        timestamp = int(datetime.now(UTC).timestamp())
        try:
            await self._sender.send(target, body, timestamp=timestamp)
        except WebhookGoneError as exc:
            raise ChannelRejectedError(f"Приймач вебхука більше не існує: {exc}") from exc
        except WebhookRateLimitError as exc:
            raise ChannelThrottledError(exc.retry_after, str(exc)) from exc
        except WebhookUrlError as exc:
            raise ChannelSendError(f"Адреса вебхука недоступна для відправки: {exc}") from exc
        except WebhookError as exc:
            raise ChannelSendError(str(exc)) from exc
