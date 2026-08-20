"""Обв'язка тестів клієнта до OLX: зразки відповідей і підставний транспорт.

**Фікстури — це справжні відповіді OLX**, збережені під час розвідки в
`docs/olx-api/samples/`. Не вигадані JSON-и: тест, написаний під власну
фантазію про схему, ловить лише власні помилки, а нам потрібні чужі.

**Мережі в цих тестах немає.** `httpx.MockTransport` підставляється в той
самий `OlxClient`, який ходить у прод, — тобто перевіряється справжній код
клієнта, а не його спрощена копія.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.olx import OlxClient

API_ROOT = Path(__file__).resolve().parents[2]


def _sample_dir_candidates() -> tuple[Path, ...]:
    """Де шукати зразки — тести мають працювати і в контейнері, і з хоста.

    1. `OLX_SAMPLES_DIR` — так їх бачить контейнер: у нього монтується лише
       `apps/api`, а зразки лежать поза ним (див. `docker-compose.override.yml`).
    2. `docs/olx-api/samples` у будь-якому з батьківських каталогів — коли
       pytest запускають прямо з репо. Перебираємо `parents`, а не фіксований
       індекс: у контейнері корінь — `/app`, і стількох рівнів там просто немає.
    """
    override = os.environ.get("OLX_SAMPLES_DIR")
    candidates = [Path(override)] if override else []
    candidates.extend(parent / "docs" / "olx-api" / "samples" for parent in API_ROOT.parents)
    return tuple(candidates)


def samples_dir() -> Path:
    candidates = _sample_dir_candidates()
    for candidate in candidates:
        # Саме `*.json`, а не `is_dir()`: порожній каталог по дорозі (напр.
        # залишок від точки монтування) інакше «переміг» би справжні зразки, і
        # тести падали б із незрозумілим FileNotFoundError.
        if candidate.is_dir() and any(candidate.glob("*.json")):
            return candidate
    raise RuntimeError(
        "Не знайдено зразків відповідей OLX (docs/olx-api/samples). Перевірені шляхи: "
        + ", ".join(str(path) for path in candidates)
    )


def load_sample(name: str) -> Any:
    """Зразок відповіді OLX за іменем файла (без `.json`)."""
    return json.loads((samples_dir() / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def single_offer() -> dict[str, Any]:
    """Повне активне оголошення з `/offers/{id}/` — усі поля, ціна зі знижкою."""
    payload: dict[str, Any] = load_sample("offer-single-active")["data"]
    return payload


@pytest.fixture(scope="session")
def search_response() -> dict[str, Any]:
    """Видача `sort_by=created_at:desc` — з промо-індексами в `metadata`."""
    payload: dict[str, Any] = load_sample("offers-sorted-created-desc")
    return payload


@pytest.fixture(scope="session")
def filtered_response() -> dict[str, Any]:
    """Видача з вісьмома фільтрами одразу — джерело еталонного URL для мапінгу."""
    payload: dict[str, Any] = load_sample("offers-search-combined-filters")
    return payload


@pytest.fixture(scope="session")
def distance_probes() -> dict[str, Any]:
    """Проби радіуса (§3.6): які імена параметра справді змінюють вибірку."""
    payload: dict[str, Any] = load_sample("search-distance")
    return payload


@pytest.fixture(scope="session")
def liveness_states() -> dict[str, Any]:
    """200 / 410 / 404 поруч — основа трекінгу стану оголошення."""
    payload: dict[str, Any] = load_sample("offer-liveness-states")["outcomes"]
    return payload


class FakeOlx:
    """Записує запити й віддає підготовлені відповіді.

    Черга відповідей, а не одна: половина тестів тут — про ретраї, і їм треба
    «503, потім 200».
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
        # Остання відповідь повторюється: тестам про «завжди 503» не треба
        # рахувати, скільки саме спроб зробить клієнт.
        return self._responses[min(len(self.requests) - 1, len(self._responses) - 1)]


def json_response(status_code: int, payload: Any, **kwargs: Any) -> httpx.Response:
    return httpx.Response(status_code=status_code, json=payload, **kwargs)


@pytest.fixture
async def make_client() -> AsyncIterator[Callable[..., tuple[OlxClient, FakeOlx]]]:
    """Фабрика «клієнт + підставний OLX».

    `min_request_interval=0`: пауза ввічливості перевіряється окремим тестом,
    а решті тестів вона додала б по дві секунди на кожен запит.
    """
    clients: list[OlxClient] = []

    def factory(
        responses: list[httpx.Response] | httpx.Response, **kwargs: Any
    ) -> tuple[OlxClient, FakeOlx]:
        fake = FakeOlx(responses if isinstance(responses, list) else [responses])
        kwargs.setdefault("min_request_interval", 0)
        client = OlxClient(base_url="https://olx.test", transport=fake.transport, **kwargs)
        clients.append(client)
        return client, fake

    yield factory

    for client in clients:
        await client.aclose()


@pytest.fixture
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Прибрати справжні паузи бекофу, зберігши їхню тривалість для перевірки.

    Без цього тест на ретраї чекав би 1 + 2 + 4 секунди по-справжньому.
    """
    delays: list[float] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(delay: float, *args: Any, **kwargs: Any) -> Any:
        delays.append(delay)
        return await real_sleep(0, *args, **kwargs)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return delays
