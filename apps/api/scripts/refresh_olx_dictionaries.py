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

Що робить: ходить в OLX за областями, районами й деревом категорій, звіряє
результат із поточними снімками, друкує різницю й перезаписує файли. Міст у
снімку немає навмисно (29 798 записів, ~2.8 МБ) — чому саме так, написано в
докстрінгу `app/olx/snapshots.py`.

`--dry-run` показує різницю, нічого не записуючи.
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
    GEO_SNAPSHOT_PATH,
    load_categories,
    load_regions,
    write_snapshot,
)

logger = logging.getLogger("refresh-dictionaries")

GEO_SOURCE = "/api/v1/geo-encoder/"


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
        choices=["geo", "categories"],
        help="оновити лише один снімок (за замовчуванням — обидва)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")

    current_regions = load_regions()
    current_categories = load_categories()

    try:
        async with OlxClient() as client:
            if args.only != "categories":
                geo = await collect_geo(client)
                report_diff(
                    "Області",
                    {region.id for region in (current_regions.items if current_regions else ())},
                    {int(region["id"]) for region in geo["regions"]},
                )
                if not args.dry_run:
                    write_snapshot(GEO_SNAPSHOT_PATH, geo)
                    logger.info("Записано %s", GEO_SNAPSHOT_PATH)

            if args.only != "geo":
                categories = await collect_categories(client)
                report_diff(
                    "Категорії",
                    {item.id for item in (current_categories.items if current_categories else ())},
                    {int(item["id"]) for item in categories["categories"]},
                )
                if not args.dry_run:
                    write_snapshot(CATEGORIES_SNAPSHOT_PATH, categories)
                    logger.info("Записано %s", CATEGORIES_SNAPSHOT_PATH)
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
