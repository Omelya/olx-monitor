#!/usr/bin/env python3
"""Масовий набір оголошень з OLX у `listings` — задача #1047.

Навіщо окремий скрипт, коли є штатний полінг. `FilterPoller` побудований під
**інкрементальний моніторинг**: перший прохід фільтра читає рівно одну сторінку
(«засіяння»), а далі догортання зупиняється, щойно найстаріше оголошення
сторінки вже відоме цьому фільтру (`app/services/polling.py`, `_fetch`/`more`).
Для стрічки, яку опитують раз на п'ять хвилин, це правильно й дешево. Для
разового набору датасету — навпаки: скільки разів не викликай `poll_filter`,
глибше за першу сторінку він на усталеному фільтрі не піде.

Тому тут власний цикл пагінації, але **чужих транспорту й запису немає**:

* ходить той самий `OlxClient` — з його паузою ввічливості
  (`OLX_MIN_REQUEST_INTERVAL_SECONDS`), ретраями, `Retry-After` і обхідним TLS
  (`app/olx/tls.py`; без нього CloudFront віддає 403);
* пише той самий `ListingStore.save_many` — тобто те саме відображення
  `Offer → listings`, той самий upsert по `uq_listings_source_olx_id` і ті самі
  зліпки. Другої правди про те, «як виглядає рядок `listings`», не заводиться.

**Стеля OLX і навіщо шардинг.** `offset` жорстко обмежений 1000 (`MAX_OFFSET`),
тобто один набір параметрів віддає щонайбільше ~1050 оголошень, скільки б їх не
було насправді. Марки з постановки задачі мають по 2–8 тисяч пропозицій, тож
«категорія цілком» упреться в стелю і втратить більшість. Рішення — різати
запит на шарди по областях: у кожного шарда власне вікно `offset ≤ 1000`, а
25 областей перекривають країну без перетинів.

**Ввічливість.** Паузу тримає сам клієнт, конкурентності тут немає взагалі —
шарди йдуть послідовно, один запит за іншим. `--max-pages` обрізає глибину
кожного шарда, `--dry-run` показує план і сумарну кількість запитів, нічого не
качаючи.

```bash
# скільки це коштуватиме запитів і що взагалі є в наявності
uv run python scripts/harvest_listings.py --dry-run

# власне набір: усі марки, усі області
uv run python scripts/harvest_listings.py

# вужче — дві марки, глибина 5 сторінок на шард
uv run python scripts/harvest_listings.py --brand Kia --brand BMW --max-pages 5
```
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from sqlalchemy import select

from app.core.db import dispose_engine, session_factory
from app.models import Filter, User
from app.olx.client import MAX_LIMIT, MAX_OFFSET, OlxClient
from app.olx.errors import OlxError
from app.schemas.filter import FilterParams
from app.services.listings import ListingStore

logger = logging.getLogger("harvest")

API_ROOT: Final = Path(__file__).resolve().parents[1]
CATEGORIES_FILE: Final = API_ROOT / "app" / "olx" / "data" / "categories.json"
GEO_FILE: Final = API_ROOT / "app" / "olx" / "data" / "geo.json"

#: Піддерево легкових авто: `parent_id=108` — це 96 категорій-марок.
CARS_PARENT_ID: Final = 108

#: Марки за замовчуванням — наймасовіші на ринку України й ті, де всередині
#: однієї марки багато різних моделей (саме це й треба міряти).
DEFAULT_BRANDS: Final[tuple[str, ...]] = (
    "Kia",
    "BMW",
    "Volkswagen",
    "Toyota",
    "Mercedes-Benz",
    "Audi",
    "Hyundai",
    "Renault",
    "Skoda",
    "Nissan",
)

#: Скільки сторінок максимум читати з одного шарда. 21 × 50 = 1050 — рівно
#: стеля `MAX_OFFSET`, глибше OLX не пускає в принципі.
MAX_PAGES_CEILING: Final = MAX_OFFSET // MAX_LIMIT + 1

#: Власник фільтрів, які створює скрипт. Фільтри тут — не продуктова сутність,
#: а запис про те, який зріз набирали; на них ніхто не підписаний.
HARVEST_EMAIL: Final = "harvest@olx-monitor.local"


@dataclass(slots=True)
class ShardResult:
    """Підсумок одного шарда (марка × область)."""

    brand: str
    category_id: int
    region_id: int
    region_name: str
    available: int = 0
    pages: int = 0
    requests: int = 0
    fetched: int = 0
    stored: int = 0
    error: str | None = None


@dataclass(slots=True)
class HarvestReport:
    """Підсумок усього прогону."""

    shards: list[ShardResult] = field(default_factory=list)

    @property
    def requests(self) -> int:
        return sum(shard.requests for shard in self.shards)

    @property
    def stored(self) -> int:
        return sum(shard.stored for shard in self.shards)

    @property
    def failed(self) -> list[ShardResult]:
        return [shard for shard in self.shards if shard.error]


def _load_brands() -> dict[str, int]:
    """Назва марки → `category_id`, лише прямі діти 108."""
    payload = json.loads(CATEGORIES_FILE.read_text(encoding="utf-8"))
    return {
        category["name"]: category["id"]
        for category in payload["categories"]
        if category.get("parent_id") == CARS_PARENT_ID
    }


def _load_regions() -> list[dict[str, Any]]:
    payload = json.loads(GEO_FILE.read_text(encoding="utf-8"))
    return list(payload["regions"])


async def _harvest_shard(
    olx: OlxClient,
    store: ListingStore,
    *,
    brand: str,
    category_id: int,
    region: dict[str, Any],
    max_pages: int,
) -> ShardResult:
    """Вичитати один шард до кінця видачі або до `max_pages`.

    Пагінація тут «тупа» навмисно: читаємо, доки OLX віддає `links.next` і
    сторінка не порожня. Предиката «зупинись на відомому» немає — він потрібен
    моніторингу, а нам треба саме повний зріз.
    """
    result = ShardResult(
        brand=brand,
        category_id=category_id,
        region_id=region["id"],
        region_name=region["name"],
    )
    params = FilterParams(category_id=category_id, region_id=region["id"])
    offset = 0

    for _ in range(max_pages):
        try:
            page = await olx.search(params, limit=MAX_LIMIT, offset=offset)
        except OlxError as exc:
            # Шард, що впав, не має валити весь прогін: решта областей ні в
            # чому не винна, а факт збою піде у звіт із числами.
            result.error = f"{type(exc).__name__}: {exc}"
            logger.warning("%s / %s: %s", brand, region["name"], result.error)
            break

        result.requests += 1
        result.pages += 1
        if result.available == 0 and page.visible_total_count is not None:
            result.available = page.visible_total_count

        if not page.offers:
            break

        result.fetched += len(page.offers)
        stored = await store.save_many(page.offers)
        result.stored += len(stored)

        if not page.has_next:
            break
        offset += MAX_LIMIT
        if offset > MAX_OFFSET:
            break

    return result


async def _ensure_filters(brands: dict[str, int]) -> None:
    """Завести фільтр на кожну марку — запис про те, який зріз набирали.

    Полінг їх не чіпатиме: `is_active=False`. Це саме слід у БД, а не робоча
    підписка, тому й власник — технічний.
    """
    async with session_factory() as session:
        user = await session.scalar(select(User).where(User.email == HARVEST_EMAIL))
        if user is None:
            user = User(
                email=HARVEST_EMAIL,
                # Скрипт логіном не користується, а валідного хеша тут і не
                # треба: рядок свідомо не є жодним із форматів passlib.
                password_hash="!harvest-no-login",
                is_active=False,
            )
            session.add(user)
            await session.flush()

        existing = set(
            (await session.scalars(select(Filter.name).where(Filter.user_id == user.id))).all()
        )
        for brand, category_id in brands.items():
            name = f"[harvest] {brand}"
            if name in existing:
                continue
            session.add(
                Filter(
                    user_id=user.id,
                    name=name,
                    params={"category_id": category_id},
                    is_active=False,
                )
            )
        await session.commit()


async def harvest(
    *,
    brands: dict[str, int],
    regions: list[dict[str, Any]],
    max_pages: int,
) -> HarvestReport:
    report = HarvestReport()
    await _ensure_filters(brands)

    async with OlxClient() as olx, session_factory() as session:
        store = ListingStore(session)
        for brand, category_id in brands.items():
            for region in regions:
                shard = await _harvest_shard(
                    olx,
                    store,
                    brand=brand,
                    category_id=category_id,
                    region=region,
                    max_pages=max_pages,
                )
                # Коміт на шард, а не на весь прогін: прогін довгий, і падіння
                # на сотому шарді не повинне стирати дев'яносто дев'ять.
                await session.commit()
                report.shards.append(shard)
                logger.info(
                    "%s / %s: %s оголошень (з %s доступних) за %s сторінок%s",
                    brand,
                    region["name"],
                    shard.stored,
                    shard.available,
                    shard.pages,
                    f" — ПОМИЛКА {shard.error}" if shard.error else "",
                )

    return report


async def _plan(brands: dict[str, int], regions: list[dict[str, Any]], max_pages: int) -> int:
    """Скільки запитів коштуватиме прогін — оцінка зверху, без походу в мережу."""
    shards = len(brands) * len(regions)
    print(f"Марок: {len(brands)} × областей: {len(regions)} = {shards} шардів")
    print(f"Глибина: до {max_pages} сторінок × {MAX_LIMIT} оголошень на шард")
    print(f"Стеля запитів: {shards * max_pages}")
    print(f"Марки: {', '.join(f'{name} ({cid})' for name, cid in brands.items())}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--brand",
        action="append",
        dest="brands",
        metavar="НАЗВА",
        help=(
            f"Марка з піддерева {CARS_PARENT_ID}; можна кілька разів. "
            f"Дефолт — {len(DEFAULT_BRANDS)} наймасовіших."
        ),
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=MAX_PAGES_CEILING,
        help=f"Сторінок на шард (1..{MAX_PAGES_CEILING}). Дефолт — стеля OLX.",
    )
    parser.add_argument(
        "--region",
        action="append",
        type=int,
        dest="regions",
        metavar="ID",
        help="Обмежити областями за id; можна кілька разів. Дефолт — усі 25.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Показати план і вийти")
    return parser


async def _main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    catalogue = _load_brands()
    wanted = args.brands or list(DEFAULT_BRANDS)
    unknown = [name for name in wanted if name not in catalogue]
    if unknown:
        print(
            f"Помилка: немає таких марок у піддереві {CARS_PARENT_ID}: {', '.join(unknown)}",
            file=sys.stderr,
        )
        return 2
    brands = {name: catalogue[name] for name in wanted}

    max_pages = max(1, min(args.max_pages, MAX_PAGES_CEILING))
    regions = _load_regions()
    if args.regions:
        regions = [region for region in regions if region["id"] in set(args.regions)]
        if not regions:
            print("Помилка: жодна з указаних областей не знайшлася", file=sys.stderr)
            return 2

    try:
        if args.dry_run:
            return await _plan(brands, regions, max_pages)

        report = await harvest(brands=brands, regions=regions, max_pages=max_pages)
        print(
            f"\nЗбережено {report.stored} оголошень за {report.requests} запитів "
            f"({len(report.shards)} шардів, збоїв: {len(report.failed)})"
        )
        for shard in report.failed:
            print(f"  ✗ {shard.brand} / {shard.region_name}: {shard.error}", file=sys.stderr)
    finally:
        await dispose_engine()
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
