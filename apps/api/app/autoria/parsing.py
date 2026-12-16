"""Розбір сторінки пошуку AUTO.RIA — і насамперед часу публікації.

──────────────────────────── що змінилось 14.12.2026 ────────────────────────────

AUTO.RIA перевела «класичну» стрічку `/uk/car/used/` на новий шаблон на Vue 3.
Розмітки, на якій стояв попередній парсер (`ticket-item`, `data-add-date`,
`data-update-date`), не лишилось ніде, а з нею — і **точного часу публікації**:
у стрічці, у пошуку й на сторінці оголошення є лише відносний рядок
(«Годину тому», «5 днів тому»), а `/bff/*` як і раніше закритий `robots.txt`.
Розвідка й варіанти — `docs/autoria-redesign-2026-12.md`; обрано варіант 1:
відносний час плюс новизна за «цей фільтр ще не бачив id».

Тому джерело тепер — `/uk/search/` (`app/autoria/client.py`), а дані картки
беруться не з HTML, а зі стану сторінки `window.__PINIA__`:
`list.lists.items` → `items[*].component.advertisementCard.data`.

──────────────────────────── відносний час ────────────────────────────

🔴 **«N одиниць тому» читається як старша межа: `now − (N + 1) одиниця`.**
Рядок «Годину тому» означає вік від години до двох, і з двох країв обираємо
старший — з тієї ж причини, що `fold=0` у `parse_kyiv_datetime`: оголошення,
прочитане старшим, ніж є, щонайбільше не дасть сповіщення; прочитане молодшим
— дасть фальшиве. Похибка обмежена одиницею, а свіже оголошення сайт показує
у хвилинах, тож на тому краю, де живе новизна, вона — хвилина.

⚠️ **Оцінка повзе між проходами** (той самий рядок «5 днів тому» о 10:00 і о
10:30 дає різні мітки). Тому `listings.published_at` для AUTO.RIA пишеться як
`LEAST(старе, нове)` (`app/services/listings.py`) — найстарша з оцінок, тобто
та, що вже ближча до правди.

Рядок, який не розібрався, — `None`, а не «зараз»: на цьому стоїть сторож
`_undated_breakdown` (`app/services/polling.py`), і підміна `now()` вимкнула б
його назавжди.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from zoneinfo import ZoneInfo

from app.autoria.errors import AutoRiaParseError
from app.olx.models import (
    MILEAGE_PARAM_KEY,
    Offer,
    OfferLocation,
    OfferPhoto,
    OfferPrice,
)

logger = logging.getLogger(__name__)

#: Пояс, у якому AUTO.RIA пише абсолютні дати.
KYIV: Final = ZoneInfo("Europe/Kyiv")

#: Хост, від якого добудовуються відносні посилання.
BASE_URL: Final = "https://auto.ria.com"

#: Ключ року в `raw["params"]` — діалект OLX (див. `matching.py`).
YEAR_PARAM_KEY: Final = "motor_year"

#: Префікс ключа ціни в іншій валюті: `price_UAH`, `price_USD`.
ALT_PRICE_PARAM_PREFIX: Final = "price_"

#: Порядок, у якому обирається «основна» валюта картки. AUTO.RIA друкує ту саму
#: суму в кількох валютах (`{"UAH": 748440, "USD": 16500}`); долар — валюта
#: ринку вживаних авто й валюта, у якій фільтр найчастіше задає межу.
_MAIN_CURRENCIES: Final = ("USD", "EUR", "UAH")

_PINIA_RE: Final = re.compile(r"window\.__PINIA__\s*=\s*")
_YEAR_RE: Final = re.compile(r"\b(19\d{2}|20\d{2})\b")
_MILEAGE_RE: Final = re.compile(r"([\d\s\xa0]+?)\s*тис")
_CITY_RE: Final = re.compile(r"^\s*([^()]+?)\s*(?:\(|$)")
_SPEEDOMETER_ICON: Final = "ic_16_speedometer"
_LOCATION_ICON: Final = "ic_16_location"

_UNIT_SECONDS: Final = {
    "секунд": 1,
    "хвилин": 60,
    "годин": 3600,
    "день": 86400,
    "дн": 86400,
    "тиж": 7 * 86400,
    "місяц": 30 * 86400,
    "рік": 365 * 86400,
    "рок": 365 * 86400,
}
_RELATIVE_RE: Final = re.compile(
    r"^(?:(\d+)\s+)?(секунд\w*|хвилин\w*|годин\w*|день|дн\w*|тиж\w*|місяц\w*|рік|рок\w*|років)\s+тому$"
)
_ABSOLUTE_RE: Final = re.compile(r"^(\d{1,2})\.(\d{2})\.(\d{4})$")


def parse_search(html: str, *, now: datetime | None = None) -> tuple[list[Offer], int]:
    """Сторінка пошуку → оголошення й загальна кількість сторінок.

    Кидає `AutoRiaParseError`, лише коли це **не сторінка пошуку взагалі**:
    немає стану `__PINIA__` або в ньому немає списку результатів. «Нічого не
    знайдено» (порожній `items`) — нормальна відповідь, не злам.
    """
    state = _pinia(html)
    listing = _dig(state, "list", "lists", "items")
    if not isinstance(listing, Mapping) or not isinstance(listing.get("items"), list):
        raise AutoRiaParseError(
            "Сторінка не схожа на пошук AUTO.RIA: у стані немає `list.lists.items` "
            f"(перші 200 символів: {html[:200]!r})"
        )
    moment = now or datetime.now(UTC)
    offers: list[Offer] = []
    seen: set[int] = set()
    for item in listing["items"]:
        data = _dig(item, "component", "advertisementCard", "data")
        if not isinstance(data, Mapping):
            continue  # рекламні й службові блоки між картками
        offer = _parse_card(data, moment)
        if offer is not None and offer.id not in seen:
            seen.add(offer.id)
            offers.append(offer)
    try:
        total_pages = max(int(listing.get("totalPage") or 0), 0)
    except (TypeError, ValueError):
        total_pages = 0
    return offers, total_pages


def parse_relative_time(value: str | None, now: datetime) -> datetime | None:
    """`"3 години тому"` → aware UTC-мітка за старшою межею (див. докстрінг модуля)."""
    if not value:
        return None
    text = " ".join(value.lower().split())
    if text in ("щойно", "зараз", "тільки що"):
        return now
    match = _RELATIVE_RE.match(text)
    if match is not None:
        count = int(match.group(1) or 1)
        unit = next(
            (
                seconds
                for prefix, seconds in _UNIT_SECONDS.items()
                if match.group(2).startswith(prefix)
            ),
            None,
        )
        if unit is not None:
            return now - timedelta(seconds=(count + 1) * unit)
    absolute = _ABSOLUTE_RE.match(text)
    if absolute is not None:
        day, month, year = (int(part) for part in absolute.groups())
        try:
            return datetime(year, month, day, tzinfo=KYIV).astimezone(UTC)
        except ValueError:
            pass
    logger.warning("Не вдалося розібрати час публікації AUTO.RIA: %r", value[:40])
    return None


def parse_kyiv_datetime(value: str | None) -> datetime | None:
    """`"2026-09-03 18:10:07"` (київський місцевий) → aware `datetime` в UTC."""
    if not value:
        return None
    try:
        naive = datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        logger.warning("Не вдалося розібрати дату AUTO.RIA: %r", value[:40])
        return None
    return naive.replace(tzinfo=KYIV, fold=0).astimezone(UTC)


def _parse_card(data: Mapping[str, Any], now: datetime) -> Offer | None:
    try:
        offer_id = int(data.get("id"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    url = _absolute(data.get("link"))
    title = _content(data.get("title"))
    if url is None or not title:
        logger.warning("Картка AUTO.RIA %s без посилання або назви — пропущено", offer_id)
        return None

    prices = _prices(data.get("price"))
    main = next((code for code in _MAIN_CURRENCIES if code in prices), next(iter(prices), None))
    price = OfferPrice(value=Decimal(prices[main]), currency=main) if main else None
    description = _content(data.get("description")) or ""
    basic = _basic_info(data.get("basicInfo"))

    raw: dict[str, Any] = {"id": offer_id}
    params: list[dict[str, Any]] = []
    years = _YEAR_RE.findall(title)
    if years:
        params.append({"key": YEAR_PARAM_KEY, "value": int(years[-1])})
    mileage = _mileage(basic.get(_SPEEDOMETER_ICON))
    if mileage is not None:
        params.append({"key": MILEAGE_PARAM_KEY, "value": mileage})
    for code, amount in prices.items():
        params.append({"key": f"{ALT_PRICE_PARAM_PREFIX}{code}", "value": amount})
    if params:
        raw["params"] = params

    city_match = _CITY_RE.match(basic.get(_LOCATION_ICON) or "")
    return Offer(
        id=offer_id,
        url=url,
        title=title,
        description_html=description,
        description=description,
        created_time=parse_relative_time(data.get("publishTime"), now),
        last_refresh_time=None,
        status="active",
        location=OfferLocation(city_name=city_match.group(1) if city_match else None),
        photos=_photos(data.get("photos")),
        price=price,
        raw=raw,
    )


def _pinia(html: str) -> Mapping[str, Any]:
    match = _PINIA_RE.search(html)
    if match is None:
        raise AutoRiaParseError(
            "Сторінка не схожа на пошук AUTO.RIA: немає стану `window.__PINIA__` "
            f"(перші 200 символів: {html[:200]!r})"
        )
    try:
        state, _ = json.JSONDecoder().raw_decode(html, match.end())
    except ValueError as exc:
        raise AutoRiaParseError(f"Стан `__PINIA__` AUTO.RIA не розібрався як JSON: {exc}") from exc
    if not isinstance(state, Mapping):
        raise AutoRiaParseError("Стан `__PINIA__` AUTO.RIA — не об'єкт")
    return state


def _dig(value: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value


def _content(value: Any) -> str | None:
    if isinstance(value, Mapping):
        value = value.get("content")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _absolute(href: Any) -> str | None:
    if not isinstance(href, str) or not href:
        return None
    return href if href.startswith("http") else f"{BASE_URL}{href}"


def _prices(value: Any) -> dict[str, int]:
    """`{"UAH": 748440, "USD": 16500}` → ті самі пари, лише цілі й додатні."""
    prices: dict[str, int] = {}
    if not isinstance(value, Mapping):
        return prices
    for code, amount in value.items():
        try:
            number = int(Decimal(str(amount)))
        except (InvalidOperation, ValueError):
            continue
        if isinstance(code, str) and len(code) == 3 and number > 0:
            prices[code.upper()] = number
    return prices


def _basic_info(value: Any) -> dict[str, str]:
    """Рядок характеристик → `{стиль іконки: текст}` («ic_16_speedometer» → «88 тис. км»)."""
    out: dict[str, str] = {}
    if not isinstance(value, list):
        return out
    for item in value:
        style = _dig(item, "icon", "data", "style")
        text = _content(item)
        if isinstance(style, str) and text:
            out.setdefault(style, text)
    return out


def _mileage(text: str | None) -> int | None:
    """«88 тис. км» → 88 (тисячі км, як `motor_mileage_thou` в OLX); «без пробігу» → None."""
    match = _MILEAGE_RE.search(text or "")
    if match is None:
        return None
    digits = match.group(1).replace("\xa0", "").replace(" ", "")
    return int(digits) if digits.isdigit() else None


def _photos(value: Any) -> tuple[OfferPhoto, ...]:
    """Фото картки: найбільший формат, лише абсолютні http(s), без повторів."""
    photos: list[OfferPhoto] = []
    seen: set[str] = set()
    for photo in value if isinstance(value, list) else []:
        formats = _dig(photo, "formats")
        url = None
        if isinstance(formats, Mapping):
            url = formats.get("large") or formats.get("middle") or formats.get("small")
        url = url or _dig(photo, "src")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        photos.append(OfferPhoto(link_template=url))
    return tuple(photos)
