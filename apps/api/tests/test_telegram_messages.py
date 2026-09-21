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

from app.core.config import settings
from app.models import Listing, NotificationSourceKind, NotificationType
from app.notifications import NBSP, PriceShift, format_grace_period
from app.services.price_drop import PriceDrop
from app.telegram import (
    CAPTION_LIMIT,
    MESSAGE_LIMIT,
    build_listing_message,
    build_test_message,
)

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
    assert settings.brand_name in message.text


# ─────────────────────── падіння ціни у фільтра ───────────────────────
#
# Подія фільтра, а не стеження: `price_drop` і `price_shift` — навмисно різні
# поля (`app/channels/base.py`), бо це різні події. Тести стоять тут ще й як
# зразок семантики: пошта й push повторюють саме її, і якщо Telegram від цього
# поїде — видно буде звідси.

#: Те саме падіння, що в живих даних хвилі 3 і в `app/services/price_drop.py`.
DROP = PriceDrop(was=Decimal("29500.00"), now=Decimal("27800.00"), currency="UAH")


def drop_message(drop: PriceDrop | None, **overrides: Any) -> Any:
    """Повідомлення про падіння ціни — так, як його складає канал."""
    return message_from_filter(
        make_listing(**overrides),
        source_name="iPhone у Києві",
        event_type=NotificationType.PRICE_DROP,
        price_drop=drop,
    )


def test_filter_price_drop_shows_both_prices_and_the_difference() -> None:
    """Ціни — з події, а не з оголошення: воно могло подешевшати ще раз у черзі."""
    message = drop_message(DROP, price=Decimal("26000.00"))

    assert "📉" in message.text
    assert f"29{NBSP}500{NBSP}грн" in message.text
    assert f"27{NBSP}800{NBSP}грн" in message.text
    assert f"Дешевше на 1{NBSP}700{NBSP}грн (5,8%)" in message.text
    # Поточна ціна оголошення в повідомленні не з'являється взагалі.
    assert f"26{NBSP}000" not in message.text
    assert "🆕" not in message.text


def test_filter_price_drop_needs_no_subtitle() -> None:
    """Про подію кажуть позначка й ціновий блок — другий підпис був би повтором.

    Це і є та семантика, яку повторюють пошта й push: `event_title()` віддає
    для `price_drop` `None` навмисно (`app/notifications/events.py`), тож
    міняти цього помічника задача 703 не мала жодної потреби.
    """
    message = drop_message(DROP)

    assert "Ціна впала" not in message.text
    assert "Ціна змінилася" not in message.text


def test_filter_price_drop_keeps_the_rest_of_the_layout_untouched() -> None:
    """Різниця між подіями має означати різницю по суті, а не інший шаблон."""
    message = drop_message(DROP)

    for line in ("📍 Київ, Солом'янський", "👤 Приватна особа", "🕒 13 серпня", "Відкрити на OLX"):
        assert line in message.text
    assert "🔎 Фільтр: «iPhone у Києві»" in message.text


def test_unreadable_drop_key_still_delivers_a_message() -> None:
    """Ключ не прочитався — не привід не доставити (`delivery._price_drop()`)."""
    message = drop_message(None)

    assert f"💰 25{NBSP}000{NBSP}грн" in message.text
    assert "Дешевше" not in message.text


# ─────────────────────────── події стеження ───────────────────────────
#
# Чотири типи подій, і на кожен — що саме повідомлення каже і чого в ньому
# НЕМАЄ. Друге не менш важливе: «оголошення знято» з позначкою 🆕 і поточною
# ціною — це рівно та брехня, проти якої ці тести й стоять.


def watch_message(event_type: NotificationType, key: str | None = None, **overrides: Any) -> Any:
    """Повідомлення про подію стеження — так, як його складає канал."""
    listing = make_listing(**overrides)
    return build_listing_message(
        listing,
        source_name=listing.title,
        source_kind=NotificationSourceKind.WATCH,
        event_type=event_type,
        price_shift=PriceShift.parse(key) if key is not None else None,
    )


def test_price_drop_in_a_watch_shows_both_prices_and_the_difference() -> None:
    """Ціни — з події, а не з оголошення: воно могло змінитися ще раз у черзі."""
    message = watch_message(
        NotificationType.PRICE_CHANGE, "29500.00→27800.00 UAH", price=Decimal("26000.00")
    )

    assert "📉" in message.text
    assert "Ціна впала" in message.text
    assert f"29{NBSP}500{NBSP}грн" in message.text
    assert f"27{NBSP}800{NBSP}грн" in message.text
    assert f"Дешевше на 1{NBSP}700{NBSP}грн (5,8%)" in message.text
    # Поточна ціна оголошення в повідомленні не з'являється взагалі.
    assert f"26{NBSP}000" not in message.text
    assert "🆕" not in message.text


