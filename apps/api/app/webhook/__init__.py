"""Вихідні вебхуки: одна подія — один підписаний POST.

Четвертий канал доставки й **єдиний, куди адресу диктує користувач**. Звідси
дві речі, яких немає в решті каналів:

* весь пакет побудований навколо перевірки адреси (`url.py`) — і за рядком,
  і за DNS перед кожним запитом. Без неї вебхук був би відкритим проксі в нашу
  внутрішню мережу;
* тіло підписується HMAC за секретом каналу (`signing.py`), щоб отримувач міг
  відрізнити нас від будь-кого, хто дізнався його адресу.

Решта — як у сусідів: `messages.py` складає тіло, `transport.py` тримає межу з
чужим сервером, `sender.py` — ретраї й темп, а `app/channels/webhook.py`
перекладає все це в чотири наслідки `app/channels/errors.py`.
"""

from app.webhook.errors import (
    WebhookError,
    WebhookGoneError,
    WebhookNotConfiguredError,
    WebhookRateLimitError,
    WebhookRejectedError,
    WebhookTemporaryError,
    WebhookUrlEmptyError,
    WebhookUrlError,
    WebhookUrlMalformedError,
    WebhookUrlPrivateHostError,
    WebhookUrlSchemeError,
    WebhookUrlUnresolvableError,
)
from app.webhook.messages import (
    CONTENT_TYPE,
    PAYLOAD_VERSION,
    build_listing_webhook,
    build_test_webhook,
)
from app.webhook.sender import WebhookSender
from app.webhook.signing import (
    SIGNATURE_HEADER,
    SIGNATURE_PREFIX,
    TIMESTAMP_HEADER,
    generate_secret,
    sign,
    signed_payload,
    verify,
)
from app.webhook.transport import (
    HttpWebhookTransport,
    WebhookTarget,
    WebhookTransport,
    build_transport,
)
from app.webhook.url import assert_public_host, forbidden_reason, validate_url

__all__ = [
    "CONTENT_TYPE",
    "PAYLOAD_VERSION",
    "SIGNATURE_HEADER",
    "SIGNATURE_PREFIX",
    "TIMESTAMP_HEADER",
    "HttpWebhookTransport",
    "WebhookError",
    "WebhookGoneError",
    "WebhookNotConfiguredError",
    "WebhookRateLimitError",
    "WebhookRejectedError",
    "WebhookSender",
    "WebhookTarget",
    "WebhookTemporaryError",
    "WebhookTransport",
    "WebhookUrlEmptyError",
    "WebhookUrlError",
    "WebhookUrlMalformedError",
    "WebhookUrlPrivateHostError",
    "WebhookUrlSchemeError",
    "WebhookUrlUnresolvableError",
    "assert_public_host",
    "build_listing_webhook",
    "build_test_webhook",
    "build_transport",
    "forbidden_reason",
    "generate_secret",
    "sign",
    "signed_payload",
    "validate_url",
    "verify",
]
