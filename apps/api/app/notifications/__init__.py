"""Спільна частина сповіщень: що саме показуємо людині.

Один модуль — `content.py`. Він відповідає на питання «які факти про
оголошення бачить людина» і зупиняється перед розміткою: HTML для Telegram і
лист із двома частинами складаються в своїх каналах.

```python
view = build_listing_view(listing, filter_name="iPhone", description_limit=220)
view.price  # «25 000 грн · договірна»
```
"""

from app.notifications.content import (
    FILTER_NAME_LIMIT,
    NBSP,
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

__all__ = [
    "FILTER_NAME_LIMIT",
    "NBSP",
    "TITLE_LIMIT",
    "ListingView",
    "build_listing_view",
    "format_amount",
    "format_location",
    "format_moment",
    "format_percent",
    "format_photo_url",
    "format_price",
    "format_seller",
    "shorten",
]
