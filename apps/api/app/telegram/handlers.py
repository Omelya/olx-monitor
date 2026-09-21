"""Що бот відповідає на повідомлення.

Команд рівно одна — `/start`, і саме вона замикає прив'язку. Усе, що бот уміє
крім неї, — пояснити, куди подітися: бот тут не інтерфейс, а транспорт, і
керування фільтрами лишається у вебі.

Кожна відмова має свій текст. «Щось пішло не так» на простроченому коді
змусило б людину гадати, чи то посилання старе, чи то сервіс зламався.
"""

from __future__ import annotations

import logging

from aiogram import Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import Message

from app.core.config import settings
from app.core.db import session_factory
from app.services.telegram_link import LinkResult, LinkStatus, link_telegram_chat

logger = logging.getLogger(__name__)

router = Router(name="link")

_GREETING = (
    f"👋 Це бот <b>{settings.brand_name}</b>: він надсилає нові оголошення за вашими "
    "фільтрами.\n\n"
    "Щоб отримувати сповіщення, відкрийте сторінку «Сповіщення» у веб-інтерфейсі "
    "й натисніть «Підключити Telegram» — я отримаю посилання й прив'яжу цей чат "
    "до вашого акаунта."
)

_REPLIES = {
    LinkStatus.UNKNOWN: (
        "❌ Посилання недійсне або вже використане.\n\n"
        "Поверніться на сторінку «Сповіщення» й отримайте нове."
    ),
    LinkStatus.EXPIRED: (
        "⌛ Термін дії посилання минув.\n\n"
        "Отримайте нове на сторінці «Сповіщення» — воно діє кілька хвилин."
    ),
    LinkStatus.TAKEN: (
        f"🚫 Цей Telegram уже прив'язаний до іншого акаунта «{settings.brand_name}».\n\n"
        "Спершу від'єднайте його там — або скористайтеся іншим акаунтом."
    ),
}


@router.message(CommandStart(deep_link=True))
async def start_with_token(message: Message, command: CommandObject) -> None:
    """`/start <token>` — те, куди веде кнопка «Підключити Telegram»."""
    result = await _link(message, command.args or "")
    await message.answer(_reply_text(result))


@router.message(CommandStart())
async def start_without_token(message: Message) -> None:
    """`/start` без коду — людина знайшла бота пошуком, а не за посиланням."""
    await message.answer(_GREETING)


@router.message()
async def fallback(message: Message) -> None:
    """Будь-яке інше повідомлення. Мовчати — гірше: виглядає як мертвий бот."""
    await message.answer(_GREETING)


async def _link(message: Message, token: str) -> LinkResult:
    """Прив'язати чат цього повідомлення до акаунта за кодом."""
    async with session_factory() as session:
        return await link_telegram_chat(
            session,
            token=token,
            chat_id=message.chat.id,
            username=message.from_user.username if message.from_user else None,
        )


def _reply_text(result: LinkResult) -> str:
    if not result.ok:
        return _REPLIES[result.status]
    account = f" <b>{result.email}</b>" if result.email else ""
    return (
        f"✅ Готово! Цей чат прив'язано до акаунта{account}.\n\n"
        "Щойно фільтр знайде нове оголошення — воно прилетить сюди. "
        "Від'єднати можна на сторінці «Сповіщення» у веб-інтерфейсі."
    )
