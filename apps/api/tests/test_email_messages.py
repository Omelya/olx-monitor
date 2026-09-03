"""Формат листа.

Головне, що тут доводиться, — три речі, кожна з яких у продакшні означає не
«трохи негарно», а «лист не побачать»:

* **обидві частини на місці й непорожні.** Лист без `text/plain` фільтри
  вважають ознакою масової розсилки й кладуть у спам;
* **розмітка не ламається на реальних даних OLX.** Заголовки з `<`, `&` і
  лапками, оголошення без ціни, без фото, без дати;
* **посилання «відписатися» є в кожному листі** — і в HTML, і в тексті, і в
  заголовку `List-Unsubscribe`. Без нього люди тиснуть «спам», а це найдорожчий
  сигнал із можливих.
"""

from __future__ import annotations

import email
import email.policy
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from app.core.config import settings
from app.mail import (
    PHOTO_SIZE,
    LetterEvent,
    build_confirmation_email,
    build_digest_email,
    build_listing_email,
    build_mime,
    build_test_email,
)
from app.models import Listing, NotificationSourceKind, NotificationType
from app.notifications import (
    NBSP,
    SOURCE_NAME_LIMIT,
    TITLE_LIMIT,
    PriceShift,
    build_listing_view,
    format_grace_period,
)
from app.services.price_drop import PriceDrop

PHOTO_TEMPLATE = "https://ireland.apollo.olxcdn.com:443/v1/files/abc-UA/image;s={width}x{height}"
UNSUBSCRIBE = "https://olx-monitor.example/email/unsubscribe?token=abc123"
ADDRESS = "vlad@example.com"

#: Ціна з нерозривними пробілами — рівно так її складає
#: `app/notifications/content.py`, і саме такою вона має доїхати в лист.
PRICE = f"25{NBSP}000{NBSP}грн"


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


def watch_email(**overrides: Any) -> Any:
    """Той самий лист, але про стеження — джерело друге з двох."""
    listing = make_listing(**overrides)
    view = build_listing_view(
        listing,
        source_name=listing.title,
        source_kind=NotificationSourceKind.WATCH,
        photo_url=PHOTO_TEMPLATE,
        description_limit=400,
        photo_size=PHOTO_SIZE,
    )
    return build_listing_email(ADDRESS, view, unsubscribe_url=UNSUBSCRIBE)


def listing_email(photo: str | None = PHOTO_TEMPLATE, **overrides: Any) -> Any:
    """Лист рівно так, як його складає канал (`app/channels/email.py`)."""
    view = build_listing_view(
        make_listing(**overrides),
        source_name="iPhone у Києві",
        source_kind=NotificationSourceKind.FILTER,
        photo_url=photo,
        description_limit=400,
        photo_size=PHOTO_SIZE,
    )
    return build_listing_email(ADDRESS, view, unsubscribe_url=UNSUBSCRIBE)


# ──────────────────────────── дві частини листа ────────────────────────────


def test_letter_has_both_parts_filled() -> None:
    """Без текстової частини лист падає в спам — вона не «якщо буде час»."""
    message = listing_email()

    assert message.html.strip()
    assert message.text.strip()
    assert "<html" in message.html
    assert "<" not in message.text


def test_mime_is_multipart_alternative_with_text_first() -> None:
    """У `multipart/alternative` останньою йде та частина, яку покаже клієнт."""
    payload = build_mime(listing_email(), sender="OLX Monitor <bot@example.com>")

    assert payload.get_content_type() == "multipart/alternative"
    subtypes = [part.get_content_subtype() for part in payload.iter_parts()]
    assert subtypes == ["plain", "html"]
    assert payload["To"] == ADDRESS
    assert payload["From"] == "OLX Monitor <bot@example.com>"
    assert payload["Message-ID"]


def test_sender_without_display_name_is_accepted() -> None:
    """`EMAIL_FROM` буває і голою адресою — це валідний заголовок."""
    payload = build_mime(listing_email(), sender="bot@example.com")

    assert payload["From"] == "bot@example.com"


# ──────────────────────────────── вміст ────────────────────────────────


