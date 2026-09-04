"""Спільна частина сповіщень: що саме показуємо людині.

Два модулі. `content.py` відповідає на питання «які факти про оголошення
бачить людина», `events.py` — «що саме з ним сталося» (типи події —
`NotificationType`, і частина з них належить стеженням). Обидва зупиняються
перед розміткою: HTML для Telegram і лист із двома частинами складаються
в своїх каналах.

```python
view = build_listing_view(
    listing,
    source_name="iPhone",
    source_kind=NotificationSourceKind.FILTER,
    description_limit=220,
)
view.price  # «25 000 грн · договірна»
```
"""

from app.notifications.content import (
    NBSP,
    SOURCE_NAME_LIMIT,
    TITLE_LIMIT,
    ListingView,
    build_listing_view,
    format_amount,
    format_location,
    format_moment,
    format_percent,
    format_photo_url,
    format_price,
    format_seller,
    shorten,
)
from app.notifications.events import (
    ARROW,
    NO_PRICE,
    Price,
    PriceShift,
    cheap_price_notice,
    event_detail,
    event_mark,
    event_title,
    format_grace_period,
    is_watch_event,
    prices_comparable,
    removal_notice,
)

__all__ = [
    "ARROW",
    "NBSP",
    "NO_PRICE",
    "SOURCE_NAME_LIMIT",
    "TITLE_LIMIT",
    "ListingView",
    "Price",
    "PriceShift",
    "build_listing_view",
    "cheap_price_notice",
    "event_detail",
    "event_mark",
    "event_title",
    "format_amount",
    "format_grace_period",
    "format_location",
    "format_moment",
    "format_percent",
    "format_photo_url",
    "format_price",
    "format_seller",
    "is_watch_event",
    "prices_comparable",
    "removal_notice",
    "shorten",
]
