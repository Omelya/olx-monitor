"""Формат повідомлення про оголошення.

Головне, що тут доводиться, — повідомлення не ламається на реальних даних OLX:
заголовки з `<`, `&` і `_`, оголошення без ціни, без фото й без дати, описи
довші за ліміт підпису Telegram. Кожен із цих випадків у продакшні означає не
«трохи некрасиво», а `can't parse entities` — тобто сповіщення, яке не дійшло.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.models import Listing, NotificationSourceKind
from app.telegram import CAPTION_LIMIT, MESSAGE_LIMIT, build_listing_message, build_test_message

PHOTO_TEMPLATE = "https://ireland.apollo.olxcdn.com:443/v1/files/abc-UA/image;s={width}x{height}"


def make_listing(**overrides: Any) -> Listing:
    """Оголошення в пам'яті — без БД: форматування про неї нічого не знає."""
    values: dict[str, Any] = {
        "id": 1,
        "olx_id": 930202706,
        "url": "https://www.olx.ua/d/uk/obyavlenie/iphone-15-ID123.html",
        "title": "iPhone 15 Pro 256GB",
        "description": "Продам терміново\nстан 5 з 5",
        "price": Decimal("25000.00"),
        "currency": "UAH",
        "published_at": datetime(2026, 8, 13, 18, 35, tzinfo=UTC),
        "city_name": "Київ",
        "district_name": "Солом'янський",
        "region_name": "Київська область",
        "seller_is_business": False,
        "raw": {},
    }
    values.update(overrides)
    return Listing(**values)


def message_from_filter(listing: Listing, **overrides: Any) -> Any:
    """Повідомлення про знахідку фільтра — так, як його складає канал.

    Джерел у події два, і `source_kind` у `build_listing_message` навмисно без
    типового значення: канал має сказати, звідки прийшла подія, а не покластися
    на «зазвичай це фільтр». Тестам фільтрів це повторювати щоразу нема потреби
    — про стеження є свої, окремі.
    """
    return build_listing_message(listing, source_kind=NotificationSourceKind.FILTER, **overrides)


def negotiable_raw(*, negotiable: bool = True) -> dict[str, Any]:
    """Сире тіло OLX, у якому лежить позначка «договірна» (§8.2)."""
    return {
        "params": [
            {
                "key": "price",
                "value": {"value": 25000, "currency": "UAH", "negotiable": negotiable},
            }
        ]
    }


# ────────────────────────────── екранування ──────────────────────────────


def test_title_with_html_specials_is_escaped() -> None:
    """Заголовок з `<`, `>` і `&` не має ламати розмітку — інакше 400 від Telegram."""
    listing = make_listing(title="Xiaomi <Note 12> & чохол > usb_cable")

    message = message_from_filter(listing, source_name="Смартфони")

    assert "&lt;Note 12&gt;" in message.text
    assert "&amp; чохол &gt;" in message.text
    # Сирих кутових дужок лишаються тільки наші власні теги.
    assert "<Note" not in message.text
    # Підкреслення в HTML-режимі екранувати не треба — і воно має лишитися як є.
    assert "usb_cable" in message.text


def test_source_name_is_escaped_too() -> None:
    """Назву фільтра пише сам користувач — довіряти їй не можна."""
    message = message_from_filter(make_listing(), source_name="ціна < 5000 & новий")

    assert "ціна &lt; 5000 &amp; новий" in message.text


def test_link_is_a_real_anchor() -> None:
    listing = make_listing(url="https://www.olx.ua/d/uk/obyavlenie/test-ID1.html?a=1&b=2")

    message = message_from_filter(listing, source_name="Фільтр")

    assert '<a href="https://www.olx.ua/d/uk/obyavlenie/test-ID1.html?a=1&amp;b=2">' in message.text


# ──────────────────────────────── ціна ────────────────────────────────


def test_price_is_grouped_and_signed() -> None:
    message = message_from_filter(make_listing(), source_name="Фільтр")

    assert "25 000 грн" in message.text
    assert "договірна" not in message.text


def test_negotiable_price_is_marked() -> None:
    """Позначка лежить лише в `listings.raw` — окремої колонки під неї немає."""
    listing = make_listing(raw=negotiable_raw())

    message = message_from_filter(listing, source_name="Фільтр")

    assert "25 000 грн · договірна" in message.text


def test_listing_without_price_says_so() -> None:
    """Вакансії й «віддам даром» приходять без ціни — це не збій."""
    listing = make_listing(price=None, currency=None)

    message = message_from_filter(listing, source_name="Фільтр")

    assert "Ціна не вказана" in message.text


def test_fractional_price_keeps_kopecks() -> None:
    listing = make_listing(price=Decimal("4500.50"), currency="USD")

    message = message_from_filter(listing, source_name="Фільтр")

    assert "4 500,5 $" in message.text


# ───────────────────────────── решта полів ─────────────────────────────


