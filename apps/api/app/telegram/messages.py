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
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Final

from app.core.config import settings
from app.models import Listing
from app.notifications import ListingView, build_listing_view, shorten

#: Ліміти Telegram (Bot API, `sendPhoto.caption` і `sendMessage.text`).
CAPTION_LIMIT: Final = 1024
MESSAGE_LIMIT: Final = 4096


@dataclass(frozen=True, slots=True)
class TelegramMessage:
    """Готове повідомлення: текст і, якщо є, картинка до нього."""

    text: str
    photo_url: str | None = None


def build_listing_message(
    listing: Listing, *, filter_name: str, photo_url: str | None = None
) -> TelegramMessage:
    """Сповіщення про одне оголошення."""
    view = build_listing_view(
        listing,
        filter_name=filter_name,
        photo_url=photo_url,
        description_limit=settings.telegram_description_max_chars,
    )
    photo = view.photo_url

    text = _render(view, with_description=True)
    if photo is not None and len(text) > CAPTION_LIMIT:
        text = _render(view, with_description=False)
    if photo is not None and len(text) > CAPTION_LIMIT:
        # Не влазить навіть без опису — картинка дорожча за повідомлення.
        photo = None
    if len(text) > MESSAGE_LIMIT:  # pragma: no cover — заголовок у 4 КБ
        text = _minimal(view)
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


def _render(view: ListingView, *, with_description: bool) -> str:
    """Тіло повідомлення. Порядок рядків — від найважливішого до довідкового."""
    lines = [f"🆕 <b>{_escape(view.title)}</b>", ""]
    lines.append(f"💰 {_escape(view.price)}")

    if view.location:
        lines.append(f"📍 {_escape(view.location)}")

    if view.seller:
        lines.append(f"{'🏢' if view.seller_is_business else '👤'} {_escape(view.seller)}")

    if view.published:
        lines.append(f"🕒 {_escape(view.published)}")

    lines.append(f"🔎 Фільтр: «{_escape(view.filter_name)}»")

    if with_description and view.description:
        lines.extend(["", _escape(view.description)])

    lines.extend(["", f'<a href="{_escape_attr(view.url)}">Відкрити на OLX</a>'])
    return "\n".join(lines)


def _minimal(view: ListingView) -> str:
    """Аварійний варіант: заголовок і посилання, і нічого більше."""
    return (
        f"🆕 <b>{_escape(shorten(view.title, 60))}</b>\n\n"
        f'<a href="{_escape_attr(view.url)}">Відкрити на OLX</a>'
    )


#: Позначки продавця — суто телеграмна прикраса, тому й живуть тут.
_SELLER_ICONS: Final[dict[str, str]] = {"Компанія": "🏢", "Приватна особа": "👤"}


def _escape(value: str) -> str:
    """Текст → безпечний HTML. Лапки не чіпаємо: у тексті вони мають лишитися."""
    return html.escape(value, quote=False)


def _escape_attr(value: str) -> str:
    """Значення атрибута `href` — тут лапки екранувати обов'язково."""
    return html.escape(value, quote=True)
