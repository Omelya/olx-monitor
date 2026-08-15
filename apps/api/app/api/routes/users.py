"""`/me` — профіль поточного користувача."""

from __future__ import annotations

from fastapi import APIRouter, status

from app.api.deps import CurrentUser
from app.core.errors import error_responses
from app.schemas.user import UserRead

router = APIRouter(tags=["users"])


@router.get(
    "/me",
    response_model=UserRead,
    summary="Профіль поточного користувача",
    description=(
        "Повертає власника access-токена з заголовка `Authorization`.\n\n"
        "Найдешевший спосіб для фронтенду перевірити, чи токен ще живий."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED),
)
async def read_me(user: CurrentUser) -> UserRead:
    return UserRead.model_validate(user)