def test_price_rise_says_it_got_more_expensive() -> None:
    """Подорожчання — теж подія, і воно не має вдавати знижку."""
    message = watch_message(NotificationType.PRICE_CHANGE, "27800.00→29500.00 UAH")

    assert "📈" in message.text
    assert "Ціна зросла" in message.text
    assert f"Дорожче на 1{NBSP}700{NBSP}грн (6,1%)" in message.text
    assert "Дешевше" not in message.text
    assert "📉" not in message.text


def test_currency_change_shows_both_sides_without_inventing_a_difference() -> None:
    """500 USD → 500 UAH: різниці немає, бо порівнювати нема чого."""
    message = watch_message(NotificationType.PRICE_CHANGE, "500.00 USD→500.00 UAH")

    assert f"500{NBSP}$" in message.text
    assert f"500{NBSP}грн" in message.text
    assert "Дешевше" not in message.text
    assert "Дорожче" not in message.text


def test_content_change_marks_the_edit_and_keeps_the_current_price() -> None:
    """Ціна лишається поточною: змінився опис, а не вона."""
    message = watch_message(NotificationType.CONTENT_CHANGE)

    assert "Опис змінено" in message.text
    assert f"25{NBSP}000{NBSP}грн" in message.text
    # Ні цінового «було → стало», ні позначки новинки.
    assert "→" not in message.text
    assert "🆕" not in message.text


def test_removed_listing_promises_that_checks_continue() -> None:
    """🔴 Головне тут — тривалість відстрочки: без неї людина вирішить, що зламалось.

    Число береться з `format_grace_period()`, а не пишеться в тест руками:
    відстрочку міняють у конфізі, і тест не має падати від кожної такої зміни.
    """
    message = watch_message(NotificationType.LISTING_REMOVED)

    assert "Оголошення знято" in message.text
    assert format_grace_period() in message.text
    assert "повернеться" in message.text
    # Найголовніше: це не «знайшли нове».
    assert "🆕" not in message.text
    assert "Знайдено нове" not in message.text


def test_restored_listing_shows_the_current_price() -> None:
    """Ціна могла змінитися, поки оголошення було відсутнє."""
    message = watch_message(NotificationType.LISTING_RESTORED, price=Decimal("24000.00"))

    assert "Оголошення повернулося" in message.text
    assert f"24{NBSP}000{NBSP}грн" in message.text
    assert "🆕" not in message.text
    # Про відстрочку тут не пишемо: оголошення вже повернулося.
    assert "24 години" not in message.text


def test_watch_events_keep_the_rest_of_the_layout_untouched() -> None:
    """Решта макета — місце, продавець, час, посилання — не змінюється.

    Різниця між подіями має означати різницю по суті, а не інший шаблон.
    """
    listing = make_listing()
    common = ["📍 Київ, Солом'янський", "👤 Приватна особа", "🕒 13 серпня", "Відкрити на OLX"]

    for event_type in (
        NotificationType.CONTENT_CHANGE,
        NotificationType.LISTING_REMOVED,
        NotificationType.LISTING_RESTORED,
    ):
        message = build_listing_message(
            listing,
            source_name=listing.title,
            source_kind=NotificationSourceKind.WATCH,
            event_type=event_type,
        )
        for line in common:
            assert line in message.text


def test_unreadable_price_key_still_delivers_a_message() -> None:
    """Нечитабельний ключ — не привід не доставити (як у `delivery._price_drop()`)."""
    message = watch_message(NotificationType.PRICE_CHANGE, "зовсім не ключ")

    assert message.text
    # Загальний вигляд: поточна ціна оголошення й нейтральний підпис.
    assert "Ціна змінилася" in message.text
    assert f"25{NBSP}000{NBSP}грн" in message.text
    assert "Дешевше" not in message.text


def test_watch_event_caption_fits_the_telegram_limit() -> None:
    """Підпис до фото — 1024 символи; довший Telegram просто не прийме."""
    message = build_listing_message(
        make_listing(title="Дуже довгий заголовок " * 20, description="опис. " * 300),
        source_name="Ф" * 200,
        source_kind=NotificationSourceKind.WATCH,
        photo_url=PHOTO_TEMPLATE,
        event_type=NotificationType.LISTING_REMOVED,
    )

    assert message.photo_url is not None
    assert len(message.text) <= CAPTION_LIMIT
    # Обрізання не має з'їдати сам сенс події.
    assert "Оголошення знято" in message.text


def test_watch_event_message_without_photo_fits_its_own_limit() -> None:
    message = build_listing_message(
        make_listing(title="Заголовок " * 40, description="опис. " * 500),
        source_name="Стеження",
        source_kind=NotificationSourceKind.WATCH,
        event_type=NotificationType.PRICE_CHANGE,
        price_shift=PriceShift.parse("29500.00→27800.00 UAH"),
    )

    assert len(message.text) <= MESSAGE_LIMIT


def test_event_title_is_escaped_like_everything_else() -> None:
    """Заголовок оголошення поруч із підписом події — обидва екрануються."""
    message = watch_message(NotificationType.LISTING_REMOVED, title="Xiaomi <Note 12> & чохол")

    assert "&lt;Note 12&gt;" in message.text
    assert "<Note" not in message.text
