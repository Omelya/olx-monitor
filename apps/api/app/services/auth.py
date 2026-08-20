"""Реєстрація, логін, оновлення й відкликання токенів."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from fastapi import status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import APIError, AuthenticationError, ConflictError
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


class EmailNotVerifiedError(APIError):
    """Пошту акаунта ще не підтверджено — створювати нічого не можна.

    ⚠️ **403, а не 404 — і це не суперечить наскрізному правилу проєкту.** Те
    правило («чужий об'єкт → 404») існує, щоб не викривати існування чужих
    об'єктів: 403 на чужий фільтр підтвердив би, що такий id є. Тут же йдеться
    про стан **власного** акаунта, який ні від кого не секрет: людина сама
    бачить його в налаштуваннях і сама ж може це виправити. Ховати його за 404
    означало б відповідати «такого маршруту немає» на маршрут, який є, — і
    залишити людину без єдиної підказки, що робити далі.

    Так само не 401: токен цілком дійсний, і переввійти не допоможе.

    Гейт стоїть **тільки на створенні** (`POST /filters`, `POST /channels/*`).
    Читання, редагування, вимикання й видалення лишаються доступними: людина
    має могти прибрати за собою й без підтвердження.
    """

    status_code = status.HTTP_403_FORBIDDEN
    code = "email_not_verified"
    message = "Підтвердіть пошту акаунта — без цього створювати нове не можна"


class EmailAlreadyRegisteredError(ConflictError):
    """Email уже зайнятий."""

    code = "email_already_registered"
    message = "Користувач з таким email вже існує"


class InvalidCurrentPasswordError(AuthenticationError):
    """Старий пароль при зміні не збігся.

    Окремий код, а не `invalid_credentials`: тут ми точно знаємо, хто перед
    нами (запит уже автентифікований токеном), тож приховувати нема чого — і
    фронтенд має підсвітити саме поле «поточний пароль», а не форму цілком.
    """

    code = "invalid_current_password"
    message = "Поточний пароль невірний"


async def _sleep_until_next_second(moment: datetime) -> None:
    """Дочекатися початку секунди, наступної після `moment`.

    Потрібно рівно там, де токен мусить мати `iat` строго пізніший за мітку
    зміни пароля, — див. `AuthService.change_password`.
    """
    elapsed = (datetime.now(UTC) - moment).total_seconds()
    remaining = 1.0 - (moment.microsecond / 1_000_000) - elapsed
    if remaining > 0:
        await asyncio.sleep(remaining)


def _reject_stale(payload: TokenPayload, user: User) -> None:
    """401, якщо токен виданий раніше за останню зміну пароля.

    Це і є «зміна пароля розлогінює інші пристрої» — і працює вона незалежно
    від Redis. Denylist за `jti` (`app/core/token_store.py`) для цього не
    годиться: він fail-open, тобто при недоступному Redis мовчки пропускає
    перевірку. Logout це переживе, а зміна пароля — ні: її роблять саме тоді,
    коли підозрюють, що токени в чужих руках.

    Гине кожен токен, чия секунда почалася **до** зміни. JWT зберігає час
    цілими секундами (RFC 7519), тож `iat` завжди обрізаний: токен, виданий о
    12:00:00.900, приходить назад як 12:00:00. Мітка ж лежить із повною
    точністю, тому порівняння `iat < changed_at` відсіює всю секунду зміни
    цілком — включно з токенами, виданими за мить до неї. Це навмисно: у межах
    однієї секунди відрізнити токен зловмисника від свіжого неможливо, а
    помилятися тут треба в бік безпеки.

    Пара, яку `change_password` видає власнику, під відсів не потрапляє: вона
    датується вже наступною секундою (див. там же).

    Додаткових запитів не коштує: `user` уже прочитаний із БД
    (`get_active_user`), бо перевірка `is_active` і так робиться на кожен запит.
    """
    changed_at = user.password_changed_at
    if changed_at is None:
        # Пароль не міняли з реєстрації — відсіювати нема чого.
        return
    if payload.issued_at < changed_at:
        raise AuthenticationError("Пароль змінено — увійдіть знову")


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

    async def change_password(
        self, user: User, current_password: str, new_password: str
    ) -> TokenPair:
        """Змінити пароль, погасити всі раніше видані токени й видати нову пару.

        Старий пароль перевіряється навіть попри те, що запит уже
        автентифікований: без цього викрадений access-токен означав би
        остаточну втрату акаунта, а не 15 хвилин доступу.

        Пару видає сама ця функція, а не викликач, і це не примха. Мітка
        `password_changed_at` і `iat` нової пари мають бути узгоджені з
        точністю до секунди (див. нижче й `_reject_stale`) — рознесені по
        різних місцях, вони розійшлися б при першій же правці, і симптомом
        стала б мертва сесія одразу після успішної зміни пароля.
        """
        if not verify_password(current_password, user.password_hash):
            raise InvalidCurrentPasswordError

        changed_at = datetime.now(UTC)
        user.password_hash = hash_password(new_password)
        user.password_changed_at = changed_at
        await self._session.commit()
        logger.info("Користувач id=%s змінив пароль", user.id)

        # Чекаємо кінця поточної секунди — і аж тоді видаємо пару.
        #
        # Причина в точності `iat`: JWT зберігає час цілими секундами
        # (RFC 7519). Відсів (`_reject_stale`) гасить усе з `iat < changed_at`,
        # тобто кожен токен, чия секунда почалася до зміни. Пара, видана в ту
        # саму секунду, має рівно такий самий `iat`, як щойно погашені токени, —
        # відрізнити її від них неможливо, і вона загинула б разом з ними.
        #
        # Датувати її наперед не можна: токен з `iat` у майбутньому не приймає
        # вже сам PyJWT. Лишається дочекатися наступної секунди — тоді `iat`
        # чесний і строго більший за мітку.
        #
        # Ціна — менш ніж секунда очікування на запиті, який людина робить раз
        # на кілька місяців. Alternativa (зберігати `jti` свіжої пари як виняток
        # із відсіву) коштувала б колонки в БД і гілки в перевірці кожного
        # запиту — заради тієї ж однієї секунди.
        await _sleep_until_next_second(changed_at)
        return self.issue_tokens(user)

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
        user = await self.get_active_user(payload.user_id)
        _reject_stale(payload, user)
        return user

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
        _reject_stale(payload, user)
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
