"""Складання повідомлень для Telegram.

Три речі, через які цей модуль існує окремо і під тестами.

**Екранування.** Заголовки OLX містять `<`, `>`, `&` («Xiaomi Redmi <Note 12>
& чохол»), і без екранування Telegram відповідає `can't parse entities` — тобто
сповіщення просто не доходить. Розмітка обрана HTML саме тому: небезпечних
символів рівно три, тоді як у Markdown екранувати доводиться `_ * [ ] ( ) ~ >
# + - = | { } . !` — і кожен пропущений ламає повідомлення.

**Довжина.** Підпис до фото в Telegram — 1024 символи, звичайне повідомлення —
4096. Опис оголошення легко довший за обидва, тому він обрізається, а якщо
підпис усе одно не влазить — фото відпадає й повідомлення йде текстом. Краще
без картинки, ніж помилка 400.

**Опис — це HTML.** У `listings.description` він уже очищений `strip_html()`
під час запису (`app/services/listings.py`), тож тут лишається лише обрізати
його до кількох рядків: сповіщення — це анонс, а не копія оголошення.

**Два типи події — один формат.** «Знайшли нове» і «ціна впала» різняться
першою позначкою (🆕 проти 📉) і ціновим блоком: замість однієї ціни —
закреслене «було», нове «стало» і різниця в грошах та відсотках. Решта рядків
однакова навмисно: людина щодня читає той самий макет, і зміна в ньому має
означати зміну по суті, а не інший шаблон.
"""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.config import settings
from app.models import Listing
from app.olx import DEFAULT_PHOTO_SIZE, parse_price, render_photo_url
from app.services.price_drop import PriceDrop

logger = logging.getLogger(__name__)

#: Ліміти Telegram (Bot API, `sendPhoto.caption` і `sendMessage.text`).
CAPTION_LIMIT: Final = 1024
MESSAGE_LIMIT: Final = 4096

#: Час у сповіщенні — київський: сервіс український, а контейнери живуть у UTC.
#: Пакет `tzdata` у залежностях робить це незалежним від системних баз.
_KYIV: Final = "Europe/Kyiv"

#: Заголовок довший за це — майже напевно спам-простирадло; у сповіщенні від
#: нього користі немає, а місце в підписі до фото воно з'їдає.
_TITLE_LIMIT: Final = 150
_FILTER_NAME_LIMIT: Final = 80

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
_NBSP: Final = " "


@dataclass(frozen=True, slots=True)
class TelegramMessage:
    """Готове повідомлення: текст і, якщо є, картинка до нього."""

    text: str
    photo_url: str | None = None


def build_listing_message(
    listing: Listing,
    *,
    filter_name: str,
    photo_url: str | None = None,
    price_drop: PriceDrop | None = None,
) -> TelegramMessage:
    """Сповіщення про одне оголошення.

    `photo_url` передається окремо, а не береться з `listing.photos`: у async
    SQLAlchemy звернення до незавантаженого зв'язку — це не «трохи повільніше»,
    а виняток. Хто робить запит, той і вирішує, що підвантажив.

    `price_drop` перемикає повідомлення з «знайшли нове» на «подешевшало»:
    інша перша позначка й інший ціновий блок — було, стало, різниця. Решта
    рядків та сама, і це навмисно: людина читає той самий формат, а не два
    різні.
    """
    description = _shorten(listing.description, settings.telegram_description_max_chars)
    photo = _photo_url(photo_url)

    text = _render(listing, filter_name=filter_name, description=description, drop=price_drop)
    if photo is not None and len(text) > CAPTION_LIMIT:
        text = _render(listing, filter_name=filter_name, description=None, drop=price_drop)
    if photo is not None and len(text) > CAPTION_LIMIT:
        # Не влазить навіть без опису — картинка дорожча за повідомлення.
        photo = None
    if len(text) > MESSAGE_LIMIT:  # pragma: no cover — заголовок у 4 КБ
        text = _minimal(listing, drop=price_drop)
    return TelegramMessage(text=text, photo_url=photo)


def build_test_message() -> TelegramMessage:
    """Те, що надсилає `POST /channels/{id}/test`."""
    return TelegramMessage(
        text=(
            "✅ <b>Перевірка зв'язку</b>\n\n"
            "Це тестове повідомлення від OLX Monitor. "
            "Бачите його — отже, сповіщення про нові оголошення приходитимуть сюди."
        )
    )


# ──────────────────────────────── збірка ────────────────────────────────


