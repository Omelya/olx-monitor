"""VAPID-ключі: пара, якою сервіс підписується перед push-сервісом.

VAPID (RFC 8292) — це відповідь на питання «хто взагалі має право слати в цю
підписку». Ключ у нас **один на застосунок**, а не на користувача: публічну
половину браузер запам'ятовує в момент підписки (`applicationServerKey`), і
push-сервіс потім приймає лише запити, підписані відповідною приватною.

⚠️ **Змінити пару після запуску = зламати всі наявні підписки.** Браузер
прив'язує `applicationServerKey` до підписки назавжди; із новим ключем
push-сервіс віддасть 403 на кожну стару, і людям доведеться підписатися
заново. Тому ключі живуть в оточенні (`.env`), а не генеруються на старті —
інакше кожен рестарт мовчки обнуляв би канал.

Формати навмисно ті самі, що в решти екосистеми web-push (`web-push` для
Node, `py-vapid`), щоб пару можна було згенерувати чим завгодно:

* публічний — **незжатий** ECDH-пойнт P-256, 65 байтів (`0x04 || X || Y`),
  base64url без «=»; саме це очікує `pushManager.subscribe()`;
* приватний — сам скаляр, 32 байти, base64url без «=».

Згенерувати: `make vapid-keys` (`scripts/generate_vapid_keys.py`).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from cryptography.hazmat.primitives.asymmetric import ec

from app.core.config import settings
from app.webpush.crypto import (
    PUBLIC_KEY_LENGTH,
    b64url_decode,
    b64url_encode,
    load_private_key,
    public_key_bytes,
)
from app.webpush.errors import WebPushConfigError, WebPushNotConfiguredError


@dataclass(frozen=True, slots=True)
class VapidKeys:
    """Пара ключів застосунку, готова до підпису й до віддачі клієнту."""

    private_key: ec.EllipticCurvePrivateKey
    #: Публічна половина в тому вигляді, в якому її бачить браузер.
    public_key: str
    #: `sub` у JWT: хто ми, щоб push-сервіс мав кому написати про проблеми.
    subject: str


def generate_keys() -> tuple[str, str]:
    """Нова пара `(public, private)` у base64url — для `make vapid-keys`."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    private_bytes = private_key.private_numbers().private_value.to_bytes(32, "big")
    return b64url_encode(public_key_bytes(private_key.public_key())), b64url_encode(private_bytes)


def load_keys() -> VapidKeys:
    """Ключі з оточення.

    Без них — `WebPushNotConfiguredError`, тобто штатний стан «канал вимкнено»,
    а не поломка. Зіпсовані (не base64url, не 32 байти, не той тип) — це вже
    `WebPushConfigError`: мовчки працювати з половиною конфігурації гірше, ніж
    впасти зі зрозумілим текстом.
    """
    private_raw = settings.vapid_private_key_value
    public_raw = (settings.vapid_public_key or "").strip()
    if not private_raw or not public_raw:
        raise WebPushNotConfiguredError

    private_key = load_private_key(private_raw)
    expected = b64url_encode(public_key_bytes(private_key.public_key()))
    if _normalize(public_raw) != expected:
        raise WebPushConfigError(
            "VAPID_PUBLIC_KEY не відповідає VAPID_PRIVATE_KEY. Половина пари від "
            "іншого ключа — це 403 від push-сервісу на кожну відправку. "
            "Згенеруй пару заново: make vapid-keys"
        )
    return VapidKeys(private_key=private_key, public_key=expected, subject=_subject())


@lru_cache(maxsize=1)
def public_key() -> str:
    """Публічний ключ для браузера. Кешується: він не змінюється за життя процесу."""
    return load_keys().public_key


def _normalize(value: str) -> str:
    """Публічний ключ у канонічному вигляді (без «=», у base64url).

    Частина інструментів віддає його з padding-ом або в звичайному base64 —
    порівнювати рядки як є означало б лаятися на правильну пару.
    """
    try:
        decoded = b64url_decode(value)
    except ValueError as exc:
        raise WebPushConfigError(f"VAPID_PUBLIC_KEY не схожий на base64url: {exc}") from exc
    if len(decoded) != PUBLIC_KEY_LENGTH:
        raise WebPushConfigError(
            f"VAPID_PUBLIC_KEY має бути {PUBLIC_KEY_LENGTH} байтів "
            f"(незжатий пойнт P-256), а не {len(decoded)}"
        )
    return b64url_encode(decoded)


def _subject() -> str:
    """`sub` для JWT: `mailto:` або `https://`, як вимагає RFC 8292, §2.1."""
    subject = settings.vapid_subject.strip()
    if not subject.startswith(("mailto:", "https://")):
        raise WebPushConfigError(
            f"VAPID_SUBJECT має починатися з mailto: або https:// (зараз «{subject}»). "
            "Це контакт, за яким push-сервіс напише, якщо з відправником щось не так."
        )
    return subject
