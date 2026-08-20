"""Завершення прив'язки пошти — те, що відбувається за посиланням із листа.

Модуль окремий від `app/services/channels.py` з тієї самої причини, що й
`app/services/telegram_link.py`: там кожен запит приходить з access-токеном і
`user_id`, а тут єдиний доказ, хто ти, — одноразовий код у листі. Людина
відкриває його на телефоні, у поштовому клієнті, де сесії немає, тому й вихід
тут не виняток, а значення: сторінка має відповісти зрозумілим текстом на
кожен із варіантів.

**Навіщо взагалі підтвердження.** Без нього користувач вписує будь-яку чужу
адресу й починає слати туди оголошення від нашого імені — тобто сервіс стає
готовим інструментом розсилання спаму, а домен банять.

**Адреса реєстрації — єдиний виняток, і лише підтверджена.** Відколи пошту
акаунта підтверджують окремо (`app/services/email_verification.py`), доказ
доступу до неї в нас є — той самий одноразовий код у листі, з тими самими
гарантіями. Тому підтверджений користувач, який подає у формі сповіщень свою ж
адресу логіна, отримує канал **одразу, без другого листа**
(`ChannelService.issue_email_confirmation`), а в момент підтвердження акаунта
ми підбираємо непідтверджене запрошення на ту саму адресу, якщо воно висить
(`confirm_invitation` нижче). Для будь-якої **іншої** адреси не змінилося
нічого: лист і перехід за посиланням обов'язкові.

Гарантії — ті самі, що в прив'язці Telegram:

* **одноразовість** — після підтвердження код гаситься (`confirm_token = NULL`),
  тож повторний перехід за тим самим посиланням виглядає як «немає такого коду»;
* **термін** — запрошення живе добу (пошту читають не одразу, на відміну від
  посилання в Telegram, яке відкривають зараз);
* **ентропія** — `secrets.token_urlsafe(24)`, 192 біти;
* **гасіння попередніх** — новий запит на підтвердження стирає незавершені
  запрошення користувача: живий код завжди один.

**Відписка — окремий код і без строку.** Він їде в кожному листі, і людина має
відписатися будь-коли, а не лише поки живий код підтвердження.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ChannelType, EmailAddress, NotificationChannel

logger = logging.getLogger(__name__)


class ConfirmStatus(StrEnum):
    """Чим закінчилася спроба підтвердити адресу."""

    #: Підтвердили: канал `email` створено або ввімкнено.
    CONFIRMED = "confirmed"
    #: Такого коду немає: вигаданий або вже використаний.
    UNKNOWN = "unknown"
    #: Код був, але його час минув.
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class ConfirmResult:
    """Результат підтвердження — рівно те, з чого сторінка складає відповідь."""

    status: ConfirmStatus
    #: Яку саме адресу підтвердили — щоб людина бачила, що натиснула не дарма.
    email: str | None = None

    @property
    def ok(self) -> bool:
        return self.status is ConfirmStatus.CONFIRMED


async def confirm_email_address(session: AsyncSession, *, token: str) -> ConfirmResult:
    """Підтвердити адресу за одноразовим кодом.

    Робить те саме, що `link_telegram_chat` для Telegram: знаходить запрошення
    за `confirm_token`, ставить `confirmed_at`, гасить код і вмикає канал
    `email`.
    """
    invitation = await _invitation(session, token)
    if invitation is None:
        logger.info("Підтвердження пошти: коду не існує або він уже використаний")
        return ConfirmResult(status=ConfirmStatus.UNKNOWN)

    if _expired(invitation):
        # Прострочене запрошення прибираємо одразу: воно вже ні на що не
        # придатне, а рядок із живим кодом заважав би видати новий.
        await session.delete(invitation)
        await session.commit()
        logger.info("Підтвердження пошти: код прострочений (user_id=%s)", invitation.user_id)
        return ConfirmResult(status=ConfirmStatus.EXPIRED)

    await confirm_invitation(session, invitation)
    await session.commit()

    logger.info("Пошту підтверджено: user_id=%s", invitation.user_id)
    return ConfirmResult(status=ConfirmStatus.CONFIRMED, email=invitation.email)


async def confirm_invitation(session: AsyncSession, invitation: EmailAddress) -> None:
    """Перетворити запрошення на підтверджену адресу й увімкнути канал.

    Входів у цю дію три, і всі мають лишити базу в однаковому стані: перехід за
    посиланням із листа (`confirm_email_address` вище), підтвердження пошти
    **акаунта**, яке заразом підбирає непідтверджене запрошення на ту саму
    адресу (`app/services/email_verification.py`), і підключення власної
    підтвердженої адреси логіна без листа (`ChannelService`). Другий екземпляр
    цієї логіки, який робить «майже те саме», рано чи пізно дав би активний
    канал без `confirmed_at` — тобто розсилку на непідтверджену адресу.

    Транзакцію не закриває навмисно: підтвердження акаунта записує в тій самій
    транзакції ще й `users.email_verified_at`, і розривати це на два коміти
    означало б залишити при збої акаунт підтвердженим, а канал — ні.
    """
    # Адреса в користувача одна: підтвердивши нову, він замінює стару, а не
    # починає отримувати два однакові листи на кожну новинку.
    await session.execute(
        delete(EmailAddress).where(
            EmailAddress.user_id == invitation.user_id, EmailAddress.id != invitation.id
        )
    )
    invitation.confirmed_at = datetime.now(UTC)
    invitation.confirm_token = None
    invitation.confirm_token_expires_at = None
    await session.flush()
    await _activate_channel(session, invitation)


async def unsubscribe_by_token(session: AsyncSession, *, token: str) -> str | None:
    """Відписка з листа: канал зникає, адреса забувається.

    Повертає адресу, яку відключили, або `None`, якщо коду немає (у тому числі
    коли відписалися вже раніше — рядок помер разом із каналом).

    Саме видалення, а не `is_active = false`: «відписатися» має означати «ви
    більше нічого від нас не отримаєте», а вимкнений канал видно в інтерфейсі
    як тимчасовий стан, який хочеться ввімкнути назад.
    """
    cleaned = token.strip()
    if not cleaned:
        return None
    address = await session.scalar(
        select(EmailAddress).where(EmailAddress.unsubscribe_token == cleaned)
    )
    if address is None:
        logger.info("Відписка: коду не існує або нею вже скористалися")
        return None

    await session.execute(
        delete(NotificationChannel).where(
            NotificationChannel.user_id == address.user_id,
            NotificationChannel.type == ChannelType.EMAIL,
        )
    )
    email = address.email
    await session.delete(address)
    await session.commit()
    logger.info("Відписка від листів: user_id=%s", address.user_id)
    return email


async def _invitation(session: AsyncSession, token: str) -> EmailAddress | None:
    """Запрошення за кодом. Порожній код нічого не знаходить — і не має."""
    cleaned = token.strip()
    if not cleaned:
        return None
    invitation: EmailAddress | None = await session.scalar(
        select(EmailAddress).where(EmailAddress.confirm_token == cleaned)
    )
    return invitation


def _expired(invitation: EmailAddress) -> bool:
    """Запрошення без строку життя вважаємо простроченим.

    Такого не створює жоден наш код — але якщо рядок з'явиться в обхід
    застосунку, безпечніша відмова тут коштує одного зайвого листа, а
    протилежна помилка дає вічний код підтвердження.
    """
    if invitation.confirm_token_expires_at is None:
        return True
    expires_at = invitation.confirm_token_expires_at
    if expires_at.tzinfo is None:  # pragma: no cover — колонка timestamptz
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at <= datetime.now(UTC)


async def _activate_channel(session: AsyncSession, address: EmailAddress) -> None:
    """Створити канал `email` або ввімкнути наявний.

    Адреса й код відписки дублюються в `config` навмисно — тим самим прийомом,
    що й `chat_id` для Telegram: доставці не потрібен ще один запит у
    `email_addresses`, щоб дізнатися, куди слати й яке посилання «відписатися»
    покласти в лист.
    """
    channel = await session.scalar(
        select(NotificationChannel).where(
            NotificationChannel.user_id == address.user_id,
            NotificationChannel.type == ChannelType.EMAIL,
        )
    )
    config = {
        "email_address_id": address.id,
        "email": address.email,
        "unsubscribe_token": address.unsubscribe_token,
    }
    if channel is None:
        session.add(
            NotificationChannel(
                user_id=address.user_id,
                type=ChannelType.EMAIL,
                config=config,
                is_active=True,
            )
        )
        return
    channel.config = config
    channel.is_active = True
