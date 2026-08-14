"""Канали доставки: видача коду прив'язки, список, від'єднання.

Правило те саме, що й у фільтрах (`app/services/filters.py`): **жоден метод не
приймає просто `channel_id`** — лише пару `(user_id, channel_id)`, і власник
входить у `WHERE`, а не перевіряється окремим `if` після вибірки. Чужий канал
дає 404, а не 403: 403 підтвердив би, що об'єкт існує.

Прив'язку завершує бот — це окремий модуль (`app/services/telegram_link.py`),
бо там немає жодного `user_id`: єдиний доказ, хто ти, — одноразовий токен.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import APIError, ConflictError, NotFoundError
from app.models import ChannelType, NotificationChannel, TelegramAccount
from app.telegram import (
    TelegramAuthError,
    TelegramBlockedError,
    TelegramError,
    TelegramSender,
    TelegramTransport,
    build_test_message,
)

logger = logging.getLogger(__name__)

#: Довжина коду прив'язки в байтах ентропії. `token_urlsafe(24)` дає 32 символи
#: з алфавіту `[A-Za-z0-9_-]` — рівно те, що Telegram приймає в `?start=`
#: (до 64 символів, лише ці символи), і те, що влазить у `varchar(64)`.
_TOKEN_BYTES = 24


class ChannelNotFoundError(NotFoundError):
    """Каналу немає — або він чужий. Ззовні ці випадки нерозрізненні."""

    code = "channel_not_found"
    message = "Канал сповіщень не знайдено"


class TelegramUnavailableError(APIError):
    """Бот не налаштований на сервері — надсилати нічим.

    503, а не 500: це не поломка, а стан розгортання, і клієнт має право
    відрізнити «адмін не додав токен» від «щось зламалося».
    """

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "telegram_not_configured"
    message = "Telegram-бот не налаштований на сервері"


class TelegramSendFailedError(APIError):
    """Telegram не прийняв повідомлення (мережа, 5xx, відхилений запит)."""

    status_code = status.HTTP_502_BAD_GATEWAY
    code = "telegram_send_failed"
    message = "Не вдалося надіслати повідомлення в Telegram"


class TelegramChannelBlockedError(ConflictError):
    """Користувач заблокував бота — канал щойно вимкнено."""

    code = "telegram_blocked"
    message = (
        "Бот заблокований у цьому чаті, тому канал вимкнено. "
        "Розблокуйте бота в Telegram і підключіть його заново."
    )


@dataclass(frozen=True, slots=True)
class ChannelView:
    """Канал разом із прив'язаним Telegram-акаунтом (якщо він є).

    Потрібен рівно для відповіді API: сам по собі `notification_channels` знає
    про Telegram лише `chat_id` у JSONB, а показати людині треба @username.
    """

    channel: NotificationChannel
    telegram: TelegramAccount | None


@dataclass(frozen=True, slots=True)
class LinkToken:
    """Одноразовий код прив'язки й коли він згорить."""

    token: str
    expires_at: datetime


