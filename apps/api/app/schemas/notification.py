"""Схеми історії сповіщень — те, що бачить користувач у розділі «Історія».

Головна ідея розділу: показати не лише «що ми вам надсилали», а й **що з тим
оголошенням стало потім**. Тому в кожному рядку два зрізи одного оголошення:

* `listing` — яке воно **зараз**: активне чи знято, за скільки продається;
* `price_at_notification` / `currency_at_notification` — яким воно було **на
  момент сповіщення**, узяте з найсвіжішого `listing_snapshots` не пізніше за
  `notifications.created_at`;
* `price_changed` / `description_changed` — чи розійшлися ці два зрізи.

Порівняння рахує SQL, а не клієнт: інакше «покажи лише те, де змінилася ціна»
довелося б робити фільтрацією вже завантаженої сторінки, і пагінація поїхала б.

Оголошення без жодного зліпка — штатний випадок (рядок міг з'явитися в базі не
через `ListingStore`): тоді «ціна на момент сповіщення» невідома, обидва
прапорці `false`, і жодна ознака зміни не вигадується.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from app.models import DeliveryStatus, ListingStatus

#: Скільки рядків віддається без явного `limit` і скільки максимум.
DEFAULT_PAGE_SIZE: Final = 20
MAX_PAGE_SIZE: Final = 100

#: Розмір фото-мініатюри в картці історії. Картка показує ~96 px, множник 4 —
#: запас під екрани з високою щільністю пікселів.
CARD_PHOTO_SIZE: Final = 400


class ListingChange(StrEnum):
    """Що саме мало змінитися в оголошенні, щоб рядок потрапив у вибірку."""

    #: Будь-яка з відстежуваних змін.
    ANY = "any"
    PRICE = "price"
    DESCRIPTION = "description"


class DeliveryFailure(StrEnum):
    """Чому доставка не вдалася — машиночитно, щоб UI не парсив текст помилки.

    Розрізняти ці два випадки важливо: `no_channel` — це не збій сервісу, а
    «ви ще не підключили Telegram», і показувати його червоним означає лякати
    користувача власною ж недоробленою настройкою.
    """

    #: Надсилати нікуди: активного каналу доставки немає.
    NO_CHANNEL = "no_channel"
    #: Канал був, але відправка не вдалася — деталі в `error`.
    SEND_FAILED = "send_failed"


class NotificationFilterRef(BaseModel):
    """Фільтр, який знайшов оголошення, — рівно стільки, скільки треба списку."""

    model_config = ConfigDict(json_schema_extra={"examples": [{"id": 7, "name": "iPhone 15"}]})

    id: int = Field(description="Ідентифікатор фільтра", examples=[7])
    name: str = Field(description="Назва фільтра", examples=["iPhone 15 у Києві до 20 000"])


class NotificationListing(BaseModel):
    """Оголошення **зараз** — те, чим воно стало після сповіщення."""

    id: int = Field(description="Ідентифікатор оголошення в нашій базі", examples=[142])
    olx_id: int = Field(description="Ідентифікатор оголошення в OLX", examples=[930202706])
    title: str = Field(description="Заголовок", examples=["iPhone 15 Pro 256GB"])
    url: str = Field(
        description="Посилання на оголошення в OLX",
        examples=["https://www.olx.ua/d/uk/obyavlenie/iphone-15-IDXXXX.html"],
    )
    photo_url: str | None = Field(
        default=None,
        description=(
            "Перше фото, готове до показу: розмір у шаблон CDN уже підставлено. "
            "`null` — фото немає."
        ),
        examples=["https://ireland.apollo.olxcdn.com:443/v1/files/abc-UA/image;s=400x400"],
    )
    status: ListingStatus = Field(
        description=(
            "Стан на боці OLX: `active` — ще продається, `removed` — знято, "
            "`unknown` — перевірити не вдалося."
        ),
        examples=[ListingStatus.ACTIVE],
    )
    removed_at: datetime | None = Field(
        default=None, description="Коли помітили, що оголошення зникло (UTC)"
    )
    price: Decimal | None = Field(
        default=None, description="Ціна зараз. `null` — оголошення без ціни.", examples=["24000.00"]
    )
    currency: str | None = Field(default=None, description="Валюта зараз", examples=["UAH"])


class NotificationRead(BaseModel):
    """Один рядок історії: що надіслали, чим це закінчилося і що змінилося."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": 512,
                    "created_at": "2026-08-13T18:30:00Z",
                    "delivery_status": "sent",
                    "sent_at": "2026-08-13T18:30:04Z",
                    "error": None,
                    "failure": None,
                    "filter": {"id": 7, "name": "iPhone 15 у Києві до 20 000"},
                    "listing": {
                        "id": 142,
                        "olx_id": 930202706,
                        "title": "iPhone 15 Pro 256GB",
                        "url": "https://www.olx.ua/d/uk/obyavlenie/iphone-15-IDXXXX.html",
                        "photo_url": None,
                        "status": "active",
                        "removed_at": None,
                        "price": "24000.00",
                        "currency": "UAH",
                    },
                    "price_at_notification": "25000.00",
                    "currency_at_notification": "UAH",
                    "price_changed": True,
                    "description_changed": False,
                }
            ]
        }
    )

    id: int = Field(description="Ідентифікатор сповіщення", examples=[512])
    created_at: datetime = Field(
        description="Коли сповіщення поставлено в чергу, тобто коли знайшли оголошення (UTC)"
    )
    delivery_status: DeliveryStatus = Field(
        description="`pending` — у черзі, `sent` — доставлено, `failed` — не вдалося",
        examples=[DeliveryStatus.SENT],
    )
    sent_at: datetime | None = Field(
        default=None, description="Коли доставили (UTC). `null` — ще не доставлено."
    )
    error: str | None = Field(
        default=None,
        description="Текст останньої помилки доставки",
        examples=["Немає активного каналу доставки: Telegram не підключений"],
    )
    failure: DeliveryFailure | None = Field(
        default=None,
        description=(
            "Причина невдачі, машиночитно. `null` — доставка не провалювалася. "
            "`no_channel` варто показувати як підказку «підключіть Telegram», а не як помилку."
        ),
        examples=[DeliveryFailure.NO_CHANNEL],
    )
    filter: NotificationFilterRef = Field(description="Фільтр, який знайшов оголошення")
    listing: NotificationListing = Field(description="Оголошення в поточному стані")
    price_at_notification: Decimal | None = Field(
        default=None,
        description=(
            "Ціна на момент сповіщення — з найсвіжішого зліпка не пізніше `created_at`. "
            "`null` — зліпків до цього моменту немає."
        ),
        examples=["25000.00"],
    )
    currency_at_notification: str | None = Field(
        default=None, description="Валюта на момент сповіщення", examples=["UAH"]
    )
    price_changed: bool = Field(
        description="Ціна (або валюта) зараз відрізняється від ціни на момент сповіщення",
        examples=[True],
    )
    description_changed: bool = Field(
        description="Опис оголошення змінювався після сповіщення", examples=[False]
    )


class NotificationPage(BaseModel):
    """Сторінка історії.

    Конверт, а не голий масив: без `total` неможливо ні показати «1–20 з 137»,
    ні зрозуміти, чи є куди гортати далі, — а другим запитом за лічильником
    ходити безглуздо, коли він рахується тим самим `WHERE`.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"items": [], "total": 0, "limit": 20, "offset": 0, "has_more": False}]
        }
    )

    items: list[NotificationRead] = Field(description="Рядки історії, найновіші згори")
    total: int = Field(description="Скільки всього рядків підходить під фільтри", examples=[137])
    limit: int = Field(description="Скільки просили", examples=[DEFAULT_PAGE_SIZE])
    offset: int = Field(description="Скільки пропустили", examples=[0])
    has_more: bool = Field(description="Чи є ще рядки далі", examples=[True])
