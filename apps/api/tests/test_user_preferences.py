"""`PATCH /me/preferences` — вигляд списку оголошень, збережений у профілі.

Головне, що тут перевіряється, — саме та обіцянка, заради якої налаштування
поїхало в БД замість `localStorage`: обраний вигляд переживає новий вхід, тобто
видно його і в іншому браузері.
"""

from __future__ import annotations

from httpx import AsyncClient

from app.models.user import DEFAULT_LIST_VIEW, LIST_VIEWS
from app.schemas.user import ListView
from tests.conftest import auth_headers, create_user_with_tokens, login_user


def test_list_views_match_model() -> None:
    """`Literal` у схемі — копія `LIST_VIEWS`, і копія має лишатися копією.

    Розгорнути кортеж усередину `Literal` не можна, тож дублювання неминуче.
    Тест ловить момент, коли до моделі додали третій вигляд, а до схеми — ні:
    без нього нове значення просто не проходило б валідацію, і виглядало б це
    як «бекенд не знає власного вигляду».
    """
    assert set(ListView.__args__) == set(LIST_VIEWS)  # type: ignore[attr-defined]
    assert DEFAULT_LIST_VIEW in LIST_VIEWS


async def test_default_list_view_is_rows(client: AsyncClient) -> None:
    """Хто нічого не обирав — бачить те саме, що бачив до появи вибору."""
    tokens = await create_user_with_tokens(client, "prefs-default@example.com")

    response = await client.get("/me", headers=auth_headers(tokens["access_token"]))

    assert response.status_code == 200, response.text
    assert response.json()["list_view"] == DEFAULT_LIST_VIEW


async def test_patch_sets_grid_and_survives_relogin(client: AsyncClient) -> None:
    """Обрав плитку — бачить плитку, і після нового входу теж.

    Другий вхід тут не церемонія: він видає інші токени, тобто відповідає
    «відкрив на іншому пристрої». Якби вибір лежав у клієнті, саме на цьому
    кроці він і губився б.
    """
    email = "prefs-grid@example.com"
    tokens = await create_user_with_tokens(client, email)

    patched = await client.patch(
        "/me/preferences",
        json={"list_view": "grid"},
        headers=auth_headers(tokens["access_token"]),
    )
    assert patched.status_code == 200, patched.text
    # Відповідь — увесь профіль, щоб клієнту не треба було ще раз ходити в `/me`.
    assert patched.json()["list_view"] == "grid"
    assert patched.json()["email"] == email

    fresh = await login_user(client, email)
    response = await client.get("/me", headers=auth_headers(fresh["access_token"]))
    assert response.json()["list_view"] == "grid"


async def test_empty_patch_keeps_current_view(client: AsyncClient) -> None:
    """`{}` — коректний запит, який нічого не міняє.

    Саме через це в ендпоінті стоїть `exclude_unset`: без нього порожній `PATCH`
    затирав би вибір дефолтом схеми, тобто повертав би плитку в рядки.
    """
    tokens = await create_user_with_tokens(client, "prefs-empty@example.com")
    headers = auth_headers(tokens["access_token"])
    await client.patch("/me/preferences", json={"list_view": "grid"}, headers=headers)

    response = await client.patch("/me/preferences", json={}, headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["list_view"] == "grid"


async def test_unknown_view_is_rejected(client: AsyncClient) -> None:
    """Словник стереже застосунок — у колонку `String(16)` влізло б будь-що."""
    tokens = await create_user_with_tokens(client, "prefs-bogus@example.com")
    headers = auth_headers(tokens["access_token"])

    response = await client.patch(
        "/me/preferences", json={"list_view": "carousel"}, headers=headers
    )

    assert response.status_code == 422, response.text
    # Вибір лишився тим, що був: невдалий запит нічого не записав.
    current = await client.get("/me", headers=headers)
    assert current.json()["list_view"] == DEFAULT_LIST_VIEW


async def test_requires_authentication(client: AsyncClient) -> None:
    """Налаштування чиєсь конкретне — без токена міняти нічого."""
    response = await client.patch("/me/preferences", json={"list_view": "grid"})

    assert response.status_code == 401, response.text
