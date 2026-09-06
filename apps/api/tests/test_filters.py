"""CRUD фільтрів і — головне — ізоляція між користувачами."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.core.config import settings
from tests.conftest import auth_headers, create_user_with_tokens, error_code, filter_payload

# ────────────────────────────── доступ ──────────────────────────────


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/filters"),
        ("POST", "/filters"),
        ("GET", "/filters/1"),
        ("PUT", "/filters/1"),
        ("PATCH", "/filters/1/active"),
        ("DELETE", "/filters/1"),
    ],
)
async def test_filters_require_authentication(client: AsyncClient, method: str, path: str) -> None:
    response = await client.request(method, path, json=filter_payload())

    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


# ─────────────────────────── повний цикл ────────────────────────────


async def test_full_crud_cycle(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "crud@example.com")
    headers = auth_headers(tokens["access_token"])

    # створення
    created = await client.post("/filters", json=filter_payload(), headers=headers)
    assert created.status_code == 201, created.text
    body = created.json()
    filter_id = body["id"]
    assert body["name"] == "iPhone 15 у Києві"
    assert body["is_active"] is True
    assert body["check_interval_seconds"] == 300
    assert body["params"]["query"] == "iphone 15"
    assert body["params"]["category_id"] == 85
    assert body["last_checked_at"] is None

    # список
    listed = await client.get("/filters", headers=headers)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [filter_id]

    # читання одного
    fetched = await client.get(f"/filters/{filter_id}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["id"] == filter_id

    # оновлення
    updated = await client.put(
        f"/filters/{filter_id}",
        json=filter_payload(
            name="iPhone 15 Pro",
            params={"query": "iphone 15 pro", "category_id": 85, "city_id": 268},
            check_interval_seconds=600,
        ),
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "iPhone 15 Pro"
    assert updated.json()["check_interval_seconds"] == 600
    assert updated.json()["params"]["query"] == "iphone 15 pro"
    # PUT замінює params цілком: ціни, що були в старому фільтрі, зникли.
    assert updated.json()["params"]["price_from"] is None
    assert updated.json()["params"]["price_to"] is None

    # перемикання is_active окремим маршрутом
    toggled = await client.patch(
        f"/filters/{filter_id}/active", json={"is_active": False}, headers=headers
    )
    assert toggled.status_code == 200
    assert toggled.json()["is_active"] is False
    # решта полів лишилася недоторканою
    assert toggled.json()["name"] == "iPhone 15 Pro"
    assert toggled.json()["check_interval_seconds"] == 600

    back_on = await client.patch(
        f"/filters/{filter_id}/active", json={"is_active": True}, headers=headers
    )
    assert back_on.json()["is_active"] is True

    # видалення
    deleted = await client.delete(f"/filters/{filter_id}", headers=headers)
    assert deleted.status_code == 204

    gone = await client.get(f"/filters/{filter_id}", headers=headers)
    assert gone.status_code == 404
    assert error_code(gone) == "filter_not_found"

    assert (await client.get("/filters", headers=headers)).json() == []


async def test_delete_twice_is_404(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "twice@example.com")
    headers = auth_headers(tokens["access_token"])
    filter_id = (await client.post("/filters", json=filter_payload(), headers=headers)).json()["id"]

    assert (await client.delete(f"/filters/{filter_id}", headers=headers)).status_code == 204
    assert (await client.delete(f"/filters/{filter_id}", headers=headers)).status_code == 404


async def test_create_inactive_filter(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "inactive@example.com")
    headers = auth_headers(tokens["access_token"])

    created = await client.post("/filters", json=filter_payload(is_active=False), headers=headers)

    assert created.status_code == 201
    assert created.json()["is_active"] is False


async def test_missing_filter_is_404(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "missing@example.com")

    response = await client.get("/filters/999999", headers=auth_headers(tokens["access_token"]))

    assert response.status_code == 404
    assert error_code(response) == "filter_not_found"


# ─────────────────── ізоляція між користувачами ────────────────────


async def test_list_returns_only_own_filters(client: AsyncClient) -> None:
    alice = await create_user_with_tokens(client, "alice@example.com")
    bob = await create_user_with_tokens(client, "bob@example.com")

    await client.post(
        "/filters", json=filter_payload("Фільтр Аліси"), headers=auth_headers(alice["access_token"])
    )
    await client.post(
        "/filters", json=filter_payload("Фільтр Боба"), headers=auth_headers(bob["access_token"])
    )

    alice_filters = await client.get("/filters", headers=auth_headers(alice["access_token"]))
    bob_filters = await client.get("/filters", headers=auth_headers(bob["access_token"]))

    assert [item["name"] for item in alice_filters.json()] == ["Фільтр Аліси"]
    assert [item["name"] for item in bob_filters.json()] == ["Фільтр Боба"]


async def test_user_cannot_touch_foreign_filter(client: AsyncClient) -> None:
    """Ключова перевірка задачі.

    Аліса намагається прочитати, змінити, перемкнути й видалити фільтр Боба.
    Кожна спроба має дати **404, а не 403**: 403 підтвердив би, що об'єкт із
    таким id існує, і дозволив би перебором вивчати чужі дані.
    """
    alice = await create_user_with_tokens(client, "a@example.com")
    bob = await create_user_with_tokens(client, "b@example.com")

    bob_filter = await client.post(
        "/filters",
        json=filter_payload("Приватний фільтр Боба"),
        headers=auth_headers(bob["access_token"]),
    )
    bob_filter_id = bob_filter.json()["id"]
    alice_headers = auth_headers(alice["access_token"])

    attempts = {
        "read": await client.get(f"/filters/{bob_filter_id}", headers=alice_headers),
        "update": await client.put(
            f"/filters/{bob_filter_id}", json=filter_payload("Захоплено"), headers=alice_headers
        ),
        "toggle": await client.patch(
            f"/filters/{bob_filter_id}/active", json={"is_active": False}, headers=alice_headers
        ),
        "delete": await client.delete(f"/filters/{bob_filter_id}", headers=alice_headers),
    }

    for action, response in attempts.items():
        assert response.status_code == 404, (
            f"{action}: очікували 404, отримали {response.status_code}"
        )
        assert error_code(response) == "filter_not_found", action

    # І найголовніше: фільтр Боба лишився цілим і незміненим.
    intact = await client.get(
        f"/filters/{bob_filter_id}", headers=auth_headers(bob["access_token"])
    )
    assert intact.status_code == 200
    assert intact.json()["name"] == "Приватний фільтр Боба"
    assert intact.json()["is_active"] is True


async def test_foreign_and_missing_filters_are_indistinguishable(client: AsyncClient) -> None:
    """Відповідь на чужий фільтр має збігатися з відповіддю на неіснуючий."""
    alice = await create_user_with_tokens(client, "a2@example.com")
    bob = await create_user_with_tokens(client, "b2@example.com")
    bob_filter_id = (
        await client.post(
            "/filters", json=filter_payload(), headers=auth_headers(bob["access_token"])
        )
    ).json()["id"]
    alice_headers = auth_headers(alice["access_token"])

    foreign = await client.get(f"/filters/{bob_filter_id}", headers=alice_headers)
    missing = await client.get("/filters/424242", headers=alice_headers)

    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()


# ────────────────────────── ліміт активних ──────────────────────────


async def test_active_filter_limit(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "max_active_filters_per_user", 3)
    tokens = await create_user_with_tokens(client, "limit@example.com")
    headers = auth_headers(tokens["access_token"])

    for index in range(3):
        created = await client.post(
            "/filters", json=filter_payload(f"Фільтр {index}"), headers=headers
        )
        assert created.status_code == 201

    over_limit = await client.post("/filters", json=filter_payload("Зайвий"), headers=headers)

    assert over_limit.status_code == 409
    assert error_code(over_limit) == "active_filter_limit_reached"


async def test_inactive_filters_do_not_count_towards_limit(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "max_active_filters_per_user", 2)
    tokens = await create_user_with_tokens(client, "limit2@example.com")
    headers = auth_headers(tokens["access_token"])

    first = await client.post("/filters", json=filter_payload("Активний"), headers=headers)
    disabled = await client.post(
        "/filters", json=filter_payload("Вимкнений", is_active=False), headers=headers
    )
    assert first.status_code == disabled.status_code == 201

    # Один активний з двох дозволених — місце ще є.
    third = await client.post("/filters", json=filter_payload("Другий активний"), headers=headers)
    assert third.status_code == 201

    # А тепер увімкнути вимкнений уже нікуди.
    toggled = await client.patch(
        f"/filters/{disabled.json()['id']}/active", json={"is_active": True}, headers=headers
    )
    assert toggled.status_code == 409
    assert error_code(toggled) == "active_filter_limit_reached"


async def test_limit_is_per_user(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Фільтри сусіда не мають з'їдати чужий ліміт."""
    monkeypatch.setattr(settings, "max_active_filters_per_user", 1)
    alice = await create_user_with_tokens(client, "a3@example.com")
    bob = await create_user_with_tokens(client, "b3@example.com")

    assert (
        await client.post(
            "/filters", json=filter_payload(), headers=auth_headers(alice["access_token"])
        )
    ).status_code == 201
    assert (
        await client.post(
            "/filters", json=filter_payload(), headers=auth_headers(bob["access_token"])
        )
    ).status_code == 201


