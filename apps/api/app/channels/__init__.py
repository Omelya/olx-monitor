"""Канали доставки: одна межа, за якою живе транспорт.

Подія («фільтр знайшов оголошення») і доставка («поїхало в Telegram») — різні
речі, і розводить одну по інших `app/services/delivery.py`. Щоб додати канал,
достатньо написати модуль за протоколом `ChannelSender` і покласти його в
реєстр:

```python
registry = ChannelRegistry(
    [
        TelegramChannelSender(TelegramSender(transport)),
        EmailChannelSender(MailSender(smtp)),
        WebPushChannelSender(WebPushSender(push)),
        WebhookChannelSender(WebhookSender(webhook)),
    ]
)
```

Чого в модулі каналу бути не повинно: знання про чергу, про статуси доставки і
про те, що з його помилкою робитимуть далі. Він або доставив, або кинув один із
чотирьох винятків `app/channels/errors.py` — рішення ухвалює черга.
"""

from app.channels.base import ChannelRegistry, ChannelSender, NotificationPayload
from app.channels.email import EmailChannelSender
from app.channels.errors import (
    ChannelError,
    ChannelRejectedError,
    ChannelSendError,
    ChannelThrottledError,
    ChannelUnavailableError,
)
from app.channels.telegram import TelegramChannelSender
from app.channels.webhook import WebhookChannelSender
from app.channels.webpush import WebPushChannelSender

__all__ = [
    "ChannelError",
    "ChannelRegistry",
    "ChannelRejectedError",
    "ChannelSendError",
    "ChannelSender",
    "ChannelThrottledError",
    "ChannelUnavailableError",
    "EmailChannelSender",
    "NotificationPayload",
    "TelegramChannelSender",
    "WebPushChannelSender",
    "WebhookChannelSender",
]