class ChannelService:
    """Канали сповіщень у межах одного користувача."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_user(self, user_id: int) -> list[ChannelView]:
        """Канали користувача, найновіші згори."""
        channels = list(
            await self._session.scalars(
                select(NotificationChannel)
                .where(NotificationChannel.user_id == user_id)
                .order_by(NotificationChannel.created_at.desc(), NotificationChannel.id.desc())
            )
        )
        if not channels:
            return []
        # Акаунтів у користувача одиниці, тож зіставляємо в пам'яті, а не
        # приводимо JSONB до bigint у SQL заради JOIN.
        accounts = {
            account.id: account
            for account in await self._session.scalars(
                select(TelegramAccount).where(TelegramAccount.user_id == user_id)
            )
        }
        return [
            ChannelView(channel=channel, telegram=_matching_account(channel, accounts))
            for channel in channels
        ]

    async def get_owned(self, user_id: int, channel_id: int) -> NotificationChannel:
        """Один канал користувача. Чужий або неіснуючий → `ChannelNotFoundError`."""
        instance = await self._session.scalar(
            select(NotificationChannel).where(
                NotificationChannel.id == channel_id,
                NotificationChannel.user_id == user_id,
            )
        )
        if instance is None:
            raise ChannelNotFoundError
        return instance

    async def disconnect(self, user_id: int, channel_id: int) -> None:
        """Від'єднати канал: він зникає, історія сповіщень лишається.

        Разом з каналом видаляється й запис `telegram_accounts` — інакше
        `telegram_chat_id` (він UNIQUE на всю базу) назавжди лишився б за цим
        користувачем, і прив'язати той самий чат ще раз не вийшло б.

        `notification_deliveries.channel_id` — `ON DELETE SET NULL`, тож рядки
        історії лишаються (а разом з ними й `channel_type` — чим саме тоді
        доставили). Захист від повторної відправки від'єднання не чіпає взагалі:
        він живе в самій події, а не в доставці (`docs/schema.md`).
        """
        channel = await self.get_owned(user_id, channel_id)
        account_id = telegram_account_id(channel)
        await self._session.delete(channel)
        if account_id is not None:
            await self._session.execute(
                delete(TelegramAccount).where(
                    TelegramAccount.id == account_id, TelegramAccount.user_id == user_id
                )
            )
        await self._session.commit()
        logger.info("Канал %s від'єднано (user_id=%s)", channel_id, user_id)

    async def issue_telegram_link_token(self, user_id: int) -> LinkToken:
        """Видати новий одноразовий код прив'язки.

        Попередні незавершені запрошення користувача видаляються: живий код
        має бути один, інакше стара вкладка з чужим уже посиланням
        прив'язувала б чат «навпіл».
        """
        await self._session.execute(
            delete(TelegramAccount).where(
                TelegramAccount.user_id == user_id, TelegramAccount.linked_at.is_(None)
            )
        )
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        expires_at = datetime.now(UTC) + timedelta(seconds=settings.telegram_link_token_ttl_seconds)
        self._session.add(
            TelegramAccount(user_id=user_id, link_token=token, link_token_expires_at=expires_at)
        )
        await self._session.commit()
        logger.info("Видано код прив'язки Telegram (user_id=%s)", user_id)
        return LinkToken(token=token, expires_at=expires_at)

    async def send_test(self, user_id: int, channel_id: int, transport: TelegramTransport) -> None:
        """Надіслати тестове повідомлення у свій канал.

        Успішна перевірка **вмикає** канал назад: типовий шлях сюди — «бот був
        заблокований, канал вимкнувся, користувач розблокував і перевіряє».
        Змушувати його після цього перепідключати Telegram було б знущанням.
        """
        channel = await self.get_owned(user_id, channel_id)
        chat_id = telegram_chat_id(channel)
        if chat_id is None:
            raise TelegramSendFailedError("Канал ще не прив'язаний до чату Telegram")

        try:
            await TelegramSender(transport).send(chat_id, build_test_message())
        except TelegramBlockedError as exc:
            await self.deactivate(channel, reason=f"тестове повідомлення відхилено ({exc})")
            raise TelegramChannelBlockedError from exc
        except TelegramAuthError as exc:
            raise TelegramUnavailableError(str(exc)) from exc
        except TelegramError as exc:
            raise TelegramSendFailedError(f"Telegram не прийняв повідомлення: {exc}") from exc

        if not channel.is_active:
            channel.is_active = True
            await self._session.commit()
            logger.info("Канал %s увімкнено назад після успішної перевірки", channel.id)

    async def active_channels(
        self, user_id: int, *, types: Sequence[ChannelType]
    ) -> list[NotificationChannel]:
        """Усі активні канали користувача — по одному на кожен адресат доставки.

        Саме **всі**, а не перший-ліпший: подія розводиться по кожному з них
        окремим рядком доставки, і Telegram із поштою більше не витісняють один
        одного.

        `types` — те, що цей процес уміє надсилати (реєстр каналів). Канал,
        модуля до якого немає, активним не вважається: інакше подія вічно
        висіла б у черзі, чекаючи на транспорт, якого не існує.
        """
        if not types:
            return []
        return list(
            await self._session.scalars(
                select(NotificationChannel)
                .where(
                    NotificationChannel.user_id == user_id,
                    NotificationChannel.type.in_(types),
                    NotificationChannel.is_active.is_(True),
                )
                .order_by(NotificationChannel.id)
            )
        )

    async def deactivate(self, channel: NotificationChannel, *, reason: str) -> None:
        """Вимкнути канал (користувач заблокував бота) — без видалення.

        Саме вимкнути, а не видалити: історія доставок лишається пов'язаною,
        а користувач бачить у списку канал зі станом «вимкнено» і розуміє, що
        сталося.
        """
        channel.is_active = False
        await self._session.commit()
        logger.warning("Канал %s деактивовано: %s", channel.id, reason)


def _matching_account(
    channel: NotificationChannel, accounts: dict[int, TelegramAccount]
) -> TelegramAccount | None:
    """Акаунт, на який посилається `config.telegram_account_id` каналу."""
    account_id = telegram_account_id(channel)
    return accounts.get(account_id) if account_id is not None else None


def telegram_account_id(channel: NotificationChannel) -> int | None:
    """`config.telegram_account_id`, якщо він там є і схожий на id."""
    value = channel.config.get("telegram_account_id") if channel.config else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def telegram_chat_id(channel: NotificationChannel) -> int | None:
    """`config.chat_id` — куди фізично надсилати.

    Дублюється в конфіг каналу навмисно: доставці не потрібен ще один запит у
    `telegram_accounts`, щоб дізнатися номер чату.
    """
    value = channel.config.get("chat_id") if channel.config else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None
