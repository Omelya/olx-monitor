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


# ───────────────────────────── радіус ──────────────────────────────


async def test_distance_without_city_is_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """Радіус без міста — гарантовані 400 від OLX (§3.6.3), ловимо їх у себе."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", "distance": 30}),
        headers=headers,
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"
    assert "params" in _fields(response)


async def test_distance_with_region_only_is_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """Область як якір не годиться — OLX хоче саме `city_id` (§3.6.3)."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"region_id": 25, "distance": 50}),
        headers=headers,
    )

    assert response.status_code == 422


async def test_zero_distance_without_city_is_allowed(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """`0` — це «без радіуса» (§3.6.2), і в запит до OLX він не поїде взагалі."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", "distance": 0}),
        headers=headers,
    )

    assert response.status_code == 201, response.text


async def test_fractional_distance_is_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """`distance=10.5` OLX відхиляє 400-кою — «не ціле число» (§3.6.3)."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"city_id": 268, "distance": 10.5}),
        headers=headers,
    )

    assert response.status_code == 422


async def test_negative_distance_is_rejected(client: AsyncClient, headers: dict[str, str]) -> None:
    """`distance=-5` — 400 `Distance be a digit greater or equal zero` (§3.6.3)."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"city_id": 268, "distance": -5}),
        headers=headers,
    )

    assert response.status_code == 422


async def test_distance_with_district_is_allowed(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """Радіус разом із районом — дозволений, хоч і міряється від району (§3.6.4).

    Технічно такий фільтр працює: 30 км від Печерського — це просто інше коло,
    ніж 30 км від центру Києва (14927 проти 15373). Відхиляти його означало б
    порушити наскрізне правило «збережені `params` не чіпаємо». Розводить їх
    форма, де людині є кому пояснити різницю.
    """
    response = await client.post(
        "/filters",
        json=filter_payload(params={"city_id": 268, "district_id": 11, "distance": 30}),
        headers=headers,
    )

    assert response.status_code == 201, response.text


async def test_distance_survives_save_and_read(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """Радіус має дожити до читання фільтра — і числом, а не рядком."""
    created = await client.post(
        "/filters",
        json=filter_payload(params={"category_id": 85, "city_id": 268, "distance": 30}),
        headers=headers,
    )
    assert created.status_code == 201, created.text

    read = await client.get(f"/filters/{created.json()['id']}", headers=headers)

    assert read.status_code == 200
    assert read.json()["params"]["distance"] == 30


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


# ─────────────────── категорійні фільтри: форма ключа (#463) ───────────────


@pytest.mark.parametrize(
    "key",
    [
        "filter_enum_fuel_type",
        "filter_float_total_area",
        "filter_bool_commission",
        "filter_enum_fuel_type[0]",
        "filter_enum_fuel_type[12]",
        "filter_float_total_area:from",
        "filter_float_total_area:to",
    ],
    ids=[
        "enum без індексу",
        "float без суфіксу",
        "bool",
        "enum з індексом [0]",
        "enum з індексом [12]",
        "float :from",
        "float :to",
    ],
)
async def test_all_three_prefixes_and_forms_are_accepted(
    client: AsyncClient, headers: dict[str, str], key: str
) -> None:
    """`filter_bool_*` і індексована форма — те, що раніше відхиляла регулярка (§463)."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"category_id": 1602, key: "1"}),
        headers=headers,
    )

    assert response.status_code == 201, response.text
    assert response.json()["params"][key] == "1"


@pytest.mark.parametrize(
    "key",
    [
        "filter_enum_x[]",
        "filter_enum_x[a]",
        "filter_float_x:middle",
        "filter_bogus_x",
        "filter_enum_x[0]extra",
    ],
    ids=[
        "порожній індекс",
        "нечисловий індекс",
        "невідомий суфікс",
        "невідомий префікс",
        "хвіст після індексу",
    ],
)
async def test_malformed_extra_keys_are_still_rejected(
    client: AsyncClient, headers: dict[str, str], key: str
) -> None:
    """Розширена регулярка не повинна стати діркою — форма все ще перевіряється."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", key: "1"}),
        headers=headers,
    )

    assert response.status_code == 422


async def test_filter_enum_price_is_rejected(client: AsyncClient, headers: dict[str, str]) -> None:
    """OLX оголошує `filter_enum_price`, але не фільтрує ним — завжди 0 результатів (§4.3.2)."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"category_id": 1602, "filter_enum_price:from": 500000}),
        headers=headers,
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"


