"""Межа між нашим кодом і aiogram.

Усе, що вміє Telegram, зводиться тут до двох операцій — «надішли текст» і
«надішли фото з підписом» — і до п'яти наслідків з `app/telegram/errors.py`.
Далі по коду (відправник, доставка, маршрути API) про aiogram уже не знає
ніхто.

Це не абстракція заради абстракції. Вона дає рівно три речі:

1. **Тести без мережі.** Підставити `TelegramTransport` — це десять рядків
   у тесті, а не мок на клієнтську сесію aiogram.
2. **Одне місце, де статус Telegram перетворюється на рішення.** Що саме
   означає 403, а що — 429, вирішується тут, а не в кожному місці відправки.
3. **Заміну бібліотеки** — теоретичну, але дешеву.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Protocol

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)

from app.core.config import settings
from app.telegram.errors import (
    TelegramAuthError,
    TelegramBlockedError,
    TelegramNotConfiguredError,
    TelegramPermanentError,
    TelegramRateLimitError,
    TelegramTemporaryError,
)

logger = logging.getLogger(__name__)

#: Розмітка повідомлень. HTML, а не Markdown, — свідомо: заголовки OLX повні
#: `_`, `*` і `[`, які в Markdown треба екранувати по одному символу, тоді як
#: в HTML небезпечних символів рівно три (`&`, `<`, `>`).
PARSE_MODE = ParseMode.HTML


class TelegramTransport(Protocol):
    """Мінімум, який потрібен для доставки сповіщень."""

    async def send_message(self, *, chat_id: int, text: str) -> None: ...

    async def send_photo(self, *, chat_id: int, photo: str, caption: str) -> None: ...


def build_bot(token: str | None = None) -> Bot:
    """Клієнт Telegram із нашими типовими налаштуваннями.

    Прев'ю посилань вимкнене: у повідомленні вже є фото оголошення, і друга
    картинка того самого товару подвоює висоту повідомлення без користі.
    """
    resolved = token or settings.telegram_token
    if resolved is None:
        raise TelegramNotConfiguredError
    return Bot(
        resolved,
        default=DefaultBotProperties(parse_mode=PARSE_MODE, link_preview_is_disabled=True),
    )


class AiogramTransport:
    """`TelegramTransport` поверх aiogram."""

    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send_message(self, *, chat_id: int, text: str) -> None:
        try:
            await self._bot.send_message(chat_id=chat_id, text=text)
        except TelegramAPIError as exc:
            raise _translate(exc) from exc

    async def send_photo(self, *, chat_id: int, photo: str, caption: str) -> None:
        try:
            await self._bot.send_photo(chat_id=chat_id, photo=photo, caption=caption)
        except TelegramAPIError as exc:
            raise _translate(exc) from exc


@asynccontextmanager
async def open_transport(token: str | None = None) -> AsyncIterator[AiogramTransport]:
    """Транспорт на час операції; сесія закривається завжди.

    Без токена кидає `TelegramNotConfiguredError` — саме тут, а не в момент
    першої відправки: краще дізнатися про це до того, як почали обхід черги.
    """
    bot = build_bot(token)
    try:
        yield AiogramTransport(bot)
    finally:
        await bot.session.close()


def _translate(exc: TelegramAPIError) -> Exception:
    """Виняток aiogram → наше рішення, що з ним робити.

    Порядок перевірок важливий: `TelegramRetryAfter` і `TelegramNotFound` —
    підкласи загальніших типів, тож ідуть першими.
    """
    if isinstance(exc, TelegramRetryAfter):
        return TelegramRateLimitError(exc.retry_after, str(exc))
    if isinstance(exc, TelegramForbiddenError):
        # «bot was blocked by the user», «user is deactivated», «chat not found»
        # після видалення акаунта — усе це назавжди.
        return TelegramBlockedError(str(exc))
    if isinstance(exc, TelegramUnauthorizedError):
        return TelegramAuthError(
            f"Telegram не прийняв токен бота: {exc}. Перевір TELEGRAM_BOT_TOKEN."
        )
    if isinstance(exc, TelegramNotFound):
        # Чат не існує — доставляти нікуди, і наступного разу теж.
        return TelegramBlockedError(str(exc))
    if isinstance(exc, (TelegramNetworkError, TelegramServerError)):
        return TelegramTemporaryError(str(exc))
    return TelegramPermanentError(str(exc))
