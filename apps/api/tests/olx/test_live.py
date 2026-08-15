"""Живі запити в OLX. **Вимкнені за замовчуванням.**

`make test` не має стукати в чужий продакшн, тому маркер `live` виключений у
`addopts` (`pyproject.toml`). Запустити свідомо:

```bash
make test-live                     # або
docker compose run --rm api pytest -m live -v
```

Навіщо вони взагалі потрібні, якщо є офлайн-тести проти зразків: зразки
доводять, що ми **правильно розбираємо** збережений JSON, і нічого не кажуть
про те, чи клієнт узагалі живий. Схема OLX неофіційна й може змінитися будь-коли
без попередження — ось цей файл і є тим детектором. Тестів свідомо мало
(три запити з паузами), щоб перевірка була дешевою для OLX.

⚠️ Очікувано крихкі: конкретні id колись зникнуть, а WAF може відповісти 403 з
іншої країни (розвідка робилася з українського IP; чи ріже CloudFront
закордонні — не перевірено, див. «Відкриті питання», п.10).
"""

from __future__ import annotations

import pytest

from app.olx import OfferLiveness, OlxClient
from app.schemas.filter import FilterParams, SortBy

pytestmark = pytest.mark.live

#: Категорія «Смартфони / мобільні телефони» — найжвавіша з перевірених (§6.4).
SMARTPHONES_CATEGORY = 85

#: Id із розвідки (§7): сусідні оголошення, створені в ту саму секунду рік тому.
#: Одне зникло (410), сусіднього не існувало ніколи (404).
GONE_OFFER_ID = 893603830
NEVER_EXISTED_OFFER_ID = 1

#: Київська область і Київ — найстабільніші id гео-довідника (§4.1).
KYIV_REGION = 25
KYIV_CITY = 268
#: Скільки міст було в Київській області 13.08.2026. Точного збігу не чекаємо —
#: перевіряємо лише, що це «тисяча з чимось», а не обрізані 30.
KYIV_REGION_CITIES = 1189


async def test_live_search_returns_parsable_offers() -> None:
    """Клієнт живий: справжня видача розбирається в наші моделі без винятків."""
    params = FilterParams(category_id=SMARTPHONES_CATEGORY, sort_by=SortBy.CREATED_AT_DESC)

    async with OlxClient() as olx:
        page = await olx.search(params, limit=5)

    assert page.offers, "органічна видача не має бути порожньою"
    # `limit` стосується лише органіки — промо приходять понад нього (§3.4).
    assert len(page.offers) <= 5
    assert page.visible_total_count and page.visible_total_count > len(page.offers)

    for offer in page.offers:
        assert offer.id > 0
        assert offer.url.startswith("https://")
        assert offer.title
        assert offer.category_id == SMARTPHONES_CATEGORY
        assert offer.created_time is not None
        # Ціна може бути відсутня (вакансії) — але не в цій категорії.
        assert offer.price is not None


async def test_live_offer_liveness_states() -> None:
    """Три стани `GET /offers/{id}/` — 200 / 410 / 404 — і досі різні (§7)."""
    params = FilterParams(category_id=SMARTPHONES_CATEGORY, sort_by=SortBy.CREATED_AT_DESC)

    async with OlxClient() as olx:
        page = await olx.search(params, limit=1)
        active = await olx.check_offer(page.offers[0].id)
        gone = await olx.check_offer(GONE_OFFER_ID)
        unknown = await olx.check_offer(NEVER_EXISTED_OFFER_ID)

    assert active.liveness is OfferLiveness.ACTIVE
    assert active.offer is not None and active.offer.status == "active"
    # 410: оголошення точно існувало й зникло. Якщо тут раптом 404 — OLX змінив
    # поведінку, і трекінг стану доведеться переглядати.
    assert gone.liveness is OfferLiveness.GONE
    assert unknown.liveness is OfferLiveness.UNKNOWN


async def test_live_geo_dictionary_is_not_truncated() -> None:
    """Довідник міст приїжджає **повністю**, а не першими 30 записами (§4.1).

    Це той збій, який неможливо помітити з відповіді: обрізаний список має
    рівно такий самий вигляд, як повний. Офлайн-тести перевіряють нашу
    механіку подвоєння `limit`; цей — що сам OLX усе ще на неї реагує.
    """
    async with OlxClient() as olx:
        regions = await olx.fetch_regions()
        cities = await olx.fetch_cities(KYIV_REGION)
        districts = await olx.fetch_districts(KYIV_CITY)

    assert len(regions) == 25, "областей в Україні 25 — інша кількість означає зміну в OLX"
    assert {region.id for region in regions} >= {KYIV_REGION}

    assert len(cities) > 30, "довідник обрізано до дефолтної сторінки — `limit` не спрацював"
    # Порядок величини, а не точне число: села в OLX додають і прибирають.
    assert abs(len(cities) - KYIV_REGION_CITIES) < 300, len(cities)
    kyiv = next(city for city in cities if city.id == KYIV_CITY)
    assert kyiv.has_districts is True

    assert len(districts) == 10, "у Києва 10 районів"
    assert {district.city_id for district in districts} == {KYIV_CITY}


async def test_live_category_tree_is_still_in_the_html() -> None:
    """Дерево категорій усе ще вишкрібається з HTML (§4.2).

    Найкрихкіше місце всієї задачі: окремого API немає, і будь-який реліз
    фронтенду OLX може прибрати `__PRERENDERED_STATE__`. Якщо цей тест упав —
    працює снімок у `app/olx/data/categories.json`, але оновлювати його вже
    нічим, і треба шукати нове джерело.
    """
    async with OlxClient() as olx:
        categories = await olx.fetch_categories()

    assert len(categories) > 2000, f"дерево схудло до {len(categories)} — розбір зламався?"
    top_level = [category for category in categories if category.parent_id is None]
    assert len(top_level) == 16, "категорій верхнього рівня в OLX 16"
    # Назви саме українською — заради цього дерево й береться з HTML (§2.3).
    assert "Нерухомість" in {category.name for category in top_level}
