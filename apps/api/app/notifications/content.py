"""Вміст сповіщення — що саме показуємо, незалежно від каналу.

Модуль відповідає на питання «які факти про оголошення бачить людина» і
зупиняється рівно перед розміткою: тут немає ні HTML, ні екранування, ні
лімітів Telegram. Складання конкретного повідомлення — поканальне
(`app/telegram/messages.py`, `app/mail/messages.py`), бо ці канали різняться
саме розміткою, а не змістом.

Межа проходить тут не заради симетрії. Без неї «ціна договірна» ховається в
сирому тілі відповіді OLX (`listings.raw`), місяці в родовому відмінку і
київський час доводилося б повторювати в кожному каналі — і рано чи пізно
Telegram показував би «25 000 грн · договірна», а лист — «25000.00 UAH».

Пакет свідомо не називається `app.services.notifications`: там сервіс історії
сповіщень (події в БД), а тут — текст, який бачить людина.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.models import Listing, NotificationSourceKind
from app.olx import DEFAULT_PHOTO_SIZE, parse_price, render_photo_url

logger = logging.getLogger(__name__)

#: Час у сповіщенні — київський: сервіс український, а контейнери живуть у UTC.
#: Пакет `tzdata` у залежностях робить це незалежним від системних баз.
_KYIV: Final = "Europe/Kyiv"

#: Заголовок довший за це — майже напевно спам-простирадло; у сповіщенні від
#: нього користі немає, а місце (у підписі до фото — буквально) воно з'їдає.
TITLE_LIMIT: Final = 150

#: Назва джерела в сповіщенні. Для фільтра це його ім'я, для стеження —
#: заголовок оголошення (власного імені в стеження немає), а той буває
#: рівно таким же простирадлом, що й `TITLE_LIMIT` вище, — тому обрізаємо.
SOURCE_NAME_LIMIT: Final = 80

_CURRENCY_SIGNS: Final[dict[str, str]] = {"UAH": "грн", "USD": "$", "EUR": "€"}

#: Місяці в родовому відмінку: `strftime("%B")` дає їх лише з системною
#: локаллю, якої в slim-образі немає.
_MONTHS: Final = (
    "січня",
    "лютого",
    "березня",
    "квітня",
    "травня",
    "червня",
    "липня",
    "серпня",
    "вересня",
    "жовтня",
    "листопада",
    "грудня",
)

#: Нерозривний пробіл — щоб «25 000 грн» не переносилося посеред числа.
NBSP: Final = " "


@dataclass(frozen=True, slots=True)
class ListingView:
    """Оголошення у вигляді готових рядків — без розмітки й екранування.

    Усе, що могло бути порожнім, уже `None`: канал не вирішує, чи показувати
    «Місто: —», а просто пропускає рядок. Усе, що могло бути задовгим, уже
    обрізане.
    """

    title: str
    #: Завжди є: «Ціна не вказана» — теж відповідь.
    price: str
    location: str | None
    seller: str | None
    #: Те саме, чим є `seller`, але машиночитно: Telegram обирає за цим значок,
    #: і зіставляти його з українським текстом було б крихко.
    seller_is_business: bool | None
    published: str | None
    #: Назва джерела події: ім'я фільтра або заголовок оголошення, за яким
    #: стежать. Уже обрізана до `SOURCE_NAME_LIMIT`.
    source_name: str
    #: Те саме, чим є `source_name`, але машиночитно: канал за цим значенням
    #: обирає позначку («🔎 Фільтр» проти «👁 Стеження»), і зіставляти її з
    #: українським текстом було б крихко — рівно як із `seller_is_business`.
    source_kind: NotificationSourceKind
    description: str | None
    url: str
    photo_url: str | None


def build_listing_view(
    listing: Listing,
    *,
    source_name: str,
    source_kind: NotificationSourceKind,
    photo_url: str | None = None,
    description_limit: int,
    photo_size: int = DEFAULT_PHOTO_SIZE,
) -> ListingView:
    """Оголошення → факти для сповіщення.

    `photo_url` передається окремо, а не береться з `listing.photos`: у async
    SQLAlchemy звернення до незавантаженого зв'язку — це не «трохи повільніше»,
    а виняток. Хто робить запит, той і вирішує, що підвантажив.
    """
    return ListingView(
        title=shorten(listing.title, TITLE_LIMIT),
        price=format_price(listing),
        location=format_location(listing),
        seller=format_seller(listing),
        seller_is_business=listing.seller_is_business,
        published=format_moment(listing.published_at),
        source_name=shorten(source_name, SOURCE_NAME_LIMIT),
        source_kind=source_kind,
        description=shorten(listing.description, description_limit) or None,
        url=listing.url,
        photo_url=format_photo_url(photo_url, photo_size),
    )


def format_price(listing: Listing) -> str:
    """«25 000 грн · договірна», «$1 200» або «Ціна не вказана».

    Оголошення без ціни — це не збій: вакансії й «віддам даром» саме такі
    (`app/olx/models.py`).
    """
    if listing.price is None:
        return "Ціна не вказана"
    price = format_amount(listing.price, listing.currency)
    return f"{price} · договірна" if _is_negotiable(listing) else price


def format_amount(value: Decimal, currency: str | None) -> str:
    """«25 000 грн», «$1 200» — сума з позначкою валюти й без нічого зайвого.

    Окремо від `format_price`, бо в повідомленні про падіння цін три — було,
    стало й різниця, — і жодна з них не лежить в оголошенні (обидві ціни події
    приходять із `notifications.event_key`, див. `app/services/price_drop.py`).
    """
    amount = _format_number(value)
    sign = _CURRENCY_SIGNS.get((currency or "").upper(), currency or "")
    return f"{amount}{NBSP}{sign}".strip() if sign else amount


def format_percent(value: Decimal) -> str:
    """`5.8` → «5,8», `25.0` → «25»: кома українська, зайвий нуль зайвий."""
    return f"{value.normalize():f}".replace(".", ",")


def format_location(listing: Listing) -> str | None:
    """«Київ, Солом'янський» — місто й район, як просить формат сповіщення."""
    parts = [listing.city_name or listing.region_name, listing.district_name]
    location = ", ".join(part for part in parts if part)
    return location or None


