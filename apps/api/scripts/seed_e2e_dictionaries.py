"""Наповнити кеш довідників OLX — щоб e2e-тести не ходили в живий OLX.

**Навіщо взагалі.** Форма фільтра тримається на `/dictionaries/*`, а сервіс
довідників має чіткий порядок джерел (`app/services/dictionaries.py`): свіжий
кеш → OLX → протухлий кеш → закомічений снімок. На порожньому кеші другим
кроком іде **справжній запит до чужого продакшну** — і кожен прогін e2e бив би
по OLX. Тому перед тестами кеш заповнюється тут, з `fetched_at = зараз`: усі
чотири довідники стають «свіжими», і до OLX справа не доходить взагалі.

**Звідки дані.** Області, райони, категорії й фільтри категорій — із тих самих
снімків, що вже лежать у репозиторії (`app/olx/data/`), тобто це справжні дані
OLX, а не вигадані. Міст у снімку немає навмисно (29 798 записів, ~2.8 МБ —
див. `app/olx/snapshots.py`), тому для них тут лежить маленький набір справжніх
міст трьох областей: рівно стільки, скільки потрібно, щоб перевірити каскад
«область → місто → район».

Скрипт ідемпотентний: запускати можна скільки завгодно разів.

    docker compose run --rm api python scripts/seed_e2e_dictionaries.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from pydantic import BaseModel

# Скрипт запускають як файл (`python scripts/...`), а не як модуль пакета —
# так само, як `refresh_olx_dictionaries.py`.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.logging import configure_logging
from app.core.redis import close_redis, redis_client
from app.olx import snapshots as snapshot_files
from app.olx.dictionaries import OlxCity
from app.services.dictionaries import cache_key

logger = logging.getLogger("seed_e2e_dictionaries")

#: Міста, які бачать e2e-тести. Дві області з містами-мільйонниками (у них є
#: райони — це те, на чому перевіряється третій рівень каскаду) і одна без
#: жодного міста з районами. Ідентифікатори справжні: саме за ними в снімку
#: `geo.json` лежать райони Києва та Львова.
_CITIES: Final[dict[int, list[dict[str, object]]]] = {
    # Київська область
    25: [
        {"id": 268, "name": "Київ", "normalized_name": "kiev", "has_districts": True},
        {"id": 60, "name": "Біла Церква", "normalized_name": "belayatserkov"},
        {"id": 4711, "name": "Бровари", "normalized_name": "brovary"},
        {"id": 5122, "name": "Ірпінь", "normalized_name": "irpen"},
    ],
    # Львівська область
    5: [
        {"id": 176, "name": "Львів", "normalized_name": "lvov", "has_districts": True},
        {"id": 1076, "name": "Дрогобич", "normalized_name": "drogobych"},
        {"id": 1116, "name": "Стрий", "normalized_name": "stryy"},
    ],
    # Вінницька область — навмисно без жодного міста з районами: на ній
    # перевіряється, що поле «Район» узагалі не з'являється.
    24: [
        {"id": 6, "name": "Вінниця", "normalized_name": "vinnica"},
        {"id": 1440, "name": "Жмеринка", "normalized_name": "zhmerinka"},
    ],
}


def _document(items: Iterable[BaseModel], *, fetched_at: datetime) -> str:
    """Запис у форматі, який читає `DictionaryService._read_cache`."""
    return json.dumps(
        {
            "fetched_at": fetched_at.isoformat(),
            "items": [item.model_dump(mode="json") for item in items],
        },
        ensure_ascii=False,
    )


async def _write(key: str, items: Iterable[BaseModel], *, fetched_at: datetime) -> None:
    payload = _document(items, fetched_at=fetched_at)
    await redis_client.setex(cache_key(key), settings.dictionary_cache_retention_seconds, payload)


async def seed() -> None:
    now = datetime.now(UTC)

    regions = snapshot_files.load_regions()
    categories = snapshot_files.load_categories()
    if regions is None or categories is None:
        raise SystemExit(
            "Снімки довідників не читаються — без них наповнювати кеш нема чим. "
            "Перевір app/olx/data/."
        )

    await _write("regions", regions.items, fetched_at=now)
    logger.info("Області: %s записів", len(regions.items))

    await _write("categories", categories.items, fetched_at=now)
    logger.info("Категорії: %s записів", len(categories.items))

    for region_id, raw_cities in _CITIES.items():
        cities = [OlxCity.model_validate(city) for city in raw_cities]
        await _write(f"cities:{region_id}", cities, fetched_at=now)
        logger.info("Міста області %s: %s записів", region_id, len(cities))

        # Райони кешуються для КОЖНОГО міста, навіть якщо їх немає: інакше
        # перший же вибір міста без районів пішов би за ними в OLX.
        for city in cities:
            districts = snapshot_files.load_districts(city.id)
            items = districts.items if districts else ()
            await _write(f"districts:{city.id}", items, fetched_at=now)
            logger.info("Райони міста %s (%s): %s", city.id, city.name, len(items))

    # Фільтри категорій — рівно ті, що є в снімку. Тут кеш обов'язковий з тієї
    # ж причини, що й для решти: вибір категорії у формі веде за описом
    # фільтрів, і на порожньому кеші це був би живий запит в OLX на кожен
    # прогін. Категорій поза снімком e2e не чіпають.
    for category_id in snapshot_files.SNAPSHOT_CATEGORY_IDS:
        filters = snapshot_files.load_category_filters(category_id)
        if filters is None:
            logger.warning("Фільтрів категорії %s немає в снімку — пропускаю", category_id)
            continue
        await _write(f"category-filters:{category_id}", filters.items, fetched_at=now)
        logger.info("Фільтри категорії %s: %s записів", category_id, len(filters.items))


async def main() -> None:
    configure_logging()
    try:
        await seed()
    finally:
        await close_redis()
    logger.info("Кеш довідників наповнено — e2e працюватимуть без запитів до OLX")


if __name__ == "__main__":
    asyncio.run(main())
