"""Марка й модель фільтра OLX → id каталогу AUTO.RIA.

🔴 **Навіщо.** Пошук `/uk/search/` звужується за маркою й моделлю лише через
**числові id** AUTO.RIA (`all[0].any[0].brand=6&all[0].any[0].any[0].model=46`
— Audi A3). У фільтрі ж лежить діалект OLX: категорія-марка (`category_id=969`
→ «Audi» у снімку категорій) і slug моделі (`filter_enum_model=["a3"]`). Без
перекладу друге джерело приносило фільтру «Audi A3» будь-які авто — саме ту
скаргу, з якої почалась ця задача.

**Звідки беруться id.** Довідник марок і моделей сайт підвантажує через
`/bff/*`, а його закриває `robots.txt` — туди не ходимо. Зате SEO-сторінка
каталогу `/uk/legkovie/{марка}/{модель}/` відкрита й несе в стані рядок
`"searchQuery":"…&marka_id=6&model_id=46&…"` (виміряно 16.12.2026). Slug-и в її
адресі — ті самі латинські slug-и, що й у OLX (`audi`, `a3`, `kia`, `ceed`).

⚠️ **Один запит на пару «марка/модель» на процес.** id каталогу стабільні, тож
кеш — на весь час життя процесу (`_CACHE`). Невдача кешується теж, але на
`NEGATIVE_TTL_SECONDS`: фільтр із моделлю, якої AUTO.RIA не знає, інакше ходив би
по ту саму 404 щопроходу.

🔴 **Не знайшли — не шукаємо.** Невідома марка чи модель — це
`AutoRiaUnmappableError`, а не пошук без звуження: «ширше» тут означає «чужі
авто в сповіщеннях». Так само `None` замість марки повертається лише для
кореня «Легкові автомобілі» (108) — там фільтр і справді про будь-яку марку.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final

from app.autoria.errors import AutoRiaHTTPError, AutoRiaUnmappableError
from app.olx.snapshots import load_categories
from app.olx.taxonomy import PASSENGER_CARS_CATEGORY_ID, is_passenger_car_category
from app.schemas.filter import FilterParams

logger = logging.getLogger(__name__)

#: Ключ моделі у фільтрі OLX: список slug-ів (`["a3"]`).
MODEL_FILTER_KEY: Final = "filter_enum_model"

#: Каталог легкових — шаблон адреси SEO-сторінки марки/моделі.
CATALOG_PATH: Final = "/uk/legkovie/{brand}/"

#: Скільки секунд пам'ятати, що пари в каталозі немає.
NEGATIVE_TTL_SECONDS: Final = 6 * 3600

_SEARCH_QUERY_RE: Final = re.compile(r'"searchQuery"\s*:\s*"([^"]*)"')
_BRAND_ID_RE: Final = re.compile(r"(?:^|&)marka_id=(\d+)")
_MODEL_ID_RE: Final = re.compile(r"(?:^|&)model_id=(\d+)")
_SLUG_JUNK_RE: Final = re.compile(r"[^a-z0-9-]+")


@dataclass(frozen=True, slots=True)
class CatalogTarget:
    """Що шукати: slug марки (або `None` — будь-яка) і slug-и моделей."""

    brand: str | None
    models: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    """Одна марка або пара «марка/модель» у каталозі AUTO.RIA.

    `brand_slug` / `model_slug` — **канонічні** slug-и, тобто ті, що стоять в
    адресі сторінки після переадресацій. Саме їх AUTO.RIA пише в посилання
    карток (`/uk/auto_audi_a3_40507397.html`), і саме по них
    `app/autoria/matching.py` перевіряє картку вдруге.
    """

    brand_id: int
    brand_slug: str
    model_id: int | None = None
    model_slug: str | None = None


@dataclass(frozen=True, slots=True)
class CatalogIds:
    """Розв'язаний `CatalogTarget`: марка й моделі з id."""

    brand: CatalogEntry | None
    models: tuple[CatalogEntry, ...] = ()


#: `(brand, model|None)` → запис каталогу, або `(None, мітка часу)` для невдачі.
_CACHE: dict[tuple[str, str | None], CatalogEntry | float] = {}

#: `path → (html, кінцевий path після переадресацій)`; дає клієнт.
Fetch = Callable[[str], Awaitable[tuple[str, str]]]


