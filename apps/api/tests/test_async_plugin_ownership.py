"""Сторож: асинхронними тестами володіє рівно один плагін — `pytest-asyncio`.

Це не тест продукту, а запобіжник проти повернення поломки, яка коштувала
місії цілого гейта. Довга версія — у докстрінгу `tests/conftest.py`; коротко:

`anyio` приїжджає транзитивно (httpx, starlette) і реєструє власний
pytest-плагін. Тому `@pytest.mark.anyio` тут не «мертвий маркер», а другий
власник тих самих async-тестів. Його фікстура `anyio_backend` має **module**
scope, а `db_engine` у `conftest.py` — **session**; позначений тест просить
сесійну фікстуру з модульним запитом і дає
`ScopeMismatch: ... anyio_backend with a session scoped request object`.

🔴 Ціна саме в тому, що це НЕ локальна поломка. Цикл подій сесійний
(`asyncio_default_test_loop_scope = "session"` у `pyproject.toml`), тож тест,
який упав посеред операції, лишає з'єднання зайнятим, і кожен наступний тест
прогону бачить `another operation is in progress`. Три файли з маркером
перетворювали повний `pytest` на ~1150 падінь — тобто прогін переставав бути
гейтом: у ньому червоне все, і справжня регресія невидима.

Чому сторож, а не сама відсутність маркера: маркер виглядає нешкідливо й
безкоштовно дописується назад разом із будь-яким скопійованим шматком
сусіднього тесту, а ціна помилки — не три файли, а весь прогін. Падіння тут
дешевше за перечитування 1150 трейсбеків.
"""

from __future__ import annotations

import re
from pathlib import Path

#: Справжнє привласнення маркера, а не згадка його імені. Проза *про* маркер є
#: і тут, і в докстрінгу `conftest.py`, тож пошук підрядком ловив би сам себе:
#: сторож мусить розрізняти `pytestmark = pytest.mark.anyio` і речення, у якому
#: те саме ім'я лише названо. Звідси вимога початку рядка й знака присвоєння.
CLAIM = re.compile(
    r"^\s*(?:pytestmark\s*=|@)\s*pytest\.mark\.anyio\b",
    re.MULTILINE,
)

TESTS_DIR = Path(__file__).parent


def test_no_test_file_claims_the_anyio_plugin() -> None:
    """Жоден файл не позначений `pytest.mark.anyio`.

    Навмисно текстова перевірка по всьому каталогу, а не перегляд зібраних
    маркерів: маркер, доданий у файл, який у цьому прогоні не збирається
    (наприклад, відфільтрований `-m`), інакше проїхав би повз сторожа й
    зламав би наступний повний прогін. Ловляться обидві форми привласнення —
    модульна (`pytestmark = ...`) і декоратор над окремим тестом.
    """
    offenders = sorted(
        path.relative_to(TESTS_DIR).as_posix()
        for path in TESTS_DIR.rglob("*.py")
        if CLAIM.search(path.read_text(encoding="utf-8"))
    )
    assert offenders == [], (
        "Ці файли claim-лять плагін anyio: "
        f"{offenders}. Його фікстура `anyio_backend` має module scope, а "
        "`db_engine` — session, тож це дає ScopeMismatch і валить ВЕСЬ прогін "
        "каскадом `another operation is in progress`. Прибери маркер — усе "
        "їде на asyncio_mode=auto (докстрінг цього файла й tests/conftest.py)."
    )
