"""Валідація параметрів фільтра — «здоровий глузд» на рівні API.

Особливо важлива саме тут: OLX **мовчки ігнорує невідомі параметри**
(`docs/olx-api/README.md`, §3.2), тому єдиний, хто може сказати користувачу
«такого фільтра не існує», — це ми.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import Filter
from tests.conftest import auth_headers, create_user_with_tokens, error_code, filter_payload


@pytest.fixture
async def headers(client: AsyncClient) -> dict[str, str]:
    tokens = await create_user_with_tokens(client, "validation@example.com")
    return auth_headers(tokens["access_token"])


def _fields(response: object) -> set[str | None]:
    return {detail["field"] for detail in response.json()["error"]["details"]}  # type: ignore[attr-defined]


# ──────────────────────────────── ціна ─────────────────────────────────


async def test_price_from_greater_than_price_to_is_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", "price_from": 20000, "price_to": 5000}),
        headers=headers,
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"
    assert "params" in _fields(response)


async def test_equal_prices_are_allowed(client: AsyncClient, headers: dict[str, str]) -> None:
    """«Рівно 5000» — цілком осмислений фільтр, забороняти його немає причин."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", "price_from": 5000, "price_to": 5000}),
        headers=headers,
    )

    assert response.status_code == 201


async def test_negative_price_is_rejected(client: AsyncClient, headers: dict[str, str]) -> None:
    response = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", "price_from": -1}),
        headers=headers,
    )

    assert response.status_code == 422


async def test_stored_params_contain_only_what_was_set(
    client: AsyncClient, headers: dict[str, str], db_session: AsyncSession
) -> None:
    """У JSONB лягає рівно те, що задав користувач, — без двох десятків `null`.

    У відповіді API незадані поля навпаки присутні як `null`: так згенерований
    клієнт бачить повний перелік полів. Асиметрія навмисна.
    """
    created = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", "category_id": 85}),
        headers=headers,
    )

    stored = await db_session.scalar(select(Filter.params).where(Filter.id == created.json()["id"]))
    assert stored == {"query": "iphone", "category_id": 85}
    assert created.json()["params"]["price_from"] is None


async def test_price_survives_round_trip_as_number(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """У JSONB ціна має лежати числом, а не рядком «5000.00»."""
    created = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", "price_from": 5000.5, "price_to": 20000}),
        headers=headers,
    )

    assert created.status_code == 201
    params = created.json()["params"]
    assert params["price_from"] == 5000.5
    assert isinstance(params["price_from"], (int, float))


# ───────────────────────── періодичність перевірки ─────────────────────


@pytest.mark.parametrize("interval", [0, 1, 60, 179, -300])
async def test_check_interval_below_minimum_is_rejected(
    client: AsyncClient, headers: dict[str, str], interval: int
) -> None:
    response = await client.post(
        "/filters", json=filter_payload(check_interval_seconds=interval), headers=headers
    )

    assert response.status_code == 422
    assert "check_interval_seconds" in _fields(response)


