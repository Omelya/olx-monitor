"""Криптографія web-push: підпис VAPID і шифрування тіла.

Два стандарти, які тут реалізовані дослівно:

* **RFC 8292 (VAPID)** — заголовок `Authorization: vapid t=<JWT>, k=<ключ>`.
  JWT підписаний ES256 приватним ключем застосунку; `aud` — origin
  push-сервісу, `exp` — не далі ніж на добу вперед, `sub` — контакт
  відправника. Це доказ «саме цей сервіс має право слати в цю підписку».
* **RFC 8291 + RFC 8188 (`aes128gcm`)** — шифрування корисного навантаження
  **до** ключів, які знає лише браузер. Push-сервіс (Google, Mozilla, Apple)
  бачить лише шифротекст: він транспорт, а не адресат.

⚠️ **Чому не `pywebpush`.** Він тягне `requests` — другий HTTP-клієнт в образі
поруч із httpx, який тут уже є, — і `http-ece`. Сама ж операція — це ECDH на
P-256, дві HKDF і один AES-GCM, тобто сорок рядків поверх примітивів, які в
образі однаково потрібні під `cryptography`. Взамін ми отримуємо асинхронну
відправку тим самим клієнтом, що й решта сервісу, і жодного шару, який треба
розуміти окремо.

Схема виводу ключів (RFC 8291, §3.3) — саме той порядок, у якому легко
помилитися й отримати «повідомлення доставлено, але браузер його не показав»:

```
ecdh_secret = ECDH(as_private, ua_public)
PRK_key     = HMAC-SHA256(auth_secret, ecdh_secret)
key_info    = "WebPush: info" || 0x00 || ua_public(65) || as_public(65)
IKM         = HKDF-Expand(PRK_key, key_info, 32)

PRK         = HMAC-SHA256(salt, IKM)
CEK         = HKDF-Expand(PRK, "Content-Encoding: aes128gcm" || 0x00, 16)
NONCE       = HKDF-Expand(PRK, "Content-Encoding: nonce"     || 0x00, 12)
```

Тіло (один запис, RFC 8188, §2.1):
`salt(16) || rs(4) || idlen(1) || as_public(65) || AES-GCM(plaintext || 0x02)`.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import time
from typing import Final
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, hmac
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric import utils as asym_utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.webpush.errors import WebPushConfigError, WebPushPayloadTooLargeError

#: Незжатий пойнт P-256: `0x04 || X(32) || Y(32)`.
PUBLIC_KEY_LENGTH: Final = 65
#: `auth` з підписки — 16 байтів ентропії, які знає лише браузер.
AUTH_SECRET_LENGTH: Final = 16
_SALT_LENGTH: Final = 16
_CEK_LENGTH: Final = 16
_NONCE_LENGTH: Final = 12
#: Тег AES-GCM, який `cryptography` дописує в кінець шифротексту.
_TAG_LENGTH: Final = 16
#: Роздільник останнього (у нас — єдиного) запису, RFC 8188, §2.
_LAST_RECORD_DELIMITER: Final = b"\x02"

#: Стеля тіла запиту. 4096 байтів — рівно те, що push-сервіс зобов'язаний
#: прийняти (RFC 8291, §4); більше не гарантує ніхто, а Chrome ріже жорстко.
MAX_BODY_BYTES: Final = 4096
#: Заголовок запису: salt(16) + rs(4) + idlen(1) + пойнт(65).
_HEADER_LENGTH: Final = _SALT_LENGTH + 4 + 1 + PUBLIC_KEY_LENGTH
#: Скільки байтів відкритого тексту влазить у ці 4 КБ. Різниця — заголовок,
#: роздільник запису й тег GCM. Саме цю цифру треба тримати в голові, коли
#: складається повідомлення (`app/webpush/messages.py`): 3993 байти.
MAX_PLAINTEXT_BYTES: Final = (
    MAX_BODY_BYTES - _HEADER_LENGTH - len(_LAST_RECORD_DELIMITER) - _TAG_LENGTH
)

#: Скільки живе VAPID-JWT. Доба — стеля з RFC 8292, §2; беремо вдвічі менше,
#: щоб розбіжність годинників не робила підпис недійсним ще до відправки.
VAPID_TOKEN_TTL_SECONDS: Final = 12 * 60 * 60


# ────────────────────────────── base64url ──────────────────────────────


def b64url_encode(raw: bytes) -> str:
    """Base64url без «=» — формат, у якому web-push возить усі ключі."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_decode(value: str) -> bytes:
    """Base64url із будь-яким padding-ом (або без нього).

    Браузери віддають ключі підписки без «=», частина інструментів — зі
    звичайним base64 (`+/`). Приймаємо обидва: інакше валідна підписка
    відсіювалася б через алфавіт.
    """
    cleaned = value.strip().replace("+", "-").replace("/", "_").rstrip("=")
    try:
        return base64.urlsafe_b64decode(cleaned + "=" * (-len(cleaned) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"не base64url: {value[:24]}…") from exc


# ─────────────────────────────── ключі ───────────────────────────────


def public_key_bytes(key: ec.EllipticCurvePublicKey) -> bytes:
    """Публічний ключ у вигляді незжатого пойнта — так його возить web-push."""
    return key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def load_private_key(value: str) -> ec.EllipticCurvePrivateKey:
    """Приватний VAPID-ключ із base64url-скаляра (32 байти)."""
    try:
        raw = b64url_decode(value)
    except ValueError as exc:
        raise WebPushConfigError(f"VAPID_PRIVATE_KEY не схожий на base64url: {exc}") from exc
    if len(raw) != 32:
        raise WebPushConfigError(
            f"VAPID_PRIVATE_KEY має бути 32 байти (скаляр P-256), а не {len(raw)}. "
            "Згенеруй пару: make vapid-keys"
        )
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def load_public_key(value: str) -> ec.EllipticCurvePublicKey:
    """Публічний ключ підписки (`keys.p256dh`) із base64url.

    Кидає `ValueError`, а не нашу помилку конфігурації: сюди приходить те, що
    надіслав браузер, тобто **ввід**, і відповідати на нього має 422, а не 500.
    """
    raw = b64url_decode(value)
    if len(raw) != PUBLIC_KEY_LENGTH:
        raise ValueError(f"ключ підписки має бути {PUBLIC_KEY_LENGTH} байтів, а не {len(raw)}")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)


