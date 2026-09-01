"""Схеми каналів: прив'язка Telegram, підтвердження пошти, підписка web-push."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from app.models import EMAIL_MAX_LENGTH, ChannelType

#: Стеля довжини endpoint-а підписки. У Chrome це ~200 символів, у Firefox
#: менше; 2000 — з великим запасом і водночас захист від того, щоб у JSONB
#: не поклали мегабайт.
_ENDPOINT_MAX_LENGTH = 2000

#: Ключі підписки в base64url: `p256dh` — 65 байтів (88 символів із padding-ом),
#: `auth` — 16 (24). Беремо з запасом, а точну довжину перевіряє вже розбір у
#: `app/webpush/crypto.py`: там вона в байтах, а не в символах.
Base64UrlKey = Annotated[
    str, StringConstraints(min_length=16, max_length=256, strip_whitespace=True)
]


class NotificationChannelRead(BaseModel):
    """Канал так, як його бачить власник.

    `chat_id` і `@username` лежать не в колонках, а в `config` (JSONB) та в
    `telegram_accounts` (`docs/schema.md`), тому схема збирається явно — у
    маршруті (`app/api/routes/channels.py`), а не `from_attributes`. Схеми в
    цьому пакеті навмисно не знають про сервіси: інакше `app.schemas` і
    `app.services` імпортували б одне одного по колу.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": 3,
                    "type": "telegram",
                    "is_active": True,
                    "telegram_chat_id": 123456789,
                    "telegram_username": "vlad",
                    "linked_at": "2026-08-13T18:30:00Z",
                    "created_at": "2026-08-13T18:30:00Z",
                }
            ]
        }
    )

    id: int = Field(description="Ідентифікатор каналу", examples=[3])
    type: ChannelType = Field(description="Транспорт доставки", examples=[ChannelType.TELEGRAM])
    is_active: bool = Field(
        description=(
            "Чи доставляти сюди. Вимикається автоматично, якщо користувач заблокував бота."
        ),
        examples=[True],
    )
    telegram_chat_id: int | None = Field(
        default=None, description="Чат, у який шле бот", examples=[123456789]
    )
    telegram_username: str | None = Field(
        default=None,
        description="@username без «@». Може змінитися будь-коли — ідентифікатором не є.",
        examples=["vlad"],
    )
    email: str | None = Field(
        default=None,
        description="Підтверджена адреса, на яку йдуть листи (лише для `type = email`)",
        examples=["vlad@example.com"],
    )
    webpush_endpoint: str | None = Field(
        default=None,
        description=(
            "Endpoint підписки браузера (лише для `type = webpush`). Клієнту він "
            "потрібен, щоб упізнати серед своїх каналів **цей** браузер: "
            "порівняти з `pushManager.getSubscription()`."
        ),
        examples=["https://fcm.googleapis.com/fcm/send/dQw4w9WgXcQ:APA91b…"],
    )
    webhook_url: str | None = Field(
        default=None,
        description=(
            "Адреса, на яку йде POST (лише для `type = webhook`).\n\n"
            "⚠️ Секрет підпису сюди **не** входить і не входитиме: його "
            "віддають рівно один раз, у відповіді на `POST /channels/webhook`."
        ),
        examples=["https://example.com/hooks/olx"],
    )
    linked_at: datetime | None = Field(
        default=None,
        description="Коли прив'язку завершено (UTC): `/start` у Telegram або підтвердження пошти",
    )
    created_at: datetime = Field(description="Коли канал створено (UTC)")


class TelegramLinkRead(BaseModel):
    """Відповідь `POST /channels/telegram/link-token`."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "token": "8Xk2mQ9vRt4LpZ7nBc1WfY3s",
                    "expires_at": "2026-08-13T18:45:00Z",
                    "bot_username": "olx_monitor_bot",
                    "deep_link": "https://t.me/olx_monitor_bot?start=8Xk2mQ9vRt4LpZ7nBc1WfY3s",
                }
            ]
        }
    )

    token: str = Field(
        description="Одноразовий код прив'язки. Гасне після використання.",
        examples=["8Xk2mQ9vRt4LpZ7nBc1WfY3s"],
    )
    expires_at: datetime = Field(description="Коли код перестане діяти (UTC)")
    bot_username: str | None = Field(
        default=None,
        description=(
            "@username бота без «@». `null` — сервер не знає його: "
            "не заданий `TELEGRAM_BOT_USERNAME` і не вдалося спитати Telegram."
        ),
        examples=["olx_monitor_bot"],
    )
    deep_link: str | None = Field(
        default=None,
        description=(
            "Посилання, яке завершує прив'язку одним натисканням. "
            "`null` — @username бота невідомий; тоді покажіть користувачу "
            "інструкцію надіслати боту `/start <token>` вручну."
        ),
        examples=["https://t.me/olx_monitor_bot?start=8Xk2mQ9vRt4LpZ7nBc1WfY3s"],
    )


class ChannelTestResult(BaseModel):
    """Відповідь `POST /channels/{channel_id}/test`."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"delivered": True, "message": "Тестове повідомлення надіслано"}]
        }
    )

    delivered: bool = Field(description="Чи прийняв канал повідомлення", examples=[True])
    message: str = Field(
        description="Що показати користувачу",
        examples=["Тестове повідомлення надіслано"],
    )