def test_letter_shows_everything_the_notification_promises() -> None:
    message = listing_email()

    for part in (message.html, message.text):
        assert "iPhone 15 Pro 256GB" in part
        assert PRICE in part
        assert "Київ, Солом'янський" in part
        assert "Приватна особа" in part
        assert "iPhone у Києві" in part
        assert "https://www.olx.ua/d/uk/obyavlenie/iphone-15-ID123.html" in part
    # Фото — тільки в HTML: у текстовій частині картинці взятися нізвідки.
    assert "s=600x600" in message.html
    assert "olxcdn" not in message.text


def test_subject_carries_title_and_price() -> None:
    """У списку листів видно саме тему — вона має відповідати на «що і почім»."""
    assert listing_email().subject == f"iPhone 15 Pro 256GB — {PRICE}"


def test_negotiable_price_is_marked() -> None:
    """Позначка лежить лише в `listings.raw` — окремої колонки під неї немає."""
    raw = {"params": [{"key": "price", "value": {"negotiable": True}}]}

    message = listing_email(raw=raw)

    assert f"{PRICE} · договірна" in message.text


def test_listing_without_price_says_so() -> None:
    """«Віддам даром» і вакансії приходять без ціни — це не збій."""
    message = listing_email(price=None, currency=None)

    assert "Ціна не вказана" in message.text
    assert "Ціна не вказана" in message.html
    assert message.subject.endswith("Ціна не вказана")


def test_listing_without_photo_has_no_empty_frame() -> None:
    message = listing_email(photo=None)

    assert "<img" not in message.html
    assert message.text.strip()


def test_listing_without_optional_fields_skips_those_lines() -> None:
    """Немає району, продавця й дати — рядків просто немає, а не «—»."""
    message = listing_email(
        district_name=None,
        city_name=None,
        region_name=None,
        seller_is_business=None,
        published_at=None,
    )

    assert "Місце:" not in message.text
    assert "Продавець:" not in message.text
    assert "Опубліковано:" not in message.text
    assert "Ціна:" in message.text


def test_dangerous_characters_are_escaped_in_html() -> None:
    """Заголовки OLX повні `<`, `>` і `&` — без екранування лист стає битим."""
    message = listing_email(title="Xiaomi <Note 12> & чохол")

    assert "&lt;Note 12&gt; &amp; чохол" in message.html
    assert "<Note 12>" not in message.html
    # У текстовій частині екранування зайве й тільки заважало б читати.
    assert "Xiaomi <Note 12> & чохол" in message.text


def test_quotes_in_url_cannot_break_out_of_the_attribute() -> None:
    message = listing_email(url='https://olx.ua/x?a="><script>alert(1)</script>')

    assert "<script>" not in message.html
    assert "&quot;&gt;&lt;script&gt;" in message.html


def test_long_description_is_shortened() -> None:
    message = listing_email(description="дуже довгий опис " * 100)

    assert "…" in message.text


# ───────────────────────────── відписка ─────────────────────────────


def test_every_letter_carries_an_unsubscribe_link() -> None:
    """Вимога і законодавства, і доставлюваності — тому в усіх трьох місцях."""
    for message in (listing_email(), build_test_email(ADDRESS, unsubscribe_url=UNSUBSCRIBE)):
        assert UNSUBSCRIBE in message.html
        assert UNSUBSCRIBE in message.text
        assert message.headers["List-Unsubscribe"] == f"<{UNSUBSCRIBE}>"


def test_unsubscribe_header_survives_mime_assembly() -> None:
    payload = build_mime(listing_email(), sender="bot@example.com")

    assert payload["List-Unsubscribe"] == f"<{UNSUBSCRIBE}>"
    # RFC 8058 не обіцяємо: за посиланням відкривається сторінка з кнопкою.
    assert payload["List-Unsubscribe-Post"] is None


# ─────────────────────────── джерело сповіщення ───────────────────────────


def test_filter_letter_names_the_filter() -> None:
    message = listing_email()

    assert "Фільтр" in message.html
    assert "«iPhone у Києві»" in message.html
    assert "Фільтр: «iPhone у Києві»" in message.text


