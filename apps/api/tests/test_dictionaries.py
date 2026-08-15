"""`/dictionaries/*`: доступ, кеш і поведінка, коли OLX мовчить.

Мережі немає: у справжній `OlxClient` підставляється `httpx.MockTransport`,
тобто перевіряється весь ланцюг «маршрут → сервіс → клієнт», а не його
спрощена копія. Redis — `fakeredis`, зі справжньою семантикою TTL.

Головне, що тут перевіряється, — **деградація**. Довідники змінюються раз на
місяці, і форма фільтра не має лежати через те, що чужий сервіс не відповів:
спочатку протухлий кеш, потім закомічений снімок, і лише коли немає нічого —
503 із зрозумілим кодом, на який фронтенд вмикає ручне введення id.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fakeredis.aioredis import FakeRedis
from httpx import AsyncClient

from app.api.deps import get_dictionary_service
from app.main import app
from app.olx import OlxClient
from app.olx import snapshots as snapshot_files
from app.services.dictionaries import DictionaryService, cache_key
from tests.conftest import auth_headers, create_user_with_tokens, error_code

REGIONS = [
    {"id": 13, "name": "Івано-Франківська область", "normalized_name": "if"},
    {"id": 25, "name": "Київська область", "normalized_name": "ko"},
    {"id": 24, "name": "Вінницька область", "normalized_name": "vin"},
]
CITIES = [
    {"id": 268, "name": "Київ", "normalized_name": "kiev", "has_districts": True},
    {"id": 60, "name": "Біла Церква", "normalized_name": "belayatserkov", "has_districts": False},
]
DISTRICTS = [
    {"id": 1, "city_id": 268, "name": "Голосіївський"},
    {"id": 17, "city_id": 268, "name": "Солом'янський"},
]
CATEGORY_TREE = {
    "37": {"id": 37, "parentId": 0, "level": 1, "name": "Електроніка"},
    "85": {"id": 85, "parentId": 37, "level": 2, "name": "Смартфони"},
}


def olx_page(state: dict[str, Any]) -> str:
    """HTML з двічі закодованим `__PRERENDERED_STATE__` — як віддає OLX (§5)."""
    return (
        "<script>window.__PRERENDERED_STATE__ = "
        f"{json.dumps(json.dumps(state, ensure_ascii=False))};</script>"
    )


def working_olx() -> httpx.MockTransport:
    """OLX, який відповідає на всі чотири запити довідників."""

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/cities/"):
            return httpx.Response(200, json={"data": CITIES})
        if path.endswith("/districts/"):
            return httpx.Response(200, json={"data": DISTRICTS})
        if path.endswith("/regions/"):
            return httpx.Response(200, json={"data": REGIONS})
        return httpx.Response(200, text=olx_page({"categories": {"list": CATEGORY_TREE}}))

    return httpx.MockTransport(handle)


def broken_olx() -> httpx.MockTransport:
    """OLX, до якого не достукатися. Найчастіший реальний збій — саме мережевий."""

    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("OLX недоступний", request=request)

    return httpx.MockTransport(handle)


class Olx:
    """Підставний OLX плюс лічильник походів — щоб бачити, чи спрацював кеш."""

    def __init__(self, transport: httpx.MockTransport) -> None:
        self.transport = transport
        self.calls = 0

    def factory(self) -> OlxClient:
        self.calls += 1
        return OlxClient(
            base_url="https://olx.test",
            transport=self.transport,
            min_request_interval=0,
            # Ретраї з бекофом додали б тестам 7 секунд сну на кожен збій, а
            # перевіряються вони окремо, у tests/olx/test_client.py.
            max_retries=0,
        )


@pytest.fixture
async def redis() -> AsyncIterator[FakeRedis]:
    """Свій Redis на кожен тест — інакше кеш «протікав» би між ними."""
    fake = FakeRedis(decode_responses=True)
    yield fake
    await fake.aclose()


@pytest.fixture
def use_olx(redis: FakeRedis) -> Callable[[httpx.MockTransport], Olx]:
    """Підмінити довідниковий сервіс на такий, що ходить у підставний OLX."""

    def override(transport: httpx.MockTransport) -> Olx:
        olx = Olx(transport)
        app.dependency_overrides[get_dictionary_service] = lambda: DictionaryService(
            redis, olx.factory
        )
        return olx

    return override


@pytest.fixture
async def token(client: AsyncClient) -> str:
    tokens = await create_user_with_tokens(client, "dictionaries@example.com")
    return tokens["access_token"]


# ─────────────────────────────── доступ ───────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        "/dictionaries/regions",
        "/dictionaries/regions/25/cities",
        "/dictionaries/cities/268/districts",
        "/dictionaries/categories",
    ],
)
async def test_dictionaries_require_authentication(client: AsyncClient, path: str) -> None:
    """Дані публічні, але відкритий проксі до чужого API — ні.

    Без автентифікації будь-хто ганяв би трафік в OLX з наших IP.
    """
    response = await client.get(path)

    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


# ──────────────────────────────── кеш ────────────────────────────────


async def test_regions_are_fetched_once_and_then_served_from_cache(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    olx = use_olx(working_olx())

    first = await client.get("/dictionaries/regions", headers=auth_headers(token))
    second = await client.get("/dictionaries/regions", headers=auth_headers(token))

    assert first.json()["source"] == "olx"
    assert second.json()["source"] == "cache"
    assert olx.calls == 1, "другий запит мав узяти дані з кешу, а не піти в OLX"
    assert second.json()["items"] == first.json()["items"]


async def test_regions_are_sorted_by_ukrainian_alphabet(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """`і` за кодом символу йде перед `а` — без власного порядку список виглядав би дивно."""
    use_olx(working_olx())

    response = await client.get("/dictionaries/regions", headers=auth_headers(token))

    assert [item["name"] for item in response.json()["items"]] == [
        "Вінницька область",
        "Івано-Франківська область",
        "Київська область",
    ]


async def test_cities_keep_has_districts_flag(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Форма показує селект районів лише там, де вони є, — саме за цим прапорцем."""
    use_olx(working_olx())

    response = await client.get("/dictionaries/regions/25/cities", headers=auth_headers(token))
    cities = {item["name"]: item["has_districts"] for item in response.json()["items"]}

    assert cities == {"Біла Церква": False, "Київ": True}


