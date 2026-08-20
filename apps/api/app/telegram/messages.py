"""Складання повідомлень для Telegram.

**Що показуємо** — не тут. Факти про оголошення (ціна з позначкою «договірна»,
місто й район, продавець, київський час) збирає спільний
`app/notifications/content.py`, і той самий набір бачить лист. Тут лишається
рівно те, чим Telegram відрізняється від пошти, — розмітка й ліміти.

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

**Джерело — той самий випадок різниці по суті.** Рядок про фільтр («🔎 Фільтр:
«Смартфони»») для стеження був би неправдою, тому в стеження свій рядок і своя
позначка («👁 Стеження»), а решта макета не змінюється жодним символом. Що саме
породило подію, повідомлення не вгадує за текстом назви: це приходить
машиночитно в `ListingView.source_kind`.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from app.core.config import settings
from app.models import Listing, NotificationSourceKind
from app.notifications import (
    ListingView,
    build_listing_view,
    format_amount,
    format_percent,
    shorten,
)

# ⚠️ Тільки для типів. Справжній імпорт `app.services.*` звідси замикає коло:
# `app.telegram` тягне цей модуль зі свого `__init__`, той — `app.services`,
# а `app.services.channels` імпортує `TelegramSender` із `app.telegram`, який
# на той момент ініціалізований лише наполовину. Ламається на процесі, який
# починає саме з `app.telegram` — тобто на боті (`python -m app.bot`), а не на
# API. Та й напрямок залежності тут зворотний: транспорт не має знати сервіси.
if TYPE_CHECKING:
    from app.services.price_drop import PriceDrop

#: Ліміти Telegram (Bot API, `sendPhoto.caption` і `sendMessage.text`).
CAPTION_LIMIT: Final = 1024
MESSAGE_LIMIT: Final = 4096


@dataclass(frozen=True, slots=True)
class TelegramMessage:
    """Готове повідомлення: текст і, якщо є, картинка до нього."""

    text: str
    photo_url: str | None = None


def build_listing_message(
    listing: Listing,
    *,
    source_name: str,
    source_kind: NotificationSourceKind,
    photo_url: str | None = None,
    price_drop: PriceDrop | None = None,
) -> TelegramMessage:
    """Сповіщення про одне оголошення.

    `price_drop` перемикає повідомлення з «знайшли нове» на «подешевшало»:
    інша перша позначка й інший ціновий блок — було, стало, різниця. Решта
    рядків та сама, і це навмисно: людина читає той самий формат, а не два
    різні.
    """
    view = build_listing_view(
        listing,
        source_name=source_name,
        source_kind=source_kind,
        photo_url=photo_url,
        description_limit=settings.telegram_description_max_chars,
    )
    photo = view.photo_url

    text = _render(view, with_description=True, drop=price_drop)
    if photo is not None and len(text) > CAPTION_LIMIT:
        text = _render(view, with_description=False, drop=price_drop)
    if photo is not None and len(text) > CAPTION_LIMIT:
        # Не влазить навіть без опису — картинка дорожча за повідомлення.
        photo = None
    if len(text) > MESSAGE_LIMIT:  # pragma: no cover — заголовок у 4 КБ
        text = _minimal(view, drop=price_drop)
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


def _render(view: ListingView, *, with_description: bool, drop: PriceDrop | None) -> str:
    """Тіло повідомлення. Порядок рядків — від найважливішого до довідкового."""
    lines = [f"{_mark(drop)} <b>{_escape(view.title)}</b>", ""]
    lines.extend(_price_lines(view, drop))

    if view.location:
        lines.append(f"📍 {_escape(view.location)}")

    if view.seller:
        lines.append(f"{'🏢' if view.seller_is_business else '👤'} {_escape(view.seller)}")

    if view.published:
        lines.append(f"🕒 {_escape(view.published)}")

    lines.append(_source_line(view))

    if with_description and view.description:
        lines.extend(["", _escape(view.description)])

    lines.extend(["", f'<a href="{_escape_attr(view.url)}">Відкрити на OLX</a>'])
    return "\n".join(lines)


def _minimal(view: ListingView, *, drop: PriceDrop | None) -> str:
    """Аварійний варіант: заголовок, ціна й посилання — і нічого більше.

    Ціна лишається навіть тут: у повідомленні про падіння вона і є весь сенс,
    а без неї «ціна впала» перетворюється на загадку.
    """
    price = "\n".join(_price_lines(view, drop))
    return (
        f"{_mark(drop)} <b>{_escape(shorten(view.title, 60))}</b>\n\n"
        f"{price}\n\n"
        f'<a href="{_escape_attr(view.url)}">Відкрити на OLX</a>'
    )


def _source_line(view: ListingView) -> str:
    """Звідки прийшло сповіщення — рядок, який у двох джерел різний.

    Для стеження рядок «🔎 Фільтр: «Смартфони»» був би просто неправдою:
    жодного фільтра там немає, є оголошення, яке людина обрала сама, і
    підставляти в шаблон фільтра його заголовок означало б показати те саме
    двічі — вгорі як заголовок, унизу як «фільтр».

    Це той самий принцип, що й у двох типів події (див. докстрінг модуля):
    різниця в макеті означає різницю по суті, а не інший шаблон під ті самі
    дані. Тому позначка й слово свої, а місце в повідомленні — те саме.
    """
    if view.source_kind is NotificationSourceKind.WATCH:
        return "👁 Стеження за оголошенням"
    return f"🔎 Фільтр: «{_escape(view.source_name)}»"


def _mark(drop: PriceDrop | None) -> str:
    """Перша позначка повідомлення — єдине, що видно ще до тексту."""
    return "📉" if drop is not None else "🆕"


def _price_lines(view: ListingView, drop: PriceDrop | None) -> list[str]:
    """Ціновий блок: одна ціна для новинки, «було → стало» для падіння.

    Для падіння показуються ціни **з події**, а не поточна ціна оголошення:
    подія могла постояти в черзі, а обіцяти в повідомленні одне число і
    показувати інше — гірше, ніж запізнитися на хвилину.
    """
    if drop is None:
        return [f"💰 {_escape(view.price)}"]
    was = _escape(format_amount(drop.was, drop.currency))
    now = _escape(format_amount(drop.now, drop.currency))
    amount = _escape(format_amount(drop.amount, drop.currency))
    return [
        f"💰 <s>{was}</s> → <b>{now}</b>",
        f"🔻 Дешевше на {amount} ({format_percent(drop.percent)}%)",
    ]


def _escape(value: str) -> str:
    """Текст → безпечний HTML. Лапки не чіпаємо: у тексті вони мають лишитися."""
    return html.escape(value, quote=False)


def _escape_attr(value: str) -> str:
    """Значення атрибута `href` — тут лапки екранувати обов'язково."""
    return html.escape(value, quote=True)
