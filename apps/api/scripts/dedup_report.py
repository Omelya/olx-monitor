#!/usr/bin/env python
"""Прогнати дедуплікацію на реальній базі й показати, що вона знайшла.

```bash
docker compose exec api python scripts/dedup_report.py            # усе разом
docker compose exec api python scripts/dedup_report.py --no-hash  # без CDN
docker compose exec api python scripts/dedup_report.py --dry-run  # нічого не пише
```

Запускається **людиною**, і це головний інструмент калібрування порогів.
Цифри з голови тут гірші за відсутність фічі: поріг відстані Гемінга й поріг
схожості опису мають бути виміряні на живих оголошеннях, а знайдені пари —
показані з посиланнями на OLX, щоб людина могла очима перевірити, чи це справді
дублікати.

Три частини:

1. **Хешування** — доганяє чергу `listing_photos.phash IS NULL` циклом, доки
   вона не порожня або доки не вичерпається бюджет проходів.
2. **Пошук** — проганяє `DuplicateDetector` по всіх оголошеннях і проставляє
   `duplicate_of_id` (з `--dry-run` — лише рахує).
3. **Калібрування** — гістограма відстаней Гемінга й схожостей описів по
   **всіх** розглянутих парах, включно з відхиленими. Саме відхилені й
   показують, де поріг почне давати хибні спрацювання.

⚠️ **Пари з різних джерел у звіті не з'являться взагалі** — ні серед знайдених,
ні серед відхилених. Скрипт ходить через `DuplicateDetector`, а той шукає
кандидатів у межах одного `listings.source` (`app/dedup/detector.py`). Тобто
цим інструментом **не можна** поміряти, скільки бітів `phash` коштує чуже
перестиснення між сайтами, — а саме цей вимір і є однією з двох умов, за яких
рішення «не схлопувати між джерелами» варто переглядати. Коли до нього дійде,
знадобиться окремий прохід, який порівнює навмисно поперек джерел.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections import Counter
from pathlib import Path

from sqlalchemy import func, select

# Скрипт запускають як файл (`python scripts/...`), а не як модуль пакета,
# тому корінь застосунку треба додати в шлях самому.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.db import session_factory
from app.dedup import Candidate, DuplicateDetector, PhotoFetcher, PhotoHasher
from app.dedup.signals import verdict
from app.models import Listing, ListingPhoto

logger = logging.getLogger("dedup-report")

#: Скільки пачок хешування максимум прогнати за один запуск скрипта.
MAX_HASHING_PASSES = 40


async def hash_everything(*, max_passes: int) -> None:
    """Доганяти чергу хешування, доки вона не спорожніє."""
    async with PhotoFetcher() as fetcher:
        for number in range(max_passes):
            async with session_factory() as session:
                report = await PhotoHasher(session, fetcher).run()
            if not report.taken:
                logger.info("Черга хешування порожня після %s проходів", number)
                return
            logger.info(
                "Прохід %s: узято=%s, пораховано=%s, невдало=%s, здалися=%s",
                number + 1,
                report.taken,
                report.hashed,
                report.failed,
                report.gave_up,
            )
    logger.warning("Бюджет проходів вичерпано — у черзі ще лишилися фото")


async def photo_stats() -> None:
    async with session_factory() as session:
        total = await session.scalar(select(func.count()).select_from(ListingPhoto))
        hashed = await session.scalar(
            select(func.count()).select_from(ListingPhoto).where(ListingPhoto.phash.is_not(None))
        )
        distinct_hashes = await session.scalar(
            select(func.count(func.distinct(ListingPhoto.phash)))
        )
        broken = list(
            await session.execute(
                select(ListingPhoto.phash_error, func.count())
                .where(ListingPhoto.phash.is_(None), ListingPhoto.phash_error.is_not(None))
                .group_by(ListingPhoto.phash_error)
                .order_by(func.count().desc())
                .limit(5)
            )
        )
        shared = await session.scalar(
            select(func.count()).select_from(
                select(ListingPhoto.phash)
                .where(ListingPhoto.phash.is_not(None))
                .group_by(ListingPhoto.phash)
                .having(func.count(func.distinct(ListingPhoto.listing_id)) > 1)
                .subquery()
            )
        )

    print("\n── Фотографії ─────────────────────────────────────────────")
    print(f"  усього:                {total}")
    print(f"  похешовано:            {hashed}")
    print(f"  різних хешів:          {distinct_hashes}")
    print(f"  хешів у 2+ оголошеннях: {shared}")
    for error, count in broken:
        print(f"  не вдалося ({count}): {str(error)[:90]}")


async def detect(*, dry_run: bool) -> tuple[list[Candidate], Counter[str]]:
    """Пройтися по всіх оголошеннях; повертає всі розглянуті пари й лічильник правил."""
    async with session_factory() as session:
        listing_ids = list(await session.scalars(select(Listing.id).order_by(Listing.id)))
        detector = DuplicateDetector(session)

        pairs: list[Candidate] = []
        rules: Counter[str] = Counter()
        for listing_id in listing_ids:
            evidence = await detector.evidence(listing_id)
            pairs.extend(evidence)
            confirmed = [item for item in evidence if item.rule is not None]
            if not confirmed:
                continue
            rules[str(min(confirmed, key=lambda item: item.age).rule)] += 1
            if not dry_run:
                subject = await session.scalar(
                    select(Listing.duplicate_of_id).where(Listing.id == listing_id)
                )
                if subject is None:
                    await detector.resolve(listing_id)
        if dry_run:
            await session.rollback()
        else:
            await session.commit()
    return pairs, rules


def print_calibration(pairs: list[Candidate]) -> None:
    """Гістограми, заради яких усе це й затівалося."""
    distances = Counter(
        item.signals.photo_distance for item in pairs if item.signals.photo_distance is not None
    )
    print("\n── Відстань Гемінга між найближчою парою фото ──────────────")
    print("   (кожен рядок — скільки пар оголошень мають саме таку відстань)")
    for distance in sorted(distances):
        marker = " ← поріг" if distance == settings.dedup_phash_max_distance else ""
        print(
            f"  {distance:>3}: {'#' * min(distances[distance], 60)} {distances[distance]}{marker}"
        )

    buckets: Counter[str] = Counter()
    for item in pairs:
        similarity = item.signals.description_similarity
        if similarity is None:
            continue
        buckets[f"{int(similarity * 10) / 10:.1f}"] += 1
    print("\n── Схожість описів (pg_trgm similarity) ───────────────────")
    for bucket in sorted(buckets):
        print(f"  {bucket}: {'#' * min(buckets[bucket], 60)} {buckets[bucket]}")


async def print_examples(pairs: list[Candidate], *, limit: int) -> None:
    """Знайдені пари з посиланнями на OLX — щоб людина перевірила очима."""
    confirmed = [item for item in pairs if item.rule is not None]
    if not confirmed:
        print("\n── Знайдені пари ───────────────────────────────────────────\n  немає")
        return

    async with session_factory() as session:
        print("\n── Знайдені пари (перевір очима) ──────────────────────────")
        for item in confirmed[:limit]:
            row = (
                await session.execute(
                    select(Listing.olx_id, Listing.url, Listing.title, Listing.seller_id).where(
                        Listing.id == item.listing_id
                    )
                )
            ).one()
            signals = item.signals
            print(f"\n  правило: {item.rule}")
            print(f"    кандидат:  {row.url}")
            print(f"    заголовок: {row.title[:80]}")
            print(
                f"    фото: збігів={signals.photo_matches}, відстань={signals.photo_distance}; "
                f"опис={signals.description_similarity:.2f}, "
                f"заголовок={signals.title_similarity or 0:.2f}; "
                f"продавець={signals.same_seller}, ціна={signals.same_price}, "
                f"локація={signals.same_location}"
            )


async def print_groups() -> None:
    async with session_factory() as session:
        rows = list(
            await session.execute(
                select(Listing.duplicate_of_id, func.count())
                .where(Listing.duplicate_of_id.is_not(None))
                .group_by(Listing.duplicate_of_id)
                .order_by(func.count().desc())
            )
        )
        if not rows:
            print("\n── Групи дублікатів ───────────────────────────────────────\n  немає")
            return
        print("\n── Групи дублікатів ───────────────────────────────────────")
        print(f"  груп: {len(rows)}, позначено як перепости: {sum(count for _, count in rows)}")
        for original_id, count in rows[:15]:
            original = (
                await session.execute(
                    select(Listing.url, Listing.title).where(Listing.id == original_id)
                )
            ).one()
            print(f"\n  оригінал ({count} клон.): {original.url}")
            print(f"    {original.title[:80]}")
            clones = await session.execute(
                select(Listing.url, Listing.published_at).where(
                    Listing.duplicate_of_id == original_id
                )
            )
            for clone in clones:
                print(f"    ↳ {clone.url}")


def near_misses(pairs: list[Candidate], *, limit: int) -> None:
    """Пари, які майже пройшли: саме тут поріг починає давати хибні спрацювання."""
    rejected = [item for item in pairs if item.rule is None]
    ranked = sorted(
        rejected,
        key=lambda item: (
            item.signals.photo_distance if item.signals.photo_distance is not None else 999,
            -(item.signals.description_similarity or 0.0),
        ),
    )
    print("\n── Найближчі відхилені пари (запас до хибного спрацювання) ──")
    for item in ranked[:limit]:
        signals = item.signals
        print(
            f"  фото: збігів={signals.photo_matches}, відстань={signals.photo_distance}; "
            f"опис={signals.description_similarity or 0:.2f}; "
            f"заголовок={signals.title_similarity or 0:.2f}; "
            f"продавець={signals.same_seller}; ціна={signals.same_price}; "
            f"причина: {verdict(signals) or 'жодне правило не спрацювало'}"
        )


async def main(arguments: argparse.Namespace) -> int:
    if not arguments.no_hash:
        await hash_everything(max_passes=arguments.max_passes)
    await photo_stats()

    pairs, rules = await detect(dry_run=arguments.dry_run)
    print("\n── Пороги ─────────────────────────────────────────────────")
    print(f"  відстань Гемінга ≤ {settings.dedup_phash_max_distance}")
    print(
        f"  опис: схожий ≥ {settings.dedup_description_similar}, "
        f"дуже схожий ≥ {settings.dedup_description_very_similar}, "
        f"той самий ≥ {settings.dedup_description_identical}"
    )
    print(f"  мінімальна довжина опису: {settings.dedup_min_description_length}")

    print("\n── Результат ──────────────────────────────────────────────")
    print(f"  розглянуто пар: {len(pairs)}")
    print(f"  визнано дублікатами: {sum(rules.values())}")
    for rule, count in rules.most_common():
        print(f"    {rule}: {count}")

    print_calibration(pairs)
    near_misses(pairs, limit=arguments.examples)
    await print_examples(pairs, limit=arguments.examples)
    if not arguments.dry_run:
        await print_groups()
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-hash", action="store_true", help="не ходити в CDN за картинками")
    parser.add_argument(
        "--dry-run", action="store_true", help="нічого не записувати, лише порахувати"
    )
    parser.add_argument("--max-passes", type=int, default=MAX_HASHING_PASSES)
    parser.add_argument("--examples", type=int, default=15)
    return parser.parse_args()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(asyncio.run(main(parse_args())))