def test_message_has_everything_the_format_requires() -> None:
    """Заголовок, ціна, місто й район, тип продавця, час, посилання, фільтр."""
    message = message_from_filter(
        make_listing(), source_name="iPhone 15 у Києві", photo_url=PHOTO_TEMPLATE
    )

    assert "iPhone 15 Pro 256GB" in message.text
    assert "Київ, Солом'янський" in message.text
    assert "Приватна особа" in message.text
    # Київський час: 18:35 UTC влітку — це 21:35.
    assert "13 серпня, 21:35" in message.text
    assert "Фільтр: «iPhone 15 у Києві»" in message.text
    assert "Відкрити на OLX" in message.text


def test_business_seller_is_labelled_as_company() -> None:
    message = message_from_filter(make_listing(seller_is_business=True), source_name="Фільтр")

    assert "Компанія" in message.text
    assert "Приватна особа" not in message.text


def test_unknown_seller_type_adds_no_line() -> None:
    """OLX не сказав — не вигадуємо."""
    message = message_from_filter(make_listing(seller_is_business=None), source_name="Фільтр")

    assert "Компанія" not in message.text
    assert "Приватна особа" not in message.text


def test_city_falls_back_to_region() -> None:
    listing = make_listing(city_name=None, district_name=None)

    message = message_from_filter(listing, source_name="Фільтр")

    assert "Київська область" in message.text


def test_listing_without_date_skips_the_time_line() -> None:
    message = message_from_filter(make_listing(published_at=None), source_name="Фільтр")

    assert "🕒" not in message.text


# ──────────────────────────────── джерело ────────────────────────────────


def test_watch_gets_its_own_line_instead_of_the_filter_one() -> None:
    """Стеження — не фільтр, і рядок про фільтр у ньому був би просто неправдою."""
    message = build_listing_message(
        make_listing(),
        source_name="iPhone 15 Pro 256GB",
        source_kind=NotificationSourceKind.WATCH,
    )

    assert "👁 Стеження за оголошенням" in message.text
    assert "Фільтр" not in message.text


def test_watch_message_keeps_the_rest_of_the_layout() -> None:
    """Різниця між джерелами — рівно один рядок, а не інший шаблон."""
    listing = make_listing()

    from_filter = message_from_filter(listing, source_name="Смартфони")
    from_watch = build_listing_message(
        listing, source_name=listing.title, source_kind=NotificationSourceKind.WATCH
    )

    def without_source(text: str) -> list[str]:
        return [
            line for line in text.split("\n") if "Фільтр" not in line and "Стеження" not in line
        ]

    assert without_source(from_filter.text) == without_source(from_watch.text)


def test_watch_does_not_repeat_the_listing_title_as_a_source() -> None:
    """Назва джерела стеження — це заголовок, і вдруге його показувати нема за що."""
    listing = make_listing(title="iPhone 15 Pro 256GB")

    message = build_listing_message(
        listing, source_name=listing.title, source_kind=NotificationSourceKind.WATCH
    )

    assert message.text.count("iPhone 15 Pro 256GB") == 1


# ──────────────────────────────── фото ────────────────────────────────


def test_photo_template_is_resolved_to_a_thousand_pixels() -> None:
    """У БД лежить шаблон `{width}x{height}`, у Telegram має піти готовий URL."""
    message = message_from_filter(make_listing(), source_name="Фільтр", photo_url=PHOTO_TEMPLATE)

    assert message.photo_url == (
        "https://ireland.apollo.olxcdn.com:443/v1/files/abc-UA/image;s=1000x1000"
    )


def test_listing_without_photo_is_a_plain_message() -> None:
    message = message_from_filter(make_listing(), source_name="Фільтр")

    assert message.photo_url is None
    assert message.text


# ──────────────────────────────── довжина ────────────────────────────────


def test_long_description_is_trimmed() -> None:
    listing = make_listing(description="Дуже детальний опис. " * 200)

    message = message_from_filter(listing, source_name="Фільтр")

    assert message.text.endswith("</a>")
    assert "…" in message.text
    assert len(message.text) < MESSAGE_LIMIT


def test_caption_with_photo_fits_the_telegram_limit() -> None:
    """Підпис до фото — 1024 символи; довший Telegram просто не прийме."""
    listing = make_listing(title="Дуже довгий заголовок " * 20, description="опис. " * 300)

    message = message_from_filter(listing, source_name="Ф" * 200, photo_url=PHOTO_TEMPLATE)

    assert message.photo_url is not None
    assert len(message.text) <= CAPTION_LIMIT


def test_message_without_photo_fits_its_own_limit() -> None:
    listing = make_listing(title="Заголовок " * 40, description="опис. " * 500)

    message = message_from_filter(listing, source_name="Фільтр")

    assert len(message.text) <= MESSAGE_LIMIT


# ─────────────────────────── тестове повідомлення ───────────────────────────


def test_test_message_is_plain_text() -> None:
    message = build_test_message()

    assert message.photo_url is None
    assert "OLX Monitor" in message.text
