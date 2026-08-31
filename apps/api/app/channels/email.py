"""Канал доставки «пошта».

Уся поштова специфіка сервісу закінчується тут: складання листа, темп на
адресу, ретраї й переклад помилок SMTP у чотири наслідки з
`app/channels/errors.py`. Далі — у чергу доставки — їде вже нейтральний
`ChannelSender`, і цикл доставки не змінюється жодним рядком.

Переклад дослівно повторює рішення з `app/mail/errors.py` і навмисно нічого до
них не додає:

* 4xx і мережа → ретраї в `MailSender`, а після них `failed` (канал живий);
* **5xx і відмова адреси (hard bounce) → канал деактивується.** Це навмисно
  грубе правило: «mailbox does not exist» через годину так само не існує, а
  повторні спроби в неіснуючу скриньку — найшвидший спосіб посадити репутацію
  домену й отримати блокування всієї розсилки, включно з чужими каналами;
* помилка автентифікації й відсутній `SMTP_HOST` → зупинка проходу, а не
  вимкнення чужих каналів: це наша конфігурація, а не проблема користувача.

**У `ChannelError` навмисно їде сирий текст транспорту.** Він осідає в
`notification_deliveries.error` і в логах — і саме там він потрібен: без
«535 5.7.8 Resend: invalid API key» чи коду відповіді push-сервісу розбирати
інцидент нічим. Клієнту цей рядок більше не показується взагалі: поля `error`
немає у відповіді `/notifications` (див. `app/schemas/notification.py`), бо
інакше назва провайдера й подробиці нашої конфігурації їхали б користувачу
через історію сповіщень. Тобто витік закритий на межі відповіді, а не
збідненням діагностики. Так само в `email.py`, `telegram.py` і `webpush.py` —
це один клас проблеми, а не три.

**Групування — свідомо ні (поки що).** Десяток окремих листів за хвилину — це
пряма дорога в спам, і правильна відповідь — збирати кілька подій в один лист.
Але межа доставки (задача 441) передає рівно одну подію в `send()`, і зібрати
пачку можна тільки змінивши модель доставки. Тому тут — жорсткіший темп
(`EMAIL_MIN_INTERVAL_PER_ADDRESS_SECONDS`, `max_messages_per_run` = 3 проти 10
у Telegram), а групування описане як наступний крок у README.
"""

from __future__ import annotations

from typing import Final

from app.channels.base import NotificationPayload
from app.channels.errors import (
    ChannelRejectedError,
    ChannelSendError,
    ChannelUnavailableError,
)
from app.core.config import settings
from app.mail import (
    PHOTO_SIZE,
    MailConfigError,
    MailError,
    MailNotConfiguredError,
    MailRejectedError,
    MailSender,
    build_listing_email,
    unsubscribe_url,
)
from app.models import ChannelType, NotificationChannel
from app.notifications import build_listing_view
from app.services.channels import channel_email, channel_unsubscribe_token


class EmailChannelSender:
    """`ChannelSender` поверх `MailSender`."""

    type: Final = ChannelType.EMAIL

    def __init__(self, sender: MailSender) -> None:
        self._sender = sender

    @property
    def max_messages_per_run(self) -> int:
        """Стеля на адресу за прохід — нижча за телеграмну; див. докстрінг модуля."""
        return settings.email_max_messages_per_address_per_run

    def destination(self, channel: NotificationChannel) -> str | None:
        return channel_email(channel)

    async def send(self, channel: NotificationChannel, payload: NotificationPayload) -> None:
        address = channel_email(channel)
        token = channel_unsubscribe_token(channel)
        if address is None or token is None:
            # pragma: no cover — доставка звіряє destination() до send()
            raise ChannelSendError("Канал не має підтвердженої поштової адреси")

        view = build_listing_view(
            payload.listing,
            source_name=payload.source_name,
            source_kind=payload.source_kind,
            photo_url=payload.photo_url,
            description_limit=settings.email_description_max_chars,
            photo_size=PHOTO_SIZE,
        )
        message = build_listing_email(
            address,
            view,
            unsubscribe_url=unsubscribe_url(token),
            event_type=payload.type,
            price_drop=payload.price_drop,
            price_shift=payload.price_shift,
        )
        try:
            await self._sender.send(message)
        except MailRejectedError as exc:
            raise ChannelRejectedError(f"Адресу відхилено остаточно: {exc}") from exc
        except (MailConfigError, MailNotConfiguredError) as exc:
            raise ChannelUnavailableError(str(exc)) from exc
        except MailError as exc:
            raise ChannelSendError(str(exc)) from exc
