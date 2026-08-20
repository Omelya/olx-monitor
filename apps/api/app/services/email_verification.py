"""Підтвердження пошти **акаунта** — тієї, якою людина входить.

Не плутати з `app/services/email_link.py`: там доводять доступ до адреси, на
яку **слати сповіщення**, тут — до скриньки самого облікового запису. Механіка
навмисно та сама (одноразовий код у листі, публічна сторінка з кнопкою), бо
задача та сама: єдиний спосіб дізнатися, що скринька твоя, — надіслати в неї
щось і побачити, що ти це прочитав.

**Навіщо це потрібно саме нам.** Без підтвердження зареєструватися можна на
будь-яку чужу адресу, і далі цей акаунт живе своїм життям: створює фільтри,
підключає канали, а листи «підтвердіть адресу» летять людині, яка нічого не
робила. Тому підтвердження — це ще й гейт: поки пошта не доведена, у кабінеті
не створюється **нічого нового** (`VerifiedUser` в `app/api/deps.py`).

Гарантії ті самі чотири, що й у прив'язки адреси сповіщень:

* **одноразовість** — після підтвердження код гаситься (`email_verify_token =
  NULL`), тож повторний перехід за тим самим посиланням виглядає як «немає
  такого коду»;
* **термін** — код живе стільки ж, скільки код підтвердження адреси
  (`EMAIL_CONFIRM_TOKEN_TTL_SECONDS`, за замовчуванням доба): пошту читають не
  одразу;
* **ентропія** — `secrets.token_urlsafe(24)`, 192 біти;
* **гасіння попередніх** — новий лист перезаписує код: живий код завжди один.

Плюс пауза між листами (`_VERIFICATION_MIN_INTERVAL`) — рівно як у
`ChannelService.issue_email_confirmation` і з тієї ж причини: без неї кнопка
«надіслати ще раз» перетворюється на спосіб завалити чужу скриньку листами
циклом.

**Відправка листа при реєстрації — fail-open** (`send_verification_quietly`).
Це наскрізне правило проєкту: падіння допоміжного шматка не ламає головний
сценарій. Локальний стек без `SMTP_HOST` — штатний стан, і реєстрація в ньому
має вдаватися; людина потім натисне «Надіслати ще раз» у налаштуваннях.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import ConflictError, NotFoundError
from app.mail import (
    MailError,
    MailSender,
    MailTransport,
    OutgoingEmail,
    build_account_verification_email,
    verify_url,
)
from app.models import EmailAddress, User
from app.services.channels import (
    EmailConfirmationThrottledError,
    EmailUnavailableError,
    email_api_error,
)
from app.services.email_link import confirm_invitation

logger = logging.getLogger(__name__)

#: Та сама ентропія, що й у кодів прив'язки: 24 байти → 32 символи `[A-Za-z0-9_-]`,
#: які без екранування влазять у query-параметр посилання й у `varchar(64)`.
_TOKEN_BYTES = 24

#: Як часто одному користувачу можна просити лист підтвердження. Дзеркало
#: `_CONFIRMATION_MIN_INTERVAL` у `app/services/channels.py` — і поріг, і код
#: помилки навмисно ті самі: для людини це та сама дія «надішліть ще раз».
_VERIFICATION_MIN_INTERVAL = timedelta(seconds=60)


class EmailAlreadyVerifiedError(ConflictError):
    """Пошту акаунта вже підтверджено — другого разу не треба."""

    code = "email_already_verified"
    message = "Пошту акаунта вже підтверджено"


class VerificationNotFoundError(NotFoundError):
    """Коду не існує — вигаданий або вже використаний."""

    code = "email_verification_not_found"
    message = "Посилання підтвердження недійсне або вже використане"


class VerificationExpiredError(ConflictError):
    """Код був, але його час минув."""

    code = "email_verification_expired"
    message = "Термін дії посилання минув. Замовте підтвердження ще раз."


class VerificationStatus(StrEnum):
    """Чим закінчилася спроба підтвердити пошту акаунта."""

    #: Підтвердили: `email_verified_at` проставлено, гейт створення знято.
    CONFIRMED = "confirmed"
    #: Такого коду немає: вигаданий або вже використаний.
    UNKNOWN = "unknown"
    #: Код був, але його час минув.
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Результат підтвердження — рівно те, з чого сторінка складає відповідь."""

    status: VerificationStatus
    #: Яку саме пошту підтвердили — щоб людина бачила, що натиснула не дарма.
    email: str | None = None
    #: Чи ввімкнувся заразом канал `email` на цю ж адресу (див. `_adopt_invitation`).
    channel_connected: bool = False

    @property
    def ok(self) -> bool:
        return self.status is VerificationStatus.CONFIRMED


