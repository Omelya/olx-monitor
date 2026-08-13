"""Завершення прив'язки Telegram — те, що відбувається на `/start <token>`.

Модуль окремий від `app/services/channels.py` через різницю в моделі довіри:
там кожен запит приходить з access-токеном і `user_id`, а тут єдиний доказ,
хто ти, — одноразовий код у повідомленні боту. Тому й вихід тут не виняток, а
значення: бот має відповісти людині зрозумілим текстом на кожен із варіантів,
а не мовчки впасти.

Що вважається невдачею й чому:

* **немає такого коду** — його або вигадали, або вже використали (після
  прив'язки код гаситься, тож повторне натискання того самого посилання
  виглядає саме так);
* **код прострочений** — запрошення живе хвилини, і це навмисно: посилання з
  чужого чату не має відкривати доступ до акаунта через тиждень;
* **чат уже чужий** — `telegram_chat_id` UNIQUE на всю базу: один Telegram не
  може отримувати сповіщення двох різних акаунтів, інакше «від'єднати
  Telegram» перестало б означати «перестати отримувати сповіщення».

Повторна прив'язка того самого чату до **свого ж** акаунта — не помилка, а
звичайний сценарій «перевстановив Telegram / натиснув посилання двічі»: наявний
рядок оновлюється, дублі не плодяться.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ChannelType, NotificationChannel, TelegramAccount, User

logger = logging.getLogger(__name__)


class LinkStatus(StrEnum):
    """Чим закінчилася спроба прив'язки."""

    #: Прив'язали (або оновили наявну прив'язку).
    LINKED = "linked"
    #: Такого коду немає: вигаданий або вже використаний.
    UNKNOWN = "unknown"
    #: Код був, але його час минув.
    EXPIRED = "expired"
    #: Цей чат уже належить іншому акаунту.
    TAKEN = "taken"


@dataclass(frozen=True, slots=True)
class LinkResult:
    """Результат прив'язки — рівно те, з чого бот складає відповідь."""

    status: LinkStatus
    #: Email власника — щоб людина бачила, до якого акаунта прив'язалася.
    email: str | None = None

    @property
    def ok(self) -> bool:
        return self.status is LinkStatus.LINKED


async def link_telegram_chat(
    session: AsyncSession, *, token: str, chat_id: int, username: str | None = None
) -> LinkResult:
    """Завершити прив'язку за одноразовим кодом.

    Робить рівно те, що описано в `docs/schema.md`: знаходить запрошення за
    `link_token`, дописує `telegram_chat_id`, ставить `linked_at`, гасить код і
    вмикає канал `telegram`.
    """
    invitation = await _invitation(session, token)
    if invitation is None:
        logger.info("Прив'язка: коду не існує або він уже використаний (chat_id=%s)", chat_id)
        return LinkResult(status=LinkStatus.UNKNOWN)

    if _expired(invitation):
        # Прострочене запрошення прибираємо одразу: воно вже ні на що не
        # придатне, а рядок з живим `link_token` заважав би видати новий.
        await session.delete(invitation)
        await session.commit()
        logger.info("Прив'язка: код прострочений (user_id=%s)", invitation.user_id)
        return LinkResult(status=LinkStatus.EXPIRED)

    existing = await session.scalar(
        select(TelegramAccount).where(TelegramAccount.telegram_chat_id == chat_id)
    )
    if existing is not None and existing.user_id != invitation.user_id:
        logger.warning("Прив'язка: чат %s уже належить користувачу %s", chat_id, existing.user_id)
        return LinkResult(status=LinkStatus.TAKEN)

    account = existing or invitation
    if existing is not None and existing.id != invitation.id:
        # Той самий користувач прив'язує той самий чат ще раз — запрошення
        # більше не потрібне, а рядок з чатом лишається один.
        await session.delete(invitation)

    account.telegram_chat_id = chat_id
    account.telegram_username = _clip_username(username)
    account.linked_at = datetime.now(UTC)
    account.link_token = None
    account.link_token_expires_at = None
    await session.flush()

    await _activate_channel(session, account)
    await session.commit()

    email = await session.scalar(select(User.email).where(User.id == account.user_id))
    logger.info("Telegram прив'язано: user_id=%s, chat_id=%s", account.user_id, chat_id)
    return LinkResult(status=LinkStatus.LINKED, email=email)


async def _invitation(session: AsyncSession, token: str) -> TelegramAccount | None:
    """Запрошення за кодом. Порожній код нічого не знаходить — і не має."""
    cleaned = token.strip()
    if not cleaned:
        return None
    invitation: TelegramAccount | None = await session.scalar(
        select(TelegramAccount).where(TelegramAccount.link_token == cleaned)
    )
    return invitation


def _expired(invitation: TelegramAccount) -> bool:
    """Запрошення без строку життя вважаємо простроченим.

    Такого не створює жоден наш код — але якщо рядок з'явиться в обхід
    застосунку, безпечніша відмова тут коштує одного зайвого кліку, а
    протилежна помилка дає вічний код прив'язки.
    """
    if invitation.link_token_expires_at is None:
        return True
    expires_at = invitation.link_token_expires_at
    if expires_at.tzinfo is None:  # pragma: no cover — колонка timestamptz
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at <= datetime.now(UTC)


async def _activate_channel(session: AsyncSession, account: TelegramAccount) -> None:
    """Створити канал `telegram` або ввімкнути наявний.

    Повторна прив'язка не плодить каналів: у користувача їх і так одиниці, а
    два однакові канали означали б два однакові повідомлення на кожну новинку.
    """
    channel = await session.scalar(
        select(NotificationChannel).where(
            NotificationChannel.user_id == account.user_id,
            NotificationChannel.type == ChannelType.TELEGRAM,
        )
    )
    config = {"telegram_account_id": account.id, "chat_id": account.telegram_chat_id}
    if channel is None:
        session.add(
            NotificationChannel(
                user_id=account.user_id,
                type=ChannelType.TELEGRAM,
                config=config,
                is_active=True,
            )
        )
        return
    channel.config = config
    channel.is_active = True


def _clip_username(username: str | None) -> str | None:
    """@username без «@» і в межах колонки (`varchar(32)`)."""
    if not username:
        return None
    return username.lstrip("@")[:32] or None