def format_seller(listing: Listing) -> str | None:
    """Приватна особа чи компанія. `None` — OLX не сказав, і вигадувати нічого."""
    if listing.seller_is_business is None:
        return None
    return "Компанія" if listing.seller_is_business else "Приватна особа"


def format_moment(moment: datetime | None) -> str | None:
    """`datetime` → «13 серпня, 21:35» за київським часом."""
    if moment is None:
        return None
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    local = aware.astimezone(_timezone())
    return f"{local.day} {_MONTHS[local.month - 1]}, {local:%H:%M}"


def format_photo_url(template: str | None, size: int = DEFAULT_PHOTO_SIZE) -> str | None:
    """Шаблон CDN → готовий URL.

    У БД лежить саме шаблон із `{width}x{height}` (`docs/schema.md`), і
    підставляння розміру живе в одному місці — `render_photo_url()`.
    """
    if not template:
        return None
    return render_photo_url(template, size, size)


def shorten(value: str | None, limit: int) -> str:
    """Обрізати по межі слова й додати «…», якщо різати довелося."""
    text = " ".join((value or "").split("\n")).strip()
    if len(text) <= limit:
        return text
    head = text[:limit].rsplit(" ", 1)[0] or text[:limit]
    return f"{head.rstrip(' ,.;:—-')}…"


def _is_negotiable(listing: Listing) -> bool:
    """Позначка «договірна» лежить лише в сирому тілі відповіді OLX.

    Окремої колонки під неї немає (`docs/schema.md`), тож дістаємо її з
    `listings.raw` тим самим розбором, що й фетчер.
    """
    raw: Any = listing.raw
    if not isinstance(raw, dict):
        return False
    price = parse_price(raw.get("params"))
    return bool(price and (price.negotiable or price.arranged))


def _format_number(value: Decimal) -> str:
    """`25000.00` → «25 000», `4500.50` → «4 500,50»."""
    quantized = value.normalize()
    whole = int(quantized)
    grouped = f"{whole:,}".replace(",", NBSP)
    remainder = abs(quantized - whole)
    if remainder == 0:
        return grouped
    return f"{grouped},{str(remainder).split('.')[1][:2].rstrip('0')}"


def _timezone() -> ZoneInfo:
    try:
        return ZoneInfo(_KYIV)
    except ZoneInfoNotFoundError:  # pragma: no cover — у залежностях є tzdata
        logger.warning("Немає бази часових поясів — час у сповіщеннях буде за UTC")
        return ZoneInfo("UTC")