def test_watch_letter_says_watch_instead_of_filter() -> None:
    """Стеження — не фільтр: рядок про фільтр у такому листі був би неправдою."""
    message = watch_email()

    assert "Стеження за оголошенням" in message.html
    assert "Стеження за оголошенням" in message.text
    assert "Фільтр" not in message.html
    assert "Фільтр" not in message.text


# ─────────────────────────── лист підтвердження ───────────────────────────


def test_confirmation_letter_has_the_link_and_no_unsubscribe() -> None:
    """Єдиний лист на непідтверджену адресу: тільки підтвердження, і нічого більше."""
    url = "https://olx-monitor.example/email/confirm?token=xyz"

    message = build_confirmation_email(ADDRESS, confirm_url=url, ttl_hours=24)

    assert message.to == ADDRESS
    assert url in message.html
    assert url in message.text
    assert "24 години" in message.text
    assert ADDRESS in message.html
    assert message.headers == {}
    assert "відписатися" not in message.text.lower()


def test_confirmation_letter_escapes_the_address() -> None:
    message = build_confirmation_email(
        "a<b>@example.com", confirm_url="https://x/confirm?token=1", ttl_hours=1
    )

    assert "a&lt;b&gt;@example.com" in message.html
    assert "1 годину" in message.text


# ─────────────────────────── події стеження ───────────────────────────
#
# Чотири типи подій, і на кожен — що лист каже і чого в ньому НЕМАЄ. Плюс
# наскрізна вимога каналу: HTML і текстова частина мають збігатися за змістом,
# інакше вони розійдуться рівно в того клієнта, який показує текст.


def watch_event_email(
    event_type: NotificationType, key: str | None = None, **overrides: Any
) -> Any:
    """Лист про подію стеження — так, як його складає канал."""
    listing = make_listing(**overrides)
    view = build_listing_view(
        listing,
        source_name=listing.title,
        source_kind=NotificationSourceKind.WATCH,
        photo_url=PHOTO_TEMPLATE,
        description_limit=400,
        photo_size=PHOTO_SIZE,
    )
    return build_listing_email(
        ADDRESS,
        view,
        unsubscribe_url=UNSUBSCRIBE,
        event_type=event_type,
        price_shift=PriceShift.parse(key) if key is not None else None,
    )


def test_price_drop_letter_shows_both_prices_from_the_event() -> None:
    """Ціни — з події, а не з оголошення: воно могло змінитися ще раз у черзі."""
    message = watch_event_email(
        NotificationType.PRICE_CHANGE, "29500.00→27800.00 UAH", price=Decimal("26000.00")
    )

    for part in (message.html, message.text):
        assert "Ціна впала" in part
        assert f"29{NBSP}500{NBSP}грн" in part
        assert f"27{NBSP}800{NBSP}грн" in part
        assert "дешевше" in part
        # Поточної ціни оголошення в листі немає взагалі.
        assert f"26{NBSP}000" not in part


def test_price_rise_letter_says_it_got_more_expensive() -> None:
    message = watch_event_email(NotificationType.PRICE_CHANGE, "27800.00→29500.00 UAH")

    for part in (message.html, message.text):
        assert "Ціна зросла" in part
        assert "дорожче" in part
        assert "дешевше" not in part


def test_currency_change_letter_invents_no_difference() -> None:
    message = watch_event_email(NotificationType.PRICE_CHANGE, "500.00 USD→500.00 UAH")

    for part in (message.html, message.text):
        assert "іншій валюті" in part
        assert "дешевше" not in part
        assert "дорожче" not in part


def test_content_change_letter_marks_the_edit_and_keeps_the_price() -> None:
    """Ціна лишається поточною: змінився опис, а не вона."""
    message = watch_event_email(NotificationType.CONTENT_CHANGE)

    for part in (message.html, message.text):
        assert "Опис змінено" in part
        assert PRICE in part
        assert "→" not in part


