"""Спільні залежності HTTP-шару.

Тут же живе `get_current_user` — єдина точка, де токен перетворюється на
користувача. Будь-який захищений маршрут просто просить `CurrentUser`, і на
невалідному, простроченому чи відкликаному токені отримує 401 ще до входу в
тіло функції.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AuthenticationError
from app.core.rate_limit import (
    TELEGRAM_LINK_PER_IP,
    TELEGRAM_LINK_PER_USER,
    RateLimiter,
    client_ip,
    get_rate_limiter,
)
from app.core.redis import get_redis
from app.core.security import InvalidTokenError, TokenPayload, TokenType, decode_token
from app.core.token_store import TokenDenylist, get_token_denylist
from app.models import User
from app.services import (
    AuthService,
    ChannelService,
    DictionaryService,
    FilterService,
    NotificationService,
)
from app.services.channels import TelegramUnavailableError
from app.telegram import TelegramNotConfiguredError, TelegramTransport, open_transport

#: `auto_error=False` — щоб на відсутній заголовок відповідав наш конверт
#: помилки, а не голий `{"detail": "Not authenticated"}` від Starlette.
bearer_scheme = HTTPBearer(
    scheme_name="bearer",
    description="JWT з `POST /auth/login` у заголовку `Authorization: Bearer <access_token>`",
    auto_error=False,
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
DenylistDep = Annotated[TokenDenylist, Depends(get_token_denylist)]
RedisDep = Annotated[Redis, Depends(get_redis)]
RateLimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]
CredentialsDep = Annotated[HTTPAuthorizationCredentials | None, Security(bearer_scheme)]


def get_auth_service(session: SessionDep, denylist: DenylistDep) -> AuthService:
    return AuthService(session, denylist)


def get_filter_service(session: SessionDep) -> FilterService:
    return FilterService(session)


def get_channel_service(session: SessionDep) -> ChannelService:
    return ChannelService(session)


def get_notification_service(session: SessionDep) -> NotificationService:
    return NotificationService(session)


def get_dictionary_service(redis: RedisDep) -> DictionaryService:
    """Довідники OLX. БД тут не потрібна: усе живе в кеші, OLX і снімку."""
    return DictionaryService(redis)


async def get_telegram_transport() -> AsyncIterator[TelegramTransport]:
    """Клієнт Telegram на один запит; сесія закривається після відповіді.

    Без токена — 503 з машиночитним кодом, а не 500: «бот не налаштований» це
    стан розгортання, який фронтенд має вміти показати словами.
    """
    try:
        async with open_transport() as transport:
            yield transport
    except TelegramNotConfiguredError as exc:
        raise TelegramUnavailableError(str(exc)) from exc


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
FilterServiceDep = Annotated[FilterService, Depends(get_filter_service)]
ChannelServiceDep = Annotated[ChannelService, Depends(get_channel_service)]
NotificationServiceDep = Annotated[NotificationService, Depends(get_notification_service)]
DictionaryServiceDep = Annotated[DictionaryService, Depends(get_dictionary_service)]
TelegramDep = Annotated[TelegramTransport, Depends(get_telegram_transport)]


def _extract_token(credentials: HTTPAuthorizationCredentials | None) -> str:
    if credentials is None or not credentials.credentials:
        raise AuthenticationError("Потрібен заголовок Authorization: Bearer <token>")
    return credentials.credentials


async def get_current_user(credentials: CredentialsDep, auth: AuthServiceDep) -> User:
    """Користувач із access-токена. 401 на будь-якій проблемі з токеном."""
    return await auth.resolve_access_token(_extract_token(credentials))


def get_access_token_payload(credentials: CredentialsDep) -> TokenPayload:
    """Розібраний access-токен поточного запиту — потрібен logout-у, щоб його погасити."""
    try:
        return decode_token(_extract_token(credentials), expected_type=TokenType.ACCESS)
    except InvalidTokenError as exc:
        raise AuthenticationError("Токен недійсний або прострочений") from exc


CurrentUser = Annotated[User, Depends(get_current_user)]
AccessTokenPayload = Annotated[TokenPayload, Depends(get_access_token_payload)]


async def limit_telegram_link(request: Request, user: CurrentUser, limiter: RateLimiterDep) -> None:
    """Обмеження на видачу кодів прив'язки — залежність, а не код у маршруті.

    Тут, на відміну від `/auth/*`, обидва виміри відомі ще до тіла запиту
    (користувач із токена й адреса з'єднання), тож перевірка лягає в залежність
    і не засмічує сам маршрут. `CurrentUser` вирішується один раз: FastAPI
    кешує залежності в межах запиту.
    """
    await limiter.guard(
        (TELEGRAM_LINK_PER_USER, str(user.id)),
        (TELEGRAM_LINK_PER_IP, client_ip(request)),
    )
