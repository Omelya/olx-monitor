"""Схеми каналів сповіщень: прив'язка Telegram і підтвердження пошти."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models import EMAIL_MAX_LENGTH, ChannelType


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
    """Відповідь `POST /channels/email` — лист поїхав."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"email": "vlad@example.com", "expires_at": "2026-08-15T18:30:00Z"}]
        }
    )

    email: str = Field(description="Адреса, на яку надіслано лист", examples=["vlad@example.com"])
    expires_at: datetime = Field(description="Коли посилання в листі перестане діяти (UTC)")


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