class EmailChannelCreate(BaseModel):
    """Тіло `POST /channels/email` — адреса, на яку слати сповіщення."""

    model_config = ConfigDict(json_schema_extra={"examples": [{"email": "vlad@example.com"}]})

    email: EmailStr = Field(
        description=(
            "Адреса для сповіщень. Підтвердження обов'язкове: до переходу за "
            "посиланням з листа на цю адресу нічого не надсилається."
        ),
        max_length=EMAIL_MAX_LENGTH,
        examples=["vlad@example.com"],
    )


class EmailConfirmationRead(BaseModel):
    """Відповідь `POST /channels/email` — лист поїхав або канал уже готовий."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "email": "vlad@example.com",
                    "expires_at": "2026-08-15T18:30:00Z",
                    "confirmed": False,
                }
            ]
        }
    )

    email: str = Field(description="Адреса, на яку надіслано лист", examples=["vlad@example.com"])
    expires_at: datetime | None = Field(
        default=None,
        description=(
            "Коли посилання в листі перестане діяти (UTC). `null`, якщо листа не було — "
            "тобто при `confirmed: true`."
        ),
    )
    confirmed: bool = Field(
        default=False,
        description=(
            "`true` — канал уже створено й активовано, листа не надсилали. Так буває рівно "
            "в одному випадку: підтверджений користувач підключив **власну адресу логіна**, "
            "доступ до якої вже доведено підтвердженням акаунта."
        ),
        examples=[False],
    )


class EmailTokenRequest(BaseModel):
    """Тіло публічних `POST /channels/email/confirm` і `.../unsubscribe`.

    Код — єдиний доказ, хто ти: ці два маршрути доступні без автентифікації,
    бо лист відкривають у поштовому клієнті, де сесії немає.
    """

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"token": "8Xk2mQ9vRt4LpZ7nBc1WfY3s"}]}
    )

    token: str = Field(
        description="Код із посилання в листі",
        min_length=1,
        max_length=64,
        examples=["8Xk2mQ9vRt4LpZ7nBc1WfY3s"],
    )


class EmailConfirmResult(BaseModel):
    """Відповідь `POST /channels/email/confirm`."""

    model_config = ConfigDict(json_schema_extra={"examples": [{"email": "vlad@example.com"}]})

    email: str = Field(description="Підтверджена адреса", examples=["vlad@example.com"])


class EmailUnsubscribeResult(BaseModel):
    """Відповідь `POST /channels/email/unsubscribe`.

    `email` буває `null`: коду немає або ним уже скористалися. Це **не**
    помилка — людина, яка натиснула «відписатися» двічі, має обидва рази
    побачити «готово», а не «щось пішло не так».
    """

    model_config = ConfigDict(json_schema_extra={"examples": [{"email": "vlad@example.com"}]})

    email: str | None = Field(
        default=None,
        description="Адреса, яку відключили. `null` — коду немає або відписка вже сталася.",
        examples=["vlad@example.com"],
    )


class WebPushKeyRead(BaseModel):
    """Відповідь `GET /channels/webpush/key` — публічний ключ VAPID."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "public_key": "BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSn"
                    "Ry1uEkOMe4KosMFVBn_hLoTBXfLcJfE"
                }
            ]
        }
    )

    public_key: str = Field(
        description=(
            "Публічний ключ застосунку в base64url — те, що йде в "
            "`pushManager.subscribe({applicationServerKey})`. Секретом не є: "
            "браузер однаково зберігає його разом із підпискою."
        ),
    )