async def test_minimum_check_interval_is_accepted(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.post(
        "/filters",
        json=filter_payload(check_interval_seconds=settings.min_check_interval_seconds),
        headers=headers,
    )

    assert response.status_code == 201
    assert response.json()["check_interval_seconds"] == 180


async def test_absurdly_long_interval_is_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.post(
        "/filters", json=filter_payload(check_interval_seconds=10**9), headers=headers
    )

    assert response.status_code == 422


# ──────────────────────────────── ім'я ─────────────────────────────────


@pytest.mark.parametrize("name", ["", "   ", "\t\n"], ids=["порожнє", "пробіли", "табуляція"])
async def test_empty_name_is_rejected(
    client: AsyncClient, headers: dict[str, str], name: str
) -> None:
    response = await client.post("/filters", json=filter_payload(name), headers=headers)

    assert response.status_code == 422
    assert "name" in _fields(response)


async def test_name_is_trimmed(client: AsyncClient, headers: dict[str, str]) -> None:
    response = await client.post("/filters", json=filter_payload("  Ноутбуки  "), headers=headers)

    assert response.status_code == 201
    assert response.json()["name"] == "Ноутбуки"


async def test_too_long_name_is_rejected(client: AsyncClient, headers: dict[str, str]) -> None:
    response = await client.post("/filters", json=filter_payload("x" * 201), headers=headers)

    assert response.status_code == 422


# ─────────────────────────── параметри пошуку ──────────────────────────


async def test_params_without_narrowing_criteria_are_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """Фільтр без жодного звужувального параметра = «уся видача OLX»."""
    response = await client.post(
        "/filters", json=filter_payload(params={"currency": "UAH"}), headers=headers
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"


async def test_empty_params_are_rejected(client: AsyncClient, headers: dict[str, str]) -> None:
    response = await client.post("/filters", json=filter_payload(params={}), headers=headers)

    assert response.status_code == 422


@pytest.mark.parametrize(
    "params",
    [
        {"query": "iphone"},
        {"category_id": 85},
        {"region_id": 25},
        {"city_id": 268},
    ],
    ids=["лише запит", "лише категорія", "лише область", "лише місто"],
)
async def test_any_single_narrowing_param_is_enough(
    client: AsyncClient, headers: dict[str, str], params: dict[str, object]
) -> None:
    response = await client.post("/filters", json=filter_payload(params=params), headers=headers)

    assert response.status_code == 201, response.text


async def test_district_without_city_is_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """`district_id` в OLX працює лише разом із `city_id` (розвідка, §3.1)."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", "district_id": 17}),
        headers=headers,
    )

    assert response.status_code == 422


async def test_unknown_param_key_is_rejected(client: AsyncClient, headers: dict[str, str]) -> None:
    """Друкарська помилка в назві параметра не має тихо осідати в БД.

    OLX на такий параметр відповість 200 і просто його проігнорує — фільтр
    виглядатиме робочим, а працюватиме ширше, ніж очікує користувач.
    """
    response = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", "categry_id": 85}),
        headers=headers,
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"


async def test_category_specific_filters_are_allowed(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """Категорійні фільтри OLX перелічити наперед неможливо — вони проходять."""
    response = await client.post(
        "/filters",
        json=filter_payload(
            params={
                "query": "golf",
                "category_id": 1532,
                "filter_enum_car_body": ["hatchback"],
                "filter_float_year:from": 2015,
            }
        ),
        headers=headers,
    )

    assert response.status_code == 201, response.text
    params = response.json()["params"]
    assert params["filter_enum_car_body"] == ["hatchback"]
    assert params["filter_float_year:from"] == 2015


async def test_nested_object_in_extra_param_is_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """`params` має лишатися пласким — вкладені об'єкти fetcher не перетворить на query string."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", "filter_enum_x": {"nested": 1}}),
        headers=headers,
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "params",
    [
        {"query": "iphone", "owner_type": "corporate"},
        {"query": "iphone", "state": ["refurbished"]},
        {"query": "iphone", "sort_by": "totally_bogus:asc"},
        {"query": "iphone", "currency": "PLN"},
        {"query": "iphone", "category_id": 0},
        {"query": "iphone", "category_id": -5},
    ],
    ids=[
        "чужий owner_type",
        "чужий state",
        "чуже sort_by",
        "чужа валюта",
        "нульова категорія",
        "від'ємна категорія",
    ],
)
async def test_enum_values_are_checked(
    client: AsyncClient, headers: dict[str, str], params: dict[str, object]
) -> None:
    response = await client.post("/filters", json=filter_payload(params=params), headers=headers)

    assert response.status_code == 422


async def test_unknown_top_level_field_is_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """`extra="forbid"` на тілі запиту: одруківка в назві поля має бути помітною."""
    response = await client.post(
        "/filters", json=filter_payload(chek_interval_seconds=300), headers=headers
    )

    assert response.status_code == 422


# ──────────────────────── формат помилок і схема ───────────────────────


async def test_error_envelope_shape(client: AsyncClient, headers: dict[str, str]) -> None:
    """Один конверт для всіх помилок — контракт для згенерованого клієнта."""
    response = await client.post("/filters", json=filter_payload(""), headers=headers)

    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert isinstance(body["error"]["code"], str)
    assert isinstance(body["error"]["message"], str)
    assert all({"field", "message"} == set(detail) for detail in body["error"]["details"])


async def test_not_found_route_uses_same_envelope(client: AsyncClient) -> None:
    response = await client.get("/no-such-route")

    assert response.status_code == 404
    assert error_code(response) == "not_found"
