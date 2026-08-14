"""Межа між нашим кодом і push-сервісом.

Усе, що вміє web-push, зводиться тут до однієї операції — «надішли в цю
підписку» — і до наслідків з `app/webpush/errors.py`. Далі по коду (відправник,
канал, маршрути API) про HTTP до Google/Mozilla/Apple не знає ніхто. Це та сама
межа, що `app/telegram/transport.py` проводить навколо aiogram, а
`app/mail/transport.py` — навколо `smtplib`.

**Адресат — не один сервіс, а скільки завгодно.** `endpoint` підписки вказує на
push-сервіс того браузера, у якому людина підписалася: `fcm.googleapis.com` у
Chrome, `updates.push.services.mozilla.com` у Firefox, `*.push.apple.com` у
Safari. Спільного в них рівно стільки, скільки описано в RFC 8030: POST із
зашифрованим тілом, заголовки `TTL` й `Urgency`, і коди відповіді. Тому жодного
`if service ==` тут немає й бути не повинно.

**Таблиця кодів — головне, заради чого існує цей модуль:**

| Відповідь | Рішення |
| --- | --- |
| 201 (а також 200/202) | доставлено push-сервісу |
| **404, 410** | підписки більше немає → канал деактивується, ретраїв нуль |
| 429 | `Retry-After` секунд і в чергу |
| 400, 413 | сервіс не прийняв саме це повідомлення; канал живий |
| 401, 403 | наш VAPID не влаштував → зупинка проходу, чужі канали не чіпаємо |
| 5xx, мережа, таймаут | повторити з бекофом |

**Клієнт на кожен прохід, а не на застосунок.** Підписки живуть на різних
доменах, тож пул з'єднань однаково не перевикористовується між ними, а
довгоживучий глобальний клієнт у Celery-воркері з прифорковим пулом — це
з'єднання, успадковані через `fork` (див. `app/olx/client.py`, та сама причина).
"""

from __future__ import annotations

import logging
from types import TracebackType
from typing import Final, Protocol, Self

import httpx

from app.core.config import settings
from app.webpush.crypto import encrypt, vapid_authorization
from app.webpush.errors import (
    WebPushAuthError,
    WebPushGoneError,
    WebPushRateLimitError,
    WebPushRejectedError,
    WebPushTemporaryError,
)
from app.webpush.keys import VapidKeys, load_keys

logger = logging.getLogger(__name__)

#: Коди, після яких підписку треба забути назавжди (RFC 8030, §7.3).
_GONE_CODES: Final[frozenset[int]] = frozenset({404, 410})
#: Коди, за якими винен наш VAPID-підпис, а не підписка користувача.
_AUTH_CODES: Final[frozenset[int]] = frozenset({401, 403})


class PushSubscription(Protocol):
    """Те, що браузер віддав у `pushManager.subscribe()`."""

    @property
    def endpoint(self) -> str: ...

    @property
    def p256dh(self) -> str: ...

    @property
    def auth(self) -> str: ...


class WebPushTransport(Protocol):
    """Мінімум, який потрібен для відправки push."""

    async def send(self, subscription: PushSubscription, payload: bytes) -> None: ...


class HttpWebPushTransport:
    """`WebPushTransport` поверх httpx."""

    def __init__(self, keys: VapidKeys, *, timeout: float | None = None) -> None:
        self._keys = keys
        self._timeout = settings.webpush_timeout_seconds if timeout is None else timeout
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> Self:
        self._client = httpx.AsyncClient(timeout=self._timeout)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def send(self, subscription: PushSubscription, payload: bytes) -> None:
        """Надіслати. Будь-яка невдача — виняток із `app/webpush/errors.py`."""
        body = encrypt(payload, p256dh=subscription.p256dh, auth=subscription.auth)
        headers = {
            "Authorization": vapid_authorization(
                subscription.endpoint,
                private_key=self._keys.private_key,
                public_key=self._keys.public_key,
                subject=self._keys.subject,
            ),
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            # Скільки push-сервіс тримає повідомлення, поки пристрій офлайн.
            # Оголошення протухає швидко: краще не доставити, ніж розбудити
            # людину новинкою, яку вже купили.
            "TTL": str(settings.webpush_ttl_seconds),
            "Urgency": "normal",
        }
        try:
            response = await self._post(subscription.endpoint, body, headers)
        except httpx.TimeoutException as exc:
            raise WebPushTemporaryError(f"push-сервіс не відповів вчасно: {exc}") from exc
        except httpx.HTTPError as exc:
            raise WebPushTemporaryError(f"push-сервіс недосяжний: {exc}") from exc

        _translate(response)

    async def _post(self, url: str, body: bytes, headers: dict[str, str]) -> httpx.Response:
        """POST відкритим клієнтом або одноразовим.

        Контекстний менеджер потрібен там, де відправок багато (прохід
        доставки); у маршруті `POST /channels/{id}/test` запит рівно один, і
        змушувати виклик відкривати клієнт заради нього було б зайвим обрядом.
        """
        if self._client is not None:
            return await self._client.post(url, content=body, headers=headers)
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            return await client.post(url, content=body, headers=headers)


def build_transport() -> HttpWebPushTransport:
    """Транспорт зі значень оточення.

    Без VAPID-ключів кидає `WebPushNotConfiguredError` — саме тут, а не на
    першій відправці: краще дізнатися про відсутню конфігурацію до того, як
    почали обхід черги доставки.
    """
    return HttpWebPushTransport(load_keys())


# ───────────────────────────── переклад помилок ─────────────────────────────


def _translate(response: httpx.Response) -> None:
    """Відповідь push-сервісу → наше рішення, що з нею робити."""
    status = response.status_code
    if status < 300:
        return

    detail = _detail(response)
    if status in _GONE_CODES:
        raise WebPushGoneError(f"підписки більше не існує ({status}): {detail}")
    if status in _AUTH_CODES:
        raise WebPushAuthError(
            f"push-сервіс не прийняв VAPID-підпис ({status}): {detail}. "
            "Перевір VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY і VAPID_SUBJECT."
        )
    if status == 429:
        raise WebPushRateLimitError(
            _retry_after(response), f"push-сервіс просить зачекати: {detail}"
        )
    if status in (400, 413):
        raise WebPushRejectedError(f"push-сервіс не прийняв повідомлення ({status}): {detail}")
    if status >= 500:
        raise WebPushTemporaryError(f"push-сервіс відповів {status}: {detail}")
    # Решта 4xx — теж «повторювати нема сенсу», але канал при цьому живий:
    # вимикати людині сповіщення через код, якого ми не передбачили, гірше,
    # ніж одна невдала доставка.
    raise WebPushRejectedError(f"несподівана відповідь push-сервісу ({status}): {detail}")


def _retry_after(response: httpx.Response) -> float:
    """`Retry-After` у секундах. Формат із датою не підтримуємо навмисно.

    Push-сервіси віддають саме число секунд; дата (RFC 7231, §7.1.3) формально
    дозволена, але тягнути парсер HTTP-дат заради неї дорожче, ніж узяти
    дефолт і повторити наступним циклом.
    """
    raw = response.headers.get("Retry-After", "")
    try:
        return max(float(raw), 0.0)
    except ValueError:
        return float(settings.webpush_default_retry_after_seconds)


def _detail(response: httpx.Response) -> str:
    """Короткий текст відповіді для логів і для колонки `error`."""
    text = response.text.strip()
    return text[:200] if text else response.reason_phrase
