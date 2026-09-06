"""Криптографія автентифікації: хешування паролів і JWT.

Модуль навмисно нічого не знає ні про БД, ні про HTTP — лише чисті функції
над рядками. Це дозволяє тестувати його без застосунку і не тягнути FastAPI
у Celery-воркер.

**Паролі** — argon2id через `argon2-cffi`, напряму, без passlib: passlib не
розвивається з 2020 року, а `PasswordHasher` дає PHC-рядок
(`$argon2id$v=19$m=...,t=...,p=...$salt$hash`) — саме те, що очікує колонка
`users.password_hash` (див. `docs/schema.md`).

**Токени** — JWT (HS256) через PyJWT. Пара «короткий access + довгий refresh»:

* `access` живе хвилини й ходить у кожному запиті;
* `refresh` живе тижні, лежить у клієнта й використовується лише на `/auth/refresh`;
* у кожного токена є `jti` — саме він дозволяє відкликати токен при logout
  (див. `app/core/token_store.py`), інакше JWT відкликати неможливо в принципі.

Третій тип, `mfa`, парою не є: це челендж другого кроку входу, який доводить
лише «пароль зійшовся» і живе хвилини (`create_mfa_challenge_token`). Access-
токеном він не працює ніде — за це відповідає клейм `type`, див. `TokenType`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Final

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import settings


class TokenType(StrEnum):
    """Значення клейма `type`.

    Без нього refresh-токен можна було б підставити замість access: підпис у
    них однаковий, і сервер прийняв би довгоживучий токен як перепустку.

    Те саме міркування, доведене до третього значення. `MFA` — це токен, який
    доводить рівно одне: «пароль до цього акаунта зійшовся», і більше нічого.
    Якби він не відрізнявся від access клеймом `type`, перший крок входу
    видавав би повноцінну перепустку тому, хто знає лише пароль, — тобто
    двофакторність існувала б лише на екрані. `decode_token` звіряє тип
    завжди, тож підставити челендж замість access неможливо ніде: `CurrentUser`
    просить `ACCESS`, і чужий тип падає ще до звернення до БД.
    """

    ACCESS = "access"
    REFRESH = "refresh"
    #: Короткоживучий челендж другого кроку входу (`POST /auth/login/mfa`).
    #: Не працює як access **ніде** — див. абзац вище.
    MFA = "mfa"


#: Параметри за замовчуванням у argon2-cffi відповідають рекомендаціям OWASP
#: (19 МіБ пам'яті, 2 ітерації) — не перевизначаємо без потреби.
_password_hasher: Final = PasswordHasher()


def hash_password(password: str) -> str:
    """Порахувати argon2id-хеш пароля (PHC-рядок із сіллю всередині)."""
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Перевірити пароль. Не кидає винятків — лише True/False."""
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """Чи хеш зроблений застарілими параметрами (їх колись підкрутять угору)."""
    try:
        return _password_hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


class InvalidTokenError(Exception):
    """Токен не розібрався: зіпсований підпис, не той тип, вийшов строк."""


@dataclass(frozen=True, slots=True)
class TokenPayload:
    """Розібраний і вже перевірений вміст токена."""

    user_id: int
    jti: str
    token_type: TokenType
    issued_at: datetime
    expires_at: datetime

    @property
    def remaining_lifetime(self) -> timedelta:
        """Скільки токену лишилося жити (не менше нуля)."""
        return max(self.expires_at - datetime.now(UTC), timedelta(0))


@dataclass(frozen=True, slots=True)
class IssuedToken:
    """Щойно випущений токен разом із метаданими, потрібними викликачу."""

    token: str
    jti: str
    expires_at: datetime

    @property
    def expires_in(self) -> int:
        """Строк життя в секундах — у такому вигляді його чекає OAuth-клієнт."""
        return max(int((self.expires_at - datetime.now(UTC)).total_seconds()), 0)


def _create_token(user_id: int, token_type: TokenType, ttl: timedelta) -> IssuedToken:
    now = datetime.now(UTC)
    expires_at = now + ttl
    jti = uuid.uuid4().hex
    claims: dict[str, Any] = {
        "sub": str(user_id),  # RFC 7519: sub — рядок, навіть якщо це число
        "jti": jti,
        "type": token_type.value,
        "iat": now,
        "exp": expires_at,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }
    token = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return IssuedToken(token=token, jti=jti, expires_at=expires_at)


def create_access_token(user_id: int, *, ttl: timedelta | None = None) -> IssuedToken:
    """Короткоживучий токен для звичайних запитів."""
    return _create_token(
        user_id,
        TokenType.ACCESS,
        ttl if ttl is not None else timedelta(seconds=settings.access_token_ttl_seconds),
    )


def create_refresh_token(user_id: int, *, ttl: timedelta | None = None) -> IssuedToken:
    """Довгоживучий токен — тільки для обміну на нову пару."""
    return _create_token(
        user_id,
        TokenType.REFRESH,
        ttl if ttl is not None else timedelta(seconds=settings.refresh_token_ttl_seconds),
    )


def create_mfa_challenge_token(user_id: int, *, ttl: timedelta | None = None) -> IssuedToken:
    """Челендж другого кроку входу: доводить лише те, що пароль зійшовся.

    Живе хвилини (`MFA_CHALLENGE_TTL_SECONDS`) і приймається рівно на
    `POST /auth/login/mfa`. Власного `jti` в denylist він не отримує: строк
    життя коротший за вікно, у якому це мало б сенс, а другий крок однаково
    вимагає коду, який одноразовий сам по собі (див. `app/services/mfa.py`).
    """
    return _create_token(
        user_id,
        TokenType.MFA,
        ttl if ttl is not None else timedelta(seconds=settings.mfa_challenge_ttl_seconds),
    )


def decode_token(token: str, *, expected_type: TokenType) -> TokenPayload:
    """Перевірити підпис, строк, issuer/audience і тип токена.

    Кидає `InvalidTokenError` на будь-якій проблемі — рівно з тієї ж причини,
    з якої логін не каже «такого email немає»: деталізація підказує атакуючому,
    що саме підбирати.
    """
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={"require": ["exp", "iat", "sub", "jti"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidTokenError(str(exc)) from exc

    if claims.get("type") != expected_type.value:
        raise InvalidTokenError(f"очікувався токен типу {expected_type.value}")

    try:
        user_id = int(claims["sub"])
    except (TypeError, ValueError) as exc:
        raise InvalidTokenError("некоректний sub") from exc

    return TokenPayload(
        user_id=user_id,
        jti=str(claims["jti"]),
        token_type=expected_type,
        issued_at=datetime.fromtimestamp(claims["iat"], tz=UTC),
        expires_at=datetime.fromtimestamp(claims["exp"], tz=UTC),
    )