def test_removed_letter_promises_that_checks_continue() -> None:
    """🔴 Головне — тривалість відстрочки, і в обох частинах листа.

    Звіряємося з `format_grace_period()`, а не з написаним руками числом:
    відстрочку міняють у конфізі, і тест не має падати від кожної такої зміни.
    """
    message = watch_event_email(NotificationType.LISTING_REMOVED)

    for part in (message.html, message.text):
        assert "Оголошення знято" in part
        assert format_grace_period() in part
        assert "повернеться" in part
    assert "Нове оголошення" not in message.html


def test_restored_letter_shows_the_current_price() -> None:
    message = watch_event_email(NotificationType.LISTING_RESTORED, price=Decimal("24000.00"))

    for part in (message.html, message.text):
        assert "Оголошення повернулося" in part
        assert f"24{NBSP}000{NBSP}грн" in part
        # Оголошення вже повернулося — про відстрочку писати нема чого.
        assert format_grace_period() not in part


def test_watch_event_subject_leads_with_what_happened() -> None:
    """У списку листів рядок обрізається — головне має бути на початку."""
    assert watch_event_email(NotificationType.LISTING_REMOVED).subject.startswith(
        "Оголошення знято:"
    )
    assert watch_event_email(
        NotificationType.PRICE_CHANGE, "29500.00→27800.00 UAH"
    ).subject.startswith("Ціна впала:")


def test_new_listing_subject_is_untouched_by_this_task() -> None:
    """Макет «знайшли нове» не змінюється — тема лишається такою ж."""
    assert listing_email().subject == f"iPhone 15 Pro 256GB — {PRICE}"


def test_watch_event_letter_keeps_both_parts_and_the_unsubscribe_link() -> None:
    """Вимоги каналу не скасовуються подією: обидві частини й відписка на місці."""
    message = watch_event_email(NotificationType.LISTING_REMOVED)

    assert message.html.strip()
    assert message.text.strip()
    assert "<" not in message.text
    assert UNSUBSCRIBE in message.html
    assert UNSUBSCRIBE in message.text


def test_unreadable_price_key_still_produces_a_letter() -> None:
    """Нечитабельний ключ — не привід не доставити."""
    message = watch_event_email(NotificationType.PRICE_CHANGE, "зовсім не ключ")

    for part in (message.html, message.text):
        assert "Ціна змінилася" in part
        assert PRICE in part
        assert "дешевше" not in part


# ─────────────────────── падіння ціни у фільтра ───────────────────────
#
# Інша подія, ніж «ціна змінилася» вище: там стеження й напрямок у будь-який
# бік, тут фільтр із порогами проти спаму (`app/services/price_drop.py`). Поля
# в події теж різні (`app/channels/base.py`) — а от «було → стало» лист має
# показати в обох випадках, рівно як Telegram і push.

#: Те саме падіння, що в тестах Telegram, — щоб різницю між каналами було видно.
DROP = PriceDrop(was=Decimal("29500.00"), now=Decimal("27800.00"), currency="UAH")


def drop_email(drop: PriceDrop | None, **overrides: Any) -> Any:
    """Лист про падіння ціни — так, як його складає канал."""
    view = build_listing_view(
        make_listing(**overrides),
        source_name="iPhone у Києві",
        source_kind=NotificationSourceKind.FILTER,
        photo_url=PHOTO_TEMPLATE,
        description_limit=400,
        photo_size=PHOTO_SIZE,
    )
    return build_listing_email(
        ADDRESS,
        view,
        unsubscribe_url=UNSUBSCRIBE,
        event_type=NotificationType.PRICE_DROP,
        price_drop=drop,
    )


def test_filter_price_drop_letter_shows_both_prices_from_the_event() -> None:
    """Ціни — з події, а не з оголошення: воно могло подешевшати ще раз у черзі."""
    message = drop_email(DROP, price=Decimal("26000.00"))

    for part in (message.html, message.text):
        assert f"29{NBSP}500{NBSP}грн" in part
        assert f"27{NBSP}800{NBSP}грн" in part
        assert f"дешевше на 1{NBSP}700{NBSP}грн, 5,8%" in part
        # Поточної ціни оголошення в листі немає взагалі.
        assert f"26{NBSP}000" not in part


