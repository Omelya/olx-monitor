"""`/auth/*` — реєстрація, логін, оновлення токена, вихід."""

from __future__ import annotations

from fastapi import APIRouter, Response, status

from app.api.deps import AccessTokenPayload, AuthServiceDep
from app.core.errors import error_responses
from app.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
)
from app.schemas.user import UserRead

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    summary="Зареєструвати користувача",
    description=(
        "Створює обліковий запис за email і паролем. Email нормалізується "
        "(обрізаються пробіли, регістр приводиться до нижнього), пароль зберігається "
        "як argon2id-хеш.\n\n"
        "Токенів **не видає** — після реєстрації треба зробити `POST /auth/login`."
    ),
    responses=error_responses(status.HTTP_409_CONFLICT, status.HTTP_422_UNPROCESSABLE_CONTENT),
)
async def register(payload: RegisterRequest, auth: AuthServiceDep) -> UserRead:
    user = await auth.register(payload.email, payload.password)
    return UserRead.model_validate(user)


@router.post(
    "/login",
    response_model=TokenPair,
    summary="Увійти й отримати пару токенів",
    description=(
        "Повертає короткоживучий `access_token` (для звичайних запитів) і довгоживучий "
        "`refresh_token` (лише для `POST /auth/refresh`).\n\n"
        "На невірний email і на невірний пароль відповідь однакова — щоб не можна було "
        "перебором з'ясувати, які email зареєстровані."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_422_UNPROCESSABLE_CONTENT),
)
async def login(payload: LoginRequest, auth: AuthServiceDep) -> TokenPair:
    user = await auth.authenticate(payload.email, payload.password)
    return auth.issue_tokens(user)


@router.post(
    "/refresh",
    response_model=TokenPair,
    summary="Оновити пару токенів",
    description=(
        "Обмінює `refresh_token` на **нову пару**. Старий refresh при цьому гаситься "
        "(ротація), тому повторний виклик з тим самим токеном дасть 401 — це навмисно: "
        "так викрадений токен не можна використовувати паралельно з власником."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_422_UNPROCESSABLE_CONTENT),
)
async def refresh(payload: RefreshRequest, auth: AuthServiceDep) -> TokenPair:
    return await auth.refresh(payload.refresh_token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Вийти",
    description=(
        "Відкликає access-токен поточного запиту і, якщо переданий, refresh-токен.\n\n"
        "Відкликані токени лежать у Redis рівно до власного `exp` — після цього запис "
        "зникає сам. Непридатний або чужий `refresh_token` у тілі помилкою не вважається: "
        "поточний access усе одно погашено."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_422_UNPROCESSABLE_CONTENT),
)
async def logout(
    payload: LogoutRequest,
    access: AccessTokenPayload,
    auth: AuthServiceDep,
) -> Response:
    await auth.logout(access, payload.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