async def test_editing_active_filter_does_not_hit_limit(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ліміт вичерпаний — але редагування вже активного фільтра має працювати."""
    monkeypatch.setattr(settings, "max_active_filters_per_user", 1)
    tokens = await create_user_with_tokens(client, "edit@example.com")
    headers = auth_headers(tokens["access_token"])
    filter_id = (await client.post("/filters", json=filter_payload(), headers=headers)).json()["id"]

    updated = await client.put(
        f"/filters/{filter_id}", json=filter_payload("Перейменований"), headers=headers
    )

    assert updated.status_code == 200
    assert updated.json()["name"] == "Перейменований"


# ─────────────────── пофільтровий поріг віку оголошення ───────────────────
# `listing_max_age_days` — та сама форма, що й у порогів зниження ціни: `null`
# означає «діє дефолт сервісу», а не «нуль». Тут перевіряється лише контракт
# API; що саме поріг робить із сповіщеннями — у `tests/test_polling.py`.


async def test_listing_max_age_round_trip_through_the_api(client: AsyncClient) -> None:
    """Створити з власним порогом, прочитати, зняти — усе через `/filters`."""
    tokens = await create_user_with_tokens(client, "filter-age@example.com")
    headers = auth_headers(tokens["access_token"])

    created = await client.post(
        "/filters", json=filter_payload(listing_max_age_days=400), headers=headers
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["listing_max_age_days"] == 400

    fetched = await client.get(f"/filters/{body['id']}", headers=headers)
    assert fetched.json()["listing_max_age_days"] == 400

    # PUT: не передане поле повертається до `null`, тобто до дефолту сервісу.
    updated = await client.put(
        f"/filters/{body['id']}", json=filter_payload(name=body["name"]), headers=headers
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["listing_max_age_days"] is None


async def test_filter_created_without_max_age_reads_back_as_null(client: AsyncClient) -> None:
    """Сумісність контракту: нічого не передали — у відповіді `null`."""
    tokens = await create_user_with_tokens(client, "filter-age-default@example.com")
    headers = auth_headers(tokens["access_token"])

    response = await client.post("/filters", json=filter_payload(), headers=headers)

    assert response.status_code == 201, response.text
    assert response.json()["listing_max_age_days"] is None


@pytest.mark.parametrize("value", [0, -1, 3651])
async def test_invalid_listing_max_age_is_422(client: AsyncClient, value: int) -> None:
    """Нуль — не «вимкнути відсічку»: для цього є `null`, а для зняття — велике число.

    422 від Pydantic, а не 500 від `CHECK`-а бази: межі схеми повторюють межі
    констрейнта навмисно.
    """
    tokens = await create_user_with_tokens(client, f"filter-age-bad-{value}@example.com")
    headers = auth_headers(tokens["access_token"])

    response = await client.post(
        "/filters", json=filter_payload(listing_max_age_days=value), headers=headers
    )

    assert response.status_code == 422, response.text