def test_filter_price_drop_letter_needs_no_subtitle() -> None:
    """Те саме рішення, що в Telegram: про подію каже ціна, а не другий підпис."""
    message = drop_email(DROP)

    for part in (message.html, message.text):
        assert "Ціна впала" not in part
        assert "Ціна змінилася" not in part


def test_filter_price_drop_subject_carries_both_prices() -> None:
    """Підпису в цієї події немає, тож у списку листів її розрізняє сама ціна.

    Без цього лист про знижку не відрізнявся б від листа про новинку жодним
    символом — тоді як Telegram показує 📉, а push стрілку в тілі.
    """
    pair = f"29{NBSP}500{NBSP}грн → 27{NBSP}800{NBSP}грн"

    assert drop_email(DROP).subject == f"iPhone 15 Pro 256GB — {pair}"


def test_filter_price_drop_letter_keeps_the_rest_of_the_table_and_both_parts() -> None:
    """Вимоги каналу подія не скасовує, а решта таблиці не змінюється."""
    message = drop_email(DROP)

    for part in (message.html, message.text):
        assert "Київ, Солом'янський" in part
        assert "Приватна особа" in part
        assert "«iPhone у Києві»" in part
    assert message.html.strip()
    assert message.text.strip()
    assert UNSUBSCRIBE in message.html
    assert UNSUBSCRIBE in message.text


def test_unreadable_drop_key_still_produces_a_letter() -> None:
    """Ключ не прочитався — лист усе одно йде, з поточною ціною й без різниці."""
    message = drop_email(None)

    for part in (message.html, message.text):
        assert PRICE in part
        assert "дешевше" not in part


# ──────────────────────── кілька подій одним листом ────────────────────────
#
# Групування — властивість пошти, а не шару доставки (`app/channels/base.py`).
# Тут перевіряється сам формат: що згрупований лист несе всі події й обидві
# частини, і — головне — що пачка з однієї події не змінила нічого.


def digest(count: int = 3, **overrides: Any) -> Any:
    """Лист про `count` новинок — так, як його складає канал."""
    events = [
        LetterEvent(
            build_listing_view(
                make_listing(id=index + 1, olx_id=900 + index, title=f"Товар {index}", **overrides),
                source_name="iPhone у Києві",
                source_kind=NotificationSourceKind.FILTER,
                photo_url=PHOTO_TEMPLATE,
                description_limit=400,
                photo_size=PHOTO_SIZE,
            )
        )
        for index in range(count)
    ]
    return build_digest_email(ADDRESS, events, unsubscribe_url=UNSUBSCRIBE)


def test_a_batch_of_one_is_byte_for_byte_the_old_letter() -> None:
    """⚠️ Найважливіше твердження про групування — те, чого воно НЕ змінило.

    Пачка з однієї події має скластися в рівно той лист, який складався до
    задачі: інакше три канали з чотирьох формально «не змінили поведінки», а
    четвертий тихо змінив вигляд кожного звичайного листа.
    """
    view = build_listing_view(
        make_listing(),
        source_name="iPhone у Києві",
        source_kind=NotificationSourceKind.FILTER,
        photo_url=PHOTO_TEMPLATE,
        description_limit=400,
        photo_size=PHOTO_SIZE,
    )

    one = build_digest_email(ADDRESS, [LetterEvent(view)], unsubscribe_url=UNSUBSCRIBE)
    old = build_listing_email(ADDRESS, view, unsubscribe_url=UNSUBSCRIBE)

    assert (one.subject, one.html, one.text, one.headers) == (
        old.subject,
        old.html,
        old.text,
        old.headers,
    )


def test_grouped_letter_carries_every_event_in_both_parts() -> None:
    """Три новинки — три блоки, і в HTML, і в тексті.

    Новинка, що доїхала лише в HTML, губиться в клієнтів, які показують
    текстову частину, — тобто це не «трохи негарно», а втрачене сповіщення.
    """
    message = digest(3)

    for index in range(3):
        assert f"Товар {index}" in message.html
        assert f"Товар {index}" in message.text
    assert message.html.count("Відкрити на OLX") == 3