async def test_categories_arrive_as_a_flat_tree(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Дерево — плоский список із `parent_id`; корінь має `parent_id: null`."""
    use_olx(working_olx())

    response = await client.get("/dictionaries/categories", headers=auth_headers(token))
    items = {item["id"]: item for item in response.json()["items"]}

    assert items[37]["parent_id"] is None
    assert items[85]["parent_id"] == 37
    assert items[85]["name"] == "Смартфони"


# ───────────────────────────── деградація ─────────────────────────────


async def test_stale_cache_is_served_when_olx_is_down(
    client: AsyncClient,
    token: str,
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Протухлий довідник — погана відповідь. Порожній селект — гірша."""
    long_ago = (datetime.now(UTC) - timedelta(days=365)).isoformat()
    await redis.set(
        cache_key("cities:25"),
        json.dumps({"fetched_at": long_ago, "items": CITIES}),
    )
    use_olx(broken_olx())

    response = await client.get("/dictionaries/regions/25/cities", headers=auth_headers(token))

    assert response.status_code == 200
    assert response.json()["source"] == "stale_cache"
    assert [item["name"] for item in response.json()["items"]] == ["Біла Церква", "Київ"]


async def test_categories_fall_back_to_the_committed_snapshot(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Кеш порожній, OLX мовчить — лишається снімок у репозиторії.

    Це і є головна причина його існування: після `docker compose down -v` кеш
    порожній, і без снімка форма лишилася б узагалі без категорій.
    """
    use_olx(broken_olx())

    response = await client.get("/dictionaries/categories", headers=auth_headers(token))
    body = response.json()

    assert response.status_code == 200
    assert body["source"] == "snapshot"
    # Снімок реальний, з OLX: 2202 вузли, 16 з них верхнього рівня.
    assert len(body["items"]) > 2000
    assert sum(1 for item in body["items"] if item["parent_id"] is None) == 16


async def test_regions_fall_back_to_the_committed_snapshot(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    use_olx(broken_olx())

    response = await client.get("/dictionaries/regions", headers=auth_headers(token))

    assert response.status_code == 200
    assert response.json()["source"] == "snapshot"
    assert len(response.json()["items"]) == 25


async def test_cities_return_503_when_there_is_nothing_to_show(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Міст у снімку немає (29 798 записів), тож тут деградувати нікуди.

    Саме заради цього випадку у формі лишилося ручне введення id: 503 з
    машиночитним кодом — це сигнал перемкнутися на нього, а не тупик.
    """
    use_olx(broken_olx())

    response = await client.get("/dictionaries/regions/25/cities", headers=auth_headers(token))

    assert response.status_code == 503
    assert error_code(response) == "service_unavailable"


async def test_snapshot_failure_does_not_become_500(
    client: AsyncClient,
    token: str,
    use_olx: Callable[[httpx.MockTransport], Olx],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Зіпсований снімок — це «немає резерву», а не аварія застосунку."""
    monkeypatch.setattr(snapshot_files, "load_categories", lambda: None)
    use_olx(broken_olx())

    response = await client.get("/dictionaries/categories", headers=auth_headers(token))

    assert response.status_code == 503
    assert error_code(response) == "service_unavailable"


async def test_broken_cache_entry_is_ignored_not_fatal(
    client: AsyncClient,
    token: str,
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Несумісний запис у кеші має призводити до походу в OLX, а не до 500."""
    await redis.set(cache_key("regions"), "{зовсім не json")
    use_olx(working_olx())

    response = await client.get("/dictionaries/regions", headers=auth_headers(token))

    assert response.status_code == 200
    assert response.json()["source"] == "olx"


async def test_districts_of_a_city_without_them_is_an_empty_list(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Порожній список — валідна відповідь: райони мають лише 13 міст із ~30 тисяч."""

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    use_olx(httpx.MockTransport(handle))

    response = await client.get("/dictionaries/cities/60/districts", headers=auth_headers(token))

    assert response.status_code == 200
    assert response.json()["items"] == []


async def test_city_id_must_be_positive(client: AsyncClient, token: str) -> None:
    """Межу перевіряє маршрут — щоб на явну дурницю не витрачався похід в OLX."""
    response = await client.get("/dictionaries/cities/0/districts", headers=auth_headers(token))

    assert response.status_code == 422
    assert error_code(response) == "validation_error"
