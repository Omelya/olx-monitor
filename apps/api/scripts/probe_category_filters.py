#!/usr/bin/env python3
"""Розвідка категорійних фільтрів OLX (`return_filters=true`) — задача #462.

Чим відрізняється від `docs/olx-api/probe.py`: той скрипт stdlib-ний і ходить
через `urllib`, бо писався до появи клієнта. Цей навмисно використовує **наш**
`OlxClient` — інакше перевірка нічого не варта: WAF CloudFront ріже і ALPN у
TLS ClientHello, і бібліотечний `User-Agent` (`app/olx/tls.py`, §2.1 розвідки).
Тобто скрипт заразом перевіряє, що робочий транспорт усе ще робочий.

Що вміє:

```bash
uv run python scripts/probe_category_filters.py describe 1602 108
uv run python scripts/probe_category_filters.py verify        # чи справді фільтрують
uv run python scripts/probe_category_filters.py inherit       # успадкування по дереву
uv run python scripts/probe_category_filters.py cost          # оцінка обсягу довідника
```

**Ввічливість.** Паузу тримає сам `OlxClient`
(`OLX_MIN_REQUEST_INTERVAL_SECONDS`, 2 с за замовчуванням), а відповіді
кешуються в `.probe-cache/` (у git не потрапляє). Повторний запуск за
замовчуванням **не створює навантаження на olx.ua** — читає з кешу; `--no-cache`
змушує піти наживо.

⚠️ Циклу по всіх 2202 категоріях тут немає навмисно: це 2202 запити й ~73
хвилини стуку в чужий продакшн (§4.3.7). `cost` рахує оцінку на вибірці.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import itertools
import json
import logging
import random
import statistics
import sys
from pathlib import Path
from typing import Any, Final

from app.olx.client import OlxClient
from app.olx.errors import OlxError

logger = logging.getLogger("probe")

API_ROOT: Final = Path(__file__).resolve().parents[1]
CACHE_DIR: Final = API_ROOT / ".probe-cache"
CATEGORIES_FILE: Final = API_ROOT / "app" / "olx" / "data" / "categories.json"
OFFERS_PATH: Final = "/api/v1/offers/"

#: Скільки категорій кожного рівня брати для оцінки обсягу. 5 × 4 рівні = 20
#: запитів — достатньо для порядку величини й дешево для OLX.
SAMPLE_PER_LEVEL: Final = 5
#: Фіксований seed: та сама вибірка при кожному запуску, інакше «оцінка»
#: змінювалася б від прогону до прогону й нічого не доводила.
SAMPLE_SEED: Final = 462


def load_categories() -> dict[int, dict[str, Any]]:
    """Снапшот дерева категорій (`app/olx/data/categories.json`)."""
    document = json.loads(CATEGORIES_FILE.read_text(encoding="utf-8"))
    return {item["id"]: item for item in document["categories"]}


async def fetch_raw(client: OlxClient, query: dict[str, Any], *, use_cache: bool = True) -> Any:
    """Сира відповідь `/api/v1/offers/` з кешем на диску."""
    key = hashlib.sha256(json.dumps(query, sort_keys=True).encode()).hexdigest()[:20]
    cache_file = CACHE_DIR / f"{key}.json"
    if use_cache and cache_file.exists():
        return json.loads(cache_file.read_text(encoding="utf-8"))

    payload = await client._get_json(
        OFFERS_PATH, {name: str(value) for name, value in query.items()}
    )
    CACHE_DIR.mkdir(exist_ok=True)
    cache_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


async def fetch_filters(
    client: OlxClient, category_id: int, *, use_cache: bool = True
) -> list[dict[str, Any]] | None:
    """`metadata.filters` категорії.

    `None` — це **не** помилка: для частини категорій (напр. 3428 «Оренда та
    прокат») ключа `filters` у `metadata` просто немає (§4.3.6).
    """
    payload = await fetch_raw(
        client,
        {"category_id": category_id, "limit": 1, "return_filters": "true"},
        use_cache=use_cache,
    )
    return (payload.get("metadata") or {}).get("filters")


async def visible_total(
    client: OlxClient, query: dict[str, Any], *, use_cache: bool = True
) -> int | str | None:
    """`visible_total_count` або текст помилки — критерій «фільтр працює» (§3.1)."""
    try:
        payload = await fetch_raw(client, {**query, "limit": 1}, use_cache=use_cache)
    except OlxError as exc:
        return f"ERR {type(exc).__name__}: {exc}"
    return (payload.get("metadata") or {}).get("visible_total_count")


# ─────────────────────────────── команди ───────────────────────────────


async def cmd_describe(client: OlxClient, args: argparse.Namespace) -> None:
    """Опис фільтрів названих категорій — таблицею."""
    categories = load_categories()
    for category_id in args.category_ids:
        filters = await fetch_filters(client, category_id, use_cache=not args.no_cache)
        name = categories.get(category_id, {}).get("name", "?")
        if filters is None:
            print(f"\n=== {category_id} {name}: metadata.filters ВІДСУТНІЙ (нормально, §4.3.6)")
            continue
        print(f"\n=== {category_id} {name}: {len(filters)} фільтрів")
        for item in filters:
            values = item.get("values") or []
            constraint = (item.get("constraints") or {}).get("type")
            print(
                f"  {item['name']:44} type={item['type']:11} "
                f"constraints={constraint!s:8} значень={len(values):<4} {item['label']!r}"
            )


async def cmd_verify(client: OlxClient, args: argparse.Namespace) -> None:
    """Чи справді описані фільтри звужують видачу (§4.3.4).

    Саме та перевірка, що відрізняє робочий параметр від мовчки
    проігнорованого: дивимося не на код відповіді, а на `visible_total_count`.
    """
    use_cache = not args.no_cache
    checks: tuple[tuple[str, dict[str, Any]], ...] = (
        ("1602 база", {"category_id": 1602}),
        ("1602 площа від 200 м²", {"category_id": 1602, "filter_float_total_area:from": 200}),
        ("1602 площа до 60 м²", {"category_id": 1602, "filter_float_total_area:to": 60}),
        ("1602 площа = 100 (рівність!)", {"category_id": 1602, "filter_float_total_area": 100}),
        ("1602 ОДРУКІВКА в імені", {"category_id": 1602, "filter_float_total_are:from": 200}),
        ("1602 price float (робочий)", {"category_id": 1602, "filter_float_price:from": 500000}),
        ("1602 price enum (пустишка)", {"category_id": 1602, "filter_enum_price:from": 500000}),
        ("108 база", {"category_id": 108}),
        ("108 рік випуску від 2020", {"category_id": 108, "filter_float_motor_year:from": 2020}),
        ("108 пробіг до 50 тис.", {"category_id": 108, "filter_float_motor_mileage_thou:to": 50}),
        ("108 дизель (з індексом)", {"category_id": 108, "filter_enum_fuel_type[0]": "543"}),
        ("108 дизель (БЕЗ індексу)", {"category_id": 108, "filter_enum_fuel_type": "543"}),
        ("108 НЕВІДОМЕ значення enum", {"category_id": 108, "filter_enum_fuel_type": "999999"}),
        ("85 фільтр з ЧУЖОЇ категорії", {"category_id": 85, "filter_float_total_area:from": 100}),
    )
    print(f"{'перевірка':38} {'visible_total_count':>20}")
    for label, query in checks:
        print(f"{label:38} {await visible_total(client, query, use_cache=use_cache)!s:>20}")


async def cmd_inherit(client: OlxClient, args: argparse.Namespace) -> None:
    """Чи є набір батька підмножиною набору дитини (§4.3.6)."""
    categories = load_categories()
    use_cache = not args.no_cache
    branches = ((1, 1757, 1758), (1532, 108, 973))

    for branch in branches:
        names: dict[int, set[str]] = {}
        print()
        for category_id in branch:
            filters = await fetch_filters(client, category_id, use_cache=use_cache)
            names[category_id] = {item["name"] for item in (filters or [])}
            label = categories.get(category_id, {}).get("name", "?")
            print(f"  {category_id:<6} {label:26} фільтрів: {len(names[category_id])}")
        for parent, child in itertools.pairwise(branch):
            extra = names[child] - names[parent]
            missing = names[parent] - names[child]
            verdict = "⊆ так" if not missing else f"⊄ НІ, лише в батька: {sorted(missing)}"
            print(f"  {parent} → {child}: {verdict}; додалося {len(extra)}: {sorted(extra)}")


async def cmd_cost(client: OlxClient, args: argparse.Namespace) -> None:
    """Оцінка обсягу довідника на вибірці (§4.3.7).

    Свідомо **не** обходить усі 2202 категорії: це 2202 запити й ~73 хвилини
    навантаження на чужий сервіс заради числа, яке добре оцінюється вибіркою.
    """
    categories = load_categories()
    by_level: dict[int, list[int]] = {}
    for item in categories.values():
        by_level.setdefault(item["level"], []).append(item["id"])

    rng = random.Random(SAMPLE_SEED)
    sample = [
        category_id
        for level in sorted(by_level)
        for category_id in rng.sample(sorted(by_level[level]), SAMPLE_PER_LEVEL)
    ]

    sizes: list[int] = []
    counts: list[int] = []
    empty = 0
    labels: set[str] = set()
    value_labels: set[str] = set()

    for category_id in sample:
        filters = await fetch_filters(client, category_id, use_cache=not args.no_cache)
        if not filters:
            empty += 1
            continue
        sizes.append(len(json.dumps(filters, ensure_ascii=False).encode("utf-8")))
        counts.append(len(filters))
        for item in filters:
            labels.add(item["label"])
            for value in item.get("values") or []:
                value_labels.add(value.get("label"))

    total = len(categories)
    print(f"\nВибірка: {len(sample)} категорій, з них без фільтрів: {empty}")
    if not sizes:
        print("Жодна категорія у вибірці не має фільтрів — оцінювати нічого.")
        return
    print(
        f"Розмір JSON на категорію: медіана {statistics.median(sizes):.0f} B, "
        f"середнє {statistics.mean(sizes):.0f} B, максимум {max(sizes)} B"
    )
    print(f"Фільтрів на категорію:    медіана {statistics.median(counts)}, максимум {max(counts)}")
    print(f"Унікальних лейблів у вибірці: {len(labels)} фільтрів + {len(value_labels)} значень")
    print(
        f"\nЕкстраполяція на всі {total} категорій: "
        f"~{statistics.mean(sizes) * total / 1024 / 1024:.1f} МБ і {total} запитів "
        f"(~{total * 2 / 60:.0f} хв при паузі 2 с)"
    )
    print("Для порівняння: довідник міст (29 798 записів, ~2.8 МБ) у снапшот НЕ клали (§4.1).")


COMMANDS: Final = {
    "describe": cmd_describe,
    "verify": cmd_verify,
    "inherit": cmd_inherit,
    "cost": cmd_cost,
}


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=sorted(COMMANDS), help="що саме перевіряти")
    parser.add_argument(
        "category_ids", nargs="*", type=int, default=[], help="id категорій (для `describe`)"
    )
    parser.add_argument(
        "--no-cache", action="store_true", help="ігнорувати .probe-cache/ і піти в OLX наживо"
    )
    args = parser.parse_args()

    if args.command == "describe" and not args.category_ids:
        args.category_ids = [1602, 108]

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    async with OlxClient() as client:
        await COMMANDS[args.command](client, args)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
