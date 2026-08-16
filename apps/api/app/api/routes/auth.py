"""`/auth/*` — реєстрація, логін, оновлення токена, вихід."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from app.api.deps import AccessTokenPayload, AuthServiceDep, RateLimiterDep
from app.core.errors import error_responses
from app.core.rate_limit import (
    LOGIN_PER_ACCOUNT,
    LOGIN_PER_IP,
    REGISTER_PER_ACCOUNT,
    REGISTER_PER_IP,
    client_ip,
)
from app.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
)
from app.schemas.user import UserRead

router = APIRouter(prefix="/auth", tags=["auth"])

_RATE_LIMIT_NOTE = (
    "\n\n**Обмеження частоти.** Спроби рахуються у двох вимірах одразу — за "
    "адресою запиту й за надісланим email — і на вичерпаному будь-якому з них "
    "приходить `429` із заголовком `Retry-After`. Повідомлення однакове в усіх "
    "випадках: інакше воно розповідало б, чи існує такий обліковий запис. "
    "Якщо Redis недоступний, обмеження мовчки пропускається (fail-open) — "
    "падіння кеша не має вимикати вхід усім."
)

#: Обмеження частоти живе прямо в маршрутах, а не в залежностях, рівно з
#: однієї причини: другий вимір — це email із тіла запиту. Залежність, яка
#: оголосила б те саме тіло вдруге, змусила б FastAPI загорнути його в
#: `{"payload": …}` і зламала б контракт API.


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
        + _RATE_LIMIT_NOTE
    ),
    responses=error_responses(
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def register(
    payload: RegisterRequest,
    request: Request,
    auth: AuthServiceDep,
    limiter: RateLimiterDep,
) -> UserRead:
    await limiter.guard(
        (REGISTER_PER_IP, client_ip(request)),
        (REGISTER_PER_ACCOUNT, payload.email),
    )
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
        "перебором з'ясувати, які email зареєстровані." + _RATE_LIMIT_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def login(
    payload: LoginRequest,
    request: Request,
    auth: AuthServiceDep,
    limiter: RateLimiterDep,
) -> TokenPair:
    account = (LOGIN_PER_ACCOUNT, payload.email)
    await limiter.guard((LOGIN_PER_IP, client_ip(request)), account)
    user = await auth.authenticate(payload.email, payload.password)
    # Хто ввійшов, той не перебирає: серію невдалих спроб по цьому обліковому
    # запису забуваємо. Лічильник IP лишається — див. `RateLimiter.reset`.
    await limiter.reset(account)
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