# ────────────────────────────── VAPID (RFC 8292) ──────────────────────────────


def vapid_authorization(
    endpoint: str,
    *,
    private_key: ec.EllipticCurvePrivateKey,
    public_key: str,
    subject: str,
    now: float | None = None,
) -> str:
    """Значення заголовка `Authorization` для одного push-сервісу.

    `aud` — це **origin** endpoint-а, а не сам endpoint: у ньому лежить
    ідентифікатор підписки, і класти його в підписаний токен означало б
    світити його ще й у логах push-сервісу.
    """
    issued = time.time() if now is None else now
    claims = {
        "aud": _origin(endpoint),
        "exp": int(issued + VAPID_TOKEN_TTL_SECONDS),
        "sub": subject,
    }
    token = _es256_jwt(claims, private_key)
    return f"vapid t={token}, k={public_key}"


def _origin(endpoint: str) -> str:
    parts = urlsplit(endpoint)
    if not parts.scheme or not parts.netloc:
        raise ValueError(f"endpoint підписки має бути абсолютним URL: {endpoint[:40]}…")
    return f"{parts.scheme}://{parts.netloc}"


def _es256_jwt(claims: dict[str, object], private_key: ec.EllipticCurvePrivateKey) -> str:
    """JWT, підписаний ES256.

    Підпис у JWS — це **сирі** `r` і `s` по 32 байти (RFC 7518, §3.4), а
    `cryptography` віддає DER. Без цієї конвертації push-сервіс відповідає 401
    на кожен запит, і виглядає це як «не той ключ».
    """
    header = b64url_encode(b'{"typ":"JWT","alg":"ES256"}')
    payload = b64url_encode(json.dumps(claims, separators=(",", ":")).encode())
    message = f"{header}.{payload}".encode("ascii")
    der = private_key.sign(message, ec.ECDSA(hashes.SHA256()))
    r, s = asym_utils.decode_dss_signature(der)
    signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{header}.{payload}.{b64url_encode(signature)}"