@dataclass(frozen=True, slots=True)
class VerificationSent:
    """Надісланий лист: куди й доки живе код."""

    email: str
    expires_at: datetime


async def issue_verification(
    session: AsyncSession, user: User, transport: MailTransport | None
) -> VerificationSent:
    """Видати код і надіслати лист. Помилка відправки — помилка запиту.

    Так само, як `ChannelService.issue_email_confirmation`: невдалу відправку
    не ковтаємо, бо це відповідь на натискання кнопки — людина має побачити, що
    лист не пішов, а не чекати на нього марно.

    Протилежне рішення — у `send_verification_quietly`: там лист лише
    супроводжує реєстрацію, і його падіння не має її скасовувати.
    """
    if user.is_email_verified:
        raise EmailAlreadyVerifiedError
    if transport is None:
        raise EmailUnavailableError
    _guard_rate(user)

    token, expires_at = _issue_token(user)
    await session.commit()

    try:
        await MailSender(transport).send(_message(user.email, token))
    except MailError as exc:
        # Той самий переклад помилок SMTP, що й на підключенні пошти: клієнт
        # уже вміє обробляти `email_not_configured` і `email_send_failed`.
        raise email_api_error(exc) from exc

    # Мітку ставимо після успіху: пауза між листами має рахуватися від
    # надісланого листа, а не від спроби, інакше збій SMTP замикав би кнопку.
    user.email_verify_sent_at = datetime.now(UTC)
    await session.commit()

    logger.info("Надіслано лист підтвердження пошти акаунта (user_id=%s)", user.id)
    return VerificationSent(email=user.email, expires_at=expires_at)


async def send_verification_quietly(
    session: AsyncSession, user: User, transport: MailTransport | None
) -> None:
    """Те саме, але **жодна помилка не виходить назовні** (fail-open).

    Викликається з `POST /auth/register`. Реєстрація мусить вдатися й тоді,
    коли SMTP не налаштований або лежить: це те саме правило, що для Redis і
    OLX — падіння допоміжного шматка не ламає головний сценарій. Людина
    зареєструється, увійде й побачить у налаштуваннях кнопку «Надіслати ще
    раз»; без неї ж не було б взагалі нічого.

    Ловимо `Exception`, а не самі лише `MailError`: сюди входить і збір
    повідомлення, і мережа, і будь-яка несподіванка транспорту, а ціна помилки
    тут — рівно один незроблений лист проти невдалої реєстрації.
    """
    try:
        await issue_verification(session, user, transport)
    except Exception as exc:  # див. докстрінг: реєстрація важливіша за лист
        logger.warning(
            "Лист підтвердження пошти не надіслано (user_id=%s): %s", user.id, exc, exc_info=True
        )


