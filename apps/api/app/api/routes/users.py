"""`/me` — профіль поточного користувача і зміна пароля."""

from __future__ import annotations

from fastapi import APIRouter, Request, status

from app.api.deps import AuthServiceDep, CurrentUser, RateLimiterDep
from app.core.errors import error_responses
from app.core.rate_limit import (
    PASSWORD_CHANGE_PER_IP,
    PASSWORD_CHANGE_PER_USER,
    client_ip,
)
from app.schemas.auth import PasswordChangeRequest, TokenPair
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


@router.post(
    "/me/password",
    response_model=TokenPair,
    summary="Змінити пароль",
    description=(
        "Змінює пароль і **розлогінює всі інші сесії**: усі токени, видані до цієї "
        "миті, перестають працювати — і access, і refresh.\n\n"
        "Поточний пароль обов'язковий, попри те що запит уже автентифікований. Без "
        "нього викрадений access-токен дозволяв би забрати обліковий запис назавжди; "
        "з ним він лишається тим, чим є, — перепусткою на 15 хвилин. Невірний "
        "поточний пароль — `401` з кодом `invalid_current_password`.\n\n"
        "Вимоги до нового пароля ті самі, що при реєстрації.\n\n"
        "У відповіді — **нова пара токенів**. Інакше запит гасив би сесію, з якої "
        "його ж і зробили: клієнту довелося б відправляти людину на форму входу "
        "одразу після успішної зміни пароля.\n\n"
        "**Обмеження частоти** — за користувачем і за адресою запиту, як на "
        "`POST /auth/login`: ендпоінт перевіряє поточний пароль, тобто придатний "
        "для перебору. На вичерпаному ліміті — `429` із заголовком `Retry-After`."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
)
async def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    user: CurrentUser,
    auth: AuthServiceDep,
    limiter: RateLimiterDep,
) -> TokenPair:
    # Ліміт — до перевірки пароля, інакше він не обмежував би саме перебір.
    # Вимір користувача береться з токена (`user.id`), а не з тіла запиту, тож
    # обидва відомі до входу сюди — але залишати перевірку в маршруті все одно
    # правильніше: залежність довелося б протягувати через `CurrentUser`, а
    # порядок «спочатку ліміт, потім argon2» тут видно очима.
    await limiter.guard(
        (PASSWORD_CHANGE_PER_USER, str(user.id)),
        (PASSWORD_CHANGE_PER_IP, client_ip(request)),
    )
    # Пару видає сам сервіс: її `iat` має бути узгоджений із міткою
    # `password_changed_at` до секунди, інакше свіжа пара потрапила б під
    # власний же відсів старих токенів (див. `AuthService.change_password`).
    return await auth.change_password(user, payload.current_password, payload.new_password)