def _render(
    listing: Listing, *, filter_name: str, description: str | None, drop: PriceDrop | None = None
) -> str:
    """Тіло повідомлення. Порядок рядків — від найважливішого до довідкового."""
    mark = "📉" if drop is not None else "🆕"
    lines = [f"{mark} <b>{_escape(_shorten(listing.title, _TITLE_LIMIT))}</b>", ""]
    lines.extend(_price_lines(listing, drop))

    location = _location(listing)
    if location:
        lines.append(f"📍 {_escape(location)}")

    seller = _seller(listing)
    if seller:
        lines.append(seller)

    published = _format_moment(listing.published_at)
    if published:
        lines.append(f"🕒 {_escape(published)}")

    lines.append(f"🔎 Фільтр: «{_escape(_shorten(filter_name, _FILTER_NAME_LIMIT))}»")

    if description:
        lines.extend(["", _escape(description)])

    lines.extend(["", f'<a href="{_escape_attr(listing.url)}">Відкрити на OLX</a>'])
    return "\n".join(lines)


def _minimal(listing: Listing, *, drop: PriceDrop | None = None) -> str:
    """Аварійний варіант: заголовок, ціна й посилання — і нічого більше.

    Ціна лишається навіть тут: у повідомленні про падіння вона і є весь сенс,
    а без неї «ціна впала» перетворюється на загадку.
    """
    mark = "📉" if drop is not None else "🆕"
    price = "\n".join(_price_lines(listing, drop))
    return (
        f"{mark} <b>{_escape(_shorten(listing.title, 60))}</b>\n\n"
        f"{price}\n\n"
        f'<a href="{_escape_attr(listing.url)}">Відкрити на OLX</a>'
    )


def _price_lines(listing: Listing, drop: PriceDrop | None) -> list[str]:
    """Ціновий блок: одна ціна для новинки, «було → стало» для падіння.

    Для падіння показуються ціни **з події**, а не поточна ціна оголошення:
    подія могла постояти в черзі, а обіцяти в повідомленні одне число і
    показувати інше — гірше, ніж запізнитися на хвилину.
    """
    if drop is None:
        return [f"💰 {_escape(format_price(listing))}"]
    was = _escape(format_amount(drop.was, drop.currency))
    now = _escape(format_amount(drop.now, drop.currency))
    amount = _escape(format_amount(drop.amount, drop.currency))
    return [
        f"💰 <s>{was}</s> → <b>{now}</b>",
        f"🔻 Дешевше на {amount} ({_format_percent(drop.percent)}%)",
    ]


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
    стало й різниця, — і жодна з них не лежить в оголошенні.
    """
    amount = _format_number(value)
    sign = _CURRENCY_SIGNS.get((currency or "").upper(), currency or "")
    return f"{amount}{_NBSP}{sign}".strip() if sign else amount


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
    grouped = f"{whole:,}".replace(",", _NBSP)
    remainder = abs(quantized - whole)
    if remainder == 0:
        return grouped
    return f"{grouped},{str(remainder).split('.')[1][:2].rstrip('0')}"


def _format_percent(value: Decimal) -> str:
    """`5.8` → «5,8», `25.0` → «25»: кома українська, зайвий нуль зайвий."""
    return f"{value.normalize():f}".replace(".", ",")


def _location(listing: Listing) -> str:
    """«Київ, Солом'янський» — місто й район, як просить формат сповіщення."""
    parts = [listing.city_name or listing.region_name, listing.district_name]
    return ", ".join(part for part in parts if part)


def _seller(listing: Listing) -> str | None:
    """Приватна особа чи компанія. `None` — OLX не сказав, і вигадувати нічого."""
    if listing.seller_is_business is None:
        return None
    return "🏢 Компанія" if listing.seller_is_business else "👤 Приватна особа"


def _format_moment(moment: datetime | None) -> str | None:
    """`datetime` → «13 серпня, 21:35» за київським часом."""
    if moment is None:
        return None
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    local = aware.astimezone(_timezone())
    return f"{local.day} {_MONTHS[local.month - 1]}, {local:%H:%M}"


def _timezone() -> ZoneInfo:
    try:
        return ZoneInfo(_KYIV)
    except ZoneInfoNotFoundError:  # pragma: no cover — у залежностях є tzdata
        logger.warning("Немає бази часових поясів — час у сповіщеннях буде за UTC")
        return ZoneInfo("UTC")


def _photo_url(template: str | None) -> str | None:
    """Шаблон CDN → готовий URL.

    У БД лежить саме шаблон із `{width}x{height}` (`docs/schema.md`);
    1000×1000 — розмір, перевірений розвідкою для Telegram.
    """
    if not template:
        return None
    return render_photo_url(template, DEFAULT_PHOTO_SIZE, DEFAULT_PHOTO_SIZE)


def _shorten(value: str | None, limit: int) -> str:
    """Обрізати по межі слова й додати «…», якщо різати довелося."""
    text = " ".join((value or "").split("\n")).strip()
    if len(text) <= limit:
        return text
    head = text[:limit].rsplit(" ", 1)[0] or text[:limit]
    return f"{head.rstrip(' ,.;:—-')}…"


def _escape(value: str) -> str:
    """Текст → безпечний HTML. Лапки не чіпаємо: у тексті вони мають лишитися."""
    return html.escape(value, quote=False)


def _escape_attr(value: str) -> str:
    """Значення атрибута `href` — тут лапки екранувати обов'язково."""
    return html.escape(value, quote=True)