def test_grouped_letter_names_the_count() -> None:
    """Число подій — у темі, у шапці й у тексті: лист не має читатися як один із трьох."""
    message = digest(3)

    assert message.subject.startswith("3 сповіщення: ")
    assert "3 сповіщення" in message.html
    assert "3 сповіщення" in message.text


def test_grouped_letter_keeps_both_parts_and_the_unsubscribe_link() -> None:
    """Те, без чого лист не побачать, у згрупованому має бути так само."""
    message = digest(5)

    assert message.html.strip() and message.text.strip()
    assert "<" not in message.text
    assert UNSUBSCRIBE in message.html
    assert UNSUBSCRIBE in message.text
    assert message.headers["List-Unsubscribe"] == f"<{UNSUBSCRIBE}>"
    assert message.subject.startswith("5 сповіщень: ")


def test_grouped_letter_escapes_titles_from_olx() -> None:
    """Заголовки OLX з `<` і `&` не мають ламати розмітку й у пачці теж."""
    events = [
        LetterEvent(
            build_listing_view(
                make_listing(id=index + 1, olx_id=800 + index, title='iPhone <b>"15"</b> & Pro'),
                source_name="iPhone у Києві",
                source_kind=NotificationSourceKind.FILTER,
                photo_url=None,
                description_limit=400,
                photo_size=PHOTO_SIZE,
            )
        )
        for index in range(2)
    ]

    message = build_digest_email(ADDRESS, events, unsubscribe_url=UNSUBSCRIBE)

    assert "&lt;b&gt;" in message.html
    assert "<b>" not in message.html


def test_a_letter_without_events_is_a_programming_error() -> None:
    """Порожня пачка — не «лист ні про що», а зламана доставка. Хай падає гучно."""
    with pytest.raises(ValueError):
        build_digest_email(ADDRESS, [], unsubscribe_url=UNSUBSCRIBE)


# ─────────────────────── розмір згрупованого листа ───────────────────────
#
# `EMAIL_MAX_EVENTS_PER_MESSAGE = 10` обґрунтоване в конфізі тим, що Gmail
# обрізає лист після ~102 КБ, а десять карток «лишаються помітно нижче цієї
# межі». Досі це було міркування: жоден тест розміру не міряв.
#
# Тести нижче роблять із нього вимір. Важливо, що вони **не міряють типовий
# лист** — вони збирають найгірший можливий: `email_max_events_per_message`
# подій, у кожній усі текстові поля набиті до своєї межі, і набиті кирилицею
# (два байти на символ в UTF-8 замість одного — і чотири на три в base64,
# яким `build_mime` кодує обидві частини). Тобто число, яке тут перевіряється,
# фізично недосяжне зверху, доки самі межі на місці.
#
# ⚠️ **І саме тому запас тримається не на цьому вимірі, а на межах.** Підняли
# будь-яку з трьох констант — кількість подій, `TITLE_LIMIT` чи
# `email_description_max_chars` — і лист росте разом із нею. Межі беруться з
# коду, а не переписані сюди літералами, щоб такий підйом ці тести й спіймав.

#: Стеля Gmail: лист, більший за ~102 КБ, показується обрізаним, а решта
#: ховається за «показати повністю» — разом із підвалом, у якому лежить
#: посилання «відписатися». Тобто це не питання краси: обрізаний лист
#: перетворює відписку на кнопку «спам». Число — 102 КБ у визначенні Gmail
#: (102 400 байт); джерело межі зовнішнє, тому воно тут константа з
#: поясненням, а не літерал у `assert`.
GMAIL_CLIP_BYTES = 102 * 1024

#: Скільки байтів має лишатися в запасі до стелі. Не «аби менше»: між нашим
#: листом і Gmail стоять релеї, які дописують свої заголовки (`Received`,
#: підписи DKIM/ARC), і вони теж рахуються в ті самі 102 КБ.
GMAIL_CLIP_SAFETY_MARGIN_BYTES = 8 * 1024

