"""Схеми стрічки одного фільтра — усе, що він колись знайшов.

Розділ відповідає на питання «що цей фільтр мені наловив», і читають його
нескінченним підвантаженням: людина гортає, а сторінки доїжджають самі. Звідси
дві відмінності від історії сповіщень (`app/schemas/notification.py`).

**Пагінація курсорна, а не `limit`/`offset`.** Стрічка поповнюється **згори**:
поки людина гортає, воркер дописує в `filter_matches` нові збіги. При `offset`
кожна вставка зсуває вікно на рядок — і `offset=20` після двох нових збігів
віддає рядки, два з яких уже були на першій сторінці. Курсор по
`(matched_at DESC, id DESC)` описує **місце в порядку**, а не номер рядка, тож
вставка згори на нього не впливає взагалі: наступна сторінка починається рівно
там, де скінчилася попередня. В історії сповіщень offset лишається свідомо — там
є фільтри й `total` («1–20 зі 137»), і нумерована навігація потрібніша за
стабільність хвоста.

**Рядок — рівно картка, і не більше.** Поля названі так само, як у
`NotificationListing`: `id`, `olx_id`, `title`, `url`, `photo_url`, `status`,
`price`, `currency` — щоб фронтенд малював обидва списки одним компонентом і не
вчив два діалекти для однієї сутності. Додано лише те, чого в картці історії
немає й що тут за змістом потрібне: `published_at` (коли оголошення створили на
OLX) і `matched_at` (коли цей фільтр його знайшов).

Спільність поширюється й на `watch_id` — позначку «в обраному». Її оголошення
живе одне на обидва списки (`WatchIdInList` у `app/schemas/watch.py`) саме
тому, що це те саме питання про ту саму сутність: чи стежить ця людина за цим
оголошенням. Друга копія поля розійшлася б описом на першій же правці.

Порожня стрічка — **нормальна відповідь**, а не 404: щойно створений фільтр ще
нічого не знайшов, і це стан, який фронтенд показує підказкою, а не помилкою.
404 лишається за самим фільтром — чужим або неіснуючим.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from app.models import ListingStatus
from app.schemas.watch import WatchIdInList

#: Скільки рядків віддається без явного `limit` і скільки максимум.
DEFAULT_PAGE_SIZE: Final = 20
MAX_PAGE_SIZE: Final = 100

#: Розмір фото-мініатюри в картці стрічки — той самий, що в історії сповіщень:
#: списки показують ту саму сутність тим самим компонентом.
CARD_PHOTO_SIZE: Final = 400


class FilterListingRead(BaseModel):
    """Одне оголошення, знайдене фільтром, — рівно те, з чого малюється картка."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": 142,
                    "olx_id": 930202706,
                    "title": "iPhone 15 Pro 256GB",
                    "url": "https://www.olx.ua/d/uk/obyavlenie/iphone-15-IDXXXX.html",
                    "photo_url": (
                        "https://ireland.apollo.olxcdn.com:443/v1/files/abc-UA/image;s=400x400"
                    ),
                    "price": "24000.00",
                    "currency": "UAH",
                    "status": "active",
                    "published_at": "2026-08-13T16:04:00Z",
                    "matched_at": "2026-08-13T18:30:00Z",
                    "watch_id": None,
                }
            ]
        }
    )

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
    price: Decimal | None = Field(
        default=None,
        description="Ціна зараз. `null` — оголошення без ціни (наприклад, «договірна»).",
        examples=["24000.00"],
    )
    currency: str | None = Field(default=None, description="Валюта ціни", examples=["UAH"])
    status: ListingStatus = Field(
        description=(
            "Стан на боці OLX: `active` — ще продається, `removed` — знято, "
            "`unknown` — перевірити не вдалося."
        ),
        examples=[ListingStatus.ACTIVE],
    )
    published_at: datetime | None = Field(
        default=None,
        description="Коли оголошення створили в OLX (UTC). `null` — OLX не віддав дати.",
    )
    matched_at: datetime = Field(description="Коли цей фільтр знайшов оголошення (UTC)")
    watch_id: WatchIdInList = None


class FilterListingPage(BaseModel):
    """Порція стрічки та курсор на наступну.

    `total` тут навмисно немає, на відміну від історії сповіщень. Нескінченне
    підвантаження його не показує, а рахувати його довелося б окремим
    `COUNT(*)` на **кожну** сторінку — і все одно застарілим до наступної,
    бо стрічка поповнюється під час гортання.
    """

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"items": [], "next_cursor": None, "limit": 20}]}
    )

    items: list[FilterListingRead] = Field(
        description=(
            "Оголошення, найсвіжіші знахідки згори. Порожній список — фільтр ще нічого не знайшов."
        )
    )
    next_cursor: str | None = Field(
        default=None,
        description=(
            "Непрозорий курсор на наступну порцію — передати як `cursor` у наступний запит. "
            "`null` — це був кінець стрічки. **Розбирати його на клієнті не можна**: формат "
            "внутрішній і може змінитися."
        ),
        examples=["MjAyNi0wOC0xM1QxODozMDowMCswMDowMHwxNDI"],
    )
    limit: int = Field(description="Скільки рядків просили", examples=[DEFAULT_PAGE_SIZE])
