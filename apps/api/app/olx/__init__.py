"""Доступ до внутрішнього JSON API OLX.

Чистий рівень доступу до даних: HTTP-клієнт (`client.py`), мапінг фільтрів у
параметри OLX (`params.py`) і типізовані моделі відповіді (`models.py`).
Ані Celery, ані запису в БД тут немає — цим пакетом користуються як бібліотекою.

```python
async with OlxClient() as olx:
    page = await olx.search(params, limit=50)
    for offer in page.offers:  # лише органіка, промо — окремо
        print(offer.title, offer.price and offer.price.value)

    check = await olx.check_offer(930202706)
    if check.liveness is OfferLiveness.GONE:
        ...  # 410: оголошення було і зникло
```

Усе, що тут закодовано, спирається на розвідку `docs/olx-api/README.md` —
посилання на конкретні параграфи є в докстрінгах модулів.
"""

from app.olx.client import DEFAULT_MAX_PAGES, MAX_LIMIT, MAX_OFFSET, OlxClient, ShouldContinue
from app.olx.errors import (
    OfferGoneError,
    OfferNotFoundError,
    OlxBadRequestError,
    OlxBlockedError,
    OlxError,
    OlxHTTPError,
    OlxParseError,
    OlxRateLimitError,
    OlxServerError,
    OlxTransportError,
)
from app.olx.models import (
    DEFAULT_PHOTO_SIZE,
    Offer,
    OfferCheck,
    OfferLiveness,
    OfferLocation,
    OfferPhoto,
    OfferPrice,
    SearchPage,
    parse_price,
)
from app.olx.params import build_search_params
from app.olx.text import strip_html
from app.olx.tls import NoAlpnSSLContext, build_ssl_context

__all__ = [
    "DEFAULT_MAX_PAGES",
    "DEFAULT_PHOTO_SIZE",
    "MAX_LIMIT",
    "MAX_OFFSET",
    "NoAlpnSSLContext",
    "Offer",
    "OfferCheck",
    "OfferGoneError",
    "OfferLiveness",
    "OfferLocation",
    "OfferNotFoundError",
    "OfferPhoto",
    "OfferPrice",
    "OlxBadRequestError",
    "OlxBlockedError",
    "OlxClient",
    "OlxError",
    "OlxHTTPError",
    "OlxParseError",
    "OlxRateLimitError",
    "OlxServerError",
    "OlxTransportError",
    "SearchPage",
    "ShouldContinue",
    "build_search_params",
    "build_ssl_context",
    "parse_price",
    "strip_html",
]
