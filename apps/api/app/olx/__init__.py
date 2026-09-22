"""Доступ до внутрішнього JSON API OLX.

Чистий рівень доступу до даних: HTTP-клієнт (`client.py`), мапінг фільтрів у
параметри OLX (`params.py`), типізовані моделі відповіді (`models.py`) і
довідники — гео та дерево категорій (`dictionaries.py`), опис фільтрів
категорії (`category_filters.py`), розбір публічних посилань на оголошення
(`links.py`).
Ані Celery, ані запису в БД тут немає — цим пакетом користуються як бібліотекою.

```python
async with OlxClient() as olx:
    page = await olx.search(params, limit=50)
    for offer in page.offers:  # лише органіка, промо — окремо
        print(offer.title, offer.price and offer.price.value)

    check = await olx.check_offer(930202706)
    if check.liveness is OfferLiveness.GONE:
        ...  # 410: оголошення було і зникло

    regions = await olx.fetch_regions()  # 25 областей
    cities = await olx.fetch_cities(region_id=25)  # усі, а не перші 30
    categories = await olx.fetch_categories()  # 2202 вузли з HTML
    fields = await olx.fetch_category_filters(1602)  # площа, поверховість, опалення…
```

Усе, що тут закодовано, спирається на розвідку `docs/olx-api/README.md` —
посилання на конкретні параграфи є в докстрінгах модулів.
"""

from app.olx.category_filters import (
    OlxCategoryFilter,
    OlxFilterValue,
    parse_category_filters,
)
from app.olx.client import (
    DEFAULT_MAX_PAGES,
    MAX_LIMIT,
    MAX_OFFSET,
    OlxClient,
    OlxRequestStats,
    ShouldContinue,
)
from app.olx.dictionaries import (
    CITIES_MAX_PAGE_SIZE,
    CITIES_PAGE_SIZE,
    OlxCategory,
    OlxCity,
    OlxDistrict,
    OlxRegion,
    extract_prerendered_state,
    parse_categories,
    parse_cities,
    parse_districts,
    parse_regions,
)
from app.olx.errors import (
    OfferGoneError,
    OfferNotFoundError,
    OlxBadRequestError,
    OlxBlockedError,
    OlxError,
    OlxHTTPError,
    OlxLinkBadCodeError,
    OlxLinkEmptyError,
    OlxLinkError,
    OlxLinkForeignCountryError,
    OlxLinkForeignHostError,
    OlxLinkNotAnOfferError,
    OlxParseError,
    OlxRateLimitError,
    OlxServerError,
    OlxTransportError,
)
from app.olx.links import decode_offer_code, encode_offer_id, parse_offer_id
from app.olx.models import (
    DEFAULT_PHOTO_SIZE,
    RAW_KEPT_KEYS,
    Offer,
    OfferCheck,
    OfferLiveness,
    OfferLocation,
    OfferPhoto,
    OfferPrice,
    SearchPage,
    parse_price,
    render_photo_url,
)
from app.olx.params import build_search_params
from app.olx.taxonomy import (
    PASSENGER_CARS_CATEGORY_ID,
    is_passenger_car_category,
    is_within_category,
)
from app.olx.text import strip_html
from app.olx.tls import NoAlpnSSLContext, build_ssl_context

__all__ = [
    "CITIES_MAX_PAGE_SIZE",
    "CITIES_PAGE_SIZE",
    "DEFAULT_MAX_PAGES",
    "DEFAULT_PHOTO_SIZE",
    "MAX_LIMIT",
    "MAX_OFFSET",
    "PASSENGER_CARS_CATEGORY_ID",
    "RAW_KEPT_KEYS",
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
    "OlxCategory",
    "OlxCategoryFilter",
    "OlxCity",
    "OlxClient",
    "OlxDistrict",
    "OlxError",
    "OlxFilterValue",
    "OlxHTTPError",
    "OlxLinkBadCodeError",
    "OlxLinkEmptyError",
    "OlxLinkError",
    "OlxLinkForeignCountryError",
    "OlxLinkForeignHostError",
    "OlxLinkNotAnOfferError",
    "OlxParseError",
    "OlxRateLimitError",
    "OlxRegion",
    "OlxRequestStats",
    "OlxServerError",
    "OlxTransportError",
    "SearchPage",
    "ShouldContinue",
    "build_search_params",
    "build_ssl_context",
    "decode_offer_code",
    "encode_offer_id",
    "extract_prerendered_state",
    "is_passenger_car_category",
    "is_within_category",
    "parse_categories",
    "parse_category_filters",
    "parse_cities",
    "parse_districts",
    "parse_offer_id",
    "parse_price",
    "parse_regions",
    "render_photo_url",
    "strip_html",
]