# ─────────────────────── шифрування тіла (RFC 8291) ───────────────────────


def encrypt(
    plaintext: bytes,
    *,
    p256dh: str,
    auth: str,
    salt: bytes | None = None,
    sender_key: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """Зашифрувати корисне навантаження для однієї підписки.

    Повертає готове тіло запиту (`Content-Encoding: aes128gcm`).

    `salt` і `sender_key` — параметри лише заради **тесту на векторі з RFC
    8291, §5**: без фіксованих salt і ефемерної пари звірити результат із
    еталоном неможливо. У бойовому режимі обидва випадкові на кожну відправку,
    і повторити їх не може навіть той, хто дуже хоче.
    """
    receiver_key = load_public_key(p256dh)
    auth_secret = b64url_decode(auth)
    if len(auth_secret) != AUTH_SECRET_LENGTH:
        raise ValueError(
            f"auth підписки має бути {AUTH_SECRET_LENGTH} байтів, а не {len(auth_secret)}"
        )
    if len(plaintext) > MAX_PLAINTEXT_BYTES:
        raise WebPushPayloadTooLargeError(
            f"{len(plaintext)} байтів відкритого тексту не влізуть у {MAX_BODY_BYTES} "
            f"байтів тіла (стеля — {MAX_PLAINTEXT_BYTES})"
        )

    sender_private = ec.generate_private_key(ec.SECP256R1()) if sender_key is None else sender_key
    sender_public = public_key_bytes(sender_private.public_key())
    receiver_public = public_key_bytes(receiver_key)

    ikm = _initial_keying_material(
        shared_secret=sender_private.exchange(ec.ECDH(), receiver_key),
        auth_secret=auth_secret,
        receiver_public=receiver_public,
        sender_public=sender_public,
    )
    record_salt = os.urandom(_SALT_LENGTH) if salt is None else salt
    prk = _hmac_sha256(record_salt, ikm)
    content_key = _expand(prk, b"Content-Encoding: aes128gcm\x00", _CEK_LENGTH)
    nonce = _expand(prk, b"Content-Encoding: nonce\x00", _NONCE_LENGTH)

    ciphertext = AESGCM(content_key).encrypt(nonce, plaintext + _LAST_RECORD_DELIMITER, None)
    header = (
        record_salt
        + MAX_BODY_BYTES.to_bytes(4, "big")
        + len(sender_public).to_bytes(1, "big")
        + sender_public
    )
    return header + ciphertext


def _initial_keying_material(
    *, shared_secret: bytes, auth_secret: bytes, receiver_public: bytes, sender_public: bytes
) -> bytes:
    """IKM із RFC 8291, §3.3.

    Порядок ключів у `key_info` — саме «спершу браузер, потім ми». Переставити
    їх місцями означає отримати 201 від push-сервісу й тишу на пристрої:
    повідомлення доїде, але браузер не зможе його розшифрувати.
    """
    key_info = b"WebPush: info\x00" + receiver_public + sender_public
    return _expand(_hmac_sha256(auth_secret, shared_secret), key_info, 32)


def _hmac_sha256(key: bytes, data: bytes) -> bytes:
    """HKDF-Extract — це рівно один HMAC-SHA256."""
    mac = hmac.HMAC(key, hashes.SHA256())
    mac.update(data)
    return mac.finalize()


def _expand(prk: bytes, info: bytes, length: int) -> bytes:
    return HKDFExpand(algorithm=hashes.SHA256(), length=length, info=info).derive(prk)
