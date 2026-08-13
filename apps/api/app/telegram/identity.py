"""Хто ми в Telegram — і як з цього зібрати посилання прив'язки.

Deep link має вигляд `https://t.me/<username>?start=<token>`, тобто для нього
потрібен @username бота. Знати його наперед не обов'язково: якщо в env є
токен, бот сам розповість про себе через `getMe`, і відповідь запам'ятається
до кінця життя процесу — @username змінюють раз на ніколи.

`TELEGRAM_BOT_USERNAME` лишається як явне перевизначення: воно рятує, коли
Telegram недосяжний з машини, де крутиться API (корпоративна мережа, тест-стенд).

Якщо не задано ні того, ні того, `POST /channels/telegram/link-token` усе одно
працює: він віддає токен без посилання, а фронтенд показує інструкцію
«надішліть боту /start <код>». Мовчазна 500 через відсутній env була б гіршою
відповіддю на цілком робочу конфігурацію.
"""

from __future__ import annotations

import asyncio
import logging

from app.core.config import settings
from app.telegram.transport import build_bot

logger = logging.getLogger(__name__)

_cached_username: str | None = None
_lock = asyncio.Lock()


def deep_link(username: str, token: str) -> str:
    """`https://t.me/olx_monitor_bot?start=<token>`."""
    return f"https://t.me/{username.lstrip('@')}?start={token}"


async def resolve_bot_username() -> str | None:
    """@username бота без «@». `None` — з'ясувати не вдалося."""
    global _cached_username

    configured = (settings.telegram_bot_username or "").strip().lstrip("@")
    if configured:
        return configured
    if settings.telegram_token is None:
        return None

    async with _lock:
        if _cached_username is not None:
            return _cached_username
        bot = build_bot()
        try:
            me = await bot.get_me()
        except Exception as exc:
            # Широкий except навмисно: aiogram кидає власну ієрархію, під нею
            # httpx/aiohttp — свою, а ціна невдачі тут мізерна (посилання не
            # покажемо). Не кешуємо: мережа могла просто моргнути.
            logger.warning("Не вдалося дізнатися @username бота: %s", exc)
            return None
        finally:
            await bot.session.close()
        _cached_username = me.username
        logger.info("Бот розпізнаний як @%s", _cached_username)
        return _cached_username


async def build_deep_link(token: str) -> tuple[str | None, str | None]:
    """`(username, deep_link)` для видачі клієнту; обидва можуть бути `None`."""
    username = await resolve_bot_username()
    return username, deep_link(username, token) if username else None
