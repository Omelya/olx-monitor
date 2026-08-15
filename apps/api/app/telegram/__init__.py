"""Робота з Telegram: складання повідомлень, відправка, сам бот.

Пакет-бібліотека: ані Celery, ані HTTP-шару тут немає. Ним користуються
доставка сповіщень (`app/services/delivery.py`), маршрути каналів
(`app/api/routes/channels.py`) і entrypoint бота (`app/bot.py`).

```python
async with open_transport() as transport:
    sender = TelegramSender(transport)
    await sender.send(chat_id, build_test_message())
```

Межа з aiogram проходить по `transport.py`: далі по коду про нього не знає
ніхто, а статуси Telegram уже перетворені на рішення «повторити / позначити
невдалим / вимкнути канал» (`errors.py`).
"""

from app.telegram.errors import (
    TelegramAuthError,
    TelegramBlockedError,
    TelegramError,
    TelegramNotConfiguredError,
    TelegramPermanentError,
    TelegramRateLimitError,
    TelegramTemporaryError,
)
from app.telegram.identity import build_deep_link, deep_link, resolve_bot_username
from app.telegram.messages import (
    CAPTION_LIMIT,
    MESSAGE_LIMIT,
    TelegramMessage,
    build_listing_message,
    build_test_message,
)
from app.telegram.sender import TelegramSender
from app.telegram.transport import (
    PARSE_MODE,
    AiogramTransport,
    TelegramTransport,
    build_bot,
    open_transport,
)

__all__ = [
    "CAPTION_LIMIT",
    "MESSAGE_LIMIT",
    "PARSE_MODE",
    "AiogramTransport",
    "TelegramAuthError",
    "TelegramBlockedError",
    "TelegramError",
    "TelegramMessage",
    "TelegramNotConfiguredError",
    "TelegramPermanentError",
    "TelegramRateLimitError",
    "TelegramSender",
    "TelegramTemporaryError",
    "TelegramTransport",
    "build_bot",
    "build_deep_link",
    "build_listing_message",
    "build_test_message",
    "deep_link",
    "open_transport",
    "resolve_bot_username",
]
