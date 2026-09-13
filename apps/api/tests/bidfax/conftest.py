"""Обв'язка тестів bidfax: збережений на диску HTML і жодної мережі.

⚠️ **Тут немає підставного транспорту — але вже не тому, що транспорту немає.**
Він зʼявився (`app/bidfax/client.py`, задача 3 хвилі: похід крізь сервіс M12),
і підставляється прямо в `test_client.py` через `httpx.MockTransport` — там, де
потрібен. Ці ж фікстури лишаються тим, чим були: **HTML із диска й жодної
мережі**, бо розбір від транспорту не залежить і залежати не повинен.

🔴 **І фікстури тут — синтетичні.** `tests/autoria/fixtures/README.md`
починається словами «це збережений справжній HTML, а не вигаданий»; тут рівно
навпаки, і чому саме — розписано в `fixtures/README.md`. Коротко: живої
розмітки сторінки лоту не бачив ніхто, і зелені тести доводять лише те, що
парсер розбирає **нашу реконструкцію**.

⚠️ Задача 3 хвилі ходила по неї транспортом — і не принесла: 13.09.2026 сервіс
M12 отримав від bidfax JS-перевірку Cloudflare на всіх чотирьох пробуваних
адресах. Тобто справжнього файла тут досі немає, і це застереження чинне
дослівно.
"""

from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_lot(name: str) -> str:
    """Збережена сторінка лоту за іменем файла (без `.html`)."""
    return (FIXTURES / f"{name}.html").read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def lot_full() -> str:
    """Повна картка: усі поля, милі + USD, і `<img>`, який не має витекти."""
    return load_lot("lot-full")


@pytest.fixture(scope="session")
def lot_no_price() -> str:
    """Лот без ціни — ще не проданий, а не зламана сторінка."""
    return load_lot("lot-no-price")


@pytest.fixture(scope="session")
def lot_no_odometer() -> str:
    """Лот без одометра: і значення, і одиниця мусять лишитись `None`."""
    return load_lot("lot-no-odometer")


@pytest.fixture(scope="session")
def lot_km() -> str:
    """Канадський лот: кілометри й CAD — пара до `lot_full` з милями й USD."""
    return load_lot("lot-odometer-km")


@pytest.fixture(scope="session")
def lot_no_unit() -> str:
    """Число одометра без одиниці — `None`, а не «мабуть милі»."""
    return load_lot("lot-odometer-no-unit")


@pytest.fixture(scope="session")
def not_a_lot() -> str:
    """Заглушка Cloudflare — найімовірніший «не той файл» (§2.5.8 п. 5)."""
    return load_lot("not-a-lot")


@pytest.fixture(scope="session")
def lot_broken_vin() -> str:
    """Сторінка лоту, на якій VIN не є VIN за формою."""
    return load_lot("lot-broken-vin")


@pytest.fixture(scope="session")
def lot_no_canonical() -> str:
    """Лот без canonical і og:url — адресу нізвідки взяти."""
    return load_lot("lot-no-canonical")
