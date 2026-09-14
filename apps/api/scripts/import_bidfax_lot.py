#!/usr/bin/env python
"""Записати в базу аукціонний лот зі **збереженого вручну** HTML-файла bidfax.

```bash
# файл, збережений людиною з браузера
docker compose exec api python scripts/import_bidfax_lot.py /tmp/lot.html
docker compose exec api python scripts/import_bidfax_lot.py /tmp/lot.html --url https://bidfax.info/...
# адреса — сторінку читає сервіс M12
docker compose exec api python scripts/import_bidfax_lot.py --from-url https://bidfax.info/...
```

Друкує, що саме записано:

```
додано: лот 25493205 • VIN 5YJSA1E47LF415653 • 2020 TESLA MODEL S
  аукціон: Copart • продано: 2023-04-18 • ціна: 11750.00 USD
  одометр: 45000 mi • тайтл: SALVAGE
  пошкодження: FRONT END + SIDE
  https://bidfax.info/tesla/model-s/25493205-…-vin-5yjsa1e47lf415653.html
```

Два джерела HTML, один розбір
─────────────────────────────
Попередня редакція цієї команди вміла **лише файл** і пояснювала чому:
`bidfax.info` віддає нашому серверу 403 на всі запити, включно з `/robots.txt`
(§2.5.8 п. 2), а «додати сюди походеньку в мережу означало б обходити чужий
засіб захисту — окремий напрям (М12), який не ухвалюють мовчки». Напрям
ухвалили (§2.6, 13.09.2026), тож `--from-url` зʼявився — але саме в
дозволеній формі: сторінку читає **сервіс M12**, а не ця команда і не
`app/bidfax/client.py`.

🔴 **Файловий режим нікуди не дівся й лишається головним.** Вимір 13.09.2026:
сервіс M12 сходив на живий bidfax і **не пройшов** — замість сторінки лоту
прийшла JS-перевірка Cloudflare («Just a moment…», `cdn-cgi/challenge-platform`)
і на адресу лоту, і на `/robots.txt`. Тобто `--from-url` сьогодні впирається в
`BidfaxBlockedError`, і єдиний робочий шлях наповнення — той самий файл,
збережений людиною з її браузера (`Ctrl+S` → «тільки HTML»). Коли M12 навчиться
проходити перевірку, ця команда правки не потребуватиме.

Обидва режими сходяться в одній точці: парсер (`app/bidfax/parsing.py`) — чиста
функція `HTML → структура`, і їй байдуже, звідки взявся текст.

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
* `2` — сторінка не є лотом, або VIN на ній невалідний, або файла немає.
  Обидва змістові випадки друкуються різними словами: «це не та сторінка»
  проти «сторінка та, але зчепити її з оголошенням нічим»;
* `3` — 🔴 **сторінку не вдалося прочитати**: сервіс M12 не пустили, черга до
  домену переповнена або сам сервіс не відповів. Окремий код навмисно: «ми не
  побачили сторінку» — це інший результат, ніж «ми побачили не ту сторінку», і
  зливати їх в один код означало б змусити людину читати текст помилки, щоб
  зрозуміти, чи є сенс повторювати.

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
    BidfaxClient,
    BidfaxError,
    BidfaxFetcherError,
    BidfaxParseError,
    BidfaxVinError,
    parse_lot_page,
)
from app.core.db import dispose_engine, session_factory
from app.services.bidfax_import import import_lot


def _build_parser() -> argparse.ArgumentParser:
    """Аргументи команди.

    ⚠️ `path` лишився **позиційним і необовʼязковим**, а не переїхав у
    `--file`. Причина не в сумісності тестів, а в тому, що файловий режим —
    головний (див. докстрінг модуля): найкоротший виклик має лишитися за ним.
    Взаємну виключність тримає `add_mutually_exclusive_group`, тож «і файл, і
    адреса» зупиняється самим argparse, а не перевіркою в тілі.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Записати аукціонний лот bidfax: зі збереженого HTML-файла або з адреси "
            "(сторінку в цьому разі читає сервіс M12, а не ця команда)."
        ),
        epilog=(
            "Приклади: python scripts/import_bidfax_lot.py /tmp/lot.html | "
            "python scripts/import_bidfax_lot.py --from-url https://bidfax.info/..."
        ),
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "path",
        type=Path,
        nargs="?",
        help="Шлях до HTML-файла, збереженого з браузера",
    )
    source.add_argument(
        "--from-url",
        dest="from_url",
        help=(
            "Повна адреса сторінки лоту — прочитати її через сервіс M12 (§2.6). "
            "Саме ця адреса й стає source_url: з частин вона НЕ збирається."
        ),
    )
    parser.add_argument(
        "--url",
        help=(
            "Повна адреса сторінки лоту. Потрібна лише тоді, коли у файлі немає "
            "canonical/og:url. З частин НЕ збирається (§2.5.8 п. 3). "
            "Для --from-url зайва: там адреса вже відома."
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "Не читати кеш сервісу M12. Чергу домену НЕ пропускає: примусове "
            "оновлення лишається таким самим ввічливим. Лише з --from-url."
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


async def _fetch_and_parse(url: str, *, force: bool) -> AuctionLotData:
    """Адреса → структура, крізь сервіс M12. Теж **до** роботи з базою.

    🔴 `source_url=url` — адреса, яку попросили, а не здогадана: `POST /fetch`
    кінцевої адреси після редиректів не віддає, і вигадувати її не можна
    (§2.5.8 п. 3, живий провал на `bid.cars`). Якщо на сторінці є canonical,
    він однаково не переважить явно передану адресу — `parse_lot_page` віддає
    перевагу переданій, і це правильно: ми знаємо, куди просилися.
    """
    async with BidfaxClient() as client:
        page = await client.fetch_lot(url, force=force)
    if page.cached:
        # Видимо, бо це головний важіль ввічливості: повторний прогін на тій
        # самій адресі не породжує зовнішнього запиту (критерій 5 М100).
        print(f"(сторінка з кеша сервісу M12, прочитана {page.fetched_at:%Y-%m-%d %H:%M})")
    return parse_lot_page(page.html, source_url=page.url)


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
        if args.from_url:
            data = await _fetch_and_parse(args.from_url, force=args.force)
        else:
            # Файл читається до з'єднання з базою: помилка в шляху має коштувати
            # повідомлення, а не підняття пулу (той самий порядок, що в grant_role).
            if not args.path.is_file():
                print(f"Помилка: файла {args.path} немає або це не файл", file=sys.stderr)
                return 2
            data = _read_and_parse(args.path, args.url)

        print(await _store(data))
    except BidfaxFetcherError as exc:
        # 🔴 Окремим кодом (3) від «не та сторінка» (2): тут сторінки в нас
        # немає взагалі. Найімовірніша причина — Cloudflare не пустив сервіс
        # M12; це не привід пробувати іншим шляхом (§2.6), але привід
        # повернутися до файлового режиму.
        print(f"Сторінку не прочитано: {exc}", file=sys.stderr)
        return 3
    except BidfaxVinError as exc:
        # 🔴 Окремим словом від «не та сторінка»: тут файл правильний, але
        # зчепити лот з оголошенням нічим — колонка `vin` NOT NULL за побудовою,
        # і рядок зі сміттям замість VIN у сховище не йде (§2.5.5 п. 4).
        print(f"Рядок відкинуто: {exc}", file=sys.stderr)
        return 2
    except BidfaxParseError as exc:
        print(f"Помилка: {exc}", file=sys.stderr)
        return 2
    except BidfaxError as exc:  # pragma: no cover — решта родини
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
