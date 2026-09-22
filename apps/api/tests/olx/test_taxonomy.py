"""Питання «чи належить категорія гілці» — на справжньому снімку OLX.

Снімок тут не підставний навмисно (`app/olx/data/categories.json`, 2202
вузли): предмет перевірки — не арифметика підйому по `parent_id`, а **межа**,
яку цей підйом проводить у реальному дереві. Список дітей 1532 і список марок
під 108 живуть у файлі, який оновлює скрипт, і тест має ламатися саме тоді,
коли OLX перекладе категорію з однієї гілки в іншу.

Навіщо ця межа взагалі — див. `app/tasks/polling.py`, `_autoria_suits_filter`:
стрічка AUTO.RIA одна, вживані легкові авто, і фільтр про нерухомість
приносив би з неї картки авто.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from app.olx import taxonomy
from app.olx.dictionaries import OlxCategory
from app.olx.snapshots import Snapshot
from app.olx.taxonomy import PASSENGER_CARS_CATEGORY_ID, is_passenger_car_category


@pytest.fixture(autouse=True)
def _clean_cache() -> Iterator[None]:
    """Дерево кешується на час життя процесу — забуваємо його довкола кожного тесту."""
    taxonomy.invalidate()
    yield
    taxonomy.invalidate()


def test_root_is_the_passenger_cars_category() -> None:
    """Корінь гілки — 108 «Легкові автомобілі», і це не абищо.

    Саме цій категорії відповідає `FEED_PATH = "/uk/car/used/"`. Батько (1532
    «Авто») сюди не годиться: під ним і вантажівки, і автобуси, і водний
    транспорт.
    """
    assert PASSENGER_CARS_CATEGORY_ID == 108
    assert is_passenger_car_category(108)


@pytest.mark.parametrize("category_id", [963, 973, 1009, 1109, 1556, 3706])
def test_brands_under_the_root_are_cars(category_id: int) -> None:
    """Марки — діти 108, тож фільтр «BMW» чи «Tesla» теж авто-фільтр.

    Ancestry рахується по `parent_id`, а не за хардкодженим списком: марок ~95,
    і OLX додає нові (3706 Polestar з'явився пізніше за решту).
    """
    assert is_passenger_car_category(category_id)


@pytest.mark.parametrize(
    ("category_id", "name"),
    [
        (1532, "«Авто» — батько 108"),
        (222, "Вантажні автомобілі"),
        (225, "Автобуси"),
        (253, "Водний транспорт"),
        (110, "Інший транспорт"),
        (1701, "Автомобілі з Польщі"),
        (109, "Мото"),
        (2357, "Автозапчастини"),
        (2154, "Аксесуари для авто"),
        (2157, "Транспорт на запчастини"),
        (1, "Нерухомість"),
        (1610, "Комерційна нерухомість"),
        (85, "Смартфони"),
    ],
)
def test_everything_else_is_not_cars(category_id: int, name: str) -> None:
    """Межа проходить по тому, що віддає стрічка, а не по слову «авто» в назві.

    🔴 Найважливіші рядки — сестри 108 по «Авто» (222, 225, 253, 110, 1701) і
    запчастини (2357, 2154, 2157). Саме їх найлегше «дозволити» пізніше,
    міркуючи по назві: в AUTO.RIA для вантажівок і автобусів **інші** стрічки,
    а `/uk/car/used/` віддала б замість них легковики.
    """
    assert not is_passenger_car_category(category_id), name


def test_missing_category_is_not_cars() -> None:
    """Категорії, якої в дереві немає, — теж «ні», а не помилка.

    OLX прибирає категорії, а фільтр із її id лишається в нашій базі. Підйом
    упирається в порожнечу — і це найзвичайніша відповідь «не ця гілка».
    """
    assert not is_passenger_car_category(99_999_999)


def test_no_category_is_not_cars() -> None:
    """`None` — це «ні» по суті, а не за замовчуванням.

    `category_id` у `FilterParams` не обов'язковий, і вгадувати його з тексту
    запиту заборонено: «passat» у назві фільтра ще не означає, що людина шукає
    авто (`app/tasks/polling.py`, `_autoria_suits_filter`).
    """
    assert not is_passenger_car_category(None)


def test_unreadable_snapshot_answers_no_for_descendants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Дерева немає — нащадків не впізнаємо, і це свідоме «ні».

    Пропущений похід у друге джерело коштує затримки в сповіщеннях; вгадане
    «так» коштує сповіщень про чужий товар. Тому при недоступній таксономії
    ворота зачинені, а не відчинені.
    """
    monkeypatch.setattr("app.olx.taxonomy.load_categories", lambda: None)
    assert not is_passenger_car_category(973)


def test_unreadable_snapshot_still_recognises_the_root_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """А от сама 108 переживає втрату снімка — і це не суперечність.

    Рівність кореню — константа в коді, дерево для неї не потрібне. Втрата
    снімка звужує ворота (лишаються тільки «Легкові автомобілі» без марок), але
    не відчиняє їх нікому зайвому — тобто помиляється в безпечний бік.
    """
    monkeypatch.setattr("app.olx.taxonomy.load_categories", lambda: None)
    assert is_passenger_car_category(108)


def test_cycle_in_the_tree_does_not_hang(monkeypatch: pytest.MonkeyPatch) -> None:
    """Петля в `parent_id` — це «ні» за скінченний час, а не зависання.

    `parent_id` приходить із чужого HTML (`__PRERENDERED_STATE__`), тож петля в
    ньому — не теоретична: вона підвісила б прохід полінгу назавжди, і саме
    тому підйом обмежений глибиною.

    Підміняється саме снімок, а не `_parents`: замінити закешовану функцію
    голим `lambda` означало б лишити по собі об'єкт без `cache_clear()`, на
    якому впав би `invalidate()` у прибиранні фікстури.
    """
    looped = (
        OlxCategory(id=700, name="петля A", parentId=701),
        OlxCategory(id=701, name="петля B", parentId=700),
    )
    monkeypatch.setattr(
        "app.olx.taxonomy.load_categories", lambda: Snapshot(looped, generated_at=None)
    )
    assert not is_passenger_car_category(700)
