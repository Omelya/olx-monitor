"""Закомічені снімки довідників OLX — останній рубіж, коли OLX недоступний.

Навіщо файл у репозиторії, якщо є кеш у Redis. Кеш порожній щоразу після
`docker compose down -v`, після переїзду на новий сервер і після будь-якого
`FLUSHDB`. Якщо в цей самий момент OLX не відповідає (WAF, зміна розмітки,
просто збій), форма фільтра залишається без категорій **узагалі** — а це саме
той сценарій, заради якого снімок і потрібен: довідники міняються раз на
місяці, і зупиняти через них створення фільтрів безглуздо.

**Що лежить у снімку і чого немає.**

| Довідник | У снімку | Чому |
|---|---|---|
| Області (25) | ✅ | Кістяк каскаду; 2 КБ |
| Райони (94 у 13 містах) | ✅ | Мізерний обсяг |
| Категорії (2202) | ✅ | Основна причина існування снімка: окремого API немає |
| Міста (29 798) | ❌ | ~2.8 МБ JSON — це не файл для git |

Міст у снімку немає свідомо: жоден корисний fallback не вартий мегабайтів,
які змінюються цілком при кожному оновленні. Якщо кеш порожній і OLX мовчить,
`/dictionaries/regions/{id}/cities` відповідає 503, а форма пропонує ввести id
міста вручну (див. `apps/web/src/components/filters/`).

Оновлює обидва файли `scripts/refresh_olx_dictionaries.py` — вручну, а не за
розкладом: якщо OLX змінить розмітку, це має побачити людина.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from pydantic import ValidationError

from app.olx.dictionaries import OlxCategory, OlxDistrict, OlxRegion

logger = logging.getLogger(__name__)

#: Каталог зі снімками. Лежить усередині пакета `app`, тому їде в образ разом
#: із кодом і не потребує окремого COPY у Dockerfile.
SNAPSHOT_DIR: Final = Path(__file__).resolve().parent / "data"
GEO_SNAPSHOT_PATH: Final = SNAPSHOT_DIR / "geo.json"
CATEGORIES_SNAPSHOT_PATH: Final = SNAPSHOT_DIR / "categories.json"


class Snapshot[T]:
    """Розібраний снімок: дані плюс час, коли їх зняли з OLX."""

    __slots__ = ("generated_at", "items")

    def __init__(self, items: tuple[T, ...], generated_at: datetime | None) -> None:
        self.items = items
        self.generated_at = generated_at


def load_regions() -> Snapshot[OlxRegion] | None:
    """Області зі снімка або `None`, якщо файла немає / він зіпсований."""
    document = _read(GEO_SNAPSHOT_PATH)
    if document is None:
        return None
    return _build(document, document.get("regions"), OlxRegion, source=GEO_SNAPSHOT_PATH)


def load_districts(city_id: int) -> Snapshot[OlxDistrict] | None:
    """Райони конкретного міста зі снімка.

    Місто, якого в снімку немає, — це **не** «немає даних»: районів немає у
    99.9% міст, і порожній список тут така сама валідна відповідь, як
    непорожній. Тому повертається порожній снімок, а не `None`.
    """
    document = _read(GEO_SNAPSHOT_PATH)
    if document is None:
        return None
    districts = document.get("districts")
    if not isinstance(districts, dict):
        logger.warning("У снімку %s немає об'єкта `districts`", GEO_SNAPSHOT_PATH.name)
        return None
    return _build(document, districts.get(str(city_id), []), OlxDistrict, source=GEO_SNAPSHOT_PATH)


def load_categories() -> Snapshot[OlxCategory] | None:
    """Повне дерево категорій зі снімка."""
    document = _read(CATEGORIES_SNAPSHOT_PATH)
    if document is None:
        return None
    return _build(
        document, document.get("categories"), OlxCategory, source=CATEGORIES_SNAPSHOT_PATH
    )


def write_snapshot(path: Path, document: dict[str, Any]) -> None:
    """Записати снімок у стабільному вигляді (для `scripts/refresh_olx_dictionaries.py`).

    `ensure_ascii=False` і відступ у 2 пробіли — щоб `git diff` після оновлення
    показував змінені рядки, а не одну довжелезну. Файл закінчується
    переведенням рядка: інакше кожен diff містив би «\\ No newline at end of file».
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )


# ──────────────────────────── допоміжне ────────────────────────────


def _read(path: Path) -> dict[str, Any] | None:
    """Прочитати JSON-снімок. Будь-яка проблема — попередження й `None`.

    Снімок — це резерв, і падати через нього не можна: у момент, коли до нього
    доходить черга, основне джерело вже не працює.
    """
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        logger.warning("Снімка довідника немає: %s", path)
        return None
    except (OSError, ValueError):
        logger.exception("Снімок %s не читається", path)
        return None
    if not isinstance(document, dict):
        logger.warning("Снімок %s має бути об'єктом, а не %s", path, type(document).__name__)
        return None
    return document


def _build[T: (OlxRegion, OlxDistrict, OlxCategory)](
    document: dict[str, Any], raw: Any, model: type[T], *, source: Path
) -> Snapshot[T] | None:
    if not isinstance(raw, list):
        logger.warning("Снімок %s: очікувався список, отримано %s", source, type(raw).__name__)
        return None
    try:
        items = tuple(model.model_validate(item) for item in raw)
    except ValidationError:
        logger.exception("Снімок %s не відповідає моделі %s", source, model.__name__)
        return None
    return Snapshot(items, _generated_at(document, source))


def _generated_at(document: dict[str, Any], source: Path) -> datetime | None:
    raw = document.get("generated_at")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        logger.warning("Снімок %s: `generated_at` не розбирається (%r)", source, raw[:40])
        return None
