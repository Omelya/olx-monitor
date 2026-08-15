"""Реєстрація, логін, оновлення й відкликання токенів."""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AuthenticationError, ConflictError
from app.core.security import (
    InvalidTokenError,
    TokenPayload,
    TokenType,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.core.token_store import TokenDenylist
from app.models import User
from app.schemas.auth import TokenPair

logger = logging.getLogger(__name__)

#: Хеш неіснуючого пароля. Потрібен, щоб логін на невідомий email коштував
#: стільки ж часу, скільки на відомий: інакше різниця у відповіді (мілісекунди
#: проти сотні) сама розповідає, які email зареєстровані.
_DUMMY_HASH = hash_password("timing-attack-mitigation")


class InvalidCredentialsError(AuthenticationError):
    """Не той email або не той пароль — навмисно не уточнюємо, що саме."""

    code = "invalid_credentials"
    message = "Невірний email або пароль"


class InactiveUserError(AuthenticationError):
    """Обліковий запис деактивовано."""

    code = "inactive_user"
    message = "Обліковий запис деактивовано"


class EmailAlreadyRegisteredError(ConflictError):
    """Email уже зайнятий."""

    code = "email_already_registered"
    message = "Користувач з таким email вже існує"


class AuthService:
    """Усе, що стосується «хто ти такий»."""

    def __init__(self, session: AsyncSession, denylist: TokenDenylist) -> None:
        self._session = session
        self._denylist = denylist

    # ───────────────────────────── користувачі ─────────────────────────────

    async def register(self, email: str, password: str) -> User:
        """Створити обліковий запис.

        Email нормалізує схема (`_EmailNormalizingModel`), тут лишається
        перевірка унікальності. Її робимо двічі: запитом — щоб віддати
        зрозумілу помилку, і через `IntegrityError` — щоб дві одночасні
        реєстрації на той самий email не створили двох користувачів.
        """
        user = User(email=email, password_hash=hash_password(password))
        self._session.add(user)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            await self._session.rollback()
            raise EmailAlreadyRegisteredError from exc
        await self._session.commit()
        logger.info("Зареєстровано користувача id=%s", user.id)
        return user

    async def authenticate(self, email: str, password: str) -> User:
        """Знайти користувача за email і перевірити пароль."""
        user = await self._session.scalar(select(User).where(User.email == email))
        if user is None:
            # Однаковий обсяг роботи для «немає такого» і «пароль не той».
            verify_password(password, _DUMMY_HASH)
            raise InvalidCredentialsError
        if not verify_password(password, user.password_hash):
            raise InvalidCredentialsError
        if not user.is_active:
            raise InactiveUserError

        # Параметри argon2 з часом стають жорсткішими — переобчислюємо хеш
        # мовчки, поки пароль у нас у відкритому вигляді.
        if needs_rehash(user.password_hash):
            user.password_hash = hash_password(password)
            await self._session.commit()
        return user

    async def get_active_user(self, user_id: int) -> User:
        """Користувач за id; деактивований або видалений — 401."""
        user = await self._session.get(User, user_id)
        if user is None:
            raise InvalidCredentialsError("Користувача не існує")
        if not user.is_active:
            raise InactiveUserError
        return user

    # ─────────────────────────────── токени ────────────────────────────────

    def issue_tokens(self, user: User) -> TokenPair:
        """Видати свіжу пару access + refresh."""
        access = create_access_token(user.id)
        refresh = create_refresh_token(user.id)
        return TokenPair(
            access_token=access.token,
            refresh_token=refresh.token,
            expires_in=access.expires_in,
        )

    async def resolve_access_token(self, token: str) -> User:
        """Токен → користувач. Основа залежності `get_current_user`."""
        payload = self._decode(token, TokenType.ACCESS)
        if await self._denylist.is_revoked(payload.jti):
            raise AuthenticationError("Токен відкликано")
        return await self.get_active_user(payload.user_id)

    async def refresh(self, refresh_token: str) -> TokenPair:
        """Обміняти refresh на нову пару, погасивши старий.

        Ротація обов'язкова: без неї викрадений refresh працює тижнями. З нею
        одноразове використання краденого токена ламає сесію законного
        власника — і той принаймні помітить проблему.
        """
        payload = self._decode(refresh_token, TokenType.REFRESH)
        if await self._denylist.is_revoked(payload.jti):
            raise AuthenticationError("Токен відкликано")
        user = await self.get_active_user(payload.user_id)
        await self._denylist.revoke(payload.jti, payload.remaining_lifetime)
        return self.issue_tokens(user)

    async def logout(self, access: TokenPayload, refresh_token: str | None) -> None:
        """Погасити поточний access і (якщо переданий) refresh.

        Зіпсований refresh не робить logout невдалим: користувач хотів вийти —
        він вийде, а помилка тут лише збила б з пантелику.
        """
        await self._denylist.revoke(access.jti, access.remaining_lifetime)
        if refresh_token is None:
            return
        try:
            payload = decode_token(refresh_token, expected_type=TokenType.REFRESH)
        except InvalidTokenError:
            logger.info("Logout з непридатним refresh-токеном (user_id=%s)", access.user_id)
            return
        if payload.user_id != access.user_id:
            # Гасити чужий токен не даємо — це був би вихід за когось іншого.
            logger.warning("Logout: refresh належить іншому користувачу — проігноровано")
            return
        await self._denylist.revoke(payload.jti, payload.remaining_lifetime)

    @staticmethod
    def _decode(token: str, token_type: TokenType) -> TokenPayload:
        try:
            return decode_token(token, expected_type=token_type)
        except InvalidTokenError as exc:
            raise AuthenticationError("Токен недійсний або прострочений") from exc