def target_for(params: FilterParams) -> CatalogTarget:
    """Марка й моделі фільтра в slug-ах — без жодного запиту.

    Марка — це назва категорії OLX під «Легковими» (969 → «Audi» → `audi`).
    Корінь 108 означає «будь-яка марка», і тоді моделі ігноруються: моделі без
    марки в OLX не буває, а вгадувати, чия це модель, ми не беремось.
    """
    extra = params.model_extra or {}
    raw_models = extra.get(MODEL_FILTER_KEY) or []
    if isinstance(raw_models, str):
        raw_models = [raw_models]
    models = tuple(dict.fromkeys(slug for value in raw_models if (slug := slugify(str(value)))))

    category_id = params.category_id
    if category_id is None or category_id == PASSENGER_CARS_CATEGORY_ID:
        return CatalogTarget(brand=None)
    if not is_passenger_car_category(category_id):
        raise AutoRiaUnmappableError(f"категорія {category_id} — не легкові авто")
    name = _category_name(category_id)
    brand = slugify(name) if name else None
    if not brand:
        raise AutoRiaUnmappableError(f"не знаю назви марки для категорії OLX {category_id}")
    return CatalogTarget(brand=brand, models=models)


def slugify(value: str) -> str:
    """`Mercedes-Benz` → `mercedes-benz`, `Land Rover` → `land-rover`.

    Кирилиця не транслітерується навмисно: вгаданий slug гірший за відмову, а
    відмова тут видима (`AutoRiaUnmappableError` у лозі проходу).
    """
    slug = _SLUG_JUNK_RE.sub("-", value.strip().lower().replace(" ", "-"))
    return re.sub(r"-{2,}", "-", slug).strip("-")


def parse_catalog_ids(html: str) -> tuple[int | None, int | None]:
    """id марки й моделі з рядка `searchQuery` сторінки каталогу."""
    match = _SEARCH_QUERY_RE.search(html)
    if match is None:
        return None, None
    query = match.group(1)
    brand = _BRAND_ID_RE.search(query)
    model = _MODEL_ID_RE.search(query)
    brand_id = int(brand.group(1)) if brand else None
    model_id = int(model.group(1)) if model else None
    return (brand_id or None), (model_id or None)


async def resolve(target: CatalogTarget, fetch: Fetch) -> CatalogIds:
    """`CatalogTarget` → id, з кешем на процес. Кидає `AutoRiaUnmappableError`."""
    if target.brand is None:
        return CatalogIds(brand=None)
    if not target.models:
        return CatalogIds(brand=await _entry(target.brand, None, fetch))
    # Сторінка моделі несе й id марки — окремий запит за маркою не потрібен.
    models = tuple([await _entry(target.brand, model, fetch) for model in target.models])
    first = models[0]
    return CatalogIds(
        brand=CatalogEntry(brand_id=first.brand_id, brand_slug=first.brand_slug), models=models
    )


def clear_cache() -> None:
    """Для тестів: забути все, що процес дізнався про каталог."""
    _CACHE.clear()


async def _entry(brand: str, model: str | None, fetch: Fetch) -> CatalogEntry:
    key = (brand, model)
    cached = _CACHE.get(key)
    if isinstance(cached, CatalogEntry):
        return cached
    label = f"{brand}/{model}" if model else brand
    if isinstance(cached, float) and time.monotonic() - cached < NEGATIVE_TTL_SECONDS:
        raise AutoRiaUnmappableError(f"«{label}» немає в каталозі AUTO.RIA (з кешу)")

    path = CATALOG_PATH.format(brand=brand) + (f"{model}/" if model else "")
    try:
        html, final_path = await fetch(path)
    except AutoRiaHTTPError as exc:
        if exc.status_code != 404:
            raise
        html, final_path = "", path

    brand_id, model_id = parse_catalog_ids(html)
    slugs = [part for part in final_path.strip("/").split("/") if part]
    # Очікуємо `uk/legkovie/{brand}[/{model}]`. Переадресація з моделі на саму
    # марку (так сайт поводиться з невідомою моделлю) — це «моделі немає».
    canonical_brand = slugs[2] if len(slugs) >= 3 else None
    canonical_model = slugs[3] if len(slugs) >= 4 else None
    found = brand_id is not None and canonical_brand is not None
    if model is not None:
        found = found and model_id is not None and canonical_model is not None
    if not found:
        _CACHE[key] = time.monotonic()
        logger.warning("AUTO.RIA: «%s» немає в каталозі (%s → %s)", label, path, final_path)
        raise AutoRiaUnmappableError(f"«{label}» немає в каталозі AUTO.RIA")

    entry = CatalogEntry(
        brand_id=brand_id,  # type: ignore[arg-type]  # перевірено в `found`
        brand_slug=canonical_brand,  # type: ignore[arg-type]
        model_id=model_id if model is not None else None,
        model_slug=canonical_model if model is not None else None,
    )
    _CACHE[key] = entry
    logger.info("AUTO.RIA: «%s» → марка %s, модель %s", label, entry.brand_id, entry.model_id)
    return entry


def _category_name(category_id: int) -> str | None:
    snapshot = load_categories()
    if snapshot is None:
        return None
    for category in snapshot.items:
        if category.id == category_id:
            return category.name
    return None