async def test_filter_float_price_is_still_accepted(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """Лише `filter_enum_price` мертвий — `filter_float_price` (наш `price_from`) робочий."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"category_id": 1602, "price_from": 500000}),
        headers=headers,
    )

    assert response.status_code == 201, response.text


@pytest.mark.parametrize("value", ["1", "0"], ids=["true", "false"])
async def test_filter_bool_accepts_both_states(
    client: AsyncClient, headers: dict[str, str], value: str
) -> None:
    """`filter_bool_*=0` — явне «ні», а не «без фільтра» (кат. 6: =1 → 6839, =0 → 25300, §4.3.3)."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"category_id": 6, "filter_bool_eoselia": value}),
        headers=headers,
    )

    assert response.status_code == 201, response.text
    assert response.json()["params"]["filter_bool_eoselia"] == value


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


# ─────────────────────────── виключні слова ────────────────────────────
#
# Це наш фільтр, а не параметр OLX, і саме звідси ростуть обидві вимоги до
# схеми: слова мусять лежати **поруч** з `params` (усе, що всередині, їде в
# запит до OLX, а мінус-слова там дають 400) і **не** зараховуватись у
# «мінімум один зі звужувальних». Фільтр без звуження тягне пів-OLX і лише
# потім щось відкидає — це найдорожчий можливий запит у чужий продакшн.


async def test_exclude_words_are_trimmed_lowercased_and_deduped(
    client: AsyncClient, headers: dict[str, str], db_session: AsyncSession
) -> None:
    response = await client.post(
        "/filters",
        json=filter_payload(
            exclude_words=["  На Запчастини ", "на запчастини", "РОЗБИТИЙ", "", "   "]
        ),
        headers=headers,
    )

    assert response.status_code == 201
    assert response.json()["exclude_words"] == ["на запчастини", "розбитий"]
    stored = await db_session.scalar(select(Filter).where(Filter.id == response.json()["id"]))
    assert stored is not None
    assert stored.exclude_words == ["на запчастини", "розбитий"]


async def test_inner_whitespace_in_a_phrase_is_collapsed(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """«на  запчастини» і «на запчастини» — одна фраза, а не дві."""
    response = await client.post(
        "/filters",
        json=filter_payload(exclude_words=["на  запчастини", "на\tзапчастини"]),
        headers=headers,
    )

    assert response.status_code == 201
    assert response.json()["exclude_words"] == ["на запчастини"]


async def test_exclude_words_default_to_an_empty_list(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.post("/filters", json=filter_payload(), headers=headers)

    assert response.status_code == 201
    assert response.json()["exclude_words"] == []


async def test_too_many_exclude_words_are_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.post(
        "/filters",
        json=filter_payload(exclude_words=[f"слово{number}" for number in range(51)]),
        headers=headers,
    )

    assert response.status_code == 422
    assert _fields(response) == {"exclude_words"}


async def test_too_long_exclude_word_is_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.post(
        "/filters", json=filter_payload(exclude_words=["я" * 51]), headers=headers
    )

    assert response.status_code == 422
    assert _fields(response) == {"exclude_words"}


async def test_word_without_letters_or_digits_is_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """Слово з самих розділових знаків нормалізація з'їдає до порожнечі.

    Зберегти його означало б показати людині фільтр, який ніколи не спрацює, —
    і не сказати про це.
    """
    response = await client.post(
        "/filters", json=filter_payload(exclude_words=["!!!"]), headers=headers
    )

    assert response.status_code == 422
    assert _fields(response) == {"exclude_words"}


async def test_exclude_words_inside_params_are_rejected(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """У `params` їм не місце: звідти вони поїхали б у запит до OLX і дали 400."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"query": "iphone", "exclude_words": ["розбитий"]}),
        headers=headers,
    )

    assert response.status_code == 422


async def test_exclude_words_do_not_count_as_a_narrowing_param(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """Фільтр «уся видача OLX мінус одне слово» створити не можна."""
    response = await client.post(
        "/filters",
        json=filter_payload(params={"price_to": 5000}, exclude_words=["розбитий"]),
        headers=headers,
    )

    assert response.status_code == 422
    assert "params" in _fields(response)


async def test_put_without_exclude_words_clears_them(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """PUT замінює поле цілком — так само, як `check_interval_seconds`."""
    created = await client.post(
        "/filters", json=filter_payload(exclude_words=["розбитий"]), headers=headers
    )
    filter_id = created.json()["id"]

    updated = await client.put(
        f"/filters/{filter_id}", json=filter_payload(name="без слів"), headers=headers
    )

    assert updated.status_code == 200
    assert updated.json()["exclude_words"] == []


async def test_exclude_words_survive_save_and_read(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    created = await client.post(
        "/filters", json=filter_payload(exclude_words=["на запчастини"]), headers=headers
    )
    filter_id = created.json()["id"]

    read = await client.get(f"/filters/{filter_id}", headers=headers)

    assert read.status_code == 200
    assert read.json()["exclude_words"] == ["на запчастини"]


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
