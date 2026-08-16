#!/usr/bin/env python
"""Оновити закомічені снімки довідників OLX (`app/olx/data/`).

```bash
make refresh-dictionaries          # у контейнері
uv run python scripts/refresh_olx_dictionaries.py --dry-run
```

Запускається **людиною**, а не за розкладом, і це принципово: дерево категорій
вишкрібається з HTML, тобто розбір може зламатися від будь-якого релізу
фронтенду OLX. Фонова задача в такому разі мовчки лишила б порожній снімок
уночі; людина побачить помилку й вирішить, що з нею робити.

Що робить: ходить в OLX за областями, районами, деревом категорій і описом
фільтрів популярних категорій, звіряє результат із поточними снімками, друкує
різницю й перезаписує файли. Міст у снімку немає навмисно (29 798 записів,
~2.8 МБ) — чому саме так, написано в докстрінгу `app/olx/snapshots.py`.

⚠️ **Фільтри знімаються не для всіх категорій**, а лише для
`SNAPSHOT_CATEGORY_IDS` (15 із 2202). Повний довідник — це 2202 запити,
~73 хвилини стуку в чужий продакшн і 7.9–12.3 МБ у git (`docs/olx-api/
README.md`, §4.3.7). Обмеження живе в `app/olx/snapshots.py` поруч зі списком,
щоб «а давайте всі» вимагало свідомої зміни константи, а не прапорця.

`--dry-run` показує різницю, нічого не записуючи; `--only` обмежує одним
снімком (`geo`, `categories`, `filters`).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Скрипт запускають як файл (`python scripts/...`), а не як модуль пакета,
# тому корінь застосунку треба додати в шлях самому.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.olx import OlxClient, OlxError
from app.olx.dictionaries import CATEGORIES_PAGE_PATH
from app.olx.snapshots import (
    CATEGORIES_SNAPSHOT_PATH,
    CATEGORY_FILTERS_SNAPSHOT_PATH,
    GEO_SNAPSHOT_PATH,
    SNAPSHOT_CATEGORY_IDS,
    load_categories,
    load_category_filters,
    load_regions,
    write_snapshot,
)

logger = logging.getLogger("refresh-dictionaries")

GEO_SOURCE = "/api/v1/geo-encoder/"
FILTERS_SOURCE = "/api/v1/offers/?category_id=<id>&limit=1&return_filters=true"
SNAPSHOTS = ("geo", "categories", "filters")


async def collect_geo(client: OlxClient) -> dict[str, Any]:
    """Області та райони. Міста читаються лише щоб дізнатися, де райони є."""
    regions = await client.fetch_regions()
    logger.info("Областей: %s", len(regions))

    districts: dict[str, list[dict[str, Any]]] = {}
    total_cities = 0
    for region in regions:
        cities = await client.fetch_cities(region.id)
        total_cities += len(cities)
        with_districts = [city for city in cities if city.has_districts]
        logger.info(
            "  %-28s міст: %5s, з районами: %s", region.name, len(cities), len(with_districts)
        )
        for city in with_districts:
            found = await client.fetch_districts(city.id)
            if found:
                districts[str(city.id)] = [item.model_dump(mode="json") for item in found]

    logger.info(
        "Разом: %s міст, %s міст із районами, %s районів",
        total_cities,
        len(districts),
        sum(len(items) for items in districts.values()),
    )
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "source": GEO_SOURCE,
        "note": "Міст тут немає навмисно: 29 798 записів (~2.8 МБ). Див. app/olx/snapshots.py.",
        "regions": [region.model_dump(mode="json") for region in regions],
        # Ключі — id міста рядком (JSON не має цілочисельних ключів).
        "districts": dict(sorted(districts.items(), key=lambda item: int(item[0]))),
    }


async def collect_categories(client: OlxClient) -> dict[str, Any]:
    categories = await client.fetch_categories()
    top_level = [category for category in categories if category.parent_id is None]
    logger.info("Категорій: %s (верхнього рівня: %s)", len(categories), len(top_level))
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "source": CATEGORIES_PAGE_PATH,
        "categories": [
            category.model_dump(mode="json")
            for category in sorted(categories, key=lambda item: item.id)
        ],
    }


async def collect_category_filters(client: OlxClient) -> dict[str, Any]:
    """Опис фільтрів для короткого списку категорій (`SNAPSHOT_CATEGORY_IDS`).

    Один запит на категорію, з паузою самого клієнта — тобто ~30 секунд на 15
    категорій. Цикл по всьому дереву тут не передбачений навмисно: див.
    докстрінг модуля.
    """
    categories: dict[str, list[dict[str, Any]]] = {}
    for category_id in SNAPSHOT_CATEGORY_IDS:
        filters = await client.fetch_category_filters(category_id)
        categories[str(category_id)] = [item.model_dump(mode="json") for item in filters]
        logger.info("  %-6s фільтрів: %2s", category_id, len(filters))

    logger.info(
        "Категорій у снімку: %s, фільтрів разом: %s",
        len(categories),
        sum(len(items) for items in categories.values()),
    )
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "source": FILTERS_SOURCE,
        "note": (
            "Не всі 2202 категорії, а лише SNAPSHOT_CATEGORY_IDS: повний довідник — "
            "2202 запити (~73 хв) і 7.9–12.3 МБ. Див. app/olx/snapshots.py."
        ),
        "categories": categories,
    }


def report_filters_diff(after: dict[str, list[dict[str, Any]]]) -> None:
    """Що змінилося в описі кожної категорії.

    Різниця тут інформативніша, ніж у решті снімків: категорії ті самі завжди
    (список зашитий), а от **фільтри всередині** якраз і живуть своїм життям.
    Зникле поле означає, що чийсь збережений фільтр почав давати 400.
    """
    if not CATEGORY_FILTERS_SNAPSHOT_PATH.exists():
        logger.info("Снімка фільтрів ще не було — усі %s категорій нові", len(after))
        return

    for category_id, items in after.items():
        current = load_category_filters(int(category_id))
        before = {item.name for item in current.items} if current else set()
        names = {str(item["name"]) for item in items}
        added, removed = sorted(names - before), sorted(before - names)
        if not added and not removed:
            continue
        logger.info(
            "  %-6s +%s / -%s%s%s",
            category_id,
            len(added),
            len(removed),
            f", додані: {added}" if added else "",
            f", зниклі: {removed}" if removed else "",
        )


def report_diff(name: str, before: set[int], after: set[int]) -> None:
    """Що змінилося порівняно з поточним снімком.

    Різниця важливіша за сам факт оновлення: якщо дерево раптом «схудло» на
    півтори тисячі вузлів, це не оновлення, а зламаний розбір.
    """
    added = sorted(after - before)
    removed = sorted(before - after)
    if not added and not removed:
        logger.info("%s: без змін (%s записів)", name, len(after))
        return
    logger.info(
        "%s: було %s, стало %s (+%s / -%s)", name, len(before), len(after), len(added), len(removed)
    )
    if added:
        logger.info("  додані id: %s", added[:20])
    if removed:
        logger.warning("  зниклі id: %s", removed[:20])


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="показати різницю, нічого не записуючи"
    )
    parser.add_argument(
        "--only",
        choices=SNAPSHOTS,
        help="оновити лише один снімок (за замовчуванням — усі)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")

    wanted = {args.only} if args.only else set(SNAPSHOTS)
    current_regions = load_regions()
    current_categories = load_categories()

    try:
        async with OlxClient() as client:
            if "geo" in wanted:
                geo = await collect_geo(client)
                report_diff(
                    "Області",
                    {region.id for region in (current_regions.items if current_regions else ())},
                    {int(region["id"]) for region in geo["regions"]},
                )
                if not args.dry_run:
                    write_snapshot(GEO_SNAPSHOT_PATH, geo)
                    logger.info("Записано %s", GEO_SNAPSHOT_PATH)

            if "categories" in wanted:
                categories = await collect_categories(client)
                report_diff(
                    "Категорії",
                    {item.id for item in (current_categories.items if current_categories else ())},
                    {int(item["id"]) for item in categories["categories"]},
                )
                if not args.dry_run:
                    write_snapshot(CATEGORIES_SNAPSHOT_PATH, categories)
                    logger.info("Записано %s", CATEGORIES_SNAPSHOT_PATH)

            if "filters" in wanted:
                filters = await collect_category_filters(client)
                report_filters_diff(filters["categories"])
                if not args.dry_run:
                    write_snapshot(CATEGORY_FILTERS_SNAPSHOT_PATH, filters)
                    logger.info("Записано %s", CATEGORY_FILTERS_SNAPSHOT_PATH)
    except OlxError as exc:
        logger.error("OLX не віддав довідник (%s): %s", type(exc).__name__, exc)
        return 1

    if args.dry_run:
        logger.info("--dry-run: файли не змінено")
    else:
        # Снімок без перевірки людиною — це той самий мовчазний збій, тільки
        # закомічений. Тому скрипт не комітить нічого сам.
        logger.info("Готово. Перевір `git diff` перед комітом.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
