"""Три канали на одній події: факти однакові, розмітка різна.

Це єдиний тест, який ставить канали поруч. Решта тестів формату дивиться на
один канал за раз — і саме тому розбіжність проїхала повз три зелені прогони:
push мовчав про різницю в грошах і відсотках, тоді як Telegram і лист її
показували. Однаковість трьох каналів трималася на копіпасті констант між
трьома файлами, а не на перевірці, — і копія розійшлася тихо.

Критерій М3 (`docs/roadmap.md`, §2.2) дозволяє каналам розходитися **лише
розміткою**. Відсутній факт розміткою не є, тому тут звіряються самі факти
події — стара ціна, нова ціна, різниця в грошах і у відсотках — і жодного
разу не звіряється те, чим канали й мають відрізнятися: 📉 проти слова
«дешевше», `<s>застаріла</s>` проти дужок, «·» проти рядків таблиці.

**Виводів чотири, а не три.** Лист зобов'язаний нести той самий зміст в обох
частинах (`app/mail/messages.py`), і факт, який доїхав лише в HTML, — це та
сама розбіжність, тільки всередині одного каналу.

**Факти рахуються спільними форматувальниками, а не переписуються рядками.**
Тест зі своєю копією «1 700 грн» ловив би хіба що друкарську помилку, тоді як
питання тут інше: чи доїхав факт до кожного каналу.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

from app.core.config import settings
from app.mail import PHOTO_SIZE as EMAIL_PHOTO_SIZE
from app.mail import build_listing_email
from app.models import Listing, NotificationSourceKind, NotificationType
from app.notifications import (
    NBSP,
    ListingView,
    PriceShift,
    build_listing_view,
    format_amount,
    format_percent,
)
from app.services.price_drop import PriceDrop
from app.telegram import build_listing_message
from app.webpush import DESCRIPTION_LIMIT as PUSH_DESCRIPTION_LIMIT
from app.webpush import PHOTO_SIZE as PUSH_PHOTO_SIZE
from app.webpush import build_listing_push

PHOTO_TEMPLATE = "https://ireland.apollo.olxcdn.com:443/v1/files/abc-UA/image;s={width}x{height}"
UNSUBSCRIBE = "https://olx-monitor.example/email/unsubscribe?token=abc123"
ADDRESS = "vlad@example.com"
SOURCE_NAME = "iPhone у Києві"

#: Одна подія на всі канали — те саме падіння, що в тестах кожного з них
#: окремо (`test_telegram_messages.py`, `test_email_messages.py`,
#: `test_webpush_crypto.py`). Саме на ній їх і треба звіряти між собою.
DROP: Final = PriceDrop(was=Decimal("29500.00"), now=Decimal("27800.00"), currency="UAH")

#: Той самий рух ціни, але як подія стеження: у фільтра це `price_drop` із
#: порогами, у стеження — `price_shift` із ключа події, і це **різні** події
#: (`app/notifications/events.py`). Факти в них збігаються, тож і звіряти
#: канали можна тим самим набором.
SHIFT_KEY: Final = "29500.00→27800.00 UAH"

#: Що саме подія розповідає людині. Складається спільними форматувальниками —
#: тими ж, якими канали складають свої повідомлення.
FACTS: Final[dict[str, str]] = {
    "стара ціна": format_amount(DROP.was, DROP.currency),
    "нова ціна": format_amount(DROP.now, DROP.currency),
    "різниця в грошах": format_amount(DROP.amount, DROP.currency),
    "різниця у відсотках": f"{format_percent(DROP.percent)}%",
}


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


def _view(listing: Listing, *, description_limit: int, photo_size: int, watch: bool) -> ListingView:
    """Факти оголошення так, як їх збирає канал перед своїм білдером.

    Межі опису й розмір фото в кожного каналу свої — це і є та розмітка, якою
    їм різнитися дозволено (`app/channels/email.py`, `app/channels/webpush.py`).
    """
    return build_listing_view(
        listing,
        source_name=listing.title if watch else SOURCE_NAME,
        source_kind=NotificationSourceKind.WATCH if watch else NotificationSourceKind.FILTER,
        photo_url=PHOTO_TEMPLATE,
        description_limit=description_limit,
        photo_size=photo_size,
    )


def _outputs(
    *,
    event_type: NotificationType,
    price_drop: PriceDrop | None = None,
    price_shift: PriceShift | None = None,
    **overrides: Any,
) -> dict[str, str]:
    """Одна подія — усіма трьома каналами, зведена до тексту, який бачить людина.

    Кожен канал збирається рівно так, як його збирає доставка: Telegram сам
    робить собі view з оголошення, лист і push отримують готовий. Лист дає два
    виводи — HTML і текст.
    """
    watch = price_shift is not None
    listing = make_listing(**overrides)
    message = build_listing_message(
        listing,
        source_name=listing.title if watch else SOURCE_NAME,
        source_kind=NotificationSourceKind.WATCH if watch else NotificationSourceKind.FILTER,
        photo_url=PHOTO_TEMPLATE,
        event_type=event_type,
        price_drop=price_drop,
        price_shift=price_shift,
    )
    letter = build_listing_email(
        ADDRESS,
        _view(
            listing,
            description_limit=settings.email_description_max_chars,
            photo_size=EMAIL_PHOTO_SIZE,
            watch=watch,
        ),
        unsubscribe_url=UNSUBSCRIBE,
        event_type=event_type,
        price_drop=price_drop,
        price_shift=price_shift,
    )
    push = build_listing_push(
        _view(
            listing,
            description_limit=PUSH_DESCRIPTION_LIMIT,
            photo_size=PUSH_PHOTO_SIZE,
            watch=watch,
        ),
        event_type=event_type,
        price_drop=price_drop,
        price_shift=price_shift,
    )
    return {
        "telegram": message.text,
        "лист (HTML)": letter.html,
        "лист (текст)": letter.text,
        "push": str(push.as_dict()["body"]),
    }


def test_price_drop_facts_reach_every_channel() -> None:
    """Головне твердження файлу: жоден канал не має права загубити факт.

    Саме цей тест і мав би впасти на push до 708-ї: різниця в грошах і
    відсотках була в Telegram і в листі, а в шторці її не було.
    """
    outputs = _outputs(event_type=NotificationType.PRICE_DROP, price_drop=DROP)

    assert len(outputs) == 4
    for name, fact in FACTS.items():
        for channel, text in outputs.items():
            assert fact in text, f"канал «{channel}» загубив факт «{name}»: {fact}"


def test_price_change_in_a_watch_agrees_the_same_way() -> None:
    """Друга подія з тим самим рухом ціни — і той самий набір фактів.

    Подія інша (стеження, а не фільтр), тому й поле інше — `price_shift`. А от
    те, що людина має дізнатися, збігається до символу, тож розходитися
    каналам знову нема на чому.
    """
    shift = PriceShift.parse(SHIFT_KEY)
    assert shift is not None, "ключ події має читатися — інакше тест звіряв би не те"

    outputs = _outputs(event_type=NotificationType.PRICE_CHANGE, price_shift=shift)

    for name, fact in FACTS.items():
        for channel, text in outputs.items():
            assert fact in text, f"канал «{channel}» загубив факт «{name}»: {fact}"


def test_no_channel_falls_back_to_the_current_price() -> None:
    """Ціни — з події, а не з оголошення: воно могло подешевшати ще раз у черзі.

    Правило спільне для трьох каналів, тому й перевіряється спільно: канал,
    який підставить поточну ціну, покаже людині не те число, яке ми обіцяли.
    """
    outputs = _outputs(
        event_type=NotificationType.PRICE_DROP,
        price_drop=DROP,
        price=Decimal("26000.00"),
    )

    for channel, text in outputs.items():
        assert f"26{NBSP}000" not in text, f"канал «{channel}» показав поточну ціну замість події"