#: Бюджет на найповніший лист — вужчий за «стеля мінус запас на релеї».
#:
#: Різниця між цим числом і `GMAIL_CLIP_BYTES - GMAIL_CLIP_SAFETY_MARGIN_BYTES`
#: (94 208 Б) не декоративна. Після переходу обох частин на base64
#: (`build_mime`, `cte="base64"`) найповніший лист важить ≈68 КБ, і перевірка
#: «менше 94 КБ» перестала б ловити те, заради чого написана: за таким порогом
#: `EMAIL_MAX_EVENTS_PER_MESSAGE` можна було б підняти з 10 до 13, нічого не
#: зламавши в тестах, — а виграш від кодування мовчки з'їла б нова константа.
#:
#: Тому поріг притиснутий до виміряного розміру плюс одна картка (≈6 КБ у
#: base64): будь-який підйом межі, який додає подію в лист, робить цей тест
#: червоним. Якщо ліміти піднімають **свідомо** — це число піднімають разом із
#: ними, і тоді ж перевіряють, що воно не перетнуло 94 208 Б.
SATURATED_LETTER_BUDGET_BYTES = 74 * 1024


def saturated_digest() -> Any:
    """Найгірший лист, який доставка взагалі може скласти.

    Усе, що обрізається по дорозі, — набите рівно до своєї межі, і набите
    кирилицею: в UTF-8 це два байти на символ, тобто вдвічі дорожче за
    латиницю. Довжини — з коду (`TITLE_LIMIT`, `SOURCE_NAME_LIMIT`,
    `email_description_max_chars`), а не з літералів: тест має червоніти від
    підйому межі, а не мовчки міряти стару.
    """
    filler = "Ю"
    events = [
        LetterEvent(
            build_listing_view(
                make_listing(
                    id=index + 1,
                    olx_id=930202700 + index,
                    title=filler * TITLE_LIMIT,
                    description=filler * settings.email_description_max_chars,
                    city_name=filler * 40,
                    district_name=filler * 40,
                    region_name=filler * 40,
                ),
                source_name=filler * SOURCE_NAME_LIMIT,
                source_kind=NotificationSourceKind.FILTER,
                photo_url=PHOTO_TEMPLATE,
                description_limit=settings.email_description_max_chars,
                photo_size=PHOTO_SIZE,
            )
        )
        for index in range(settings.email_max_events_per_message)
    ]
    return build_digest_email(ADDRESS, events, unsubscribe_url=UNSUBSCRIBE)


def test_the_fullest_possible_letter_fits_under_the_gmail_clip() -> None:
    """Повний лист із набитими полями не доїжджає до межі, за якою Gmail ріже.

    Міряється **зібраний MIME**, а не сама HTML-частина: Gmail рахує лист
    цілком, а `build_mime` кладе в нього ще й текстову копію та кодує обидві
    частини в base64 (+⅓ до розміру кожної). Порівнювати тут `len(html)`
    означало б недорахувати більш ніж удвічі й отримати зелений тест там, де
    справжній лист уже обрізаний.

    Порогів два, і вони ловлять різне. `SATURATED_LETTER_BUDGET_BYTES` —
    робочий сторож: він притиснутий до виміряного розміру, тож червоніє від
    підйому будь-якої з трьох констант. Перевірка проти стелі Gmail лишається
    другою й нижчою за пріоритетом: вона фіксує, заради чого цей бюджет
    узагалі існує, і не дасть колись «полагодити» тест, піднявши бюджет вище
    за саму межу.
    """
    message = build_mime(saturated_digest(), sender="OLX Monitor <onboarding@resend.dev>")

    size = len(bytes(message))

    assert size < SATURATED_LETTER_BUDGET_BYTES, (
        f"Найповніший згрупований лист важить {size} Б "
        f"({size / 1024:.1f} КБ) і вийшов за бюджет "
        f"{SATURATED_LETTER_BUDGET_BYTES} Б. Підняли EMAIL_MAX_EVENTS_PER_MESSAGE, "
        f"TITLE_LIMIT або EMAIL_DESCRIPTION_MAX_CHARS? Або лист знову кодується "
        f"не в base64 (`build_mime`, cte=): для кирилиці quoted-printable коштує "
        f"×3 на байт замість ×4/3 і додає до цього листа ~27 КБ. Якщо межу "
        f"піднімають свідомо — підніміть разом із нею й цей бюджет, звіривши, "
        f"що він лишився нижче за стелю Gmail."
    )

    assert SATURATED_LETTER_BUDGET_BYTES <= GMAIL_CLIP_BYTES - GMAIL_CLIP_SAFETY_MARGIN_BYTES, (
        f"Бюджет на лист ({SATURATED_LETTER_BUDGET_BYTES} Б) переріс стелю Gmail "
        f"за вирахуванням запасу на заголовки релеїв "
        f"({GMAIL_CLIP_BYTES - GMAIL_CLIP_SAFETY_MARGIN_BYTES} Б). За цією межею "
        f"Gmail ховає підвал листа з посиланням «відписатися»."
    )


