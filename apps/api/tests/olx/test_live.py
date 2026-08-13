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
