"""Обв'язка тестів AUTO.RIA: збережений HTML і підставний транспорт.

**Фікстури — це справжні сторінки пошуку AUTO.RIA**, збережені один раз під час
розробки (`fixtures/README.md`: коли, звідки, чим, що вирізано). Не мок
парсера й не вигаданий об'єкт результату: тест, який годують готовим `Offer`,
перевіряє сам себе, а нам потрібно перевірити **розбір**.

**Мережі тут немає й бути не може.** `httpx.MockTransport` підставляється в той
самий `AutoRiaClient`, який пішов би в прод, — тобто перевіряється справжній код
клієнта, а не його спрощена копія. CI в чужий продакшн не ходить ніколи — це
критерій успіху місії, а не побажання.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.autoria import AutoRiaClient
from app.autoria.catalog import clear_cache

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_feed(name: str) -> str:
    """Збережена сторінка за іменем файла (без `.html`)."""
    return (FIXTURES / f"{name}.html").read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def feed_html() -> str:
    """Нормальна сторінка пошуку: шість Audi A3 від «День тому» до «14 днів тому»."""
    return load_feed("search-audi-a3")


@pytest.fixture(scope="session")
def feed_without_dates() -> str:
    """Та сама сторінка без `publishTime` — злам, якого боїться §2.5.2."""
    return load_feed("search-no-dates")


@pytest.fixture(scope="session")
def feed_empty() -> str:
    """«Нічого не знайдено» — нормальна робоча ситуація, не злам."""
    return load_feed("search-empty")


@pytest.fixture(scope="session")
def other_brand_html() -> str:
    """Справжня сторінка пошуку BMW X1 — «чужа марка» для фільтра Audi A3."""
    return load_feed("search-bmw-x1")


@pytest.fixture(scope="session")
def catalog_html() -> str:
    """Фрагмент сторінки каталогу `/uk/legkovie/audi/a3/` із `marka_id`/`model_id`."""
    return load_feed("catalog-audi-a3")


@pytest.fixture(autouse=True)
def _forget_catalog() -> Iterator[None]:
    """Кеш каталогу живе на процес — між тестами його треба скидати."""
    clear_cache()
    yield
    clear_cache()


class FakeAutoRia:
    """Записує запити й віддає підготовлені відповіді.

    Черга, а не одна відповідь: частина тестів — про ретраї, і їм потрібно
    «503, потім 200». Остання відповідь повторюється, щоб тестам про «завжди
    503» не доводилось рахувати спроби клієнта.
    """

    def __init__(self, responses: list[httpx.Response]) -> None:
        self._responses = list(responses)
        self.requests: list[httpx.Request] = []

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    @property
    def calls(self) -> int:
        return len(self.requests)

    @property
    def last_request(self) -> httpx.Request:
        assert self.requests, "жодного запиту не було"
        return self.requests[-1]

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._responses[min(len(self.requests) - 1, len(self._responses) - 1)]


def html_response(status_code: int, text: str = "") -> httpx.Response:
    return httpx.Response(status_code=status_code, text=text)


@pytest.fixture
async def make_client() -> AsyncIterator[Callable[..., tuple[AutoRiaClient, FakeAutoRia]]]:
    """Фабрика «клієнт + підставний AUTO.RIA».

    `min_request_interval=0`: пауза ввічливості перевіряється окремим тестом, а
    решті додала б по три секунди на кожен запит.
    """
    clients: list[AutoRiaClient] = []

    def factory(
        responses: list[httpx.Response] | httpx.Response, **kwargs: Any
    ) -> tuple[AutoRiaClient, FakeAutoRia]:
        fake = FakeAutoRia(responses if isinstance(responses, list) else [responses])
        kwargs.setdefault("min_request_interval", 0)
        client = AutoRiaClient(base_url="https://autoria.test", transport=fake.transport, **kwargs)
        clients.append(client)
        return client, fake

    yield factory

    for client in clients:
        await client.aclose()


@pytest.fixture
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Прибрати справжні паузи бекофу, зберігши їхню тривалість для перевірки."""
    delays: list[float] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(delay: float, *args: Any, **kwargs: Any) -> Any:
        delays.append(delay)
        return await real_sleep(0, *args, **kwargs)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return delays