async def verify_email(session: AsyncSession, *, token: str) -> VerificationResult:
    """Підтвердити пошту акаунта за одноразовим кодом.

    **Без будь-якої сесії**: лист відкривають на телефоні, у поштовому клієнті,
    і єдиний доказ, хто ти, — сам код. Саме тому він і має бути унікальним у
    таблиці (`uq_users_email_verify_token`) і довгим.
    """
    user = await _by_token(session, token)
    if user is None:
        logger.info("Підтвердження пошти акаунта: коду не існує або він уже використаний")
        return VerificationResult(status=VerificationStatus.UNKNOWN)

    if _expired(user):
        # Гасимо прострочений код одразу: він уже ні на що не придатний, а
        # рядок із живим кодом заважав би видати новий.
        user.email_verify_token = None
        user.email_verify_token_expires_at = None
        await session.commit()
        logger.info("Підтвердження пошти акаунта: код прострочений (user_id=%s)", user.id)
        return VerificationResult(status=VerificationStatus.EXPIRED)

    user.email_verified_at = datetime.now(UTC)
    user.email_verify_token = None
    user.email_verify_token_expires_at = None
    await session.flush()

    connected = await _adopt_invitation(session, user)
    await session.commit()

    logger.info("Пошту акаунта підтверджено: user_id=%s", user.id)
    return VerificationResult(
        status=VerificationStatus.CONFIRMED, email=user.email, channel_connected=connected
    )


async def _adopt_invitation(session: AsyncSession, user: User) -> bool:
    """Підібрати непідтверджене запрошення на адресу логіна — і ввімкнути канал.

    Типовий шлях сюди: людина зареєструвалася, підключила сповіщення на свою ж
    пошту (лист «підтвердіть адресу»), а потім підтвердила акаунт за другим
    листом. Просити її після цього натиснути ще й перше посилання було б
    знущанням: доступ до тієї самої скриньки вона щойно довела.

    Тільки **та сама** адреса й тільки **непідтверджене** запрошення: чуже
    запрошення так не підбирається, інакше підтвердження свого акаунта вмикало
    б розсилку на адресу, яку ніхто не доводив.
    """
    invitation = await session.scalar(
        select(EmailAddress).where(
            EmailAddress.user_id == user.id,
            EmailAddress.email == user.email,
            EmailAddress.confirmed_at.is_(None),
        )
    )
    if invitation is None:
        return False
    await confirm_invitation(session, invitation)
    logger.info("Канал `email` увімкнено разом із підтвердженням акаунта (user_id=%s)", user.id)
    return True


def _issue_token(user: User) -> tuple[str, datetime]:
    """Новий код замість попереднього: живий код у користувача завжди один."""
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    expires_at = datetime.now(UTC) + timedelta(seconds=settings.email_confirm_token_ttl_seconds)
    user.email_verify_token = token
    user.email_verify_token_expires_at = expires_at
    return token, expires_at


def _message(address: str, token: str) -> OutgoingEmail:
    return build_account_verification_email(
        address,
        verify_url=verify_url(token),
        ttl_hours=max(settings.email_confirm_token_ttl_seconds // 3600, 1),
    )


def _guard_rate(user: User) -> None:
    """Не давати слати листи частіше, ніж раз на хвилину."""
    sent_at = user.email_verify_sent_at
    if sent_at is None:
        return
    if sent_at.tzinfo is None:  # pragma: no cover — колонка timestamptz
        sent_at = sent_at.replace(tzinfo=UTC)
    if datetime.now(UTC) - sent_at < _VERIFICATION_MIN_INTERVAL:
        raise EmailConfirmationThrottledError


async def _by_token(session: AsyncSession, token: str) -> User | None:
    """Користувач за кодом. Порожній код нічого не знаходить — і не має."""
    cleaned = token.strip()
    if not cleaned:
        return None
    user: User | None = await session.scalar(select(User).where(User.email_verify_token == cleaned))
    return user


def _expired(user: User) -> bool:
    """Код без строку життя вважаємо простроченим.

    Такого не створює жоден наш код — але якщо рядок з'явиться в обхід
    застосунку, безпечніша відмова тут коштує одного зайвого листа, а
    протилежна помилка дає вічний код підтвердження.
    """
    expires_at = user.email_verify_token_expires_at
    if expires_at is None:
        return True
    if expires_at.tzinfo is None:  # pragma: no cover — колонка timestamptz
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at <= datetime.now(UTC)
