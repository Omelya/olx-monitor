#!/usr/bin/env python
"""Записати в базу аукціонний лот зі **збереженого вручну** HTML-файла bidfax.

```bash
docker compose exec api python scripts/import_bidfax_lot.py /tmp/lot.html
docker compose exec api python scripts/import_bidfax_lot.py /tmp/lot.html --url https://bidfax.info/...
```

Друкує, що саме записано:

```
додано: лот 25493205 • VIN 5YJSA1E47LF415653 • 2020 TESLA MODEL S
  аукціон: Copart • продано: 2023-04-18 • ціна: 11750.00 USD
  одометр: 45000 mi • тайтл: SALVAGE
  пошкодження: FRONT END + SIDE
  https://bidfax.info/tesla/model-s/25493205-…-vin-5yjsa1e47lf415653.html
```

🔴 **Чому файл, а не адреса.** `bidfax.info` віддає **нашому серверу** 403 на
всі запити, включно з `/robots.txt` (§2.5.8 п. 2); та сама адреса у звичайному
браузері відкривається, бо Cloudflare б'є по автомату, а не по адресі
(§2.5.8 п. 5). Тому ця команда **нічого не завантажує**: вона приймає HTML,
який людина зберегла зі свого браузера (`Ctrl+S` → «тільки HTML» або
«Зберегти як…»). Додати сюди походеньку в мережу означало б обходити чужий
засіб захисту — окремий напрям (М12), який не ухвалюють мовчки в межах задачі.

Якщо колись з'явиться транспорт, змінювати доведеться не цю команду, а джерело
рядка: парсер (`app/bidfax/parsing.py`) — чиста функція `HTML → структура`, і
їй байдуже, звідки взявся текст.

🔴 **Адресу сторінки скрипт не вигадує.** Вона береться з `<link
rel="canonical">` (або `og:url`) у самому файлі, а `--url` дозволяє задати її
явно — для сторінок, збережених без SEO-обв'язки. Зібрати її з марки, моделі й
номера лоту не можна: §2.5.8 п. 3 показав на `bid.cars`, що здогадана адреса
веде на чужу сторінку, а інтерфейс, який так бреше, гірший за відсутній.

Ідемпотентність
───────────────
Повторний запуск на тому самому файлі **не створює другого рядка**: унікальність
за `source_url` (задача 1 хвилі) плюс `ON CONFLICT DO UPDATE`. Команда чесно
каже, що саме сталося — «додано» чи «оновлено (ця сторінка вже була)».

Коди виходу
───────────
* `0` — лот записано;
* `2` — файл не є сторінкою лоту, або VIN на ній невалідний, або файла немає.
  Обидва змістові випадки друкуються різними словами: «це не та сторінка»
  проти «сторінка та, але зчепити її з оголошенням нічим».

Робота йде через ту саму сесію, що й у застосунку (`app/core/db.py`), як і в
решти ручних команд (`scripts/grant_role.py`): параметри пулу й адреса бази
мають бути тими самими, що в проді.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.bidfax import (
    AuctionLotData,
    BidfaxError,
    BidfaxParseError,
    BidfaxVinError,
    parse_lot_page,
)
from app.core.db import dispose_engine, session_factory
from app.services.bidfax_import import import_lot


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Записати аукціонний лот bidfax зі збереженого HTML-файла. "
            "Нічого не завантажує: bidfax віддає нашому серверу 403 (§2.5.8 п. 2)."
        ),
        epilog="Приклад: python scripts/import_bidfax_lot.py /tmp/lot.html",
    )
    parser.add_argument(
        "path",
        type=Path,
        help="Шлях до HTML-файла, збереженого з браузера",
    )
    parser.add_argument(
        "--url",
        help=(
            "Повна адреса сторінки лоту. Потрібна лише тоді, коли у файлі немає "
            "canonical/og:url. З частин НЕ збирається (§2.5.8 п. 3)."
        ),
    )
    return parser


def _read_and_parse(path: Path, url: str | None) -> AuctionLotData:
    """Файл → структура. Синхронно й **до** будь-якої роботи з базою.

    Читання лишається поза `async`-функцією свідомо: файл один і невеликий,
    блокувати тут нічого (цикл подій ще порожній), а натомість весь розбір і всі
    його помилки трапляються до того, як команда підніме пул з'єднань. Той самий
    порядок, що в `grant_role.py`: помилка у вхідних даних коштує повідомлення,
    а не походу в базу.

    ⚠️ `errors="replace"`, а не суворе декодування: сторінку зберігала людина, і
    браузер міг записати її в чому завгодно. Один зіпсований знак у назві кольору
    — не привід не імпортувати лот, а `UnicodeDecodeError` виглядав би як
    «парсер зламався», хоча зламана саме кодування файла.
    """
    return parse_lot_page(path.read_text(encoding="utf-8", errors="replace"), source_url=url)


async def _store(data: AuctionLotData) -> str:
    """Записати розібраний лот і повернути готовий звіт для друку."""
    async with session_factory() as session:
        result = await import_lot(session, data)
        line = result.as_line()
        await session.commit()

    return line


async def _main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        # Файл читається до з'єднання з базою: помилка в шляху має коштувати
        # повідомлення, а не підняття пулу (той самий порядок, що в grant_role).
        if not args.path.is_file():
            print(f"Помилка: файла {args.path} немає або це не файл", file=sys.stderr)
            return 2

        print(await _store(_read_and_parse(args.path, args.url)))
    except BidfaxVinError as exc:
        # 🔴 Окремим словом від «не та сторінка»: тут файл правильний, але
        # зчепити лот з оголошенням нічим — колонка `vin` NOT NULL за побудовою,
        # і рядок зі сміттям замість VIN у сховище не йде (§2.5.5 п. 4).
        print(f"Рядок відкинуто: {exc}", file=sys.stderr)
        return 2
    except BidfaxParseError as exc:
        print(f"Помилка: {exc}", file=sys.stderr)
        return 2
    except BidfaxError as exc:  # pragma: no cover — решта родини, якої ще немає
        print(f"Помилка: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Помилка читання файла: {exc}", file=sys.stderr)
        return 2
    finally:
        # Пул закривається явно: без цього asyncio лається на незакриті
        # з'єднання, і корисний вивід тоне в трейсбеку.
        await dispose_engine()
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
