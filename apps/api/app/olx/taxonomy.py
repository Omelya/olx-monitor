"""Питання до дерева категорій OLX, на які відповідають не довідником, а «так/ні».

`app/olx/dictionaries.py` розбирає дерево, `app/olx/snapshots.py` його читає з
файла, `app/services/dictionaries.py` віддає його формі. Тут — четверте,
окреме: **рішення за категорією**, які ухвалює бекенд і яких ніхто не бачить.
Перше таке рішення — «чи можна цей фільтр віддати в AUTO.RIA»
(`app/tasks/polling.py`, `_is_passenger_car_filter`).

Чому окремим модулем, а не рядком у викликачі. Ancestry рахується по
`parent_id`, тобто вимагає **всього** дерева, а не одного вузла; тримати це
знання поруч із таксономією — єдиний спосіб не завести другого читача
`categories.json` і не хардкодити списків дітей, які OLX міняє без попередження
(у 108 їх ~95 — самі лише марки авто).

⚠️ **Дерево читається з файла, а це синхронний I/O — тому воно кешується на
рівні процесу** (`_parents`, `lru_cache`). Виклик стоїть у полінгу, який ходить
десятки разів на хвилину; читати 2202 вузли на кожен прохід означало б
покласти диск під найгарячіший цикл продукту. Знімок оновлює людина скриптом
(`scripts/refresh_olx_dictionaries.py`), не фонова задача, тож застаріти в
пам'яті процесу він між перезапусками не встигає.

🔴 **Збій читання — це «ні», а не виняток.** Функції тут відповідають на
питання «чи належить категорія гілці», і при недоступній таксономії чесна
відповідь — «не знаємо, отже ні». Пропущений похід у друге джерело коштує
затримки в сповіщеннях; вгадане «так» коштує шквалу чужих сповіщень
(задача #978). Напрямок безпечного дефолту тут протилежний до
`_autoria_enabled`, і саме тому він названий явно.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Final

from app.olx.snapshots import load_categories

logger = logging.getLogger(__name__)

#: «Легкові автомобілі» — гілка, і тільки вона, відповідає стрічці
#: `/uk/car/used/` в AUTO.RIA (`app/autoria/client.py`, `FEED_PATH`). Сестри з
#: тієї ж «Авто» (1532) сюди **не** входять: у вантажівок (222), автобусів
#: (225), водного транспорту (253) в AUTO.RIA власні стрічки, і ця віддала б
#: замість них легковики. Так само поза гілкою лишаються автозапчастини (2357)
#: й аксесуари (2154) — слово «авто» в назві є, авто немає.
PASSENGER_CARS_CATEGORY_ID: Final = 108

#: Стеля підйому по `parent_id`. Дерево OLX має 4 рівні (`OlxCategory.level`),
#: запас удесятеро — це захист не від глибини, а від циклу: `parent_id`
#: приходить із чужого HTML, і петля в ньому підвісила б прохід полінгу
#: назавжди.
_MAX_DEPTH: Final = 40


def is_within_category(category_id: int | None, *, root_id: int) -> bool:
    """Чи `category_id` — це `root_id` або його нащадок на будь-якій глибині.

    `None` — це `False`, і не за замовчуванням, а по суті: категорія в
    `FilterParams` не обов'язкова (`app/schemas/filter.py`), і фільтр без неї
    не належить жодній гілці. Здогадуватись про категорію з тексту запиту
    заборонено окремо — див. викликача.
    """
    if category_id is None:
        return False
    if category_id == root_id:
        return True
    parents = _parents()
    if not parents:
        return False
    seen = category_id
    for _ in range(_MAX_DEPTH):
        parent = parents.get(seen)
        if parent is None:
            return False
        if parent == root_id:
            return True
        seen = parent
    logger.warning(
        "Категорія %s: підйом по `parent_id` не закінчився за %s кроків — вважаю, "
        "що гілки %s вона не належить",
        category_id,
        _MAX_DEPTH,
        root_id,
    )
    return False


def is_passenger_car_category(category_id: int | None) -> bool:
    """Чи це «Легкові автомобілі» (108) або якась із ~95 марок під ними."""
    return is_within_category(category_id, root_id=PASSENGER_CARS_CATEGORY_ID)


@lru_cache(maxsize=1)
def _parents() -> dict[int, int]:
    """`id → parent_id` для всього дерева. Порожньо, якщо снімка немає.

    Порожня мапа й відсутній снімок тут навмисно нерозрізненні: обидва
    означають «дерева немає», а єдиний наслідок цього — «ні» на будь-яке
    питання про гілку.
    """
    snapshot = load_categories()
    if snapshot is None:
        logger.warning("Снімок категорій недоступний — питання про гілки відповідаю «ні»")
        return {}
    return {
        category.id: category.parent_id
        for category in snapshot.items
        if category.parent_id is not None
    }


def invalidate() -> None:
    """Забути закешоване дерево. Потрібно тестам, у проді не викликається."""
    _parents.cache_clear()