class WebPushKeys(BaseModel):
    """Ключі підписки, як їх віддає `PushSubscription.toJSON().keys`."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "p256dh": "BNcRdreALRFXTkOOUHK1EtK2wtaz5Ry4YfYCA_0QTpQt…",
                    "auth": "tBHItJI5svbpez7KI4CCXg",
                }
            ]
        }
    )

    p256dh: Base64UrlKey = Field(
        description="Публічний ключ браузера (незжатий пойнт P-256, base64url)"
    )
    auth: Base64UrlKey = Field(description="Спільний секрет підписки (16 байтів, base64url)")


class WebPushSubscriptionCreate(BaseModel):
    """Тіло `POST /channels/webpush` — підписка, яку видав браузер.

    Це дослівно `JSON.stringify(await registration.pushManager.subscribe(...))`,
    тому імена полів такі, як у Push API, а не «наші».
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "endpoint": "https://fcm.googleapis.com/fcm/send/dQw4w9WgXcQ:APA91b…",
                    "keys": {
                        "p256dh": "BNcRdreALRFXTkOOUHK1EtK2wtaz5Ry4YfYCA_0QTpQt…",
                        "auth": "tBHItJI5svbpez7KI4CCXg",
                    },
                }
            ]
        }
    )

    endpoint: AnyHttpUrl = Field(
        description=(
            "Адреса push-сервісу цієї підписки. Вона ж ідентифікатор: повторний "
            "запит із тим самим `endpoint` оновлює канал, а не створює другий."
        ),
        max_length=_ENDPOINT_MAX_LENGTH,
    )
    keys: WebPushKeys = Field(description="Ключі шифрування навантаження")


class WebPushUnsubscribe(BaseModel):
    """Тіло `POST /channels/webpush/unsubscribe`."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"endpoint": "https://fcm.googleapis.com/fcm/send/dQw4w9WgXcQ:APA91b…"}]
        }
    )

    endpoint: AnyHttpUrl = Field(
        description="Endpoint підписки, яку більше не використовувати",
        max_length=_ENDPOINT_MAX_LENGTH,
    )


class WebPushUnsubscribeResult(BaseModel):
    """Відповідь `POST /channels/webpush/unsubscribe`.

    `removed = false` — підписки в нас і не було. Це **не** помилка: людина,
    яка відписалася двічі, має обидва рази побачити «готово».
    """

    model_config = ConfigDict(json_schema_extra={"examples": [{"removed": True}]})

    removed: bool = Field(description="Чи існував канал із цим endpoint", examples=[True])


class WebhookChannelCreate(BaseModel):
    """Тіло `POST /channels/webhook` — куди слати.

    Секрету тут немає навмисно: його генерує сервер (`app/webhook/signing.py`).
    Користувач, якому дозволили принести свій рядок, приносить `123456`, і
    підпис перестає щось доводити.
    """

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"url": "https://example.com/hooks/olx"}]}
    )

    url: AnyHttpUrl = Field(
        description=(
            "Адреса приймача. Тільки `https://` (виняток — локальний стенд із "
            "`WEBHOOK_ALLOW_HTTP=true`).\n\n"
            "⚠️ Адреса має вести назовні. `localhost`, приватні діапазони, "
            "link-local (сюди ж метадані хмари) та імена без домену "
            "відхиляються — і при створенні, і перед кожною відправкою."
        ),
        max_length=_ENDPOINT_MAX_LENGTH,
    )


class WebhookChannelCreated(BaseModel):
    """Відповідь `POST /channels/webhook` — **єдине місце, де видно секрет**.

    Окрема схема, а не `NotificationChannelRead` із зайвим полем: секрет
    показується один раз і ніколи більше, тож тип відповіді має відрізнятися
    від типу, який віддають на читання. Інакше рано чи пізно хтось віддав би
    цю схему зі списку каналів.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "channel": {
                        "id": 7,
                        "type": "webhook",
                        "is_active": True,
                        "webhook_url": "https://example.com/hooks/olx",
                        "created_at": "2026-08-31T18:30:00Z",
                    },
                    "secret": "Yx8n2Qd1s5Vb7Kc0Rt3Zp6Lm9Wf4Hj2Ag5Ne8Bu1Co",
                }
            ]
        }
    )

    channel: NotificationChannelRead = Field(description="Створений канал")
    secret: str = Field(
        description=(
            "Секрет підпису. **Показується один раз** — збережіть його зараз.\n\n"
            "Ним підписується тіло кожного запиту: заголовок "
            "`X-Webhook-Signature: sha256=<hex>` — це HMAC-SHA256 від рядка "
            "`<X-Webhook-Timestamp>.<тіло>`. Порівнюйте його порівнянням за "
            "сталий час і відкидайте запити зі старою міткою часу.\n\n"
            "Загубили — повторіть цей же запит із тією самою адресою: секрет "
            "обернеться, канал лишиться той самий."
        ),
        examples=["Yx8n2Qd1s5Vb7Kc0Rt3Zp6Lm9Wf4Hj2Ag5Ne8Bu1Co"],
    )
