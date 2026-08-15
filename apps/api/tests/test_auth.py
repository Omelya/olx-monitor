"""Реєстрація, логін і життєвий цикл токенів."""

from __future__ import annotations

from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token, create_refresh_token
from app.models import User
from tests.conftest import (
    DEFAULT_PASSWORD,
    auth_headers,
    create_user_with_tokens,
    error_code,
    login_user,
    register_user,
)

# ───────────────────────────── реєстрація ─────────────────────────────


async def test_register_creates_user(client: AsyncClient) -> None:
    body = await register_user(client, "new@example.com")

    assert body["email"] == "new@example.com"
    assert body["is_active"] is True
    assert isinstance(body["id"], int)
    # Хеш пароля не має витікати назовні за жодних обставин.
    assert "password" not in body
    assert "password_hash" not in body


async def test_register_stores_argon2_hash(client: AsyncClient, db_session: AsyncSession) -> None:
    await register_user(client, "hash@example.com")

    user = await db_session.scalar(select(User).where(User.email == "hash@example.com"))
    assert user is not None
    assert user.password_hash.startswith("$argon2id$")
    assert DEFAULT_PASSWORD not in user.password_hash


async def test_register_rejects_duplicate_email(client: AsyncClient) -> None:
    await register_user(client, "dup@example.com")

    response = await client.post(
        "/auth/register", json={"email": "dup@example.com", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 409
    assert error_code(response) == "email_already_registered"


async def test_register_normalizes_email(client: AsyncClient) -> None:
    body = await register_user(client, "  MiXeD@Example.COM  ")
    assert body["email"] == "mixed@example.com"

    # Логін тим самим ящиком в іншому регістрі має спрацювати.
    tokens = await login_user(client, "MIXED@EXAMPLE.COM")
    assert tokens["access_token"]


@pytest.mark.parametrize(
    ("password", "reason"),
    [("short", "коротший за мінімум"), ("", "порожній"), ("x" * 129, "довший за максимум")],
)
async def test_register_rejects_bad_password(
    client: AsyncClient, password: str, reason: str
) -> None:
    response = await client.post(
        "/auth/register", json={"email": "weak@example.com", "password": password}
    )

    assert response.status_code == 422, reason
    assert error_code(response) == "validation_error"
    details = response.json()["error"]["details"]
    assert any(detail["field"] == "password" for detail in details)


async def test_register_rejects_invalid_email(client: AsyncClient) -> None:
    response = await client.post(
        "/auth/register", json={"email": "not-an-email", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"


# ─────────────────────────────── логін ────────────────────────────────


async def test_login_returns_token_pair(client: AsyncClient) -> None:
    await register_user(client, "login@example.com")

    tokens = await login_user(client, "login@example.com")

    assert tokens["token_type"] == "bearer"
    assert tokens["access_token"] != tokens["refresh_token"]
    assert int(tokens["expires_in"]) > 0


async def test_login_with_wrong_password_is_401(client: AsyncClient) -> None:
    await register_user(client, "wrong@example.com")

    response = await client.post(
        "/auth/login", json={"email": "wrong@example.com", "password": "not-my-password"}
    )

    assert response.status_code == 401
    assert error_code(response) == "invalid_credentials"


async def test_login_with_unknown_email_is_indistinguishable(client: AsyncClient) -> None:
    """Невідомий email і невірний пароль мають відповідати однаково.

    Інакше форму логіну можна використати як перелік зареєстрованих ящиків.
    """
    await register_user(client, "known@example.com")

    unknown = await client.post(
        "/auth/login", json={"email": "nobody@example.com", "password": DEFAULT_PASSWORD}
    )
    bad_password = await client.post(
        "/auth/login", json={"email": "known@example.com", "password": "nope-nope-nope"}
    )

    assert unknown.status_code == bad_password.status_code == 401
    assert unknown.json() == bad_password.json()


async def test_deactivated_user_cannot_login(client: AsyncClient, db_session: AsyncSession) -> None:
    await register_user(client, "gone@example.com")
    user = await db_session.scalar(select(User).where(User.email == "gone@example.com"))
    assert user is not None
    user.is_active = False
    await db_session.commit()

    response = await client.post(
        "/auth/login", json={"email": "gone@example.com", "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 401
    assert error_code(response) == "inactive_user"


# ──────────────────────────── GET /me і 401 ────────────────────────────


async def test_me_returns_current_user(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "me@example.com")

    response = await client.get("/me", headers=auth_headers(tokens["access_token"]))

    assert response.status_code == 200
    assert response.json()["email"] == "me@example.com"


async def test_me_without_token_is_401(client: AsyncClient) -> None:
    response = await client.get("/me")

    assert response.status_code == 401
    assert error_code(response) == "unauthorized"
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "header",
    [
        {"Authorization": "Bearer not-a-jwt"},
        {"Authorization": "Bearer "},
        {"Authorization": "Basic dXNlcjpwYXNz"},
    ],
    ids=["сміття замість токена", "порожній токен", "не Bearer"],
)
async def test_me_with_malformed_token_is_401(client: AsyncClient, header: dict[str, str]) -> None:
    response = await client.get("/me", headers=header)

    assert response.status_code == 401


async def test_me_with_expired_token_is_401(client: AsyncClient) -> None:
    """Прострочений, але коректно підписаний нами токен."""
    await register_user(client, "expired@example.com")
    expired = create_access_token(1, ttl=timedelta(seconds=-60))

    response = await client.get("/me", headers=auth_headers(expired.token))

    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


async def test_refresh_token_is_not_accepted_as_access(client: AsyncClient) -> None:
    """Підпис у токенів однаковий — розрізняє їх лише клейм `type`."""
    tokens = await create_user_with_tokens(client, "swap@example.com")

    response = await client.get("/me", headers=auth_headers(tokens["refresh_token"]))

    assert response.status_code == 401


async def test_token_of_deleted_user_is_401(client: AsyncClient) -> None:
    """Токен на неіснуючого користувача підписаний правильно, але марний."""
    ghost = create_access_token(10_000_000)

    response = await client.get("/me", headers=auth_headers(ghost.token))

    assert response.status_code == 401


# ─────────────────────────────── refresh ───────────────────────────────


async def test_refresh_issues_new_pair(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "refresh@example.com")

    response = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})

    assert response.status_code == 200
    fresh = response.json()
    assert fresh["access_token"] != tokens["access_token"]
    assert fresh["refresh_token"] != tokens["refresh_token"]

    me = await client.get("/me", headers=auth_headers(fresh["access_token"]))
    assert me.status_code == 200


async def test_refresh_rotates_and_kills_old_token(client: AsyncClient) -> None:
    """Повторне використання того самого refresh має провалитися."""
    tokens = await create_user_with_tokens(client, "rotate@example.com")

    first = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert first.status_code == 200

    second = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})

    assert second.status_code == 401
    assert error_code(second) == "unauthorized"


async def test_refresh_rejects_access_token(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "wrongtype@example.com")

    response = await client.post("/auth/refresh", json={"refresh_token": tokens["access_token"]})

    assert response.status_code == 401


async def test_refresh_rejects_expired_token(client: AsyncClient) -> None:
    await register_user(client, "oldrefresh@example.com")
    expired = create_refresh_token(1, ttl=timedelta(seconds=-60))

    response = await client.post("/auth/refresh", json={"refresh_token": expired.token})

    assert response.status_code == 401


# ─────────────────────────────── logout ────────────────────────────────


async def test_logout_revokes_both_tokens(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "logout@example.com")
    headers = auth_headers(tokens["access_token"])

    response = await client.post(
        "/auth/logout", json={"refresh_token": tokens["refresh_token"]}, headers=headers
    )
    assert response.status_code == 204

    me = await client.get("/me", headers=headers)
    assert me.status_code == 401

    refreshed = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 401


async def test_logout_without_refresh_keeps_it_alive(client: AsyncClient) -> None:
    """Не передав refresh — гаситься лише поточний access. Це задокументована поведінка."""
    tokens = await create_user_with_tokens(client, "partial@example.com")

    response = await client.post(
        "/auth/logout", json={}, headers=auth_headers(tokens["access_token"])
    )
    assert response.status_code == 204

    assert (
        await client.get("/me", headers=auth_headers(tokens["access_token"]))
    ).status_code == 401
    refreshed = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200


async def test_logout_does_not_touch_other_sessions(client: AsyncClient) -> None:
    """Вихід на одному пристрої не має розлогінювати інший."""
    first = await create_user_with_tokens(client, "twodevices@example.com")
    second = await login_user(client, "twodevices@example.com")

    await client.post(
        "/auth/logout",
        json={"refresh_token": first["refresh_token"]},
        headers=auth_headers(first["access_token"]),
    )

    still_valid = await client.get("/me", headers=auth_headers(second["access_token"]))
    assert still_valid.status_code == 200


async def test_logout_requires_authentication(client: AsyncClient) -> None:
    response = await client.post("/auth/logout", json={})

    assert response.status_code == 401
