"""Web Push: підпис VAPID, шифрування навантаження і відправка в push-сервіс.

Пакет-бібліотека: ані Celery, ані HTTP-шару тут немає. Ним користуються
доставка сповіщень (`app/channels/webpush.py`) і маршрути каналів
(`app/api/routes/channels.py`).

```python
async with build_transport() as transport:
    await WebPushSender(transport).send(subscription, build_test_push().payload)
```

Межа з мережею проходить по `transport.py`: далі по коду про HTTP до
Google/Mozilla/Apple не знає ніхто, а коди відповіді вже перетворені на
рішення «повторити / вимкнути канал / зупинити прохід» (`errors.py`).

**Два стандарти, які тут реалізовані:** RFC 8292 (VAPID — доказ, що це саме наш
сервіс) і RFC 8291 + RFC 8188 (`aes128gcm` — шифрування до ключів браузера, тож
push-сервіс бачить лише шифротекст). Реалізовані самі, поверх `cryptography`, —
чому не `pywebpush`, пояснено в `crypto.py`.

**⚠️ Стеля навантаження — 4 КБ** на зашифроване тіло. Тому в push їде коротке:
заголовок, ціна, місто й посилання — а не опис (`messages.py`).
"""

from app.webpush.crypto import (
    MAX_BODY_BYTES,
    MAX_PLAINTEXT_BYTES,
    PUBLIC_KEY_LENGTH,
    b64url_decode,
    b64url_encode,
    encrypt,
    load_public_key,
    vapid_authorization,
)
from app.webpush.errors import (
    WebPushAuthError,
    WebPushConfigError,
    WebPushError,
    WebPushGoneError,
    WebPushNotConfiguredError,
    WebPushPayloadTooLargeError,
    WebPushRateLimitError,
    WebPushRejectedError,
    WebPushTemporaryError,
)
from app.webpush.keys import VapidKeys, generate_keys, load_keys, public_key
from app.webpush.messages import (
    DESCRIPTION_LIMIT,
    PHOTO_SIZE,
    PushMessage,
    build_listing_push,
    build_test_push,
)
from app.webpush.sender import WebPushSender
from app.webpush.transport import (
    HttpWebPushTransport,
    PushSubscription,
    WebPushTransport,
    build_transport,
)

__all__ = [
    "DESCRIPTION_LIMIT",
    "MAX_BODY_BYTES",
    "MAX_PLAINTEXT_BYTES",
    "PHOTO_SIZE",
    "PUBLIC_KEY_LENGTH",
    "HttpWebPushTransport",
    "PushMessage",
    "PushSubscription",
    "VapidKeys",
    "WebPushAuthError",
    "WebPushConfigError",
    "WebPushError",
    "WebPushGoneError",
    "WebPushNotConfiguredError",
    "WebPushPayloadTooLargeError",
    "WebPushRateLimitError",
    "WebPushRejectedError",
    "WebPushSender",
    "WebPushTemporaryError",
    "WebPushTransport",
    "b64url_decode",
    "b64url_encode",
    "build_listing_push",
    "build_test_push",
    "build_transport",
    "encrypt",
    "generate_keys",
    "load_keys",
    "load_public_key",
    "public_key",
    "vapid_authorization",
]