def test_the_html_part_alone_stays_a_third_of_the_gmail_clip() -> None:
    """Сама HTML-частина — та, за яку тримається обґрунтування в конфізі.

    Байти, а не символи: лист іде UTF-8 (`build_mime` → `set_content`), і
    кирилиця там коштує двох байтів на символ. Ця половина виміру окрема від
    попередньої навмисно: конфіг обґрунтовує число саме розміром карток, і
    якщо колись роздується сама розмітка (а не обгортка MIME), впаде саме цей
    тест і скаже, де саме роздулося.
    """
    html_bytes = len(saturated_digest().html.encode("utf-8"))

    assert html_bytes < GMAIL_CLIP_BYTES // 3, (
        f"HTML-частина найповнішого листа — {html_bytes} Б "
        f"({html_bytes / 1024:.1f} КБ), тобто вже понад третину стелі Gmail."
    )


# ──────────────────── кодування частин переживає зворотний шлях ────────────────────


def test_both_parts_survive_decoding_byte_for_byte() -> None:
    """Зібраний MIME розбирається назад у той самий текст і ту саму розмітку.

    Це сторож при `cte="base64"` у `build_mime`. Кодування частин обране заради
    розміру (для кирилиці base64 ×4/3 проти ×3 у quoted-printable), і поки воно
    підбиралося, лист двічі був за крок від тихої поломки: у quoted-printable є
    м'які переноси на 76 символах, крапка на початку рядка й пробіли в кінці —
    усе це змінює байти так, що лист лишається валідним MIME й неправильним
    листом. Тому перевіряється не «розібралося без помилки», а рівність вмісту.

    Береться найповніший лист: у ньому і кирилиця, і довгі рядки, і рівно ті
    межі, на яких кодування ламається, якщо взагалі ламається.
    """
    letter = saturated_digest()

    raw = bytes(build_mime(letter, sender="OLX Monitor <onboarding@resend.dev>"))
    parsed = email.message_from_bytes(raw, policy=email.policy.default)
    decoded = {
        part.get_content_type(): part.get_content()
        for part in parsed.walk()
        if part.get_content_maintype() != "multipart"
    }

    # `\n` у хвості дописує сам MIME: частина листа зобов'язана закінчуватися
    # переносом рядка. Це єдина дозволена розбіжність — усе інше означало б,
    # що кодування з'їло або підмінило байти.
    assert decoded["text/plain"].rstrip("\n") == letter.text.rstrip("\n")
    assert decoded["text/html"].rstrip("\n") == letter.html.rstrip("\n")
    assert decoded.keys() == {"text/plain", "text/html"}


def test_parts_are_base64_because_quoted_printable_is_worse_for_cyrillic() -> None:
    """Кодування задане явно, і саме це тримає лист під стелею Gmail.

    Без `cte` stdlib обирає кодування за першими десятьма рядками частини
    (`email.contentmanager._encode_text`). У HTML перші рядки — `<!DOCTYPE>` і
    `<head>`, тобто чистий ASCII, і вибір падає на quoted-printable — а нижче
    йде кирилиця, де воно коштує ×3 на байт. Цей тест ловить мовчазне
    повернення до автовибору: лист від нього не ламається, лише важчає на
    ~27 КБ, і помітити це без виміру нізвідки.
    """
    payload = build_mime(listing_email(), sender="bot@example.com")

    encodings = [part["Content-Transfer-Encoding"] for part in payload.iter_parts()]

    assert encodings == ["base64", "base64"]
